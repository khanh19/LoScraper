# Weekly Discover workbook

Weekly Discover collection reads the three city tabs and retains their original
row IDs. The workbook job rotates through up to 15 existing public sources
and checks up to 15 fresh search leads. It retains source failures and holds
in the same receipt. A fetched page still needs branch and photo review.

The sync writes current rows to **LoScraper Results** and one record per
GitHub run to **LoScraper Runs**. The job reads the existing keys before any
write and uses fixed row positions. After a writeback error, rerun the failed
sync job to reuse the collection artifact. Keep the Results and Runs tabs
under a single writer and leave the city tabs available for manual curation.
The job checks destination grid capacity before writing. It extends only
Results and Runs when a stable row key needs space beyond the current grid.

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
the existing included quota and reserve. Quota deferrals produce an OpenAI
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
`prepare` command. They affect the workbook's source queue. Theme fit, branch
identity, photo rights and publication approval still require their own evidence.
