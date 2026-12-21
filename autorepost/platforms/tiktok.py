"""TikTok: OAuth, reading the creator's own videos, and Direct Post publishing (official API v2).

Scopes: ``user.info.basic`` and ``video.list`` for reading, plus ``video.publish``
for the auto-post mode. Until TikTok audits the app, Direct Post is limited to
private (SELF_ONLY) visibility; the publisher picks the most public level the
account allows. TikTok has no API for the Repost button; the one-tap mode
prompts the account team instead.
"""

import math
import os
import secrets
import time
import urllib.parse
from pathlib import Path

from autorepost import http

API = "https://open.tiktokapis.com/v2"
AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
SCOPES = "user.info.basic,video.list,video.publish"
CHUNK = 10_000_000
PRIVACY_PREFERENCE = [
    "PUBLIC_TO_EVERYONE",
    "FOLLOWER_OF_CREATOR",
    "MUTUAL_FOLLOW_FRIENDS",
    "SELF_ONLY",
]


def _client() -> tuple[str, str]:
    key, secret = (
        os.environ.get("TIKTOK_CLIENT_KEY", ""),
        os.environ.get("TIKTOK_CLIENT_SECRET", ""),
    )
    if not key or not secret:
        raise RuntimeError("Set TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET")
    return key, secret


def authorize_url(redirect_uri: str, state: str | None = None) -> tuple[str, str]:
    """Return the consent URL the account owner opens, and the state to verify on return."""
    key, _ = _client()
    state = state or secrets.token_urlsafe(16)
    query = {
        "client_key": key,
        "scope": SCOPES,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "state": state,
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(query), state


def exchange_code(code: str, redirect_uri: str) -> dict:
    """Trade an authorization code for access and refresh tokens."""
    key, secret = _client()
    body = http.request(
        "POST",
        f"{API}/oauth/token/",
        form={
            "client_key": key,
            "client_secret": secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        },
    )
    return _tokens(body)


def refresh(refresh_token: str) -> dict:
    """Refresh an expired access token."""
    key, secret = _client()
    body = http.request(
        "POST",
        f"{API}/oauth/token/",
        form={
            "client_key": key,
            "client_secret": secret,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
    )
    return _tokens(body)


def _tokens(body: dict) -> dict:
    if "access_token" not in body:
        raise http.HttpError(400, body)
    return {
        "access_token": body["access_token"],
        "refresh_token": body.get("refresh_token"),
        "expires_at": time.time() + int(body.get("expires_in", 86400)) - 60,
        "open_id": body.get("open_id"),
    }


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def list_videos(token: str, limit: int = 200) -> list[dict]:
    """Return the account's own public videos with view, like, comment and share counts."""
    fields = "id,create_time,video_description,title,duration,share_url,view_count,like_count,comment_count,share_count"
    out, cursor = [], None
    while len(out) < limit:
        body = {"max_count": 20} | ({"cursor": cursor} if cursor else {})
        data = http.request(
            "POST",
            f"{API}/video/list/",
            params={"fields": fields},
            json_body=body,
            headers=_auth(token),
        )["data"]
        for v in data.get("videos", []):
            out.append(
                {
                    "id": f"tt:{v['id']}",
                    "platform": "tiktok",
                    "caption": v.get("video_description") or v.get("title") or "",
                    "duration_s": v.get("duration"),
                    "views": v.get("view_count", 0),
                    "likes": v.get("like_count", 0),
                    "comments": v.get("comment_count", 0),
                    "shares": v.get("share_count", 0),
                    "posted_at": v.get("create_time"),
                    "permalink": v.get("share_url"),
                }
            )
        if not data.get("has_more"):
            break
        cursor = data.get("cursor")
    return out[:limit]


def user_info(token: str) -> dict:
    """Return the connected account's display name and open id."""
    return http.request(
        "GET",
        f"{API}/user/info/",
        params={"fields": "open_id,display_name,avatar_url"},
        headers=_auth(token),
    )["data"].get("user", {})


def creator_info(token: str) -> dict:
    """Return the posting permissions of the connected account."""
    return http.request(
        "POST", f"{API}/post/publish/creator_info/query/", json_body={}, headers=_auth(token)
    )["data"]


def publish(token: str, video_path: str, caption: str) -> str:
    """Upload a video file with Direct Post and return the publish_id."""
    info = creator_info(token)
    options = info.get("privacy_level_options", ["SELF_ONLY"])
    privacy = next(p for p in PRIVACY_PREFERENCE + options if p in options)
    size = Path(video_path).stat().st_size
    chunk = size if size <= CHUNK else CHUNK
    count = max(1, math.floor(size / chunk))
    init = http.request(
        "POST",
        f"{API}/post/publish/video/init/",
        headers=_auth(token),
        json_body={
            "post_info": {
                "title": caption[:2200],
                "privacy_level": privacy,
                "disable_comment": bool(info.get("comment_disabled")),
                "disable_duet": bool(info.get("duet_disabled")),
                "disable_stitch": bool(info.get("stitch_disabled")),
                "video_cover_timestamp_ms": 1000,
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": chunk,
                "total_chunk_count": count,
            },
        },
    )["data"]
    with open(video_path, "rb") as fh:
        for i in range(count):
            start = i * chunk
            end = size - 1 if i == count - 1 else start + chunk - 1
            fh.seek(start)
            http.request(
                "PUT",
                init["upload_url"],
                data=fh.read(end - start + 1),
                headers={
                    "Content-Range": f"bytes {start}-{end}/{size}",
                    "Content-Type": "video/mp4",
                },
            )
    return init["publish_id"]


def status(token: str, publish_id: str) -> dict:
    """Return the processing status of a post (PROCESSING_UPLOAD, PUBLISH_COMPLETE, FAILED, ...)."""
    return http.request(
        "POST",
        f"{API}/post/publish/status/fetch/",
        json_body={"publish_id": publish_id},
        headers=_auth(token),
    )["data"]
