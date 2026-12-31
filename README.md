<p align="center">
  <img src="docs/assets/readme/header.svg" alt="Lô! · LoScraper" width="1100" />
</p>

<p align="center">
  <img src="docs/assets/readme/python.svg" alt="Python" width="138" />
  <img src="docs/assets/readme/postgresql.svg" alt="PostgreSQL" width="138" />
  <img src="docs/assets/readme/githubactions.svg" alt="GitHub Actions" width="138" />
</p>

<p align="center">
  <a href="#try-website-collection">Pilot</a> ·
  <a href="#source-coverage">Sources</a> ·
  <a href="#validate-changes">Tests</a> ·
  <a href="#release-guide">Release</a> ·
  <a href="https://www.lodiscover.com/">Lô website</a>
</p>

# Lô! · Scraper

LoScraper collects and verifies events and recently mentioned places for **What’s Trending** in **Ho Chi Minh City, Hanoi and Da Nang**.

## Try website collection

With Python and Chrome installed, run this local pilot from the repository root. It checks up to **five detail pages per source** without provider credentials or database writes.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
LO_BROWSER_CHANNEL=chrome .venv/bin/python -m trending \
  --browser --pilot --limit 5
```

For HTTP-only collection, omit `--browser`. Sources that require a browser will be skipped. Keep receipts, screenshots and demos in the ignored `pilot-output/` directory.

<details>
<summary><strong>Try two sources in Hanoi</strong></summary>

```sh
LO_BROWSER_CHANNEL=chrome .venv/bin/python -m trending \
  --browser --pilot --city hanoi --sources hanoigrapevine,vnexpress --limit 5
```

</details>

Use the [teammate guide](docs/teammate-setup.md) to set up an isolated database, import verified records and open the app. Imports and provider collection require explicit flags.

## From source to screen

**Collect → Normalize → Validate → Upsert → Serve through Encore → Display in LoApp**

Candidates retain their original sources, location evidence, dates, and verification timestamps. Stable IDs preserve valid records across reruns. The feed applies a seven-day window, removes expired evidence, and keeps external popularity separate from Lô ratings.

Built with Python, Requests, Beautiful Soup, Playwright, psycopg, PostgreSQL and GitHub Actions. See [pinned dependencies](requirements.txt).

## Source coverage

| Source | Focus |
|---|---|
| Vietnam Nightlife | Nightlife venues and recurring schedules. |
| Ticketbox | Ticketed events, workshops, and individual sessions. |
| Hanoi Grapevine | Exhibitions, performances, and cultural experiences. |
| Danang Fantasticity | Official local events and activities. |
| VnExpress | Food destinations with recent dated evidence. |
| TicketGo | Performances and workshops with resolvable schedules. |

Optional sources include **Life of Da Nang, Saigoneer and Visit HCMC**. Image reuse requires [permission](docs/image-permissions.md). Cards without approved photos use neutral placeholders.

## Current status

| Path | State |
|---|---|
| Six websites → local database → trending UI | Passed bounded end-to-end validation. |
| SerpAPI discovery | Implemented with verified included-usage checks and persistent quotas. |
| Bright Data social collection | Billing access resolved; publication disabled after an unsuccessful quality pilot. |
| Apify | Researched alternative; no Actor integration or automatic fallback. |
| Daily GitHub collection | Workflow implemented; scheduling disabled pending rollout. |

**No additional spending is authorized.** Optional providers stop when free capacity cannot be verified. An API key alone does not authorize spending. See the [dated status matrix](docs/tool-status.md) and [provider fallbacks](docs/provider-fallbacks.md). Website collection works independently of paid APIs.

The [collection schedule](docs/collection-schedule.md) specifies full runs on **Tuesdays and Fridays at 06:00 Vietnam time** from 1 December 2026, with existing website checks on other days. Leave `TRENDING_SCHEDULE_ENABLED` unset or false during onboarding. Manual workflow validation requires the workflow on the default branch.

## Validate changes

```sh
.venv/bin/python -m unittest discover -s tests -v
```

Every PR and push to `main` runs the offline suite and a PostgreSQL 16 writer check. The writer check uses session-local tables for withdrawals, rollback and run receipts. It requires no repository secrets.

**Use a disposable loopback database for destructive tests.** Keep preview and shared databases separate.

<details>
<summary><strong>Run the writer checks and private backend tests</strong></summary>

For the writer check, use a disposable database named `lo_trending_test` and run `LO_TEST_POSTGRES_PORT=5432 python -m unittest -v scripts.check_postgres_writer.WriterChecks`.

Before release, run `python scripts/ci_tests.py --postgres` with the private backend checkout and disposable test database. This checks the actual migrations and feed SQL that public CI cannot access. See the [full test setup](docs/teammate-setup.md#8-run-checks-and-interpret-the-results) for persistence tests, browser suites and prerequisites.

</details>

## Documentation

| Guide | What it covers |
|---|---|
| [Teammate setup](docs/teammate-setup.md) · [Environment example](.env.example) | Dependencies, local database, startup and troubleshooting. Keep secrets in ignored files or Actions secrets. |
| [Pipeline diagram](docs/trending.md) · [Workflow PowerPoint and PDF](https://github.com/khanh19/LoScraper/blob/e3f05993de9d1bc89cfd0959a5f74a18d74e70f9/docs/presentations/README.md) | Collection, validation, quotas, refresh and rollout. |
| [Operator health](docs/reliability.md) · [Tool status](docs/tool-status.md) | Migration order, recovery, test evidence and blockers. |
| [Discovery journey](docs/discovery-journey.md) · [App walkthrough](https://github.com/khanh19/LoScraper/blob/e3f05993de9d1bc89cfd0959a5f74a18d74e70f9/docs/demo.md) | City filters, API results, venue navigation and screenshots. |
| [Coverage and imagery](docs/coverage-followup.md) · [Multimodal discovery](docs/multimodal-discovery.md) | Setup, dependencies, validation and limitations. |

## Release guide

Verify the target before writing. Production uses a dedicated writer. Keep the Friday inbox and push settings independent of collection.

### Staging write protection

<details>
<summary><strong>Check the staging target and rehearse the refresh</strong></summary>

Before the first manual write, use the read-only `check-staging` action.
Compare the reported connection fingerprint with the approved collector login
for the database serving Encore staging. Confirm the project independently.
Set the repository variable `TRENDING_STAGING_TARGET_SHA256` to that fingerprint.
Repeat `check-staging` to verify the pin. If it fails after a credential change,
verify the project and role independently before replacing the pin.
It covers the login as well as the host, port and database. It is distinct from
the scheduled writer's pin. Leave it unset to block manual staging writes.

A matching pin only verifies the destination. Before the first hosted refresh,
verify the empty-manifest and attribution regressions from #30 and #35 on the
combined candidate, using the disposable database checks from #33. Replay one
event per city twice and confirm stable IDs, image permissions and source URLs.
If a refresh changes unrelated grants, stop publication and restore the
affected batch from the pre-run snapshot. Keep the hourly reminder owner and
both Friday notification settings independent of the collector.

Both full and refresh runs verify TLS, grants and the expected target before
collection. The writer checks the fingerprint again on reconnect. Leave the
scheduled workflow disabled during the transition. If the target changes, stop
writes and repeat the read-only comparison before replacing the pin.

</details>

### Prepare public launch content

<details>
<summary><strong>Build and review the release package</strong></summary>

Run `node scripts/public-release.cjs reviewed.json > candidate.json` outside the
tracked tree or redirect to a protected temporary directory. Review the output and
record its SHA-256 in the release decision. A checksum proves file identity only.
Khánh must approve the exact package, including venue identity, rights, links,
dates and any session changes. Never export a table or send a database URL.

The input has two arrays, `events` and `venues`. See the field examples in
`scripts/public-release.test.cjs`. Use a single upcoming session per verified
web event. Hold multi-session or conflicting records for review. Event cards
without approved assets use the editorial layout. Do not add engagement metrics.
The pinned three Plans and twelve photos are candidates for review. Renew the
evidence and hashes together when stale. An empty pair of arrays is useful for
a Plans rehearsal only. It cannot qualify a release.

</details>

### Production discovery writer

<details>
<summary><strong>Verify permissions, rehearse locally and run a city canary</strong></summary>

`trending-production.yml` uses the production GitHub environment, its dedicated
`TRENDING_PRODUCTION_DATABASE_URL` and `TRENDING_PRODUCTION_DATABASE_ROOT_CA`
secrets, and an independently approved `TRENDING_PRODUCTION_TARGET_SHA256` pin.
The connection must name the approved Supabase project (`ohrlderlzycrpoesdywr`)
and a restricted writer login. Use a TLS-verified direct connection or the
project's session pooler. The production database must already have the reviewed
backend schema and writer grants. Never reuse the staging or legacy secret.

On the reviewed default branch, `inspect` verifies the exact connection and SQL
permissions without writing. Enable `TRENDING_PRODUCTION_PUBLISH_ENABLED` only
after verifying the project, schema, reader, restore and approved target pin.
Use manual `full` for a bounded city canary, repeat it to verify stable IDs, then
check the hosted feed and its photo grants. Enable
`TRENDING_PRODUCTION_SCHEDULE_ENABLED` only after the canary passes. Full discovery
runs at 06:00 Vietnam time on Tuesdays and Fridays, existing-event rechecks on the
other five days. Both flags are disabled unless explicitly set to `true`.

The production workflow uses website adapters and verified publisher evidence;
no test fixture, local review package, or pilot is imported. The legacy
`scrape-events.yml` produces review artifacts only; the destructive replacement
import remains available exclusively on a local PostgreSQL connection. All remote
`Store` writers now require a TLS-verified connection and target pin. The production
project also requires explicit production website-writer mode, so a staging job
cannot write there even if configured with a production URL and pin. Stop the
production publication flag and scheduled flag immediately if any target, data,
image, or coverage check fails. The Friday inbox and push workers are independent.

Before setting the production pin, use the independently verified project's
restricted writer connection and trust bundle from the protected shell. Omit any
existing pin only for this read-only fingerprint discovery command:

```sh
env -u LO_DISCOVERY_DATABASE_TARGET python -m trending.coverage \
  --require-verified-tls --check-collector-writes
```

Compare the endpoint and database identity with the backend's independently
verified production binding. Record the printed SHA-256 as the approved production
pin, then repeat the check with `--require-target-match`. For local rehearsal, set
`DATABASE_URL` to a fresh disposable local database with the reviewed backend
schema, never the production URL, and run the current publisher adapter:

```sh
python -m trending --browser --sources ticketbox --city hanoi --limit 1 --write-db
```

Run it twice against the same isolated database; compare item/observation IDs,
source URLs, times, credits and grants. Repeat for HCMC and Da Nang. The release
canary must also be verified by the backend reader. In production, run manual mode
`full` for one city at a time only after the protected production environment gate
is approved. The `full` mode may accept multiple legitimate events, so treat the
job receipts as the complete batch to review.

</details>

<details>
<summary><strong>Legacy nightlife importer</strong></summary>

`run.sh`, `lo_scrape_club_trending_events.py`, and `.github/workflows/scrape-events.yml` belong to the older external-events pipeline. Its `--write-db` calls `replace_external_events`, replacing prior rows for that source. It does not populate the new discovery feed.

The legacy workflow was last observed as `disabled_inactivity`. Use the isolated teammate guide for the new feed rather than running the replacement importer or a broad shared-database migration.

</details>

## The Lô repositories

| Repository | Responsibility |
|---|---|
| [LoApp](https://github.com/khanh19/LoApp) | Expo app, Discover, search and navigation. |
| [LoAppBackend](https://github.com/khanh19/LoAppBackend) | Encore APIs, identity, venues, Plans and PostgreSQL access. |
| **LoScraper** · you are here | Website collection, evidence validation and ingestion. |
