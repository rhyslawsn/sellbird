"""Read a web page in a real browser, for pages that build their list with JavaScript.

Used by two things:
  * Directory pages (railway/pages_source.py): when a saved page gives no businesses from its plain
    HTML, or its note has [js], the page is opened in a browser and read again.
  * the page_links MCP tool: lets the agent look at what a page links to, the way a browser sees it.

The browser is your Browserless service on Railway: set BROWSERLESS_URL (its public address) and
BROWSERLESS_TOKEN on the Sellbird service. Without BROWSERLESS_URL nothing here runs, unless
SELLBIRD_RENDER_LOCAL=1 (then the Chromium inside this image is used; it is heavier on memory).
Read-only: it loads a page, scrolls it, presses "Load more" buttons, and hands back the HTML.
"""
from __future__ import annotations

import asyncio
import logging
import os
from urllib.parse import quote, urlparse, urlunparse

logger = logging.getLogger(__name__)

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36")
MAX_SCROLLS = 25
_SLOTS = asyncio.Semaphore(2)  # Browserless has a small session limit

_LOAD_MORE_JS = """() => {
  const re = /^\\s*(load|show|see|view)\\s+more\\b/i;
  for (const el of document.querySelectorAll('button, [role=button]')) {
    if (re.test(el.innerText || '') && el.offsetParent !== null) { el.click(); return true; }
  }
  return false;
}"""


def browserless_ws() -> str | None:
    """The websocket address of the Browserless service, from BROWSERLESS_URL / BROWSERLESS_TOKEN."""
    base = os.environ.get("BROWSERLESS_URL", "").strip().rstrip("/")
    if not base:
        return None
    if "://" not in base:
        base = "https://" + base
    parsed = urlparse(base)
    token = os.environ.get("BROWSERLESS_TOKEN", "").strip()
    return urlunparse(("wss" if parsed.scheme == "https" else "ws", parsed.netloc, parsed.path,
                       "", f"token={quote(token)}" if token else "", ""))


def enabled() -> bool:
    return bool(browserless_ws()) or os.environ.get("SELLBIRD_RENDER_LOCAL", "") == "1"


async def _render(url: str, scrolls: int) -> str:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = None
        ws = browserless_ws()
        if ws:
            try:
                browser = await pw.chromium.connect_over_cdp(ws, timeout=20_000)
            except Exception as exc:
                logger.warning("Browserless did not answer (%s)", type(exc).__name__)
        if browser is None:
            if os.environ.get("SELLBIRD_RENDER_LOCAL", "") != "1":
                raise RuntimeError("Browserless is not reachable and local rendering is off")
            browser = await pw.chromium.launch(args=["--no-sandbox"])
        try:
            context = await browser.new_context(user_agent=UA)
            page = await context.new_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            try:
                await page.wait_for_load_state("networkidle", timeout=10_000)
            except Exception:
                pass
            seen = None
            quiet = 0
            for _ in range(max(0, scrolls)):
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                try:
                    await page.evaluate(_LOAD_MORE_JS)
                except Exception:
                    pass
                await page.wait_for_timeout(900)
                state = tuple(await page.evaluate(
                    "[document.body.scrollHeight, document.querySelectorAll('a').length]"))
                quiet = quiet + 1 if state == seen else 0
                seen = state
                if quiet >= 2:  # nothing new after two more scrolls
                    break
            return await page.content()
        finally:
            await browser.close()


async def render_html(url: str, scrolls: int = MAX_SCROLLS, timeout: float = 90.0) -> str:
    """The page's HTML after its JavaScript has run and the list has been scrolled to the end."""
    if not enabled():
        raise RuntimeError("No browser is set up (BROWSERLESS_URL)")
    async with _SLOTS:
        return await asyncio.wait_for(_render(url, scrolls), timeout=timeout)


async def inspect(url: str, render: bool = True, limit: int = 200) -> dict:
    """What one page links to. Plain HTML first; the browser when asked, or when the plain page is bare."""
    import httpx

    from sellbird.collectors.pages_source import UA as plain_ua, _links, _private_host, _profile_urls, _text

    url = (url or "").strip()
    if "://" not in url:
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("That isn't a web address.")
    if _private_host(parsed.hostname):
        raise ValueError("That isn't a public website.")

    html, how = "", "plain"
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            r = await client.get(url, headers={"User-Agent": plain_ua})
            if r.status_code < 400 and not _private_host(r.url.host or ""):
                html = r.text
    except Exception:
        html = ""
    ext, internal, soup = _links(html, url) if html else ([], [], None)
    if render and enabled() and len(ext) < 3 and len(internal) < 10:
        html, how = await render_html(url), "browser"
        ext, internal, soup = _links(html, url)
    if not html:
        raise RuntimeError("The page could not be read" + ("" if enabled() else " (no browser is set up)"))

    seen, external = set(), []
    for link, text in ext:
        key = link.split("#")[0]
        if key not in seen and not _private_host(urlparse(link).hostname or ""):
            seen.add(key)
            external.append({"url": link, "text": text[:80]})
    return {
        "url": url,
        "read_with": how,
        "title": _text(soup.find("title")) if soup is not None else "",
        "external_links": external[:limit],
        "external_total": len(external),
        "profile_links": [{"url": u, "text": t[:80]} for u, t in _profile_urls(internal, url)][:50],
        "text_sample": (_text(soup.body) if soup is not None and soup.body else "")[:1500],
    }
