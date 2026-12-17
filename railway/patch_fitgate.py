"""Build-time patch: a fit check before anyone at a company is looked up, and MCP tools to set
"What a good lead looks like".

Fit check (Scout):
  Before a discovered company is added, and before Sellbird looks for people at any company,
  it decides whether the company could be a customer:
    1. hard rules: your bad / good examples, your disqualifiers, academic or government sites;
    2. otherwise Claude reads the company's homepage against what you sell, who buys it and
       what a good lead looks like, and answers yes / no / unsure.
  "no" is skipped (a discovered company is not even added). "yes" and "unsure" go ahead.
  If Claude can't be reached, the company goes ahead and is checked again next time.
  Verdicts are cached per domain until anything they depend on changes.
  icp.fit_check: false turns it off.
  Scout also re-reads the ICP at the start of every cycle, so edits apply without a restart.

MCP tools:
  lead_profile_set   fill in the "What a good lead looks like" card (replace or add to lists)
  fit_rejections     the companies the fit check turned away, and why

Run after patch_buckets.py:  python patch_fitgate.py /app
"""
import sys
from pathlib import Path

root = Path(sys.argv[1])


def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:60]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


LEAD_LISTS = ("good_examples", "bad_examples", "fit_evidence", "disqualifiers", "exclude_titles",
              "user_titles", "budget_titles", "sources")

# 1. Config: the off switch, editable (bool) too.
sub("sellbird/config.py",
    '    good_lead: str = "meeting"  # reply | meeting | deal\n',
    '    good_lead: str = "meeting"  # reply | meeting | deal\n'
    "    # Check each company is a plausible customer before looking for people there.\n"
    "    fit_check: bool = True\n")
sub("sellbird/offer.py",
    '            "good_lead": str},\n',
    '            "good_lead": str, "fit_check": bool},\n')
sub("sellbird/offer.py",
    "    if kind is float:",
    "    if kind is bool:\n"
    "        if isinstance(value, bool):\n"
    "            return value\n"
    "        return str(value).strip().lower() in (\"1\", \"true\", \"yes\", \"on\")\n"
    "    if kind is float:")

# 2. Scout: re-read the ICP each cycle.
sub("sellbird/agents/scout.py",
    'logger.info("Scout: Starting prospecting cycle...")',
    'logger.info("Scout: Starting prospecting cycle...")\n'
    "        try:\n"
    "            from sellbird.config import load_config as _load_config\n"
    "            self.config.icp = _load_config().icp\n"
    "        except Exception as e:\n"
    '            logger.debug(f"Scout: kept the start-up ICP ({e}).")')

# 3. Scout: the check itself.
FIT = '''    FIT_CACHE_KEY = "fit_checked"
    FIT_REJECTED_KEY = "fit_rejected"

    def _fit_icp(self) -> dict:
        icp = self.config.icp
        return {k: list(getattr(icp, k, None) or []) for k in
                ("good_examples", "bad_examples", "disqualifiers", "fit_evidence")}

    def _fit_fingerprint(self) -> str:
        import hashlib
        icp = self.config.icp
        basis = {**self._fit_icp(), "industries": list(icp.industries or []),
                 "size": icp.company_size, "geo": list(icp.geography or []),
                 "product": self.config.product.description}
        return hashlib.sha1(json.dumps(basis, sort_keys=True).encode()).hexdigest()[:16]

    async def _fit_cache(self) -> dict:
        try:
            cache = json.loads(await self.state.get_setting(self.FIT_CACHE_KEY) or "{}")
            if not isinstance(cache, dict):
                cache = {}
        except Exception:
            cache = {}
        if cache.get("key") != self._fit_fingerprint():
            cache = {"key": self._fit_fingerprint(), "domains": {}}
        return cache

    async def _fit_remember(self, cache: dict, domain: str, name: str, ok: bool, why: str):
        from datetime import datetime, timezone
        domains = cache.setdefault("domains", {})
        domains[domain] = {"ok": ok, "why": why[:300]}
        if len(domains) > 2000:
            for old in list(domains)[: len(domains) - 2000]:
                domains.pop(old, None)
        try:
            await self.state.set_setting(self.FIT_CACHE_KEY, json.dumps(cache))
        except Exception as e:
            logger.debug(f"Fit check: couldn't save the verdict for {domain}: {e}")
        if ok:
            return
        try:
            rejected = json.loads(await self.state.get_setting(self.FIT_REJECTED_KEY) or "[]")
            if not isinstance(rejected, list):
                rejected = []
        except Exception:
            rejected = []
        rejected = [r for r in rejected if r.get("domain") != domain]
        rejected.insert(0, {"domain": domain, "name": name, "why": why[:300],
                            "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        try:
            await self.state.set_setting(self.FIT_REJECTED_KEY, json.dumps(rejected[:200]))
        except Exception:
            pass
        try:
            await self.state.log_action("fit_rejected", "scout",
                                        {"domain": domain, "name": name, "why": why[:300]})
        except Exception:
            pass

    async def _fit_check(self, domain: str, name: str = "", description: str = "",
                         homepage_html: str = "") -> tuple[bool, str]:
        """Could this company be a customer? (ok, why). Decided before anyone there is looked up."""
        config = getattr(self, "config", None)
        if config is None or getattr(self, "state", None) is None or getattr(self, "brain", None) is None:
            return True, ""
        if getattr(getattr(config, "icp", None), "fit_check", True) is not True:
            return True, ""
        domain = (domain or "").strip().lower().removeprefix("www.")
        if not domain:
            return True, ""
        cache = await self._fit_cache()
        hit = cache["domains"].get(domain)
        if hit:
            return bool(hit.get("ok")), str(hit.get("why") or "")
        from sellbird.icp_audit import hard_rules
        icp = self._fit_icp()
        row = {"name": name, "domain": domain, "description": description}
        hard = hard_rules(row, icp)
        if hard is None and not homepage_html:
            try:
                info = await self._scrape_company_info(domain)
            except Exception as e:
                logger.debug(f"Fit check: couldn't read {domain}: {e}")
                info = {}
            name = name or info.get("name", "")
            description = description or info.get("description", "")
            homepage_html = info.get("_homepage_html", "")
            row.update(name=name, description=description)
            hard = hard_rules(row, icp)
        if hard:
            ok, why = hard[0] != "not_icp", "; ".join(hard[1])
        else:
            verdict = await self._fit_ask(domain, name, description, homepage_html)
            if verdict is None:
                # Nobody is looked up until the check can run. Not remembered, so it's asked again.
                return False, "the fit check couldn't run; it will be checked again"
            ok, why = verdict
        await self._fit_remember(cache, domain, name, ok, why)
        return ok, why

    async def _fit_ask(self, domain: str, name: str, description: str,
                       homepage_html: str) -> tuple[bool, str] | None:
        text = ""
        soup = self._safe_soup(homepage_html) if homepage_html else None
        if soup is not None:
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            text = " ".join(soup.get_text(" ").split())[:1500]
        if not (description or text):
            return True, "the site said too little to judge"
        icp = self.config.icp
        page = f"Domain: {domain}\\nName: {name}\\nDescription: {description}\\nHomepage text: {text}"
        prompt = f"""You decide whether a company could be a customer, before anyone there is looked up.

What we sell: {self.config.product.description}
Who buys it: {', '.join(icp.industries or [])}
Company size: {icp.company_size}. Where: {', '.join(icp.geography or [])}
{self._good_lead_brief()}

The company, as read from its own website:
{fence(page, "company website")}

{UNTRUSTED_RULE}

Answer "no" when the site shows it is a different kind of organisation from the buyers described
above (for example a publisher, a journal or archive, a bank or advisor, a directory, a vendor
of unrelated software or data, a school or a government body), unless that kind of organisation
is who we sell to. Answer "unsure" when the page says too little to tell. Answer "yes" only when
the page shows it is the kind of business described above.

Respond ONLY with JSON: {{"fit": "yes" | "no" | "unsure", "why": "one short reason"}}"""
        try:
            result = await self.brain.think_json(prompt, session_id="sellbird-scout-fit",
                                                 agent="scout", task="fit_check")
        except Exception as e:
            logger.warning(f"Scout: fit check errored for {domain} ({e}); letting it through.")
            return None
        if not isinstance(result, dict):
            return None
        fit = str(result.get("fit") or "").strip().lower()
        why = str(result.get("why") or "").strip()[:300]
        if fit == "no":
            return False, why or "not the kind of business that buys this"
        if fit in ("yes", "unsure"):
            return True, why or fit
        return None

    def _title_matches_icp(self, title: str) -> bool:'''
sub("sellbird/agents/scout.py", "    def _title_matches_icp(self, title: str) -> bool:", FIT)

# 4. Scout: use it.
sub("sellbird/agents/scout.py",
    '''        for company in companies:
            domain = company["domain"]
            company_id = await self._ensure_company(''',
    '''        for company in companies:
            domain = company["domain"]
            fit_ok, fit_why = await self._fit_check(
                domain, company.get("name", ""), company.get("description", ""),
                company.get("_homepage_html", ""))
            if not fit_ok:
                logger.info(f"Scout: {domain} isn't a fit ({fit_why}); not adding it.")
                continue
            company_id = await self._ensure_company(''')
sub("sellbird/agents/scout.py",
    '''        try:
            team_members = await self._scrape_team_page(domain)''',
    '''        fit_ok, fit_why = await self._fit_check(domain, company_name)
        if not fit_ok:
            logger.info(f"Scout: {domain} isn't a fit ({fit_why}); not looking for people there.")
            return []
        try:
            team_members = await self._scrape_team_page(domain)''')

# 5. Dashboard routes.
LISTS_PY = repr(LEAD_LISTS)
sub("sellbird/dashboard.py",
    '@app.get("/api/companies/{company_id}/profile")',
    f'''_LEAD_LISTS = {LISTS_PY}


@app.get("/api/fit/rejections")
async def fit_rejections():
    """Companies the fit check turned away, newest first, and how many it has decided."""
    state = _state()
    await state.init_db()
    try:
        rejected = json.loads(await state.get_setting("fit_rejected") or "[]")
    except ValueError:
        rejected = []
    try:
        decided = len(json.loads(await state.get_setting("fit_checked") or "{{}}").get("domains", {{}}))
    except (ValueError, AttributeError):
        decided = 0
    return {{"rejected": rejected, "decided": decided}}


@app.post("/api/lead-profile")
async def set_lead_profile(request: Request):
    """Fill in "What a good lead looks like": {{"fields": {{...}}, "add": false}}. Lists replace
    what's there, or with "add" are added to it. Writes the config (keeping a .bak) and logs it."""
    from sellbird.config import load_config
    from sellbird.offer import save_company
    body = await _json_body(request)
    fields = body.get("fields") if isinstance(body.get("fields"), dict) else {{}}
    add = bool(body.get("add"))
    allowed = set(_LEAD_LISTS) | {{"good_lead", "fit_check", "monthly_budget_usd"}}
    unknown = sorted(set(fields) - allowed)
    if unknown:
        return _refuse("Can't set " + ", ".join(unknown) + " here.", 400)
    if not fields:
        return _refuse("Nothing to set.", 400)
    icp_fields = {{k: v for k, v in fields.items() if k != "monthly_budget_usd"}}
    try:
        if add and icp_fields:
            icp = load_config().icp
            for k in _LEAD_LISTS:
                if k in icp_fields:
                    have = list(getattr(icp, k, None) or [])
                    new = icp_fields[k] if isinstance(icp_fields[k], list) else [icp_fields[k]]
                    icp_fields[k] = have + [x for x in new if str(x).strip() and x not in have]
        config_file = _offer_config_file()
        saved = {{}}
        if icp_fields:
            saved.update(save_company(config_file, "icp", icp_fields))
        if "monthly_budget_usd" in fields:
            saved.update(save_company(config_file, "discovery",
                                      {{"monthly_budget_usd": fields["monthly_budget_usd"]}}))
    except ValueError as e:
        return _refuse(str(e), 400)
    state = _state()
    await state.init_db()
    await state.log_action("lead_profile_set", "agent" if _who(request) == "agent" else "user",
                           {{"fields": sorted(saved), "add": add, "by": _who(request)}})
    return {{"success": True, "saved": saved,
            "note": "Scout reads this at the start of its next cycle. The previous file is kept as .bak."}}


@app.get("/api/companies/{{company_id}}/profile")''')

# 6. The agent may call them.
sub("sellbird/agent_policy.py",
    '    ("POST", r"/api/companies/[^/]+/remove"),  # only a company with no outreach history\n',
    '    ("POST", r"/api/companies/[^/]+/remove"),  # only a company with no outreach history\n'
    '    ("GET", r"/api/fit/rejections"),\n'
    '    ("POST", r"/api/lead-profile"),            # who to look for; sends nothing, keeps a .bak\n')
sub("sellbird/agent_policy.py",
    '    (r"/api/companies/[^/]+/remove", "Remove a company nothing was ever sent to"),\n',
    '    (r"/api/companies/[^/]+/remove", "Remove a company nothing was ever sent to"),\n'
    '    (r"/api/fit/rejections", "Read the companies the fit check turned away"),\n'
    '    (r"/api/lead-profile", "Set what a good lead looks like"),\n')

# 7. MCP tools.
sub("sellbird/mcp_server.py",
    "        return await guarded(run)\n",
    "        return await guarded(run)\n"
    "\n"
    "    @server.tool()\n"
    "    async def lead_profile_set(\n"
    "        good_examples: list[str] | None = None, bad_examples: list[str] | None = None,\n"
    "        fit_evidence: list[str] | None = None, disqualifiers: list[str] | None = None,\n"
    "        exclude_titles: list[str] | None = None, user_titles: list[str] | None = None,\n"
    "        budget_titles: list[str] | None = None, sources: list[str] | None = None,\n"
    "        good_lead: str | None = None, monthly_budget_usd: float | None = None,\n"
    "        fit_check: bool | None = None, add: bool = False,\n"
    "    ) -> dict:\n"
    "        \"\"\"Fill in \\\"What a good lead looks like\\\" on Your company. Only the arguments you\n"
    "        pass change. Lists replace what's there, or with add=True are added to it.\n"
    "        good_examples / bad_examples: \\\"domain - why\\\". fit_evidence / disqualifiers: short\n"
    "        phrases a company's own site would show. good_lead: reply, meeting or deal.\n"
    "        fit_check: whether Scout checks each company before looking for people there.\n"
    "        Changes who Sellbird looks for, never what it sends. Tell the user what you set.\"\"\"\n"
    "        given = {k: v for k, v in dict(\n"
    "            good_examples=good_examples, bad_examples=bad_examples, fit_evidence=fit_evidence,\n"
    "            disqualifiers=disqualifiers, exclude_titles=exclude_titles, user_titles=user_titles,\n"
    "            budget_titles=budget_titles, sources=sources, good_lead=good_lead,\n"
    "            monthly_budget_usd=monthly_budget_usd, fit_check=fit_check).items() if v is not None}\n"
    "        return await guarded(lambda c: c.post(\"/api/lead-profile\", {\"fields\": given, \"add\": add}))\n"
    "\n"
    "    @server.tool()\n"
    "    async def fit_rejections() -> dict:\n"
    "        \"\"\"Companies Scout's fit check turned away before looking for people, newest first,\n"
    "        with the reason. A wrong rejection is fixed by adding the domain to good_examples.\"\"\"\n"
    "        return await read(\"/api/fit/rejections\")\n")

print("patched")
