"""One private installation per creator. Never return CDP or context secrets to the UI."""

import json
import os
import re
import threading
import time
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from fastapi.responses import JSONResponse

import native_worker as native


def api(method, path, body=None):
    response = httpx.request(
        method,
        "https://api.browserbase.com/v1/" + path,
        headers={"X-BB-API-Key": os.environ["BROWSERBASE_API_KEY"]},
        json=body,
        timeout=25,
    )
    response.raise_for_status()
    return response.json() if response.content else {}


def project():
    return {"projectId": os.environ["BROWSERBASE_PROJECT_ID"]}


def session(context, login=False):
    return api(
        "POST",
        "sessions",
        {
            **project(),
            "keepAlive": True,
            "timeout": 600 if login else 120,
            "browserSettings": {
                "context": {"id": context, "persist": True},
                "recordSession": False,
                "logSession": False,
                "solveCaptchas": False,
            },
        },
    )


def release(sid):
    api("POST", "sessions/" + sid, {**project(), "status": "REQUEST_RELEASE"})


def visit(url, action):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(url, timeout=15000)
        page = browser.contexts[0].pages[0]
        page.set_default_timeout(10000)
        action(page)


class Cloud:
    def __init__(self, engine):
        self.engine = engine
        self.db = engine.db
        self.lock = threading.Lock()
        self.db.execute("create table if not exists cloud (site text primary key, secret text)")

    def get(self, site):
        row = self.db.row("select secret from cloud where site=?", (site,))
        if not row:
            return {"state": "off"}
        return json.loads(self.engine.fernet.decrypt(row["secret"].encode()))

    def save(self, site, data):
        sealed = self.engine.fernet.encrypt(json.dumps(data).encode()).decode()
        self.db.execute("insert or replace into cloud values (?,?)", (site, sealed))

    def connect(self, site, account):
        handle = account.lower().strip().removeprefix("@")
        if not re.fullmatch(r"[a-z0-9_.]{1,30}", handle):
            raise HTTPException(400, "Enter the creator handle.")
        if self.get(site)["state"] != "off":
            raise HTTPException(409, "Disconnect the existing browser first.")
        context = api("POST", "contexts", project())["id"]
        data = {"state": "paused", "context": context, "handle": handle}
        self.save(site, data)
        remote = session(context, login=True)
        sid = remote["id"]
        data.update(sid=sid, url=remote["connectUrl"], expires=time.time() + 570)
        self.save(site, data)
        home = "https://www." + site + ".com/"
        visit(data["url"], lambda page: page.goto(home, wait_until="domcontentloaded"))
        link = api("GET", f"sessions/{sid}/debug")["debuggerFullscreenUrl"]
        parsed = urlsplit(link)
        if parsed.scheme != "https" or not (parsed.hostname or "").endswith(".browserbase.com"):
            raise ValueError("Unexpected live view host")
        data["state"] = "login"
        self.save(site, data)
        return {"live": link}

    def enable(self, site, mode):
        data = self.get(site)
        if data["state"] != "login" or data["expires"] < time.time():
            raise HTTPException(409, "Login expired. Disconnect and reconnect.")

        def check(page):
            if urlsplit(page.url).hostname != "www." + site + ".com":
                raise ValueError("Return to the platform home page")
            native.verify_account(page, site, data["handle"])

        visit(data["url"], check)
        release(data["sid"])
        floor = self.db.row("select coalesce(max(id),0) as n from clips")["n"]
        self.save(
            site,
            {
                "state": "active",
                "mode": mode,
                "context": data["context"],
                "handle": data["handle"],
                "after": floor,
                "ready": time.time() + 60,
            },
        )
        self.db.update_settings({"autopilot": True})
        return {"ok": True}

    def disconnect(self, site):
        data = self.get(site)
        if "context" in data:
            data["state"] = "paused"
            self.save(site, data)
            if data.get("sid") and data.get("expires", 0) > time.time():
                try:
                    release(data["sid"])
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code not in (404, 409):
                        raise
            try:
                api("DELETE", "contexts/" + data["context"])
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 404:
                    raise
        self.db.execute("delete from cloud where site=?", (site,))
        return {"ok": True}

    def pending(self, site, data):
        if data.get("mode") != "approval" or data["state"] != "active":
            return []
        rows = []
        for pick in self.engine.due_picks(include_future=True):
            if pick["platform"] != site or pick["status"] != "scheduled":
                continue
            if pick["clip_id"] <= data["after"] or not native.eligible(self.engine, site, pick):
                continue
            try:
                native.original(site, pick["post_url"])
            except ValueError:
                continue
            rows.append(
                {
                    "id": pick["id"],
                    "url": pick["post_url"],
                    "due": pick["due_at"],
                    "approved": self.allowed(data, pick),
                }
            )
        return rows

    @staticmethod
    def allowed(data, pick):
        if data.get("mode", "auto") == "auto":
            return True
        return data.get("approved", {}).get(str(pick["id"])) == pick["post_url"]

    def decide(self, site, action, payload):
        data = self.get(site)
        if data["state"] != "active" or data["handle"] != payload.get("handle"):
            raise HTTPException(409, "Refresh the account.")
        if action == "mode":
            data["mode"] = payload["mode"]
            data["approved"] = {}
        else:
            rows = {str(row["id"]): row for row in self.pending(site, data)}
            key = str(payload.get("id"))
            if key not in rows or rows[key]["url"] != payload.get("url"):
                raise HTTPException(409, "This clip changed. Refresh the queue.")
            data["approved"] = {k: v["url"] for k, v in rows.items() if v["approved"]}
            if action == "approve":
                data["approved"][key] = rows[key]["url"]
            else:
                data["approved"].pop(key, None)
        self.save(site, data)
        return {"ok": True}

    def step(self, site):
        data = self.get(site)
        if data["state"] != "active" or time.time() < data["ready"]:
            return
        if not self.db.settings()["autopilot"]:
            return
        for pick in self.engine.due_picks():
            if pick["platform"] != site or pick["status"] != "scheduled":
                continue
            if pick["clip_id"] <= data["after"]:
                continue
            if not self.allowed(data, pick) or not native.eligible(self.engine, site, pick):
                continue
            try:
                native.original(site, pick["post_url"])
                remote = session(data["context"])

                def dispatch(page, selected=pick):
                    native.process(self.engine, page, site, data["handle"], selected)

                try:
                    visit(remote["connectUrl"], dispatch)
                finally:
                    release(remote["id"])
                data["ready"] = time.time() + 60
            except Exception:
                data["state"] = "paused"
            self.save(site, data)
            return

    def loop(self):
        while True:
            for site in native.PATHS:
                try:
                    with self.lock:
                        self.step(site)
                except Exception:
                    print("Cloud worker unavailable for", site, flush=True)
            time.sleep(30)


def install(app, engine):
    cloud = Cloud(engine)

    @app.get("/api/cloud")
    def status():
        result = {}
        for site in native.PATHS:
            data = cloud.get(site)
            result[site] = {
                "state": data["state"],
                "handle": data.get("handle", ""),
                "mode": data.get("mode", "auto" if data["state"] == "active" else "approval"),
                "pending": cloud.pending(site, data),
                "running": engine.db.settings()["autopilot"],
            }
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/api/cloud/{site}/{action}")
    def change(site: str, action: str, payload: dict):
        actions = ("connect", "enable", "disconnect", "mode", "approve", "revoke")
        if site not in native.PATHS or action not in actions:
            raise HTTPException(404)
        if action in ("enable", "mode") and payload.get("mode") not in ("auto", "approval"):
            raise HTTPException(400, "Choose a repost mode.")
        with cloud.lock:
            try:
                if action == "connect":
                    result = cloud.connect(site, str(payload.get("account", "")))
                elif action == "enable":
                    result = cloud.enable(site, payload["mode"])
                elif action in ("approve", "revoke", "mode"):
                    result = cloud.decide(site, action, payload)
                else:
                    result = cloud.disconnect(site)
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(502, "Check the account and browser connection.") from None
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    return cloud
