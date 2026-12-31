#!/usr/bin/env bash
# Production writer uses only freshly fetched and validated publisher evidence.
set -euo pipefail
case "${MODE:-}" in
  inspect|full|refresh) ;;
  *) echo 'Unexpected production mode.' >&2; exit 1 ;;
esac
case "${CITY:-all}" in
  all|hcmc|hanoi|danang) ;;
  *) echo 'Unexpected collection city.' >&2; exit 1 ;;
esac
if [ "$MODE" != inspect ] && [ "${PUBLISH_ENABLED:-}" != true ]; then
  echo 'Production publication is disabled.' >&2
  exit 1
fi
# A manual dispatch can select a feature ref. Check again before any DB work.
if [ "$MODE" != inspect ] && [ "${GITHUB_REF:-}" != refs/heads/main ]; then
  echo 'Production publication requires the main branch.' >&2
  exit 1
fi
if [ -z "${DATABASE_ROOT_CA:-}" ]; then
  echo 'Missing production database trust bundle.' >&2
  exit 1
fi
database_ca_path=$(mktemp)
trap 'rm -f "$database_ca_path"' EXIT
printf '%s\n' "$DATABASE_ROOT_CA" > "$database_ca_path"
export PGSSLROOTCERT="$database_ca_path"
export LO_DISCOVERY_PRODUCTION=1
python -m trending.production
python -m trending.coverage --require-verified-tls --check-collector-writes --require-target-match
if [ "$MODE" = 'inspect' ]; then
  exit 0
fi
city_args=()
if [ "${CITY:-all}" != 'all' ]; then
  city_args=(--city "$CITY")
fi
refresh_status=0
python -m trending --browser --write-db --refresh-existing "${city_args[@]}" || refresh_status=$?
if [ "$MODE" = 'full' ]; then
  case "$refresh_status" in
    0|2) ;;
    *) exit "$refresh_status" ;;
  esac
  collection_status=0
  python -m trending --browser --supplemental --limit 20 --write-db "${city_args[@]}" || collection_status=$?
  if [ "$collection_status" -ne 0 ]; then
    exit "$collection_status"
  fi
fi
if [ "$refresh_status" -ne 0 ]; then
  exit "$refresh_status"
fi
python -m trending.coverage --require-verified-tls --require-target-match --require-city-coverage "${CITY:-all}"
