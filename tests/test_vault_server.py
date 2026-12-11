"""The shared vault server: keys and sign-in, uploads, the clip list, deletion, posts."""

from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient

from clipforge.vault.server import create_app

OWNER_KEY = "owner-key-0123456789-abcdefghij"
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2000
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 500


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def auth(key: str) -> dict:
    return {"Authorization": f"Bearer {key}", "X-Vault": "1"}


@pytest.fixture
def vault(tmp_path):
    app = create_app(tmp_path / "vault", OWNER_KEY, "Casey")
    with TestClient(app) as client:
        yield client, tmp_path / "vault"


def add_member(client, name="Alex") -> str:
    r = client.post("/api/members", headers=auth(OWNER_KEY), json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["key"]


def upload_clip(client, key, origin="src/c1", body=MP4, **fields) -> str:
    payload = {
        "origin": origin,
        "title": "A great moment",
        "status": "ready",
        "score": 82,
        "video_sha256": sha(body),
    }
    r = client.post("/api/clips", headers=auth(key), json=payload | fields)
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    if r.json()["need_video"]:
        put = client.put(
            f"/api/clips/{cid}/video", headers=auth(key) | {"X-Content-SHA256": sha(body)}, content=body
        )
        assert put.status_code == 200, put.text
    return cid


def test_every_request_needs_a_key_and_writes_need_the_header(vault):
    client, _ = vault
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/me", headers=auth("wrong-key-wrong-key-wrong")).status_code == 401
    me = client.get("/api/me", headers=auth(OWNER_KEY)).json()
    assert me["name"] == "Casey" and me["role"] == "owner"
    no_header = client.post(
        "/api/members", headers={"Authorization": f"Bearer {OWNER_KEY}"}, json={"name": "x"}
    )
    assert no_header.status_code == 403
    page = client.get("/")
    assert page.status_code == 200 and "/static/app.js?v=" in page.text and "__V__" not in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert client.get("/healthz").json() == {"ok": True}


def test_sign_in_with_a_key_gives_a_cookie_and_sign_out_ends_it(vault):
    client, _ = vault
    r = client.post("/api/login", headers={"X-Vault": "1"}, json={"key": OWNER_KEY})
    assert r.status_code == 200 and "httponly" in r.headers["set-cookie"].lower()
    assert client.get("/api/me").json()["role"] == "owner"  # the cookie alone signs in
    client.post("/api/logout", headers={"X-Vault": "1"})
    assert client.get("/api/me").status_code == 401


def test_wrong_keys_are_throttled(vault):
    client, _ = vault
    for _ in range(10):
        assert (
            client.post("/api/login", headers={"X-Vault": "1"}, json={"key": "nope-nope-nope"}).status_code
            == 401
        )
    assert client.post("/api/login", headers={"X-Vault": "1"}, json={"key": OWNER_KEY}).status_code == 429


def test_owner_manages_members_and_members_cant(vault):
    client, _ = vault
    alex = add_member(client)
    assert alex.startswith("cfv_")
    assert (
        client.get("/api/me", headers=auth(alex)).json() == client.get("/api/me", headers=auth(alex)).json()
    )
    assert client.post("/api/members", headers=auth(alex), json={"name": "Sneaky"}).status_code == 403
    team = client.get("/api/team", headers=auth(alex)).json()
    assert [m["name"] for m in team["members"]] == ["Casey", "Alex"]
    alex_id = team["members"][1]["id"]
    owner_id = team["members"][0]["id"]
    # a member renames themselves, not others
    assert (
        client.patch(f"/api/members/{alex_id}", headers=auth(alex), json={"name": "  Alex  P "}).json()[
            "name"
        ]
        == "Alex P"
    )
    assert client.patch(f"/api/members/{owner_id}", headers=auth(alex), json={"name": "x"}).status_code == 403
    # a new key replaces the old one
    new = client.post(f"/api/members/{alex_id}/key", headers=auth(OWNER_KEY)).json()["key"]
    assert client.get("/api/me", headers=auth(alex)).status_code == 401
    assert client.get("/api/me", headers=auth(new)).status_code == 200
    assert client.post(f"/api/members/{owner_id}/key", headers=auth(OWNER_KEY)).status_code == 409
    # removing someone stops their key but keeps their clips
    cid = upload_clip(client, new)
    assert client.delete(f"/api/members/{alex_id}", headers=auth(OWNER_KEY)).status_code == 200
    assert client.get("/api/me", headers=auth(new)).status_code == 401
    clip = client.get(f"/api/clips/{cid}", headers=auth(OWNER_KEY)).json()
    assert clip["member"]["name"] == "Alex P (left)"
    assert client.delete(f"/api/members/{owner_id}", headers=auth(OWNER_KEY)).status_code == 409


def test_upload_checks_the_file_and_only_its_maker_can_change_it(vault):
    client, _ = vault
    alex = add_member(client)
    r = client.post(
        "/api/clips", headers=auth(alex), json={"origin": "s/c", "title": "T", "video_sha256": sha(MP4)}
    )
    cid = r.json()["id"]
    assert r.json()["need_video"] is True
    url = f"/api/clips/{cid}/video"
    assert client.put(url, headers=auth(alex), content=MP4).status_code == 422  # no checksum
    assert (
        client.put(url, headers=auth(alex) | {"X-Content-SHA256": sha(b"x")}, content=MP4).status_code == 422
    )
    assert (
        client.put(url, headers=auth(alex) | {"X-Content-SHA256": sha(JPG)}, content=JPG).status_code == 415
    )
    assert (
        client.put(url, headers=auth(OWNER_KEY) | {"X-Content-SHA256": sha(MP4)}, content=MP4).status_code
        == 403
    )
    # not listed until its video arrives
    assert client.get("/api/clips?view=all", headers=auth(OWNER_KEY)).json()["total"] == 0
    assert (
        client.put(url, headers=auth(alex) | {"X-Content-SHA256": sha(MP4)}, content=MP4).status_code == 200
    )
    cover = f"/api/clips/{cid}/cover"
    assert (
        client.put(cover, headers=auth(alex) | {"X-Content-SHA256": sha(JPG)}, content=JPG).status_code == 200
    )
    # same file again: nothing to upload; a new render: upload it
    again = client.post(
        "/api/clips", headers=auth(alex), json={"origin": "s/c", "title": "T", "video_sha256": sha(MP4)}
    )
    assert again.json() == {"id": cid, "need_video": False, "need_cover": False}
    changed = client.post(
        "/api/clips", headers=auth(alex), json={"origin": "s/c", "video_sha256": sha(MP4 + b"1")}
    )
    assert changed.json()["need_video"] is True
    # everyone can watch it, with seeking (Range) and as a download
    item = client.get("/api/clips?view=all", headers=auth(OWNER_KEY)).json()["items"][0]
    assert item["member"]["name"] == "Alex" and item["title"] == "Untitled clip"
    video = client.get(item["video_url"], headers=auth(OWNER_KEY) | {"Range": "bytes=0-99"})
    assert video.status_code == 206 and video.content == MP4[:100]
    dl = client.get(item["download_url"], headers=auth(OWNER_KEY))
    assert dl.status_code == 200 and "attachment" in dl.headers["content-disposition"]
    assert client.get(item["cover_url"]).status_code == 401  # files need a sign-in too


def test_list_tabs_search_and_counts(vault):
    client, _ = vault
    upload_clip(client, OWNER_KEY, "a/1", title="Money habits", status="ready")
    upload_clip(client, OWNER_KEY, "a/2", body=MP4 + b"2", title="Dating advice", status="needs_review",
                campaign={"title": "Big Podcast", "url": "javascript:alert(1)"})  # fmt: skip
    upload_clip(client, OWNER_KEY, "a/3", body=MP4 + b"3", title="Rejected one", status="rejected")
    r = client.get("/api/clips", headers=auth(OWNER_KEY)).json()
    assert [c["title"] for c in r["items"]] == ["Money habits"]
    assert r["counts"] == {"ready": 1, "review": 1, "posted": 0, "all": 3}
    found = client.get("/api/clips?view=all&q=podcast", headers=auth(OWNER_KEY)).json()["items"]
    assert [c["title"] for c in found] == ["Dating advice"]
    assert found[0]["campaign"] == {"title": "Big Podcast", "url": None}  # not a web link: dropped
    assert client.get("/api/clips?view=all&q=50%", headers=auth(OWNER_KEY)).json()["total"] == 0


def test_deleted_clips_stay_deleted_until_restored(vault, tmp_path):
    client, data = vault
    alex = add_member(client)
    cid = upload_clip(client, alex)
    assert client.delete(f"/api/clips/{cid}", headers=auth(add_member(client, "Sam"))).status_code == 403
    assert client.delete(f"/api/clips/{cid}", headers=auth(alex)).status_code == 200
    assert not list((data / "clips").rglob("video.mp4"))
    assert client.get(f"/api/clips/{cid}", headers=auth(alex)).status_code == 404
    again = client.post("/api/clips", headers=auth(alex), json={"origin": "src/c1", "video_sha256": sha(MP4)})
    assert again.status_code == 410
    restored = client.post(
        "/api/clips", headers=auth(alex), json={"origin": "src/c1", "video_sha256": sha(MP4), "restore": True}
    )
    assert restored.json() == {"id": cid, "need_video": True, "need_cover": False}


def test_posts_dedupe_and_synced_posts_are_read_only(vault):
    client, _ = vault
    alex = add_member(client)
    cid = upload_clip(client, OWNER_KEY)
    link = "https://www.tiktok.com/@alex/video/123?is_from_webapp=1"
    p1 = client.post(f"/api/clips/{cid}/posts", headers=auth(alex), json={"platform": "tiktok", "url": link})
    assert p1.status_code == 201
    p2 = client.post(f"/api/clips/{cid}/posts", headers=auth(alex),
                     json={"platform": "tiktok", "url": "https://tiktok.com/@alex/video/123", "views": 50})  # fmt: skip
    assert p2.json()["id"] == p1.json()["id"] and p2.json()["views"] == 50  # same link: one post
    assert client.post(f"/api/clips/{cid}/posts", headers=auth(alex),
                       json={"platform": "tiktok", "url": "javascript:alert(1)"}).status_code == 422  # fmt: skip
    # someone else's post: hands off
    assert (
        client.patch(
            f"/api/posts/{p1.json()['id']}", headers=auth(add_member(client, "Sam")), json={"views": 1}
        ).status_code
        == 403
    )
    # the clip's maker logs a post by hand, then their ClipForge syncs the same link: one post, now read-only
    mine = client.post(f"/api/clips/{cid}/posts", headers=auth(OWNER_KEY),
                       json={"platform": "youtube", "url": "https://youtube.com/watch?v=abc&t=3", "payout_usd": 4.5})  # fmt: skip
    synced = client.post(f"/api/clips/{cid}/posts", headers=auth(OWNER_KEY),
                         json={"platform": "youtube", "url": "https://www.youtube.com/watch?v=abc", "origin": "local:p1",
                               "views": 900})  # fmt: skip
    assert synced.json()["id"] == mine.json()["id"]
    assert (
        synced.json()["synced"] is True
        and synced.json()["payout_usd"] == 4.5
        and synced.json()["views"] == 900
    )
    assert (
        client.patch(
            f"/api/posts/{mine.json()['id']}", headers=auth(OWNER_KEY), json={"views": 1}
        ).status_code
        == 409
    )
    # synced posts only go on your own clips
    other = upload_clip(client, alex, "alex/1")
    assert client.post(f"/api/clips/{other}/posts", headers=auth(OWNER_KEY),
                       json={"platform": "tiktok", "url": "https://tiktok.com/x", "origin": "local:p2"}).status_code == 403  # fmt: skip
    detail = client.get(f"/api/clips/{cid}", headers=auth(alex)).json()
    assert detail["posted"]["count"] == 2 and detail["posted"]["views"] == 950
    assert client.get("/api/clips?view=posted", headers=auth(alex)).json()["total"] == 1
    mine_list = client.get("/api/me/posts", headers=auth(OWNER_KEY)).json()
    assert [(p["origin"], p["clip_origin"], p["clip_is_mine"]) for p in mine_list] == [
        ("local:p1", "src/c1", True)
    ]
    edited = client.patch(
        f"/api/posts/{p1.json()['id']}", headers=auth(alex), json={"payout_usd": 12.25, "url": ""}
    )
    assert edited.json()["payout_usd"] == 12.25 and edited.json()["url"] == ""
    assert client.delete(f"/api/posts/{p1.json()['id']}", headers=auth(alex)).status_code == 200


def test_owner_key_comes_from_the_environment_and_can_be_changed(tmp_path):
    data = tmp_path / "v"
    with TestClient(create_app(data, OWNER_KEY)) as c:
        assert c.get("/api/me", headers=auth(OWNER_KEY)).status_code == 200
    new_key = "a-brand-new-owner-key-0987654321"
    with TestClient(create_app(data, new_key, "Ignored")) as c:
        assert c.get("/api/me", headers=auth(OWNER_KEY)).status_code == 401
        me = c.get("/api/me", headers=auth(new_key)).json()
        assert me["role"] == "owner" and me["name"] == "Owner"  # the name is only set once
    with pytest.raises(ValueError):
        create_app(tmp_path / "w", "short")
