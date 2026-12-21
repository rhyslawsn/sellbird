"""Remote MCP endpoint for a hosted Sellbird (Railway deploy).

The stock MCP server (`sellbird mcp`) is launched by an agent on the same
computer over stdio. This serves the very same tools (sellbird.mcp_server.
build_server) over streamable HTTP at /mcp on the dashboard's own port, so an
agent that is not on this machine can use them.

Same limits as the local agent: every call goes to the dashboard's loopback
API with the AGENT token (data/agent-token), so sellbird/agent_policy.py still
refuses approving, sending, resuming, settings, keys and deletes. The agent
never sees the dashboard token.

The only way in is OAuth. An agent registers, sends the person to /authorize,
and waits until they approve it on their dashboard (Your agent), matching a
short code. Off until switched on there. The same wrapper receives the site
sign-in's return (sellbird.site_auth).
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import os
import secrets
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams,
                                      OAuthAuthorizationServerProvider, RefreshToken, RegistrationError,
                                      construct_redirect_uri)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from sellbird import mcp_cards, mcp_server, site_auth
from sellbird.dashboard_auth import TokenError, load_or_create_token
from sellbird.mcp_server import AGENT_TOKEN_NAME, CoreClient, CoreUnavailable

logger = logging.getLogger(__name__)
MCP_PATH = "/mcp"
WAIT_PATH = "/oauth/wait"
OAUTH_PATHS = ("/authorize", "/token", "/register", "/revoke", WAIT_PATH)
# Where an agent may be sent back to: known agent hosts over https, or this computer.
CLIENT_HOSTS = ("claude.ai", "claude.com", "chatgpt.com", "grok.com", "x.ai", "cursor.com")
# Grok Bot and Cursor may register their app link next to the web and loopback ones, so it must pass too.
APP_REDIRECTS = ("cursor://anysphere.cursor-mcp/oauth/callback",)
LOOPBACK = ("127.0.0.1", "localhost", "::1")
ACCESS_SECONDS, REFRESH_SECONDS = 3600, 30 * 86400
PENDING_SECONDS, CODE_SECONDS = 600, 300
MAX_CLIENTS, MAX_PENDING = 100, 10

access: "AgentAccess | None" = None   # set by wrap(); the dashboard's routes read it


class RemoteCoreClient(CoreClient):
    """CoreClient for a dashboard running in this same process."""

    def __init__(self, data_dir: Path, port: int):
        super().__init__(data_dir)
        self.internal = f"http://127.0.0.1:{port}/"

    async def _connection(self) -> tuple[str, str]:
        try:
            token = load_or_create_token(self.data_dir / AGENT_TOKEN_NAME)
        except TokenError:
            raise CoreUnavailable() from None
        return self.internal, token


def public_base() -> str | None:
    explicit = os.environ.get("SELLBIRD_PUBLIC_URL", "").strip()
    if explicit:
        return explicit.rstrip("/") + "/"
    host = (os.environ.get("SELLBIRD_ALLOWED_HOSTS", "").split(",")[0] or
            os.environ.get("RAILWAY_PUBLIC_DOMAIN", "")).strip()
    return f"https://{host}/" if host else None


def _allowed_redirect(uri: str) -> bool:
    if uri in APP_REDIRECTS:
        return True
    parts = urlsplit(uri)
    host = (parts.hostname or "").lower()
    if parts.scheme == "http":
        return host in LOOPBACK
    return parts.scheme == "https" and (host in LOOPBACK or any(
        host == h or host.endswith("." + h) for h in CLIENT_HOSTS))


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()


class AgentAccess(OAuthAuthorizationServerProvider):
    """Who may use /mcp. Clients and token digests are kept in data/mcp-oauth.json;
    waiting requests and codes live in memory."""

    def __init__(self, data_dir: Path, public: str | None):
        self.path = Path(data_dir) / "mcp-oauth.json"
        self.public = public
        self.pending: dict[str, dict] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        self.data = {"enabled": None, "clients": {}, "approved": {}, "access": {}, "refresh": {}, **saved}

    def _save(self) -> None:
        now = time.time()
        for kind in ("access", "refresh"):
            self.data[kind] = {k: v for k, v in self.data[kind].items() if v["expires"] > now}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(self.data, f)
        os.replace(tmp, self.path)

    # --- the owner's side (dashboard routes) ---
    @property
    def enabled(self) -> bool:
        if not self.public:
            return False
        saved = self.data["enabled"]
        # A deploy that had the old key set had remote agents on: keep them on until switched off.
        return bool(os.environ.get("SELLBIRD_MCP_TOKEN", "").strip()) if saved is None else saved

    def set_enabled(self, on: bool) -> None:
        self.data["enabled"] = bool(on)
        if not on:
            self.pending.clear()
            self.codes.clear()
        self._save()

    def overview(self) -> dict:
        self._sweep()
        live = {v["client_id"] for v in self.data["refresh"].values() if v["expires"] > time.time()}
        return {
            "available": bool(self.public), "enabled": self.enabled,
            "url": self.public + MCP_PATH.lstrip("/") if self.public else "",
            "pending": [{"id": k, "name": v["name"], "host": v["host"], "code": v["match"]}
                        for k, v in self.pending.items() if v["decision"] is None],
            "connected": [{"id": k, **v} for k, v in self.data["approved"].items() if k in live],
        }

    def decide(self, request_id: str, approve: bool) -> bool:
        self._sweep()
        waiting = self.pending.get(request_id)
        if not waiting or waiting["decision"] is not None:
            return False
        waiting["decision"] = bool(approve)
        return True

    def disconnect(self, client_id: str) -> bool:
        found = self.data["approved"].pop(client_id, None) is not None
        for kind in ("access", "refresh"):
            self.data[kind] = {k: v for k, v in self.data[kind].items() if v["client_id"] != client_id}
        self.data["clients"].pop(client_id, None)
        self._save()
        return found

    def _sweep(self) -> None:
        now = time.time()
        self.pending = {k: v for k, v in self.pending.items() if v["expires"] > now}
        self.codes = {k: v for k, v in self.codes.items() if v.expires_at > now}

    # --- the agent's side (MCP SDK provider) ---
    async def get_client(self, client_id):
        saved = self.data["clients"].get(client_id)
        return OAuthClientInformationFull.model_validate(saved) if saved else None

    async def register_client(self, client_info):
        refused = [str(u)[:200] for u in client_info.redirect_uris or [] if not _allowed_redirect(str(u))]
        if refused:
            logger.warning(f"Remote agent refused, return addresses not allowed: {refused[:5]}")
            raise RegistrationError("invalid_redirect_uri", "Sellbird only connects known agent hosts or this computer.")
        clients = self.data["clients"]
        for old in [k for k in clients if k not in self.data["approved"]]:
            if len(clients) < MAX_CLIENTS:
                break
            del clients[old]
        clients[client_info.client_id] = client_info.model_dump(mode="json", exclude_none=True)
        self._save()

    async def authorize(self, client, params: AuthorizationParams) -> str:
        self._sweep()
        while len(self.pending) >= MAX_PENDING:
            del self.pending[next(iter(self.pending))]
        request_id = secrets.token_urlsafe(32)
        self.pending[request_id] = {
            "client_id": client.client_id, "name": (client.client_name or "An agent")[:80], "params": params,
            "host": urlsplit(str(params.redirect_uri)).hostname or "", "decision": None,
            "match": f"{secrets.randbelow(10 ** 6):06d}", "expires": time.time() + PENDING_SECONDS}
        return f"{self.public}{WAIT_PATH.lstrip('/')}?id={request_id}"

    def outcome(self, request_id: str) -> tuple[str, str]:
        """For the waiting page: ('wait', code), ('go', redirect) or ('gone', '')."""
        self._sweep()
        waiting = self.pending.get(request_id)
        if not waiting or not self.enabled:
            return "gone", ""
        if waiting["decision"] is None:
            return "wait", waiting["match"]
        del self.pending[request_id]
        params = waiting["params"]
        if not waiting["decision"]:
            return "go", construct_redirect_uri(str(params.redirect_uri), error="access_denied", state=params.state)
        code = secrets.token_urlsafe(32)
        self.codes[code] = AuthorizationCode(
            code=code, scopes=params.scopes or [], expires_at=time.time() + CODE_SECONDS,
            client_id=waiting["client_id"], code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly, resource=params.resource)
        self.data["approved"][waiting["client_id"]] = {
            "name": waiting["name"], "host": waiting["host"], "since": int(time.time())}
        return "go", construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    def _issue(self, client_id: str, scopes: list[str]) -> OAuthToken:
        token, refresh, now = secrets.token_urlsafe(32), secrets.token_urlsafe(32), int(time.time())
        self.data["access"][_digest(token)] = {"client_id": client_id, "scopes": scopes, "expires": now + ACCESS_SECONDS}
        self.data["refresh"][_digest(refresh)] = {"client_id": client_id, "scopes": scopes,
                                                  "expires": now + REFRESH_SECONDS}
        self._save()
        return OAuthToken(access_token=token, token_type="Bearer", expires_in=ACCESS_SECONDS,
                          refresh_token=refresh, scope=" ".join(scopes) or None)

    async def load_authorization_code(self, client, authorization_code):
        self._sweep()
        found = self.codes.get(authorization_code)
        return found if found and found.client_id == client.client_id else None

    async def exchange_authorization_code(self, client, authorization_code):
        self.codes.pop(authorization_code.code, None)
        return self._issue(client.client_id, authorization_code.scopes)

    async def load_refresh_token(self, client, refresh_token):
        found = self.data["refresh"].get(_digest(refresh_token))
        if not found or found["client_id"] != client.client_id or found["expires"] <= time.time():
            return None
        return RefreshToken(token=refresh_token, client_id=client.client_id, scopes=found["scopes"],
                            expires_at=found["expires"])

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        self.data["refresh"].pop(_digest(refresh_token.token), None)
        return self._issue(client.client_id, scopes or refresh_token.scopes)

    async def load_access_token(self, token):
        found = self.data["access"].get(_digest(token))
        if not found or found["expires"] <= time.time():
            return None
        return AccessToken(token=token, client_id=found["client_id"], scopes=found["scopes"],
                           expires_at=found["expires"])

    async def revoke_token(self, token):
        self.disconnect(token.client_id)


def _bearer(scope) -> str:
    for k, v in scope.get("headers", []):
        if k == b"authorization":
            value = v.decode("latin-1")
            return value[7:].strip() if value.lower().startswith("bearer ") else ""
    return ""


async def _reply(send, status: int, body: bytes, headers=(), kind=b"text/plain; charset=utf-8"):
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", kind), (b"content-length", str(len(body)).encode()),
                            (b"cache-control", b"no-store"), *headers]})
    await send({"type": "http.response.body", "body": body})


def _page(title: str, text: str, refresh: bool = False) -> bytes:
    return ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            + ('<meta http-equiv="refresh" content="3">' if refresh else "")
            + f"<title>{html.escape(title)}</title><body style=\"font:16px/1.5 system-ui;max-width:32em;margin:15vh auto;"
            f"padding:0 20px\"><h1 style=\"font-size:22px\">{html.escape(title)}</h1>{text}").encode()


HTML = b"text/html; charset=utf-8"
LOCKED_DOWN = ((b"content-security-policy", b"default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"),
               (b"referrer-policy", b"no-referrer"))


async def _site_returned(scope, send) -> None:
    """Your site sent the browser back after its owner approved (or refused)."""
    query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
    one = lambda name: (query.get(name) or [""])[0]
    try:
        if one("error"):
            raise site_auth.SignInError("The sign-in was not approved on your site.")
        await asyncio.to_thread(site_auth.finish, one("state"), one("code"))
    except site_auth.SignInError as e:
        body = _page("Not connected", f"<p>{html.escape(str(e))}</p><p><a href=\"/#datasources\">Back to Sellbird</a></p>")
        return await _reply(send, 400, body, LOCKED_DOWN, HTML)
    try:  # say at once whether the site offers what brand research needs
        from sellbird import brand_research
        from sellbird.dashboard import _state
        result = await brand_research.test_connection()
        await _state().set_setting("brand_research_problem", "" if result["ok"] else result["message"])
    except Exception as e:
        logger.warning(f"Site sign-in saved; the test didn't run: {type(e).__name__}")
    await _reply(send, 302, b"", [(b"location", b"/#datasources")])


def wrap(dashboard_app, *, port: int, data_dir: Path | None = None):
    """The dashboard app with the site sign-in's return in front of it, and, on a
    hosted deploy, /mcp and its OAuth server."""
    global access
    from mcp.server.auth.routes import create_auth_routes, create_protected_resource_routes
    from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
    from mcp.server.transport_security import TransportSecuritySettings
    from pydantic import AnyHttpUrl
    from starlette.applications import Starlette

    from sellbird.paths import PROJECT_ROOT

    data = Path(data_dir) if data_dir else PROJECT_ROOT / "data"
    public = public_base()
    if public and not (public.startswith("https://") or urlsplit(public).hostname in LOOPBACK):
        logger.warning("The public address is not https: remote MCP stays off")
        public = None
    access = provider = AgentAccess(data, public)
    mcp_app = oauth_app = None
    if public:
        client = RemoteCoreClient(data, port)
        original = mcp_cards.sign_in_link  # dashboard_open links must point at the public address
        mcp_cards.sign_in_link = lambda base, code, page: original(public, code, page)
        server = mcp_server.build_server(lambda: client)
        # The token is the gate; the Host allowlist would only block the public name.
        mcp_app = server.streamable_http_app(
            streamable_http_path=MCP_PATH, stateless_http=True, json_response=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
        resource = AnyHttpUrl(public + MCP_PATH.lstrip("/"))
        oauth_app = Starlette(routes=[
            *create_auth_routes(provider, AnyHttpUrl(public),
                                client_registration_options=ClientRegistrationOptions(enabled=True),
                                revocation_options=RevocationOptions(enabled=True)),
            *create_protected_resource_routes(resource, [AnyHttpUrl(public)], resource_name="Sellbird"),
        ])
    resource_metadata = f"{public}.well-known/oauth-protected-resource{MCP_PATH}"

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            if mcp_app is None:
                return await dashboard_app(scope, receive, send)
            async with mcp_app.router.lifespan_context(mcp_app):
                await dashboard_app(scope, receive, send)
            return
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if path == site_auth.CALLBACK_PATH and scope.get("method") == "GET":
            return await _site_returned(scope, send)
        if not provider.enabled:
            return await dashboard_app(scope, receive, send)
        if path.rstrip("/") == MCP_PATH:
            if not await provider.load_access_token(_bearer(scope)):
                challenge = f'Bearer realm="sellbird", resource_metadata="{resource_metadata}"'
                return await _reply(send, 401, b"Unauthorized", [(b"www-authenticate", challenge.encode("latin-1"))])
            return await mcp_app(scope, receive, send)
        if path == WAIT_PATH and scope.get("method") == "GET":
            request_id = (parse_qs(scope.get("query_string", b"").decode("latin-1")).get("id") or [""])[0]
            what, value = provider.outcome(request_id)
            if what == "go":
                provider._save()
                return await _reply(send, 302, b"", [(b"location", value.encode("latin-1"))])
            if what == "gone":
                return await _reply(send, 400, _page("This request expired", "<p>Start again from your agent.</p>"),
                                    LOCKED_DOWN, HTML)
            return await _reply(send, 200, _page(
                "Approve this in Sellbird",
                f"<p>Open your Sellbird dashboard, go to <b>Your agent</b>, and approve the request showing</p>"
                f"<p style=\"font:600 32px ui-monospace,monospace\">{value}</p><p>This page moves on by itself.</p>",
                refresh=True), LOCKED_DOWN, HTML)
        if path in OAUTH_PATHS or path.startswith("/.well-known/oauth-"):
            if path == "/.well-known/oauth-protected-resource":
                scope = {**scope, "path": path + MCP_PATH, "raw_path": (path + MCP_PATH).encode()}
            return await oauth_app(scope, receive, send)
        await dashboard_app(scope, receive, send)

    return app
