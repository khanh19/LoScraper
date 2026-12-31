# Weekly Discover workbook

Weekly Discover collection reads the city tabs at runtime and retains their
original row IDs. In the restricted Drive configuration it also reads filled
Human Curated slots. Address-only entries stay held until a reviewer attaches
a public source. The job fetches workbook sources first and carries prior
checks into the fresh phase. A publisher result still needs exact-branch,
theme and photo review.

A city and theme can use fresh search once every workbook lead has a current
exact-branch decision recorded in Results. The job prioritizes up to three
eligible lists closest to ten and leaves unreviewed workbook leads in the
weekly queue. It checks up to 15 workbook sources and 15 fresh sources.
Incomplete themes retain the last approved edition only while its evidence
remains current.

The sync writes current rows to **LoScraper Results** and one record per
GitHub run to **LoScraper Runs**. The job reads the existing keys before any
write and uses fixed row positions. In the restricted configuration, the
source job writes directly to the workbook in the same run. Without a private
bundle, rerun the failed sync job to reuse the city-source artifact. Keep the Results and Runs tabs
under a single writer and leave the city tabs available for manual curation.
The job checks destination grid capacity before writing. It extends rows or
columns only in Results and Runs, leaving the city tabs and Human Curated
available for manual entries.
The sync records stable result IDs, original row IDs, source links, check dates,
and reasons for holds. It pins the source manifest digest. Without a private
bundle, these records are also available as `discover-review-intake`. Use that review queue to record exact branch and licensing
decisions before feeding candidates into the weekly batch compiler.

## Enable the job

Configure `DISCOVER_SHEET_ID`, `DISCOVER_SHEETS_PROVIDER`,
`DISCOVER_SHEETS_SERVICE_ACCOUNT`, and `DISCOVER_SHEETS_ALLOWED_HOSTS`
(repository variables). Specify one reviewed publisher hostname per line.
The service account needs workbook editor access, and the workload identity
provider must restrict token exchange to the LoScraper default branch.
GitHub Actions requests a short-lived token for Google Sheets.

After the workflow is on the default branch, set `DISCOVER_SHEETS_ENABLED`
to `true` and dispatch **Weekly Discover workbook**. Confirm both jobs pass,
then rerun only the sync job and compare the run key and result keys.
The workflow replaces the older scheduled lead collection while enabled.
The older workflow remains available for targeted manual searches.

`DISCOVER_SHEETS_FRESH_SEARCH_ENABLED` enables fresh SerpApi queries using
the existing included quota and reserve, with public news RSS as a fallback.
Quota deferrals produce an OpenAI
fallback plan in the artifact. Execute it on the canonical accounting host.
The GitHub runner has no paid OpenAI or Apify credential and no access to
the canonical spend ledger. Use the capped local provider workflows for
Apify TikTok discovery and approved Bright Data retrieval. The workbook
does not publish to production or modify the What's Trending scheduler.

`DISCOVER_SHEETS_PRIORITY_THEMES` optionally accepts one approved `city:theme`
pair per line. The source queue gives these themes first access to their
city's slots and still checks each distinct publisher link once per city.
When a link supports several rows, writeback retains the original row IDs.
Leave the variable empty to rotate across the full workbook.

A targeted search can use shorter local keywords for TikTok and an additional
city-specific hashtag for Instagram. These are search terms in the theme catalog.
The original post, exact venue, and photo reuse rights still need verification
before the result can enter a ranked list.

The first delivery cycle uses:

```text
hanoi:restaurants-6
danang:restaurants-7
hcmc:hcmc-2
```

These pairs can also be passed as repeated `--priority` options to the local
`prepare` and source collection commands. They prioritize both the workbook
source queue and fresh website and social queries under the same limits. Theme fit, branch
identity, photo rights and publication approval still require their own evidence.

## Assemble the weekly review

The review reads a directory containing:

- `themes/<city>__<theme>.json` with reviewed candidates for each city and theme.
- `plans.json` with reviewed Plans, and `photo-holds.json` with current holds.
- `photos/` with the reviewed photos named by SHA-256.
- `previous-approved.json` when there is an earlier approved batch. Set
  `DISCOVER_APPROVED_BATCH_SHA256` to the digest from its approval record.
- Optional `venue-decisions.json` with reviewed branch-theme decisions.
  The workbook rechecks each distinct photo once and writes current outcomes
  to Results by `city|theme|venue`. The Results row and review artifact include
  the branch address, theme evidence link, display and original image links,
  attribution, license, review dates, workbook lead IDs, and the decision reason.
  Use `status: "held"` and a specific reason for an exact branch with missing
  evidence. Photo fields can be omitted for a hold. Once verified, write the
  same branch and theme ID so the existing result row is updated.
  A review older than 30 days becomes a hold on that same row. The sync keeps
  checking current decisions and retains the older source and photo links for
  follow-up.

For a list close to ten, pass the reviewed decision file with `--branch-decisions`
when running `trending.live_discovery_collect --execute --news-fallback` with a
city and theme or a weekly priority. The free fallback checks up to three
held branches by recorded name and address before the general publisher query.
The exact-branch queries use no SerpApi searches. Review any new links before
accepting a branch or photo.

Pack the reviewed directory and save the digest printed by the command:

```bash
python -m trending.live_discovery_evidence_bundle pack reviewed-evidence weekly-reviewed-evidence.zip
```

Upload a new ZIP to a restricted Drive location for each batch and give
`DISCOVER_SHEETS_SERVICE_ACCOUNT` Reader access to that file. Enable the Google
Drive API in the workload identity project. Set `DISCOVER_REVIEW_FILE_ID` to
the Drive file ID and `DISCOVER_REVIEW_BUNDLE_SHA256` to the exact ZIP digest.
GitHub Actions uses a short-lived, read-only Drive token restricted by the
file's permissions. Intake checks the ZIP digest, the allowed filenames, and
the bytes of each included photo before assembling a review. `unpack` accepts
a saved ZIP, a new output directory, and `--sha256` to reproduce intake locally.

In private mode, reviewed workbook outcomes go to the Results tab and GitHub
publishes only `discover-private-review-receipt` with digests and aggregate
counts for the batch. Inspect the restricted ZIP and rerun the review locally
for the full evidence or failure details. For evidence already suitable for
public access, the alternative is `DISCOVER_REVIEW_EVIDENCE_RUN`, a
same-repository Actions run with a `discover-reviewed-evidence` artifact.
The Drive file takes precedence when both inputs are configured.

The weekly review also looks for original photo pages for up to six held
branches using public Flickr and Wikimedia Commons search. Flickr includes
CC BY and CC BY-SA results under both 2.0 and 4.0, plus CC0. Branches shared
across several themes share the same searches. Each provider tries the full
branch address first, then the venue name and city when that returns no hits.
The queue rotates weekly across the three cities, and a provider failure
defers its remaining requests. The local review command writes `photo-leads.json`. The legacy public
artifact includes it in `discover-weekly-review`.
The links still need exact-branch identification, a file-level reuse grant,
attribution and a live image check before they can enter an approved batch.

The Monday job builds the digest-pinned review packet, checks live photo
bytes, and attaches the result even when an audit finds a gap. The previous
batch check uses current evidence and reports retention, a needed live
recheck, or a needed withdrawal decision for each list. One failed image
does not invalidate an unaffected list when the complete prior audit covers
its exact photos. A proposed replacement suppresses retention review only
after its own photos pass the live audit. The batch report includes the
venue IDs that need a photo recheck. Publication still requires every photo
in the candidate batch to pass. Review those findings with Stephen.
Use `DISCOVER_PHOTO_HOSTS` for explicitly reviewed public photo delivery hosts.
The review job uses read access to repository artifacts and has no database
publication step.

## Instagram hashtag collection on the accounting host

Run the weekly source collector with Instagram enabled from the host that already
has `OPENAI_DATABASE_URL` pointing to the canonical local ledger and
`APIFY_API_KEY` available through its environment:

```sh
python -m trending.live_discovery_collect --execute --instagram-hashtags \
  --output /private/path/discover-weekly-leads.jsonl
```

This command does not load workbook rows. The collector derives tags from the
city and theme catalog, keeps up to six tags with two posts each, and records
the original post URL and its date-filtered caption as a lead. A provider run
still in progress produces `submitted` rows. Run the same command with the
same catalog scope and Vietnam week using a new output path to retrieve it
through the existing reservation. A completed reservation is reused.

The ledger allows up to 20 Instagram hashtag runs with a $1 reservation each
inside the existing rollout ceiling. Apify's free account allowance must also
pass and the Actor has a $0.90 charge limit. The GitHub-hosted workbook runner
has no access to this local accounting database. Keep its existing workflow
configuration and run the opt-in collector from the accounting host.

The city on a receipt describes the query. Verify the original post, matching
branch address and hours or theme-specific details before accepting a candidate.
A hashtag, an original caption, and a photo link are evidence for review.

The weekly tags can use a more specific local prefix than the indexed web search.
The study-café lane uses `cafehocbai` and the cocktail lane uses `cocktailbar`,
followed by the city slug. An Instagram lead defaults to held. To match existing
independent review decisions, pass `--branch-decisions /private/path/decisions.json`.
A match needs the same original post, city and theme, plus a current verified
decision with an exact venue ID and address. The receipt records branch checks
separately from source leads. The collector does not publish reviewed venues.
