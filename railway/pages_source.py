"""Directory pages as a discovery source ("Find businesses" -> Directory pages).

You save pages that list the kind of business you want (an agent list, a member directory, a
trade-show exhibitor page). Each saved page is one query. Sellbird reads it and takes the
businesses it links to:
  * links on the page that point to other websites are taken as businesses;
  * if the page has few of those (a directory whose entries are profile pages on the same site),
    it opens up to MAX_PROFILES of the profile pages and takes the first outside website each links to.
Your bad-fit list, academic/government sites and your disqualifiers are applied on the way in.
Claude's fit check still runs before anyone at the company is looked up.
Pages that need a login show up empty. Pages that build their list with JavaScript are read in a
real browser (Browserless, see railway/render.py) when one is set up; add [js] to a page's note to
always use the browser for it. Free; reads pages only.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from sellbird.collectors import render
from sellbird.collectors.discover import (
    Business, DiscoveryProvider, DiscoveryQuery, is_junk, name_from_domain, normalize_domain,
)

logger = logging.getLogger(__name__)
_JS_MARK = re.compile(r"\[js\]", re.I)

MAX_PAGES = 30
MAX_PROFILES = 40
MIN_DIRECT_LINKS = 3
FILE_NAME = "discovery_pages.json"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36")
_GENERIC = {"website", "visit website", "visit", "click here", "here", "www", "learn more", "read more",
            "more", "link", "site", "web", "homepage", "home", "contact", "email", "details", "view"}
_SKIP_PATH = re.compile(r"\.(pdf|jpe?g|png|gif|svg|zip|docx?|xlsx?)$", re.I)


def _private_host(host: str) -> bool:
    host = (host or "").strip("[]").lower()
    if not host or host == "localhost" or host.endswith((".local", ".internal", ".localhost")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast


def clean_pages(raw) -> tuple[list[dict], list[str]]:
    """The saved list, tidied, and what was wrong with it."""
    pages: list[dict] = []
    problems: list[str] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        note = " ".join(str(item.get("note") or "").split())[:120]
        if not url:
            continue
        if "://" not in url:
            url = "https://" + url
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            problems.append(f"{url[:80]} isn't a web address")
        elif _private_host(parsed.hostname):
            problems.append(f"{url[:80]} isn't a public website")
        elif url not in seen:
            seen.add(url)
            pages.append({"url": url, "note": note})
    if len(pages) > MAX_PAGES:
        problems.append(f"At most {MAX_PAGES} pages")
    return pages[:MAX_PAGES], problems


def load_pages(data_dir) -> list[dict]:
    try:
        raw = json.loads((Path(data_dir) / FILE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return clean_pages(raw)[0]


def save_pages(data_dir, pages: list[dict]) -> None:
    path = Path(data_dir) / FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(pages, indent=2), encoding="utf-8")


def saved_queries(data_dir, limit: int = 100) -> list[DiscoveryQuery]:
    return [DiscoveryQuery(term=p["url"], location=p["note"], limit=limit, depth=1)
            for p in load_pages(data_dir)]


def _text(tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split()) if tag is not None else ""


def _good_name(text: str, host: str) -> str:
    text = text.strip(" -|>–—")
    if 2 <= len(text) <= 80 and text.lower() not in _GENERIC and not text.lower().startswith(("http", "www.")):
        return text
    return name_from_domain(host)


def _links(html: str, base: str):
    """(external, internal): each a list of (absolute url, anchor text)."""
    soup = BeautifulSoup(html, "html.parser")
    page_host = normalize_domain(base)
    ext: list[tuple[str, str]] = []
    internal: list[tuple[str, str]] = []
    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = urljoin(base, href)
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or _SKIP_PATH.search(parsed.path):
            continue
        host = normalize_domain(url)
        if host == page_host or host.endswith("." + page_host) or page_host.endswith("." + host):
            internal.append((url.split("#")[0], _text(a)))
        else:
            ext.append((url, _text(a)))
    return ext, internal, soup


def _profile_urls(internal: list[tuple[str, str]], base: str) -> list[tuple[str, str]]:
    """Profile-looking links: the most common first folder among deeper same-site links."""
    base_path = urlparse(base).path.rstrip("/")
    deep = []
    for url, text in internal:
        path = urlparse(url).path.rstrip("/")
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 2 and path != base_path:
            deep.append((parts[0], url, text))
    if not deep:
        return []
    common, count = Counter(p for p, _, _ in deep).most_common(1)[0]
    if count < 5:
        return []
    seen, out = set(), []
    for prefix, url, text in deep:
        if prefix == common and url not in seen:
            seen.add(url)
            out.append((url, text))
    return out[:MAX_PROFILES]


class DirectoryPages(DiscoveryProvider):
    key = "pages"
    label = "Directory pages"
    kind = "listings"
    blurb = ("Pages you add that list the businesses you want: an agent list, a member directory, "
             "an exhibitor page. Sellbird reads each one and takes the businesses it links to.")
    cost_note = "free"
    free_tier = "unlimited"
    signup_url = "https://github.com/rhyslawsn/sellbird"  # unused: no key is needed
    env_keys = ()
    caveat = ("Add the pages under Directory pages below. A page that needs a login comes back empty. "
              "A page that builds its list with JavaScript is opened in a browser when one is set up "
              "(BROWSERLESS_URL); otherwise it comes back empty too.")

    async def _get(self, client: httpx.AsyncClient, url: str) -> str:
        r = await client.get(url, headers={"User-Agent": UA, "Accept": "text/html,*/*;q=0.5"})
        if r.status_code >= 400:
            raise RuntimeError(f"{url} answered {r.status_code}")
        if _private_host(r.url.host or ""):
            raise RuntimeError(f"{url} redirected somewhere that isn't a public website")
        return r.text

    async def _collect(self, client: httpx.AsyncClient, url: str, html: str) -> dict[str, tuple[str, str]]:
        """host -> (name, source page) for the businesses one page links to."""
        ext, internal, _ = _links(html, url)
        found: dict[str, tuple[str, str]] = {}

        def take(items, source):
            for link, text in items:
                host = normalize_domain(link)
                if not host or host in found or _private_host(host) or is_junk(host, text):
                    continue
                found[host] = (_good_name(text, host), source)

        take(ext, url)
        if len(found) < MIN_DIRECT_LINKS:
            sem = asyncio.Semaphore(5)

            async def profile(link: str, label: str):
                async with sem:
                    try:
                        page = await self._get(client, link)
                    except Exception:
                        return
                ext2, _, soup = _links(page, link)
                h1 = _text(soup.find("h1"))
                for out, text in ext2:
                    host = normalize_domain(out)
                    if host and not _private_host(host) and not is_junk(host, text):
                        found.setdefault(host, (_good_name(h1 or label, host), link))
                        return

            await asyncio.gather(*(profile(u, t) for u, t in _profile_urls(internal, url)))
        return found

    async def fetch(self, client: httpx.AsyncClient, env: dict, query: DiscoveryQuery) -> list[Business]:
        url = query.term
        note = query.location or ""
        force_browser = bool(_JS_MARK.search(note))
        category = " ".join(_JS_MARK.sub("", note).split())
        found: dict[str, tuple[str, str]] = {}
        plain_error: Exception | None = None
        if not force_browser:
            try:
                found = await self._collect(client, url, await self._get(client, url))
            except Exception as exc:
                plain_error = exc
        if (force_browser or len(found) < MIN_DIRECT_LINKS) and render.enabled():
            try:
                rendered = await render.render_html(url)
            except Exception as exc:
                logger.warning("Directory pages: browser read of %s failed (%s)", url, type(exc).__name__)
                rendered = ""
            if rendered:
                for host, value in (await self._collect(client, url, rendered)).items():
                    found.setdefault(host, value)
        if plain_error is not None and not found:
            raise plain_error

        try:
            from sellbird.config import load_config
            from sellbird.icp_audit import hard_rules
            icp = load_config().icp.model_dump()
        except Exception:
            icp, hard_rules = {}, None
        out: list[Business] = []
        for host, (name, source) in found.items():
            if hard_rules and (hard_rules({"domain": host, "name": name}, icp) or ("", []))[0] == "not_icp":
                continue
            out.append(Business(name=name, domain=host, website="https://" + host, category=category,
                                has_website=True, external_id=f"pages:{host}", source_url=source,
                                provider="pages", raw_title=name))
            if len(out) >= query.limit:
                break
        return out


from sellbird.collectors import discover as _discover  # noqa: E402

_discover.PROVIDERS.setdefault("pages", DirectoryPages())
