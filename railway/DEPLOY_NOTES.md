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
- Always-on finding: quiet hours no longer put the whole engine to sleep. In quiet hours Scout, the Writer, the
  profiler and the Analyst keep running; nothing is sent and replies wait. `SELLBIRD_QUIET_HOURS_WORK=0` restores the
  full sleep. A backlog of prospects with no verified email is only a warning now;
  `SELLBIRD_PAUSE_PROSPECTING_ON_BACKLOG=1` restores the one-day pause.
- Verifier failures: a verifier that answers with an error (bad key, no credits) is now logged once per run as
  "Email verifier <name> gave no answer: ..." (never the key). Otherwise addresses silently stay 'guess'.
- General inboxes: `SELLBIRD_SKIP_GENERAL_INBOX=1` stops Scout from using info@/hello@/office@ addresses when a
  company's site names nobody. Named people only. Off by default.
- Keys saved in the dashboard live in the volume's .env; the engine now loads that file at start (real env vars
  still win). Before this, a verifier key could show as set in the dashboard yet never reach the engine.
- Engine options card (Set up > Sending and keys): learn from edits, skip general inboxes, people search on/off and
  per-cycle cap, quiet-hours work, backlog pause. Saved in the database as `opt_<name>`; they win over the Railway
  variables of the same meaning and apply from the next cycle. Owner sign-in only.
- Draft learning: saving an Outbox edit keeps the original next to the edit, rejecting keeps the draft
  (table `draft_feedback`). The Writer reads the latest 6 edits and 4 rejections before drafting.
  "Forget learned edits" clears them.
- Lessons (replaces "last 6 edits"): records are distilled each cycle into short lessons (table draft_lessons),
  confirmed by `lesson_confirmations` separate edits (engine option, default 2, 0 = approve each yourself),
  retrieved by step / industry / recipient for each draft. Dashboard card "What Sellbird has learned": approve,
  always apply (pin), edit, remove, restore; weekly "how much you change reviewed drafts". MCP: learned_lessons.

## Marketing channels signal (patch_marketing.py)
New proposed signal MARKETING_CHANNELS: email tools and newsletter signup, social links, other ad pixels and partner programs, read from the homepage the profile stage already fetches. Confirm it in the Signals tab (master switch). Engine options choose the groups: marketing_email, marketing_social, marketing_paid. Companies profiled earlier are read a few dozen per cycle once it is confirmed.
Signals with options show a "Settings" button on the Signals tab that jumps to those options (SIGNAL_SETTINGS map in app.js) and highlights them.

## Configurable titles for web people search (patch_people_titles.py)
Engine options -> "Titles to search for" (blank by default = the job titles in Who you sell to). Builds the Serper query; anyone found with a listed title is considered, from LinkedIn result titles and snippet sentences.

## Event campaigns (patch_event_campaigns.py, event_campaigns.py)
Campaigns screen -> Event campaigns card: add a Google Sheet (shared by link) or CSV; columns matched by header words, else the agent, and correctable. Each engine cycle: sources re-read every 20h; one agent call per new/changed event fills date/keywords/lead time/reach/angle; fitting new prospects are tagged with their best event (keyword fit, then reach); the Writer drafts them as "Event: <name>" campaigns with the event in the prompt. No fits -> directory page ideas (Serper) the owner can save. Settings: events_* engine options, shown in the card. Fixed rules: past events add nobody; one event campaign per company per 30 days; people in other campaigns join only when added by hand (refused while they have unsent emails). MCP: event_campaigns (read-only).
Event sheets: header row found below titles; "Outreach opens"-style columns set the start date ("Now" = start now); ranges, month names and the sheet's year are understood; only the mapped angle column reaches the Writer.

## Claude usage cap (patch_usage_cap.py)
`usage_max_percent` (Engine options, default 80) replaces the yaml-only `usage.max_daily_claude_percent`. Over the cap the cycle no longer sleeps an hour: it profiles websites (no Claude calls) and rechecks after the heartbeat interval.

`usage_daily_calls` (default 200) is the daily Claude call budget the usage cap is a percent of.

## Brand research (patch_brand_research.py, brand_research.py)
Campaigns screen -> Brand research card. While "Only write to researched companies" is on (the default), the Writer writes first emails only for companies that passed; with no site connected it writes none. Each cycle up to 4 companies (cap `research_per_day`): read their site and two Serper searches -> one agent call picks the product, what it goes with and recent news, each with a source and a word-for-word quote that code checks -> `match_recipes` on your site -> one agent call picks the page or none -> `get_recipe_demand` -> `render_placement_mockup`. No product, no fitting page, or no timely reason (`research_require_hook`: news under a year old, a usable rising trend, or an event campaign) = skipped with the reason, people parked as "Nothing to write about yet". An outage on your site retries 3 times.
Connection: any https MCP server with those three tools plus `find_similar_clients`. Address = engine option `research_source_url`, key = `SELLBIRD_SOURCE_MCP_TOKEN` (saved in the card, or a Railway variable). Use a read-only key.
Writing: one person per company, one campaign per person, so follow-ups are personal too. Code refuses a draft that doesn't name the product and page, has a number or link not in the facts, puts a result next to a client's name, calls the interest figure searches, says best seller without a source, or that the Sender's gate would refuse. One rewrite, then dropped.
Mockup: `mockup_share` % of people get it inline (fixed per person), the rest are offered it; replies for each show in the card. Inline needs Resend. An email drafted to show it is held, never sent without it. Pictures are in data/mockups.
Past clients: one per line, saved by the owner; results are stripped. MCP: brand_research (read), past_clients_propose.
"Replace them" rejects waiting first emails written before this and takes those people out of their old campaigns.
Tests: copy railway/tests/test_brand_research.py into a patched tree's tests/ and run it there. The upstream suite needs `SELLBIRD_RESEARCH_REQUIRED=off`.

## Data sources (patch_data_sources.py)
Set up -> Data sources: your site (MCP), past clients, event calendars, directory pages, and product knowledge once there is some. Moved from Campaigns, Find businesses and Your company; same routes, same saved data. Set up shows each one's status. New source cards go here, with a row in `DS_ROWS`.
Scripts appended to app.js run after the first page has opened, so their top-level state must be `var`, not `let`.

## Claude errors and stricter research (patch_claude_errors.py, brand_research.py, patch_fitgate.py)
A failed Claude call logs the CLI's own reason (it prints it on stdout). A usage limit pauses calls for 15 minutes and shows on the dashboard. While the fit check can't run nobody is added, and shared mailbox domains are never companies.
Research: the product must come from the brand's own site (read one click deeper, to product pages and their share photo); news needs its year in the source and must be about that brand or product; a rise counts only from 500 impressions in four weeks. Drafts may not quote anyone, say news "just" happened, or say copycat. "Research again" also works on a company with a waiting draft, which it rejects.
