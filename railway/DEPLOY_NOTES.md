# Railway deploy notes

- Build: `railway.toml` points at `Dockerfile.railway` (upstream image + `railway/patch_remote.py`).
- Persistence: one volume at `/app/data`. `railway/entrypoint.sh` sets `SELLBIRD_HOME=/app/data/home`,
  so config (`sellbird.local.yaml`), `.env` keys, `skills/` and `data/` all survive deploys.
  `prompts/` and `skills/` are seeded from the image once and never overwritten.
- Remote MCP: set `SELLBIRD_MCP_TOKEN` (24+ chars) to serve the agent tools at `/mcp`
  (`Authorization: Bearer <token>`). Same limits as the local agent. Unset = off.
- Redeploying: push a commit, or use "Redeploy" only from a deployment that built with
  `Dockerfile.railway`. The API's redeploy action once built with the stock `Dockerfile` and
  failed on `libatomic.so.1`.
- Browser reads (JavaScript-built directories): set `BROWSERLESS_URL` (the Browserless service's public
  address) and `BROWSERLESS_TOKEN` on the Sellbird service. Directory pages then opens any saved page that
  gives no businesses in a real browser, or always when its note has `[js]`. The `page_links` MCP tool uses
  the same browser. Unset = off and nothing changes. `SELLBIRD_RENDER_LOCAL=1` uses the image's own Chromium instead.
- People search: when a company's own site names no ICP-matching person, Scout runs one Google search (Serper,
  `SERPER_API_KEY`) and reads the result titles/snippets for an owner or founder. `SELLBIRD_PEOPLE_SEARCH=0` turns it
  off; `SELLBIRD_PEOPLE_SEARCH_PER_CYCLE` (default 15) caps searches per Scout cycle. It never opens LinkedIn.
