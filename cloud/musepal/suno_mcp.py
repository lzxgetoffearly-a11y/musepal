"""Official Suno MCP transport and a user-authorized, standalone OAuth session."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import logging
import os
import secrets
import stat
import tempfile
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from .generators import GenerationError

MCP_URL = "https://api.suno.com/mcp"
RESOURCE_METADATA = "https://api.suno.com/.well-known/oauth-protected-resource/mcp"
ISSUER = "https://studio-api-prod.suno.com/api/v2/external/oauth"
AUTH_PATH = ("https://studio-api-prod.suno.com/.well-known/oauth-authorization-server"
             "/api/v2/external/oauth")
READ_SCOPES = "api:v0 library:read profile:read offline_access"
WRITE_SCOPES = "library:write credits:spend download"
USER_AGENT = "MusePal/0.1"


class SunoError(GenerationError):
    def __init__(self, code: str, *, fallback_safe: bool = False):
        self.fallback_safe = fallback_safe
        super().__init__(code)


def safe_error(payload: dict) -> str:
    # Don't copy an upstream URL, token, user's lyrics, or arbitrary body into logs.
    reason = payload.get("reason")
    code = payload.get("code")
    message = f"{payload.get('error', '')} {payload.get('message', '')}".lower()
    if ("copyright" in message or reason in ("copyright", "copyright_restricted", "copyright_violation")
            or code in ("copyright_restriction", "copyright_violation")):
        return "suno_copyright_rejected"
    if (reason in ("content_safety", "content_policy", "moderation", "unsafe_content")
            or code in ("content_policy_violation", "content_rejected", "safety_rejected")
            or "content policy" in message or "content safety" in message or "moderation" in message):
        return "suno_content_rejected"
    if code in (502, 503, 504):
        return "suno_unavailable"
    if (code in ("insufficient_credits", "quota_exceeded", 402)
            or reason in ("quota_exhausted", "daily_limit_exceeded")):
        return "suno_quota"
    if code in ("rate_limited", 429):
        return "suno_rate_limited"
    if code in ("feature_not_on_plan", "user_principal_required", "forbidden", "unauthorized", 401, 403):
        return "suno_permission"
    return "suno_generation_failed"


def _json(http: httpx.Client, method: str, url: str, error: str, **kwargs) -> dict:
    try:
        response = http.request(method, url, **kwargs)
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict):
            return data
    except httpx.TimeoutException:
        raise SunoError("suno_timeout") from None
    except (httpx.HTTPError, ValueError):
        pass
    raise SunoError(error)


def _private_json(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".suno-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            json.dump(data, fp)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _issuer_url(url: str) -> bool:
    return isinstance(url, str) and url.startswith(ISSUER + "/")


def open_http() -> httpx.Client:
    # The default INFO request logs contain complete presigned asset URLs.
    for logger in ("httpx", "httpcore"):
        logging.getLogger(logger).setLevel(logging.WARNING)
    return httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=False, timeout=15)


def authorize(path: Path, *, port: int = 8767, generation: bool = False,
              open_browser=webbrowser.open, timeout: float = 180) -> None:
    """Request consent for MusePal's own public OAuth client via a loopback callback."""
    scopes = READ_SCOPES + (f" {WRITE_SCOPES}" if generation else "")
    redirect = f"http://127.0.0.1:{port}/callback"
    with open_http() as http:
        resource = _json(http, "GET", RESOURCE_METADATA, "suno_oauth_discovery")
        metadata = _json(http, "GET", AUTH_PATH, "suno_oauth_discovery")
        if (resource.get("resource") != MCP_URL or ISSUER not in resource.get("authorization_servers", [])
                or metadata.get("issuer") != ISSUER
                or not all(_issuer_url(metadata.get(key)) for key in (
                    "registration_endpoint", "authorization_endpoint", "token_endpoint"))):
            raise SunoError("suno_oauth_discovery")
        registration = _json(http, "POST", metadata["registration_endpoint"], "suno_oauth_registration",
                             json={"client_name": "MusePal local integration prototype",
                                   "redirect_uris": [redirect], "grant_types": [
                                       "authorization_code", "refresh_token"],
                                   "response_types": ["code"], "token_endpoint_auth_method": "none",
                                   "scope": scopes})
        client_id = registration["client_id"]
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        state = secrets.token_urlsafe(32)
        query = urlencode({"response_type": "code", "client_id": client_id, "redirect_uri": redirect,
                           "scope": scopes, "state": state, "code_challenge": challenge,
                           "code_challenge_method": "S256", "resource": MCP_URL})
        result = {}

        class Callback(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass  # The query contains a one-time code.

            def do_GET(self):
                parsed = urlsplit(self.path)
                response = parse_qs(parsed.query)
                returned_state = response.get("state", [""])[0]
                if parsed.path != "/callback" or not secrets.compare_digest(returned_state, state):
                    self.send_error(400)
                    return
                result["code"] = response.get("code", [None])[0]
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Authorization received. Return to MusePal.")

        with HTTPServer(("127.0.0.1", port), Callback) as server:
            server.timeout = 1
            open_browser(f'{metadata["authorization_endpoint"]}?{query}')
            deadline = time.monotonic() + timeout
            while not result and time.monotonic() < deadline:
                server.handle_request()
        if not result.get("code"):
            raise SunoError("suno_oauth_consent_incomplete")
        tokens = _json(http, "POST", metadata["token_endpoint"], "suno_oauth_token",
                       data={"grant_type": "authorization_code", "client_id": client_id,
                             "redirect_uri": redirect, "code": result["code"],
                             "code_verifier": verifier, "resource": MCP_URL})
        _private_json(path, _token_record(tokens, {
            "client_id": client_id, "token_endpoint": metadata["token_endpoint"], "scope": scopes,
        }))


def _token_record(tokens: dict, previous: dict) -> dict:
    try:
        access = tokens["access_token"]
        ttl = float(tokens["expires_in"])
        if not isinstance(access, str) or not access or not 0 < ttl < float("inf"):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise SunoError("suno_oauth_token") from None
    return previous | {
        "access_token": access, "refresh_token": tokens.get("refresh_token", previous.get("refresh_token")),
        "expires_at": time.time() + ttl, "scope": tokens.get("scope", previous.get("scope")),
    }


class TokenFile:
    def __init__(self, path: Path, http: httpx.Client):
        self.path = path
        self.http = http

    def access(self, rejected: str | None = None) -> str:
        try:
            fd = os.open(self.path.with_suffix(".lock"),
                         os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "r+") as lock:
                self._assert_private(lock.fileno())
                fcntl.flock(lock, fcntl.LOCK_EX)
                fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd) as token:
                    self._assert_private(token.fileno())
                    data = json.load(token)
                access = data["access_token"]
                if not isinstance(access, str) or not access:
                    raise SunoError("suno_oauth_file")
                if access != rejected and data["expires_at"] > time.time() + 45:
                    return access
                if not data.get("refresh_token") or not _issuer_url(data["token_endpoint"]):
                    raise SunoError("suno_oauth_reauthorize")
                try:
                    tokens = _json(self.http, "POST", data["token_endpoint"], "suno_oauth_reauthorize",
                                   data={"grant_type": "refresh_token", "client_id": data["client_id"],
                                         "refresh_token": data["refresh_token"], "resource": MCP_URL})
                except SunoError as error:
                    if error.code == "suno_timeout":
                        raise SunoError("suno_oauth_refresh_unavailable") from None
                    raise
                data = _token_record(tokens, data)
                _private_json(self.path, data)
                return data["access_token"]
        except (OSError, ValueError, KeyError, TypeError):
            raise SunoError("suno_oauth_file") from None



    @staticmethod
    def _assert_private(fd: int) -> None:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise SunoError("suno_oauth_file_permissions")


class McpClient:
    """Small synchronous MCP Streamable HTTP client, accepting JSON and SSE replies."""

    def __init__(self, http: httpx.Client, token: TokenFile):
        self.http = http
        self.token = token
        self.session = None
        self.version = "2025-06-18"
        self.serial = 0
        self.ready = False

    def _rpc(self, method: str, params: dict, timeout: float = 20, *,
             notify: bool = False, refresh_and_retry: bool = True) -> dict:
        self.serial += 1
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            message["id"] = self.serial
        access = self.token.access()
        for attempt in range(2):
            headers = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {access}",
                       "MCP-Protocol-Version": self.version}
            if self.session:
                headers["Mcp-Session-Id"] = self.session
            try:
                with self.http.stream("POST", MCP_URL, json=message, headers=headers, timeout=timeout) as reply:
                    if reply.status_code == 401 and attempt == 0 and refresh_and_retry:
                        access = self.token.access(rejected=access)
                        continue
                    if reply.is_error:
                        raise SunoError(safe_error({"code": reply.status_code}))
                    self.session = reply.headers.get("Mcp-Session-Id", self.session)
                    if notify:
                        return {}
                    response = self._read_reply(reply, time.monotonic() + timeout)
                    if not isinstance(response, dict) or response.get("id", self.serial) != self.serial:
                        raise SunoError("suno_mcp_response")
                    if "result" in response and isinstance(response["result"], dict):
                        return response["result"]
                    raise SunoError(safe_error(response.get("error", {})))
            except httpx.TimeoutException:
                raise SunoError("suno_timeout") from None
            except httpx.RequestError:
                raise SunoError("suno_transport") from None
            except ValueError:
                raise SunoError("suno_mcp_response") from None
        raise SunoError("suno_permission")

    def _read_reply(self, reply: httpx.Response, deadline: float) -> dict:
        if "text/event-stream" not in reply.headers.get("Content-Type", ""):
            reply.read()
            return reply.json()
        lines = []
        for line in reply.iter_lines():
            if time.monotonic() >= deadline:
                raise SunoError("suno_timeout")
            if line.startswith("data:"):
                lines.append(line.removeprefix("data:").lstrip(" "))
            elif not line and lines:
                item = json.loads("\n".join(lines))
                if isinstance(item, dict) and item.get("id") == self.serial:
                    return item
                lines.clear()
        raise SunoError("suno_mcp_response")

    def initialize(self, timeout: float = 20) -> None:
        if not self.ready:
            result = self._rpc("initialize", {"protocolVersion": self.version, "capabilities": {},
                                              "clientInfo": {"name": "MusePal", "version": "0.1.0"}}, timeout)
            version = result.get("protocolVersion")
            if not isinstance(version, str):
                raise SunoError("suno_mcp_response")
            self.version = version
            self._rpc("notifications/initialized", {}, timeout, notify=True)
            self.ready = True

    def list_tools(self) -> list[dict]:
        self.initialize()
        tools = []
        params = {}
        while True:
            result = self._rpc("tools/list", params)
            tools.extend(result["tools"])
            if not result.get("nextCursor"):
                return tools
            params = {"cursor": result["nextCursor"]}

    def call(self, name: str, arguments: dict, *, timeout: float = 20) -> dict:
        self.initialize(timeout)
        can_spend = name in ("audio-covers-create", "audio-download")
        result = self._rpc("tools/call", {"name": name, "arguments": arguments}, timeout,
                           refresh_and_retry=not can_spend)
        data = result.get("structuredContent")
        if result.get("isError"):
            # Log why Suno refused a tool call (code/message only, never credentials).
            import logging
            detail = data if isinstance(data, dict) else [p.get("text", "")[:300] for p in result.get("content", [])
                                                         if isinstance(p, dict)]
            if isinstance(detail, dict):
                detail = {k: detail[k] for k in ("code", "error", "message", "reason", "detail") if k in detail}
            logging.getLogger("musepal.suno").warning("tool %s isError=%s detail=%s", name,
                                                      result.get("isError"), str(detail)[:500])
        if data is None:
            try:
                data = next(json.loads(part["text"]) for part in result["content"] if part["type"] == "text")
            except (KeyError, StopIteration, ValueError):
                raise SunoError("suno_mcp_response") from None
        if not isinstance(data, dict):
            raise SunoError("suno_mcp_response")
        if result.get("isError") or ("code" in data and "error" in data):
            if data.get("code") == "not_ready":  # source upload still finishing: nothing was created, safe to retry
                raise SunoError("suno_not_ready")
            raise SunoError(safe_error(data))
        return data
