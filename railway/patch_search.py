"""Build-time patch: rotating company searches and scheduled directory re-reads (company_search.py).

Run after patch_claude_errors.py:  python patch_search.py /app
"""
import shutil
import sys
from pathlib import Path

root = Path(sys.argv[1])


def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:60]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


shutil.copy(Path(__file__).with_name("company_search.py"), root / "sellbird" / "company_search.py")

S = "sellbird/agents/scout.py"
sub(S, "    async def _find_companies_via_search(self) -> list[dict]:\n",
    '''    max_queries = MAX_QUERIES_PER_CYCLE

    async def _find_companies_via_search(self) -> list[dict]:
        from sellbird import company_search
        return await company_search.find(self)

    async def _find_companies_via_search_upstream(self) -> list[dict]:
''')
sub(S, '        strategies.append(("hunter", self._prospect_via_hunter))\n',
    '''        from sellbird import company_search
        # First, so the backfill below looks at what it adds in the same cycle.
        strategies.append(("directory_pages", lambda: company_search.reread_directories(self)))
        strategies.append(("hunter", self._prospect_via_hunter))
''')
print("patched")
