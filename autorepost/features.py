"""Feature extraction from a caption, its posting time and (when known) the clip length."""

import math
import re
from datetime import UTC, datetime

HOOK_WORDS = {
    "bro", "crazy", "insane", "wait", "never", "when", "pov", "chat", "how", "why",
    "caught", "funniest", "lost", "got", "first", "finally", "real", "actually",
}  # fmt: skip
STOPWORDS = {
    "the", "and", "for", "with", "this", "that", "his", "her", "about", "after", "from",
    "into", "out", "you", "your", "are", "was", "has", "have", "just", "but", "not", "fyp",
}  # fmt: skip
NUMERIC = [
    "duration_s",
    "caption_len",
    "words",
    "hashtags",
    "mentions",
    "question",
    "exclaim",
    "caps_ratio",
    "hook_words",
    "emoji",
    "hour_sin",
    "hour_cos",
]
EMOJI = re.compile("[\U0001f300-\U0001faff\u2600-\u27bf]")
TOKEN = re.compile(r"[a-z0-9']+")


def tokens(text: str) -> list[str]:
    """Lower-case word tokens of a caption, hashtags and mentions stripped of symbols."""
    return TOKEN.findall((text or "").lower())


def text_features(caption: str, posted_at: float | None = None) -> dict:
    """Measurable properties of a caption and posting time."""
    caption = caption or ""
    words = tokens(caption)
    letters = [c for c in caption if c.isalpha()]
    hour = datetime.fromtimestamp(posted_at, UTC).hour if posted_at else 18
    return {
        "caption_len": len(caption),
        "words": len(words),
        "hashtags": caption.count("#"),
        "mentions": caption.count("@"),
        "question": int("?" in caption),
        "exclaim": int("!" in caption),
        "caps_ratio": round(sum(c.isupper() for c in letters) / len(letters), 3)
        if letters
        else 0.0,
        "hook_words": sum(w in HOOK_WORDS for w in words[:8]),
        "emoji": len(EMOJI.findall(caption)),
        "hour_sin": round(math.sin(2 * math.pi * hour / 24), 4),
        "hour_cos": round(math.cos(2 * math.pi * hour / 24), 4),
    }


def vector(feats: dict) -> list[float]:
    """Fixed-order numeric vector; missing values become neutral defaults."""
    defaults = {"duration_s": 30.0}
    return [
        float(feats.get(k) if feats.get(k) is not None else defaults.get(k, 0.0)) for k in NUMERIC
    ]
