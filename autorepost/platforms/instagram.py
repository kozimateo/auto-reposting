"""Instagram: OAuth (Instagram Login) and reading the account's own Reels.

Uses the Instagram API with Instagram Login on graph.instagram.com with the
``instagram_business_basic`` scope. The API has no repost endpoint, so this
module only reads.
"""

import os
import secrets
import time
import urllib.parse

from autorepost import http

GRAPH = "https://graph.instagram.com"
VERSION = os.environ.get("INSTAGRAM_API_VERSION", "v27.0")
AUTH_URL = "https://www.instagram.com/oauth/authorize"
SCOPES = "instagram_business_basic"


def _client() -> tuple[str, str]:
    app_id, secret = (
        os.environ.get("INSTAGRAM_APP_ID", ""),
        os.environ.get("INSTAGRAM_APP_SECRET", ""),
    )
    if not app_id or not secret:
        raise RuntimeError("Set INSTAGRAM_APP_ID and INSTAGRAM_APP_SECRET")
    return app_id, secret


def authorize_url(redirect_uri: str, state: str | None = None) -> tuple[str, str]:
    """Return the consent URL the account owner opens, and the state to verify on return."""
    app_id, _ = _client()
    state = state or secrets.token_urlsafe(16)
    query = {
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "state": state,
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(query), state


def exchange_code(code: str, redirect_uri: str) -> dict:
    """Trade a code for a long-lived (60-day) token."""
    app_id, secret = _client()
    short = http.request(
        "POST",
        "https://api.instagram.com/oauth/access_token",
        form={
            "client_id": app_id,
            "client_secret": secret,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
            "code": code,
        },
    )
    long = http.request(
        "GET",
        f"{GRAPH}/access_token",
        params={
            "grant_type": "ig_exchange_token",
            "client_secret": secret,
            "access_token": short["access_token"],
        },
    )
    return {
        "access_token": long["access_token"],
        "expires_at": time.time() + int(long.get("expires_in", 5_184_000)) - 3600,
        "user_id": str(short.get("user_id", "")),
    }


def refresh(token: str) -> dict:
    """Extend a long-lived token by another 60 days."""
    body = http.request(
        "GET",
        f"{GRAPH}/refresh_access_token",
        params={"grant_type": "ig_refresh_token", "access_token": token},
    )
    return {
        "access_token": body["access_token"],
        "expires_at": time.time() + int(body.get("expires_in", 5_184_000)) - 3600,
    }


def me(token: str) -> dict:
    """Return the connected account's id and username."""
    return http.request(
        "GET", f"{GRAPH}/{VERSION}/me", params={"fields": "user_id,username", "access_token": token}
    )


def list_reels(token: str, limit: int = 200) -> list[dict]:
    """Return the account's own Reels with views, likes, comments and shares."""
    fields = "id,caption,media_product_type,timestamp,permalink,like_count,comments_count"
    url, params, out = (
        f"{GRAPH}/{VERSION}/me/media",
        {"fields": fields, "limit": 50, "access_token": token},
        [],
    )
    while url and len(out) < limit:
        page = http.request("GET", url, params=params)
        for m in page.get("data", []):
            if m.get("media_product_type") != "REELS":
                continue
            stats = _insights(token, m["id"])
            out.append(
                {
                    "id": f"ig:{m['id']}",
                    "platform": "instagram",
                    "caption": m.get("caption", ""),
                    "duration_s": None,
                    "views": stats.get("views", 0),
                    "likes": m.get("like_count", 0),
                    "comments": m.get("comments_count", 0),
                    "shares": stats.get("shares", 0),
                    "posted_at": _ts(m.get("timestamp")),
                    "permalink": m.get("permalink"),
                }
            )
        url = page.get("paging", {}).get("next")
        params = None
    return out[:limit]


def _insights(token: str, media_id: str) -> dict:
    try:
        body = http.request(
            "GET",
            f"{GRAPH}/{VERSION}/{media_id}/insights",
            params={"metric": "views,shares", "access_token": token},
        )
    except http.HttpError:
        return {}
    return {
        row["name"]: (row.get("values") or [{}])[0].get("value", 0) for row in body.get("data", [])
    }


def _ts(value: str | None) -> float | None:
    if not value:
        return None
    from datetime import datetime

    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").timestamp()
