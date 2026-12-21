"""Sign in to your site's MCP server with OAuth.

Copied into sellbird/ by patch_oauth.py. brand_research.py asks access_token()
for every session; the dashboard runs start() and finish() for the Connect
button. There is no key: the owner of the site approves the sign-in there.

The grant is kept in data/site-oauth.json and belongs to one server address,
so changing the address never sends the old token somewhere else. The engine
and the dashboard are separate processes and refresh tokens are single-use,
so every refresh happens under a file lock.

These calls block: run them with asyncio.to_thread.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from contextlib import contextmanager
from urllib.parse import urlencode, urlsplit

import httpx

from sellbird import paths

CALLBACK_PATH = "/oauth/site/callback"
PENDING_SECONDS = 600
SIGN_IN = "Sign in to your site under Set up, Data sources."
_pending: dict[str, dict] = {}


class SignInError(Exception):
    pass


def _file():
    return paths.PROJECT_ROOT / "data" / "site-oauth.json"


def _load() -> dict:
    try:
        saved = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def _save(grant: dict) -> None:
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(grant, f)
    os.replace(tmp, path)


def forget() -> None:
    _file().unlink(missing_ok=True)


def signed_in(server: str) -> bool:
    return bool(server) and _load().get("server") == server


@contextmanager
def _locked():
    path = _file().with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        try:
            import fcntl
        except ImportError:  # Windows: one process at a time is the common case there
            yield
            return
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _secure(url) -> str:
    parts = urlsplit(str(url or ""))
    if parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost")):
        return str(url)
    raise SignInError("Your site's sign-in needs https addresses.")


def _json(response) -> dict:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _discover(http, server: str) -> tuple[dict, str]:
    """The authorization server's settings, and the resource the token is for."""
    parts = urlsplit(_secure(server))
    origin, path = f"{parts.scheme}://{parts.netloc}", parts.path.rstrip("/")
    resource: dict = {}
    for suffix in dict.fromkeys((path, "")):
        r = http.get(f"{origin}/.well-known/oauth-protected-resource{suffix}")
        if r.status_code == 200:
            resource = _json(r)
            break
    issuer = urlsplit(_secure((resource.get("authorization_servers") or [origin])[0]))
    r = http.get(f"{issuer.scheme}://{issuer.netloc}/.well-known/oauth-authorization-server{issuer.path.rstrip('/')}")
    meta = _json(r) if r.status_code == 200 else {}
    if not all(meta.get(k) for k in ("authorization_endpoint", "token_endpoint", "registration_endpoint")):
        raise SignInError("That address doesn't offer a sign-in (OAuth). Check it.")
    for k in ("authorization_endpoint", "token_endpoint", "registration_endpoint"):
        _secure(meta[k])
    return meta, str(resource.get("resource") or server)


def start(server: str, redirect_uri: str) -> str:
    """The address to send the browser to, so the site's owner can approve."""
    try:
        with httpx.Client(timeout=20) as http:
            meta, resource = _discover(http, server)
            r = http.post(meta["registration_endpoint"], json={
                "client_name": "Sellbird", "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                "token_endpoint_auth_method": "none"})
    except httpx.HTTPError as e:
        raise SignInError(f"Couldn't reach that address ({type(e).__name__}).") from None
    client = _json(r)
    if r.status_code not in (200, 201) or not client.get("client_id"):
        why = str(client.get("error_description") or client.get("error") or f"error {r.status_code}")[:200]
        raise SignInError(f"Your site didn't accept Sellbird: {why}")
    now = time.time()
    for key in [k for k, v in _pending.items() if v["expires"] < now]:
        del _pending[key]
    while len(_pending) >= 5:
        del _pending[next(iter(_pending))]
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    _pending[state] = {"server": server, "resource": resource, "token_endpoint": meta["token_endpoint"],
                       "client_id": client["client_id"], "client_secret": client.get("client_secret"),
                       "redirect_uri": redirect_uri, "verifier": verifier, "expires": now + PENDING_SECONDS}
    query = urlencode({"response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect_uri,
                       "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
                       "resource": resource})
    link = meta["authorization_endpoint"]
    return f"{link}{'&' if '?' in link else '?'}{query}"


def _token_request(grant: dict, form: dict) -> dict | None:
    """New tokens saved into the grant, or None when the site says no."""
    form = {**form, "client_id": grant["client_id"], "resource": grant["resource"]}
    if grant.get("client_secret"):
        form["client_secret"] = grant["client_secret"]
    try:
        with httpx.Client(timeout=20) as http:
            r = http.post(grant["token_endpoint"], data=form)
    except httpx.HTTPError as e:
        raise SignInError(f"Couldn't reach your site to sign in ({type(e).__name__}).") from None
    body = _json(r)
    if r.status_code in (400, 401, 403):
        return None
    if r.status_code != 200 or not body.get("access_token"):
        raise SignInError(f"Your site's sign-in answered with an error ({r.status_code}).")
    grant.update(access_token=body["access_token"],
                 refresh_token=body.get("refresh_token") or grant.get("refresh_token"),
                 expires_at=time.time() + int(body.get("expires_in") or 3600))
    _save(grant)
    return grant


def finish(state: str, code: str) -> str:
    """Swap the code the site sent back for tokens. Returns the server address."""
    pending = _pending.pop(state or "", None)
    if not pending or pending["expires"] < time.time() or not code:
        raise SignInError("This sign-in expired. Press Connect again.")
    verifier, redirect_uri = pending.pop("verifier"), pending.pop("redirect_uri")
    del pending["expires"]
    with _locked():
        if _token_request(pending, {"grant_type": "authorization_code", "code": code,
                                    "redirect_uri": redirect_uri, "code_verifier": verifier}) is None:
            raise SignInError("Your site refused the sign-in. Press Connect again.")
    return pending["server"]


def access_token(server: str) -> str:
    with _locked():
        grant = _load()
        if not server or grant.get("server") != server:
            raise SignInError(SIGN_IN)
        if grant.get("expires_at", 0) - 60 > time.time():
            return grant["access_token"]
        if not grant.get("refresh_token") or _token_request(
                grant, {"grant_type": "refresh_token", "refresh_token": grant["refresh_token"]}) is None:
            forget()
            raise SignInError(f"The sign-in to your site ended. {SIGN_IN}")
        return grant["access_token"]
