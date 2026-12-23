# Railway deploy notes

- Build: `railway.toml` points at `Dockerfile.railway` (upstream image + `railway/patch_remote.py`).
- Persistence: one volume at `/app/data`. `railway/entrypoint.sh` sets `SELLBIRD_HOME=/app/data/home`,
  so config (`sellbird.local.yaml`), `.env` keys, `skills/` and `data/` all survive deploys.
  `prompts/` and `skills/` are seeded from the image once and never overwritten.
- Remote MCP: turn it on under Your agent > Remote agents, give the agent `https://<your-domain>/mcp`, and approve
  its request there, matching the code on its page. OAuth only; same limits as the local agent. Known agent hosts and
  this computer only. A deploy that still has `SELLBIRD_MCP_TOKEN` set starts switched on; the value is never accepted,
  so delete it once the switch is saved.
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
Campaigns screen -> Brand research card. While "Only write to researched companies" is on (the default), the Writer writes first emails only for companies that passed; with no site connected it writes none. Each cycle up to 4 companies (cap `research_per_day`): read their site (Shopify, WooCommerce and Squarespace product data; another script-drawn shop is opened in the browser once) and two Serper searches -> one agent call picks the product and what it goes with, each with a source and a word-for-word quote that code checks -> `match_recipes` on your site, with all phrases together and each alone -> pages under `research_min_views` visits in 28 days are dropped -> one agent call picks the page, a second page, a feature from your calendar and a past client -> `render_placement_mockup` for both pages. No product, no photo, no busy fitting page = skipped with the reason, people parked as "Nothing to write about yet". A failed mockup or an outage retries 3 times, then skips (`research_require_mockup`). `research_require_hook` (off) also asks for news, a rising trend or a feature.
Connection: any https MCP server with those tools plus `find_similar_clients`. Address = engine option `research_source_url`, sign-in = OAuth (Data sources > Connect; the site's owner approves, and the site must allow this deploy's domain as a redirect). `SELLBIRD_SOURCE_MCP_TOKEN` is no longer read.
The email, two versions. With a planned feature: the search figure, what we're putting together, the open spot and their product, [mockup], why people come, the past client, the live date, one question. Without: it opens on how many views the matching recipes get together (`match_recipes` with `group`; "and growing" only when your site says so), then shows one of them; under 1,000 views it opens on the empty spot instead. No feature or date is mentioned. Drafts from before the site could give the reach are redone by themselves once it can. Email 2 is the same product on the second page with its own picture (words alone if that mockup failed); the last asks if someone else looks after this. Greeting, sign-off and the line about why people come are options.
Features: only events whose Status column starts with planned, confirmed, booked, approved or live, 10 to 150 days away (`event_campaigns.planned_features`). "Planned (Super Bowl)" on a feature that covers more than that promises only that part. A calendar without a Status column counts as planned. A fitting feature is picked over a busier page. The Booking deadline column gives the email its time pressure ("confirming partners until December 21", or "now"); a feature whose booking has closed is never offered, and an approved first email is held if its campaign date passes before it is sent. The Search demand column is read by `searches()`: the biggest month in the last year, only when written like "'term' had 135K searches in Feb 2026".
Past clients: one per line, saved by the owner; typed numbers are stripped; a fourth part, `performed well`, adds "which performed very well" when there are no ad views to give. Ad views come live from `find_similar_clients` (your site leaves bots out) and the sentence about the client is written by code (`client_line`), which the draft must repeat word for word. Under 1,000 views, or none, the sentence has no number. MCP: brand_research (read), past_clients_propose.
Writing: one person per company, one campaign per person. Code refuses a draft that breaks the structure, has a number or link not in the facts, quotes someone, or that the Sender's gate would refuse. One rewrite, then dropped.
Mockup: the picture goes where the text says [mockup]; delete that line in the Outbox and it moves above the sign-off. `mockup_share` (100) under 100 offers it in words to the rest. Inline needs Resend. An email drafted to show it is held, never sent without it. Pictures are in data/mockups.
Raising `VERSION` and `SKIP_VERSION` in brand_research.py gives skipped companies another look. Raising `VERSION` and `READY_VERSION` redoes every ready company nobody has approved or sent to, and rejects its waiting drafts.
"Replace them" rejects waiting first emails written before this and takes those people out of their old campaigns.
Tests: copy railway/tests/test_brand_research.py into a patched tree's tests/ and run it there. The upstream suite needs `SELLBIRD_RESEARCH_REQUIRED=off`.

## Data sources (patch_data_sources.py)
Set up -> Data sources: your site (MCP), past clients, event calendars, directory pages, and product knowledge once there is some. Moved from Campaigns, Find businesses and Your company; same routes, same saved data. Set up shows each one's status. New source cards go here, with a row in `DS_ROWS`.
Scripts appended to app.js run after the first page has opened, so their top-level state must be `var`, not `let`.

## Claude errors and stricter research (patch_claude_errors.py, brand_research.py, patch_fitgate.py)
A failed Claude call logs the CLI's own reason (it prints it on stdout). A usage limit pauses calls for 15 minutes and shows on the dashboard. While the fit check can't run nobody is added, and shared mailbox domains are never companies.
Research: the product must come from the brand's own site (read one click deeper, to product pages and their share photo); news needs its year in the source and must be about that brand or product; a rise counts only from 500 impressions in four weeks. Drafts may not quote anyone, say news "just" happened, or say copycat. "Research again" also works on a company with a waiting draft, which it rejects.

Company search (patch_search.py, company_search.py): Scout rotates through product searches ("best hot sauce", "hot sauce company Canada"...) instead of repeating three, takes the brands "best" articles link to, and re-reads the saved directory pages every 7 days. Both settings are under Engine options. Test: copy railway/tests/test_company_search.py into a patched tree's tests/.

The TinyFish search key can be set in the dashboard (Set up, Sending and keys). Scout reads it at
each search, so no restart is needed (`patch_tinyfish.py`).

When no verifier answers, the address is checked with the mail server itself (`smtp_check.py`,
`patch_smtp.py`; needs port 25, so Railway Pro), and old guesses are re-checked each cycle. Both
are under Engine options.

Today is a board (`board.py`, `board.js`, `board.css`, `patch_board.py`): companies, people, products
and outreach. Dragging someone onto a product asks for a draft on the next cycle, skipping research and
address checks; it still needs approval, and it waits until the address is verified. Quiet hours stop
only sending, there is no usage cap unless `usage_cap` is on, a waiting campaign doesn't hold up
writing, there is no minimum score, and everyone reachable at a researched company gets an email of
their own. A handful of upstream tests assert the old rules and fail on purpose (`test_send_window`,
`test_sending_held`, `test_prospecting_stall`, `test_security_defaults`). Offers and campaigns are
under Engine options.

Agent tools for people and sequences (`agent_tools.py`, `patch_agent_tools.py`): `products_list`,
`person_match`, `outreach_get`, `sequence_write`, `sequence_update`, `person_add`, `person_update` and
`email_check`. Every email an agent writes waits for approval, on autopilot too. The agent can't touch
consent, opt-outs or status, and can't change an email or address once something is approved or sent.

When an address doesn't exist, `smtp_check.other_formats` asks the same mail server about the other
usual formats (at most a handful, in one connection), a colleague's proven format first, never one
that could be somebody else's. New people get this at once; everyone guessed or invalid gets it in
one full pass (raise `FULL_PASS` in `smtp_check.py` to repeat it), then per cycle. The log line says
why servers gave no answer.
