# Discovery review in GitHub Actions

Open [LoScraper Actions](https://github.com/khanh19/LoScraper/actions), choose a collection run, and open its summary. The **Discovery review** table reports accepted, rejected, and failed candidates for each source and pass. Website collection and existing-item rechecks have separate rows. Existing coverage reporting shows the published feed counts by city and section.

LoScraper is public. The public run summary contains source names and counts. The full evidence report contains unpublished decisions and is available as a local HTML file or as a GitHub Actions artifact in a private repository running this workflow. Grant the teammate read access to the private repository. After a collection run, they can download **discovery-review** from **Artifacts**, extract it, and open **index.html**. The artifact expires after 14 days.

## Read the report

- **Published** means the feed evaluator found an eligible item and included this observation in its weekly or planning attribution. The app can still apply filters or a result limit.
- **Held** means the evidence was missing, unresolved, excluded from attribution, or had no confirmed publication. A pilot that passes validation is held for review.
- **Rejected** means the collector recorded an explicit validation rejection. The reason appears alongside the original link.
- The filter searches city, source, status, title, and reason. Multiple source observations can describe the same item.
- Website Actions runs do not call metered providers. A database snapshot includes any previously stored social or provider observations. Provider jobs and historical rejected candidates that never became observations require their original reports. Fetch failures without a parsed candidate appear in source-level counts.

## Build and share a local report

Use the collector’s local JSON output, including earlier runs if needed:

```bash
python -m trending.review path/to/run.json --html /tmp/discovery-review/index.html
```

For a combined evidence snapshot, use the intended database's existing connection configuration and add `--database`. The report reads the same eligibility evaluator as the feed in a read-only transaction. It includes titles, source links, reason codes, and verification times. Raw provider payloads and media are excluded.

## Social post snapshot

The [November 21 link export](evidence/quality-review-20261121/all-social-links.json) contains 115 original post URLs (68 Instagram and 47 TikTok) from historical collection and review. The city is a review hint and can be null. Open the original post to verify the caption and location. Inclusion in this snapshot does not establish current feed eligibility. The public export contains only platform, source URL, and city hint.
