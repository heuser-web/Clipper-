import json

import fakeredis
import pytest
from fastapi.testclient import TestClient

from clipforge.api import create_app
from clipforge.db import Job, make_sessions
from clipforge.edits import ClipEdits, apply_to_candidate, apply_to_words, load_edits
from clipforge.jobs import LocalQueue, RQQueue, run_job, sync_clips
from clipforge.models import Candidate, ClipFiles, ClipRecord, Credit, ScoreBreakdown, Transcript
from clipforge.workspace import write_json

from .fakes import make_words, podcast_text

H = {"X-ClipForge": "1"}


class Recorder:
    name = "test"

    def __init__(self):
        self.ids = []

    def start(self): ...
    def stop(self): ...
    def enqueue(self, job_id):
        self.ids.append(job_id)


@pytest.fixture
def env(settings):
    q = Recorder()
    with TestClient(create_app(settings, queue=q)) as client:
        yield client, q, settings


def _candidate():
    return Candidate(
        id="c100_400", start=10.0, end=40.0, start_sentence=0, end_sentence=1, hook_line="Hook", title="A title",
        score_breakdown=ScoreBreakdown(hook_strength=8), overall_score=7, final_score=71,
    )  # fmt: skip


def _make_clip(settings, make_source, fingerprint="a"):
    ws = make_source(duration=120)
    src = ws.load_source()
    write_json(
        ws.transcript_json,
        Transcript(
            language="en",
            backend="f",
            model="f",
            cache_key="k",
            duration_s=120,
            words=make_words(podcast_text(3)),
        ),
    )
    write_json(
        ws.clip_dir("c100_400") / "clip.json",
        ClipRecord(
            id="c100_400", source_id=ws.id, rank=1, candidate=_candidate(),
            files=ClipFiles(video="clip.mp4", srt="clip.srt", cover="cover.jpg", ass="captions.ass"),
            credit=Credit(creator_name=src.creator_name, original_url=src.original_url, rights_basis=src.rights.basis),
            render={"fingerprint": {"v": fingerprint}, "preset": "bold-pop"},
        ),
    )  # fmt: skip
    sync_clips(make_sessions(settings), ws)
    return ws


def test_submission_enforces_rights_url_scheme_and_header(env):
    client, q, _ = env
    base = {"urls": ["https://youtu.be/abc"], "scorer": "heuristic"}
    assert client.post("/api/sources", json={**base, "rights": "owned"}).status_code == 403  # no header
    assert client.post("/api/sources", json=base, headers=H).status_code == 422  # no rights
    assert client.post("/api/sources", json={**base, "rights": "stolen"}, headers=H).status_code == 422
    bad = {**base, "rights": "owned", "urls": ["file:///etc/passwd"]}
    assert client.post("/api/sources", json=bad, headers=H).status_code == 422
    assert not q.ids
    r = client.post("/api/sources", json={**base, "rights": "owned"}, headers=H)
    assert r.status_code == 201 and len(q.ids) == 1
    assert client.get("/api/jobs").json()[0]["status"] == "queued"


def test_foreign_host_is_refused(env):
    client, _, _ = env
    assert client.get("/api/jobs", headers={"host": "evil.example"}).status_code == 400


def test_upload_rejects_non_video(env):
    client, q, _ = env
    opts = json.dumps({"rights": "owned", "scorer": "heuristic"})
    r = client.post(
        "/api/sources/upload", data={"options": opts}, files={"file": ("x.sh", b"echo")}, headers=H
    )
    assert r.status_code == 422 and not q.ids


def test_review_edit_and_rerender_reset(env, make_source):
    client, q, settings = env
    ws = _make_clip(settings, make_source)
    url = f"/api/clips/{ws.id}/c100_400"
    [clip] = client.get("/api/clips").json()
    assert clip["status"] == "pending_review" and clip["score"] == 71 and "Test Creator" in clip["credit"]

    assert client.post(f"{url}/review", json={"status": "approved"}, headers=H).status_code == 409  # no video
    (ws.clip_dir("c100_400") / "clip.mp4").write_bytes(b"x")
    assert client.post(f"{url}/review", json={"status": "approved"}, headers=H).status_code == 200
    sync_clips(make_sessions(settings), ws)  # same render: approval is kept
    assert client.get("/api/clips").json()[0]["status"] == "approved"

    words = client.get(f"{url}/words").json()
    first = words[0]["i"]
    r = client.post(
        f"{url}/edit", json={"nudge_start": -1, "nudge_end": 1, "words": {first: "Fixed"}}, headers=H
    )
    assert r.status_code == 202 and len(q.ids) == 1
    edits = load_edits(ws, "c100_400")
    assert (edits.start, edits.end) == (9.0, 41.0) and edits.words == {first: "Fixed"}
    assert client.get("/api/clips").json()[0]["status"] == "pending_review"  # edits need re-approval
    assert client.post(f"{url}/edit", json={"nudge_end": 1}, headers=H).status_code == 409  # already queued
    assert client.post(f"{url}/review", json={"status": "approved"}, headers=H).status_code == 409

    _make_clip(settings, make_source, fingerprint="b")
    assert client.get("/api/clips").json()[0]["status"] == "pending_review"


def test_unknown_and_traversal_ids_404(env, make_source):
    client, _, settings = env
    ws = _make_clip(settings, make_source)
    assert client.get(f"/api/clips/{ws.id}/..%2F..%2Fsecret/video").status_code == 404
    assert client.get(f"/api/clips/{ws.id}/nope/video").status_code == 404
    assert client.get(f"/api/clips/{ws.id}/c100_400/srt").status_code == 404  # not rendered


def test_edits_apply_to_candidate_and_words():
    c = apply_to_candidate(_candidate(), ClipEdits(start=9, hook_line="New"))
    assert (c.start, c.end, c.hook_line) == (9, 40.0, "New")
    out = apply_to_words(make_words("one two three"), ClipEdits(words={0: "1", 1: ""}))
    assert [w.text for w in out] == ["1", "three"]


def test_failed_job_records_error_and_restart_marks_interrupted(settings):
    sessions = make_sessions(settings)
    with sessions.begin() as db:
        db.add(Job(id="j1", kind="process", input_kind="file", input="/nope.mp4", params={"rights": "owned"}))
        db.add(Job(id="j2", kind="process", status="running", params={}))
    run_job("j1", settings.model_copy(update={"stage_retries": 0}), sessions)
    LocalQueue(settings, sessions).start()
    with sessions() as db:
        assert db.get(Job, "j1").status == "failed" and db.get(Job, "j1").error
        assert "restart" in db.get(Job, "j2").error


def test_rq_queue_enqueues_the_job_id(settings):
    conn = fakeredis.FakeStrictRedis()
    q = RQQueue(settings, connection=conn)
    q.enqueue("abc")
    [job] = q._queue.jobs
    assert job.args == ("abc",) and job.func_name == "clipforge.jobs.run_job"
