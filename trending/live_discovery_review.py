"""Validate the contents of a proposed weekly Discover edition before review."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from PIL import Image

from trending.live_discovery_sample import CATALOG, CITY_NAMES

EditionKind = Literal["theme", "plan"]
PLAN_COUNT = 6
RANKED_VENUE_COUNT = 10
HEX_DIGEST = re.compile(r"[0-9a-f]{64}")
CLOCK_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")


@dataclass(frozen=True)
class VenueEvidence:
    """Bind a verified place, current operating record, and exact photo together."""

    place_id: str
    city: str
    branch_source: str
    operating_source: str
    photo_source: str
    photo_license: str
    photo_url: str
    photo_sha256: str


@dataclass(frozen=True)
class StopTiming:
    """Record a feasible local visit and its preceding travel allowance."""

    arrival: str
    visit_minutes: int
    travel_minutes: int
    travel_source: str | None = None
    day_offset: int = 0
    activity_type: str = ""
    note: str = ""


@dataclass(frozen=True)
class PlanAccessCheck:
    """Record whether the planned activity at an exact branch admits teens."""

    place_id: str
    source: str
    checked_on: str
    all_ages: bool


@dataclass(frozen=True)
class PlanTrendMention:
    """Bind a recent independent recommendation to a stop in the itinerary."""

    place_id: str
    source: str
    publisher_id: str
    published_on: str


@dataclass(frozen=True)
class PlanAudienceReview:
    """Capture the product review behind an all-ages Gen Z outing."""

    reviewer: str
    hook: str
    access: tuple[PlanAccessCheck, ...]
    mentions: tuple[PlanTrendMention, ...]


@dataclass(frozen=True)
class Edition:
    """Preserve the order a reviewer sees on the device."""

    kind: EditionKind
    key: str
    city: str
    venues: list[VenueEvidence]
    route_source: str | None = None
    title: str | None = None
    timings: tuple[StopTiming, ...] = ()
    subtitle: str = ""
    area: str = ""
    audience: PlanAudienceReview | None = None
    route_link: str | None = None


def public_https(value: str) -> bool:
    """Require a public HTTPS evidence address without embedded credentials."""
    if not isinstance(value, str):
        return False
    url = urlsplit(value)
    host = (url.hostname or "").rstrip(".")
    try:
        ip_address(host)
    except ValueError:
        return url.scheme == "https" and "." in host and not (
            url.username or url.password or host.endswith((".local", ".localhost", ".internal"))
        )
    return False


def check_venue(venue: VenueEvidence, *, city: str) -> None:
    """Reject missing identity, operating evidence, license, or photo bytes receipt."""
    if venue.city != city or not isinstance(venue.place_id, str) or not venue.place_id.strip():
        raise ValueError("Venue identity or city does not match the edition.")
    evidence_urls = (
        venue.branch_source, venue.operating_source, venue.photo_source, venue.photo_license, venue.photo_url,
    )
    if not all(public_https(url) for url in evidence_urls):
        raise ValueError(f"{venue.place_id} needs HTTPS venue, operating, photo and license evidence.")
    if not isinstance(venue.photo_sha256, str) or not HEX_DIGEST.fullmatch(venue.photo_sha256):
        raise ValueError(f"{venue.place_id} needs a verified photo digest.")


def check_plan_timing(edition: Edition) -> None:
    """Reject a timetable that cannot fit the reviewed travel and visit durations."""
    if len(edition.timings) != len(edition.venues):
        raise ValueError(f"{edition.key} needs a timetable entry for every stop.")
    prior_end = None
    for timing in edition.timings:
        if (
            not isinstance(timing.arrival, str) or not CLOCK_TIME.fullmatch(timing.arrival)
            or type(timing.day_offset) is not int or not 0 <= timing.day_offset <= 1
            or type(timing.visit_minutes) is not int or not 1 <= timing.visit_minutes <= 360
            or type(timing.travel_minutes) is not int or not 0 <= timing.travel_minutes <= 180
            or not isinstance(timing.activity_type, str) or not isinstance(timing.note, str)
        ):
            raise ValueError(f"{edition.key} has an invalid stop timetable.")
        hours, minutes = map(int, timing.arrival.split(":"))
        start = timing.day_offset * 1440 + hours * 60 + minutes
        if prior_end is None:
            if timing.day_offset != 0 or timing.travel_minutes != 0 or timing.travel_source is not None:
                raise ValueError(f"{edition.key} must start on day one without an incoming leg.")
        elif (
            timing.travel_minutes < 1 or not public_https(timing.travel_source or "")
            or start < prior_end + timing.travel_minutes
        ):
            raise ValueError(f"{edition.key} does not leave enough time for a sourced travel leg.")
        prior_end = start + timing.visit_minutes


def check_edition(edition: Edition, *, theme_cities: dict[str, set[str]]) -> None:
    """Check one ranked list or one editorial route without publishing it."""
    if edition.city not in CITY_NAMES or not isinstance(edition.key, str) or not edition.key.strip():
        raise ValueError("Invalid edition identity.")
    if edition.kind == "theme":
        if edition.city not in theme_cities.get(edition.key, set()) or len(edition.venues) != RANKED_VENUE_COUNT:
            raise ValueError(f"{edition.key} must be in its city catalog with exactly ten venues.")
    elif edition.kind == "plan":
        if len(edition.venues) not in (4, 5) or not public_https(edition.route_source or ""):
            raise ValueError(f"{edition.key} needs four or five stops and source evidence for the route.")
        if edition.route_link is not None and not public_https(edition.route_link):
            raise ValueError(f"{edition.key} needs a public HTTPS Plan route link.")
        check_plan_timing(edition)
    else:
        raise ValueError("Unknown edition kind.")
    for venue in edition.venues:
        check_venue(venue, city=edition.city)
    if len({venue.place_id for venue in edition.venues}) != len(edition.venues):
        raise ValueError(f"{edition.key} lists a venue more than once.")


def read_plan_audience(data: dict[str, object] | None) -> PlanAudienceReview | None:
    """Decode the optional audience review, keeping historical drafts readable."""
    if data is None:
        return None
    reviewer, hook, access, mentions = (data[key] for key in ("reviewer", "hook", "access", "mentions"))
    if not isinstance(reviewer, str) or not isinstance(hook, str):
        raise ValueError("A Plan audience review requires an editor and a specific outing hook.")
    if not isinstance(access, list) or not isinstance(mentions, list):
        raise ValueError("A Plan audience review needs structured access and trend evidence.")
    return PlanAudienceReview(
        reviewer, hook, tuple(PlanAccessCheck(**row) for row in access),
        tuple(PlanTrendMention(**row) for row in mentions),
    )


def read_editions(payload: bytes) -> list[Edition]:
    """Read candidate editions from an operator-prepared document."""
    rows = json.loads(payload)
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Expected a nonempty array of edition records.")
    return [
        Edition(**{
            **row,
            "venues": [VenueEvidence(**venue) for venue in row["venues"]],
            "timings": tuple(StopTiming(**timing) for timing in row.get("timings", [])),
            "audience": read_plan_audience(row.get("audience")),
        })
        for row in rows
    ]


def _verify_photo_files(editions: list[Edition], directory: Path) -> int:
    """Decode each reviewed photo and match its bytes to the batch digest.

    The evidence cache names each file by its digest, so the same approved
    image can be checked once and referenced in multiple editions.
    """
    verified: set[str] = set()
    for edition in editions:
        for venue in edition.venues:
            if venue.photo_sha256 in verified:
                continue
            try:
                photo = (directory / venue.photo_sha256).read_bytes()
            except OSError as error:
                raise ValueError(f"{venue.place_id} is missing its reviewed photo file.") from error
            if hashlib.sha256(photo).hexdigest() != venue.photo_sha256:
                raise ValueError(f"{venue.place_id} photo bytes do not match the reviewed digest.")
            try:
                with Image.open(io.BytesIO(photo), formats=("JPEG", "PNG", "WEBP")) as image:
                    image.load()
            except (OSError, Image.DecompressionBombError) as error:
                raise ValueError(f"{venue.place_id} reviewed photo could not be decoded.") from error
            verified.add(venue.photo_sha256)
    return len(verified)


def review_batch(payload: bytes, *, photo_directory: Path | None = None) -> dict[str, object]:
    """Report structural readiness and freeze the exact document for approval."""
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    themes = catalog["themes"] + catalog["proposed_themes"]
    theme_cities = {theme["id"]: set(theme["cities"]) for theme in themes}
    categories_by_theme = {theme["id"]: theme["category"] for theme in themes}
    editions = read_editions(payload)
    keys = {(edition.kind, edition.city, edition.key) for edition in editions}
    if len(keys) != len(editions):
        raise ValueError("The batch contains duplicate editions.")
    for edition in editions:
        check_edition(edition, theme_cities=theme_cities)
    plans = {city: sum(edition.kind == "plan" and edition.city == city for edition in editions) for city in CITY_NAMES}
    missing_categories = {
        city: sorted(set(catalog["categories"]) - {
            categories_by_theme[edition.key]
            for edition in editions if edition.city == city and edition.kind == "theme"
        })
        for city in CITY_NAMES
    }
    report: dict[str, object] = {
        "batch_sha256": hashlib.sha256(payload).hexdigest(),
        "editions": len(editions),
        "plans_by_city": plans,
        "missing_theme_categories_by_city": missing_categories,
        "plan_launch_target_met": all(count >= PLAN_COUNT for count in plans.values()),
        "status": "requires_human_evidence_review",
    }
    if photo_directory is not None:
        report["distinct_photo_files_verified"] = _verify_photo_files(editions, photo_directory)
    return report


def main() -> None:
    """Run read-only preflight on an immutable candidate file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("--photo-dir", type=Path, help="Directory of downloaded photos named by SHA-256.")
    args = parser.parse_args()
    try:
        result = review_batch(args.batch.read_bytes(), photo_directory=args.photo_dir)
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
