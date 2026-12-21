"""Opt-in native repost worker. Run on a trusted host with a display."""

import argparse
import json
import os
import re
import time
from urllib.parse import urlsplit

from autorepost import scoring
from autorepost.db import Database
from autorepost.engine import Engine

PATHS = {
    "tiktok": r"/@[\w.]+/video/[0-9]+",
    "instagram": r"/(?:p|reel)/[A-Za-z0-9_-]+",
}


def original(platform, url):
    parts = urlsplit(url)
    domain = platform + ".com"
    path = parts.path.rstrip("/")
    if (
        parts.scheme != "https"
        or parts.netloc not in (domain, "www." + domain)
        or not re.fullmatch(PATHS[platform], path, re.ASCII)
    ):
        raise ValueError("Expected a direct original post URL")
    return "https://www." + domain + path


def verify(page, platform, handle, target):
    if original(platform, page.url) != target:
        raise ValueError("Unexpected post")
    verify_account(page, platform, handle)


def verify_account(page, platform, handle):
    if platform == "instagram":
        profile = page.locator('a:has(img[alt*="profile picture" i])').filter(
            has_text=re.compile(r"^\s*Profile\s*$", re.I)
        )
        expected = "/" + handle
    else:
        profile = page.locator('a[data-e2e="nav-profile"], a:has([data-e2e="nav-profile"])')
        expected = "/@" + handle
    href = profile.get_attribute("href", timeout=4000) or ""
    if href.rstrip("/").lower() not in (expected, "https://www." + platform + ".com" + expected):
        raise ValueError("Account mismatch")


def repost(page, platform, handle, target, claim):
    page.goto(target, wait_until="domcontentloaded")
    verify(page, platform, handle, target)
    if platform == "instagram":
        root = page.locator("article:visible")
        if root.count() != 1:
            raise ValueError("Ambiguous post")
    else:
        root = page
        share = page.locator('[data-e2e="share-icon"]:visible')
        if share.count() != 1:
            raise ValueError("Ambiguous video")
        share.hover()
    undo = root.locator(
        '[aria-label="Remove repost" i]:visible, [aria-label="Undo repost" i]:visible'
    ).or_(root.get_by_text(re.compile(r"^(Remove|Undo) repost$", re.I)))
    button = root.locator('[aria-label="Repost" i]:visible').or_(
        root.get_by_text(re.compile(r"^Repost$", re.I))
    )
    button.wait_for(state="visible", timeout=4000)
    if undo.count() or button.count() != 1:
        raise ValueError("Missing or ambiguous action")
    verify(page, platform, handle, target)
    if not claim():
        return False
    button.click(timeout=3000)
    undo.first.wait_for(state="visible", timeout=5000)
    verify(page, platform, handle, target)
    return True


def eligible(engine, platform, pick):
    settings = engine.db.settings()
    clip = engine.db.row("select * from clips where id=?", (pick["clip_id"],))
    return (
        clip
        and clip["state"] == "picked"
        and clip["platform"] == platform
        and clip["post_url"] == pick["post_url"]
        and clip["score"] is not None
        and clip["score"] >= settings["threshold"]
        and json.loads(clip["score_detail"] or "{}").get("eligible") is True
        and not scoring.compliance(clip, settings)
        and not pick.get("remote_id")
    )


def process(engine, page, platform, handle, pick):
    if not eligible(engine, platform, pick):
        return
    target = original(platform, pick["post_url"])

    def claim():
        if not eligible(engine, platform, pick):
            return False
        cursor = engine.db.execute(
            "update picks set status='review', updated_at=? where id=? and platform=? "
            "and status='scheduled' and due_at<=? and exists (select 1 from clips c "
            "where c.id=picks.clip_id and c.platform=picks.platform and c.approved=1 "
            "and c.consent=1 and c.state='picked' and c.post_url=?)",
            (time.time(), pick["id"], platform, time.time(), pick["post_url"]),
        )
        return cursor.rowcount == 1

    if repost(page, platform, handle, target, claim):
        engine.complete_pick(pick["id"])
        print("Confirmed native repost", pick["id"], flush=True)


def main():
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=PATHS)
    parser.add_argument("account")
    args = parser.parse_args()
    handle = args.account.removeprefix("@").lower()
    if not re.fullmatch(r"[a-z0-9_.]{1,30}", handle):
        parser.error("Provide a single account handle")
    engine = Engine(Database(os.environ.get("AUTOREPOST_DB", "data/autorepost.db")))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False)
        page = browser.new_page(locale="en-US")
        page.set_default_timeout(6000)
        page.goto("https://www." + args.platform + ".com/")
        prompt = f"Sign in as @{handle}. Type @{handle} to enable scheduled reposts: "
        if input(prompt) != "@" + handle:
            return
        while not page.is_closed():
            for pick in engine.due_picks():
                if pick["platform"] == args.platform and pick["status"] == "scheduled":
                    try:
                        process(engine, page, args.platform, handle, pick)
                    except Exception as exc:
                        print("Stopped. Check pick", pick["id"], type(exc).__name__)
                        return
            time.sleep(30)


if __name__ == "__main__":
    main()
