"""Auto Reposting web app: console, clipper widget, webhook, one-tap links, media and OAuth.

Environment:
  ADMIN_TOKEN            console password (required on a public host)
  PUBLIC_BASE_URL        public https URL of this app (OAuth redirects, links in prompts)
  WEBHOOK_SECRET         shared secret for signed submission webhooks
  ALLOWED_HOSTS          comma-separated host names (default 127.0.0.1,localhost)
  DISCORD_WEBHOOK_URL    and/or TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID for prompts and post reports
  AUTOREPOST_MAX_UPLOAD_MB  largest clip file the widget accepts (default 300)
  TIKTOK_CLIENT_KEY / TIKTOK_CLIENT_SECRET, INSTAGRAM_APP_ID / INSTAGRAM_APP_SECRET (needed for auto-post and own-upload history)
  AUTOREPOST_SECRET_KEY  Fernet key for stored tokens (generated into data/ if unset)
  AUTOREPOST_DB          SQLite path (default data/autorepost.db)
  AUTOREPOST_WORKER_SECONDS  background loop interval (default 600; 0 disables)
"""

import hmac
import html
import json
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
from autorepost import engine as E  # noqa: E402
from autorepost import notify  # noqa: E402
from autorepost.db import MODES, Database  # noqa: E402
from autorepost.platforms import instagram, tiktok  # noqa: E402

DB = Database(os.environ.get("AUTOREPOST_DB", "data/autorepost.db"))
ENGINE = E.Engine(DB)
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")
PUBLIC_BASE = ENGINE.base_url
MAX_UPLOAD = int(os.environ.get("AUTOREPOST_MAX_UPLOAD_MB", "300")) * 1024 * 1024
HOSTS = [
    h.strip()
    for h in os.environ.get("ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
    if h.strip()
]

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=HOSTS)
app.mount("/static", StaticFiles(directory="static"))

PUBLIC_PATHS = (
    "/static/",
    "/embed",
    "/api/submit",
    "/api/submissions",
    "/oauth/",
    "/login",
    "/healthz",
    "/open/",
    "/done/",
    "/skip/",
    "/picks",
    "/approve/",
    "/media/",
)
OPEN_POSTS = ("/api/submit", "/api/submissions")


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    h = request.headers
    same_origin = (PUBLIC_BASE, f"http://{h.get('host')}", f"https://{h.get('host')}")
    if (
        request.method != "GET"
        and not path.startswith(OPEN_POSTS)
        and (
            h.get("sec-fetch-site") == "cross-site"
            or ("origin" in h and h["origin"] not in same_origin)
        )
    ):
        return PlainTextResponse("Cross-site requests are not accepted.", 403)
    if not path.startswith(PUBLIC_PATHS) and not _is_admin(request):
        if path.startswith(("/api/", "/connect/")):
            return PlainTextResponse("Sign in first.", 401)
        return HTMLResponse((ROOT / "pages" / "login.html").read_text(encoding="utf-8"), 401)
    response = await call_next(request)
    frame = "*" if path.startswith("/embed") else "'none'"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; script-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        f"frame-ancestors {frame}; base-uri 'none'; object-src 'none'; form-action 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _is_admin(request: Request) -> bool:
    if not ADMIN_TOKEN:
        return request.client is not None and request.client.host in (
            "127.0.0.1",
            "::1",
            "testclient",
        )
    cookie = request.cookies.get("autorepost_admin", "")
    if cookie and hmac.compare_digest(cookie, _session_value()):
        return True
    bearer = request.headers.get("authorization", "").removeprefix("Bearer ")
    return bool(bearer) and hmac.compare_digest(bearer, ADMIN_TOKEN)


def _session_value() -> str:
    return ENGINE.sign("admin-session:" + ADMIN_TOKEN)


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    """A small server-rendered page in the app's style (phone-first)."""
    return HTMLResponse(
        f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>{html.escape(title)}</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&display=swap">
<link rel="stylesheet" href="/static/autorepost.css"></head>
<body class="phone"><main class="phone-main">{body}</main></body></html>""",
        status,
    )


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.post("/login")
def login(token: str = Form(...)):
    if not ADMIN_TOKEN or not hmac.compare_digest(token, ADMIN_TOKEN):
        time.sleep(1)
        raise HTTPException(401, "Wrong password.")
    response = RedirectResponse("/", 303)
    response.set_cookie(
        "autorepost_admin",
        _session_value(),
        httponly=True,
        samesite="strict",
        secure=PUBLIC_BASE.startswith("https"),
    )
    return response


@app.get("/", response_class=HTMLResponse)
def console():
    return (ROOT / "pages" / "index.html").read_text(encoding="utf-8")


# --- clipper widget (embedded on the campaign page) ----------------------------------------------
@app.get("/embed", response_class=HTMLResponse)
def embed():
    creator = html.escape(DB.settings()["creator"])
    return (
        (ROOT / "pages" / "embed.html").read_text(encoding="utf-8").replace("{{creator}}", creator)
    )


@app.get("/embed.js", response_class=PlainTextResponse)
def embed_js():
    js = (ROOT / "static" / "embed.js").read_text(encoding="utf-8")
    return PlainTextResponse(
        js.replace("__AUTOREPOST_ORIGIN__", PUBLIC_BASE), media_type="application/javascript"
    )


_recent: dict[str, list[float]] = {}


def _rate_limit(key: str, limit: int = 10, window: int = 3600) -> None:
    hits = [t for t in _recent.get(key, []) if t > time.time() - window]
    if len(hits) >= limit:
        raise HTTPException(429, "Too many submissions. Try again later.")
    _recent[key] = [*hits, time.time()]


@app.post("/api/submit")
async def submit(
    request: Request,
    clipper: str = Form(...),
    post_url: str = Form(...),
    caption: str = Form(""),
    consent: bool = Form(False),
    file: UploadFile | None = File(None),
):
    _rate_limit(request.client.host if request.client else "unknown")
    creator = DB.settings()["creator"]
    if not consent:
        raise HTTPException(400, f"Tick the box to allow {creator}'s accounts to repost your clip.")
    post_url = post_url.strip()
    platform = E.platform_of(post_url)
    if not post_url.startswith("https://") or platform not in E.PLATFORMS:
        raise HTTPException(400, "Paste the full https link to your TikTok or Instagram post.")
    clip_id = ENGINE.ingest(
        {
            "clipper": clipper,
            "platform": platform,
            "post_url": post_url,
            "caption": caption,
            "consent": True,
            "posted_at": time.time(),
        }
    )
    if file is not None and file.filename:
        data = await file.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "File too large.")
        try:
            ENGINE.attach_file(clip_id, data, file.filename)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    return {
        "ok": True,
        "id": clip_id,
        "message": f"Received. Once your clip is approved it can be picked for {creator}'s accounts.",
    }


# --- signed submissions webhook ------------------------------------------------------------------
@app.post("/api/submissions")
async def webhook(request: Request):
    body = await request.body()
    if not E.verify_webhook(
        WEBHOOK_SECRET,
        body,
        request.headers.get("x-autorepost-signature", ""),
        request.headers.get("x-autorepost-timestamp", ""),
    ):
        raise HTTPException(401, "Bad signature.")
    try:
        payload = json.loads(body or b"{}")
    except ValueError as e:
        raise HTTPException(400, "Body must be JSON.") from e
    items = payload if isinstance(payload, list) else payload.get("submissions", [payload])
    ids = []
    for item in items[:500]:
        try:
            ids.append(ENGINE.ingest(item))
        except (ValueError, TypeError) as e:
            raise HTTPException(400, str(e)) from e
    return {"ok": True, "ids": ids}


# --- one-tap links (sent to the account team) ----------------------------------------------------
def _verify(action: str, pick_id: int, s: str) -> None:
    if not ENGINE.check(f"{action}:{pick_id}", s):
        raise HTTPException(404)


@app.get("/open/{pick_id}")
def open_pick(pick_id: int, s: str = ""):
    _verify("open", pick_id, s)
    url = ENGINE.open_pick(pick_id)
    if not url:
        raise HTTPException(404)
    return RedirectResponse(url, 302)


def _confirm(action: str, pick_id: int, s: str) -> HTMLResponse:
    """GET shows a button, POST acts: chat apps prefetch links, so a GET never changes state."""
    _verify(action, pick_id, s)
    row = DB.row(
        "select p.status, c.clipper, c.caption, c.post_url from picks p join clips c on c.id = p.clip_id where p.id = ?",
        (pick_id,),
    )
    if not row:
        raise HTTPException(404)
    label = {"done": "Mark as reposted", "skip": "Skip this clip", "approve": "Approve and post"}[
        action
    ]
    already = {
        "done": "Already posted.",
        "skipped": "This clip was skipped.",
        "publishing": "Posting now.",
        "failed": "Posting failed. Check the console.",
    }
    if action == "approve" and row["status"] in ("scheduled", "notified"):
        return _page(
            "Approved", '<h1>Already approved.</h1><p class="muted">It posts at its slot.</p>'
        )
    if row["status"] in already:
        return _page(
            "Auto Reposting",
            f'<h1>{already[row["status"]]}</h1><p class="muted">Nothing else to do.</p>',
        )
    return _page(
        label,
        f"""<p class="eyebrow">@{html.escape(row["clipper"])}</p>
<h1>{html.escape(label)}?</h1><p class="muted">{html.escape(row["caption"][:200])}</p>
<form method="post"><input type="hidden" name="s" value="{html.escape(s)}">
<button class="btn primary wide" type="submit">{html.escape(label)}</button></form>""",
    )


@app.get("/done/{pick_id}")
def done_page(pick_id: int, s: str = ""):
    return _confirm("done", pick_id, s)


@app.get("/skip/{pick_id}")
def skip_page(pick_id: int, s: str = ""):
    return _confirm("skip", pick_id, s)


@app.get("/approve/{pick_id}")
def approve_page(pick_id: int, s: str = ""):
    return _confirm("approve", pick_id, s)


@app.post("/approve/{pick_id}")
def approve_link(pick_id: int, s: str = Form("")):
    _verify("approve", pick_id, s)
    ENGINE.approve_pick(pick_id)
    return _page(
        "Approved", '<h1>Approved.</h1><p class="muted">It posts automatically at its slot.</p>'
    )


@app.get("/media/{name}")
def media(name: str, e: int = 0, s: str = ""):
    if "/" in name or not name.startswith("clip-") or e < time.time():
        raise HTTPException(404)
    if not ENGINE.check(f"{name}:{e}", s):
        raise HTTPException(404)
    path = ENGINE.data_dir / "media" / name
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(
        path, media_type="video/quicktime" if name.endswith(".mov") else "video/mp4"
    )


@app.post("/done/{pick_id}")
def done(pick_id: int, s: str = Form("")):
    _verify("done", pick_id, s)
    ENGINE.complete_pick(pick_id)
    return _page(
        "Reposted",
        '<h1>Marked as reposted.</h1><p class="muted">It now counts toward what the tool learns.</p>',
    )


@app.post("/skip/{pick_id}")
def skip_link(pick_id: int, s: str = Form("")):
    _verify("skip", pick_id, s)
    ENGINE.skip_pick(pick_id)
    return _page("Skipped", '<h1>Skipped.</h1><p class="muted">The next clip moves up.</p>')


@app.get("/picks")
def picks_page(k: str = ""):
    if not ENGINE.check("picks", k):
        raise HTTPException(404)
    auto = ENGINE.mode() == "auto_post"
    picks = [
        p
        for p in ENGINE.due_picks(include_future=True)
        if (p["status"] == "awaiting") == auto or (not auto and p["status"] != "awaiting")
    ]
    items = []
    for p in picks:
        due = p["due_at"] <= time.time()
        when = "Now" if due else datetime.fromtimestamp(p["due_at"], UTC).strftime("%a %H:%M UTC")
        where = "TikTok" if p["platform"] == "tiktok" else "Instagram"
        sig_skip = ENGINE.sign(f"skip:{p['id']}")
        sig_approve = ENGINE.sign(f"approve:{p['id']}")
        sig_done = ENGINE.sign(f"done:{p['id']}")
        if auto:
            first = (
                f'<a class="btn" href="{html.escape(p["post_url"])}" rel="noopener">View clip</a>'
                if p["post_url"].startswith("https://")
                else "<span></span>"
            )
            second = (
                f'<form method="post" action="/approve/{p["id"]}"><input type="hidden" name="s" '
                f'value="{sig_approve}"><button class="btn primary" type="submit">Approve</button></form>'
            )
        else:
            first = f'<a class="btn primary" href="{html.escape(p["links"]["open"])}">Open</a>'
            second = (
                f'<form method="post" action="/done/{p["id"]}"><input type="hidden" name="s" '
                f'value="{sig_done}"><button class="btn" type="submit">Reposted</button></form>'
            )
        items.append(
            f"""<li class="pick{" due" if due else ""}"><div class="pick-head"><span class="score">{p["score"]:.0f}</span>
<div><p class="eyebrow">{where} · {html.escape(when)}</p><p class="who">@{html.escape(p["clipper"])}</p></div></div>
<p class="muted">{html.escape(p["caption"][:160])}</p>
<div class="pick-actions">{first}{second}
<form method="post" action="/skip/{p["id"]}"><input type="hidden" name="s" value="{sig_skip}"><button class="btn ghost" type="submit">Skip</button></form></div></li>"""
        )
    empty = "Nothing waiting for approval." if auto else "Nothing to repost right now."
    body = "".join(items) or f'<li class="empty">{empty}</li>'
    title, sub = (
        ("Approvals", "Approve a clip and it posts automatically at its slot.")
        if auto
        else ("Reposts", "Open the clip, tap Repost in the app, then tap Reposted here.")
    )
    return _page(
        title,
        f"""<p class="eyebrow">Auto Reposting</p><h1>{title}</h1>
<p class="muted">{sub}</p><ol class="picks">{body}</ol>""",
    )


# --- admin API ----------------------------------------------------------------------------------
@app.get("/api/state")
def state():
    clips = DB.rows("select * from clips order by coalesce(score, -1) desc, id desc limit 300")
    for c in clips:
        c["score_detail"] = json.loads(c["score_detail"] or "null")
        c["has_file"] = bool(c.pop("file_path"))
    picks = DB.rows(
        "select p.*, c.clipper, c.caption, c.post_url, c.score from picks p join clips c on c.id = p.clip_id "
        "order by p.due_at desc limit 200"
    )
    return {
        "clips": clips,
        "picks": picks,
        "history": ENGINE.insights(),
        "connections": ENGINE.connections(),
        "settings": DB.settings(),
        "mode": ENGINE.mode(),
        "notify": notify.channels(),
        "picks_url": ENGINE.picks_url(),
        "public_base": PUBLIC_BASE,
        "webhook_ready": bool(WEBHOOK_SECRET),
    }


class SettingsIn(BaseModel):
    mode: str | None = None
    require_approval: bool | None = None
    caption_template: str | None = None
    autopilot: bool | None = None
    threshold: int | None = None
    daily_cap: dict[str, int] | None = None
    min_gap_minutes: int | None = None
    creator: str | None = None
    required_name: str | None = None
    required_hashtag: str | None = None
    max_duration_s: int | None = None
    blocked_words: list[str] | None = None
    learn_after_hours: int | None = None


@app.post("/api/settings")
def settings(r: SettingsIn):
    values = {k: v for k, v in r.model_dump().items() if v is not None}
    if "threshold" in values and not 0 <= values["threshold"] <= 100:
        raise HTTPException(400, "Threshold must be between 0 and 100.")
    if "mode" in values and values["mode"] not in MODES:
        raise HTTPException(400, "Mode must be auto_post or one_tap.")
    if "caption_template" in values:
        try:
            values["caption_template"].format(hook="", clipper="", hashtags="")
        except (KeyError, IndexError, ValueError) as e:
            raise HTTPException(
                400, "The caption template may only use {hook}, {clipper} and {hashtags}."
            ) from e
    result = DB.update_settings(values)
    ENGINE.retrain()
    ENGINE.score_all()
    return result


@app.post("/api/import")
async def import_csv(file: UploadFile = File(...)):
    text = (await file.read()).decode("utf-8-sig", errors="replace")
    try:
        count = ENGINE.ingest_csv(text)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e
    ENGINE.score_all()
    return {"imported": count}


@app.post("/api/import-reposts")
async def import_reposts(text: str = Form(""), file: UploadFile | None = File(None)):
    if file is not None and file.filename:
        text = (await file.read()).decode("utf-8-sig", errors="replace")
    try:
        count = ENGINE.import_reposts(text)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e
    ENGINE.score_all()
    return {"imported": count}


class Flag(BaseModel):
    value: bool


@app.post("/api/clips/{clip_id}/approve")
def approve(clip_id: int, r: Flag):
    DB.execute(
        "update clips set approved = ?, state = case when state in ('picked','reposted') then state else 'new' end "
        "where id = ?",
        (int(r.value), clip_id),
    )
    ENGINE.score_all()
    return {"ok": True}


class PickIn(BaseModel):
    due_at: float | None = None


@app.post("/api/clips/{clip_id}/pick")
def pick(clip_id: int, r: PickIn):
    try:
        return {"picks": ENGINE.pick_clip(clip_id, r.due_at)}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/clips/{clip_id}/reposted")
def reposted(clip_id: int):
    try:
        ENGINE.mark_reposted(clip_id)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e
    return {"ok": True}


@app.post("/api/clips/{clip_id}/skip")
def skip(clip_id: int):
    DB.execute(
        "update clips set state = 'skipped' where id = ? and state != 'reposted'", (clip_id,)
    )
    return {"ok": True}


@app.post("/api/clips/{clip_id}/restore")
def restore(clip_id: int):
    DB.execute("update clips set state = 'new' where id = ? and state = 'skipped'", (clip_id,))
    ENGINE.score_all()
    return {"ok": True}


@app.delete("/api/picks/{pick_id}")
def unpick(pick_id: int):
    try:
        ENGINE.unpick(pick_id)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    ENGINE.score_all()
    return {"ok": True}


@app.post("/api/clips/{clip_id}/file")
async def clip_file(clip_id: int, file: UploadFile = File(...)):
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "File too large.")
    try:
        ENGINE.attach_file(clip_id, data, file.filename or "clip.mp4")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    ENGINE.score_all()
    return {"ok": True}


@app.post("/api/picks/{pick_id}/approve")
def pick_approve(pick_id: int):
    ENGINE.approve_pick(pick_id)
    return {"ok": True}


@app.post("/api/picks/{pick_id}/done")
def pick_done(pick_id: int):
    ENGINE.complete_pick(pick_id)
    return {"ok": True}


@app.post("/api/tick")
def tick():
    return ENGINE.tick()


@app.post("/api/test-notify")
def test_notify():
    if not notify.channels():
        raise HTTPException(
            400, "Set DISCORD_WEBHOOK_URL or TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID."
        )
    sent = notify.send(f"Auto Reposting is connected. Today's reposts: {ENGINE.picks_url()}")
    return {"sent": sent}


# --- OAuth (optional: reads the creator's own uploads as extra history) ---------------------------
PROVIDERS = {"tiktok": tiktok, "instagram": instagram}


@app.get("/connect/{platform}")
def connect(platform: str):
    provider = PROVIDERS.get(platform)
    if not provider:
        raise HTTPException(404, "Unknown platform.")
    try:
        url, state_value = provider.authorize_url(f"{PUBLIC_BASE}/oauth/{platform}/callback")
    except RuntimeError as e:
        raise HTTPException(400, str(e)) from e
    response = RedirectResponse(url, 302)
    response.set_cookie(
        f"oauth_{platform}",
        state_value,
        httponly=True,
        max_age=600,
        samesite="lax",
        secure=PUBLIC_BASE.startswith("https"),
    )
    return response


@app.get("/oauth/{platform}/callback")
def oauth_callback(
    platform: str, request: Request, code: str = "", state: str = "", error: str = ""
):
    provider = PROVIDERS.get(platform)
    expected = request.cookies.get(f"oauth_{platform}", "")
    if (
        not provider
        or error
        or not code
        or not expected
        or not hmac.compare_digest(state, expected)
    ):
        return RedirectResponse("/?connect=failed", 303)
    tokens = provider.exchange_code(code, f"{PUBLIC_BASE}/oauth/{platform}/callback")
    if platform == "instagram":
        account = instagram.me(tokens["access_token"]).get("username", "")
    else:
        account = tiktok.user_info(tokens["access_token"]).get("display_name", "")
    ENGINE.save_connection(platform, tokens, account)
    return RedirectResponse(f"/?connected={platform}", 303)


@app.post("/api/disconnect/{platform}")
def disconnect(platform: str):
    ENGINE.disconnect(platform)
    return {"ok": True}


def _start_worker() -> None:
    every = int(os.environ.get("AUTOREPOST_WORKER_SECONDS", "600"))
    if every > 0:
        threading.Thread(target=ENGINE.run_forever, args=(every,), daemon=True).start()


if __name__ == "__main__":
    if not ADMIN_TOKEN:
        print("ADMIN_TOKEN is not set: the console only accepts connections from this machine.")
    _start_worker()
    uvicorn.run(
        app,
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8120")),
        log_level="warning",
        proxy_headers=True,
    )
