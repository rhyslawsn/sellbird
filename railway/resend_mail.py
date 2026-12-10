"""Resend mail provider: send and read replies with one API key (no SMTP, no IMAP).

Selected with channels.email.provider: resend (or SELLBIRD_EMAIL_PROVIDER=resend).

Env:
    RESEND_API_KEY      full-access key (a sending-only key can send but cannot read replies)
    RESEND_REPLY_TO     optional: where replies go, if not the From address. Must be an address
                        Resend receives mail for (a receiving domain or your *.resend.app address).
    SELLBIRD_FROM_EMAIL optional: overrides persona.email, the From address (verified domain).

Sending: POST /emails. Replies: GET /emails/receiving, then GET /emails/receiving/{id} for the
body of each new one. Receiving needs the From (or Reply-To) domain's inbound mail routed to
Resend (its MX record), set up once in Resend.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr
from pathlib import Path

import httpx

from sellbird.integrations.mail_provider import (
    InboundMessage, MailIdentity, MailProvider, SendResult, identity_from_config, looks_like_bounce,
)
from sellbird.integrations.signature import SignatureError, load_signature, set_body

logger = logging.getLogger("sellbird.resend")
API = "https://api.resend.com"
_AUTO_REPLY_HEADERS = ("auto-submitted", "x-autoreply", "x-autorespond", "x-autoresponse", "precedence")
_SEEN_CAP = 5000


class ResendReadError(Exception):
    """Replies couldn't be read. Raised (not swallowed into "no replies") so sending is held."""


def _message(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            return str(data.get("message") or data.get("error") or data)[:300]
    except ValueError:
        pass
    return (resp.text or f"HTTP {resp.status_code}")[:300]


class ResendProvider(MailProvider):
    name = "resend"
    carries_headers = True

    def __init__(self, config, env, *, identity: MailIdentity | None = None,
                 api_key: str | None = None, transport: httpx.AsyncBaseTransport | None = None,
                 seen_path: Path | None = None, reply_to: str | None = None,
                 only_to: bool = True):
        self.config = config
        self.identity = identity or identity_from_config(config)
        self.api_key = (api_key or getattr(env, "resend_api_key", "") or os.getenv("RESEND_API_KEY", "")).strip()
        # None: the account-wide Reply-To (the main mailbox). An extra inbox passes "" so its
        # replies come back to its own address.
        self.reply_to = (os.getenv("RESEND_REPLY_TO", "") if reply_to is None else reply_to).strip()
        # One Resend account receives for every address on it, so each inbox reads only mail
        # addressed to it (or to its Reply-To) and leaves the rest for the others.
        self._mine = {a.lower() for a in (self.identity.address, self.reply_to) if a} if only_to else set()
        self._transport = transport
        if seen_path is None:
            from sellbird.paths import PROJECT_ROOT
            seen_path = PROJECT_ROOT / "data" / "resend-seen.json"
        self._seen_path = Path(seen_path)
        self._pending: list[str] = []

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _client(self, timeout: float = 30.0) -> httpx.AsyncClient:
        extra = {"transport": self._transport} if self._transport is not None else {}
        return httpx.AsyncClient(base_url=API, timeout=timeout,
                                 headers={"Authorization": f"Bearer {self.api_key}",
                                          "User-Agent": "sellbird-resend/1"}, **extra)

    # ── sending ──

    @staticmethod
    def _parts(msg: EmailMessage) -> tuple[str, str | None, list[dict]]:
        text_part = msg.get_body(("plain",))
        html_part = msg.get_body(("html",))
        inline = []
        for part in msg.walk():
            cid = part.get("Content-ID")
            if cid and not part.is_multipart() and part.get_content_maintype() != "text":
                inline.append({"filename": part.get_filename() or "image",
                               "content": base64.b64encode(part.get_payload(decode=True) or b"").decode(),
                               "content_id": cid.strip("<>"),
                               "content_type": part.get_content_type()})
        return (text_part.get_content() if text_part else ""), \
               (html_part.get_content() if html_part else None), inline

    async def send_email(self, to_email, subject, body, thread_ref="", in_reply_to="", headers=()) -> SendResult:
        try:
            sig = load_signature(self.config)
        except SignatureError as e:
            return SendResult(ok=False, error=f"signature: {e}"[:300])
        address = self.identity.address
        if not address:
            return SendResult(ok=False, error="No From address: set persona.email or SELLBIRD_FROM_EMAIL")
        msg = EmailMessage()
        set_body(msg, body, sig)
        text, html, inline = self._parts(msg)

        message_id = make_msgid(domain=address.split("@")[-1])
        hdrs = {name: value for name, value in headers}
        if in_reply_to:
            hdrs["In-Reply-To"] = in_reply_to
            hdrs["References"] = in_reply_to
        payload = {"from": formataddr((self.identity.display_name, address)), "to": [to_email],
                   "subject": subject, "text": text}
        if html:
            payload["html"] = html
        if inline:
            payload["attachments"] = inline
        if self.reply_to:
            payload["reply_to"] = [self.reply_to]
        idem = "sellbird-" + hashlib.sha256(f"{to_email}|{subject}|{message_id}".encode()).hexdigest()[:40]

        async def post(with_message_id: bool):
            h = {**hdrs, **({"Message-ID": message_id} if with_message_id else {})}
            async with self._client() as http:
                return await http.post("/emails", json={**payload, "headers": h} if h else payload,
                                       headers={"Idempotency-Key": idem})
        try:
            resp = await post(True)
            used_own_id = True
            if resp.status_code == 422 and "header" in _message(resp).lower():
                resp, used_own_id = await post(False), False
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            return SendResult(ok=False, error=f"Resend unreachable: {e}"[:300])
        except Exception as e:  # a drop or timeout after the request went out
            logger.error(f"Resend send failed to {to_email}: {e}")
            return SendResult(ok=False, error=str(e)[:300], uncertain=True)

        if resp.status_code == 200:
            rid = str((resp.json() or {}).get("id", ""))
            mid = message_id if used_own_id else (f"<{rid}>" if rid else "")
            return SendResult(ok=True, message_id=mid, thread_ref=mid)
        error = f"Resend {resp.status_code}: {_message(resp)}"
        logger.error(f"{error} (to {to_email})")
        # 4xx: Resend refused it, so nothing went out. 5xx: it may have.
        return SendResult(ok=False, error=error, uncertain=resp.status_code >= 500)

    # ── reading replies ──

    def _load_seen(self) -> set[str]:
        try:
            return set(json.loads(self._seen_path.read_text()))
        except (OSError, ValueError):
            return set()

    def _save_seen(self, seen: set[str]) -> None:
        try:
            self._seen_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._seen_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(sorted(seen)[-_SEEN_CAP:]))
            tmp.replace(self._seen_path)
        except OSError as e:
            logger.warning(f"Could not save Resend read marks: {e}")

    def _addressed_to_me(self, row: dict) -> bool:
        if not self._mine:
            return True
        raw = []
        for field in ("to", "cc", "bcc"):
            v = row.get(field) or []
            raw += [v] if isinstance(v, str) else list(v)
        found = {parseaddr(str(x))[1].lower() for x in raw if x}
        return True if not found else bool(found & self._mine)   # no recipients listed: don't drop it

    async def get_replies(self, limit: int = 50) -> list[InboundMessage]:
        if not self.is_configured():
            raise ResendReadError("RESEND_API_KEY is not set")
        seen = self._load_seen()
        listed: list[dict] = []
        try:
            async with self._client(20.0) as http:
                after = None
                for _ in range(5):
                    params = {"limit": 100, **({"after": after} if after else {})}
                    r = await http.get("/emails/receiving", params=params)
                    if r.status_code in (401, 403):
                        raise ResendReadError(
                            "Resend refused reading received emails: use a full-access API key "
                            f"({_message(r)})")
                    if r.status_code != 200:
                        raise ResendReadError(f"Resend {r.status_code}: {_message(r)}")
                    page = r.json() or {}
                    rows = page.get("data") or []
                    listed.extend(rows)
                    if not page.get("has_more") or not rows:
                        break
                    after = rows[-1].get("id")
                fresh = [m for m in listed if m.get("id") and m["id"] not in seen
                         and self._addressed_to_me(m)]
                fresh.sort(key=lambda m: m.get("created_at") or "")
                out: list[InboundMessage] = []
                for row in fresh[:limit]:
                    d = await http.get(f"/emails/receiving/{row['id']}")
                    if d.status_code != 200:
                        raise ResendReadError(f"Resend {d.status_code} reading {row['id']}: {_message(d)}")
                    parsed = self._parse(d.json() or {}, row)
                    self._pending.append(row["id"])
                    if parsed:
                        out.append(parsed)
                return out
        except ResendReadError:
            raise
        except Exception as e:
            raise ResendReadError(f"Couldn't read replies from Resend: {str(e)[:200]}") from e

    def confirm_read(self) -> None:
        if self._pending:
            seen = self._load_seen()
            seen.update(self._pending)
            self._save_seen(seen)
            self._pending = []

    def _parse(self, d: dict, row: dict) -> InboundMessage | None:
        from_email = parseaddr(str(d.get("from") or row.get("from") or ""))[1].lower()
        if not from_email or from_email == self.identity.address.lower():
            return None
        subject = str(d.get("subject") or row.get("subject") or "")
        body = d.get("text") or ""
        if not body and d.get("html"):
            body = re.sub(r"<(style|script)[^>]*>.*?</\1>", " ", d["html"], flags=re.S | re.I)
            body = re.sub(r"<br\s*/?>|</p>|</div>", "\n", body, flags=re.I)
            body = re.sub(r"<[^>]+>", " ", body)
            body = re.sub(r"[ \t]+", " ", body)
        hdrs = {str(k).lower(): str(v) for k, v in (d.get("headers") or {}).items()}
        message_id = str(d.get("message_id") or row.get("message_id") or hdrs.get("message-id", "")).strip()
        in_reply_to = hdrs.get("in-reply-to", "").strip()
        return InboundMessage(
            provider_id=str(row.get("id") or message_id),
            from_email=from_email, subject=subject, body=body[:5000],
            message_id=message_id, in_reply_to=in_reply_to, thread_ref=in_reply_to,
            date=str(d.get("created_at") or row.get("created_at") or ""),
            is_bounce=looks_like_bounce(from_email, subject),
            headers={k: v for k, v in hdrs.items() if k in _AUTO_REPLY_HEADERS},
        )

    async def test_connection(self) -> tuple[bool, str]:
        if not self.is_configured():
            return False, "RESEND_API_KEY is not set"
        try:
            async with self._client(15.0) as http:
                r = await http.get("/emails/receiving", params={"limit": 1})
                if r.status_code in (401, 403):
                    return False, ("This key can't read received emails. Sending may work, but replies "
                                   "need a full-access key: " + _message(r))
                if r.status_code != 200:
                    return False, f"Resend {r.status_code}: {_message(r)}"
                domain = self.identity.address.split("@")[-1].lower() if self.identity.address else ""
                note = ""
                d = await http.get("/domains")
                if d.status_code == 200 and domain:
                    names = {x.get("name", "").lower(): x.get("status") for x in (d.json() or {}).get("data", [])}
                    if domain not in names:
                        note = f" Warning: {domain} isn't a domain on this Resend account."
                    elif names[domain] != "verified":
                        note = f" Warning: {domain} is not verified yet ({names[domain]})."
        except Exception as e:
            return False, f"Couldn't reach Resend: {str(e)[:200]}"
        return True, f"Resend connected, sending as {self.identity.address or '(no From address)'}.{note}"
