"""Scout's company search: rotating searches, "best {product}" lists, and directory re-reads.

Upstream Sellbird built the same three searches from the ICP every cycle, so once their results
were on file it found nothing new. Here each cycle takes the next searches from a long list
(product types x search shapes x countries) and remembers where it got to. A "best ..." result is
usually an article, so the brands it links to are taken rather than the publisher. Saved directory
pages are re-read on a schedule. The fit check still runs before anyone is looked up.
"""
from __future__ import annotations

import base64
import logging
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from sellbird import engine_options
from sellbird.collectors.discover import is_junk, normalize_domain

logger = logging.getLogger(__name__)

CURSOR_KEY = "company_search_cursor"
REREAD_KEY = "directory_reread_at"
MAX_COMPANIES = 10
MAX_PER_QUERY = 4
MAX_ARTICLES = 3
MIN_LIST_LINKS = 3

PRODUCT_TYPES = (
    "hot sauce", "olive oil", "cider", "wine", "craft gin", "whiskey", "tequila", "vodka", "rum",
    "liqueur", "cocktail mixer", "sparkling water", "spice blends", "finishing salt", "vinegar",
    "pasta sauce", "dried pasta", "tinned fish", "cheese", "hot honey", "maple syrup", "chili crisp",
    "broth", "flour", "chocolate", "coffee", "cast iron cookware", "chef knives", "cutting boards",
    "bakeware", "pizza ovens", "meal kits",
)
SHAPES = (
    "best {type}",
    "best {type} brands {country}",
    "best small batch {type} {country}",
    "{type} company {country}",
)
# Shops, marketplaces, affiliate redirects and widgets that list articles link to.
NOT_BRANDS = (
    "amzn.to", "amazon.ca", "amazon.co.uk", "walmart.com", "target.com", "costco.com", "instacart.com",
    "wholefoodsmarket.com", "kroger.com", "williams-sonoma.com", "surlatable.com", "crateandbarrel.com",
    "bestbuy.com", "homedepot.com", "wayfair.com", "nordstrom.com", "macys.com", "drizly.com",
    "totalwine.com", "reservebar.com", "wine.com", "goldbelly.com", "uncommongoods.com",
    "skimresources.com", "skimlinks.com", "trx-hub.com", "addtoany.com", "bufferapp.com", "mediavine.com", "shareasale.com", "linksynergy.com", "anrdoezrs.net",
    "jdoqocy.com", "tkqlhce.com", "dpbolvw.net", "kqzyfj.com", "awin1.com", "sjv.io", "pxf.io",
    "prf.hn", "howl.me", "shop-links.co", "go-link.co", "doubleclick.net", "googletagmanager.com",
    "gstatic.com", "gravatar.com", "apple.co", "apps.apple.com", "threads.net", "flipboard.com",
    "whatsapp.com", "t.me",
)


def product_types() -> list[str]:
    own = [x.strip() for x in str(engine_options.get("search_product_types")).split(",") if x.strip()]
    return own or list(PRODUCT_TYPES)


def queries(countries) -> list[str]:
    """Every search, in the order they are tried."""
    places = [c.strip() for c in (countries or []) if c.strip()] or [""]
    out: list[str] = []
    for shape in SHAPES:
        for place in places if "{country}" in shape else [""]:
            for kind in product_types():
                out.append(" ".join(shape.format(type=kind, country=place).split()))
    return list(dict.fromkeys(out))


def _not_a_brand(host: str) -> bool:
    return any(host == n or host.endswith("." + n) for n in NOT_BRANDS)


def list_links(html: str, url: str) -> list[str]:
    """Outside businesses an article links to, taken from its body when the page marks one."""
    from sellbird.collectors.pages_source import _links

    soup = BeautifulSoup(html, "html.parser")
    body = soup.find("article") or soup.find("main") or soup
    external, _, _ = _links(str(body), url)
    hosts: list[str] = []
    for link, text in external:
        host = normalize_domain(link)
        if host and host not in hosts and not _not_a_brand(host) and not is_junk(host, text):
            hosts.append(host)
    return hosts


def unwrap(url: str) -> str:
    """The page behind a Bing result link (bing.com/ck/a?...&u=a1<base64 address>)."""
    parsed = urlparse(url)
    if not (parsed.hostname or "").endswith("bing.com") or not parsed.path.startswith("/ck/"):
        return url
    packed = parse_qs(parsed.query).get("u", [""])[0][2:]
    try:
        real = base64.urlsafe_b64decode(packed + "=" * (-len(packed) % 4)).decode()
    except (ValueError, UnicodeDecodeError):
        return url
    return real if real.startswith("http") else url


async def find(scout) -> list[dict]:
    """The next few searches' new companies."""
    every = queries(scout.config.icp.geography)
    if not every:
        return []
    try:
        cursor = int(await scout.state.get_setting(CURSOR_KEY) or 0)
    except ValueError:
        cursor = 0

    rejected: set[str] = set()
    if hasattr(scout, "_fit_cache"):
        cache = await scout._fit_cache()
        rejected = {d for d, v in cache.get("domains", {}).items() if not v.get("ok")}

    companies: list[dict] = []

    async def take(domain: str, source: str, url: str) -> bool:
        if domain in rejected or _not_a_brand(domain) or not scout._is_candidate_domain(domain):
            return False
        scout._seen_domains.add(domain)
        if await scout.state.company_exists(domain):
            return False
        info = await scout._scrape_company_info(domain)
        info.update(domain=domain, source=source, source_url=url)
        info["name"] = info.get("name") or scout._domain_to_name(domain)
        companies.append(info)
        return True

    used = 0
    for step in range(len(every)):
        if len(companies) >= MAX_COMPANIES or scout._queries_this_cycle >= scout.max_queries:
            break
        query = every[(cursor + step) % len(every)]
        results = [(unwrap(u), snippet) for u, snippet in await scout._web_search(query)]
        used += 1
        added = articles = 0
        for url, _snippet in results:
            if added >= MAX_PER_QUERY or len(companies) >= MAX_COMPANIES:
                break
            brands: list[str] = []
            if query.startswith("best ") and articles < MAX_ARTICLES:
                articles += 1
                resp = await scout._fetch(url, retries=1)
                if resp is not None:
                    brands = list_links(resp.text, url)
            if len(brands) >= MIN_LIST_LINKS:
                for domain in brands:
                    if added >= MAX_PER_QUERY or len(companies) >= MAX_COMPANIES:
                        break
                    added += await take(domain, "web_list", url)
            elif not query.startswith("best ") or urlparse(url).path in ("", "/"):
                # An article under "best ..." with no list to read is the publisher, not a brand.
                added += await take(scout._extract_domain(url), "web_search", url)
        hosts = Counter(scout._extract_domain(u) for u, _ in results)
        logger.info(f"Scout: searched '{query}': {len(results)} results from "
                    f"{', '.join(h for h, _ in hosts.most_common(6)) or 'nowhere'}; {added} new companies.")

    await scout.state.set_setting(CURSOR_KEY, str((cursor + used) % len(every)))
    return companies


async def reread_directories(scout) -> int:
    """Re-read the saved directory pages when they're due. Adds companies, not people (returns 0)."""
    days = int(engine_options.get("directory_reread_days"))
    if days <= 0:
        return 0
    now = datetime.now(timezone.utc)
    try:
        last = datetime.fromisoformat(await scout.state.get_setting(REREAD_KEY) or "")
    except ValueError:
        last = None
    if last and now - last < timedelta(days=days):
        return 0

    from sellbird.collectors.discover import run_discovery
    from sellbird.collectors.pages_source import saved_queries

    pages = saved_queries(Path(scout.state.db_path).parent)
    if not pages or await scout.state.get_setting("discovery_paused"):
        return 0
    # Stamped first, so a failing page can't make every cycle read them all again.
    await scout.state.set_setting(REREAD_KEY, now.isoformat())
    logger.info(f"Scout: re-reading {len(pages)} directory pages...")
    report = await run_discovery(scout.state, scout.config, "pages", queries=pages)
    logger.info(f"Scout: directory pages gave {report.new_companies} new companies.")
    return 0
