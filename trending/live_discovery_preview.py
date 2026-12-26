"""Publish or withdraw an explicitly reviewed Discover preview on Lo_DB_DEV."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from psycopg import Connection
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from trending.live_discovery_photo_audit import verify_live_photo_receipt
from trending.live_discovery_photo_holds import check_photo_holds, read_photo_holds
from trending.live_discovery_rehearse import (
    active_city_id,
    check_theme_catalog,
    edition_slug,
    resolve_edition_places,
    stage_edition,
)
from trending.live_discovery_review import Edition, read_editions, review_batch
from trending.live_discovery_sample import CATALOG
from trending.plan_audience import plan_audience_expiry
from trending.store import database_target, validate_expected_target

STAGING_PROJECT = "xofbxjbrzpsocnjdsmmk"
STAGING_PREVIEW_ROLE = "lo_discovery_preview_writer"
STAGING_POOLER_SUFFIX = ".pooler.supabase.com"
# Reject libpq options that could route to a different server or change roles.
PREVIEW_CONNECTION_KEYS = frozenset(
    {"host", "port", "dbname", "user", "password", "sslmode", "sslrootcert"}
)
PREVIEW_WRITE_GRANTS = (
    (
        "public.place_lists",
        "INSERT",
        (
            "city_id",
            "slug",
            "title",
            "list_type",
            "category",
            "subtitle",
            "area",
            "visibility",
            "source_hash",
        ),
    ),
    ("public.place_lists", "UPDATE", ("is_active",)),
    (
        "public.place_list_entries",
        "INSERT",
        (
            "list_id",
            "place_id",
            "seed_name",
            "stop_order",
            "time_label",
            "activity_type",
            "note",
        ),
    ),
    (
        "public.discovery_editorial_lists",
        "INSERT",
        (
            "list_id",
            "theme_key",
            "reviewed_at",
            "source_url",
            "gen_z_review_until",
            "gen_z_source_hash",
        ),
    ),
)


PREVIEW_RLS_TABLES = (
    "public.cities", "public.places", "public.top_area_venue_evidence", "public.discovery_theme_catalog",
    "public.place_lists", "public.place_list_entries", "public.discovery_editorial_lists",
)


def staging_connection_parameters(dsn: str) -> dict[str, str]:
    """Accept only the dedicated writer on the project-bound staging endpoint."""
    parsed = conninfo_to_dict(dsn)
    params = {name: value for name, value in parsed.items() if isinstance(value, str)}
    host = params.get("host", "").lower()
    user = params.get("user", "")
    direct = host == f"db.{STAGING_PROJECT}.supabase.co" and user == STAGING_PREVIEW_ROLE
    pooler = host.endswith(STAGING_POOLER_SUFFIX) and user == f"{STAGING_PREVIEW_ROLE}.{STAGING_PROJECT}"
    if (
        not (direct or pooler)
        or len(params) != len(parsed)
        or params.keys() - PREVIEW_CONNECTION_KEYS
        or params.get("sslmode") != "verify-full"
        or params.get("dbname") != "postgres"
    ):
        raise ValueError("Use the dedicated Lo_DB_DEV preview writer with verified TLS.")
    return params


def verify_preview_role(db: Connection) -> None:
    """Reject an inherited or privileged identity before the first write."""
    row = db.execute(
        """SELECT current_user = session_user
                  AND current_user = %s::name
                  AND NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)
                  AND NOT EXISTS (
                      SELECT 1 FROM pg_catalog.pg_auth_members WHERE member = pg_roles.oid
                  )
           FROM pg_catalog.pg_roles WHERE rolname = current_user""",
        (STAGING_PREVIEW_ROLE,),
    ).fetchone()
    if row != (True,):
        raise ValueError("The staging preview requires its dedicated restricted login.")


def _catalog() -> dict[str, dict[str, str]]:
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    return {entry["id"]: entry for entry in catalog["themes"] + catalog["proposed_themes"]}


def missing_preview_write_grants(db: Connection) -> list[str]:
    """Report the column grants needed to publish and withdraw, without writing."""
    holds = []
    for table, privilege, columns in PREVIEW_WRITE_GRANTS:
        rows = db.execute(
            """SELECT required.column_name
               FROM unnest(%s::text[]) WITH ORDINALITY AS required(column_name, position)
               LEFT JOIN pg_catalog.pg_attribute AS target
                 ON target.attrelid = to_regclass(%s)
                AND target.attname::text = required.column_name
                AND target.attnum > 0 AND NOT target.attisdropped
               WHERE NOT coalesce(
                   has_column_privilege(target.attrelid, target.attnum, %s),
                   false
               )
               ORDER BY required.position""",
            (list(columns), table, privilege),
        ).fetchall()
        if rows:
            names = ", ".join(row[0] for row in rows)
            holds.append(f"{privilege} on {table} ({names})")
    return holds


def unsafe_preview_permissions(db: Connection) -> list[str]:
    """Find inactive row policies and effective grants outside the preview's column scope."""
    expected = {(table, privilege, column) for table, privilege, columns in PREVIEW_WRITE_GRANTS for column in columns}
    tables = db.execute(
        """SELECT name, coalesce(row_security_active(to_regclass(name)), false),
                  coalesce(has_table_privilege(to_regclass(name), 'DELETE,TRUNCATE,TRIGGER'), false)
           FROM unnest(%s::text[]) AS target(name) ORDER BY name""",
        (list(PREVIEW_RLS_TABLES),),
    ).fetchall()
    holds = [
        f"Inactive row security on {table}" for table, active, _ in tables if not active
    ]
    holds.extend(f"Unexpected DELETE, TRUNCATE or TRIGGER on {table}" for table, _, broad in tables if broad)
    columns = db.execute(
        """SELECT target.name, privilege.name, attr.attname::text
           FROM unnest(%s::text[]) AS target(name)
           JOIN pg_attribute AS attr ON attr.attrelid = to_regclass(target.name)
           CROSS JOIN (VALUES ('INSERT'), ('UPDATE'), ('REFERENCES')) AS privilege(name)
           WHERE attr.attnum > 0 AND NOT attr.attisdropped
             AND has_column_privilege(attr.attrelid, attr.attnum, privilege.name)
           ORDER BY target.name, privilege.name, attr.attname""",
        (list(PREVIEW_RLS_TABLES),),
    ).fetchall()
    holds.extend(f"Unexpected {verb} on {table} ({column})" for table, verb, column in columns
                 if (table, verb, column) not in expected)
    return holds


def inspect_preview(db: Connection, *, editions: list[Edition], digest: str) -> dict[str, object]:
    """Check exact staging sources inside a caller-provided read-only transaction."""
    db.execute("SET LOCAL search_path = pg_catalog, public")
    db.execute("SET LOCAL statement_timeout = '30s'")
    slugs = [edition_slug(edition, digest) for edition in editions]
    existing = db.execute(
        """SELECT slug, source_hash, is_active
           FROM public.place_lists
           WHERE slug = ANY(%s) OR (slug LIKE 'weekly-%%' AND is_active)""",
        (slugs,),
    ).fetchall()
    blocked_by = [
        slug for slug, source_hash, active in existing
        if slug not in slugs or source_hash != digest or not active
    ]
    if existing and len(existing) != len(slugs) and not blocked_by:
        blocked_by = [slug for slug, _, _ in existing]
    reports = _inspect_sources(db, editions=editions)
    missing_grants = missing_preview_write_grants(db)
    unsafe = unsafe_preview_permissions(db)
    blocked = blocked_by or missing_grants or unsafe or any(row.get("hold") for row in reports)
    return {
        "status": "staging_read_checks_blocked" if blocked else "staging_read_checks_passed",
        "batch_sha256": digest,
        "conflicting_slugs": blocked_by,
        "missing_write_grants": missing_grants,
        "unsafe_permissions": unsafe,
        "editions": reports,
    }


def _inspect_sources(db: Connection, *, editions: list[Edition]) -> list[dict[str, object]]:
    """Report each edition whose venue or catalog evidence needs staging work."""
    themes = _catalog()
    reports: list[dict[str, object]] = []
    for edition in editions:
        row: dict[str, object] = {"city": edition.city, "kind": edition.kind, "key": edition.key}
        try:
            if edition.kind == "theme":
                check_theme_catalog(db, theme=edition.key, entry=themes[edition.key])
            city_id = active_city_id(db, edition.city)
            places = resolve_edition_places(db, edition=edition, city_id=city_id)
        except ValueError as error:
            row["hold"] = str(error)
        else:
            row["matching_branches"] = len(places)
        reports.append(row)
    return reports


def apply_preview(
    db: Connection,
    *,
    editions: list[Edition],
    digest: str,
    withdraw: bool,
    review_day: date,
) -> str:
    """Apply one complete preview transaction without modifying shared venue or theme evidence."""
    # Take the same lock for both operations, then read the latest committed state.
    db.execute("SET LOCAL search_path = pg_catalog, public")
    db.execute("SET LOCAL lock_timeout = '5s'")
    db.execute("SET LOCAL statement_timeout = '30s'")
    db.execute("SELECT pg_advisory_xact_lock(hashtext('lo-discovery-hosted-preview'))")
    slugs = [edition_slug(edition, digest) for edition in editions]
    rows = db.execute(
        """SELECT slug, source_hash, is_active
           FROM public.place_lists WHERE slug = ANY(%s) FOR UPDATE""",
        (slugs,),
    ).fetchall()
    if rows and (len(rows) != len(slugs) or any(row[1] != digest for row in rows)):
        raise ValueError("The preview slugs conflict with an existing edition.")
    if withdraw:
        if not rows:
            raise ValueError("No preview matches the reviewed batch.")
        db.execute(
            """UPDATE public.place_lists SET is_active = false
               WHERE source_hash = %s AND slug = ANY(%s) AND is_active""",
            (digest, slugs),
        )
        return "withdrawn"
    if rows:
        if all(row[2] for row in rows):
            return "already_active"
        raise ValueError("The reviewed preview was withdrawn. Prepare a new batch to publish again.")
    if db.execute(
        """SELECT 1 FROM public.place_lists
           WHERE is_active AND slug LIKE 'weekly-%' LIMIT 1""",
    ).fetchone():
        raise ValueError("Withdraw the existing weekly preview before publishing a new one.")

    expiries = [plan_audience_expiry(edition, as_of=review_day) for edition in editions]
    themes = _catalog()
    for edition, expiry in zip(editions, expiries, strict=True):
        stage_edition(
            db, edition=edition, digest=digest, themes=themes,
            register_missing_themes=False, audience_review_until=expiry,
        )
    return "published_to_staging"


def main() -> None:
    """Require the operator to pin the reviewed bytes and the staging connection."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("inspect", "publish", "withdraw"))
    parser.add_argument("batch", type=Path)
    parser.add_argument("--reviewed-sha256", required=True)
    parser.add_argument("--photo-dir", type=Path)
    parser.add_argument("--photo-holds", type=Path)
    parser.add_argument("--live-photo-report", type=Path)
    args = parser.parse_args()
    withdraw = args.operation == "withdraw"
    inspect = args.operation == "inspect"
    try:
        payload = args.batch.read_bytes()
        if hashlib.sha256(payload).hexdigest() != args.reviewed_sha256:
            raise ValueError("The batch bytes do not match the reviewed SHA-256.")
        review_day = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
        editions = read_editions(payload)
        if not withdraw:
            if args.photo_dir is None or args.photo_holds is None:
                raise ValueError("Inspecting or publishing requires the reviewed photo cache and current photo holds.")
            check_photo_holds(editions, read_photo_holds(args.photo_holds.read_bytes()))
            review_batch(payload, photo_directory=args.photo_dir, as_of=review_day, require_theme_ranking=True)
            for edition in editions:
                plan_audience_expiry(edition, as_of=review_day)
        if args.operation == "publish":
            if args.live_photo_report is None:
                raise ValueError("Publishing requires a current --live-photo-report.")
            verify_live_photo_receipt(
                args.live_photo_report.read_bytes(),
                editions=editions,
                expected_digest=args.reviewed_sha256,
                now=datetime.now(UTC),
            )
        expected_target = os.environ["LO_DISCOVERY_PREVIEW_TARGET_SHA256"]
        validate_expected_target(expected_target)
        if os.environ.get("PGSERVICE"):
            raise ValueError("Unset PGSERVICE before connecting to the staging preview.")
        params = staging_connection_parameters(os.environ["LO_DISCOVERY_PREVIEW_DATABASE_URL"])
        with psycopg.connect(
            make_conninfo(**params), connect_timeout=5, hostaddr="", options="", gssencmode="disable",
        ) as db:
            if inspect:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            database_target(db, expected_target)
            verify_preview_role(db)
            if inspect:
                report = inspect_preview(db, editions=editions, digest=args.reviewed_sha256)
                print(json.dumps(report, ensure_ascii=False, indent=2))
                if report["status"] != "staging_read_checks_passed":
                    parser.exit(2)
                return
            if not withdraw:
                unsafe = unsafe_preview_permissions(db)
                if unsafe:
                    raise ValueError("Unsafe staging preview permissions. Run inspect for details.")
            result = apply_preview(
                db, editions=editions, digest=args.reviewed_sha256, withdraw=withdraw, review_day=review_day,
            )
    except psycopg.Error:
        parser.error("The staging database rejected the preview. The transaction was rolled back.")
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps({"status": result, "batch_sha256": args.reviewed_sha256}, indent=2))


if __name__ == "__main__":
    main()
