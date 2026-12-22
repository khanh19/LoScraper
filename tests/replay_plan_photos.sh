#!/usr/bin/env bash
# Real Encore schema, ephemeral databases, no hosted connections.
set -euo pipefail
cd "$(dirname "$0")/.."
unset PGSERVICE PGHOSTADDR
export PGHOST=127.0.0.1
: "${PGPORT:?Set the disposable local PostgreSQL port}" "${PGUSER:?Set the local cluster user}"
backend=$(cd "${LO_BACKEND_ROOT:-../LoAppBackend}" && pwd)
plans=docs/evidence/social-plans
data=$backend/discovery/data
licenses=$(jq -c . "$plans/editorial-qa-photos.json")
sql=(psql -XqAt -v ON_ERROR_STOP=1)

# Keep only the test clock current. The repository's review dates never change.
routes=$(jq -c '.checked_at = (now - 60 | todate)' "$plans/editorial-qa-routes.json")
occasion=$(jq -c 'walk(if type == "object" and has("checked_at")
  then .checked_at = (now - 60 | todate) else . end)' "$data/occasion-lists-2026-12-06.json")
egg=$(jq -c '.checked_on = (now - 86400 | strftime("%Y-%m-%d"))' "$data/hanoi-hanoi-egg-coffee-2026-12-07.json")

import_lists() {
    "${sql[@]}" -v manifest="$occasion" -f "$backend/scripts/import-occasion-lists.sql"
    "${sql[@]}" -v edition="$egg" -f "$backend/scripts/import-verified-top10.sql"
}

import_plans() {
    "${sql[@]}" -v manifest="$routes" -v licenses="$licenses" -v require_licensed=true \
        "$@" -f "$plans/rehearse-plans.sql"
}

evidence() {
    "${sql[@]}" -c 'SELECT * FROM top_area_venue_evidence ORDER BY place_id'
}

expect_conflict() {
    local before error
    before=$(evidence)
    if error=$(import_plans "$@" 2>&1); then
        echo "Expected a photo conflict" >&2
        exit 1
    fi
    [[ $error == *"Review existing venue or photo evidence"* ]] || { echo "$error" >&2; exit 1; }
    [[ $(evidence) == "$before" ]]
    [[ $("${sql[@]}" -c "SELECT count(*) FROM place_lists WHERE list_type = 'user_plan'") == 0 ]]
}

venue_sources() {
    "${sql[@]}" -c "SELECT place_id, source_url, source_label, checked_at, revoked, ranking_category
                      FROM top_area_venue_evidence JOIN places ON places.id = place_id
                     WHERE places.google_place_id IN (
                       'ChIJXTOF7sCrNTERY3MOxYpAo_w', 'ChIJr1GXTvWrNTERIJPx-PLlIJc',
                       'ChIJO7qN1b2rNTERi1n8m8ji4QU', 'ChIJ9bBIK5ovdTERXOUNNEW8YGo'
                     ) ORDER BY place_id"
}

snapshot() {
    "${sql[@]}" -c 'SELECT slug, stop_order, google_place_id, photo_provider, photo_url,
                           photo_credit, photo_source_url
                      FROM discovery_editorial_venues ORDER BY slug, stop_order'
}

replay() (
    # Bash 3 clears errexit inside command substitutions.
    set -e
    export PGDATABASE="lo_setup_check_plan_photos_${1}_$$"
    createdb "$PGDATABASE" || exit 1
    trap 'dropdb "$PGDATABASE"' EXIT
    python docs/setup_local_database.py --user "$PGUSER" --port "$PGPORT" \
        --database "$PGDATABASE" --backend "$backend" >/dev/null

    if [[ $1 == lists ]]; then
        import_lists >/dev/null
        expect_conflict
        expect_conflict -v promote_reviewed_photos=true -v licenses="$(
            jq -c '.["ChIJXTOF7sCrNTERY3MOxYpAo_w"].credit = "different"' <<<"$licenses"
        )"
        expect_conflict -v promote_reviewed_photos=true -v manifest="$(
            jq -c '.plans[0].stops[0].address = "different"' <<<"$routes"
        )"
        sources=$(venue_sources)
        import_plans -v promote_reviewed_photos=true >/dev/null
        [[ $(venue_sources) == "$sources" ]]
    else
        import_plans >/dev/null
        import_lists >/dev/null
    fi

    [[ $("${sql[@]}" -c "SELECT count(*) FROM discovery_editorial_venues
        WHERE list_type = 'user_plan' AND photo_provider = 'licensed'") == 12 ]]
    "${sql[@]}" -c "SELECT count(*) FROM discovery_editorial_venues" | grep -qx 112
    snapshot
)

lists_first=$(replay lists)
plans_first=$(replay plans)
[[ $lists_first == "$plans_first" ]]
echo "PASS both import orders, 100 ranks, 12 licensed stops, conflict and rollback checks"
