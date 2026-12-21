"""Channel taste model.

Learns from the clips the creator's accounts already reposted (and,
optionally, the creator's own uploads) what performs there, then predicts
how a new clip would do. Targets are views relative to the channel's median, so a
score of 0 means "a typical post" and +1 means about 2.7x the median.
"""

import math
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from autorepost import features as F

MIN_POSTS = 8
LABELS = {
    "duration_s": "length",
    "caption_len": "caption text",
    "words": "words in the caption",
    "hashtags": "hashtags",
    "mentions": "@mentions",
    "question": "question-style captions",
    "exclaim": "exclamation",
    "caps_ratio": "capital letters",
    "hook_words": "hook words up front",
    "emoji": "emoji",
    "hour_sin": "posting-time shift",
    "hour_cos": "posting-time shift",
}


@dataclass
class TasteModel:
    """Ridge regression on caption and video features plus keyword lifts."""

    weights: list[float] = field(default_factory=list)
    mean: list[float] = field(default_factory=list)
    std: list[float] = field(default_factory=list)
    keyword_lift: dict[str, float] = field(default_factory=dict)
    best_hours: dict[str, list[int]] = field(default_factory=dict)
    trained_on: int = 0
    median_views: dict[str, float] = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        """True once enough channel history exists to make predictions."""
        return self.trained_on >= MIN_POSTS

    def predict(self, feats: dict, caption: str) -> float:
        """Predicted performance relative to the channel median (log scale)."""
        if not self.ready:
            return 0.0
        x = self._z(feats)
        base = float(np.dot(np.append(x, 1.0), np.array(self.weights)))
        words = set(F.tokens(caption))
        lift = sum(v for k, v in self.keyword_lift.items() if k in words)
        return base + 0.5 * lift

    def _z(self, feats: dict) -> np.ndarray:
        """Standardised feature vector, clipped so unusual clips cannot extrapolate wildly."""
        z = (np.array(F.vector(feats)) - np.array(self.mean)) / np.array(self.std)
        return np.clip(z, -2.5, 2.5)

    def explain(self, feats: dict, caption: str, top: int = 3) -> list[str]:
        """Plain-language reasons behind a prediction."""
        if not self.ready:
            return [
                f"Not enough repost history to learn from yet ({self.trained_on} of {MIN_POSTS})."
            ]
        x = self._z(feats)
        contrib = sorted(
            zip(F.NUMERIC, x, x * np.array(self.weights[:-1]), strict=True),
            key=lambda t: -abs(t[2]),
        )
        reasons = []
        contrib = [
            t for t in contrib if not t[0].startswith("hour_")
        ]  # timing is the scheduler's job
        for name, z, c in contrib[:top]:
            if abs(c) < 0.08 or abs(z) < 0.5:
                continue
            label = LABELS.get(name, name.replace("_", " "))
            countable = label in (
                "words in the caption",
                "hashtags",
                "@mentions",
                "hook words up front",
                "emoji",
            )
            side = "more" if z > 0 else ("fewer" if countable else "less")
            reasons.append(
                f"{side.capitalize()} {label} than usual, which {'helps' if c > 0 else 'hurts'} on this channel"
            )
        words = set(F.tokens(caption))
        hits = sorted(
            ((k, v) for k, v in self.keyword_lift.items() if k in words), key=lambda t: -abs(t[1])
        )
        reasons += [
            f'"{k}" {"overperforms" if v > 0 else "underperforms"} on the channel'
            for k, v in hits[:2]
        ]
        return reasons


def _relative(posts: list[dict]) -> list[float]:
    by_platform = defaultdict(list)
    for p in posts:
        by_platform[p["platform"]].append(math.log1p(p["views"]))
    med = {k: float(np.median(v)) for k, v in by_platform.items()}
    return [math.log1p(p["views"]) - med[p["platform"]] for p in posts]


def train(posts: list[dict], alpha: float = 3.0, min_keyword_posts: int = 3) -> TasteModel:
    """Fit the taste model on channel posts (dicts with caption, views, platform, posted_at, duration_s)."""
    model = TasteModel(trained_on=len(posts))
    if not posts:
        return model
    by_platform = defaultdict(list)
    for p in posts:
        by_platform[p["platform"]].append(p["views"])
    model.median_views = {k: float(np.median(v)) for k, v in by_platform.items()}
    y = np.array(_relative(posts))
    rows = []
    for p in posts:
        feats = {
            **F.text_features(p.get("caption", ""), p.get("posted_at")),
            "duration_s": p.get("duration_s"),
        }
        rows.append(F.vector(feats))
    X = np.array(rows)
    mean, std = X.mean(axis=0), X.std(axis=0)
    std[std == 0] = 1.0
    Xs = np.hstack([(X - mean) / std, np.ones((len(rows), 1))])
    reg = alpha * np.eye(Xs.shape[1])
    reg[-1, -1] = 0.0  # do not shrink the intercept
    w = np.linalg.solve(Xs.T @ Xs + reg, Xs.T @ y)
    model.weights, model.mean, model.std = w.tolist(), mean.tolist(), std.tolist()

    seen = defaultdict(list)
    for p, target in zip(posts, y, strict=True):
        for word in set(F.tokens(p.get("caption", ""))):
            if len(word) > 2 and word not in F.STOPWORDS:
                seen[word].append(target)
    overall = float(y.mean())
    model.keyword_lift = {
        word: round(float(np.mean(vals)) - overall, 3)
        for word, vals in seen.items()
        if min_keyword_posts <= len(vals) < len(posts) and abs(np.mean(vals) - overall) > 0.15
    }

    hours = defaultdict(lambda: defaultdict(list))
    for p, target in zip(posts, y, strict=True):
        if p.get("posted_at"):
            hours[p["platform"]][int(p["posted_at"] // 3600 % 24)].append(target)
    model.best_hours = {
        platform: [
            h
            for h, _ in sorted(
                ((h, np.mean(v)) for h, v in hrs.items() if len(v) >= 2), key=lambda t: -t[1]
            )[:4]
        ]
        for platform, hrs in hours.items()
    }
    return model
