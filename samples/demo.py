"""Build a demo database with invented repost history and clip submissions.

    python samples/demo.py
    AUTOREPOST_DB=data/demo.db python run.py

Every handle, caption and number here is made up. Links point at example.com.
"""

import os
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from autorepost.db import Database  # noqa: E402
from autorepost.engine import Engine  # noqa: E402

HOUR, DAY = 3600, 86400
HOOKS = [
    ("Lacy goes insane after the clutch #Lacy", 2.4),
    ("Chat could not believe this Lacy moment #Lacy", 2.0),
    ("Lacy rage quits again #Lacy", 1.8),
    ("POV: Lacy finally wins #Lacy #fyp", 1.6),
    ("Lacy reacts to his old clips #Lacy", 0.8),
    ("Lacy talks about his week #Lacy", 0.5),
    ("Lacy reads donations #Lacy", 0.4),
    ("Lacy cooking stream highlights #Lacy", 0.6),
]
CLIPS = [
    (
        "demo_dailymoments",
        "tiktok",
        "Lacy can't stop laughing at chat 😭 #Lacy",
        310_000,
        27_000,
        5,
        True,
        True,
    ),
    (
        "demo_reelslacy",
        "instagram",
        "POV: Lacy rage quits again #Lacy #fyp",
        150_000,
        12_500,
        6,
        True,
        True,
    ),
    (
        "demo_lacyclips",
        "tiktok",
        "Lacy goes insane in the final round, chat explodes #Lacy",
        820_000,
        66_000,
        4,
        True,
        True,
    ),
    (
        "demo_slowburn",
        "tiktok",
        "Lacy reads donations for an hour #Lacy",
        9_000,
        300,
        20,
        True,
        True,
    ),
    (
        "demo_pending",
        "tiktok",
        "Lacy finally wins the tournament #Lacy",
        95_000,
        8_000,
        3,
        False,
        True,
    ),
    (
        "demo_newclipper",
        "instagram",
        "funniest stream moment of the week",
        40_000,
        2_100,
        8,
        True,
        True,
    ),
    ("demo_shorts", "youtube", "Lacy goes insane #Lacy", 70_000, 5_000, 6, True, True),
]


def main() -> None:
    path = ROOT / "data" / "demo.db"
    path.unlink(missing_ok=True)
    os.environ.setdefault("PUBLIC_BASE_URL", "http://127.0.0.1:8120")
    engine = Engine(Database(path), data_dir=ROOT / "data")
    rnd = random.Random(7)
    for i in range(60):
        caption, strength = HOOKS[i % len(HOOKS)]
        platform = "tiktok" if i % 3 else "instagram"
        hour = (
            rnd.choice([16, 18, 19, 21, 22, 23, 2]) if strength > 1 else rnd.choice([9, 11, 13, 15])
        )
        when = time.time() - (i + 3) * DAY
        when = when - when % DAY + hour * HOUR
        engine.store_channel_post(
            {
                "id": f"demo:{i}",
                "kind": "repost",
                "platform": platform,
                "caption": caption,
                "views": int(120_000 * strength * rnd.uniform(0.6, 1.4)),
                "posted_at": when,
                "permalink": f"https://example.com/repost/{i}",
            }
        )
    engine.retrain()
    mode = os.environ.get("DEMO_MODE", "auto_post")
    engine.db.update_settings({"mode": mode, "require_approval": mode == "auto_post"})
    fake_mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 4096  # placeholder bytes, not a real video
    for handle, platform, caption, views, likes, hours, approved, consent in CLIPS:
        cid = engine.ingest(
            {
                "clipper": handle,
                "platform": platform,
                "post_url": f"https://example.com/{platform}/{handle}",
                "caption": caption,
                "views": views,
                "likes": likes,
                "comments": likes // 12,
                "shares": likes // 20,
                "posted_at": time.time() - hours * HOUR,
                "approved": approved,
                "consent": consent,
            }
        )
        if handle != "demo_newclipper":
            engine.attach_file(cid, fake_mp4)
    engine.score_all()
    best = engine.db.row("select id from clips where state = 'scored' order by score desc")
    pick = engine.pick_clip(best["id"], due_at=time.time() - 60, approved=mode != "auto_post")[0]
    second = engine.db.row("select id from clips where state = 'scored' order by score desc")
    engine.pick_clip(second["id"])
    for c in engine.db.rows(
        "select clipper, platform, score, state from clips order by score desc"
    ):
        print(f"{c['clipper']:<18} {c['platform']:<10} {c['score']:>5.1f}  {c['state']}")
    print("due pick:", pick, "| learned from", engine.learned_from)


if __name__ == "__main__":
    main()
