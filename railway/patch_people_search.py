"""Build-time patch: Scout finds people through a web search when a company's own site names no one.

Scout reads each company's own site for an owner or founder. Small producers often have no team page,
so that comes up empty. With this patch, when the site gives no ICP-matching person and a SERPER_API_KEY
is set, Scout runs one Google search for the company ("<name>" owner OR founder OR president ...) and
reads the result titles and snippets:
  * a LinkedIn result's title ("Jane Doe - Owner - Acme Spirits | LinkedIn"): the name and title are read
    from the search result text; Sellbird never opens LinkedIn;
  * a sentence in a snippet that names an owner or founder (same reader as the company's own site).
A result only counts when its text names the business, and the person goes through the same ICP title
check, address lookup and verification as anyone found on a site. Off with SELLBIRD_PEOPLE_SEARCH=0.
At most SELLBIRD_PEOPLE_SEARCH_PER_CYCLE (default 15) searches per Scout cycle.
Run after patch_render.py:  python patch_people_search.py /app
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


# The per-cycle counter.
sub("sellbird/agents/scout.py",
    '        self.skills = self.brain.load_skills_for_agent("scout")\n        self._queries_this_cycle = 0\n',
    '        self.skills = self.brain.load_skills_for_agent("scout")\n        self._queries_this_cycle = 0\n'
    '        self._people_searches = 0\n')

# Use it when the site names no one who fits.
sub("sellbird/agents/scout.py",
    '        ranked = sorted(team_members, key=lambda m: -(m.get("rank") or 0))\n',
    '''        if not any(
            m.get("first_name") and m.get("last_name") and (
                self._title_matches_icp(m.get("title", "")) or (m.get("owner") and self._icp_wants_owner()))
            for m in team_members
        ):
            try:
                team_members = list(team_members) + await self._people_via_search(domain, company_name)
            except Exception as e:
                logger.debug(f"People search failed for {domain}: {e}")
        ranked = sorted(team_members, key=lambda m: -(m.get("rank") or 0))
''')

sub("sellbird/agents/scout.py",
    '    async def _observe_likely_owner(self, company_id: str, member: dict):\n',
    '''    async def _people_via_search(self, domain: str, company_name: str) -> list[dict]:
        """Owners and founders named in the text of a web search for the company.

        Reads result titles and snippets only: it never opens a LinkedIn page. A result counts only
        when its own text names this business."""
        import html as html_lib
        import os

        key = getattr(self.env, "serper_api_key", "") or ""
        if not key or os.environ.get("SELLBIRD_PEOPLE_SEARCH", "1") == "0" or not company_name:
            return []
        try:
            cap = int(os.environ.get("SELLBIRD_PEOPLE_SEARCH_PER_CYCLE", "15"))
        except ValueError:
            cap = 15
        used = getattr(self, "_people_searches", 0)
        if used >= cap:
            return []
        self._people_searches = used + 1

        name = company_name.replace('"', "").strip()
        resp = await self._fetch(
            "https://google.serper.dev/search", method="POST",
            json_body={"q": f'"{name}" (owner OR founder OR president OR CEO OR "managing director")', "num": 10},
            headers={"X-API-KEY": key, "Content-Type": "application/json"}, retries=2,
        )
        if resp is None:
            return []
        try:
            data = resp.json()
        except (json.JSONDecodeError, ValueError):
            return []
        organic = data.get("organic") if isinstance(data, dict) else None

        people: list[dict] = []
        seen: set[str] = set()

        def add(first: str, last: str, title: str, evidence: str, url: str):
            last = re.sub(r"[\u2019']s$", "", last).strip()
            if not first or not last or re.search(r"[\u2019']", last.split()[-1]) and last.lower().endswith("s"):
                return
            key_ = f"{first} {last}".lower()
            if key_ in seen or not title or re.search(r"(?i)\\b(?:former|formerly|ex-|retired|past)\\b", title):
                return
            if people_mod.title_names_other_org(title, domain, company_name):
                return
            seen.add(key_)
            owner = people_mod.is_owner_title(title)
            people.append({
                "first_name": first, "last_name": last, "title": title[:80], "owner": owner,
                "rank": people_mod.owner_rank(title, owner), "source": "search",
                "evidence": evidence[:200], "evidence_url": url,
            })

        for item in (organic or [])[:10]:
            if not isinstance(item, dict):
                continue
            link = str(item.get("link") or "")
            title = str(item.get("title") or "")
            snippet = str(item.get("snippet") or "")
            blob = f"{title}. {snippet}"
            if re.search(r"(?i)://(?:[\w-]+\.)*(?:instagram|facebook|tiktok|twitter|x|youtube|pinterest|reddit)\.com/", link):
                continue  # posts and comments are too noisy; LinkedIn titles are handled below
            if not people_mod.names_business(blob, domain, company_name):
                continue
            if "linkedin.com/in/" in link:
                m = re.match(r"^\\s*(?P<n>[^-–—|]{3,60}?)\\s+[-–—]\\s+(?P<t>[^|]{2,120}?)\\s*(?:\\|\\s*LinkedIn)?\\s*$", title)
                if not m:
                    continue
                split = people_mod.split_person_name(m.group("n").strip())
                role = re.split(r"\\s+[-–—]\\s+", m.group("t"))[0]
                role = re.sub(r"(?i)\\s+(?:at|@)\\s+.*$", "", role).strip()
                if split and role:
                    add(split[0], split[1], role, blob, link)
            else:
                try:
                    found = people_mod.people_from_prose(
                        f"<p>{html_lib.escape(blob)}</p>", domain, company_name, link)
                except Exception:
                    found = []
                for p in found:
                    add(p["first_name"], p["last_name"], p.get("title", ""), blob, link)
            if len(people) >= 4:
                break
        if people:
            logger.info(f"Scout: {domain}: {len(people)} possible contact(s) from a web search")
        return people

    async def _observe_likely_owner(self, company_id: str, member: dict):
''')
print("patched")
