"""Engine options you can change in the dashboard (Set up, Sending and keys, Engine options).

Each option is stored in the settings table as ``opt_<name>``. The value saved in the
dashboard wins. Otherwise a Railway/env variable is used, otherwise the default. The engine
reloads them at the start of every cycle, so a change applies from the next cycle with no
restart or redeploy.
"""
from __future__ import annotations

import os
import re

OPTIONS: dict[str, dict] = {
    "learn_from_edits": {
        "type": "bool", "default": True, "env": "SELLBIRD_LEARN_FROM_EDITS",
        "label": "Learn from your edits and rejections",
        "help": "Sellbird turns your Outbox edits and rejections into short lessons (listed under What Sellbird has learned) and the Writer follows the confirmed ones.",
    },
    "lesson_confirmations": {
        "type": "int", "default": 2, "min": 0, "max": 10, "env": "SELLBIRD_LESSON_CONFIRMATIONS",
        "label": "Edits needed before a lesson applies",
        "help": "A lesson learned from your edits starts applying once this many separate edits or rejections show it. 0 = never on its own: approve each lesson yourself.",
    },
    "skip_general_inbox": {
        "type": "bool", "default": False, "env": "SELLBIRD_SKIP_GENERAL_INBOX",
        "label": "Skip general inboxes",
        "help": "Never fall back to addresses like info@, hello@ or office@ when a company's site names nobody. Named people only.",
    },
    "people_search": {
        "type": "bool", "default": True, "env": "SELLBIRD_PEOPLE_SEARCH",
        "label": "Search the web for people by title",
        "help": "When a company's own site names nobody who fits, look up the titles below with a web search (uses your Serper key).",
    },
    "people_search_per_cycle": {
        "type": "int", "default": 15, "min": 0, "max": 100, "env": "SELLBIRD_PEOPLE_SEARCH_PER_CYCLE",
        "label": "Web searches for people per cycle",
        "help": "The most people searches Scout makes in one cycle.",
    },
    "people_search_titles": {
        "type": "text", "default": "",
        "env": "SELLBIRD_PEOPLE_SEARCH_TITLES",
        "label": "Titles to search for",
        "help": "Leave blank to use the job titles in Who you sell to. Or list your own, comma-separated (for example: owner, head of marketing, brand manager). Anyone found with one of these titles is considered.",
    },
    "marketing_email": {
        "type": "bool", "default": True, "env": "SELLBIRD_MARKETING_EMAIL",
        "label": "Marketing channels: look for email tools",
        "help": "Marketing channels signal: Klaviyo, Mailchimp and similar tools, and newsletter signups. Applies as companies are profiled (about every 90 days).",
    },
    "marketing_social": {
        "type": "bool", "default": True, "env": "SELLBIRD_MARKETING_SOCIAL",
        "label": "Marketing channels: look for social links",
        "help": "Marketing channels signal: which social profiles the site links to (Instagram, Facebook, TikTok...). Says they have them, not that they post.",
    },
    "marketing_paid": {
        "type": "bool", "default": True, "env": "SELLBIRD_MARKETING_PAID",
        "label": "Marketing channels: look for ad pixels and partner programs",
        "help": "Marketing channels signal: TikTok, Pinterest, LinkedIn, Snapchat and Reddit pixels, and affiliate, referral or loyalty tools.",
    },
    "events_default_lead_days": {
        "type": "int", "default": 0, "min": 0, "max": 180, "env": "SELLBIRD_EVENTS_LEAD_DAYS",
        "label": "Default lead time (days)",
        "help": "For events whose row gives no lead time. 0 lets the agent decide for each event.",
    },
    "events_agent_targeting": {
        "type": "bool", "default": True, "env": "SELLBIRD_EVENTS_AGENT_TARGETING",
        "label": "Let the agent pick who fits when a row has no keywords",
        "help": "Off: events without industries or keywords in the sheet are skipped.",
    },
    "events_max_companies": {
        "type": "int", "default": 25, "min": 1, "max": 500, "env": "SELLBIRD_EVENTS_MAX_COMPANIES",
        "label": "Most companies per event campaign",
        "help": "Sends still share the daily sending cap with every other campaign.",
    },
    "events_email_angle": {
        "type": "bool", "default": True, "env": "SELLBIRD_EVENTS_EMAIL_ANGLE",
        "label": "Tie the first email to the event",
        "help": "The Writer uses the event and its angle. Off: event campaigns get ordinary first emails.",
    },
    "events_directory_ideas": {
        "type": "bool", "default": True, "env": "SELLBIRD_EVENTS_DIRECTORY_IDEAS",
        "label": "Suggest directory pages when nobody fits",
        "help": "A web search for member lists and directories; you choose which to save to Find businesses.",
    },
    "research_required": {
        "type": "bool", "default": True, "env": "SELLBIRD_RESEARCH_REQUIRED",
        "label": "Only write to researched companies",
        "help": "Sellbird finds each company's best product and a page of yours it suits before writing. No fit, no email. Off: the Writer goes back to ordinary first emails.",
    },
    "research_require_hook": {
        "type": "bool", "default": False, "env": "SELLBIRD_RESEARCH_REQUIRE_HOOK",
        "label": "Needs a timely reason",
        "help": "The empty spot on a recipe they suit is reason enough to write. On: also skip a company unless there is recent news about them, a recipe getting more interest, or an upcoming event campaign they fit.",
    },
    "research_per_day": {
        "type": "int", "default": 40, "min": 0, "max": 500, "env": "SELLBIRD_RESEARCH_PER_DAY",
        "label": "Companies to research per day",
        "help": "Each takes about two Claude calls, plus one or two to write the emails. Raise Claude calls per day (Engine options) along with it.",
    },
    "research_require_mockup": {
        "type": "bool", "default": True, "env": "SELLBIRD_RESEARCH_REQUIRE_MOCKUP",
        "label": "No mockup, no email",
        "help": "Only write to a company once there is a picture of their product on your page.",
    },
    "research_min_views": {
        "type": "int", "default": 100, "min": 0, "max": 100000, "env": "SELLBIRD_RESEARCH_MIN_VIEWS",
        "label": "Least visits a page needs (last 28 days)",
        "help": "Quieter pages are never offered to a brand. 0 allows any page.",
    },
    "research_site_reach": {
        "type": "int", "default": 0, "min": 0, "max": 1000000000, "env": "SELLBIRD_RESEARCH_SITE_REACH",
        "label": "Views your recipes get each month",
        "help": "Opens each first email: \"Our recipes got over 50,000 views last month\". Only used while your site doesn't send its own number (Data sources, Your site). 0 leaves it out.",
    },
    "research_greeting": {
        "type": "text", "default": "Ciao", "env": "SELLBIRD_RESEARCH_GREETING",
        "label": "Greeting",
        "help": "Comes before their first name in every researched email.",
    },
    "research_sign_off": {
        "type": "text", "default": "All the best", "env": "SELLBIRD_RESEARCH_SIGN_OFF",
        "label": "Sign-off",
        "help": "Goes above your name.",
    },
    "research_site_line": {
        "type": "text", "default": "", "env": "SELLBIRD_RESEARCH_SITE_LINE",
        "label": "Why people come to your site",
        "help": "One short sentence. Each email says what it means for that brand's product. Blank: taken from your product description.",
    },
    "mockup_share": {
        "type": "int", "default": 100, "min": 0, "max": 100, "env": "SELLBIRD_MOCKUP_SHARE",
        "label": "First emails that show the mockup (%)",
        "help": "The rest offer to send it, so you can compare replies. 0 makes no mockups. Pictures in the email need Resend.",
    },
    "research_source_url": {
        "type": "text", "default": "", "env": "SELLBIRD_SOURCE_MCP_URL",
        "label": "Your site's MCP address",
        "help": "The https address of the MCP server that knows your pages, their demand and your past clients.",
    },
    "quiet_hours_work": {
        "type": "bool", "default": True, "env": "SELLBIRD_QUIET_HOURS_WORK",
        "label": "Keep finding people during quiet hours",
        "help": "Quiet hours stop only sending and replies. Finding people, profiling and drafting go on.",
    },
    "usage_cap": {
        "type": "bool", "default": False, "env": "SELLBIRD_USAGE_CAP",
        "label": "Limit how much Claude Sellbird uses",
        "help": "Off: Sellbird keeps working until your Claude plan itself runs out, which it shares with you. On: it stops writing at the two limits below.",
    },
    "board_offers": {
        "type": "text", "env": "SELLBIRD_BOARD_OFFERS",
        "default": "Newsletter, Header banner, Home page feature, Meals page feature, Drink page feature, Ingredient line, Drink pairing, Kitchen essentials, Storage essentials, Sponsored article, Social reel",
        "label": "Always-on offers",
        "help": "The offers under Products on Today, comma-separated. Someone no confirmed event suits gets the one that fits their product.",
    },
    "board_campaigns": {
        "type": "text", "default": "", "env": "SELLBIRD_BOARD_CAMPAIGNS",
        "label": "Your campaigns",
        "help": "Campaigns of your own to show under Products on Today, comma-separated. Drag people onto one to draft for them.",
    },
    "usage_max_percent": {
        "type": "int", "default": 80, "min": 1, "max": 100, "env": "SELLBIRD_USAGE_MAX_PERCENT",
        "label": "Claude usage cap (% of your plan)",
        "help": "Writing and deciding pause above this. Reading websites keeps going, and the engine rechecks every cycle.",
    },
    "usage_daily_calls": {
        "type": "int", "default": 200, "min": 20, "max": 10000, "env": "SELLBIRD_USAGE_DAILY_CALLS",
        "label": "Claude calls per day",
        "help": "Sellbird's own daily count of Claude calls; the cap above is a percent of this. Raise it to keep working past 160 a day.",
    },
    "search_product_types": {
        "type": "text", "default": "", "env": "SELLBIRD_SEARCH_PRODUCT_TYPES",
        "label": "Product types to search for",
        "help": "Scout rotates through searches like \"best hot sauce\" for each one. Comma-separated. Blank: a built-in list of food, drink and kitchen products.",
    },
    "directory_reread_days": {
        "type": "int", "default": 7, "min": 0, "max": 90, "env": "SELLBIRD_DIRECTORY_REREAD_DAYS",
        "label": "Re-read directory pages every (days)",
        "help": "The engine reads your saved directory pages again for new businesses. 0 = only when you run Find businesses.",
    },
    "email_ping": {
        "type": "bool", "default": True, "env": "SELLBIRD_EMAIL_PING",
        "label": "Check addresses with the mail server",
        "help": "When no verifier key gives an answer, ask the company's mail server whether the address exists. Nothing is sent. Needs port 25 (Railway Pro).",
    },
    "reoon_formats_per_person": {
        "type": "int", "default": 3, "min": 0, "max": 5, "env": "SELLBIRD_REOON_FORMATS_PER_PERSON",
        "label": "Reoon credits for other email formats",
        "help": "When someone's address doesn't exist and their mail server won't talk to Sellbird, how many other formats to check with Reoon. Each uses one credit; it stops at the first that exists. 0 turns it off.",
    },
    "email_recheck_per_cycle": {
        "type": "int", "default": 15, "min": 0, "max": 100, "env": "SELLBIRD_EMAIL_RECHECK_PER_CYCLE",
        "label": "Unsettled addresses to check per cycle",
        "help": "How many guessed or invalid addresses to check each cycle. When one doesn't exist, Sellbird tries the other usual formats. Uses verifier credits first, if you have any. 0 turns it off.",
    },
    "pause_prospecting_on_backlog": {
        "type": "bool", "default": False, "env": "SELLBIRD_PAUSE_PROSPECTING_ON_BACKLOG",
        "label": "Pause finding people when no address verifies",
        "help": "Stop prospecting for about a day once 20+ new prospects in a day have no verified email.",
    },
}

_TRUE = ("1", "true", "yes", "on")
_FALSE = ("0", "false", "no", "off")
_saved: dict[str, str] = {}


def _parse(name: str, raw: str):
    spec = OPTIONS[name]
    if spec["type"] == "text":
        value = ", ".join(x for x in re.split(r"[,;\n]+", str(raw)) if x.strip() and x.strip())
        value = ", ".join(x.strip() for x in value.split(",") if x.strip())[:300]
        return value
    raw = str(raw).strip().lower()
    if spec["type"] == "bool":
        if raw in _TRUE:
            return True
        if raw in _FALSE:
            return False
        raise ValueError(f"{name} must be on or off")
    value = int(raw)
    return max(spec.get("min", value), min(spec.get("max", value), value))


def _resolve(name: str):
    spec = OPTIONS[name]
    for source, raw in (("dashboard", _saved.get(name, "")), ("env", os.environ.get(spec["env"], ""))):
        if str(raw).strip():
            try:
                return _parse(name, raw), source
            except (ValueError, TypeError):
                pass
    return spec["default"], "default"


def titles(icp_titles=None) -> list[str]:
    """Titles to search for: the ones set here, else the job titles in Who you sell to,
    else owner and founder."""
    own = [x.strip() for x in str(get("people_search_titles")).split(",") if x.strip()]
    if own:
        return own
    icp = [str(x).strip() for x in (icp_titles or []) if str(x).strip()]
    return icp or ["owner", "founder"]


def title_wanted(title: str, icp_titles=None) -> bool:
    """True when a person's title contains one of the titles to search for."""
    low = (title or "").lower()
    return any(re.search(r"(?<![a-z])" + re.escape(x.lower()) + r"(?![a-z])", low) for x in titles(icp_titles))


def get(name: str):
    """The current value of one option (dashboard, then env, then default)."""
    return _resolve(name)[0]


async def refresh(state) -> None:
    """Reload the dashboard's saved values. Never raises."""
    global _saved
    fresh = {}
    for name in OPTIONS:
        try:
            fresh[name] = await state.get_setting(f"opt_{name}", "")
        except Exception:
            return
    _saved = fresh


async def describe(state) -> list[dict]:
    await refresh(state)
    out = []
    for name, spec in OPTIONS.items():
        value, source = _resolve(name)
        item = {"name": name, "type": spec["type"], "label": spec["label"], "help": spec["help"],
                "value": value, "default": spec["default"], "source": source}
        if spec["type"] == "int":
            item.update(min=spec.get("min"), max=spec.get("max"))
        out.append(item)
    return out


async def save(state, values: dict) -> list[str]:
    """Save values from the dashboard. Returns the names changed; raises ValueError on bad input."""
    changed = []
    for name, raw in (values or {}).items():
        if name not in OPTIONS:
            raise ValueError(f"unknown option: {name}")
        if isinstance(raw, bool):
            raw = "on" if raw else "off"
        value = _parse(name, str(raw))
        stored = ("on" if value else "off") if OPTIONS[name]["type"] == "bool" else str(value)
        await state.set_setting(f"opt_{name}", stored)
        changed.append(name)
    await refresh(state)
    return changed
