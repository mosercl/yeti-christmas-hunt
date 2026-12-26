# Private gameplay analytics — prelaunch review, live game unchanged

The existing public site remains at https://christmas.cruisinwithclint.com/. No domain, QR, clue, scoring, sound or safety change is needed. The collector endpoint in analytics-config.js is configured for the production Worker.

## Deployment and rollback (December 18, 2026)

Cloudflare staging and locked production Workers and D1 databases have been provisioned. Production GAME_ORIGIN is https://christmas.cruisinwithclint.com following owner authorization. DNS remains unchanged. The owner has created the encrypted ADMIN_PASSWORD secret. The hosted staging endpoint is https://moser-hunt-analytics-staging.clint-moser.workers.dev/events and the intended production endpoint is https://moser-hunt-analytics.clint-moser.workers.dev/events. The production dashboard is https://moser-hunt-analytics.clint-moser.workers.dev/dashboard (admin).

After explicit publication approval only: confirm the repository base is current, update the intended production Worker GAME_ORIGIN to https://christmas.cruisinwithclint.com, run prepare-analytics-season.mjs with the production collector URL, regenerate and check the manifest, review the diff, and publish the approved files together. Verify the live domain and CNAME are unchanged; smoke test the live release without adding synthetic data to the production database. Production starts with an empty database; do not seed synthetic records. If a rollback is necessary, blank the frontend endpoint and regenerate its cache; also set GAME_ORIGIN back to https://disabled.invalid.

## Data model and privacy
- Anonymous count enabled by default when an endpoint is configured. A collapsed privacy notice and opt-out are available during gameplay; no prompt or click is required. Opting out has no effect on gameplay. Global Privacy Control and Do Not Track override the default, and existing explicit opt-outs are preserved.
- One random UUID per measured game attempt, not per device/person; starts and finishes only, with season, edition, game and Utah calendar date. Completions include an elapsed duration rounded to minutes (including pauses, capped at 24 hours) and normalized star percentage for teens/adults. Kids bonus is separated from the main game.
- No names, answers, secret words, typed inputs, exact location, user agent, fingerprint, advertising cookies or cross-site identifier are deliberately collected or stored by this app. The transport provider receives ordinary connection metadata, including IP addresses; this implementation does not record those in D1, and Worker observability is disabled. Review the provider's own processing and applicable privacy requirements before enabling, especially for a game used by children. The site does not request parental consent. Before activation, confirm the provider processing and notice satisfy applicable child-privacy requirements for narrowly scoped internal analytics; see FTC COPPA FAQ section I, especially the internal operations analytics exception. No behavioral advertising or profiling is permitted.
- Events queue in local storage, survive navigation/reload and sync when the page reconnects or is revisited. Retry uses the same ID: SQLite's primary key (attempt ID, event kind) makes delivery idempotent. No service worker background-sync assumption. Queue limit: 500 unsent events, expiry 30 days. Browser clearing/eviction, never reopening, storage disabled, blocked transport, opting out, or quotas can mean events are lost. Opting out discards pending events, not those already received. An in-flight request may already have reached the server.
- Existing started/finished games are not retrospectively recorded. Explicit restart is a new attempt; switching hunts/resuming a tracked attempt is not. Yeti Says starts when round 1 starts and finishes on all five rounds completed. Abandoning it leaves an incomplete attempt.
- No unique-player count: one phone may be shared, and a person may play several times. No inferred visitor demographics. Counts are measured attempts, not individual people; privacy preferences, blockers and lost events may reduce coverage. Public collection endpoint is inherently susceptible to fabricated submissions; CORS, strict schema, request limit, validation and idempotency reduce accidental or malformed traffic but do not prove human players. Owners should watch for abuse.
- Reports require server-side HTTP Basic authentication over HTTPS using a strong random owner password as a Worker secret. No password or database credential goes into GitHub Pages. Dashboard returns no-store, noindex, CSP, and only aggregated data. No production records are used in tests or preview.

## Provisioning (only after user authorization)

Use a Cloudflare account on the Workers Free plan and a D1 database. Verify current plan limits, account access, and any terms before enabling. The Free plan currently has 100,000 Worker requests/day, D1 100,000 row writes/day and 5 million row reads/day, with usage limits; do not upgrade without approval.
1. In tools/analytics-backend, install/use an official current Wrangler CLI; authenticate to the owner's Cloudflare account.
2. **Staging before production:** create a separate staging D1 database named `moser-hunt-analytics-staging`; fill in its identifier in `wrangler.staging.toml`. Install the same schema using `npx wrangler d1 execute moser-hunt-analytics-staging --remote --file=schema.sql --config wrangler.staging.toml`; set a unique staging secret with `npx wrangler secret put ADMIN_PASSWORD --config wrangler.staging.toml`. Deploy only this isolated test Worker first with `npx wrangler deploy --config wrangler.staging.toml`. It allows the explicitly configured staging origin (default http://localhost:8000) and never shares the production database. Use a temporary copy of the game and a staging HTTPS /events endpoint to test actual hosted collection, dashboard authentication, reconnect and mobile behavior. Never point the live game at staging. The production collector stays disabled until approval.
3. After staging verification, run `npx wrangler d1 create moser-hunt-analytics` and place the returned database ID into wrangler.toml. Database ID is not the admin password.
4. Apply schema: `npx wrangler d1 execute moser-hunt-analytics --remote --file=schema.sql`.
5. Set a unique ASCII random password (at least 24 characters, recommended 32+) with `npx wrangler secret put ADMIN_PASSWORD`; enter it securely in the prompt, not source code, command history, or chat. Deploy worker using `npx wrangler deploy` only when authorized. Verify the resulting HTTPS origin and /dashboard (wrong/no password must fail). Username is admin; password is your secret.
6. Smoke test /events from the permitted origin using disposable test events in a test database, including lost-ack replay and a network interruption. Do not seed synthetic data in the production database. Ensure dashboard aggregation reports test cases correctly.
7. Configure the actual HTTPS /events URL using `node tools/prepare-analytics-season.mjs . 2026 original https://YOUR-WORKER.workers.dev/events` from the repo root. Verify config, cache, existing CNAME, and full tests. Keep `workers_dev` HTTPS endpoint separate; never repoint QR/domain.
8. Test a staged copy on real mobile Safari and Chrome, including default counting, an opt-out, re-enabling, offline gameplay, close/reopen/reconnect, one complete attempt per hunt, and private login. Only publish approved website files together after these gates pass. The independent Cloudflare backend is deployed. The owner authorized production rollout; physical iPhone gameplay remains unverified.

The collector code has no persistent provider logging configured. Review the provider settings, usage dashboard and data retention at deployment. D1 records remain until the owner deletes them; retaining records across seasons enables comparisons. The owner may delete a season with a reviewed, parameterized database operation when no longer needed. Do not share credentials.

## Seasonal editor handoff

The current Christmas Hunt Studio is not part of the fetched public game files. A compatible export can overwrite index.html/game.js/echo.js; use the supplied adapter after copying its generated files into a clean review checkout:
`node tools/prepare-analytics-season.mjs . 2027 frost https://YOUR-WORKER.workers.dev/events`
Alternatively pass a complete exported checkout path instead of ".". It preserves compatible analytics hooks or restores them from known anchors, configures the year and edition, refuses a changed CNAME, and regenerates sw.js. It fails rather than silently accepting incompatible engine layouts. Use a new year each season and a new edition slug when clues or scoring change; use a new game progress key for incompatible clues as described in OFFLINE.md. The old queue retains the event's original season and edition.
Do not publish a changed edition without reviewing the exported files, running all tests, and checking the analytics config and cache. This is a tested post-export bridge, not a modification to the standalone visual editor itself.

## Repeat tests

Node 24+ (SQLite built-in), Python 3 and Chromium/Playwright for full browser checks:
```
node tools/update-offline-cache.mjs --check
node tests/test_analytics.mjs
node tests/test_analytics_http.mjs
node tests/test_analytics_editor.mjs
node tests/test_offline_simulated.mjs
python tests/test_analytics_changed_season.py
python tests/test_offline.py --chromium /path/to/working/chromium
python tests/test_offline.py --chromium /path/to/working/chromium --analytics
```
The optional real-browser analytics run uses the same Worker handler over a separate disposable loopback HTTPS-independent HTTP collector with SQLite (no production data). It exercises game UI, offline storage and trusted browser network transitions, a deliberately lost write acknowledgment, and changed-season counts and scoring. Mobile viewport/touch emulation is not physical iOS Safari.

The Worker tests use its real request handler and an in-memory SQLite adapter, not a live D1 account. The HTTP suite also starts a real loopback HTTP server and validates concurrent duplicate delivery, staging isolation, status handling and authenticated report responses. The simulated game regression runs the real game scripts and service worker against a DOM/network simulator; it does not replace physical browser or hosted backend verification.

For a review patch, start with the exact fetched repository version and run `git apply --check Yeti-Analytics-Proposed.patch` before applying. Never apply over conflicting seasonal updates; reconcile and retest.

## Private CSV export (December 26 review proposal)

After approval and deployment, use the private dashboard's **Export anonymous
results** section. Select a season and/or game; blank selects all. The form
uses same-origin GET `/dashboard.csv?season=2026&game=teen`. Both the dashboard
and CSV require the same existing HTTP Basic owner credentials; never put
credentials into a URL. Export supports only GET, rejects unknown or repeated
parameters, accepts four ASCII digits for season and the five existing game
slugs, and binds filters to SQLite. No public CORS access is added. Responses
are non-cached; CSV is an attachment, UTF-8 with BOM and CRLF, and noindex.
The UTC generation timestamp appears in the filename and
`X-Report-Generated-At` header. It is the export time, not an event receipt
time or a historical as-of filter. A valid filter with no matching rows
returns only the header.

The stable CSV columns are:

| Column | Meaning |
| --- | --- |
| season, edition, game, start_date | Original attempt cohort; date is Utah calendar start date (ISO YYYY-MM-DD), not upload or finish date. |
| starts, finishes | Matched anonymous starts and completions; orphan or mismatched finishes do not count until a matching start exists. |
| elapsed_count, elapsed_seconds_sum | Number of matched finishes with duration and total rounded elapsed seconds. |
| score_count, score_sum | Number of matched finishes with normalized star percentage and total percentage points (0–100 per scored finish). Only teens/adults have scores. |
| avg_seconds, avg_score | Arithmetic averages among records with a value; empty when undefined, numeric 0 when genuinely zero. |

Aggregate rates = sum(finishes) / sum(starts), weighted elapsed minutes =
sum(elapsed_seconds_sum) / sum(elapsed_count) / 60, weighted score =
sum(score_sum) / sum(score_count) (0–100 points). Do not average daily means.
Kids bonus is a separate game; exclude it from primary game totals. No row
contains IDs, event-level rows, individual answers, personal details or
credentials. CSV text is quoted with quotes doubled; text that could be
interpreted as an Excel formula is apostrophe-prefixed (including a valid
edition beginning with a hyphen). Import season as a whole number, edition
and game as text, start_date as a date, and all remaining columns as numbers;
retain the exported edition spelling consistently in filters.

**Coverage and late submissions:** 2026 was measured for only part of the
season. Record the actual activation/configuration and operating dates from
your release/display records, not the first date with an event. Older or
opted-out games were never reconstructed; absent rows are not evidence that
nobody played. Compare matching dates within confirmed measurement windows,
consider edition/scoring changes, and label every result as measured attempts.
The client retries queued records for up to 30 days and the server rejects
event dates more than 32 days old. A finish can have a later day than its
start and may arrive before the start. A still-resumable old attempt can
complete later; no guaranteed settlement date exists. Re-export all seasons
and games after the season and again 32+ days after the last active play date,
then as needed. Preserve dated exports privately if desired, but replace the
previous dataset when refreshing a workbook: never append overlapping
snapshots or infer receipt dates. This unchanged schema has no receipt
timestamp or per-clue data. Do not backfill, retime, reset or delete history
to make comparison easier.

**Local review:** run `node tests/test_analytics_csv.mjs` (Node 24+), plus
`node tests/test_analytics.mjs` and `node tests/test_analytics_http.mjs`.
For an optional actual Chromium form/download test, install Playwright and
provide an existing working browser executable, then run
`CSV_BROWSER=1 CHROMIUM=/path/to/chromium node tests/test_analytics_csv.mjs`.
Optional `PREVIEW_DIR=/path/to/output` writes a synthetic CSV and HTML
preview; never use production records/credentials in tests. Only the Worker
needs deployment for export; no schema migration, D1 data write, public game
change, cache regeneration, QR/domain change, or frontend redeploy is needed.
Review the patch against the current repository before applying. Obtain
explicit owner approval before any repository write or deployment. Test
the approved Worker against isolated staging D1 first, then deploy to the
existing production Worker without touching its existing binding or data.
Verify HTTPS credentials, filters, download and response headers with the
owner; do not seed production. Roll back this feature by restoring the
previous Worker code only (do not roll back/delete D1 or disable collection).
