"""Minimal JSON HTTP client on urllib. Replaceable in tests through ``set_transport``."""

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

Transport = Callable[[str, str, dict, bytes | None], tuple[int, bytes]]


class HttpError(RuntimeError):
    """Non-2xx response, with the status and decoded body."""

    def __init__(self, status: int, body: dict | str) -> None:
        super().__init__(f"HTTP {status}: {body}")
        self.status = status
        self.body = body


def _urllib(method: str, url: str, headers: dict, data: bytes | None) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


_transport: Transport = _urllib


def set_transport(fn: Transport | None) -> None:
    """Swap the transport (tests); None restores urllib."""
    global _transport
    _transport = fn or _urllib


def request(
    method: str,
    url: str,
    *,
    params: dict | None = None,
    json_body: dict | None = None,
    form: dict | None = None,
    data: bytes | None = None,
    headers: dict | None = None,
) -> dict:
    """Send a request and return the decoded JSON body; raise HttpError on failure."""
    headers = dict(headers or {})
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    if json_body is not None:
        data = json.dumps(json_body).encode()
        headers.setdefault("Content-Type", "application/json; charset=UTF-8")
    elif form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    status, raw = _transport(method, url, headers, data)
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        body = raw.decode(errors="replace")
    if not 200 <= status < 300:
        raise HttpError(status, body)
    return body if isinstance(body, dict) else {"raw": body}
