"""Brand research: what has to be true before Sellbird writes to a company.

For each company with someone to email, once:

  1. Read their site (shop feed, a few pages, Browserless when a page is bare) and two web
     searches. Every source is numbered.
  2. One agent call picks their hero product, what it goes with, and anything recent. Each claim
     names its source and quotes it; code checks the quote is really there and drops it if not.
  3. Ask your own site, over MCP, which of its pages suit the product, how much demand those
     have, and who you've worked with before.
  4. One agent call picks the page, or none if nothing fits. A planned campaign is offered only with
     a recipe that is on its page on your site, which is read first (feature_pages).
  5. Ask your site for a picture of the product on that page.

A company with no product, no fitting page or no timely reason is skipped, with the reason kept.
The Writer then gets a sequence of its own per person, built only from those facts, and code
checks it before it reaches the Outbox: it has to name the product and the page, and every
number in it has to be one of the facts.

Settings are engine options (research_*, mockup_share). The connection is any MCP server over
https that has the tools in SOURCE_TOOLS; its key is SELLBIRD_SOURCE_MCP_TOKEN in .env.
"""
from __future__ import annotations

import base64
import contextvars
import hashlib
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urljoin, urlparse

logger = logging.getLogger("sellbird.brand_research")

SOURCE_TOOLS = ("match_recipes", "get_recipe_demand", "find_similar_clients", "render_placement_mockup")
TOKEN_ENV = "SELLBIRD_SOURCE_MCP_TOKEN"
CLIENTS_KEY = "past_clients"
CLIENTS_PROPOSED_KEY = "past_clients_proposed"
FEATURE_PAGES_KEY = "brand_feature_pages"
FEATURE_MIN_RECIPES = 5  # fewer links to recipes than this and it isn't a campaign's page
MAX_TRIES = 3
FRESH_DAYS = 60
PER_CYCLE = 4
FIRST_MAX_WORDS = 165
FOLLOW_MAX_WORDS = 55
CARD_MAX = 90
VERSION = 5  # stamped on every piece of research
SKIP_VERSION = 4  # raise it when research finds more than it did: companies skipped before get another look
READY_VERSION = 5  # raise it when the emails need more from research: unapproved drafts are redone too
MIN_CLIENT_VIEWS = 1000
MIN_REACH = 1000  # views a month; a smaller group is no argument
RECENT_DAYS = 180
NEWS_MAX_AGE_DAYS = 365
MIN_IMPRESSIONS = 500  # below this a rise of 200% is a handful of people
_UA = "Mozilla/5.0 (compatible; Sellbird/1.0; +https://github.com/rhyslawsn/sellbird)"
_PAGE_HINTS = (
    r"best[-_ ]?sell", r"pairing|recipe", r"award|accolade|press|news", r"/(our[-_])?(wines?|spirits|ciders?|beers?|products?|sauces?)\b",
    r"shop|store|collection", r"about|story",
)

# The picture that goes out with the email being sent right now (set by the Sender).
INLINE: contextvars.ContextVar = contextvars.ContextVar("sellbird_inline_picture", default=None)


class SourceError(Exception):
    """Your site's MCP server couldn't be used. The company is tried again later."""


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _opt(name):
    from sellbird import engine_options
    return engine_options.get(name)


# --- storage -----------------------------------------------------------------------------

async def _ensure(db) -> None:
    await db.execute("""CREATE TABLE IF NOT EXISTS brand_research (
        company_id TEXT PRIMARY KEY, status TEXT DEFAULT 'new', reason TEXT DEFAULT '',
        dossier_json TEXT DEFAULT '{}', mockup TEXT DEFAULT '', tries INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
    await db.execute("""CREATE TABLE IF NOT EXISTS brand_drafts (
        prospect_id TEXT PRIMARY KEY, company_id TEXT, picture TEXT DEFAULT 'none',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")


async def _rows(state, sql, params=()):
    import aiosqlite
    async with state._connect() as db:
        await _ensure(db)
        await db.commit()
        db.row_factory = aiosqlite.Row
        async with db.execute(sql, params) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def _exec(state, sql, params=()):
    async with state._connect() as db:
        await _ensure(db)
        cur = await db.execute(sql, params)
        await db.commit()
        return cur.rowcount


async def _save(state, company_id, status, reason="", dossier=None, mockup=None, tries=0):
    await _exec(state, """INSERT INTO brand_research (company_id, status, reason, dossier_json, mockup, tries, updated_at)
        VALUES (?,?,?,?,?,?,?) ON CONFLICT(company_id) DO UPDATE SET status=excluded.status, reason=excluded.reason,
        dossier_json=excluded.dossier_json, mockup=excluded.mockup, tries=excluded.tries, updated_at=excluded.updated_at""",
                (company_id, status, reason[:300], json.dumps(dossier or {}, ensure_ascii=False), mockup or "",
                 tries, _now().isoformat()))


def _mockup_dir():
    from sellbird.paths import PROJECT_ROOT
    path = PROJECT_ROOT / "data" / "mockups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def mockup_path(company_id: str, step: int = 1):
    """Where a company's picture is saved: one for the first email, one for the second. The name is a
    hash, so an id can't be a path."""
    key = str(company_id) if step == 1 else f"{company_id}#{step}"
    return _mockup_dir() / (hashlib.sha256(key.encode()).hexdigest()[:32] + ".jpg")


# --- your site, over MCP -----------------------------------------------------------------

def source_url() -> str:
    return str(_opt("research_source_url") or "").strip()


def source_token() -> str:
    """The key saved in the dashboard (.env), else the one set on the service. The file is read each
    time and wins, so a replaced key works without a restart."""
    try:
        from dotenv import dotenv_values

        from sellbird.paths import PROJECT_ROOT
        saved = (dotenv_values(PROJECT_ROOT / ".env").get(TOKEN_ENV) or "").strip()
    except Exception:
        saved = ""
    return saved or os.environ.get(TOKEN_ENV, "").strip()


def connected() -> bool:
    return bool(source_url() and source_token())


class Source:
    """One MCP session with your site. Use as ``async with Source() as site``."""

    def __init__(self, url: str = "", token: str = ""):
        self.url, self.token = url or source_url(), token or source_token()

    async def __aenter__(self):
        if urlparse(self.url).scheme != "https":
            raise SourceError("The site connection needs an https address.")
        if not self.token:
            raise SourceError("The site connection has no key.")
        await self._knock()
        from contextlib import AsyncExitStack

        from mcp import ClientSession
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
        self._stack = AsyncExitStack()
        try:
            http = await self._stack.enter_async_context(
                create_mcp_http_client(headers={"Authorization": f"Bearer {self.token}"}))
            streams = await self._stack.enter_async_context(streamable_http_client(self.url, http_client=http))
            self.session = await self._stack.enter_async_context(ClientSession(streams[0], streams[1]))
            await self.session.initialize()
        except BaseException as e:
            await self._close()
            if not isinstance(e, Exception):
                raise  # cancelled, not refused
            raise SourceError(f"Couldn't connect to your site ({type(e).__name__}). Check the address and key.") from None
        return self

    async def _knock(self):
        """Ask for the door first. The MCP client waits for an answer even when the address can't be
        reached or the key is refused, so find that out here and say which it was."""
        import httpx
        hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "sellbird", "version": "1"}}}
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                async with client.stream("POST", self.url, json=hello, headers={
                        "Authorization": f"Bearer {self.token}", "Accept": "application/json, text/event-stream"}) as r:
                    code = r.status_code
        except Exception as e:
            raise SourceError(f"Couldn't reach that address ({type(e).__name__}).") from None
        if code in (401, 403):
            raise SourceError("Your site refused the key. Check it matches the one your site expects.")
        if code in (404, 405) or 300 <= code < 400:
            raise SourceError(f"There is no MCP server at that address (it answered {code}).")
        if code >= 400:
            raise SourceError(f"Your site answered with an error ({code}). Try again in a few minutes.")

    async def _close(self):
        try:
            await self._stack.aclose()
        except Exception:
            pass

    async def __aexit__(self, *exc):
        await self._close()

    async def tools(self) -> list[str]:
        return [t.name for t in (await self.session.list_tools()).tools]

    async def call(self, tool: str, args: dict, timeout: float = 60.0) -> tuple[dict, bytes | None]:
        """(the JSON the tool answered, the picture it answered)."""
        try:
            result = await self.session.call_tool(tool, args, read_timeout_seconds=timeout)
        except Exception as e:
            raise SourceError(f"{tool} didn't answer ({type(e).__name__}).") from None
        text, image = "", None
        for part in getattr(result, "content", None) or []:
            kind = getattr(part, "type", "")
            if kind == "text":
                text += part.text
            elif kind == "image":
                image = base64.b64decode(part.data)
        if getattr(result, "is_error", False) or getattr(result, "isError", False):
            raise SourceError(f"{tool}: {text[:200] or 'error'}")
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            data = {}
        return (data if isinstance(data, dict) else {}), image


# --- your numbers ------------------------------------------------------------------------

REACH_KEY = "brand_research_reach"
REACH_TOOL = "get_reach"
REACH_STALE_DAYS = 7  # an older number is left out of emails
REACH_FELL = 0.5  # a number under half of the last one is worth a look


async def reach(state) -> dict:
    """{"read": when, "metrics": [{id, label, unit, value, countedOn, was}]} as your site last sent it, or {}."""
    try:
        saved = json.loads(await state.get_setting(REACH_KEY, "") or "{}")
    except ValueError:
        saved = {}
    return saved if isinstance(saved, dict) else {}


def _reach_fresh(saved: dict) -> bool:
    try:
        return _now() - datetime.fromisoformat(saved["read"]) < timedelta(days=REACH_STALE_DAYS)
    except (KeyError, TypeError, ValueError):
        return False


async def sync_reach(state, force: bool = False) -> dict:
    """Read your numbers from your site, once a day. {"ok", "message"}; {} when it isn't time yet."""
    saved = await reach(state)
    if not force:
        try:
            if _now() - datetime.fromisoformat(saved["tried"]) < timedelta(hours=1 if saved.get("problem") else 24):
                return {}
        except (KeyError, TypeError, ValueError):
            pass
    tried, problem, rows = _now().isoformat(), "", []
    try:
        async with Source() as site:
            if REACH_TOOL not in await site.tools():
                problem = "Your site doesn't send its numbers yet."
            else:
                data, _ = await site.call(REACH_TOOL, {}, timeout=120)
                rows = [m for m in data.get("metrics") or [] if isinstance(m, dict) and m.get("id") and m.get("label")]
                problem = "" if rows else "Your site sent no numbers."
    except SourceError as e:
        problem = str(e)
    if problem:
        await state.set_setting(REACH_KEY, json.dumps({**saved, "tried": tried, "problem": problem}))
        return {"ok": False, "message": problem}
    before = {m["id"]: m.get("value") for m in saved.get("metrics") or []}
    metrics = []
    for m in rows[:40]:
        value = m.get("value")
        value = int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None
        was, raw = before.get(m["id"]), m.get("raw")
        raw = raw if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw >= 0 else None
        metrics.append({"id": str(m["id"])[:40], "label": _clean(str(m["label"]))[:80], "unit": str(m.get("unit") or "")[:20],
                        "value": value, "raw": raw, "countedOn": str(m.get("countedOn") or "")[:10],
                        "was": was if was and (value or 0) < was * REACH_FELL else None})
    await state.set_setting(REACH_KEY, json.dumps({"read": tried, "tried": tried, "problem": "", "metrics": metrics}))
    return {"ok": True, "message": f"Read {sum(m['value'] is not None for m in metrics)} of {len(metrics)} numbers from your site."}


async def site_views(state) -> int:
    """Views all your recipes get in a month, as an email may say it. 0: say nothing."""
    saved = await reach(state)
    if not saved.get("metrics"):
        return int(_opt("research_site_reach") or 0)  # your site has never sent any
    if not _reach_fresh(saved):
        return 0
    return next((m["value"] or 0 for m in saved["metrics"] if m["id"] == "recipes"), 0)


async def test_connection() -> dict:
    """For the dashboard's Test button."""
    try:
        async with Source() as site:
            names = await site.tools()
    except SourceError as e:
        return {"ok": False, "message": str(e)}
    missing = [t for t in SOURCE_TOOLS if t not in names]
    if missing:
        return {"ok": False, "message": "Connected, but your site doesn't offer: " + ", ".join(missing)
                + ". Deploy the version that has them."}
    return {"ok": True, "message": "Connected. All four tools are there."}


# --- past clients ------------------------------------------------------------------------

_RESULT_RE = re.compile(r"%|\b(views?|clicks?|impressions?|visits?|sales|revenue|readers?|reach(?:ed)?|conversions?|ctr|roi)\b", re.I)


def parse_clients(text: str) -> list[dict]:
    """One client per line: Name | category | what you did for them | performed well (optional, the
    owner's word that it did). A result ("12K views") is
    dropped: the only result an email may give is the client's ad views, read live from your site."""
    out = []
    for line in (text or "").splitlines():
        parts = [p.strip() for p in line.split("|")]
        if not parts or not parts[0]:
            continue
        parts += ["", "", ""]
        row = {"name": parts[0][:80], "category": parts[1][:40].lower(), "work": "" if _RESULT_RE.search(parts[2]) else parts[2][:120]}
        if re.fullmatch(r"(it )?performed (very )?well\.?", parts[3], re.I):
            row["well"] = True
        if not any(r["name"].lower() == row["name"].lower() for r in out):
            out.append(row)
    return out[:200]


def clients_text(rows: list[dict]) -> str:
    return "\n".join(" | ".join((r["name"], r.get("category", ""), r.get("work", ""),
                                 "performed well" if r.get("well") else "")).rstrip(" |") for r in rows)


async def get_clients(state) -> list[dict]:
    try:
        return json.loads(await state.get_setting(CLIENTS_KEY, "") or "[]")
    except ValueError:
        return []


async def all_clients(state, site) -> list[dict]:
    """Your list, plus clients your site knows about. Only names it's sure of. Ad views come from the
    site, where bots are already left out, and never from the list."""
    rows = [dict(r) for r in await get_clients(state)]
    try:
        data, _ = await site.call("find_similar_clients", {})
    except SourceError as e:
        logger.info("Brand research: no clients from the site: %s", e)
        data = {}
    for c in data.get("clients") or []:
        name = str(c.get("name") or "").strip()
        if not name or c.get("nameNeedsCheck"):
            continue
        row = next((r for r in rows if _same_name(r["name"], name)), None)
        if row is None:
            where = " and ".join(str(p).replace("_", " ") for p in (c.get("placements") or [])[:2])
            row = {"name": name[:80], "category": str(c.get("category") or ""), "work": f"{where} placement" if where else ""}
            rows.append(row)
        # The campaign with the most views speaks for a client who ran several.
        views = c.get("views")
        if isinstance(views, (int, float)) and views >= MIN_CLIENT_VIEWS:
            row["views"] = max(int(views), row.get("views") or 0)
        row["started"] = max(str(c.get("startedOn") or "")[:10], row.get("started") or "")
    return rows


def _same_name(a: str, b: str) -> bool:
    a, b = f" {_norm(a)} ", f" {_norm(b)} "
    return a.strip() != "" and b.strip() != "" and (a in b or b in a)


def client_line(c: dict) -> str:
    """The sentence about a past client, so nothing about them is left to the model."""
    if not c:
        return ""
    recent = (c.get("started") or "") >= (_now() - timedelta(days=RECENT_DAYS)).date().isoformat()
    start = f"We recently partnered with {c['name']}" if recent else f"We've partnered with {c['name']}"
    if c.get("views"):
        return f"{start} and drove over {c['views']:,} ad views in a similar project."
    return f"{start} in a similar project" + (", which performed very well." if c.get("well") else ".")


# --- reading the brand -------------------------------------------------------------------

def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _norm(text: str) -> str:
    text = (text or "").lower().translate({0x2019: "'", 0x2018: "'", 0x201c: '"', 0x201d: '"', 0xa0: " "})
    return re.sub(r"[^a-z0-9%$']+", " ", text).strip()


def quoted(quote: str, text: str) -> bool:
    """Is this quote really in the source? Case, spacing and punctuation aside."""
    q = _norm(quote)
    return len(q) >= 8 and q in _norm(text)


def _https(url: str, base: str = "") -> str:
    url = urljoin(base, (url or "").strip()) if base else (url or "").strip()
    if url.startswith("//"):
        url = "https:" + url
    if url.startswith("http://"):
        url = "https://" + url[7:]
    return url if url.startswith("https://") and len(url) < 1900 else ""


_PRODUCT_LINK = re.compile(r"/(products?|p|wines?|bottles?|ciders?|spirits?)/[^/]*[a-z][^/]{3,}/?$", re.I)


_SHOP_WORDS = r"shop|store|product|wines|ciders|spirits|bottles|collection|portfolio"


class Reader:
    """Their site and two searches, as numbered sources and pictures."""

    def __init__(self, domain: str, name: str, serper_key: str = "", transport=None):
        self.domain, self.name, self.key, self._transport = domain, name, serper_key, transport
        self.sources: list[dict] = []
        self.images: list[dict] = []
        self.links: list[tuple] = []  # (address, words) of pages on their site, to look for a product's photo

    def add(self, url, title, text, own=True):
        text = _clean(text)[:4000]
        if len(text) >= 40:
            self.sources.append({"n": len(self.sources) + 1, "url": url, "title": _clean(title)[:150], "text": text, "own": own})

    def picture(self, url, label, base="") -> str:
        """Keep a picture. Returns its address, or "" when it can't be used."""
        url = _https(url, base)
        if not url or re.search(r"\.svg(\?|$)|logo|icon|sprite|badge", url, re.I):
            return ""
        if re.search(r"cdn\.shopify\.com/|/cdn/shop/", url):
            # Their originals can be many megabytes, too slow to load in a mockup.
            url = re.sub(r"([?&])width=\d+", r"\1", url).rstrip("?&")
            url += ("&" if "?" in url else "?") + "width=1000"
        if len(self.images) < 90 and not any(i["url"] == url for i in self.images):
            self.images.append({"n": len(self.images) + 1, "url": url, "label": _clean(label)[:120]})
        return url

    async def _get(self, client, url):
        from sellbird.collectors.pages_source import _private_host
        if _private_host(urlparse(url).hostname or ""):
            return None
        try:
            r = await client.get(url)
        except Exception:
            return None
        if r.status_code != 200 or _private_host(r.url.host or ""):
            return None
        return r

    async def _shop(self, client, base):
        """A Shopify shop's public product feed: names, descriptions and real product photos."""
        for path, title in (("/collections/best-sellers/products.json?limit=12", "Their best sellers collection"),
                            ("/collections/bestsellers/products.json?limit=12", "Their best sellers collection"),
                            ("/products.json?limit=40", "Their shop")):
            r = await self._get(client, base + path)
            try:
                products = r.json().get("products") if r is not None else None
            except Exception:
                products = None
            if not products:
                continue
            lines = []
            for p in products:
                body = _clean(re.sub(r"<[^>]+>", " ", str(p.get("body_html") or "")))[:260]
                lines.append(f"{p.get('title', '')}: {body}")
                for image in (p.get("images") or [])[:1]:
                    self.picture(image.get("src", ""), p.get("title", ""))
            self.add(base + path.split("?")[0].replace("/products.json", "") , title, " || ".join(lines))

    async def _woo(self, client, base):
        """A WordPress shop's public product list."""
        r = await self._get(client, base + "/wp-json/wc/store/v1/products?per_page=40&orderby=popularity")
        try:
            products = r.json() if r is not None else None
        except Exception:
            products = None
        self._products(base + "/shop", [
            (p.get("name"), p.get("short_description") or p.get("description"), ((p.get("images") or [{}])[0] or {}).get("src"))
            for p in products if isinstance(p, dict)] if isinstance(products, list) else [])

    async def _squarespace(self, client, url):
        """A Squarespace shop page's own data: its products are drawn by script, so the page itself is empty."""
        r = await self._get(client, url + ("&" if "?" in url else "?") + "format=json")
        try:
            items = r.json().get("items") if r is not None else None
        except Exception:
            items = None
        return self._products(url, [
            (p.get("title"), p.get("excerpt") or p.get("body"), ((p.get("items") or [{}])[0] or {}).get("assetUrl") or p.get("assetUrl"))
            for p in (items if isinstance(items, list) else [])
            if isinstance(p, dict) and (p.get("variants") or p.get("structuredContent"))])  # blog posts have neither

    def _products(self, url, rows) -> int:
        """Add a shop's products, as (name, description, photo), as one source. Returns how many."""
        from html import unescape
        lines = []
        for name, text, photo in rows[:40]:
            name = _clean(unescape(re.sub(r"<[^>]+>", " ", str(name or ""))))
            if not name:
                continue
            lines.append(f"{name}: {_clean(unescape(re.sub(r'<[^>]+>', ' ', str(text or ''))))[:260]}")
            self.picture(str(photo or ""), name, url)
        if lines:
            self.add(url, "Their shop", " || ".join(lines))
        return len(lines)

    def _page(self, html, url):
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
        # A product page's share picture is its product photo.
        share = {m.get("property"): m.get("content") or "" for m in soup.find_all("meta", property=True)}
        if share.get("og:title") and _PRODUCT_LINK.search(urlparse(url).path):
            self.picture(share.get("og:image:secure_url") or share.get("og:image", ""), share["og:title"], url)
        for tag in soup(["script", "style", "noscript", "svg"]):
            tag.decompose()
        for img in soup.find_all("img")[:80]:
            # Lazy pages keep the real address in a data attribute and a blank picture in src.
            spots = [img.get(k) or "" for k in ("data-src", "data-lazy-src", "data-original", "data-image", "src")]
            spots.append((img.get("srcset") or img.get("data-srcset") or "").strip().split(" ")[0])
            src = next((s for s in spots if s and not s.startswith("data:")), "")
            label = _clean(img.get("alt") or "")
            if len(label) <= 3:  # no description: the words around it, else its file name
                for parent in list(img.parents)[:4]:
                    near = _clean(parent.get_text(" "))
                    if near:
                        label = near if len(near) <= 120 else ""
                        break
                label = label or _clean(re.sub(r"[-_+%.\d]+", " ", unquote(urlparse(src).path.rsplit("/", 1)[-1].rsplit(".", 1)[0])))
            if len(label) > 3:
                self.picture(src, label, url)
        host = (urlparse(url).hostname or "").removeprefix("www.")
        for a in soup.find_all("a", href=True)[:400]:
            to = urljoin(url, a["href"]).split("#")[0]
            if (urlparse(to).hostname or "").removeprefix("www.") == host:
                self.links.append((to, _clean(urlparse(to).path.replace("-", " ").replace("/", " ") + " " + a.get_text(" "))[:200]))
        self.add(url, soup.title.get_text() if soup.title else "", soup.get_text(" "))
        return soup

    async def read(self):
        import httpx
        extra = {"transport": self._transport} if self._transport else {}
        async with httpx.AsyncClient(timeout=20, follow_redirects=True, headers={"User-Agent": _UA}, **extra) as client:
            home = await self._get(client, f"https://{self.domain}") or await self._get(client, f"https://www.{self.domain}")
            html, base = (home.text, str(home.url)) if home is not None else ("", f"https://{self.domain}/")
            if len(_clean(re.sub(r"(?is)<(script|style).*?</\1>|<[^>]+>", " ", html))) < 400:
                html = await self._render(base) or html
            links = []
            if html:
                from bs4 import BeautifulSoup
                soup = BeautifulSoup(html, "html.parser")
                host = (urlparse(base).hostname or "").removeprefix("www.")
                for a in soup.find_all("a", href=True):
                    url = urljoin(base, a["href"]).split("#")[0]
                    other = (urlparse(url).hostname or "").removeprefix("www.")
                    if other == host or other.endswith("." + host):
                        links.append((url, _clean(a.get_text(" "))))
                self._page(html, base)
            root = f"https://{urlparse(base).hostname}"
            shops = {root} | {f"https://{urlparse(u).hostname}" for u, _ in links
                              if re.match(r"(shop|store)\.", urlparse(u).hostname or "")}
            for shop in sorted(shops)[:3]:
                await self._shop(client, shop)
            seen, picked = {base.rstrip("/")}, []
            for hint in _PAGE_HINTS:
                for url, text in links:
                    if len(picked) >= 5 or url.rstrip("/") in seen:
                        continue
                    if re.search(hint, (urlparse(url).path + " " + text).lower()):
                        seen.add(url.rstrip("/"))
                        picked.append(url)
                        break
            deeper = self._product_links(html, base) if html else []
            if not any(s["title"].startswith("Their ") for s in self.sources):
                await self._woo(client, root)
            opened = False
            for url in picked:
                r = await self._get(client, url)
                if r is not None and "html" in r.headers.get("content-type", "html"):
                    text, found = r.text, self._product_links(r.text, str(r.url))
                    if not found and re.search(_SHOP_WORDS, urlparse(str(r.url)).path.lower()):
                        # A shop that names no products is drawn by script. Ask for its data, else open it in a browser, once.
                        if "squarespace" in text.lower() and await self._squarespace(client, str(r.url)):
                            pass
                        elif not opened and not any(s["title"].startswith("Their ") for s in self.sources):
                            opened = True
                            text = await self._render(str(r.url)) or text
                            found = self._product_links(text, str(r.url))
                    deeper += found
                    self._page(text, str(r.url))
            # Many sites only name their products one click further in.
            for url in [u for u in dict.fromkeys(deeper) if u.rstrip("/") not in seen][:5]:
                r = await self._get(client, url)
                if r is not None and "html" in r.headers.get("content-type", "html"):
                    self._page(r.text, str(r.url))
            await self._search(client)
        return self

    def _product_links(self, html, base):
        from bs4 import BeautifulSoup
        host, out = (urlparse(base).hostname or "").removeprefix("www."), []
        for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
            url = urljoin(base, a["href"]).split("#")[0].split("?")[0]
            if (urlparse(url).hostname or "").removeprefix("www.") == host and _PRODUCT_LINK.search(urlparse(url).path):
                out.append(url)
        return out

    async def photo_of(self, product: str) -> str:
        """A photo of this product from their own site: its page's share picture, else an image search."""
        import httpx
        extra = {"transport": self._transport} if self._transport else {}
        async with httpx.AsyncClient(timeout=20, follow_redirects=True, headers={"User-Agent": _UA}, **extra) as client:
            from bs4 import BeautifulSoup
            for url in list(dict.fromkeys(u for u, words in self.links if _has(product, words)))[:3]:
                r = await self._get(client, url)
                if r is None or "html" not in r.headers.get("content-type", "html"):
                    continue
                tags = {m.get("property"): m.get("content") or "" for m in BeautifulSoup(r.text, "html.parser").find_all("meta", property=True)}
                if _has(product, tags.get("og:title", "")):
                    photo = self.picture(tags.get("og:image:secure_url") or tags.get("og:image", ""), product, str(r.url))
                    if photo:
                        return photo
            if self.key:
                try:
                    r = await client.post("https://google.serper.dev/images", json={"q": f"{product} site:{self.domain}", "num": 10},
                                          headers={"X-API-KEY": self.key})
                    hits = r.json().get("images") or [] if r.status_code == 200 else []
                except Exception:
                    hits = []
                for hit in hits:
                    page = (urlparse(str(hit.get("link") or "")).hostname or "").removeprefix("www.")
                    if page.endswith(self.domain) and _has(product, str(hit.get("title") or "")) and min(
                            int(hit.get("imageWidth") or 0), int(hit.get("imageHeight") or 0)) >= 250:
                        photo = self.picture(str(hit.get("imageUrl") or ""), product)
                        if photo:
                            return photo
        return ""

    async def _render(self, url):
        try:
            from sellbird.collectors import render
            return await render.render_html(url, scrolls=2, timeout=60) if render.enabled() else ""
        except Exception as e:
            logger.info("Brand research: no browser read of %s (%s: %s)", self.domain, type(e).__name__,
                        next(iter(str(e).splitlines()), "")[:160])
            return ""

    async def _search(self, client):
        if not self.key or not self.name:
            return
        year = _now().year
        for q in (f'"{self.name}" award OR medal OR launch OR new {year}', f'"{self.name}" best seller OR review OR pairing'):
            try:
                r = await client.post("https://google.serper.dev/search", json={"q": q, "num": 10},
                                      headers={"X-API-KEY": self.key})
                found = r.json().get("organic") or [] if r.status_code == 200 else []
            except Exception:
                found = []
            for hit in found[:6]:
                text = " ".join(str(hit.get(k) or "") for k in ("title", "date", "snippet"))
                if self.name.split()[0].lower() in text.lower():
                    self.add(str(hit.get("link") or ""), "Search result: " + str(hit.get("title") or ""), text,
                             own=(urlparse(str(hit.get("link") or "")).hostname or "").removeprefix("www.").endswith(self.domain))

    def prompt_text(self) -> str:
        budget, out = 26_000, []
        for s in self.sources:
            block = f"[source {s['n']}, {'their own site' if s.get('own', True) else 'someone else'}] {s['title']} ({s['url']})\n{s['text']}"
            if budget - len(block) < 0:
                break
            budget -= len(block)
            out.append(block)
        pictures = "\n".join(f"[picture {i['n']}] {i['label']}" for i in self.images)
        return "\n\n".join(out) + "\n\nPICTURES\n" + (pictures or "(none)")


async def _ask_product(brain, company, reader) -> dict | None:
    from sellbird.untrusted import UNTRUSTED_RULE, fence
    prompt = f"""You research food, drink and kitchen brands before a personal email is written to them.
Company: {company.name or company.domain}. Today is {_now().date().isoformat()}.

From the sources below, work out:
- product: the ONE product they would most want featured. New clients like to start with what already
  sells, so prefer, in order: one they call a best seller, one with a recent award, the one their
  homepage leads with. It must come from a source marked "their own site", with its exact name from
  there. Leave out the vintage unless it is the one they sell now. Never a gift card, membership, tour or bundle.
- bestseller: true only when a source says in words that this product is a best seller or most popular.
- uses: what the brand or a reviewer says this product goes with or is used in.
- terms: 4 to 6 short search phrases for dishes or main ingredients it suits, the most specific first and
  the last two broad and popular (for a pinot noir: "roast chicken", "mushroom risotto", "mushroom", "salmon",
  "chicken pasta"). Base them on "uses" when there is one.
- news: one recent, concrete thing about this brand or this product (an award, a launch, a new stockist).
  Not about another product or a brand they also sell. The date must be written in the source; nothing
  older than a year. null if there is none.
- picture: the number of the picture that shows this product, or null. Prefer one of the product alone, as
  a shop would show it, over one with people, hands, food or several products.

For product, uses and news give the source number and a short quote copied word for word from that source.
If a source doesn't say it, leave it null. Guessing is worse than null.

{UNTRUSTED_RULE}
{fence(reader.prompt_text(), "brand sources")}

Answer as JSON: {{"product": {{"name": "", "source": 1, "quote": ""}} or null, "bestseller": false,
"uses": {{"text": "", "source": 1, "quote": ""}} or null, "terms": [""],
"news": {{"text": "", "date": "YYYY-MM or empty", "source": 1, "quote": ""}} or null, "picture": 1 or null}}"""
    result = await brain.think_json(prompt, session_id="sellbird-research", agent="scout", task="brand_research")
    return result if isinstance(result, dict) else None


def check_claims(result: dict, reader) -> dict:
    """Only what the sources really say. Each kept claim carries its address."""
    by_n = {s["n"]: s for s in reader.sources}

    def claim(raw, text_key):
        if not isinstance(raw, dict) or not str(raw.get(text_key) or "").strip():
            return None
        source = by_n.get(raw.get("source"))
        if source is None or not quoted(str(raw.get("quote") or ""), source["text"] + " " + source["title"]):
            return None
        return {text_key: _clean(str(raw[text_key]))[:240], "quote": _clean(str(raw["quote"]))[:240], "url": source["url"],
                "own": bool(source.get("own", True)), "_text": source["title"] + " " + source["text"] + " " + source["url"]}

    product = claim(result.get("product"), "name")
    if product and not product["own"]:
        product = None  # a shop or critic naming a wine doesn't make it one they want featured
    if product and _norm(product["name"]) not in _norm(" ".join(s["title"] + " " + s["text"] for s in reader.sources)):
        product = None
    news = claim(result.get("news"), "text")
    if news:
        news["date"] = str(result["news"].get("date") or "")[:10]
        m = re.match(r"(20\d\d)(?:-(\d\d))?", news["date"])
        if not m or _now() - datetime(int(m.group(1)), min(12, max(1, int(m.group(2) or 12))), 1) > timedelta(days=NEWS_MAX_AGE_DAYS + 31):
            news = None  # undated or old news is no reason to write today
        elif m.group(1) not in news["_text"]:
            news = None  # a date the source doesn't give
    picture = next((i["url"] for i in reader.images if i["n"] == result.get("picture")), "")
    if product and not picture:
        picture = next((i["url"] for i in reader.images if _has(product["name"], i["label"])), "")
    terms = [_clean(str(t))[:80] for t in (result.get("terms") or []) if len(_clean(str(t))) >= 2][:6]
    best = bool(result.get("bestseller")) and bool(
        re.search(r"best[ -]?sell|most popular|fan favou?rite", " ".join(s["title"] + " " + s["text"] for s in reader.sources), re.I))
    uses = claim(result.get("uses"), "text")
    for kept in (product, uses, news):
        if kept:
            kept.pop("_text")
    return {"product": product, "bestseller": best, "uses": uses, "news": news,
            "picture": picture, "terms": terms}


async def _ask_page(brain, company, facts, matches, clients, features=()) -> dict | None:
    from sellbird.untrusted import UNTRUSTED_RULE, fence
    pages = "\n".join(
        f"[{i}] {m.get('title')} ({m.get('restaurant')}): {m.get('description') or ''} "
        f"| matched: {', '.join(m.get('matchedTerms') or [])} | views: {m.get('views')}" for i, m in enumerate(matches))
    known = "\n".join(f"[{i}] {c['name']} | {c.get('category') or '?'} | {c.get('work') or ''}"
                      + (f" | {c['views']:,} ad views" if c.get("views") else "") for i, c in enumerate(clients))
    plans = "\n\n".join(
        f"[{i}] {f['name']} | for: {f['keywords']} | notes: {f['angle']} | status: {f['status'] or 'planned'}\n"
        + (f"What is for sale on it, to which kinds of brand: {f['plan']['placements']}\n" if (f.get("plan") or {}).get("placements") else "") +
        f"Its page: {f['on_page']['title']}. {f['on_page']['about']}\nRecipes on its page:\n"
        + "\n".join(f"  ({n}) {r['title']} [{r['section']}] {r['text']}" for n, r in enumerate(f["on_page"]["recipes"]))
        for i, f in enumerate(features))
    uses = (facts.get("uses") or {}).get("text") or "(nothing found)"
    prompt = f"""Pick where this product belongs on our site.

Product: {facts['product']['name']} by {company.name or company.domain}
What it goes with, from their own sources: {uses}

Our pages:
{fence(pages, "our pages")}

Our campaigns, with every recipe on each one's page:
{fence(plans or "(none)", "our campaigns")}

Past clients:
{fence(known or "(none)", "past clients")}
{UNTRUSTED_RULE}

- page: the number of the page where a cook would truly want this product. The dish has to be a natural
  fit. Among the ones that are, take the one with the most views. null if none is a natural fit.
- second: another page it suits just as well, with a clearly different dish, or null.
- dish, second_dish: each dish in 3 to 9 plain words starting with "a" or "an", using only what is written
  about the page above, the way you'd describe it to a friend ("a seafood linguine with clams and
  scallops"). No restaurant name, no "copycat".
- kind: the everyday word for this sort of product, lowercase ("wine", "cider", "hot sauce").
- why: one short plain reason about the food itself. No claims about the product that aren't above.
- card, second_card: the line shown beside the product on each page, {CARD_MAX} characters at most, plain
  words, no exclamation mark.
- campaign: settle this first, because a date gives them a reason to answer now. Choose a campaign only when
  this sort of product is named among the kinds of brand it is for, and one of the recipes on ITS page is a
  natural fit. Those kinds are the whole list: where it says beer, wine and spirits are not for it. Give the
  campaign's number and the recipe's number in round brackets from that campaign's own list, never one of our other pages.
  Take the recipe people most expect at that occasion among those that truly suit the product: for a game day, wings,
  sliders, burgers, dips or nachos before a raw bar or a salad. dish, why and card as below, for that recipe.
  When the status says only part of a campaign is planned, only that part counts. null when in doubt: a forced link
  is worse than none. Answer page as well, for the second email.
- client: the number of the past client most like this brand, or null if none is in a similar line. Among
  equally similar ones, take one with ad views.

Answer as JSON: {{"campaign": {{"feature": 0, "recipe": 0, "dish": "", "why": "", "card": ""}} or null,
"page": 0 or null, "second": 0 or null, "dish": "", "second_dish": "", "kind": "", "why": "",
"card": "", "second_card": "", "client": 0 or null}}"""
    result = await brain.think_json(prompt, session_id="sellbird-research", agent="scout", task="brand_match")
    return result if isinstance(result, dict) else None


def _pick(items, index):
    return items[index] if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(items) else None


async def find_pages(site, terms: list[str], dossier=None) -> list[dict]:
    """Pages that suit, busiest first. How many views all of them get goes in the dossier. Each phrase is also asked on its own: together, a quiet page that
    matches two phrases pushes out a busy one that matches one."""
    found: dict = {}
    asks = [terms, *([t] for t in terms[:6])] if len(terms) > 1 else [terms]
    for n, ask in enumerate(asks):
        data, _ = await site.call("match_recipes", {"terms": ask, "limit": 20, **({"group": True} if n == 0 else {})})
        if n == 0 and dossier is not None and "group" in data:  # an older site doesn't have it
            g = data["group"] or {}
            views = g.get("views")
            dossier["group"] = {"views": int(views), "recipes": int(g.get("recipes") or 0), "growing": bool(g.get("growing"))} \
                if isinstance(views, (int, float)) and views >= MIN_REACH else None
        if data.get("viewsAvailable") is False and int(_opt("research_min_views") or 0) > 0:
            raise SourceError("match_recipes: page visits can't be read right now")
        for m in data.get("recipes") or []:
            kept = found.setdefault(m.get("recipe"), dict(m))
            kept["matchedTerms"] = sorted({*(kept.get("matchedTerms") or []), *(m.get("matchedTerms") or [])})
    # A page another brand already sponsors can't be offered, and a mockup needs a photo.
    open_pages = [m for m in found.values() if m.get("imageUrl") and not m.get("currentPairingSponsors")]
    return sorted(open_pages, key=lambda m: -(m.get("views") or 0))


# --- a campaign's own page on your site ----------------------------------------------------

async def _own_page(url: str) -> str:
    """The HTML of a page on your site, or "" when there is no such page. Any other failure stops this cycle: without the
    page nobody can say what the campaign holds."""
    import httpx

    from sellbird.collectors.pages_source import _private_host
    transport = Reader("", "")._transport
    host = urlparse(url).hostname or ""
    try:
        if urlparse(url).scheme != "https" or _private_host(host):
            return ""
        async with httpx.AsyncClient(timeout=25, follow_redirects=True, headers={"User-Agent": _UA},
                                     **({"transport": transport} if transport else {})) as client:
            r = await client.get(url)
    except httpx.HTTPError as e:
        raise SourceError(f"Couldn't read {url} ({type(e).__name__})") from e
    if r.status_code in (404, 410) or _private_host(r.url.host or ""):
        return ""
    if r.status_code != 200:
        raise SourceError(f"Couldn't read {url} (HTTP {r.status_code})")
    return r.text


def _same_site(url: str, base: str) -> bool:
    host = [(urlparse(u).hostname or "").removeprefix("www.") for u in (url, base)]
    return host[0] == host[1]


def parse_feature_page(html: str, url: str) -> dict:
    """What a campaign's page says: its title, and every recipe it links to with the section it is in."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    names: dict = {}
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            todo = [json.loads(tag.string or "")]
        except ValueError:
            continue
        while todo:
            at = todo.pop()
            if isinstance(at, list):
                todo += at
            elif isinstance(at, dict):
                if isinstance(at.get("url"), str) and isinstance(at.get("name"), str):
                    names.setdefault(urlparse(at["url"]).path.strip("/"), _clean(at["name"]))
                todo += [v for v in at.values() if isinstance(v, (dict, list))]
    title = _clean(soup.title.get_text() if soup.title else "")[:150]
    about = soup.find("meta", attrs={"name": "description"})
    for tag in soup(["script", "style", "noscript", "svg", "nav", "header", "footer"]):
        tag.decompose()
    section, recipes = "", {}
    for tag in (soup.find("main") or soup).find_all(["h2", "a"]):
        if tag.name == "h2":
            section = _clean(tag.get_text(" "))[:60]
            continue
        to = urljoin(url, tag.get("href") or "")
        path = urlparse(to).path.strip("/")
        if not tag.get("href") or not _same_site(to, url) or path.count("/") != 1 or path in recipes:
            continue
        words = [_clean(w) for w in tag.stripped_strings]
        if not words:
            continue  # a hidden link, not a recipe card
        recipes[path] = {"recipe": path, "url": to.split("#")[0].split("?")[0], "section": section,
                         "title": names.get(path) or _clean(path.split("/")[1].replace("-", " ")).title(),
                         "text": " | ".join(w for w in words if w)[:160]}
    return {"url": url, "title": title, "about": _clean((about.get("content") if about else "") or "")[:300], "recipes": list(recipes.values())}


async def _find_feature_page(brain, feature: dict, home: str, home_html: str) -> str:
    """The page your homepage links to for this campaign, or "" when there is none yet."""
    from bs4 import BeautifulSoup

    from sellbird.untrusted import UNTRUSTED_RULE, fence
    links: dict = {}
    for a in BeautifulSoup(home_html, "html.parser").find_all("a", href=True):
        to = urljoin(home, a["href"]).split("#")[0].split("?")[0]
        if _same_site(to, home) and urlparse(to).path.strip("/").count("/") == 0 and urlparse(to).path.strip("/"):
            links.setdefault(to, _clean(a.get_text(" "))[:80])
    options = list(links.items())[:150]
    if not options:
        return ""
    listed = "\n".join(f"[{i}] {words or '?'} ({urlparse(to).path})" for i, (to, words) in enumerate(options))
    prompt = f"""Our site's homepage links to these pages. Which one is the page for this campaign?

Campaign:
{fence(f"{feature['name']} | notes: {feature['angle']} | searches: " + ", ".join(x["term"] for x in feature.get("searches") or []), "our calendar")}

Pages:
{fence(listed, "our homepage")}
{UNTRUSTED_RULE}

Only a page made for this very occasion counts, whatever it is called there. Not a general list of recipes,
a restaurant or a cuisine. null when none is clearly it.
Answer as JSON: {{"page": 0 or null}}"""
    result = await brain.think_json(prompt, session_id="sellbird-research", agent="scout", task="campaign_page")
    if not isinstance(result, dict):
        raise SourceError("The agent gave no answer about the campaign's page")
    found = _pick(options, result.get("page"))
    return found[0] if found else ""


async def feature_pages(brain, state, site, features: list[dict]) -> list[dict]:
    """The campaigns Sellbird knows the recipes of, each with them. From its page on your site, when that is up: the
    address comes from your calendar, else from your homepage. Before that, the recipes your calendar plans for it. A
    campaign with neither is left out: nobody could say which recipes it has."""
    if not features:
        return []
    try:
        known = json.loads(await state.get_setting(FEATURE_PAGES_KEY, "") or "{}")
    except ValueError:
        known = {}
    data, _ = await site.call("match_recipes", {"terms": ["chicken"], "limit": 1})
    at = urlparse(next((m.get("url") or "" for m in data.get("recipes") or []), ""))
    if at.scheme != "https" or not at.hostname:
        return []
    home, home_html, out, keep = f"https://{at.hostname}/", "", [], {}

    async def read(url: str) -> dict | None:
        html = await _own_page(url) if url and _same_site(url, home) else ""
        page = parse_feature_page(html, url) if html else None
        return page if page and len(page["recipes"]) >= FEATURE_MIN_RECIPES else None
    for f in features:
        key, plan = f"{f['name']}|{f['date']}", f.get("plan") or {}
        was = known.get(key) or {}
        page = await read(plan.get("url") or "") or (await read(was["url"]) if was.get("url") else None)
        looked = was.get("checked") or ""
        if not page and (was.get("url") or looked < (_now() - timedelta(hours=24)).isoformat()):
            home_html = home_html or await _own_page(home)
            page, looked = await read(await _find_feature_page(brain, f, home, home_html)), _now().isoformat()
        keep[key] = {"url": page["url"] if page else "", "checked": looked}
        planned = [r for r in plan.get("recipes") or [] if _same_site(r["url"], home)]
        if not page and planned:
            page = {"url": "", "title": f["name"], "about": "Not up yet. These recipes are planned for it.", "recipes": planned}
        logger.info("Brand research: campaign %s: %s", f["name"], "no page or planned recipes yet, so it isn't offered to anyone" if not page
                    else f"{len(page['recipes'])} recipes, from " + (page["url"] or "your calendar"))
        if page:
            out.append({**f, "on_page": page})
    await state.set_setting(FEATURE_PAGES_KEY, json.dumps(keep))
    return out


async def _campaign_choice(site, choice: dict, features) -> tuple[dict, dict, dict] | None:
    """(campaign, its recipe, what to say), when the agent named a recipe that really is on that campaign's page and is free."""
    said = choice.get("campaign")
    feature = _pick(list(features), said.get("feature")) if isinstance(said, dict) else None
    recipe = _pick(feature["on_page"]["recipes"], said.get("recipe")) if feature else None
    if not recipe:
        return None
    data, _ = await site.call("match_recipes", {"terms": [recipe["title"][:80]], "limit": 20})
    row = next((m for m in data.get("recipes") or [] if m.get("recipe") == recipe["recipe"]), None)
    if row and (row.get("currentPairingSponsors") or not row.get("imageUrl")):
        return None  # taken, or nothing to make a mockup on
    page = {k: (row or {}).get(k) or recipe.get(k) for k in ("recipe", "url", "title", "restaurant", "views")}
    page["title"] = recipe["title"]  # as the page writes it, without a menu's asterisks
    on = feature["on_page"]
    event = {**{k: v for k, v in feature.items() if k not in ("on_page", "plan")}, "known": True,
             "page": {"url": on["url"], "title": on["title"], "recipes": len(on["recipes"]), "section": recipe["section"]} if on["url"] else None}
    return event, page, said


async def _mockup(site, page: dict, heading: str, card: str, photo: str, path) -> str:
    username, _, slug = str(page["recipe"]).partition("/")
    _, image = await site.call("render_placement_mockup", {
        "username": username, "slug": slug, "heading": heading[:90], "description": card, "productImageUrl": photo}, timeout=120)
    if not image or image[:3] != b"\xff\xd8\xff" or len(image) >= 1_500_000:
        raise SourceError("render_placement_mockup: no usable picture came back")
    path.write_bytes(image)
    return path.name


def _card(raw) -> str:
    card = _clean(str(raw or "")).replace("!", ".")
    return card if 0 < len(card) <= CARD_MAX else ""


async def research(brain, state, company, env, site, clients, features=(), reader=None) -> tuple[str, str, dict, str]:
    """(status, reason, dossier, mockup file). Status: ready, skip, or retry (nobody's fault)."""
    if reader is None:
        reader = await Reader(company.domain, company.name or "", getattr(env, "serper_api_key", "") or "").read()
    if not reader.sources:
        return "skip", "Couldn't read their website.", {}, ""
    found = await _ask_product(brain, company, reader)
    if found is None:
        return "retry", "The agent gave no answer.", {}, ""
    facts = check_claims(found, reader)
    need_mockup = bool(_opt("research_require_mockup"))
    dossier = {"v": VERSION, "company": company.name, **facts, "sources_read": len(reader.sources)}
    if not facts["product"]:
        return "skip", "No product could be confirmed from their site.", dossier, ""
    if not facts["terms"]:
        return "skip", "Nothing says what their product goes with.", dossier, ""
    if need_mockup and not facts["picture"]:
        facts["picture"] = dossier["picture"] = await reader.photo_of(facts["product"]["name"])
    if need_mockup and not facts["picture"]:
        return "skip", "Their site has no photo of the product to make a mockup with.", dossier, ""

    pages = await find_pages(site, facts["terms"], dossier)
    if not pages and not features:
        return "skip", "None of our pages suit their product.", dossier, ""
    least = int(_opt("research_min_views") or 0)
    matches = [m for m in pages if (m.get("views") or 0) >= least][:20]
    if not matches and not features:  # a campaign's recipes are offered for the campaign, however quiet they are
        dossier["best_views"] = best = pages[0].get("views") or 0
        return "skip", f"The busiest page that suits their product gets {best} visits a month, under your minimum of {least}.", dossier, ""
    choice = await _ask_page(brain, company, facts, matches, clients, features)
    if choice is None:
        return "retry", "The agent gave no answer.", dossier, ""
    page = _pick(matches, choice.get("page"))
    campaign = await _campaign_choice(site, choice, features)
    if campaign:  # their campaign recipe leads; the page that suits them best is the second email's
        dossier["event"], lead, said = campaign
        rest = {"second": choice.get("page"), "second_dish": choice.get("dish"), "second_card": choice.get("card")} if page else {}
        if page and page["recipe"] == lead["recipe"]:
            rest = {}
        page, choice = lead, {**choice, **rest, "dish": said.get("dish"), "why": said.get("why"), "card": said.get("card")}
    if page is None:
        return "skip", "None of our pages are a natural fit for their product.", dossier, ""
    keep = ("recipe", "url", "title", "restaurant", "views")
    dossier["page"] = {**{k: page.get(k) for k in keep}, "dish": _dish(str(choice.get("dish") or ""))[:120]}
    dossier["kind"] = _clean(str(choice.get("kind") or "")).lower()[:30]
    dossier["why"] = _clean(str(choice.get("why") or ""))[:240]
    dossier["card"] = _card(choice.get("card"))
    dossier["client"] = _pick(clients, choice.get("client"))
    if not dossier["page"]["dish"] or not dossier["kind"] or (need_mockup and not dossier["card"]):
        return "retry", "The agent's answer was incomplete.", dossier, ""

    demand, _ = await site.call("get_recipe_demand", {"recipes": [page["recipe"]]})
    row = next(iter(demand.get("recipes") or []), {})
    trend = ((row.get("search") or {}).get("trend")) or {}
    shown = ((row.get("search") or {}).get("current") or {}).get("impressions") or 0
    enough = shown >= MIN_IMPRESSIONS
    dossier["trend"] = {"percent": trend.get("changePercent"), "usable": bool(trend.get("usable")) and enough,
                        "reason": trend.get("reason", "") if enough or not trend.get("usable")
                        else f"Too small to mention: shown {shown} times in four weeks."}
    if _opt("research_require_hook") and not (dossier["trend"]["usable"] or facts["news"] or campaign):
        return "skip", "No timely reason to write: no recent news, rising recipe or upcoming campaign.", dossier, ""

    mockup = ""
    if (need_mockup or int(_opt("mockup_share") or 0) > 0) and facts["picture"] and dossier["card"]:
        name = facts["product"]["name"]
        try:
            mockup = await _mockup(site, page, name, dossier["card"], facts["picture"], mockup_path(company.id))
        except SourceError as e:
            if need_mockup:
                raise
            dossier["mockup_problem"] = str(e)
        second, card = _pick(matches, choice.get("second")), _card(choice.get("second_card"))
        dish = _dish(str(choice.get("second_dish") or ""))[:120]
        if mockup and second and second["recipe"] != page["recipe"] and card and dish:
            try:  # the second email's picture; without it that email goes out in words alone
                await _mockup(site, second, name, card, facts["picture"], mockup_path(company.id, 2))
                dossier["second"] = {**{k: second.get(k) for k in keep}, "dish": dish}
            except SourceError as e:
                logger.info("Brand research: no second mockup for %s: %s", company.domain, e)
    return "ready", "", dossier, mockup


# --- each engine cycle -------------------------------------------------------------------

def _deliverable(config) -> str:
    """Addresses the Sender will accept. Research on one it refuses would be wasted."""
    risky = config is None or getattr(config.channels.email, "send_to_risky", False)
    return "('verified','risky')" if risky else "('verified')"


async def _waiting(state, config=None) -> list[dict]:
    """Companies with someone to write to and no fresh research, verified addresses first."""
    stale = (_now() - timedelta(days=FRESH_DAYS)).isoformat()
    return await _rows(state, f"""SELECT p.company_id AS id, MAX(p.email_status='verified') AS verified, MAX(p.id) AS person,
        COALESCE(r.tries, 0) AS tries FROM prospects p LEFT JOIN brand_research r ON r.company_id=p.company_id
        WHERE p.status='new' AND p.email != '' AND p.email_status IN {_deliverable(config)} AND COALESCE(p.company_id,'') != ''
          AND p.company_id NOT IN (SELECT company_id FROM brand_drafts)
          AND (r.company_id IS NULL OR r.status='new' OR (r.status='retry' AND r.tries < ?) OR r.updated_at < ?)
        GROUP BY p.company_id ORDER BY verified DESC, MAX(p.created_at) DESC""", (MAX_TRIES, stale))


async def done_today(state) -> int:
    rows = await _rows(state, "SELECT COUNT(*) AS n FROM brand_research WHERE status IN ('ready','skip') AND updated_at >= ?",
                       (_now().date().isoformat(),))
    return rows[0]["n"]


async def run(brain, state, config, env) -> dict:
    if not _opt("research_required"):
        return {}
    if not connected():
        return {"waiting": "connect your site under Set up, Data sources"}
    from sellbird import event_campaigns
    await sync_reach(state)
    await event_campaigns.sync(state, brain)
    await park_skipped(state)
    await redo_outdated(state)
    await redo_without_reach(state)
    room = min(PER_CYCLE, int(_opt("research_per_day") or 0) - await done_today(state))
    waiting = (await _waiting(state, config))[:max(0, room)]
    counts: dict = {}
    if not waiting:
        return counts
    try:
        async with Source() as site:
            clients = await all_clients(state, site)
            features = await feature_pages(brain, state, site, await event_campaigns.planned_features(state))
            for row in waiting:
                if brain.paused_reason:
                    break
                company = await state.get_company(row["id"])
                if company is None or not company.domain:
                    await _save(state, row["id"], "skip", "No website to research.")
                    continue
                try:
                    status, reason, dossier, mockup = await research(
                        brain, state, company, env, site, clients, features)
                except SourceError as e:
                    status, reason, dossier, mockup = "retry", str(e), {}, ""
                if status == "retry" and brain.paused_reason:
                    break  # the model is out, not the company's fault
                tries = row["tries"] + 1 if status == "retry" else 0
                if status == "retry" and tries >= MAX_TRIES:
                    status = "skip"
                await _save(state, company.id, status, reason, dossier, mockup, tries)
                counts[status] = counts.get(status, 0) + 1
                await park_skipped(state)
                logger.info("Brand research: %s: %s %s", company.domain, status, reason)
    except SourceError as e:
        logger.warning("Brand research: %s", e)
        await state.set_setting("brand_research_problem", str(e))
        return {**counts, "problem": str(e)}
    await state.set_setting("brand_research_problem", "")
    return counts


# --- what the Writer may write for ---------------------------------------------------------

async def _status_of(state, company_ids) -> dict:
    ids = sorted({c for c in company_ids if c})
    if not ids:
        return {}
    rows = await _rows(state, f"SELECT * FROM brand_research WHERE company_id IN ({','.join('?' * len(ids))})", ids)
    return {r["company_id"]: {**r, "dossier": json.loads(r["dossier_json"] or "{}")} for r in rows}


async def _ready_people(state, config=None) -> list[str]:
    """One person per researched company: a verified address first, then a named person, then the
    best score. Three near-identical personal emails to one company would give the game away."""
    rows = await _rows(state, f"""SELECT p.id, p.company_id FROM prospects p JOIN brand_research r ON r.company_id=p.company_id
        WHERE p.status='new' AND p.email != '' AND p.email_status IN {_deliverable(config)} AND r.status='ready'
          AND p.company_id NOT IN (SELECT company_id FROM brand_drafts)
        ORDER BY p.email_status='verified' DESC, COALESCE(p.first_name,'') != '' DESC, COALESCE(p.score,0) DESC, p.created_at""")
    first: dict = {}
    for r in rows:
        first.setdefault(r["company_id"], r["id"])
    return list(first.values())


async def gate(state, prospects: list, config=None) -> list:
    """The prospects the Writer may write for now. Everyone else waits for research."""
    if not _opt("research_required"):
        return prospects
    ready = set(await _ready_people(state, config))
    return [p for p in prospects if p.id in ready]


async def park_skipped(state) -> int:
    """People at companies research found nothing for: out of the Writer's queue, visible as
    "Nothing to write about yet"."""
    return await _exec(state, """UPDATE prospects SET status='no_tip' WHERE status='new' AND company_id IN
        (SELECT company_id FROM brand_research WHERE status='skip')""")


async def writable(state, count: int, config=None) -> int:
    """How many people are ready to be written to, so waiting for research never stalls finding people."""
    return min(count, len(await _ready_people(state, config))) if _opt("research_required") else count


MARK = "[mockup]"  # in a draft, on its own line: where the picture goes


def greeting_for(prospect) -> str:
    hello = _opt("research_greeting") or "Hi"
    named = bool(prospect.first_name) and not prospect.is_company_inbox
    return f"{hello} {prospect.first_name}," if named else f"{hello},"


def _numbers(text: str) -> set:
    return set(re.findall(r"\d+", re.sub(r"(?<=\d),(?=\d{3})", "", text)))


def picture_mode(prospect_id: str, has_picture: bool, provider: str) -> str:
    """'shown' in the email, 'offered' in words, or 'none'. The split is fixed per person."""
    share = int(_opt("mockup_share") or 0)
    if not has_picture or share <= 0:
        return "none"
    bucket = int(hashlib.sha256(str(prospect_id).encode()).hexdigest(), 16) % 100
    return "shown" if provider == "resend" and bucket < share else "offered"


def _dish(title: str) -> str:
    return _clean(re.sub(r"\(?\bcopycats?\b( recipe)?\)?", "", title or "", flags=re.I))


def _feature_date(d: dict) -> str:
    when = datetime.fromisoformat(d["event"]["date"])
    return f"{when:%B} {when.day}"


def _day(iso: str) -> str:
    when = datetime.fromisoformat(iso)
    return f"{when:%B} {when.day}"


def _timing(d: dict) -> str:
    """When it goes live and until when they can join, only as the calendar has it."""
    closes = d["event"].get("deadline") or ""
    if d["event"].get("page"):
        return "The page is already up" + (", and we're confirming partners now." if closes == "now" else
                                           f", and we're confirming partners until {_day(closes)}." if closes else ".")
    if closes == "now":
        return f"It goes live {_feature_date(d)}, and we're confirming partners now."
    return f"It goes live {_feature_date(d)}" + (f", and we're confirming partners until {_day(closes)}." if closes else ".")


def _to_write(d: dict, views: int) -> dict:
    """The dossier as the Writer sees it. The only reach it may quote is the whole site's (site_views): the matching recipes' own total is for the reviewer, since one busy page can make up most of it."""
    return {**d, "site": 0 if d.get("event") else views}


def _facts_text(d: dict, mode: str) -> str:
    lines = [f"- Their product: {d['product']['name']} (a {d['kind']})" + (" (their site calls it a best seller)" if d.get("bestseller") else "")]
    if d.get("uses"):
        who = "their own site says" if d["uses"].get("own") else "a review or shop listing says, not the brand"
        lines.append(f"- What it goes with ({who}): {d['uses']['text']}")
    if d.get("site"):
        lines.append(f"- All our recipes together got over {d['site']:,} views last month")
    lines.append(f"- Our recipe: {d['page']['dish']}. Nobody's {d['kind']} is next to it yet.")
    if d.get("why"):
        lines.append(f"- Why they fit: {d['why']}")
    if d.get("event"):
        e = d["event"]
        if e.get("page"):
            lines.append(f"- Our campaign for {_dish(e['name'])}: a page on our site with {e['page']['recipes']} recipes. This recipe is on it"
                         + (f", under {_dish(e['page']['section'])}" if e["page"].get("section") else "") + f". {_timing(d)}")
        else:
            lines.append(f"- Our upcoming feature, which this recipe is part of: {_dish(e['name'])}. {_timing(d)}")
        if e.get("angle"):
            lines.append(f"- Internal notes on the feature, to understand it, never to repeat: {_dish(e['angle'])}")
        for s in e.get("searches") or []:
            lines.append(f"- Searches around it: \"{s['term']}\" was searched {s['count']:,} times {s['when']}" + (f" in {s['where']}" if s["where"] else ""))
    if d.get("client"):
        lines.append(f"- A past client, in these exact words: {client_line(d['client'])}")
    if d.get("second"):
        lines.append(f"- For email 2, another recipe of ours their product suits: {d['second']['dish']}")
    lines.append({"shown": "- Picture: a mockup of their product on that recipe page goes where you write [mockup]. It is a concept, not live.",
                  "offered": "- Picture: we have already made a mockup of their product on that recipe page. Offer to send it.",
                  "none": "- Picture: none. Don't mention a mockup."}[mode])
    return "\n".join(lines)


def _has(name: str, text: str) -> bool:
    """Is the product or recipe named? Years and small words may be left out."""
    words = [w for w in _norm(name).split() if len(w) > 2 and not re.fullmatch(r"20\d\d", w) and w not in ("the", "and", "with")]
    hay = set(_norm(text).split())
    return bool(words) and sum(w in hay for w in words) >= max(1, round(len(words) * 0.6))


def draft_problems(emails: list[dict], d: dict, facts: str, mode: str, names=(), greeting: str = "") -> list[str]:
    """What's wrong with a researched sequence, in words the model can act on."""
    from sellbird.email_style import _first_line, _SELF_OPENING_RE, style_problems, words
    from sellbird.gate import pre_send_check
    out = []
    allowed = _numbers(facts)
    event, client = d.get("event"), d.get("client") or {}
    own = [d["product"]["name"], d["page"]["title"], client.get("name", "")]
    terms = [s["term"] for s in (event or {}).get("searches") or []]
    for i, mail in enumerate(emails, 1):
        subject, body = mail["subject"], mail["body"]
        text = subject + "\n" + body
        found = list(style_problems(subject, body, kind="cold", step=i, names=[*names, *own], shape=False))
        # What the Sender's own gate would refuse ("congratulations" is on its list).
        found += pre_send_check("someone@example.com", subject, body).reasons
        cap = FIRST_MAX_WORDS if i == 1 else FOLLOW_MAX_WORDS
        if words(body) > cap:
            found.append(f"is {words(body)} words; keep it to {cap}")
        if body.count("?") > 1:
            found.append("asks more than one question")
        if words(subject) > 8:
            found.append("has a subject over 8 words")
        strange = sorted(_numbers(text) - allowed)
        if strange:
            found.append(f"uses a number that isn't in the facts ({strange[0]})")
        if re.search(r"https?://|www\.", text):
            found.append("has a link")
        if re.search(r"best[ -]?sell", text, re.I) and not d.get("bestseller"):
            found.append("calls it a best seller, which no source says")
        if re.search(r"\b(now live|is live|already live|went live)\b", text, re.I):
            found.append("suggests the placement is live; it is only a concept")
        if re.search(r"\d+\s?(%|percent)[^.?\n]{0,40}\bsearch(es|ed|ing)?\b|\bsearch(es)?\b[^.?\n]{0,30}\d+\s?(%|percent)", text, re.I):
            found.append("calls the interest figure searches; say Google is showing the recipe more")
        line = client_line(client)
        if client and client["name"].lower() in body.lower() and line.lower() not in body.lower():
            found.append(f"changes the sentence about the past client; use it word for word: {line}")
        unquoted = re.sub("|".join(f"[\"\u201c]{re.escape(t)}[,.]?[\"\u201d]" for t in terms), "", body, flags=re.I) if terms else body
        if re.search(r"[\"\u201c\u201d]|\b(in your( own)? words|your (own )?(tasting )?notes)\b", unquoted, re.I):
            found.append("quotes someone; say the idea plainly instead")
        if re.search(r"\bjust (named|won|launched|released|took|picked|earned|announced)\b", text, re.I):
            found.append("says news just happened; give the month or leave out the timing")
        if re.search(r"\bcopycats?\b", text, re.I):
            found.append("says copycat")
        if i == 1:
            if not _has(d["product"]["name"], body):
                found.append("doesn't name their product")
            if not (_has(d["page"]["dish"], body) or _has(_dish(d["page"]["title"]), body)):
                found.append(f"doesn't name our recipe ({d['page']['dish']})")
            if re.search(r"\b(I'm|I am|my name is) [A-Z]\w+", body) or re.search(r"\b(recipe )?(web)?site and (a )?(weekly|dinner|newsletter)", body, re.I):
                found.append("introduces you or describes the company; say why people come instead")
            if client and client["name"].lower() not in body.lower():
                found.append("leaves out the past client")
            if event and not event.get("page") and _feature_date(d) not in body:
                found.append(f"doesn't say when the feature goes live ({_feature_date(d)})")
            if event and (event.get("deadline") or event.get("page")) and _timing(d).lower() not in body.lower():
                found.append(f"changes when they can join; use this word for word: {_timing(d)}")
            if event and event.get("searches") and not any(f"{s['count']:,}" in body for s in event["searches"]):
                found.append("leaves out the search figure")
            if event and event.get("page") and re.search(r"\b(putting together|goes live|going live|upcoming)\b", text, re.I):
                found.append("says the campaign is still coming; its page is already up")
            if not event and re.search(r"\b(goes live|coming up|upcoming|we're putting together|campaign)\b", text, re.I):
                found.append("mentions an upcoming feature; there is none for them")
            if not body.split("\n\n" + _closing_start(body))[0].rstrip().endswith("?"):
                found.append("doesn't end on a question")
            if d.get("site") and f"over {d['site']:,} views" not in body:
                found.append(f"leaves out how many views our recipes got (over {d['site']:,} views last month)")
            if d.get("site") and re.search(rf"{d['site']:,}\s+(home )?(cooks|people|readers|visitors)\b", body, re.I):
                found.append("calls views people; the figure counts views")
            if re.search(r"\bgrowing\b", body, re.I):
                found.append("says growing, which the facts don't")
            if "site" not in d and _SELF_OPENING_RE.match(_first_line(body)):
                found.append('opens with us ("I", "we" or "our"); open with them')
            pictured = re.search(r"mock ?up|mocked", body, re.I)
            if mode == "offered" and not pictured:
                found.append("doesn't mention the mockup")
            if mode == "none" and re.search(r"mock ?up|mocked", body, re.I):
                found.append("mentions a mockup that doesn't exist")
        marks = body.count(MARK)
        wanted = 1 if mode == "shown" and (i == 1 or (i == 2 and d.get("second"))) else 0
        if marks != wanted or (wanted and f"\n\n{MARK}\n\n" not in body):
            found.append(f"needs {MARK} once, on a line of its own" if wanted else f"has {MARK}, but there is no picture for it")
        if greeting and body.split("\n")[0].strip() != greeting:
            found.append(f'has to start with "{greeting}"')
        out += [f"Email {i} {p}" for p in found]
    return out


def _intro(config) -> str:
    """The first sentence of what you sell. Later ones carry audience figures nobody has checked."""
    text = _clean(getattr(config.product, "description", "") or "")
    return re.split(r"(?<=[.!?])\s", text)[0][:200]


def _sign_off() -> str:
    text = str(_opt("research_sign_off") or "").strip().rstrip(",")
    return f"{text},\n" if text else ""


def _closing_start(body: str) -> str:
    """Where the sign-off begins: its first line, or the name alone."""
    first = _sign_off().split("\n")[0]
    return first if first and f"\n\n{first}" in body else body.rstrip().split("\n")[-1]


def _signed(body: str, config) -> str:
    from sellbird.email_style import tidy, with_sign_off
    first = (config.persona.name or "").strip().split(" ")[0]
    signed = with_sign_off(tidy(body), config.persona.name)
    return signed[:-len(first)] + _sign_off() + first if first and signed.endswith(first) else signed


async def write_sequence(writer, prospect, length: int) -> list[dict] | None:
    """Every email for one researched person, or None when this isn't one. [] = couldn't write it."""
    if not _opt("research_required"):
        return None
    entry = (await _status_of(writer.state, [prospect.company_id])).get(prospect.company_id)
    if not entry or entry["status"] != "ready":
        return None
    from sellbird.untrusted import UNTRUSTED_RULE, fence
    d, config = _to_write(entry["dossier"], await site_views(writer.state)), writer.config
    has_picture = bool(entry["mockup"]) and mockup_path(prospect.company_id).is_file()
    mode = picture_mode(prospect.id, has_picture, config.channels.email.provider)
    facts = _facts_text(d, mode)
    first = (config.persona.name or "").split(" ")[0]
    named = bool(prospect.first_name) and not prospect.is_company_inbox
    greeting = greeting_for(prospect)
    to = (f"{prospect.full_name()}, {prospect.title or 'role unknown'} at {prospect.company}" if named
          else f"the general inbox at {prospect.company}; no name is known")
    kind, product = d["kind"], d["product"]["name"]
    if d.get("event"):
        opening = (("Open with the search figure, with the searched words in double quotes. " if d["event"].get("searches") else
                    "Open with the moment the feature is for. ")
                   + ("Then, in one sentence, that we have a page of recipes for it: say what they are in plain words "
                      if d["event"].get("page") else
                      "Then, in one sentence, that we're putting together recipes for it: say what they are in plain words ")
                   + "a cook would use, never the feature's title."
                   + f"\n  2. One of them is our recipe, and it has no {kind} yet. Then that you think their product would be a lovely match for it")
        close = f'"{_timing(d)}", word for word. Then ask if they would like to see {product} in it.'
    else:
        reach = f"Our recipes got over {d['site']:,} views last month, and some of them" if d.get("site") else "Some of our recipes"
        opening = (f'"{reach} would pair really well with {product}.", word for word, with their product named the way they would say it.'
                   "\n  2. How it could look on one of them: our recipe, in one short sentence")
        close = f"Ask if they would like to see {product} there."
    picture = {"shown": f", ending in a colon. Then {MARK} alone on its own line.",
               "offered": ". Say you mocked it up and can send it.", "none": "."}[mode]
    later = "" if length < 2 else (
        "\n- Email 2 (3 days later), 15 to 40 words: "
        + (f"the same product with our other recipe, in one sentence ending in a colon, then {MARK} alone on its own line, then one short question." if d.get("second") and mode == "shown"
           else "one more thing about why the product suits the recipe, then one short question.")
        + ("\n- The last email, 10 to 25 words: ask if there is someone else who looks after this. No guilt." if length > 2 else ""))
    site_line = _opt("research_site_line") or (
        _intro(config) + (" Our recipes let them recreate a restaurant's dish at home." if d["page"].get("restaurant") else ""))
    moment = f"they'd see it right as they decide what to pour, cook with or buy,\n     whichever is true for a {kind}. Never introduce yourself or describe the company."
    why_here = (f'One sentence that starts "People come to {config.persona.company} to" and says why they come, then what\n'
                f"     that means for this product: {moment}\n     Why they come: {site_line}" if d.get("event") else
                f"One short sentence on what that means for this product: {moment}")
    prompt = f"""You are {first} from {config.persona.company}. {_intro(config)}
You looked into this company before writing. Write the way a thoughtful colleague would: specific, warm,
short. It must not read like a template or a pitch.

To: {to}

FACTS, everything you may say about them or about your work:
{fence(facts, "checked facts")}
{UNTRUSTED_RULE}

Write {length} email{"s" if length > 1 else ""}. Every one starts with "{greeting}" on its own line.
- Email 1, {"60 to 110" if d.get("event") else "45 to 80"} words, short paragraphs in this order:
  1. {opening}{picture}
  3. {why_here}{" Follow it with the sentence about the past client, word for word." if d.get("client") else ""}
  4. {close}{later}
- Email 1's subject: 3 to 7 plain words naming their product, like something a friend would type.
  Lowercase except names. If there is an upcoming feature, the moment belongs in it.
- Describe our recipe in the plain words the facts use. Never call it a copycat or name the restaurant.
- Use their product's name the way they would say it, without the vintage or size.
- Nobody is quoted. Never say "in your words" or "your notes".
- One question per email, and it ends the email. No dashes between words, no exclamation marks, no links,
  no lists, no flattery, no "free", no prices or packages, no numbers that aren't in the facts.
- Never say or suggest their product is already on our site.
- No sign-off: it is added for you.
{await writer._feedback_block_base([prospect.id])}

Answer as a JSON array of {length}: [{{"subject": "", "body": ""}}]"""

    problems, emails = [], []
    for attempt in range(2):
        again = ("\n\nYour last try had problems. Fix every one and change nothing else:\n- " + "\n- ".join(problems)
                 + "\n" + fence(json.dumps(emails, ensure_ascii=False), "last try")) if problems else ""
        raw = await writer.brain.think_json(prompt + again, session_id="sellbird-writer", agent="writer", task="researched_email")
        writer._no_reply = raw is None and bool(getattr(writer.brain, "last_reply_empty", False))
        if writer._no_reply:
            return []
        if isinstance(raw, dict):
            raw = raw.get("emails") or raw.get("sequence") or [raw]
        emails = [{"subject": _clean(str(m.get("subject") or ""))[:120], "body": str(m.get("body") or "").strip()[:2000]}
                  for m in (raw if isinstance(raw, list) else []) if isinstance(m, dict)][:length]
        if len(emails) < length or not all(m["body"] for m in emails) or not emails[0]["subject"]:
            problems, emails = [f"Answer with exactly {length} complete emails"], []
            continue
        for m in emails:
            m["subject"] = m["subject"] or emails[0]["subject"]
            m["body"] = _signed(m["body"], config)
        problems = draft_problems(emails, d, facts, mode, names=[prospect.company, prospect.first_name, prospect.last_name],
                                  greeting=greeting)
        if not problems:
            await _exec(writer.state, "INSERT OR REPLACE INTO brand_drafts (prospect_id, company_id, picture, created_at) VALUES (?,?,?,?)",
                        (prospect.id, prospect.company_id, mode, _now().isoformat()))
            return emails
    logger.warning("Writer: dropped the researched email for %s: %s", prospect.company, "; ".join(problems))
    return []


def campaign_key(prospect, entry) -> str:
    d = entry["dossier"]
    return f"{prospect.company}: {d['product']['name']} ({prospect.first_name or prospect.email})"[:160]


async def campaign_keys(state, prospects) -> dict:
    """{prospect id: campaign name}. One campaign each, so follow-ups are personal too."""
    if not _opt("research_required"):
        return {}
    known = await _status_of(state, [p.company_id for p in prospects])
    return {p.id: campaign_key(p, known[p.company_id]) for p in prospects
            if (known.get(p.company_id) or {}).get("status") == "ready"}


# --- sending the picture -------------------------------------------------------------------

async def picture_for(state, item: dict) -> dict | None:
    """The picture that goes with this outbox email: where its text says [mockup]."""
    marked = MARK in str(item.get("body") or "")
    step = int(item.get("step") or 0)
    rows = [] if item.get("kind") != "sequence" or step not in (1, 2) else await _rows(
        state, "SELECT * FROM brand_drafts WHERE prospect_id=? AND picture='shown'", (item.get("prospect_id"),))
    if not rows or (step == 2 and not marked):
        if marked:
            raise ValueError(f"the text still says {MARK}, but no picture is set to go with it")
        return None
    path = mockup_path(rows[0]["company_id"], step)
    if not path.is_file():
        raise FileNotFoundError("the mockup this email shows is missing")
    entry = (await _status_of(state, [rows[0]["company_id"]])).get(rows[0]["company_id"]) or {}
    d = entry.get("dossier") or {}
    event, today = d.get("event") or {}, _now().date().isoformat()
    if step == 1 and any(day and day != "now" and day < today for day in (event.get("deadline"), "" if event.get("page") else event.get("date"))):
        raise ValueError("the campaign date in it has passed; research this company again")
    page = d.get("second" if step == 2 else "page") or {}
    alt = f"Concept: {(d.get('product') or {}).get('name', 'your product')} on our {_dish(page.get('title') or 'recipe')} page"
    return {"data": path.read_bytes(), "alt": alt[:200]}


def with_picture(body: str, sign_off: str, picture: dict, render_html=None) -> tuple[str, str, dict]:
    """(plain text, HTML with the picture where the text says [mockup], the attachment Resend needs).
    Without that line, as when it was edited out, the picture goes above the sign-off."""
    import html as h
    if MARK in body:
        before, _, after = body.partition(MARK)
        marked = before + MARK + after.replace(MARK, "")
    else:
        cuts = [body.rfind("\n\n" + end) for end in (_sign_off() + sign_off, sign_off)] if sign_off else []
        cut = next((c for c in cuts if c >= 0), -1)
        marked = body[:cut] + f"\n\n{MARK}" + body[cut:] if cut >= 0 else body + f"\n\n{MARK}"
    if render_html is not None:
        page = render_html(marked)
    else:
        paragraphs = [p for p in re.split(r"\n[ \t]*\n", marked.strip()) if p.strip()]
        page = ('<!DOCTYPE html>\n<html><head><meta charset="utf-8"></head><body>\n'
                '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.5">\n'
                + "\n".join('<p style="margin:0 0 1em 0">' + h.escape(p).replace("\n", "<br>") + "</p>" for p in paragraphs)
                + "\n</div></body></html>\n")
    img = (f'<img src="cid:mockup" width="340" alt="{h.escape(picture["alt"])}" '
           'style="display:block;width:340px;max-width:100%;height:auto;border:1px solid #d9dedd;border-radius:12px">')
    page = page.replace(MARK, img)
    return marked.replace(MARK, f"[Picture: {picture['alt']}]"), page, {"filename": "mockup.jpg", "content": base64.b64encode(picture["data"]).decode(),
                  "content_id": "mockup", "content_type": "image/jpeg"}


# --- the dashboard -------------------------------------------------------------------------

async def for_outbox(state, items: list[dict]) -> None:
    """Attach what each researched draft is built on, for the reviewer."""
    ids = sorted({i.get("prospect_id") for i in items if i.get("prospect_id")})
    if not ids:
        return
    drafts = {r["prospect_id"]: r for r in await _rows(
        state, f"SELECT * FROM brand_drafts WHERE prospect_id IN ({','.join('?' * len(ids))})", ids)}
    known = await _status_of(state, [r["company_id"] for r in drafts.values()])
    for item in items:
        draft = drafts.get(item.get("prospect_id"))
        entry = known.get(draft["company_id"]) if draft else None
        if not entry or item.get("kind") != "sequence":
            continue
        item.setdefault("context", {})["research"] = {
            **view(entry), "picture": draft["picture"], "company_id": draft["company_id"],
            "has_picture": bool(entry["mockup"]) if int(item.get("step") or 1) == 1 else bool(entry["dossier"].get("second"))}


def view(entry: dict) -> dict:
    d = entry.get("dossier") or {}
    return {"product": d.get("product"), "bestseller": bool(d.get("bestseller")), "uses": d.get("uses"), "news": d.get("news"),
            "page": d.get("page"), "why": d.get("why", ""), "trend": d.get("trend"), "group": d.get("group"), "event": d.get("event"),
            "client": client_line(d.get("client") or {}), "second": d.get("second"), "mockup_problem": d.get("mockup_problem", "")}


async def set_picture(state, prospect_id: str, on: bool) -> bool:
    rows = await _rows(state, "SELECT * FROM brand_drafts WHERE prospect_id=?", (prospect_id,))
    if not rows or (on and not mockup_path(rows[0]["company_id"]).is_file()):
        return False
    await _exec(state, "UPDATE brand_drafts SET picture=? WHERE prospect_id=?", ("shown" if on else "offered", prospect_id))
    return True


async def retry(state, company_id: str) -> int:
    """Research a company again. Its waiting drafts are rejected; one you approved or sent stays."""
    if not await _rows(state, "SELECT 1 FROM brand_research WHERE company_id=? AND status IN ('skip','ready')", (company_id,)):
        return 0
    if await _rows(state, """SELECT 1 FROM outbox o JOIN prospects p ON p.id=o.prospect_id WHERE p.company_id=?
            AND o.status IN ('approved','sending','sent')""", (company_id,)):
        return 0
    for d in await _rows(state, "SELECT prospect_id FROM brand_drafts WHERE company_id=?", (company_id,)):
        await _leave_old_campaigns(state, d["prospect_id"])
        await _exec(state, "UPDATE prospects SET status='new' WHERE id=? AND status='queued'", (d["prospect_id"],))
    await _exec(state, "DELETE FROM brand_drafts WHERE company_id=?", (company_id,))
    await _exec(state, "UPDATE prospects SET status='new' WHERE company_id=? AND status='no_tip'", (company_id,))
    return await _exec(state, "UPDATE brand_research SET status='new', tries=0, reason='' WHERE company_id=?", (company_id,))


async def retry_many(state, company_ids) -> tuple[int, int]:
    """Research several companies again. Returns (back in line, left alone)."""
    ids = list(dict.fromkeys(str(i) for i in company_ids if i))
    done = sum([await retry(state, i) for i in ids])
    return done, len(ids) - done


async def redo_outdated(state) -> int:
    """Research again what an older version of this prepared and nobody has approved, and the companies
    it skipped under a rule that is now off."""
    from sellbird import event_campaigns
    sources = await event_campaigns._rows(state, "SELECT last_read, error FROM event_sources")
    current = {(f["name"], f["keywords"]) for f in await event_campaigns.planned_features(state)} \
        if sources and all(x["last_read"] and not x["error"] for x in sources) else None
    n = 0
    for r in await _rows(state, "SELECT company_id, status, reason, dossier_json FROM brand_research WHERE status IN ('ready','skip')"):
        d = json.loads(r["dossier_json"] or "{}")
        old = int(d.get("v") or 0) < (READY_VERSION if r["status"] == "ready" else SKIP_VERSION) and bool(d)
        freed = r["status"] == "skip" and (
            (r["reason"].startswith("No timely reason") and not _opt("research_require_hook"))
            or (r["reason"].startswith("The busiest page") and (d.get("best_views") or 0) >= int(_opt("research_min_views") or 0)))
        # Written before a campaign's page was read first: its recipe may not be in the campaign at all.
        event = d.get("event") if r["status"] == "ready" else None
        unread = bool(event) and not event.get("page") and not event.get("known")
        # Your calendar changed since: the campaign is gone from it, or is for other kinds of brand now.
        moved = bool(event) and current is not None and (event.get("name"), event.get("keywords")) not in current
        if old or freed or unread or moved:
            n += await retry(state, r["company_id"])
    return n


async def redo_without_reach(state) -> int:
    """Unapproved work from before your site could say how many views the matching recipes get is done
    again, once the site can."""
    old = [r["company_id"] for r in await _rows(state, "SELECT company_id, dossier_json FROM brand_research WHERE status='ready'")
           if "group" not in json.loads(r["dossier_json"] or "{}")]
    if not old:
        return 0
    try:
        async with Source() as site:
            data, _ = await site.call("match_recipes", {"terms": ["chicken"], "limit": 1, "group": True})
    except SourceError:
        return 0
    if "group" not in data:
        return 0
    return sum([await retry(state, company_id) for company_id in old])


_OLD_DRAFTS = """SELECT o.id, o.prospect_id FROM outbox o JOIN prospects p ON p.id=o.prospect_id
    LEFT JOIN brand_drafts b ON b.prospect_id=o.prospect_id
    WHERE o.kind='sequence' AND o.step=1 AND o.status='pending_review' AND b.prospect_id IS NULL AND p.status='queued'
      AND NOT EXISTS (SELECT 1 FROM outbox s WHERE s.prospect_id=o.prospect_id AND s.status IN ('sent','sending','approved'))"""


async def _leave_old_campaigns(state, prospect_id: str) -> None:
    """Take someone out of the campaigns that haven't gone out, so their old follow-ups can't be
    sent next to the new emails."""
    for c in await _rows(state, "SELECT id, prospect_ids_json FROM campaigns WHERE status='draft' AND prospect_ids_json LIKE ?",
                         (f'%"{prospect_id}"%',)):
        left = [i for i in json.loads(c["prospect_ids_json"] or "[]") if i != prospect_id]
        await _exec(state, "UPDATE campaigns SET prospect_ids_json=? WHERE id=?", (json.dumps(left), c["id"]))
    for o in await _rows(state, "SELECT id FROM outbox WHERE prospect_id=? AND kind='sequence' AND status='pending_review'", (prospect_id,)):
        await state.reject_outbox_item(o["id"])


async def redo_drafts(state) -> int:
    """Reject waiting first emails written without research, and queue those people for it."""
    if not _opt("research_required"):
        raise ValueError("Turn on \"Only write to researched companies\" first.")
    n = 0
    for row in await _rows(state, _OLD_DRAFTS):
        if await state.reject_outbox_item(row["id"]):
            await _leave_old_campaigns(state, row["prospect_id"])
            n += await _exec(state, "UPDATE prospects SET status='new' WHERE id=? AND status='queued'", (row["prospect_id"],))
    return n


async def overview(state, config=None) -> dict:
    rows = await _rows(state, """SELECT r.*, c.name, c.domain FROM brand_research r LEFT JOIN companies c ON c.id=r.company_id
        ORDER BY r.updated_at DESC LIMIT 200""")
    totals = {r["status"]: r["n"] for r in await _rows(state, "SELECT status, COUNT(*) AS n FROM brand_research GROUP BY status")}
    split = await _rows(state, """SELECT b.picture, COUNT(*) AS sent, SUM(EXISTS(SELECT 1 FROM conversations c
        WHERE c.prospect_id=b.prospect_id)) AS replied FROM brand_drafts b JOIN outbox o ON o.prospect_id=b.prospect_id
        AND o.step=1 AND o.kind='sequence' AND o.status='sent' GROUP BY b.picture""")
    return {
        "connected": connected(), "url": source_url(), "key_set": bool(source_token()),
        "problem": await state.get_setting("brand_research_problem", ""),
        "reach": {**(saved := await reach(state)), "fresh": _reach_fresh(saved)},
        "totals": totals, "today": await done_today(state), "waiting": len(await _waiting(state, config)),
        "old_drafts": len(await _rows(state, _OLD_DRAFTS)),
        "clients": clients_text(await get_clients(state)),
        "clients_proposed": await state.get_setting(CLIENTS_PROPOSED_KEY, ""),
        "picture_results": [{"picture": r["picture"], "sent": r["sent"], "replied": r["replied"] or 0} for r in split],
        "companies": [{"id": r["company_id"], "name": r["name"] or r["domain"], "domain": r["domain"], "status": r["status"],
                       "reason": r["reason"], "has_picture": bool(r["mockup"]), "updated_at": r["updated_at"],
                       **view({"dossier": json.loads(r["dossier_json"] or "{}")})} for r in rows],
    }


async def save_clients(state, text: str) -> int:
    rows = parse_clients(text)
    await state.set_setting(CLIENTS_KEY, json.dumps(rows, ensure_ascii=False))
    await state.set_setting(CLIENTS_PROPOSED_KEY, "")
    return len(rows)


async def propose_clients(state, text: str) -> int:
    """From the agent: shown to the owner, used only once they save it."""
    rows = parse_clients(text)
    if not rows:
        raise ValueError("Give one client per line: Name | category | what you did for them.")
    await state.set_setting(CLIENTS_PROPOSED_KEY, clients_text(rows))
    return len(rows)
