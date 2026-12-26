# Live discovery provider sample

The theme catalog records the bilingual titles from the linked source document.
Shared themes are candidates for all three supported cities. City-specific
themes stay in their original city. Category assignments for mixed city themes
are a starting point for editorial review. The document does not provide
standalone themed sections for bakeries, parks, museums, or shopping.

Run the bounded sample from a clean checkout using a verified free SerpApi key.

```sh
python -m trending.live_discovery_sample --output /private/path/serp-sample.jsonl
```

The collector checks the account before making up to 12 included searches.
Each request is recorded before submission. The output must be a new file.
On interruption, review submitted receipts before running additional searches.
Treat search results as leads until source, branch, freshness, and photo rights
have been verified. This command does not write to Supabase or use OpenAI.

The first run completed four searches per city with 103 distinct links across
websites, TikTok, Instagram, and Facebook. No paid usage was authorized by this
command. The sample does not establish venue or itinerary readiness.

The separate proposed theme catalog adds three Vietnam-focused themes each for
bakeries, parks, museums, and shopping. These are search and editorial labels.
Adding a label does not make a theme eligible for the feed. Each city still
needs ten verified venues and cleared photographs to publish the theme.

## Weekly edition preflight

Use `python -m trending.live_discovery_review /private/path/batch.json` on
a candidate file before sending it for approval. The input is an array of
ordered edition records with `kind` (theme or plan), `key`, `city`, and
`venues`. A Plan also includes its `route_source`. Each venue identifies
its `place_id` and `city`, and supplies `branch_source`, `operating_source`,
`photo_source`, `photo_license`, `photo_url`, and `photo_sha256` from
the image verification receipt.

The command reports structural failures, missing categories and Plan counts,
and the SHA-256 of the exact candidate file. A successful preflight still
requires a human check of the source evidence and a separate decision to
publish that exact file. The command does not contact providers or databases.
