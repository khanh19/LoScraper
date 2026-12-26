"""Rehearse a hash-pinned Discover batch against disposable PostgreSQL."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
from datetime import date
from pathlib import Path
from urllib.parse import unquote, urlsplit

import psycopg
from psycopg import Connection, sql

from trending.live_discovery_review import (
    Edition,
    VenueEvidence,
    read_editions,
    review_batch,
)
from trending.live_discovery_sample import CATALOG


def connect_disposable(url: str) -> Connection:
    """Allow only named loopback rehearsal targets and explicit connection fields."""
    parts = urlsplit(url)
    database = parts.path.removeprefix("/")
    if (
        parts.scheme != "postgresql" or parts.hostname != "127.0.0.1"
        or not database.startswith("lo_setup_check_") or "/" in database
        or not parts.username or parts.query or parts.fragment
    ):
        raise ValueError("Use a dedicated loopback PostgreSQL rehearsal database.")
    return psycopg.connect(
        host="127.0.0.1", hostaddr="127.0.0.1", port=parts.port or 5432,
        dbname=database, user=unquote(parts.username), password=unquote(parts.password or ""),
        connect_timeout=5, sslmode="disable",
    )


def eligible_place(db: Connection, *, city_id: str, venue: VenueEvidence) -> tuple[str, str, float | None, float | None]:
    """Resolve an exact previously reviewed branch and photo without replacing shared evidence."""
    rows = db.execute(
        """SELECT p.id::text, p.name, p.latitude::float8, p.longitude::float8
           FROM public.places p JOIN public.top_area_venue_evidence e ON e.place_id = p.id
           WHERE p.city_id = %s AND p.is_active
             AND (p.id::text = %s OR p.google_place_id = %s)
             AND coalesce(p.business_status, '') NOT IN ('CLOSED_PERMANENTLY', 'CLOSED_TEMPORARILY')
             AND NOT e.revoked AND e.checked_at BETWEEN now() - interval '30 days' AND now()
             AND e.photo_provider = 'licensed' AND e.photo_url = %s AND e.photo_source_url = %s
           """,
        (city_id, venue.place_id, venue.place_id, venue.photo_url, venue.photo_source),
    ).fetchall()
    if len(rows) != 1:
        raise ValueError(f"{venue.place_id} has no unique current branch and photo match on the target.")
    return rows[0]


def check_plan_coordinates(places: list[tuple[str, str, float | None, float | None]]) -> None:
    """Hold rehearsals with missing, placeholder, or identical adjoining coordinates."""
    previous = None
    for _, name, latitude, longitude in places:
        if (
            latitude is None or longitude is None
            or not math.isfinite(latitude) or not math.isfinite(longitude)
            or not -90 <= latitude <= 90 or not -180 <= longitude <= 180
            or (latitude, longitude) == (0, 0)
        ):
            raise ValueError(f"{name} is missing valid Plan coordinates on the target.")
        if previous == (latitude, longitude):
            raise ValueError(f"{name} shares the previous stop's coordinates.")
        previous = (latitude, longitude)


def edition_slug(edition: Edition, digest: str) -> str:
    """Use a stable slug while checking the full digest separately for ownership."""
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", edition.key):
        raise ValueError("Edition keys must use lowercase slug characters.")
    return f"weekly-{edition.city}-{edition.key}-{digest[:12]}"


def resolve_edition_places(
    db: Connection, *, edition: Edition, city_id: str,
) -> list[tuple[str, str, float | None, float | None]]:
    """Resolve each stop as the same active branch and licensed photo on the target."""
    places = [eligible_place(db, city_id=city_id, venue=venue) for venue in edition.venues]
    if len({place[0] for place in places}) != len(places):
        raise ValueError(f"{edition.key} contains duplicate branch aliases.")
    if edition.kind == "plan":
        check_plan_coordinates(places)
        if not isinstance(edition.subtitle, str) or not isinstance(edition.area, str):
            raise ValueError(f"{edition.key} has invalid Plan display metadata.")
    return places


def active_city_id(db: Connection, city_slug: str) -> str:
    """Require the reviewed city to exist and be active in the target database."""
    city = db.execute("SELECT id::text FROM public.cities WHERE slug = %s AND is_active", (city_slug,)).fetchone()
    if city is None:
        raise ValueError(f"{city_slug} is unavailable on the target.")
    return city[0]


def check_theme_catalog(db: Connection, *, theme: str, entry: dict[str, str]) -> None:
    """Require canonical category and both titles before staging an editorial theme."""
    actual = db.execute(
        "SELECT category, title_vi, title_en FROM public.discovery_theme_catalog WHERE theme_key = %s",
        (theme,),
    ).fetchone()
    if actual != (entry["category"], entry["vi"], entry["en"]):
        raise ValueError(f"{theme} conflicts with the target theme catalog.")


def stage_edition(
    db: Connection,
    *,
    edition: Edition,
    digest: str,
    themes: dict[str, dict[str, str]],
    register_missing_themes: bool = True,
    audience_review_until: date | None = None,
) -> str:
    """Write one edition inside the caller's transaction, then compare the actual public view."""
    slug = edition_slug(edition, digest)
    title = themes[edition.key]["vi"] if edition.kind == "theme" else edition.title
    if not isinstance(title, str) or not title.strip():
        raise ValueError(f"{edition.key} requires the reviewed Plan title.")
    city_id = active_city_id(db, edition.city)
    theme = edition.key if edition.kind == "theme" else None
    category = themes[edition.key]["category"] if theme else ""
    if theme and register_missing_themes:
        db.execute(
            """INSERT INTO public.discovery_theme_catalog (theme_key, category, title_vi, title_en)
               VALUES (%s, %s, %s, %s) ON CONFLICT (theme_key) DO NOTHING""",
            (theme, category, title, themes[edition.key]["en"]),
        )
    if theme:
        check_theme_catalog(db, theme=theme, entry=themes[theme])
    places = resolve_edition_places(db, edition=edition, city_id=city_id)
    row = db.execute(
        """INSERT INTO public.place_lists (city_id, slug, title, list_type, category, subtitle, area, visibility, source_hash)
           VALUES (%s, %s, %s, %s, %s, %s, %s, 'public', %s) RETURNING id""",
        (city_id, slug, title, "curated" if theme else "user_plan", category, edition.subtitle, edition.area, digest),
    ).fetchone()
    if row is None:
        raise ValueError("Expected a staged list identifier.")
    for order, (place_id, name, _, _) in enumerate(places, 1):
        timing = edition.timings[order - 1] if not theme else None
        display = (timing.arrival, timing.activity_type, timing.note) if timing else ("", "", "")
        db.execute(
            """INSERT INTO public.place_list_entries (list_id, place_id, seed_name, stop_order, time_label, activity_type, note)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (row[0], place_id, f"{order}. {name}", order, *display),
        )
    source_url = edition.route_source if theme else edition.route_link or edition.route_source
    if audience_review_until is None:
        db.execute(
            """INSERT INTO public.discovery_editorial_lists (list_id, theme_key, reviewed_at, source_url)
               VALUES (%s, %s, now(), %s)""",
            (row[0], theme, source_url),
        )
    else:
        db.execute(
            """INSERT INTO public.discovery_editorial_lists
                   (list_id, reviewed_at, source_url, gen_z_review_until, gen_z_source_hash)
               VALUES (%s, now(), %s, %s, %s)""",
            (row[0], source_url, audience_review_until, digest),
        )
    view = "discovery_editorial_theme_venues" if theme else "discovery_editorial_venues"
    visible = db.execute(
        sql.SQL("""SELECT place_id::text, photo_url, photo_source_url
                   FROM public.{} WHERE list_id = %s ORDER BY stop_order""").format(sql.Identifier(view)),
        (row[0],),
    ).fetchall()
    expected = [
        (place[0], venue.photo_url, venue.photo_source)
        for place, venue in zip(places, edition.venues, strict=True)
    ]
    if visible != expected:
        raise ValueError(f"{slug} failed the editorial read contract.")
    if not theme:
        display_rows = db.execute(
            """SELECT time_label, activity_type, note FROM public.place_list_entries
               WHERE list_id = %s ORDER BY stop_order""",
            (row[0],),
        ).fetchall()
        if display_rows != [(t.arrival, t.activity_type, t.note) for t in edition.timings]:
            raise ValueError(f"{slug} failed to preserve the Plan stop details.")
    return slug


def rehearse(payload: bytes, *, expected_digest: str, url: str) -> dict[str, object]:
    """Prove the approved bytes render in order, and roll back on success or failure."""
    review = review_batch(payload)
    if review["batch_sha256"] != expected_digest:
        raise ValueError("Batch digest does not match the supplied review digest.")
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    themes = {theme["id"]: theme for theme in catalog["themes"] + catalog["proposed_themes"]}
    db = connect_disposable(url)
    try:
        db.execute("SET LOCAL lock_timeout = '5s'")
        db.execute("SET LOCAL statement_timeout = '30s'")
        slugs = [
            stage_edition(db, edition=edition, digest=expected_digest, themes=themes)
            for edition in read_editions(payload)
        ]
        return {"status": "rehearsal_passed_rolled_back", "batch_sha256": expected_digest, "slugs": slugs}
    finally:
        db.rollback()
        db.close()


def main() -> None:
    """Run the transaction rehearsal using a reviewed file and explicit digest."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        receipt = rehearse(args.batch.read_bytes(), expected_digest=args.sha256, url=os.environ["LO_REHEARSAL_DATABASE_URL"])
    except psycopg.Error:
        parser.error("The disposable database rejected the rehearsal transaction.")
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
