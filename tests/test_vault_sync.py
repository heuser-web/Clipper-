"""ClipForge <-> shared vault, over real HTTP: a vault server runs on a free local port."""

from __future__ import annotations

import socket
import stat
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient
from pydantic import SecretStr

from clipforge.api import create_app
from clipforge.db import Clip, Post, make_sessions
from clipforge.jobs import sync_clips
from clipforge.models import Candidate, ClipFiles, ClipRecord, Credit, ScoreBreakdown
from clipforge.pipeline.metadata import PlatformPost, PostKit, kit_path
from clipforge.vault.client import VaultClient, normalize_url
from clipforge.vault.server import create_app as create_vault
from clipforge.vault.sync import Connection, VaultSync, connection_file, load_connection, save_connection
from clipforge.workspace import write_json

OWNER_KEY = "owner-key-0123456789-abcdefghij"
H = {"X-ClipForge": "1"}


class NoQueue:
    name = "test"

    def start(self): ...
    def stop(self): ...
    def enqueue(self, job_id): ...


@pytest.fixture
def live_vault(tmp_path):
    app = create_vault(tmp_path / "vault-data", OWNER_KEY, "Casey")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started, "the test vault didn't start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


def make_clip(
    ws, clip_id: str, title: str, score: float, video: bytes = b"\x00\x00\x00\x18ftypmp42" + b"v" * 4000
):
    src = ws.load_source()
    cand = Candidate(
        id=clip_id, start=10.0, end=40.0, start_sentence=0, end_sentence=1, hook_line=f"{title} hook", title=title,
        score_breakdown=ScoreBreakdown(hook_strength=8), overall_score=7, final_score=score, quality=7.5,
        keywords=["money", "habits"],
    )  # fmt: skip
    cdir = ws.clip_dir(clip_id)
    write_json(
        cdir / "clip.json",
        ClipRecord(
            id=clip_id, source_id=ws.id, rank=1, candidate=cand,
            files=ClipFiles(video="clip.mp4", srt="clip.srt", cover="cover.jpg", ass="captions.ass"),
            credit=Credit(creator_name=src.creator_name, original_url=src.original_url, rights_basis=src.rights.basis),
            render={"fingerprint": {"v": clip_id}, "preset": "bold-pop", "duration_s": 29.5},
        ),
    )  # fmt: skip
    (cdir / "clip.mp4").write_bytes(video)
    (cdir / "cover.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"c" * 300)
    kit = PostKit(
        clip_id=clip_id,
        posts={
            "tiktok": PlatformPost(
                platform="tiktok", caption="Watch this", hashtags=["#fyp"], alternatives=["Or this"]
            )
        },
    )
    write_json(kit_path(ws, clip_id), kit)


def vault_clips(url: str, key: str = OWNER_KEY) -> list[dict]:
    c = VaultClient(url, key)
    try:
        return c._call("GET", "/api/clips?view=all").json()["items"]
    finally:
        c.close()


def vault_clip(url: str, clip_id: str, key: str = OWNER_KEY) -> dict:
    c = VaultClient(url, key)
    try:
        return c._call("GET", f"/api/clips/{clip_id}").json()
    finally:
        c.close()


def set_status(sessions, source_id, clip_id, status):
    with sessions.begin() as db:
        db.get(Clip, (source_id, clip_id)).status = status


def test_clips_upload_once_and_follow_changes(settings, make_source, live_vault):
    url = live_vault
    ws = make_source("src1", duration=120)
    make_clip(ws, "c1", "Money habits nobody tells you", 82)
    make_clip(ws, "c2", "A weak moment", 40)
    sessions = make_sessions(settings)
    sync_clips(sessions, ws)
    set_status(sessions, "src1", "c2", "rejected")
    sync = VaultSync(settings, sessions)
    conn = Connection(url, OWNER_KEY)

    assert sync.run_once(conn)["uploaded"] == 1  # the rejected clip stays on this computer
    [clip] = vault_clips(url)
    assert clip["title"] == "Money habits nobody tells you" and clip["status"] == "needs_review"
    assert clip["member"]["name"] == "Casey" and clip["cover_url"] and clip["duration_s"] == 29.5
    detail = vault_clip(url, clip["id"])
    tiktok = detail["meta"]["posts"]["tiktok"]
    assert tiktok["text"] == "Watch this\n\n#fyp" and tiktok["alternatives"] == ["Or this\n\n#fyp"]
    assert detail["meta"]["keywords"] == ["money", "habits"] and detail["meta"]["source"]["title"]

    quiet = sync.run_once(conn)
    assert quiet["uploaded"] == 0 and quiet["updated"] == 0  # nothing changed: nothing sent

    set_status(sessions, "src1", "c1", "approved")  # approving updates the vault without re-uploading
    assert sync.run_once(conn) | {} == {"uploaded": 0, "updated": 1, "failed": 0, "posts": 0, "imported": 0}
    assert vault_clips(url)[0]["status"] == "ready"

    (ws.clip_dir("c1") / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"w" * 5000)  # a re-render
    assert sync.run_once(conn)["uploaded"] == 1
    assert vault_clips(url)[0]["video_bytes"] == 5012

    # deleted in the vault: not sent again by itself, even after it changes here...
    owner = VaultClient(url, OWNER_KEY)
    owner._call("DELETE", f"/api/clips/{clip['id']}")
    set_status(sessions, "src1", "c1", "pending_review")
    sync.run_once(conn)
    assert vault_clips(url) == []
    # ...until you send it yourself
    sync.send("src1", "c1")
    assert sync.run_once(conn)["uploaded"] == 1
    assert [c["id"] for c in vault_clips(url)] == [clip["id"]]
    owner.close()


def test_posts_go_both_ways(settings, make_source, live_vault):
    url = live_vault
    ws = make_source("src1", duration=120)
    make_clip(ws, "c1", "Money habits", 82)
    sessions = make_sessions(settings)
    sync_clips(sessions, ws)
    set_status(sessions, "src1", "c1", "approved")
    sync, conn = VaultSync(settings, sessions), Connection(url, OWNER_KEY)
    sync.run_once(conn)
    [clip] = vault_clips(url)

    # a post logged in ClipForge shows up in the vault, read-only there
    with sessions.begin() as db:
        db.add(
            Post(
                id="p1",
                source_id="src1",
                clip_id="c1",
                platform="tiktok",
                url="https://www.tiktok.com/@me/video/1",
                views=100,
            )
        )
    assert sync.run_once(conn)["posts"] == 1
    [p] = vault_clip(url, clip["id"])["posts"]
    assert p["synced"] is True and p["views"] == 100
    with sessions.begin() as db:
        db.get(Post, "p1").views = 2500  # a views refresh here updates the vault
    sync.run_once(conn)
    assert vault_clip(url, clip["id"])["posts"][0]["views"] == 2500

    # a post you log in the vault (from your phone) comes back here for the coach and Analytics
    owner = VaultClient(url, OWNER_KEY)
    owner._call(
        "POST",
        f"/api/clips/{clip['id']}/posts",
        json={"platform": "youtube", "url": "https://youtube.com/shorts/abc"},
    )
    # a friend's post on your clip is theirs: it stays in the vault
    friend_key = owner._call("POST", "/api/members", json={"name": "Alex"}).json()["key"]
    friend = VaultClient(url, friend_key)
    friend._call(
        "POST",
        f"/api/clips/{clip['id']}/posts",
        json={"platform": "instagram", "url": "https://instagram.com/p/x"},
    )
    assert sync.run_once(conn)["imported"] == 1
    with sessions() as db:
        mine = {p.platform: p for p in db.query(Post)}
    assert set(mine) == {"tiktok", "youtube"} and mine["youtube"].note == "Logged in the shared vault"
    sync.run_once(conn)  # the imported post is now kept in step, not duplicated
    posts = vault_clip(url, clip["id"])["posts"]
    assert len(posts) == 3 and sorted(p["synced"] for p in posts) == [False, True, True]

    # deleting a post here deletes it there
    with sessions.begin() as db:
        db.delete(db.get(Post, "p1"))
    sync.run_once(conn)
    assert sorted(p["platform"] for p in vault_clip(url, clip["id"])["posts"]) == ["instagram", "youtube"]
    owner.close()
    friend.close()


def test_dashboard_connects_and_shows_each_clips_vault_state(settings, make_source, live_vault):
    url = live_vault
    ws = make_source("src1", duration=120)
    make_clip(ws, "c1", "Money habits", 82)
    with TestClient(create_app(settings, queue=NoQueue())) as client:
        assert client.get("/api/vault").json()["connected"] is False
        bad_key = client.post("/api/vault/connect", headers=H, json={"url": url, "key": "not-the-right-key"})
        assert bad_key.status_code == 422 and "didn't accept" in bad_key.json()["detail"]
        plain_http = client.post(
            "/api/vault/connect", headers=H, json={"url": "http://example.com", "key": OWNER_KEY}
        )
        assert plain_http.status_code == 422 and "https" in plain_http.json()["detail"]
        ok = client.post("/api/vault/connect", headers=H, json={"url": f" {url}/#team ", "key": OWNER_KEY})
        assert ok.status_code == 200 and ok.json()["url"] == url and ok.json()["member"]["name"] == "Casey"
        assert stat.S_IMODE(connection_file(settings).stat().st_mode) == 0o600  # the key is a password
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and client.get("/api/vault").json()["counts"].get("in_vault") != 1:
            time.sleep(0.1)
        assert client.get("/api/vault").json()["counts"] == {"in_vault": 1}
        [clip] = client.get("/api/clips").json()
        assert clip["vault"] == {"state": "in_vault", "error": None}
        assert client.post("/api/vault/disconnect", headers=H).json()["connected"] is False
        assert client.get("/api/clips").json()[0]["vault"] is None


def test_addresses_and_where_the_connection_comes_from(settings):
    assert normalize_url("clipforge-vault.onrender.com/") == "https://clipforge-vault.onrender.com"
    assert normalize_url("HTTPS://Vault.Example.com:8443/x?y#z") == "https://vault.example.com:8443"
    assert normalize_url("http://127.0.0.1:8100") == "http://127.0.0.1:8100"
    for bad in ("", "http://vault.example.com", "ftp://x", "https://"):
        with pytest.raises(ValueError):
            normalize_url(bad)
    assert load_connection(settings) is None
    connection_file(settings).parent.mkdir(parents=True)
    connection_file(settings).write_text("{not json")
    assert load_connection(settings) is None  # a damaged file means "not connected", not a crash
    save_connection(settings, "https://a.example.com", "cfv_abc", {"name": "Casey"})
    assert load_connection(settings).url == "https://a.example.com"
    env = settings.model_copy(update={"vault_url": "b.example.com", "vault_key": SecretStr("cfv_env")})
    conn = load_connection(env)
    assert (conn.url, conn.key, conn.from_env) == ("https://b.example.com", "cfv_env", True)
    assert "cfv_env" not in repr(conn)
