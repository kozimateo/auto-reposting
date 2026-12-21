"""SQLite storage: clip submissions, repost history, the repost queue, accounts and settings."""

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
create table if not exists clips (
    id integer primary key autoincrement,
    external_id text unique,
    campaign text not null,
    clipper text not null,
    platform text not null,
    post_url text not null,
    caption text not null default '',
    duration_s real,
    views integer not null default 0,
    likes integer not null default 0,
    comments integer not null default 0,
    shares integer not null default 0,
    posted_at real,
    approved integer not null default 0,
    consent integer not null default 0,
    file_path text,
    score real,
    score_detail text,
    state text not null default 'new',
    reposted_at real,
    views_at_repost integer,
    created_at real not null
);
create table if not exists channel_posts (
    id text primary key,
    kind text not null default 'own',
    platform text not null,
    caption text not null default '',
    duration_s real,
    views integer not null default 0,
    likes integer not null default 0,
    comments integer not null default 0,
    shares integer not null default 0,
    posted_at real,
    permalink text,
    synced_at real not null
);
create table if not exists picks (
    id integer primary key autoincrement,
    clip_id integer not null references clips(id),
    platform text not null,
    due_at real not null,
    status text not null default 'scheduled',
    caption text,
    remote_id text,
    error text,
    notified_at real,
    opened_at real,
    done_at real,
    updated_at real not null,
    unique (clip_id, platform)
);
create table if not exists connections (
    platform text primary key,
    account text,
    secret text not null,
    expires_at real,
    updated_at real not null
);
create table if not exists settings (
    key text primary key,
    value text not null
);
"""

DEFAULTS = {
    "mode": "one_tap",
    "autopilot": False,
    "require_approval": False,
    "threshold": 72,
    "daily_cap": {"tiktok": 3, "instagram": 3},
    "min_gap_minutes": 120,
    "campaign": "lacy",
    "creator": "Lacy",
    "required_name": "Lacy",
    "required_hashtag": "#Lacy",
    "max_duration_s": 90,
    "blocked_words": ["hate", "exposed", "scam", "fraud", "cringe"],
    "learn_after_hours": 48,
    "caption_template": "{hook}\n\nclip by @{clipper}\n{hashtags}",
}
MODES = ("one_tap", "auto_post")


class Database:
    """Thread-safe wrapper around one SQLite file."""

    def __init__(self, path: str | Path = "data/autorepost.db") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        """Run one statement and commit."""
        with self.lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    def rows(self, sql: str, params: tuple | dict = ()) -> list[dict]:
        """Return all rows of a query as dicts."""
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def row(self, sql: str, params: tuple | dict = ()) -> dict | None:
        """Return the first row of a query, or None."""
        found = self.rows(sql, params)
        return found[0] if found else None

    # --- settings -------------------------------------------------------------------------
    def settings(self) -> dict:
        """Return all settings, filled with defaults."""
        stored = {
            r["key"]: json.loads(r["value"]) for r in self.rows("select key, value from settings")
        }
        return {**DEFAULTS, **stored}

    def update_settings(self, values: dict) -> dict:
        """Store known settings keys and return the full settings."""
        for key, value in values.items():
            if key in DEFAULTS:
                self.execute(
                    "insert into settings(key, value) values(?, ?) "
                    "on conflict(key) do update set value = excluded.value",
                    (key, json.dumps(value)),
                )
        return self.settings()


def now() -> float:
    """Current Unix time in seconds."""
    return time.time()
