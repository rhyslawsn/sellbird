"""Build-time patch: new config buckets for what makes a good lead, editable on Your company.

icp (all optional, all lists are one item per line on the page):
  good_examples    best customers, "domain - why"
  bad_examples     bad fits and lost deals, "domain - why"
  fit_evidence     phrases a fit company's own site shows ("sells packaged food")
  disqualifiers    phrases that rule a company out ("publisher", "investment bank")
  exclude_titles   titles never to add, even when they match `titles`
  user_titles      who uses what you sell (titles = who decides)
  budget_titles    who pays for it
  sources          pages to read for companies: directories, award lists, client pages
  good_lead        what counts as a good lead: reply | meeting | deal
discovery:
  monthly_budget_usd   spending cap for paid lead sources (0 = none set)
learned (database setting "icp_learned", read-only on /api/company): which traits paid off.
  Nothing writes it yet.

Wired in now: exclude_titles (Scout skips those people), examples / evidence / disqualifiers /
roles (Scout's scoring prompt sees them), and icp_audit uses them. sources, good_lead and the
budget are stored and shown but nothing acts on them yet.

Run after patch_tools.py:  python patch_buckets.py /app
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


ICP_LISTS = ("good_examples", "bad_examples", "fit_evidence", "disqualifiers", "exclude_titles",
             "user_titles", "budget_titles", "sources")

# 1. Config schema.
sub("sellbird/config.py",
    "    hiring_signals: list[str] = []\n",
    "    hiring_signals: list[str] = []\n"
    "    # What a good lead looks like (patch_buckets.py). All optional.\n"
    + "".join(f"    {k}: list[str] = []\n" for k in ICP_LISTS)
    + '    good_lead: str = "meeting"  # reply | meeting | deal\n')
sub("sellbird/config.py",
    "class SellbirdConfig(BaseModel):",
    "class DiscoveryConfig(BaseModel):\n"
    "    # Spending cap for paid lead sources, in US dollars a month. 0 = none set.\n"
    "    monthly_budget_usd: float = 0\n"
    "\n\n"
    "class SellbirdConfig(BaseModel):")
sub("sellbird/config.py",
    "    mentions: MentionsConfig = MentionsConfig()\n",
    "    mentions: MentionsConfig = MentionsConfig()\n"
    "    discovery: DiscoveryConfig = DiscoveryConfig()\n")

# 2. Editable on Your company, and shown by /api/company (so MCP's `company` tool reads them).
sub("sellbird/offer.py",
    '    "icp": {"industries": list, "titles": list, "company_size": str, "geography": list},\n',
    '    "icp": {"industries": list, "titles": list, "company_size": str, "geography": list,\n'
    + "".join(f'            "{k}": list,\n' for k in ICP_LISTS)
    + '            "good_lead": str},\n'
    '    "discovery": {"monthly_budget_usd": float},\n')
sub("sellbird/offer.py",
    "    if kind is dict:\n        if not isinstance(value, dict):",
    "    if kind is float:\n"
    "        try:\n"
    "            number = float(str(value or 0).strip().lstrip(\"$\") or 0)\n"
    "        except ValueError:\n"
    "            raise ValueError(\"expected a number\")\n"
    "        if number < 0:\n"
    "            raise ValueError(\"expected a number of 0 or more\")\n"
    "        return number\n"
    "    if kind is dict:\n        if not isinstance(value, dict):")
sub("sellbird/offer.py",
    '    cleaned = {k: _clean(allowed[k], v) for k, v in fields.items()}\n',
    '    cleaned = {k: _clean(allowed[k], v) for k, v in fields.items()}\n'
    '    if section == "icp" and "good_lead" in cleaned:\n'
    '        if cleaned["good_lead"] not in ("reply", "meeting", "deal"):\n'
    '            raise ValueError("a good lead is a reply, a meeting or a deal")\n')
sub("sellbird/offer.py",
    '                "company_size": icp.company_size, "geography": list(icp.geography or [])},\n',
    '                "company_size": icp.company_size, "geography": list(icp.geography or []),\n'
    + "".join(f'                "{k}": list(getattr(icp, "{k}", []) or []),\n' for k in ICP_LISTS)
    + '                "good_lead": getattr(icp, "good_lead", "meeting")},\n'
    '        "discovery": {"monthly_budget_usd": getattr(getattr(config, "discovery", None),\n'
    '                                                    "monthly_budget_usd", 0)},\n')
sub("sellbird/dashboard.py",
    "        return company_view(load_config(), PROJECT_ROOT, proposed)\n",
    "        view = company_view(load_config(), PROJECT_ROOT, proposed)\n"
    "        try:\n"
    "            view[\"learned\"] = json.loads(await state.get_setting(\"icp_learned\") or \"{}\")\n"
    "        except ValueError:\n"
    "            view[\"learned\"] = {}\n"
    "        return view\n")

# 3. The page: a second card under "Who you sell to".
FIELDS = [
    ("good_examples", "Best customers", "one per line: domain - why", 4),
    ("bad_examples", "Bad fits and lost deals", "one per line: domain - why", 3),
    ("fit_evidence", "A fit company's site shows", "phrases, one per line", 3),
    ("disqualifiers", "Rules a company out", "phrases, one per line", 3),
    ("exclude_titles", "Never add these titles", "one per line", 2),
    ("user_titles", "Who uses it", "titles, one per line (Job titles above = who decides)", 2),
    ("budget_titles", "Who pays for it", "titles, one per line", 2),
    ("sources", "Where to look", "directory, award list or client-page URLs, one per line", 3),
]
card = (
    '  <section class="card company-card" aria-labelledby="co-lead-h">\n'
    '    <div class="company-card-head"><h3 id="co-lead-h">What a good lead looks like</h3></div>\n'
    '    <div class="company-grid">\n'
)
for key, label, hint, rows in FIELDS:
    card += (f'      <div class="form-group"><label class="form-label" for="co-l-{key}">{label} '
             f'<span class="hint">{hint}</span></label>\n'
             f'        <textarea class="form-input" id="co-l-{key}" rows="{rows}">${{ce(lines(icp.{key}))}}</textarea></div>\n')
card += (
    '      <div class="form-group"><label class="form-label" for="co-l-good_lead">A good lead is</label>\n'
    '        <select class="form-input" id="co-l-good_lead">'
    "${['reply', 'meeting', 'deal'].map(o => `<option value=\"${o}\"${(icp.good_lead || 'meeting') === o ? ' selected' : ''}>a ${o}</option>`).join('')}"
    '</select></div>\n'
    '      <div class="form-group"><label class="form-label" for="co-l-budget">Monthly budget for paid lead sources '
    '<span class="hint">US dollars, 0 = none set</span></label>\n'
    '        <input class="form-input" id="co-l-budget" inputmode="decimal" '
    'value="${ce(String(((data && data.discovery) || {}).monthly_budget_usd || 0))}"></div>\n'
    '    </div>\n'
    '    <div class="offer-actions"><button class="btn btn-primary btn-sm" '
    "onclick=\"saveCompanySection('lead')\">Save</button></div>\n"
    '  </section>\n\n'
)
sub("sellbird/web/app.js",
    """    <div class="offer-actions"><button class="btn btn-primary btn-sm" onclick="saveCompanySection('icp')">Save</button></div>
  </section>

""",
    """    <div class="offer-actions"><button class="btn btn-primary btn-sm" onclick="saveCompanySection('icp')">Save</button></div>
  </section>

""" + card)
sub("sellbird/web/app.js",
    "  } else if (section === 'persona') {\n",
    "  } else if (section === 'lead') {\n"
    "    fields = {" + ", ".join(f"{k}: splitLines(v('co-l-{k}'))" for k, *_ in FIELDS)
    + ", good_lead: v('co-l-good_lead')};\n"
    "    const budget = v('co-l-budget').trim() || '0';\n"
    "    if (!/^\\$?\\d+(\\.\\d+)?$/.test(budget)) { showToast('The budget is a number of dollars', 'error'); return; }\n"
    "  } else if (section === 'persona') {\n")
sub("sellbird/web/app.js",
    """  const r = await api('/api/company', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                       body: JSON.stringify({section, fields})});
""",
    """  const post = (sec, f) => api('/api/company', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                                  body: JSON.stringify({section: sec, fields: f})});
  let r;
  if (section === 'lead') {
    r = await post('icp', fields);
    if (r && r.success) r = await post('discovery', {monthly_budget_usd: (v('co-l-budget').trim() || '0').replace('$', '')});
  } else {
    r = await post(section, fields);
  }
""")

# 4. Scout: skip excluded titles, and let the scoring prompt see what a good lead looks like.
sub("sellbird/agents/scout.py",
    """        if not title:
            return False
        if self.config.icp.titles:
            return people_mod.title_matches(title, self.config.icp.titles)
""",
    """        if not title:
            return False
        # Literal, whole-word match: excluding "CEO" must not exclude "Founder" (title_matches
        # treats owner titles as synonyms of each other).
        folded = fold_accents(title).lower()
        for ex in getattr(self.config.icp, "exclude_titles", None) or []:
            ex = fold_accents(str(ex)).lower().strip()
            if ex and re.search(rf"(?<![\\w-]){re.escape(ex)}(?![\\w-])", folded):
                return False
        if self.config.icp.titles:
            return people_mod.title_matches(title, self.config.icp.titles)
""")
sub("sellbird/agents/scout.py",
    "Target company size: {self.config.icp.company_size}\n",
    "Target company size: {self.config.icp.company_size}\n"
    "{self._good_lead_brief()}\n")
BRIEF = '''    def _good_lead_brief(self) -> str:
        """What a good lead looks like, from icp (patch_buckets.py), for the scoring prompt."""
        icp = self.config.icp
        parts = []
        for key, label in (("good_examples", "Best customers (score lookalikes high)"),
                           ("bad_examples", "Bad fits (score lookalikes low)"),
                           ("fit_evidence", "A fit company shows"),
                           ("disqualifiers", "Rules a company out (score 1-20)"),
                           ("exclude_titles", "Never these titles (score 1-20)"),
                           ("user_titles", "Who uses the product"),
                           ("budget_titles", "Who pays for it")):
            items = getattr(icp, key, None) or []
            if items:
                parts.append(f"{label}: " + "; ".join(items[:15]))
        return "\\n".join(parts)

    def _title_matches_icp(self, title: str) -> bool:'''
sub("sellbird/agents/scout.py", "    def _title_matches_icp(self, title: str) -> bool:", BRIEF)
print("patched")
