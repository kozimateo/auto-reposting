"""The pipeline: take in approved clips, learn from past reposts, score, schedule and prompt.

TikTok and Instagram expose no API for the Repost button, so the last step is a
prompt to the account team: the clip opens in the app, they tap Repost, and the
done link records it. Everything before and after that tap is automatic.
"""

import base64
import csv
import hashlib
import hmac
import io
import json
import logging
import os
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.fernet import Fernet

from autorepost import features as F
from autorepost import model as M
from autorepost import notify
from autorepost import scoring as S
from autorepost.db import Database, now
from autorepost.platforms import instagram, tiktok

log = logging.getLogger("autorepost")
PLATFORMS = ("tiktok", "instagram")
DEFAULT_HOURS = [15, 18, 21, 23]


def _truthy(value) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "approved", "y")


def _timestamp(value) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, int | float):
        return float(value)
    text = str(value).strip()
    if text.replace(".", "", 1).isdigit():
        return float(text)
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def platform_of(url: str) -> str:
    """Guess the platform from a post URL."""
    url = url.lower()
    if "tiktok.com" in url:
        return "tiktok"
    if "instagram.com" in url:
        return "instagram"
    if "youtube.com" in url or "youtu.be" in url:
        return "youtube"
    if "x.com" in url or "twitter.com" in url:
        return "x"
    return ""


class Engine:
    """Everything the web app and the background worker call."""

    def __init__(self, db: Database, data_dir: str | Path = "data") -> None:
        self.db = db
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        key = os.environ.get("AUTOREPOST_SECRET_KEY") or self._local_key()
        self.fernet = Fernet(key)
        self.signing_key = hashlib.sha256(key.encode() if isinstance(key, str) else key).digest()
        self.base_url = os.environ.get("PUBLIC_BASE_URL", "http://127.0.0.1:8120").rstrip("/")
        self.model = M.TasteModel()
        self.learned_from = {"reposts": 0, "own": 0}
        self._stop = threading.Event()
        self.retrain()

    def _local_key(self) -> bytes:
        path = self.data_dir / "secret.key"
        if not path.exists():
            path.write_bytes(Fernet.generate_key())
            path.chmod(0o600)
        return path.read_bytes()

    # --- signing ----------------------------------------------------------------------------
    def sign(self, message: str) -> str:
        """HMAC-SHA256 of a message with the app key, URL-safe."""
        digest = hmac.new(self.signing_key, message.encode(), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest).decode().rstrip("=")[:32]

    def check(self, message: str, signature: str) -> bool:
        """Constant-time check of a signature made by :meth:`sign`."""
        return bool(signature) and hmac.compare_digest(self.sign(message), signature)

    def links(self, pick_id: int) -> dict:
        """Signed one-tap links for a pick: open the clip, mark it done, skip or approve it."""
        return {
            action: f"{self.base_url}/{action}/{pick_id}?s={self.sign(f'{action}:{pick_id}')}"
            for action in ("open", "done", "skip", "approve")
        }

    def picks_url(self) -> str:
        """Signed URL of the phone page that lists today's reposts."""
        return f"{self.base_url}/picks?k={self.sign('picks')}"

    # --- connections ------------------------------------------------------------------------
    def save_connection(self, platform: str, tokens: dict, account: str = "") -> None:
        """Store OAuth tokens for a platform, encrypted at rest."""
        secret = self.fernet.encrypt(json.dumps(tokens).encode()).decode()
        self.db.execute(
            "insert into connections(platform, account, secret, expires_at, updated_at) values(?,?,?,?,?) "
            "on conflict(platform) do update set account=excluded.account, secret=excluded.secret, "
            "expires_at=excluded.expires_at, updated_at=excluded.updated_at",
            (platform, account, secret, tokens.get("expires_at"), now()),
        )

    def tokens(self, platform: str) -> dict | None:
        """Return valid tokens for a platform, refreshing them when they are about to expire."""
        row = self.db.row("select * from connections where platform = ?", (platform,))
        if not row:
            return None
        tokens = json.loads(self.fernet.decrypt(row["secret"].encode()))
        if tokens.get("expires_at") and tokens["expires_at"] < now() + 600:
            if platform == "tiktok" and tokens.get("refresh_token"):
                tokens = {**tokens, **tiktok.refresh(tokens["refresh_token"])}
            elif platform == "instagram":
                tokens = {**tokens, **instagram.refresh(tokens["access_token"])}
            self.save_connection(platform, tokens, row["account"] or "")
        return tokens

    def connections(self) -> dict:
        """Which platforms are connected, without secrets."""
        rows = {r["platform"]: r for r in self.db.rows("select platform, account from connections")}
        return {
            p: {"connected": p in rows, "account": rows.get(p, {}).get("account")}
            for p in PLATFORMS
        }

    def disconnect(self, platform: str) -> None:
        """Forget a platform's tokens."""
        self.db.execute("delete from connections where platform = ?", (platform,))

    # --- ingest -----------------------------------------------------------------------------
    def ingest(self, item: dict) -> int:
        """Insert or update one clip submission and return its id."""
        if item.get("post_url") and not item.get("platform"):
            item = {**item, "platform": platform_of(item["post_url"])}
        missing = [k for k in ("clipper", "platform", "post_url") if not item.get(k)]
        if missing:
            raise ValueError("Missing fields: " + ", ".join(missing))
        if not str(item["post_url"]).startswith("https://"):
            raise ValueError("post_url must be an https link")
        settings = self.db.settings()
        external = (
            item.get("external_id") or hashlib.sha1(item["post_url"].encode()).hexdigest()[:16]
        )
        values = {
            "external_id": str(external),
            "campaign": item.get("campaign") or settings["campaign"],
            "clipper": str(item["clipper"]).strip().lstrip("@")[:60],
            "platform": str(item["platform"]).lower(),
            "post_url": item["post_url"],
            "caption": str(item.get("caption") or "")[:2200],
            "duration_s": float(item["duration_s"]) if item.get("duration_s") else None,
            "views": int(item.get("views") or 0),
            "likes": int(item.get("likes") or 0),
            "comments": int(item.get("comments") or 0),
            "shares": int(item.get("shares") or 0),
            "posted_at": _timestamp(item.get("posted_at")),
            "approved": int(_truthy(item.get("approved", False))),
            "consent": int(_truthy(item.get("consent", False))),
        }
        existing = self.db.row("select * from clips where external_id = ?", (str(external),))
        if not existing:
            cols = [*values, "created_at"]
            return self.db.execute(
                f"insert into clips({', '.join(cols)}) values({', '.join(':' + c for c in cols)})",
                {**values, "created_at": now()},
            ).lastrowid
        for key in values:
            source = "external_id" if key == "external_id" else key
            if source not in item or (key == "posted_at" and not values[key]):
                values[key] = existing[key]  # updates only touch the fields they carry
        values["consent"] = int(values["consent"] or existing["consent"])  # opt-ins stick
        sets = ", ".join(f"{k} = :{k}" for k in values if k != "external_id")
        self.db.execute(f"update clips set {sets} where id = :id", {**values, "id": existing["id"]})
        if existing["state"] == "reposted":
            self._update_repost_history(existing["id"])
        return existing["id"]

    def ingest_csv(self, text: str) -> int:
        """Import submissions from a CSV export (column names match the ingest fields)."""
        count = 0
        for row in csv.DictReader(io.StringIO(text)):
            row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            if "approved" not in row and "status" in row:
                row["approved"] = row["status"]
            self.ingest(row)
            count += 1
        return count

    # --- repost history ---------------------------------------------------------------------
    def mark_reposted(self, clip_id: int, when: float | None = None, history: bool = True) -> None:
        """Record that the creator's account reposted a clip.

        Native reposts become training data straight away (views gained on the clipper's
        post). Auto-posted clips are learned from when the creator's uploads are synced.
        """
        clip = self.db.row("select * from clips where id = ?", (clip_id,))
        if not clip:
            raise ValueError("Clip not found")
        when = when or now()
        self.db.execute(
            "update clips set state = 'reposted', reposted_at = ?, views_at_repost = ? where id = ?",
            (when, clip["views"], clip_id),
        )
        if history:
            self.db.execute(
                "update picks set status = 'done', done_at = ?, updated_at = ? where clip_id = ? "
                "and status != 'done'",
                (when, now(), clip_id),
            )
            self._update_repost_history(clip_id)

    def _update_repost_history(self, clip_id: int) -> None:
        """Keep the repost's training row in step with the clip's latest numbers."""
        c = self.db.row("select * from clips where id = ?", (clip_id,))
        gained = max(0, c["views"] - (c["views_at_repost"] or 0))
        self.store_channel_post(
            {
                "id": f"rp:{clip_id}",
                "kind": "repost",
                "platform": c["platform"],
                "caption": c["caption"],
                "duration_s": c["duration_s"],
                "views": gained,
                "likes": c["likes"],
                "comments": c["comments"],
                "shares": c["shares"],
                "posted_at": c["reposted_at"],
                "permalink": c["post_url"],
            }
        )

    def import_reposts(self, text: str) -> int:
        """Load clips the accounts reposted before this tool existed.

        Accepts a CSV with ``post_url`` and optionally ``platform``, ``caption``,
        ``clipper``, ``views``, ``views_at_repost``, ``reposted_at`` and ``duration_s``,
        or plain text with one post URL per line. URLs that match a known submission
        reuse its caption and numbers.
        """
        first = text.lstrip().splitlines()[0] if text.strip() else ""
        if "post_url" in first.lower():
            rows = [
                {k.strip().lower(): (v or "").strip() for k, v in r.items() if k}
                for r in csv.DictReader(io.StringIO(text.lstrip()))
            ]
        else:
            rows = [{"post_url": line.strip()} for line in text.splitlines() if line.strip()]
        count = 0
        for r in rows:
            url = r.get("post_url", "")
            if not url.startswith("https://"):
                continue
            platform = (r.get("platform") or platform_of(url)).lower()
            if platform not in PLATFORMS:
                continue
            when = _timestamp(r.get("reposted_at")) or now() - 7 * 86400
            clip = self.db.row("select * from clips where post_url = ?", (url,))
            if clip:
                if clip["state"] != "reposted":
                    self.mark_reposted(clip["id"], when)
                    if r.get("views_at_repost"):
                        self.db.execute(
                            "update clips set views_at_repost = ? where id = ?",
                            (int(r["views_at_repost"]), clip["id"]),
                        )
                        self._update_repost_history(clip["id"])
                count += 1
                continue
            views = int(r.get("views") or 0) - int(r.get("views_at_repost") or 0)
            self.store_channel_post(
                {
                    "id": "rh:" + hashlib.sha1(url.encode()).hexdigest()[:16],
                    "kind": "repost",
                    "platform": platform,
                    "caption": r.get("caption", ""),
                    "duration_s": float(r["duration_s"]) if r.get("duration_s") else None,
                    "views": max(0, views),
                    "posted_at": when,
                    "permalink": url,
                }
            )
            count += 1
        self.retrain()
        return count

    # --- learning ---------------------------------------------------------------------------
    def sync_channel(self) -> dict:
        """Pull the creator's own uploads with stats from every connected platform."""
        counts = {}
        for platform, fetch in (
            ("tiktok", tiktok.list_videos),
            ("instagram", instagram.list_reels),
        ):
            tokens = self.tokens(platform)
            if not tokens:
                continue
            posts = fetch(tokens["access_token"])
            for p in posts:
                self.store_channel_post({**p, "kind": "own"})
            counts[platform] = len(posts)
        return counts

    def store_channel_post(self, p: dict) -> None:
        """Insert or update one post the model learns from."""
        row = {
            "kind": "own",
            "caption": "",
            "duration_s": None,
            "views": 0,
            "likes": 0,
            "comments": 0,
            "shares": 0,
            "posted_at": None,
            "permalink": None,
            **p,
            "synced_at": now(),
        }
        self.db.execute(
            "insert into channel_posts(id, kind, platform, caption, duration_s, views, likes, comments, shares, "
            "posted_at, permalink, synced_at) values(:id,:kind,:platform,:caption,:duration_s,:views,:likes,"
            ":comments,:shares,:posted_at,:permalink,:synced_at) on conflict(id) do update set "
            "caption=excluded.caption, views=excluded.views, likes=excluded.likes, comments=excluded.comments, "
            "shares=excluded.shares, posted_at=excluded.posted_at, synced_at=excluded.synced_at",
            row,
        )

    def training_rows(self) -> list[dict]:
        """Reposts old enough to have settled, plus the creator's own uploads when reposts are few.

        Each row's platform is tagged with its kind so medians and best hours are
        computed separately for reposts and for the creator's own uploads.
        """
        settled = now() - self.db.settings()["learn_after_hours"] * 3600
        reposts = self.db.rows(
            "select * from channel_posts where kind = 'repost' and posted_at is not null and posted_at <= ?",
            (settled,),
        )
        own = self.db.rows("select * from channel_posts where kind = 'own'")
        use_own = len(reposts) < M.MIN_POSTS * 3
        self.learned_from = {"reposts": len(reposts), "own": len(own) if use_own else 0}
        rows = reposts + (own if use_own else [])
        return [{**r, "platform": f"{r['platform']}:{r['kind']}"} for r in rows]

    def retrain(self) -> M.TasteModel:
        """Refit the taste model."""
        self.model = M.train(self.training_rows())
        return self.model

    def best_hours(self, platform: str) -> list[int]:
        """Best repost hours (UTC) for a platform, from reposts first, then own uploads."""
        hours = self.model.best_hours
        return (
            hours.get(f"{platform}:repost") or hours.get(f"{platform}:own") or list(DEFAULT_HOURS)
        )

    def insights(self) -> dict:
        """What the history says works."""
        lifts = sorted(self.model.keyword_lift.items(), key=lambda kv: -kv[1])
        top = self.db.rows(
            "select kind, platform, caption, views, permalink from channel_posts "
            "where kind = 'repost' order by views desc limit 5"
        ) or self.db.rows(
            "select kind, platform, caption, views, permalink from channel_posts order by views desc limit 5"
        )
        return {
            "reposts": self.db.row("select count(*) n from channel_posts where kind = 'repost'")[
                "n"
            ],
            "own_posts": self.db.row("select count(*) n from channel_posts where kind = 'own'")[
                "n"
            ],
            "learned_from": self.learned_from,
            "ready": self.model.ready,
            "median_views": self.model.median_views,
            "best_hours_utc": {p: self.best_hours(p) for p in PLATFORMS},
            "top_words": [k for k, v in lifts if v > 0][:8],
            "weak_words": [k for k, v in lifts[::-1] if v < 0][:5],
            "top_posts": top,
        }

    # --- scoring ----------------------------------------------------------------------------
    def score_all(self) -> int:
        """Score every clip that is not already picked, reposted or skipped."""
        settings = self.db.settings()
        clips = self.db.rows("select * from clips where state in ('new', 'scored', 'held')")
        peers = self.db.rows("select * from clips where approved = 1")
        done = self.db.rows(
            "select id, clipper, post_url, caption from clips where state in ('picked', 'reposted')"
        ) + [
            {"id": None, "clipper": "", "post_url": p["permalink"], "caption": p["caption"]}
            for p in self.db.rows(
                "select permalink, caption from channel_posts where kind = 'repost'"
            )
        ]
        ignore = set(F.tokens(settings["required_name"] + " " + settings["required_hashtag"]))
        for c in clips:
            feats = F.text_features(c["caption"], c["posted_at"]) | {"duration_s": c["duration_s"]}
            detail = S.score_clip(c, feats, self.model, peers, settings)
            dup = S.is_duplicate(c, done, ignore)
            if dup:
                detail["eligible"] = False
                detail["problems"].append(dup)
            self.db.execute(
                "update clips set score = ?, score_detail = ?, state = ? where id = ?",
                (
                    detail["score"],
                    json.dumps(detail),
                    "scored" if detail["eligible"] else "held",
                    c["id"],
                ),
            )
        return len(clips)

    # --- scheduling -------------------------------------------------------------------------
    def next_slot(self, platform: str, after: float | None = None) -> float:
        """Next repost time that respects the daily cap, minimum gap and the best hours."""
        settings = self.db.settings()
        gap = settings["min_gap_minutes"] * 60
        cap = int(settings["daily_cap"].get(platform, 3))
        taken = sorted(
            r["due_at"]
            for r in self.db.rows(
                "select due_at from picks where platform = ? and status != 'skipped'", (platform,)
            )
        )
        best = self.best_hours(platform)
        t = max(after or now(), now())
        for _ in range(24 * 14):
            moment = datetime.fromtimestamp(t, UTC)
            same_day = [x for x in taken if datetime.fromtimestamp(x, UTC).date() == moment.date()]
            if (
                len(same_day) < cap
                and moment.hour in best
                and all(abs(t - x) >= gap for x in taken)
            ):
                return t
            t = (moment.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)).timestamp()
        return t

    def mode(self) -> str:
        """Current posting mode: ``auto_post`` or ``one_tap``."""
        return self.db.settings().get("mode", "one_tap")

    def pick_clip(
        self, clip_id: int, due_at: float | None = None, approved: bool = True
    ) -> list[int]:
        """Schedule a clip and return the pick ids.

        One-tap mode schedules a native repost on the clip's own platform. Auto-post mode
        schedules a new post on every platform. ``approved=False`` holds the picks until
        someone approves them.
        """
        clip = self.db.row("select * from clips where id = ?", (clip_id,))
        if not clip:
            raise ValueError("Clip not found")
        if not (clip["approved"] and clip["consent"]):
            raise ValueError("Clip needs campaign approval and the clipper's opt-in")
        if self.mode() == "auto_post":
            if not clip["file_path"]:
                raise ValueError("Upload the clip's original file to post it automatically")
            platforms = PLATFORMS
        else:
            if clip["platform"] not in PLATFORMS:
                raise ValueError("Only TikTok and Instagram posts can be reposted")
            platforms = (clip["platform"],)
        status = "scheduled" if approved else "awaiting"
        ids = []
        for platform in platforms:
            existing = self.db.row(
                "select id from picks where clip_id = ? and platform = ?", (clip_id, platform)
            )
            if existing:
                ids.append(existing["id"])
                continue
            ids.append(
                self.db.execute(
                    "insert into picks(clip_id, platform, due_at, status, caption, updated_at) "
                    "values(?,?,?,?,?,?)",
                    (
                        clip_id,
                        platform,
                        due_at or self.next_slot(platform),
                        status,
                        self.caption_for(clip),
                        now(),
                    ),
                ).lastrowid
            )
        self.db.execute("update clips set state = 'picked' where id = ?", (clip_id,))
        return ids

    def approve_pick(self, pick_id: int) -> None:
        """Release a held clip (all its platforms) so it posts at its slot, or now if that has passed."""
        pick = self.db.row("select clip_id from picks where id = ?", (pick_id,))
        if pick:
            self.db.execute(
                "update picks set status = 'scheduled', updated_at = ? where clip_id = ? and status = 'awaiting'",
                (now(), pick["clip_id"]),
            )

    def _release_clip(self, clip_id: int, state: str) -> None:
        if not self.db.row(
            "select id from picks where clip_id = ? and status not in ('skipped')", (clip_id,)
        ):
            self.db.execute("update clips set state = ? where id = ?", (state, clip_id))

    def unpick(self, pick_id: int) -> None:
        """Remove a pending pick and return its clip to the ranking."""
        pick = self.db.row("select * from picks where id = ?", (pick_id,))
        if not pick or pick["status"] in ("done", "publishing"):
            raise ValueError("Only pending picks can be removed")
        self.db.execute("delete from picks where id = ?", (pick_id,))
        self._release_clip(pick["clip_id"], "scored")

    def skip_pick(self, pick_id: int) -> None:
        """The team decided not to repost this one."""
        pick = self.db.row("select * from picks where id = ?", (pick_id,))
        if not pick or pick["status"] in ("done", "publishing"):
            return
        self.db.execute(
            "update picks set status = 'skipped', updated_at = ? where id = ?", (now(), pick_id)
        )
        self._release_clip(pick["clip_id"], "skipped")

    def complete_pick(self, pick_id: int) -> None:
        """The team tapped Repost; record it."""
        pick = self.db.row("select * from picks where id = ?", (pick_id,))
        if pick and pick["status"] != "done":
            self.mark_reposted(pick["clip_id"])

    def open_pick(self, pick_id: int) -> str | None:
        """Note that the team opened a pick and return the clip URL to redirect to."""
        row = self.db.row(
            "select p.id, c.post_url from picks p join clips c on c.id = p.clip_id where p.id = ?",
            (pick_id,),
        )
        if not row:
            return None
        self.db.execute(
            "update picks set opened_at = coalesce(opened_at, ?) where id = ?", (now(), pick_id)
        )
        return row["post_url"]

    def autopilot(self) -> list[int]:
        """Pick the best eligible clips above the threshold when autopilot is on.

        With ``require_approval`` in auto-post mode the picks wait for a person and an
        approval prompt goes out; otherwise they post on schedule with no one involved.
        """
        settings = self.db.settings()
        if not settings["autopilot"]:
            return []
        hold = settings.get("require_approval") and settings.get("mode") == "auto_post"
        picked = []
        for c in self.db.rows(
            "select id from clips where state = 'scored' and score >= ? order by score desc limit 10",
            (settings["threshold"],),
        ):
            ids = self.pick_clip(c["id"], approved=not hold)
            picked += ids
            if hold:
                self._ask_approval(ids)
        return picked

    def _ask_approval(self, pick_ids: list[int]) -> None:
        if not notify.channels() or not pick_ids:
            return
        row = self.db.row(
            "select c.clipper, c.caption, c.score from picks p join clips c on c.id = p.clip_id where p.id = ?",
            (pick_ids[0],),
        )
        links = [self.links(i)["approve"] for i in pick_ids]
        try:
            notify.send(notify.format_approval(row, links))
        except Exception:  # noqa: BLE001 - the console still lists it
            log.exception("approval prompt failed")

    def due_picks(self, include_future: bool = False) -> list[dict]:
        """Pending picks with their clip, soonest first."""
        rows = self.db.rows(
            "select p.*, c.clipper, c.caption as source_caption, c.post_url, c.score, c.views from picks p "
            "join clips c on c.id = p.clip_id where p.status in ('scheduled', 'notified', 'awaiting') "
            + ("" if include_future else "and p.due_at <= ? ")
            + "order by p.due_at",
            () if include_future else (now(),),
        )
        return [{**r, "caption": r["source_caption"], "links": self.links(r["id"])} for r in rows]

    def notify_due(self) -> list[int]:
        """One-tap mode: send a repost prompt for every pick that has come due."""
        if not notify.channels():
            return []
        sent = []
        for pick in self.due_picks():
            if pick["status"] != "scheduled":
                continue
            try:
                notify.send(notify.format_pick(pick, pick["links"]))
            except Exception:  # noqa: BLE001 - try again on the next tick
                log.exception("notification failed")
                continue
            self.db.execute(
                "update picks set status = 'notified', notified_at = ?, updated_at = ? where id = ?",
                (now(), now(), pick["id"]),
            )
            sent.append(pick["id"])
        return sent

    # --- auto-post --------------------------------------------------------------------------
    def caption_for(self, clip: dict) -> str:
        """Caption for a new post: the clip's hook, credit to the clipper, required hashtags."""
        settings = self.db.settings()
        hook = S.clean_hook(clip["caption"]) or f"{settings['creator']} moment"
        tags = " ".join(dict.fromkeys([settings["required_hashtag"], "#clips"]))
        template = settings["caption_template"]
        return template.format(hook=hook, clipper=clip["clipper"], hashtags=tags).strip()[:2200]

    def attach_file(self, clip_id: int, data: bytes, filename: str = "clip.mp4") -> str:
        """Store the clipper's original file for auto-post mode; returns its path."""
        if not data:
            raise ValueError("Empty file")
        if b"ftyp" not in data[:64]:
            raise ValueError("Upload an MP4 or MOV video")
        suffix = ".mov" if filename.lower().endswith(".mov") else ".mp4"
        media = self.data_dir / "media"
        media.mkdir(parents=True, exist_ok=True)
        path = media / f"clip-{clip_id}{suffix}"
        path.write_bytes(data)
        self.db.execute("update clips set file_path = ? where id = ?", (str(path), clip_id))
        return str(path)

    def media_url(self, path: str, ttl: int = 3600) -> str:
        """Public, expiring URL of a stored file (Instagram fetches videos by URL)."""
        name = Path(path).name
        expires = int(now()) + ttl
        return f"{self.base_url}/media/{name}?e={expires}&s={self.sign(f'{name}:{expires}')}"

    def publish_due(self) -> list[dict]:
        """Auto-post mode: publish every approved pick whose slot has come."""
        results = []
        for pick in self.db.rows(
            "select * from picks where status = 'scheduled' and due_at <= ? order by due_at",
            (now(),),
        ):
            self.db.execute(
                "update picks set status = 'publishing', updated_at = ? where id = ?",
                (now(), pick["id"]),
            )
            clip = self.db.row("select * from clips where id = ?", (pick["clip_id"],))
            try:
                remote = self._publish(
                    pick["platform"], clip, pick["caption"] or self.caption_for(clip)
                )
            except Exception as e:  # noqa: BLE001 - every failure is recorded on the pick
                log.exception("publish failed")
                self.db.execute(
                    "update picks set status = 'failed', error = ?, updated_at = ? where id = ?",
                    (str(e)[:500], now(), pick["id"]),
                )
                results.append({"id": pick["id"], "status": "failed", "error": str(e)[:200]})
                self._tell(
                    f"Posting @{clip['clipper']}'s clip to {pick['platform']} failed: {str(e)[:200]}"
                )
                continue
            self.db.execute(
                "update picks set status = 'done', remote_id = ?, error = null, done_at = ?, updated_at = ? "
                "where id = ?",
                (remote, now(), now(), pick["id"]),
            )
            self.mark_reposted(clip["id"], history=False)
            results.append({"id": pick["id"], "status": "posted", "remote_id": remote})
            self._tell(
                f"Posted @{clip['clipper']}'s clip to {pick['platform']} (score {clip['score']:.0f})."
            )
        return results

    def _publish(self, platform: str, clip: dict, caption: str) -> str:
        tokens = self.tokens(platform)
        if not tokens:
            raise RuntimeError(f"{platform} is not connected")
        if not clip["file_path"] or not Path(clip["file_path"]).is_file():
            raise RuntimeError("The clip's original file is missing")
        if platform == "tiktok":
            return tiktok.publish(tokens["access_token"], clip["file_path"], caption)
        return instagram.publish(
            tokens["access_token"], tokens["user_id"], self.media_url(clip["file_path"]), caption
        )

    def _tell(self, text: str) -> None:
        if notify.channels():
            try:
                notify.send(text)
            except Exception:  # noqa: BLE001
                log.exception("notification failed")

    # --- worker -----------------------------------------------------------------------------
    def tick(self) -> dict:
        """One pass of the background loop."""
        report: dict = {"at": now()}
        try:
            report["synced"] = self.sync_channel()
        except Exception as e:  # noqa: BLE001
            report["sync_error"] = str(e)[:200]
        self.retrain()
        report["scored"] = self.score_all()
        report["picked"] = self.autopilot()
        if self.mode() == "auto_post":
            report["posted"] = self.publish_due()
            report["notified"] = []
        else:
            report["posted"] = []
            report["notified"] = self.notify_due()
        return report

    def run_forever(self, every_s: int = 600) -> None:
        """Run :meth:`tick` until :meth:`stop` is called."""
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                log.exception("tick failed")
            self._stop.wait(every_s)

    def stop(self) -> None:
        """Stop the background loop."""
        self._stop.set()


def verify_webhook(
    secret: str, body: bytes, signature: str, timestamp: str, tolerance_s: int = 300
) -> bool:
    """Check a webhook signature: hex HMAC-SHA256 of "<timestamp>.<body>" with the shared secret."""
    if not secret or not signature or not timestamp:
        return False
    try:
        if abs(time.time() - int(timestamp)) > tolerance_s:
            return False
    except ValueError:
        return False
    expected = hmac.new(
        secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature.removeprefix("sha256="))
