import hashlib
import hmac
import importlib
import json
import os
import sys
import time

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("api")
    os.environ.update(
        {
            "AUTOREPOST_DB": str(tmp / "autorepost.db"),
            "AUTOREPOST_SECRET_KEY": "Zm9vYmFyYmF6cXV4Zm9vYmFyYmF6cXV4Zm9vYmFyYmE=",
            "ADMIN_TOKEN": "admin-pass",
            "WEBHOOK_SECRET": "hook-secret",
            "ALLOWED_HOSTS": "testserver",
            "PUBLIC_BASE_URL": "https://reposts.example",
            "AUTOREPOST_WORKER_SECONDS": "0",
        }
    )
    for key in ("DISCORD_WEBHOOK_URL", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        os.environ.pop(key, None)
    sys.modules.pop("run", None)
    run = importlib.import_module("run")
    return TestClient(run.app), run


def admin(client):
    return {"Authorization": "Bearer admin-pass"}


def test_console_needs_sign_in(app):
    client, _ = app
    assert client.get("/").status_code == 401
    assert client.get("/api/state").status_code == 401
    assert client.get("/api/state", headers=admin(client)).status_code == 200
    r = client.post("/login", data={"token": "admin-pass"}, follow_redirects=False)
    assert r.status_code == 303 and "autorepost_admin" in r.cookies


def test_widget_submission(app):
    client, run = app
    r = client.post(
        "/api/submit", data={"clipper": "@w", "post_url": "https://www.tiktok.com/@w/video/1"}
    )
    assert r.status_code == 400
    r = client.post(
        "/api/submit",
        data={"clipper": "@w", "post_url": "https://youtube.com/shorts/1", "consent": "true"},
    )
    assert r.status_code == 400
    r = client.post(
        "/api/submit",
        data={
            "clipper": "@w",
            "post_url": "https://www.instagram.com/reel/xyz/",
            "caption": "Lacy #Lacy",
            "consent": "true",
        },
    )
    assert r.status_code == 200
    row = run.DB.row("select * from clips where id = ?", (r.json()["id"],))
    assert row["platform"] == "instagram" and row["consent"] == 1 and row["approved"] == 0
    assert "frame-ancestors *" in client.get("/embed").headers["content-security-policy"]


def test_signed_webhook(app):
    client, run = app
    body = json.dumps(
        [
            {
                "clipper": "hook",
                "post_url": "https://www.tiktok.com/@hook/video/5",
                "approved": True,
                "consent": True,
            }
        ]
    ).encode()
    ts = str(int(time.time()))
    sig = hmac.new(b"hook-secret", f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    bad = client.post(
        "/api/submissions",
        content=body,
        headers={"X-Autorepost-Timestamp": ts, "X-Autorepost-Signature": "nope"},
    )
    assert bad.status_code == 401
    ok = client.post(
        "/api/submissions",
        content=body,
        headers={"X-Autorepost-Timestamp": ts, "X-Autorepost-Signature": "sha256=" + sig},
    )
    assert ok.status_code == 200
    assert (
        run.DB.row("select platform from clips where id = ?", (ok.json()["ids"][0],))["platform"]
        == "tiktok"
    )


def test_one_tap_links(app):
    client, run = app
    cid = run.ENGINE.ingest(
        {
            "clipper": "tap",
            "post_url": "https://www.tiktok.com/@tap/video/9",
            "approved": True,
            "consent": True,
            "caption": "Lacy #Lacy",
        }
    )
    pick = run.ENGINE.pick_clip(cid, due_at=time.time() - 5)[0]
    links = run.ENGINE.links(pick)
    path = lambda u: u.replace("https://reposts.example", "")  # noqa: E731
    assert client.get(path(links["done"]).replace("s=", "s=x")).status_code == 404
    r = client.get(path(links["open"]), follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "https://www.tiktok.com/@tap/video/9"
    page = client.get(path(links["done"]))  # a GET (e.g. a link preview) never changes state
    assert page.status_code == 200 and "Mark as reposted" in page.text
    assert run.DB.row("select status from picks where id = ?", (pick,))["status"] == "scheduled"
    sig = links["done"].split("s=")[1]
    assert client.post(f"/done/{pick}", data={"s": sig}).status_code == 200
    assert run.DB.row("select state from clips where id = ?", (cid,))["state"] == "reposted"
    k = run.ENGINE.picks_url().split("k=")[1]
    assert client.get("/picks?k=wrong").status_code == 404
    assert client.get(f"/picks?k={k}").status_code == 200


def test_import_history_endpoint(app):
    client, _ = app
    r = client.post(
        "/api/import-reposts",
        data={"text": "https://www.tiktok.com/@old/video/1"},
        headers=admin(client),
    )
    assert r.status_code == 200 and r.json()["imported"] == 1


MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1024


def test_widget_file_and_signed_media(app):
    client, run = app
    r = client.post(
        "/api/submit",
        data={
            "clipper": "@f",
            "post_url": "https://www.tiktok.com/@f/video/42",
            "caption": "Lacy #Lacy",
            "consent": "true",
        },
        files={"file": ("clip.mp4", MP4, "video/mp4")},
    )
    assert r.status_code == 200
    path = run.DB.row("select file_path from clips where id = ?", (r.json()["id"],))["file_path"]
    url = run.ENGINE.media_url(path).replace("https://reposts.example", "")
    assert client.get(url).content == MP4
    assert client.get(url.replace("s=", "s=x")).status_code == 404


def test_approve_link(app):
    client, run = app
    run.DB.update_settings({"mode": "auto_post"})
    try:
        cid = run.ENGINE.ingest(
            {
                "clipper": "ap",
                "post_url": "https://www.tiktok.com/@ap/video/3",
                "approved": True,
                "consent": True,
            }
        )
        run.ENGINE.attach_file(cid, MP4)
        picks = run.ENGINE.pick_clip(cid, approved=False)
        link = run.ENGINE.links(picks[0])["approve"].replace("https://reposts.example", "")
        assert "Approve and post" in client.get(link).text
        assert (
            run.DB.row("select status from picks where id = ?", (picks[0],))["status"] == "awaiting"
        )
        assert client.post(link.split("?")[0], data={"s": link.split("s=")[1]}).status_code == 200
        assert {
            r["status"] for r in run.DB.rows("select status from picks where clip_id = ?", (cid,))
        } == {"scheduled"}
    finally:
        run.DB.update_settings({"mode": "one_tap"})
