#!/usr/bin/env bash
set -euo pipefail

evidence_dir=$1
output_dir=$2
mkdir -p "$output_dir"
review_day=$(TZ=Asia/Ho_Chi_Minh date +%F)
review_args=(
  --as-of "$review_day" --photo-dir "$evidence_dir/photos"
  --photo-holds "$evidence_dir/photo-holds.json" --output-dir "$output_dir/batch"
)
photo_hosts=()
while IFS= read -r host; do
  if [[ -n "$host" ]]; then photo_hosts+=(--allow-host "$host"); fi
done <<< "${DISCOVER_PHOTO_HOSTS:-}"

shopt -s nullglob
for path in "$evidence_dir"/themes/*.json; do
  name=${path##*/}
  if [[ ! "$name" =~ ^(hanoi|hcmc|danang)__([a-z0-9-]+)\.json$ ]]; then
    echo "Use city__theme.json for each reviewed theme input." >&2
    exit 2
  fi
  review_args+=(--theme "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}" "$path")
done
if [[ -f "$evidence_dir/plans.json" ]]; then
  review_args+=(--plans "$evidence_dir/plans.json")
fi

previous="$evidence_dir/previous-approved.json"
if [[ -n "${DISCOVER_APPROVED_BATCH_SHA256:-}" ]]; then
  review_args+=(
    --previous-approved "$previous" --previous-approved-sha256 "$DISCOVER_APPROVED_BATCH_SHA256"
    --previous-approved-live-photos "$output_dir/previous-live-photos.json"
    --reuse-photos-from "$previous"
  )
  if ! python -m trending.live_discovery_photo_audit "$previous" "${photo_hosts[@]}" \
    --reviewed-sha256 "$DISCOVER_APPROVED_BATCH_SHA256" --output "$output_dir/previous-live-photos.json"; then
    echo "The previous batch needs a live photo recheck. See its audit receipt." >&2
  fi
fi

python -m trending.live_discovery_weekly "${review_args[@]}"
candidate="$output_dir/batch/candidate.json"
if [[ -f "$candidate" ]]; then
  digest=$(sha256sum "$candidate" | cut -d ' ' -f 1)
  python -m trending.live_discovery_photo_audit "$candidate" "${photo_hosts[@]}" \
    --reviewed-sha256 "$digest" --output "$output_dir/live-photos.json"
fi
