"""OAuth both ways: the site sign-in (site_auth) and remote agents' way into /mcp (remote_mcp).
Run in a patched tree."""
import asyncio
import base64
import hashlib
import json
import socket
import threading
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import uvicorn

import sellbird.paths as paths
from sellbird import dashboard, remote_mcp, site_auth

REDIRECT = "https://claude.ai/api/mcp/auth_callback"


def serve(make_app):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    web = uvicorn.Server(uvicorn.Config(make_app(port), host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=web.run, daemon=True).start()
    while not web.started:
        time.sleep(0.02)
    return web, f"http://127.0.0.1:{port}"


@pytest.fixture
def hosted(tmp_path, monkeypatch):
    """A wrapped dashboard that calls its own loopback address public, so it is both ends."""
    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("SELLBIRD_MCP_TOKEN", raising=False)

    def make(port):
        monkeypatch.setenv("SELLBIRD_PUBLIC_URL", f"http://127.0.0.1:{port}")
        return remote_mcp.wrap(dashboard.app, port=port, data_dir=tmp_path / "data")

    web, base = serve(make)
    yield base, remote_mcp.access
    web.should_exit = True


def pkce():
    verifier = "v" * 64
    return verifier, base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def register(base, redirect=REDIRECT):
    return httpx.post(f"{base}/register", json={"client_name": "An agent", "redirect_uris": [redirect],
                      "token_endpoint_auth_method": "none"})


def authorize(base, client_id, challenge, redirect=REDIRECT):
    r = httpx.get(f"{base}/authorize", params={"response_type": "code", "client_id": client_id,
                  "redirect_uri": redirect, "code_challenge": challenge, "code_challenge_method": "S256",
                  "state": "xyz"})
    return r.headers["location"]


INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}


def knock(base, token="", query=""):
    headers = {"Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.post(f"{base}/mcp{query}", json=INIT, headers=headers)


def test_off_until_switched_on(hosted):
    base, access = hosted
    assert not access.enabled
    assert knock(base).status_code == 401 and register(base).status_code != 201


def test_the_old_key_keeps_it_on_but_opens_nothing(hosted, monkeypatch):
    base, _ = hosted
    key = "k" * 32
    monkeypatch.setenv("SELLBIRD_MCP_TOKEN", key)
    assert register(base).status_code == 201
    assert knock(base, key).status_code == 401
    assert knock(base, query=f"?key={key}").status_code == 401


def test_grok_bot_can_register(hosted):
    base, access = hosted
    access.set_enabled(True)
    r = httpx.post(f"{base}/register", json={"client_name": "Cursor", "token_endpoint_auth_method": "none",
                   "redirect_uris": ["cursor://anysphere.cursor-mcp/oauth/callback",
                                     "https://www.cursor.com/agents/mcp/oauth/callback",
                                     "http://localhost:8787/callback"]})
    assert r.status_code == 201
    assert register(base, "cursor://someone.else/cb").status_code == 400


def test_an_agent_gets_in_only_after_approval(hosted):
    base, access = hosted
    access.set_enabled(True)
    refused = knock(base)
    assert refused.status_code == 401 and "oauth-protected-resource/mcp" in refused.headers["www-authenticate"]
    for path in ("oauth-protected-resource", "oauth-protected-resource/mcp", "oauth-authorization-server"):
        assert httpx.get(f"{base}/.well-known/{path}").status_code == 200
    assert register(base, "https://claude.ai.example.com/cb").status_code == 400
    client_id = register(base).json()["client_id"]
    verifier, challenge = pkce()
    wait = authorize(base, client_id, challenge)
    page = httpx.get(wait)
    [asked] = access.overview()["pending"]
    assert page.status_code == 200 and asked["code"] in page.text and asked["host"] == "claude.ai"
    assert access.decide(asked["id"], True)
    back = httpx.get(wait).headers["location"]
    query = parse_qs(urlsplit(back).query)
    assert back.startswith(REDIRECT) and query["state"] == ["xyz"]
    assert httpx.get(wait).status_code == 400  # used once
    form = {"grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": REDIRECT,
            "client_id": client_id, "code_verifier": verifier}
    assert httpx.post(f"{base}/token", data={**form, "code_verifier": "w" * 64}).status_code == 400
    tokens = httpx.post(f"{base}/token", data=form).json()
    assert knock(base, tokens["access_token"]).status_code == 200
    assert httpx.post(f"{base}/token", data=form).status_code == 400
    saved = access.path.read_text(encoding="utf-8")
    assert tokens["access_token"] not in saved and tokens["refresh_token"] not in saved
    again = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id}
    fresh = httpx.post(f"{base}/token", data=again).json()
    assert knock(base, fresh["access_token"]).status_code == 200
    assert httpx.post(f"{base}/token", data=again).status_code == 400  # spent
    [connected] = access.overview()["connected"]
    access.disconnect(connected["id"])
    assert knock(base, fresh["access_token"]).status_code == 401


def test_a_refused_request_gets_no_code(hosted):
    base, access = hosted
    access.set_enabled(True)
    wait = authorize(base, register(base).json()["client_id"], pkce()[1])
    [asked] = access.overview()["pending"]
    access.decide(asked["id"], False)
    assert "error=access_denied" in httpx.get(wait).headers["location"]


def test_the_dashboard_routes_are_the_owners(hosted):
    base, access = hosted
    from sellbird.mcp_server import AGENT_TOKEN_NAME
    body = {"action": "enable"}
    assert httpx.post(f"{base}/api/remote-agents", json=body).status_code == 401
    agent = dashboard.agent_token_store.get()
    r = httpx.post(f"{base}/api/remote-agents", json=body, headers={"Authorization": f"Bearer {agent}"})
    assert r.status_code == 403 and not access.enabled
    own = {"Authorization": f"Bearer {dashboard.token_store.get()}"}
    assert httpx.post(f"{base}/api/remote-agents", json=body, headers=own).json()["success"] and access.enabled


def test_signing_in_to_a_site(hosted, tmp_path):
    """Sellbird's own OAuth server stands in for the site."""
    base, access = hosted
    access.set_enabled(True)
    server = f"{base}/mcp"
    with pytest.raises(site_auth.SignInError):
        site_auth.access_token(server)
    link = site_auth.start(server, f"{base}{site_auth.CALLBACK_PATH}")
    wait = httpx.get(link).headers["location"]
    [asked] = access.overview()["pending"]
    access.decide(asked["id"], True)
    back = httpx.get(wait).headers["location"]
    assert httpx.get(back).headers["location"] == "/#datasources"
    assert site_auth.signed_in(server) and not site_auth.signed_in("https://other.example/mcp")
    first = site_auth.access_token(server)
    assert knock(base, first).status_code == 200
    assert httpx.get(back).status_code == 400  # a state works once

    path = tmp_path / "data" / "site-oauth.json"
    grant = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**grant, "expires_at": 0}), encoding="utf-8")
    second = site_auth.access_token(server)
    assert second != first and knock(base, second).status_code == 200

    path.write_text(json.dumps({**grant, "expires_at": 0}), encoding="utf-8")  # the spent refresh token
    with pytest.raises(site_auth.SignInError, match="ended"):
        site_auth.access_token(server)
    assert not site_auth.signed_in(server)
