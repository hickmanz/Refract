"""Tiny HTTP client for the running Refract app (loopback only).

The app is found through ``REFRACT_URL`` or by scanning 127.0.0.1 ports 8780-8800 for ``/api/health``.
Hosts other than loopback are refused: the local API has no authentication.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

PORT_RANGE = range(8780, 8801)
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
TIMEOUT_S = 60.0
NOT_RUNNING = "Refract is not running (or not reachable on 127.0.0.1 ports 8780-8800). Start Refract, then retry."


class RefractError(Exception):
    """A problem the agent can read and act on (app not running, bad id, server error)."""


def check_loopback(url: str) -> str:
    """Normalised base URL; raises ``RefractError`` unless it points at this machine."""
    parsed = urllib.parse.urlparse(url if "://" in url else "http://" + url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in LOOPBACK_HOSTS:
        raise RefractError(f"Refusing to talk to '{url}': only loopback addresses (127.0.0.1, localhost) are allowed.")
    netloc = f"[{host}]" if ":" in host else host
    if parsed.port:
        netloc += f":{parsed.port}"
    return f"{parsed.scheme}://{netloc}"


# (method, url, body or None, timeout) -> (status, content type, bytes). Tests replace this.
Transport = Callable[[str, str, "bytes | None", float], "tuple[int, str, bytes]"]


def _urllib_transport(method: str, url: str, body: bytes | None, timeout: float) -> tuple[int, str, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers={"Content-Type": "application/json"} if body else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", ""), exc.read()


class RefractClient:
    def __init__(self, transport: Transport | None = None, base_url: str | None = None):
        self._transport: Transport = transport or _urllib_transport
        self._base: str | None = check_loopback(base_url) if base_url else None

    # -- discovery -----------------------------------------------------------------------------------------------
    def _probe(self, base: str) -> bool:
        try:
            status, _, data = self._transport("GET", base + "/api/health", None, 1.5)
            return status == 200 and json.loads(data.decode("utf-8")).get("app") == "refract"
        except Exception:
            return False

    def base_url(self) -> str:
        env = os.environ.get("REFRACT_URL", "").strip()
        if env:
            base = check_loopback(env)  # refuses non-loopback even if cached below
            if self._base != base:
                if not self._probe(base):
                    raise RefractError(f"No Refract app answers at {base} (REFRACT_URL). Start Refract, then retry.")
                self._base = base
            return base
        if self._base and self._probe(self._base):
            return self._base
        self._base = None
        for port in PORT_RANGE:
            base = f"http://127.0.0.1:{port}"
            if self._probe(base):
                self._base = base
                return base
        raise RefractError(NOT_RUNNING)

    # -- requests ------------------------------------------------------------------------------------------------
    def _request(self, method: str, path: str, params: dict | None, body: Any = None, timeout: float = TIMEOUT_S) -> tuple[str, bytes]:
        base = self.base_url()
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        url = base + path + ("?" + urllib.parse.urlencode(clean) if clean else "")
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        try:
            status, ctype, data = self._transport(method, url, raw, timeout)
        except (urllib.error.URLError, ConnectionError, OSError) as exc:
            self._base = None
            if isinstance(getattr(exc, "reason", exc), TimeoutError) or "timed out" in str(exc):
                raise RefractError(f"Refract did not answer {path} within {timeout:.0f} s.") from exc
            raise RefractError(NOT_RUNNING) from exc
        if status >= 400:
            detail = ""
            try:
                detail = json.loads(data.decode("utf-8")).get("detail", "")
            except Exception:
                detail = data[:200].decode("utf-8", "replace")
            if isinstance(detail, (list, dict)):
                detail = json.dumps(detail)[:300]
            hint = {404: "Not found (check the id; use list_projects / list_runs).", 400: "Bad request.", 422: "Invalid parameters."}.get(status, "Server error.")
            raise RefractError(f"{method} {path} failed with HTTP {status}: {detail or hint}")
        return ctype, data

    def get_json(self, path: str, params: dict | None = None, timeout: float = TIMEOUT_S) -> Any:
        ctype, data = self._request("GET", path, params, timeout=timeout)
        try:
            return json.loads(data.decode("utf-8"))
        except ValueError as exc:
            raise RefractError(f"GET {path} returned something that is not JSON.") from exc

    def post_json(self, path: str, body: Any, params: dict | None = None, timeout: float = TIMEOUT_S) -> Any:
        ctype, data = self._request("POST", path, params, body=body, timeout=timeout)
        try:
            return json.loads(data.decode("utf-8"))
        except ValueError as exc:
            raise RefractError(f"POST {path} returned something that is not JSON.") from exc

    def get_bytes(self, path: str, params: dict | None = None, timeout: float = TIMEOUT_S) -> bytes:
        return self._request("GET", path, params, timeout=timeout)[1]


_client = RefractClient()


def get_client() -> RefractClient:
    return _client


def set_client(client: RefractClient) -> None:
    """Replace the shared client (tests)."""
    global _client
    _client = client
