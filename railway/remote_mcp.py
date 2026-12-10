"""Remote MCP endpoint for a hosted Sellbird (Railway deploy).

The stock MCP server (`sellbird mcp`) is launched by an agent on the same
computer over stdio. This serves the very same tools (sellbird.mcp_server.
build_server) over streamable HTTP at /mcp on the dashboard's own port, so an
agent that is not on this machine can use them.

Same limits as the local agent: every call goes to the dashboard's loopback
API with the AGENT token (data/agent-token), so sellbird/agent_policy.py still
refuses approving, sending, resuming, settings, keys and deletes. The agent
never sees the dashboard token.

Off unless SELLBIRD_MCP_TOKEN is set. Callers send it as
`Authorization: Bearer <token>` (preferred) or `?key=<token>` for clients
that can only take a URL.
"""
from __future__ import annotations

import hmac
import logging
import os
from pathlib import Path
from urllib.parse import parse_qs

from sellbird import mcp_cards, mcp_server
from sellbird.dashboard_auth import TokenError, load_or_create_token
from sellbird.mcp_server import AGENT_TOKEN_NAME, CoreClient, CoreUnavailable

logger = logging.getLogger(__name__)
MCP_PATH = "/mcp"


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


def _public_base() -> str | None:
    explicit = os.environ.get("SELLBIRD_PUBLIC_URL", "").strip()
    if explicit:
        return explicit.rstrip("/") + "/"
    host = (os.environ.get("SELLBIRD_ALLOWED_HOSTS", "").split(",")[0] or
            os.environ.get("RAILWAY_PUBLIC_DOMAIN", "")).strip()
    return f"https://{host}/" if host else None


def _token_ok(scope, expected: str) -> bool:
    supplied = ""
    for k, v in scope.get("headers", []):
        if k == b"authorization":
            value = v.decode("latin-1")
            if value.lower().startswith("bearer "):
                supplied = value[7:].strip()
            break
    if not supplied:
        q = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        supplied = (q.get("key") or [""])[0]
    return bool(supplied) and hmac.compare_digest(supplied.encode(), expected.encode())


async def _reply(send, status: int, body: bytes, headers=()):
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                            (b"content-length", str(len(body)).encode()), *headers]})
    await send({"type": "http.response.body", "body": body})


def wrap(dashboard_app, *, port: int, data_dir: Path | None = None):
    """The dashboard app with /mcp in front of it. Unchanged when no token is set."""
    expected = os.environ.get("SELLBIRD_MCP_TOKEN", "").strip()
    if not expected:
        return dashboard_app
    if len(expected) < 24:
        logger.warning("SELLBIRD_MCP_TOKEN is shorter than 24 characters: remote MCP stays off")
        return dashboard_app

    from mcp.server.transport_security import TransportSecuritySettings
    from sellbird.paths import PROJECT_ROOT

    data = Path(data_dir) if data_dir else PROJECT_ROOT / "data"
    client = RemoteCoreClient(data, port)
    public = _public_base()
    if public:  # dashboard_open links must point at the public address, not 127.0.0.1
        original = mcp_cards.sign_in_link
        mcp_cards.sign_in_link = lambda base, code, page: original(public, code, page)

    server = mcp_server.build_server(lambda: client)
    # The bearer token is the gate; the Host allowlist would only block the public name.
    mcp_app = server.streamable_http_app(
        streamable_http_path=MCP_PATH, stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            async with mcp_app.router.lifespan_context(mcp_app):
                await dashboard_app(scope, receive, send)
            return
        if scope["type"] == "http" and scope.get("path", "").rstrip("/") == MCP_PATH:
            if not _token_ok(scope, expected):
                await _reply(send, 401, b"Unauthorized",
                             [(b"www-authenticate", b'Bearer realm="sellbird"')])
                return
            await mcp_app(scope, receive, send)
            return
        await dashboard_app(scope, receive, send)

    logger.warning("Sellbird remote MCP is on at %s", MCP_PATH)
    return app
