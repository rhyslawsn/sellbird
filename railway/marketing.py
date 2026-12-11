"""MARKETING_CHANNELS: what marketing a business shows on its own homepage.

Read from the homepage HTML the profile stage already holds, so it costs nothing extra.
What it can and can't say:
  * Email: an email-marketing tool's script or form is on the page, or a newsletter signup.
  * Social links: which social profiles the site links to. This says they have them, not that
    they post.
  * Paid and partners: ad pixels beyond Google and Meta (those have their own signals), and
    affiliate, referral or loyalty tools.
A channel that isn't found is not claimed as absent. The three groups are switched on and off
under Engine options; the signal itself is confirmed in the Signals tab.
"""
from __future__ import annotations

import asyncio
import logging
import random
import re

logger = logging.getLogger("sellbird.marketing")

SIGNAL = "MARKETING_CHANNELS"

EMAIL_TOOLS = {
    "Klaviyo": (r"klaviyo\.com",),
    "Mailchimp": (r"chimpstatic\.com", r"list-manage\.com", r"mailchimp\.com"),
    "Constant Contact": (r"constantcontact\.com", r"ctctcdn\.com"),
    "Omnisend": (r"omnisend\.com", r"omnisnippet"),
    "Flodesk": (r"flodesk\.com",),
    "Kit (ConvertKit)": (r"convertkit\.com", r"ck\.page"),
    "Beehiiv": (r"beehiiv\.com",),
    "Substack": (r"substack\.com",),
    "Drip": (r"getdrip\.com",),
    "Brevo": (r"sibforms\.com", r"brevo\.com", r"sendinblue\.com"),
    "ActiveCampaign": (r"activehosted\.com", r"activecampaign\.com"),
    "MailerLite": (r"mailerlite\.com",),
}

PAID_TOOLS = {
    "TikTok pixel": (r"analytics\.tiktok\.com", r"ttq\.load"),
    "Pinterest tag": (r"s\.pinimg\.com/ct/core\.js", r"pintrk\s*\("),
    "LinkedIn Insight tag": (r"snap\.licdn\.com", r"_linkedin_partner_id"),
    "Snapchat pixel": (r"sc-static\.net/scevent",),
    "Reddit pixel": (r"redditstatic\.com/ads",),
    "Affiliate program": (r"shareasale\.com", r"impactradius", r"impact\.com", r"refersion\.com",
                          r"uppromote", r"rakutenadvertising"),
    "Referral or loyalty program": (r"referralcandy\.com", r"smile\.io", r"loyaltylion\.com", r"yotpo\.com"),
}

SOCIAL_HOSTS = (
    ("Instagram", r"instagram\.com"),
    ("Facebook", r"facebook\.com"),
    ("TikTok", r"tiktok\.com/@"),
    ("YouTube", r"youtube\.com/(?:@|c/|channel/|user/)"),
    ("Pinterest", r"pinterest\.[a-z.]+/[^/?#\"']+"),
    ("X", r"(?:twitter|x)\.com"),
    ("LinkedIn", r"linkedin\.com/company"),
    ("Threads", r"threads\.(?:net|com)/@"),
)
# Links that are share buttons, posts or widgets rather than the business's own profile.
_NOT_PROFILE = re.compile(
    r"/(?:sharer|share|intent|dialog|plugins|tr\b|p/|reel/|reels/|posts/|photo|watch|embed|hashtag|explore/)"
    r"|[?&](?:u|url|text)=", re.I)
_GENERIC_SEGMENT = {"", "home", "login", "help", "about", "policies", "privacy", "share", "sharer",
                    "intent", "tr", "pages", "groups", "events", "hashtag"}
_HREF = re.compile(r"""href\s*=\s*["']([^"']+)["']""", re.I)
_EMAIL_INPUT = re.compile(r"""<input[^>]+type\s*=\s*["']?email""", re.I)
_SIGNUP_WORDS = re.compile(
    r"newsletter|subscribe|mailing\s+list|email\s+list|join\s+(?:our|the)\s+(?:list|club|newsletter)|"
    r"sign\s*up\s+(?:for|to)", re.I)


def _any(html: str, patterns) -> bool:
    return any(re.search(p, html, re.I) for p in patterns)


def _social(html: str) -> list[str]:
    found = []
    for href in _HREF.findall(html):
        if _NOT_PROFILE.search(href):
            continue
        for name, pattern in SOCIAL_HOSTS:
            m = re.search(pattern, href, re.I)
            if not m or name in found:
                continue
            path = re.sub(r"^https?:/*(?:www\.)?[^/]+/?", "", href.split("?")[0].split("#")[0]).strip("/")
            first = path.split("/")[0].lstrip("@").lower() if path else ""
            if name in ("Pinterest",) and not first:
                continue
            if first in _GENERIC_SEGMENT:
                continue
            found.append(name)
    order = [n for n, _ in SOCIAL_HOSTS]
    return sorted(found, key=order.index)


def detect(html: str) -> str:
    """One line describing the marketing found on this homepage, or "" if none. Reads the
    group switches from Engine options."""
    from sellbird import engine_options as eo
    parts = []
    if eo.get("marketing_email"):
        tools = [name for name, pats in EMAIL_TOOLS.items() if _any(html, pats)]
        if _EMAIL_INPUT.search(html) and _SIGNUP_WORDS.search(html):
            tools.append("newsletter signup")
        if tools:
            parts.append("Email: " + ", ".join(tools))
    if eo.get("marketing_social"):
        social = _social(html)
        if social:
            parts.append("Social links: " + ", ".join(social))
    if eo.get("marketing_paid"):
        paid = [name for name, pats in PAID_TOOLS.items() if _any(html, pats)]
        if paid:
            parts.append("Paid and partners: " + ", ".join(paid))
    return "; ".join(parts)


# --- which companies have been read for this signal ------------------------------------

async def _ensure(db) -> None:
    await db.execute("CREATE TABLE IF NOT EXISTS marketing_checked ("
                     "company_id TEXT PRIMARY KEY, checked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)")


async def mark_checked(state, company_id: str) -> None:
    try:
        async with state._connect() as db:
            await _ensure(db)
            await db.execute("INSERT OR REPLACE INTO marketing_checked (company_id) VALUES (?)", (company_id,))
            await db.commit()
    except Exception as e:
        logger.debug(f"marketing: could not mark {company_id}: {e}")


async def backfill(state, limit: int = 40) -> int:
    """Read the homepage of companies profiled before this signal existed. Runs only once the
    signal is confirmed, a few dozen a cycle, and never reads a company twice."""
    try:
        confirmed = await state.confirmed_signal_codes()
        if SIGNAL not in confirmed:
            return 0
        async with state._connect() as db:
            await _ensure(db)
            await db.commit()
            async with db.execute(
                "SELECT c.id, c.domain FROM companies c WHERE c.domain != '' AND c.id NOT IN "
                "(SELECT company_id FROM marketing_checked) ORDER BY c.created_at LIMIT ?", (limit,)) as cur:
                todo = [(r[0], r[1]) for r in await cur.fetchall()]
        if not todo:
            return 0
        from sellbird.collectors.profile import ProfileCollector
        rows = []
        async with ProfileCollector(state, confirmed) as collector:
            for company_id, domain in todo:
                try:
                    site, home = await collector._resolve_site(domain)
                except Exception as e:
                    logger.debug(f"marketing: {domain} unreadable: {type(e).__name__}")
                    site, home = "", ""
                await mark_checked(state, company_id)
                text = detect(home) if home else ""
                if text:
                    rows.append({"signal_code": SIGNAL, "company_id": company_id, "collector": "profile",
                                 "value_num": None, "value_text": text, "confidence": 0.9,
                                 "evidence_url": site})
                await asyncio.sleep(random.uniform(0.4, 1.0))
        added = await state.add_observations(rows) if rows else 0
        logger.info(f"marketing: read {len(todo)} companies, {added} with marketing channels")
        return added
    except Exception as e:
        logger.warning(f"marketing: backfill pass failed: {type(e).__name__}: {e}")
        return 0
