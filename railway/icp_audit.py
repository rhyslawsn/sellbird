"""Check what Sellbird found against the ICP, and say why each miss is a miss.

Read-only. Used by the icp_audit MCP tool: it takes the company record (its ICP), the companies
and the people as the dashboard API returns them, and answers with a verdict per row.

Company: "likely" (the page says it sells food, drink or kitchen products), "not_icp" (it says
it is something else: a publisher, a journal, a bank, a software vendor, a university) or
"unknown" (nothing to judge from). Person: "in_icp" only when the company is likely and the
title fits an ICP title; "not_icp" when the company is not; "review" for everything between.
"""
from __future__ import annotations

import re

_STOP = {"and", "of", "the", "a", "an", "for", "in", "at", "manager", "head", "director", "lead", "senior",
         "vp", "chief", "officer"}

_SELLS = (
    "food", "foods", "beverage", "beverages", "drink", "drinks", "snack", "snacks", "sauce", "sauces", "spice",
    "spices", "seasoning", "kitchen", "cookware", "cooking", "recipe", "recipes", "grocery", "meal kit", "wine",
    "winery", "spirits", "distillery", "brewery", "coffee", "tea", "chocolate", "bakery", "pantry", "gourmet",
    "olive oil", "condiment", "condiments", "cutlery", "grill", "cured", "artisan", "pasta", "cheese", "organic",
    "bakeware", "appliance", "appliances",
)
_NOT_A_BRAND = (
    "journal", "journals", "peer-reviewed", "biomedical", "research", "university", "academic", "archive",
    "library", "government", "policy", "investment bank", "m&a", "advisory", "capital raising", "magazine",
    "publisher", "publishing", "news", "market report", "market research", "data infrastructure", "saas",
    "software", "consulting",
)
_NOT_ICP_DOMAIN_ENDS = (".edu", ".gov", ".ac.uk", "nih.gov")


def _hits(text: str, words: tuple[str, ...]) -> list[str]:
    found = []
    for w in words:
        if re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", text):
            found.append(w)
    return found


def _tokens(s: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(t) > 2}


def _title_keywords(icp_titles: list[str]) -> list[str]:
    words: list[str] = []
    for t in icp_titles or []:
        for w in re.findall(r"[a-z]+", str(t).lower()):
            if w not in _STOP and w not in words:
                words.append(w)
    return words


def _title_fits(title: str, keywords: list[str]) -> bool:
    low = (title or "").lower()
    return any(re.search(r"(?<![a-z])" + re.escape(k) + r"(?![a-z])", low) for k in keywords)


def _title_org(title: str) -> str:
    m = re.search(r"\s(?:\||@|at)\s+(.+)$", title or "", re.I)
    return m.group(1).strip() if m else ""


def _example_domains(items) -> set[str]:
    out = set()
    for item in items or []:
        m = re.search(r"([a-z0-9-]+(?:\.[a-z0-9-]+)+)", str(item).lower())
        if m:
            out.add(m.group(1).removeprefix("www."))
    return out


def hard_rules(row: dict, icp: dict | None = None) -> tuple[str, list[str]] | None:
    """The verdicts that need no judgement: your example lists, your disqualifiers, and
    academic or government sites. None when none of them applies."""
    icp = icp or {}
    text = " ".join(str(row.get(k) or "") for k in ("name", "description")).lower()
    domain = str(row.get("domain") or "").lower().removeprefix("www.")
    if domain in _example_domains(icp.get("bad_examples")):
        return "not_icp", ["it is on your list of bad fits"]
    if domain in _example_domains(icp.get("good_examples")):
        return "likely", ["it is on your list of best customers"]
    if domain.endswith(_NOT_ICP_DOMAIN_ENDS):
        return "not_icp", [f"{domain} is an academic or government site"]
    own_out = _hits(text, tuple(str(x).lower() for x in icp.get("disqualifiers") or []))
    if own_out:
        return "not_icp", ["the site matches your disqualifiers: " + ", ".join(own_out[:3])]
    return None


def judge_company(row: dict, icp: dict | None = None) -> tuple[str, list[str]]:
    icp = icp or {}
    text = " ".join(str(row.get(k) or "") for k in ("name", "description")).lower()
    hard = hard_rules(row, icp)
    if hard:
        return hard
    if not str(row.get("description") or "").strip():
        return "unknown", ["no description was read from the site"]
    # Your own fit evidence replaces the built-in vocabulary (which is food/drink/kitchen).
    configured = tuple(str(x).lower() for x in icp.get("fit_evidence") or [])
    vocab = configured or _SELLS
    sells = _hits(text, vocab)
    # Once you've set fit evidence, only your own disqualifiers rule a company out.
    other = [] if configured else _hits(text, _NOT_A_BRAND)
    what = "your fit evidence" if configured else "food, drink or kitchen products"
    if configured and sells and not other:
        return "likely", ["the site shows your fit evidence: " + ", ".join(sells[:3])]
    if len(other) >= 2 or (other and len(sells) < 2):
        return "not_icp", ["the site reads as " + ", ".join(other[:3]) + f", not a match for {what}"]
    if sells:
        return "likely", ["the site mentions " + ", ".join(sells[:3])]
    return "not_icp", [f"nothing on the site matches {what}"]


def audit(company: dict, companies: list[dict], people: list[dict]) -> dict:
    icp = (company or {}).get("icp") or {}
    keywords = _title_keywords(icp.get("titles") or [])
    by_id = {c.get("id"): c for c in companies}
    c_out, verdicts = [], {}
    for c in companies:
        v, why = judge_company(c, icp)
        verdicts[c.get("id")] = v
        c_out.append({"id": c.get("id"), "name": c.get("name"), "domain": c.get("domain"),
                      "verdict": v, "why": why})
    p_out = []
    for p in people:
        cid = p.get("company_id")
        comp = by_id.get(cid) or {}
        cv = verdicts.get(cid, "unknown")
        why = []
        title = str(p.get("title") or "")
        excluded = _title_fits(title, _title_keywords(icp.get("exclude_titles") or []))
        fits = _title_fits(title, keywords) and not excluded
        if excluded:
            why.append("the title is on your never-add list")
        why.append("title fits the ICP" if fits else f"title \"{title}\" is not one of the ICP titles")
        org = _title_org(title)
        cname = str(comp.get("name") or "") + " " + str(comp.get("domain") or "")
        mismatch = bool(org) and not (_tokens(org) & _tokens(cname))
        if mismatch:
            why.append(f"the title names a different organisation ({org}), so the email domain is probably wrong")
        email = str(p.get("email") or "")
        dom = email.split("@")[-1].lower() if "@" in email else ""
        cdom = str(comp.get("domain") or "").lower().removeprefix("www.")
        if dom and cdom and dom.removeprefix("www.") != cdom:
            why.append(f"the email is not on the company's domain ({cdom})")
        if not p.get("email_verified"):
            why.append("the email is not verified")
        if cv == "not_icp":
            verdict = "not_icp"
            why.insert(0, f"the company ({comp.get('name')}) is not a target")
        elif cv == "likely" and fits and not mismatch:
            verdict = "in_icp"
        else:
            verdict = "review"
        p_out.append({"id": p.get("id"), "name": f"{p.get('first_name', '')} {p.get('last_name', '')}".strip(),
                      "title": title, "email": email, "company": comp.get("name"), "company_id": cid,
                      "status": p.get("status"), "verdict": verdict, "why": why})
    def count(rows, key):
        return {k: sum(1 for r in rows if r["verdict"] == k) for k in key}
    return {
        "icp": icp,
        "summary": {"companies": count(c_out, ("likely", "unknown", "not_icp")),
                    "people": count(p_out, ("in_icp", "review", "not_icp"))},
        "companies": c_out,
        "people": p_out,
        "next": "Use prospect_skip for not_icp people nobody has contacted, and company_remove for "
                "not_icp companies with no outreach history. Judge the 'review' rows by hand.",
    }
