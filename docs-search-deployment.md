# Fresh AI Engine 0.8.2 – source overlay
Back up the deployed files, .env and database; compare the deployed baseline (including any manually applied 0.8.1 billing patch) with this source. Overlay contains the reviewed affected files and the existing chat-usage helper, no .env, virtualenv, database or hosting configuration. Requires the existing Engine 0.8.x application and requirements. Existing 0.8.1 accounting overlay changes are integrated. The normal create_all initialization creates missing additive cost tables; no destructive migration. Before enabling search, verify normal model API, customer billing and admin usage on staging. Set in Engine .env (do not replace file):
```ini
SEARCH_ENABLED=true
SEARCH_PROVIDER=deepseek
DEEPSEEK_SEARCH_API_KEY=YOUR_KEY
SEARCH_BRAVE_ENABLED=false
SEARCH_AUTO_MAX_COST_USD=0.05
SEARCH_CUSTOMER_CONNECTORS=
```
For Advisor/customer search, add approved existing connector UUIDs (comma-separated) to SEARCH_CUSTOMER_CONNECTORS. Dedicated trusted Chat key is automatically authorized; other generic internal keys are not authorized. Keep Brave off. Restart Passenger. Verify /v1/health search.contract=1 and enabled=true. Then deploy Chat 0.6.3, enable standalone/Advisor search in its existing registry, and enable the site switch. Real provider calls have not been performed in CI; test synthetic public queries, check source quality, budget, credits and privacy/retention rights. No provider credentials in Chat. Rollback: disable search first, restore backed-up source if needed; retain additive accounting tables and historical data. Automatic search routing initially deterministic, not a fully semantic planner. DeepSeek standalone results lack structured product image/price/stock.

0.8.3: exact public root domains are safe search targets; reject unrelated domains before model synthesis, preserve request cost even if results are filtered. URL paths, credentials, query tokens and sensitive prompts remain blocked. No direct arbitrary page fetch added.

0.8.4: automatic named-entity and factual lookup, Czech-language source filtering, historical assistant claims not evidence. Unapproved customer chat.auto can answer without external search; explicit search.web remains denied. Optional SEARCH_CUSTOMER_CONNECTORS=* permits search for all active billed customer connectors, only if explicitly set by administrator; default remains unchanged. This is a bounded heuristic, not general semantic tool planning.

Exact identified websites may be read directly through the Engine's bounded public homepage reader before paid search. Public DNS pinned, HTTPS only, root path only, maximum 450 kB, one same-domain root redirect, no login cookies or JavaScript; failed/blocked page falls back to one existing provider search. No third-party model call to interpret empty source evidence. A public homepage is not a full website crawler. Profile-only app records remain local.


0.8.5: natural public discovery and bounded user-only contextual refinements for local services and concrete offers. A local article is not sufficient local service evidence. No extra model call, no automatic retry, no change to connector permissions/billing. Historical turns are filtered for sensitive data, limited to a recent public search anchor and related refinements. Still a bounded heuristic, not a general semantic planner. Deploy together with Chat 0.6.6; run real Advisor and Chat acceptance after CI.


0.8.6: explicit category selection and location replacement, focused public query with existing budget, correction of previous bad results. Filter candidate evidence on selected category/location before synthesis; provider cost still recorded. No multi-search or new model call. Bounded Czech language rules; live acceptance still required.


8.12.2026 branch: general service delegation intent and related user-only context, real service-product evidence to suppress external lookup; 2–3 relevant choices only when available, direct advice otherwise. No new paid step, no billing changes, no release version bump before coordinated merge.


## Live diagnostics 0.8.9
The existing diagnostic share URL now reads current job data, not a stored snapshot. Access is still revocable and expires after 24 h; every branch independently limits results to the most recent 24 h, with bounded pagination. Overview is the default, with jobs/search/errors/job/configuration/files selectors. Search observation is stored during execution in the routing decision, including reason, intent signals, public evidence, count of excluded results and correlation UUID when supplied. No raw query, private prompt, output, full context or credentials in shared diagnostics. Existing app-local activity and final Chat-rendered answer are not yet reported; test-only capture and app-local telemetry are follow-up work. Old jobs may have only legacy search summary. No DB migration, no billing change. Existing share token works until expiry. Admin can copy the token again in the same authenticated browser session. ZIP generated only on explicit request.

The search branch includes non-search operations with an observation (disabled/unavailable search). Engine output reference identifiers and length are recorded without storing output text; these are not the final UI cards.


## Central diagnostic manifest 0.8.11
One existing Engine superadmin link; overview lists sections. `connections` reads public registered Chat sources and paired Advisor site registry (existing FRESH_CHAT_REPORTING_SECRET = Chat CHAT_REPORTING_SECRET); also counts active Fresh Key app bindings. `events` joins bounded local app reports and Chat renderer metadata; `advisor_runs` includes local failures and pending requests; `job` joins by Engine UUID. `tests` is available only on a share explicitly generated with include_test=1, and Chat records text only for explicit administrator /diag turns; no customer conversation bulk export. Use synthetic/public tests only; masking is best effort. A new token revokes old one; test scope never added via query string. Generic `POST /v1/diagnostics/events` uses existing active app-bound connector Bearer key (no paid call, no credit requirement). Body: event_id UUID, kind lookup/read/write/render/sync/error/task/health, status started/completed/failed/unknown/skipped, optional request_id/job_id UUID, duration_ms, item_count, error_category code, version. No raw text, secret, application name, or arbitrary payload; app derived from binding. Idempotent per connector and event UUID. Existing application-local activity is only visible after the app integrates this API; Engine jobs already visible. Base metadata creates the additive table on start. 24h read window, prune on ingestion; Chat prune on capture/read. No search intelligence or billing change. Deploy Engine then Chat then WP plugin.

Generic event job_id is accepted only when billed by the same connector; max 10,000 retained events per connector per 24 h. The Engine additionally removes test text at its own relay boundary. For marked test searches only, the actual safe outbound query is returned transiently to the same client and captured in its short-retention test record, never in the durable Engine routing trace. Exact query is unavailable for skipped/unsafe searches and other clients.
