"""Build-time patch: read JavaScript-built pages in a real browser (Browserless).

Adds
  * sellbird/collectors/render.py     the browser reader (railway/render.py)
  * POST /api/pages/inspect           what one page links to (read-only), open to the agent
  * MCP tool page_links               the agent's way to look at a page the way a browser sees it
Directory pages itself uses render.py (see pages_source.py): a saved page whose plain HTML gives no
businesses is opened in the browser, or always when its note has [js].
Needs BROWSERLESS_URL (+ BROWSERLESS_TOKEN) on the service; without them nothing changes.
Run after patch_parity.py:  python patch_render.py /app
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


shutil.copy(Path(__file__).with_name("render.py"), root / "sellbird" / "collectors" / "render.py")

# The agent may call the inspect route (read-only, logged like every agent call).
sub("sellbird/agent_policy.py",
    '    ("POST", r"/api/companies/[^/]+/remove"),  # only a company with no outreach history\n',
    '    ("POST", r"/api/companies/[^/]+/remove"),  # only a company with no outreach history\n'
    '    ("POST", r"/api/pages/inspect"),           # reads one public web page; changes nothing\n')
sub("sellbird/agent_policy.py",
    '    (r"/api/companies/[^/]+/remove", "Remove a company nothing was ever sent to"),\n',
    '    (r"/api/companies/[^/]+/remove", "Remove a company nothing was ever sent to"),\n'
    '    (r"/api/pages/inspect", "Read one web page and list what it links to"),\n')

sub("sellbird/dashboard.py",
    '@app.get("/api/discover/pages")',
    '''@app.post("/api/pages/inspect")
async def inspect_page(request: Request):
    """What one public page links to: {"url": "...", "render": true}. Reads only."""
    from sellbird.collectors.render import inspect
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    try:
        return {"success": True, **(await inspect(str(body.get("url") or ""), render=body.get("render", True) is not False))}
    except ValueError as exc:
        return JSONResponse({"success": False, "message": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"Could not read the page: {exc}"[:300]},
                            status_code=502)


@app.get("/api/discover/pages")''')

sub("sellbird/mcp_server.py",
    '    @server.tool()\n    async def prospect_skip(',
    '''    @server.tool()
    async def page_links(url: str, render: bool = True) -> dict:
        """Open one public web page and list the websites it links to, plus its profile-style
        links on the same site. Pages that fill in their list with JavaScript (state guilds,
        member directories) are read in a real browser when the plain page is bare. Use it to
        check a directory before saving it with discovery_pages_set. Read-only."""
        return await guarded(lambda c: c.post("/api/pages/inspect", {"url": url, "render": render}))

    @server.tool()
    async def prospect_skip(''')
print("patched")
