# Weekly Discover workbook

Weekly Discover collection reads the three city tabs and retains their original
row IDs. The workbook job rotates through up to 15 existing public sources
and checks fresh search leads with a combined limit of 30 original sources.
The seed queue comes first, and the crawler deduplicates original URLs. It retains source failures and holds
in the same receipt. A fetched page still needs branch and photo review.

The sync writes current rows to **LoScraper Results** and one record per
GitHub run to **LoScraper Runs**. The job reads the existing keys before any
write and uses fixed row positions. After a writeback error, rerun the failed
sync job to reuse the collection artifact. Keep the Results and Runs tabs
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
