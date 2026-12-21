"""Score approved clips for reposting.

Score (0-100) combines two signals:
  * channel fit (55%): how the taste model, trained on what the creator's accounts
    already reposted, expects the clip to do
  * momentum (45%): how the clip is doing on the clipper's own account
    (views per hour and engagement against the other approved clips)
Without enough repost history the score is momentum alone. A clip must also
pass the campaign rules, be on a platform the creator can repost from, and
not repeat something already reposted.
"""

import math
import re
import statistics
import time

from autorepost import features as F
from autorepost.model import TasteModel

REPOSTABLE = ("tiktok", "instagram")


def logistic(x: float) -> float:
    """Map any real number to 0..1."""
    return 1.0 / (1.0 + math.exp(-x))


def compliance(clip: dict, settings: dict) -> list[str]:
    """Return the campaign rules a clip breaks (empty list means it passes)."""
    problems = []
    caption = clip.get("caption") or ""
    name = settings["required_name"]
    if name.lower() not in caption.lower():
        problems.append(f"Caption does not mention {name}")
    if settings["required_hashtag"].lower() not in caption.lower():
        problems.append(f"Caption is missing {settings['required_hashtag']}")
    words = set(F.tokens(caption))
    bad = sorted(w for w in settings["blocked_words"] if w.lower() in words)
    if bad:
        problems.append("Possible negative framing: " + ", ".join(bad))
    duration = clip.get("duration_s")
    if duration and duration > settings["max_duration_s"]:
        problems.append(f"Longer than {settings['max_duration_s']} s")
    if not clip.get("approved"):
        problems.append("Not approved by the campaign yet")
    if not clip.get("consent"):
        problems.append("Clipper has not opted in to reposting")
    if settings.get("mode") == "auto_post":
        if not clip.get("file_path"):
            problems.append("Original file not uploaded yet (needed to post it automatically)")
    elif clip.get("platform") not in REPOSTABLE:
        problems.append("Only TikTok and Instagram posts can be reposted")
    return problems


def momentum(clip: dict, peers: list[dict], now: float | None = None) -> tuple[float, list[str]]:
    """Clip performance on the clipper's account relative to other approved clips (0..1)."""
    now = now or time.time()

    def vph(c: dict) -> float:
        hours = max(1.0, (now - (c.get("posted_at") or now)) / 3600)
        return c.get("views", 0) / hours

    def engagement(c: dict) -> float:
        views = max(1, c.get("views", 0))
        return (c.get("likes", 0) + 2 * c.get("comments", 0) + 3 * c.get("shares", 0)) / views

    pool = [p for p in peers if p.get("views")] or [clip]
    med_vph = statistics.median(vph(p) for p in pool) or 1.0
    med_eng = statistics.median(engagement(p) for p in pool) or 1e-6
    r_vph = math.log((vph(clip) + 1) / (med_vph + 1))
    r_eng = math.log((engagement(clip) + 1e-6) / (med_eng + 1e-6))
    value = logistic(0.9 * r_vph + 0.6 * r_eng)
    reasons = []
    if r_vph > 0.7:
        reasons.append(f"{vph(clip):,.0f} views/hour, {math.exp(r_vph):.1f}x the campaign median")
    if r_eng > 0.4:
        reasons.append("Engagement well above other approved clips")
    if r_vph < -0.7:
        reasons.append("Slower than most approved clips")
    return value, reasons


def score_clip(
    clip: dict, feats: dict, model: TasteModel, peers: list[dict], settings: dict
) -> dict:
    """Score one clip and return the breakdown."""
    caption = clip.get("caption", "")
    fit = logistic(1.4 * model.predict(feats, caption))
    mom, mom_reasons = momentum(clip, peers)
    w_fit = 0.55 if model.ready else 0.0
    total = 100 * (w_fit * fit + (1 - w_fit) * mom)
    problems = compliance(clip, settings)
    return {
        "score": round(total, 1),
        "channel_fit": round(100 * fit, 1) if model.ready else None,
        "momentum": round(100 * mom, 1),
        "eligible": not problems,
        "problems": problems,
        "reasons": model.explain(feats, caption) + mom_reasons,
    }


# --- duplicates ---------------------------------------------------------------------------
def similar_caption(a: str, b: str, ignore: set[str] | frozenset = frozenset()) -> float:
    """Jaccard similarity of caption word sets (0..1), ignoring the creator's name and filler words."""
    skip = set(ignore) | F.STOPWORDS
    sa, sb = set(F.tokens(a)) - skip, set(F.tokens(b)) - skip
    return len(sa & sb) / len(sa | sb) if sa and sb else 0.0


def is_duplicate(
    clip: dict, reposted: list[dict], ignore: set[str] | frozenset = frozenset()
) -> str | None:
    """Return why a clip repeats something already reposted, or None."""
    for other in reposted:
        if other.get("id") == clip.get("id"):
            continue
        if clip.get("post_url") and clip["post_url"] == other.get("post_url"):
            return "This post was already reposted"
        if similar_caption(clip.get("caption", ""), other.get("caption", ""), ignore) >= 0.7:
            who = f"@{other['clipper']}'s clip" if other.get("clipper") else "a clip"
            return f"Same moment as {who} already reposted"
    return None


def clean_hook(caption: str) -> str:
    """First line of a caption without hashtags or mentions, used as the hook of a new post."""
    first = (caption or "").strip().splitlines()[0] if (caption or "").strip() else ""
    return re.sub(r"\s+", " ", re.sub(r"[#@]\w+", "", first)).strip()
