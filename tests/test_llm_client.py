import httpx
import pytest

from clipforge.errors import LLMError, TransientError
from clipforge.llm import LLMClient, extract_json

from .fakes import fake_llm_handler

USER = "[0] 0:00.0–0:30.0 (30.0s) hello there.\n[1] 0:30.5–0:55.0 (24.5s) and that is it."


def client(settings, handler, **kw):
    return LLMClient(settings, transport=httpx.MockTransport(handler), sleep=lambda s: None, **kw)


@pytest.mark.parametrize(
    "text",
    [
        '{"candidates": []}',
        '```json\n{"candidates": []}\n```',
        'Here you go:\n{"candidates": []}\nHope that helps!',
        "[]",
    ],
)
def test_extract_json_variants(text):
    assert extract_json(text) == {"candidates": []}


def test_extract_json_rejects_garbage():
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_usage_and_cost_are_recorded(settings):
    handler, state = fake_llm_handler()
    c = client(settings, handler)
    r = c.complete_json("sys", USER)
    assert r.data["candidates"] and r.cost_usd == 0.004 and not r.cost_estimated
    t = c.ledger.totals()
    assert (t.calls, t.prompt_tokens, t.completion_tokens) == (1, 1000, 200)
    body = state["requests"][0]
    assert body["response_format"] == {"type": "json_object"} and body["usage"] == {"include": True}


def test_retries_on_429_and_5xx(settings):
    handler, state = fake_llm_handler(status_seq=[429, 503, 200])
    r = client(settings, handler).complete_json("sys", USER)
    assert r.data["candidates"] and state["n"] == 3


def test_gives_up_with_transient_error(settings):
    handler, _ = fake_llm_handler(status_seq=[500] * 20)
    with pytest.raises(TransientError):
        client(settings, handler).complete_json("sys", USER)


def test_auth_error_is_not_retried(settings):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    with pytest.raises(LLMError):
        client(settings, handler).complete_json("sys", USER)
    assert calls["n"] == 1


def test_invalid_json_is_repaired_once(settings):
    handler, state = fake_llm_handler(bad_first=True)
    c = client(settings, handler)
    r = c.complete_json("sys", USER)
    assert "candidates" in r.data and state["n"] == 2
    assert r.prompt_tokens == 2000  # both calls accounted


def test_falls_back_when_json_mode_rejected(settings):
    seen = []

    def handler(req):
        import json

        body = json.loads(req.content)
        seen.append("response_format" in body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": {"message": "response_format is not supported"}})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"candidates": []}'}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "cost": 0},
            },
        )

    r = client(settings, handler).complete_json("sys", USER)
    assert r.data == {"candidates": []} and seen == [True, False]


def test_cost_estimated_from_price_table_when_provider_omits_it(settings):
    def handler(req):
        if req.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "data": [{"id": "test/model", "pricing": {"prompt": "0.000002", "completion": "0.00001"}}]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "{}"}}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
            },
        )

    import clipforge.llm.client as mod

    mod._PRICES = mod._PriceBook()  # fresh price cache
    r = client(settings, handler).complete_json("sys", USER)
    assert r.cost_estimated and r.cost_usd == pytest.approx(1000 * 2e-6 + 100 * 1e-5)


def test_disk_cache_makes_reruns_free(settings, tmp_path):
    handler, state = fake_llm_handler()
    c = client(settings, handler, cache_dir=tmp_path / "cache")
    c.complete_json("sys", USER)
    r = c.complete_json("sys", USER)
    assert r.cache_hit and state["n"] == 1 and c.ledger.totals().cache_hits == 1


@pytest.mark.parametrize(
    ("base_url", "key", "flagged"),
    [
        ("https://api.openai.com/v1", "key_abcdefghijklmnop", True),
        ("https://api.openai.com/v1", "sk-proj-abc123", False),
        ("https://openrouter.ai/api/v1", "sk-or-v1-abc123", False),
        ("https://openrouter.ai/api/v1", "sk-proj-abc123", True),
        ("http://localhost:11434/v1", "anything", False),  # other providers: no opinion
    ],
)
def test_key_hint_flags_keys_from_the_wrong_provider(settings, base_url, key, flagged):
    from pydantic import SecretStr

    s = settings.model_copy(update={"llm_base_url": base_url, "llm_api_key": SecretStr(key)})
    assert (s.llm_key_hint() is not None) == flagged


def test_auth_error_names_the_endpoint_and_the_likely_cause(settings):
    from pydantic import SecretStr

    s = settings.model_copy(
        update={"llm_base_url": "https://api.openai.com/v1", "llm_api_key": SecretStr("key_abc")}
    )
    with pytest.raises(LLMError) as e:
        client(s, lambda req: httpx.Response(401, json={"error": {"message": "bad key"}})).complete_json(
            "sys", USER
        )
    msg = str(e.value)
    assert "api.openai.com" in msg and "sk-" in msg and "OPENROUTER_API_KEY" not in msg


def test_missing_key_is_a_clear_error(settings):
    with pytest.raises(LLMError, match="OPENAI_API_KEY"):
        LLMClient(settings.model_copy(update={"llm_api_key": None}))


# --------------------------------------------------------------------------- OpenAI wiring


def _openai_settings(tmp_path, **kw):
    from clipforge.config import Settings

    return Settings(
        _env_file=None, data_dir=tmp_path / "data", llm_api_key="not-an-openai-key",
        llm_base_url="https://openrouter.ai/api/v1", openai_api_key="sk-test-123", **kw,
    )  # fmt: skip


def test_openai_key_wins_over_the_old_clipforge_key(tmp_path):
    s = _openai_settings(tmp_path)
    assert s.llm_api_key.get_secret_value() == "sk-test-123"
    assert s.llm_base_url == "https://api.openai.com/v1" and s.uses_openai
    assert s.llm_model == "gpt-4.1"  # the OpenRouter default id was swapped for an OpenAI model
    assert s.llm_key_hint() is None
    assert _openai_settings(tmp_path, openai_model="gpt-5-mini").llm_model == "gpt-5-mini"
    assert _openai_settings(tmp_path, llm_model="gpt-4o").llm_model == "gpt-4o"  # explicit choice kept


def test_empty_openai_key_changes_nothing(tmp_path):
    from clipforge.config import Settings

    s = Settings(_env_file=None, data_dir=tmp_path / "d", openai_api_key="  ")
    assert "openrouter.ai" in s.llm_base_url


@pytest.mark.parametrize("model,has_temp", [("gpt-4.1", True), ("gpt-5-mini", False), ("o4-mini", False)])
def test_openai_request_shape(tmp_path, model, has_temp):
    import json

    seen = {}

    def handler(req):
        seen["url"], seen["auth"], seen["body"] = (
            str(req.url),
            req.headers["authorization"],
            json.loads(req.content),
        )
        return httpx.Response(200, json={
            "model": model, "choices": [{"message": {"content": '{"ok": 1}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 0},
        })  # fmt: skip

    s = _openai_settings(tmp_path, openai_model=model)
    resp = client(s, handler).complete_json("sys", "user")
    assert (
        seen["url"] == "https://api.openai.com/v1/chat/completions" and seen["auth"] == "Bearer sk-test-123"
    )
    assert "max_completion_tokens" in seen["body"] and "max_tokens" not in seen["body"]
    assert ("temperature" in seen["body"]) is has_temp
    assert resp.data == {"ok": 1}
    assert (resp.cost_usd > 0) is model.startswith("gpt")  # priced from the built-in OpenAI table
