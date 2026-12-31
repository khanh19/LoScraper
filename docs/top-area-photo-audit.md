# Review Top 10 images

Run from the scraper root with its virtualenv active. Use a new private directory outside the repository and an HTTPS Discover origin. Pass one `--host` for each approved public image host. The command never calls the metered Google photo endpoint.

```sh
python scripts/audit_top_area.py "$SNAPSHOT" --origin "$DISCOVER_ORIGIN" \
  --rules scripts/top_area_subjects.json --host "$PUBLIC_STORAGE_HOST"
python scripts/audit_top_area.py "$SNAPSHOT" --rules scripts/top_area_subjects.json
```

The first run saves each city response, verifies each permitted direct URL once and writes audit.csv. The second run uses the asset cache and checks content hashes. Start a fresh snapshot to retry failed downloads or change the allowlist. Discard a partial directory after a failed city request.

Count themed lists separately from broad categories. A rank of zero describes a cover and its detail hero. An inferred cover reflects the older first-venue selection. A newer client may hide it. Deferred entries require a separate provider check. A matching credit is only a hint. Check the crop, branch address, source and permission before accepting any replacement.

Review each rule as a title phrase and a case-insensitive credit pattern. Only use trusted rules. Check mismatch flags visually and inspect the remaining images by title. An illustration can fit a dish without identifying any branch. Never publish from this report. Keep the original data and reviewed replacements separate.
