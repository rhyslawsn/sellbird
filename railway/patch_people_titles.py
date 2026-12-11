"""Build-time patch: web people search looks for a configurable set of titles.

The title list (Engine options -> "Titles to search for") builds the search query, and anyone
found with one of those titles is considered, not only owners and founders. Titles are read
from LinkedIn result titles and from sentences in search snippets, never from a LinkedIn page.
Run after patch_setupcard.py:  python patch_people_titles.py /app
"""
import sys
from pathlib import Path

root = Path(sys.argv[1])


def sub(path, old, new, count=1):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != count:
        sys.exit(f"patch failed: {path}: expected {count} match(es), got {s.count(old)} for {old[:70]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


S = "sellbird/agents/scout.py"
EO = '__import__("sellbird.engine_options", fromlist=["x"])'

sub(S, '''json_body={"q": f'"{name}" (owner OR founder OR president OR CEO OR "managing director")', "num": 10},''',
    '''json_body={"q": f'"{name}" (' + " OR ".join(
                (f'"{t}"' if " " in t else t) for t in ''' + EO + '''.titles(self.config.icp.titles)) + ")", "num": 10},''')
sub(S, '"rank": people_mod.owner_rank(title, owner), "source": "search",',
    '"rank": people_mod.owner_rank(title, owner), "source": "search", "wanted": ' + EO + '.title_wanted(title, self.config.icp.titles),')
sub(S, '(m.get("owner") and self._icp_wants_owner())',
    '(m.get("owner") and self._icp_wants_owner()) or m.get("wanted")')
sub(S, 'if not (self._title_matches_icp(title) or (owner and self._icp_wants_owner())):',
    'if not (self._title_matches_icp(title) or (owner and self._icp_wants_owner()) or member.get("wanted")):')
# Sentences like "Jane Doe, Head of Marketing" or "Head of Marketing Jane Doe" in a snippet.
sub(S, '''                for p in found:
                    add(p["first_name"], p["last_name"], p.get("title", ""), blob, link)
''', '''                for p in found:
                    add(p["first_name"], p["last_name"], p.get("title", ""), blob, link)
                for t in ''' + EO + '''.titles(self.config.icp.titles):
                    tt = re.escape(t)
                    nm = r"[A-Z][\\w\\u2019'.-]+(?:\\s+[A-Z][\\w\\u2019'.-]+){1,2}"
                    for m2 in re.finditer(rf"(?P<n>{nm})\\s*[,\\u2013\\u2014-]\\s*(?:the\\s+)?(?P<t>(?i:{tt}))\\b|\\b(?P<t2>(?i:{tt}))\\s*[:,\\u2013\\u2014-]?\\s*(?P<n2>{nm})", blob):
                        nm_txt = m2.group("n") or m2.group("n2")
                        sp = people_mod.split_person_name(nm_txt)
                        if sp:
                            add(sp[0], sp[1], (m2.group("t") or m2.group("t2")).strip().title(), blob, link)
''')

# dashboard: a text box for text options
sub("sellbird/web/app.js", '''    return `<div class="form-group" id="optrow-${escHtml(o.name)}"><label class="form-label" for="opt-''',
    '''    if (o.type === 'text') {
      return `<div class="form-group" id="optrow-${escHtml(o.name)}"><label class="form-label" for="opt-${escHtml(o.name)}">${escHtml(o.label)}${meta}</label>
        <input type="text" class="form-input" id="opt-${escHtml(o.name)}" data-opt="${escHtml(o.name)}" maxlength="300" value="${escHtml(String(o.value))}">
        <p class="desc" style="margin-top:2px">${escHtml(o.help)}</p></div>`;
    }
    return `<div class="form-group" id="optrow-${escHtml(o.name)}"><label class="form-label" for="opt-''')
print("patched")
