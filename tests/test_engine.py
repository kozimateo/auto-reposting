import hashlib
import hmac
import json
import random
import time

import pytest

from autorepost import engine as E
from autorepost import features as F
from autorepost import http, notify
from autorepost import model as M
from autorepost import scoring as S
from autorepost.db import Database
from autorepost.platforms import instagram, tiktok

DAY = 86400


class FakeTransport:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, method, url, headers, data):
        self.calls.append((method, url, headers, data))
        for key, response in self.routes:
            if key in url:
                return 200, json.dumps(response).encode()
        return 404, b'{"error":"no route"}'


@pytest.fixture
def engine(tmp_path, monkeypatch):
    for key in ("DISCORD_WEBHOOK_URL", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://reposts.example")
    return E.Engine(Database(":memory:"), data_dir=tmp_path)


@pytest.fixture
def transport():
    fake = FakeTransport([("discord", {}), ("telegram", {"ok": True})])
    http.set_transport(fake)
    yield fake
    http.set_transport(None)


def repost_history(n=40, seed=1):
    rnd = random.Random(seed)
    rows = []
    for i in range(n):
        hype = i % 2 == 0
        caption = (
            "Lacy goes insane on stream #Lacy" if hype else "Lacy talks about his day #Lacy"
        ) + f" {i}"
        rows.append(
            {
                "id": f"rh:{i}",
                "kind": "repost",
                "platform": "tiktok",
                "caption": caption,
                "views": int((900_000 if hype else 200_000) * rnd.uniform(0.7, 1.3)),
                "posted_at": time.time() - (i + 3) * DAY,
                "duration_s": 25,
            }
        )
    return rows


def clip(**kw):
    base = {
        "clipper": "someone",
        "platform": "tiktok",
        "post_url": f"https://www.tiktok.com/@someone/video/{random.random()}",
        "caption": "Lacy goes insane on stream #Lacy",
        "views": 50_000,
        "likes": 4_000,
        "posted_at": time.time() - 3600 * 5,
        "approved": True,
        "consent": True,
    }
    return base | kw


def test_text_features():
    f = F.text_features("POV: Lacy loses it?! #Lacy @clipper", posted_at=0)
    assert f["hashtags"] == 1 and f["mentions"] == 1 and f["question"] == 1 and f["hook_words"] >= 1


def test_model_learns_from_reposts(engine):
    for row in repost_history():
        engine.store_channel_post(row)
    engine.retrain()
    m = engine.model
    assert m.ready and engine.learned_from["reposts"] == 40
    assert m.keyword_lift.get("insane", 0) > 0 > m.keyword_lift.get("day", 0)
    hype = m.predict(F.text_features("Lacy goes insane #Lacy"), "Lacy goes insane #Lacy")
    calm = m.predict(
        F.text_features("Lacy talks about his day #Lacy"), "Lacy talks about his day #Lacy"
    )
    assert hype > calm
    assert any(
        "insane" in r
        for r in m.explain(F.text_features("Lacy goes insane #Lacy"), "Lacy goes insane #Lacy")
    )


def test_fresh_reposts_are_not_learned_yet(engine):
    for row in repost_history(10):
        engine.store_channel_post(row | {"posted_at": time.time() - 3600})
    engine.retrain()
    assert engine.learned_from["reposts"] == 0 and not engine.model.ready


def test_model_needs_history():
    m = M.train([])
    assert not m.ready and m.predict({}, "x") == 0.0


def test_compliance_rules(engine):
    settings = engine.db.settings()
    assert S.compliance(clip(), settings) == []
    problems = S.compliance(
        clip(caption="he got exposed lol", approved=False, consent=False, platform="youtube"),
        settings,
    )
    text = " ".join(problems)
    for expected in (
        "mention Lacy",
        "#Lacy",
        "exposed",
        "Not approved",
        "opted in",
        "TikTok and Instagram",
    ):
        assert expected in text


def test_momentum_ranks_faster_clip_higher():
    fast, slow = clip(views=500_000), clip(views=5_000)
    peers = [fast, slow, clip(views=50_000)]
    assert S.momentum(fast, peers)[0] > S.momentum(slow, peers)[0]


def test_duplicates():
    done = [
        {
            "id": 1,
            "clipper": "a",
            "post_url": "https://x/1",
            "caption": "Lacy screams at the chat in ranked #Lacy",
        }
    ]
    assert S.is_duplicate({"id": 2, "post_url": "https://x/1", "caption": ""}, done)
    assert S.is_duplicate(
        {"id": 2, "post_url": "https://x/2", "caption": "Lacy screams at the chat in ranked"},
        done,
        {"lacy"},
    )
    assert (
        S.is_duplicate(
            {"id": 2, "post_url": "https://x/3", "caption": "Lacy wins a game #Lacy"}, done
        )
        is None
    )


def test_full_cycle_pick_prompt_repost_learn(engine, transport, monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.com/api/webhooks/1/x")
    engine.db.update_settings({"autopilot": True, "threshold": 0, "min_gap_minutes": 0})
    good = engine.ingest(clip(clipper="fastclipper", views=900_000))
    engine.ingest(clip(clipper="other", views=1_000))
    engine.ingest(clip(clipper="yt", platform="youtube", post_url="https://youtube.com/shorts/1"))
    engine.score_all()
    assert engine.db.row("select state from clips where clipper = 'yt'")["state"] == "held"
    picked = engine.autopilot()
    assert len(picked) == 2
    engine.db.execute("update picks set due_at = ?", (time.time() - 1,))
    sent = engine.notify_due()
    assert len(sent) == 2 and len(transport.calls) == 2
    message = json.loads(transport.calls[0][3])["content"]
    assert "Tap Share, then Repost" in message and "<https://reposts.example/open/" in message
    assert engine.notify_due() == []  # never prompts twice

    pick_id = engine.db.row("select id from picks where clip_id = ?", (good,))["id"]
    assert engine.open_pick(pick_id).startswith("https://www.tiktok.com/")
    engine.complete_pick(pick_id)
    row = engine.db.row("select * from clips where id = ?", (good,))
    assert row["state"] == "reposted" and row["views_at_repost"] == 900_000
    engine.ingest(
        {
            "clipper": "fastclipper",
            "platform": "tiktok",
            "post_url": row["post_url"],
            "views": 1_400_000,
        }
    )
    history = engine.db.row("select * from channel_posts where id = ?", (f"rp:{good}",))
    assert history["kind"] == "repost" and history["views"] == 500_000
    assert engine.db.row("select approved from clips where id = ?", (good,))["approved"] == 1


def test_daily_cap_and_gap(engine):
    engine.db.update_settings({"daily_cap": {"tiktok": 2, "instagram": 2}, "min_gap_minutes": 120})
    times = []
    for i in range(4):
        cid = engine.ingest(clip(post_url=f"https://www.tiktok.com/@a/video/{i}"))
        times.append(
            engine.db.row("select due_at from picks where id = ?", (engine.pick_clip(cid)[0],))[
                "due_at"
            ]
        )
    times.sort()
    assert all(b - a >= 7200 for a, b in zip(times, times[1:], strict=False))
    days = {}
    for t in times:
        day = time.strftime("%Y-%m-%d", time.gmtime(t))
        days[day] = days.get(day, 0) + 1
    assert max(days.values()) <= 2


def test_pick_requires_consent_and_repostable_platform(engine):
    no_consent = engine.ingest(clip(consent=False))
    youtube = engine.ingest(clip(platform="youtube", post_url="https://youtube.com/shorts/9"))
    with pytest.raises(ValueError):
        engine.pick_clip(no_consent)
    with pytest.raises(ValueError):
        engine.pick_clip(youtube)


def test_ingest_update_keeps_fields_it_does_not_carry(engine):
    cid = engine.ingest(clip(post_url="https://www.tiktok.com/@a/video/77"))
    engine.ingest({"clipper": "a", "post_url": "https://www.tiktok.com/@a/video/77", "views": 99})
    row = engine.db.row("select * from clips where id = ?", (cid,))
    assert (
        row["views"] == 99
        and row["approved"] == 1
        and row["consent"] == 1
        and row["platform"] == "tiktok"
    )


def test_import_reposts_from_links_and_csv(engine):
    known = engine.ingest(clip(post_url="https://www.tiktok.com/@a/video/1"))
    n = engine.import_reposts(
        "https://www.tiktok.com/@a/video/1\nnot a link\nhttps://www.instagram.com/reel/abc/\n"
    )
    assert n == 2
    assert engine.db.row("select state from clips where id = ?", (known,))["state"] == "reposted"
    csv_text = "post_url,caption,views,views_at_repost,reposted_at\nhttps://www.tiktok.com/@b/video/2,Lacy rage #Lacy,5000,1000,2026-01-01T12:00:00Z\n"
    assert engine.import_reposts(csv_text) == 1
    row = engine.db.row(
        "select * from channel_posts where permalink = 'https://www.tiktok.com/@b/video/2'"
    )
    assert row["views"] == 4000 and row["kind"] == "repost"


def test_tokens_are_encrypted(engine):
    engine.save_connection(
        "tiktok", {"access_token": "secret-token", "expires_at": time.time() + 9999}, "lacy"
    )
    stored = engine.db.row("select secret from connections")["secret"]
    assert (
        "secret-token" not in stored and engine.tokens("tiktok")["access_token"] == "secret-token"
    )


def test_signed_links(engine):
    links = engine.links(5)
    sig = links["done"].split("s=")[1]
    assert (
        engine.check("done:5", sig)
        and not engine.check("done:6", sig)
        and not engine.check("done:5", "")
    )


def test_webhook_signature():
    body, ts = b'{"a":1}', str(int(time.time()))
    sig = hmac.new(b"s3cret", f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    assert E.verify_webhook("s3cret", body, "sha256=" + sig, ts)
    assert not E.verify_webhook("s3cret", body + b"x", sig, ts)
    assert not E.verify_webhook("s3cret", body, sig, str(int(time.time()) - 3600))


def test_telegram_prompt_has_no_preview(monkeypatch, transport):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    assert notify.send("hi https://x.example") == ["telegram"]
    body = json.loads(transport.calls[0][3])
    assert body["chat_id"] == "42" and body["disable_web_page_preview"] is True


def test_tiktok_list_videos_maps_stats():
    fake = FakeTransport([("video/list", {"data": {"has_more": False, "videos": [
        {"id": "7", "video_description": "Lacy #Lacy", "view_count": 1000, "like_count": 50, "create_time": 1}
    ]}})])  # fmt: skip
    http.set_transport(fake)
    try:
        posts = tiktok.list_videos("tok")
    finally:
        http.set_transport(None)
    assert posts[0]["id"] == "tt:7" and posts[0]["views"] == 1000


MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048


def connect_both(engine):
    far = time.time() + 99_999
    engine.save_connection("tiktok", {"access_token": "tt", "expires_at": far}, "lacy")
    engine.save_connection(
        "instagram", {"access_token": "ig", "user_id": "123", "expires_at": far}, "lacy"
    )


def publish_transport():
    fake = FakeTransport(
        [
            (
                "creator_info",
                {"data": {"privacy_level_options": ["PUBLIC_TO_EVERYONE", "SELF_ONLY"]}},
            ),
            (
                "video/init",
                {"data": {"publish_id": "tt_pub_1", "upload_url": "https://upload.example/u"}},
            ),
            ("upload.example", {}),
            ("/media_publish", {"id": "ig_media_1"}),
            ("/123/media", {"id": "c1"}),
            ("/c1", {"status_code": "FINISHED"}),
        ]
    )
    http.set_transport(fake)
    return fake


def test_auto_post_is_fully_automatic(engine):
    engine.db.update_settings(
        {"mode": "auto_post", "autopilot": True, "threshold": 0, "min_gap_minutes": 0}
    )
    connect_both(engine)
    cid = engine.ingest(clip(clipper="autoclipper", caption="Lacy loses it in ranked #Lacy"))
    engine.attach_file(cid, MP4, "clip.mp4")
    fake = publish_transport()
    try:
        engine.score_all()
        picks = engine.autopilot()
        assert len(picks) == 2  # one new post per platform
        engine.db.execute("update picks set due_at = ?", (time.time() - 1,))
        results = engine.publish_due()
    finally:
        http.set_transport(None)
    assert sorted(r["remote_id"] for r in results) == ["ig_media_1", "tt_pub_1"]
    assert engine.db.row("select state from clips where id = ?", (cid,))["state"] == "reposted"
    init = json.loads(next(c[3] for c in fake.calls if "video/init" in c[1]))
    assert init["post_info"]["privacy_level"] == "PUBLIC_TO_EVERYONE"
    assert (
        "clip by @autoclipper" in init["post_info"]["title"]
        and "#Lacy" in init["post_info"]["title"]
    )
    container = json.loads(
        next(c[3] for c in fake.calls if c[1].split("?")[0].endswith("/123/media"))
    )
    assert container["media_type"] == "REELS" and "/media/clip-" in container["video_url"]
    assert engine.publish_due() == []  # nothing posts twice


def test_auto_post_waits_for_approval(engine, transport, monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.com/api/webhooks/1/x")
    engine.db.update_settings(
        {
            "mode": "auto_post",
            "autopilot": True,
            "require_approval": True,
            "threshold": 0,
            "min_gap_minutes": 0,
        }
    )
    cid = engine.ingest(clip())
    engine.attach_file(cid, MP4)
    engine.score_all()
    picks = engine.autopilot()
    assert {r["status"] for r in engine.db.rows("select status from picks")} == {"awaiting"}
    prompt = json.loads(transport.calls[0][3])["content"]
    assert "Approve to post" in prompt and "/approve/" in prompt
    engine.db.execute("update picks set due_at = ?", (time.time() - 1,))
    assert engine.publish_due() == []  # held until approved
    engine.approve_pick(picks[0])
    assert {r["status"] for r in engine.db.rows("select status from picks")} == {"scheduled"}


def test_auto_post_needs_the_file_and_records_failures(engine):
    engine.db.update_settings({"mode": "auto_post"})
    cid = engine.ingest(clip())
    engine.score_all()
    detail = json.loads(
        engine.db.row("select score_detail from clips where id = ?", (cid,))["score_detail"]
    )
    assert any("Original file" in p for p in detail["problems"])
    with pytest.raises(ValueError):
        engine.pick_clip(cid)
    engine.attach_file(cid, MP4)
    engine.pick_clip(cid, due_at=time.time() - 1)
    results = engine.publish_due()  # no accounts connected
    assert all(r["status"] == "failed" for r in results)
    assert "not connected" in engine.db.row("select error from picks")["error"]


def test_attach_file_rejects_non_video(engine):
    cid = engine.ingest(clip())
    with pytest.raises(ValueError):
        engine.attach_file(cid, b"<html>not a video</html>")


def test_tiktok_publish_uploads_in_chunks(tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"0" * 23_000_000)
    fake = FakeTransport([
        ("creator_info", {"data": {"privacy_level_options": ["MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"]}}),
        ("video/init", {"data": {"publish_id": "p1", "upload_url": "https://upload.example/u"}}),
        ("upload.example", {}),
    ])  # fmt: skip
    http.set_transport(fake)
    try:
        assert tiktok.publish("tok", str(video), "Lacy #Lacy") == "p1"
    finally:
        http.set_transport(None)
    init = json.loads(next(c[3] for c in fake.calls if "video/init" in c[1]))
    assert init["post_info"]["privacy_level"] == "MUTUAL_FOLLOW_FRIENDS"
    assert init["source_info"]["total_chunk_count"] == 2
    puts = [c for c in fake.calls if c[0] == "PUT"]
    assert [p[2]["Content-Range"] for p in puts] == [
        "bytes 0-9999999/23000000",
        "bytes 10000000-22999999/23000000",
    ]


def test_instagram_publish_waits_for_container():
    states = iter(["IN_PROGRESS", "FINISHED"])

    class Polling(FakeTransport):
        def __call__(self, method, url, headers, data):
            if "/c1" in url:
                self.calls.append((method, url, headers, data))
                return 200, json.dumps({"status_code": next(states)}).encode()
            return super().__call__(method, url, headers, data)

    fake = Polling([("/media_publish", {"id": "ig_media_1"}), ("/123/media", {"id": "c1"})])
    http.set_transport(fake)
    try:
        assert (
            instagram.publish("tok", "123", "https://x/v.mp4", "Lacy #Lacy", poll_s=0)
            == "ig_media_1"
        )
    finally:
        http.set_transport(None)
