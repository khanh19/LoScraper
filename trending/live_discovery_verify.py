"""Verify a digest-pinned Discover preview through the same public API the app uses."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode, urlsplit

import requests

from trending.live_discovery_rehearse import edition_slug
from trending.live_discovery_review import Edition, VenueEvidence, read_editions

STAGING_URL = "https://staging-loappbackend-a9f2.encr.app"
PreviewState = Literal["active", "withdrawn"]
JsonObject = dict[str, object]
Fetch = Callable[[str], tuple[int, object]]


def api_origin(value: str) -> str:
    """Limit rehearsals to the known staging app and local Encore instances."""
    origin = value.rstrip("/")
    parsed = urlsplit(origin)
    if origin == STAGING_URL:
        return origin
    if (
        parsed.scheme == "http"
        and parsed.hostname == "127.0.0.1"
        and parsed.port
        and parsed.netloc == f"127.0.0.1:{parsed.port}"
        and not (parsed.path or parsed.query or parsed.fragment)
    ):
        return origin
    raise ValueError("Use the staging API or an explicit IPv4 loopback port.")


def json_object(value: object) -> JsonObject:
    """Reject malformed API objects before checking individual fields."""
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise TypeError("expected_json_object")
    return dict(value)


def object_list(value: object, *, nullable: bool = False) -> list[JsonObject]:
    """Normalize Go's nil slices only on feed endpoints that use them."""
    if nullable and value is None:
        return []
    if not isinstance(value, list):
        raise TypeError("expected_json_list")
    return [json_object(entry) for entry in value]


def get_json(origin: str, path: str) -> tuple[int, object]:
    """Fetch without redirects so a response cannot switch the test environment."""
    try:
        with requests.get(
            origin + path,
            timeout=(5, 15),
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.status_code != 200:
                return response.status_code, None
            content = bytearray()
            for chunk in response.iter_content(chunk_size=32768):
                content.extend(chunk)
                if len(content) > 2_000_000:
                    raise ValueError("api_response_too_large")
            return 200, json.loads(content)
    except requests.RequestException as error:
        raise ValueError("api_request_failed") from error
    except (ValueError, UnicodeError) as error:
        raise ValueError("api_response_invalid") from error


def check_venue(entry: JsonObject, venue: VenueEvidence, position: int) -> None:
    """Require the reviewed branch and displayed licensed image at each position."""
    if entry.get("stop_order") != position or venue.place_id not in (
        entry.get("place_id"),
        entry.get("google_place_id"),
    ):
        raise ValueError(f"venue_{position}_order_or_identity")
    if (
        entry.get("image_url") != venue.photo_url
        or entry.get("photo_source_url") != venue.photo_source
        or entry.get("photo_provider") != "licensed"
    ):
        raise ValueError(f"venue_{position}_photo")
    credit = entry.get("photo_credit")
    if not isinstance(credit, str) or not credit.strip():
        raise ValueError(f"venue_{position}_photo_credit")


def check_detail(detail: JsonObject, edition: Edition, slug: str) -> None:
    """Verify the API's visible edition metadata, ranks and stop details."""
    if detail.get("slug") != slug or detail.get("city_slug") != edition.city:
        raise ValueError("detail_edition_identity")
    entries = object_list(detail.get("entries"))
    if len(entries) != len(edition.venues):
        raise ValueError("detail_venue_count")
    if edition.kind == "plan" and len(edition.timings) != len(edition.venues):
        raise ValueError("batch_plan_missing_timings")
    for position, (entry, venue) in enumerate(
        zip(entries, edition.venues, strict=True), 1
    ):
        check_venue(entry, venue, position)
        if edition.kind == "plan":
            timing = edition.timings[position - 1]
            if (
                entry.get("time_label"),
                entry.get("activity_type"),
                entry.get("note"),
            ) != (
                timing.arrival,
                timing.activity_type,
                timing.note,
            ):
                raise ValueError(f"venue_{position}_timing_or_description")


def read_feed(fetch: Fetch, city: str, kind: str) -> list[JsonObject]:
    """Read the city feed that links to this type of edition."""
    if kind == "theme":
        path = "/discover/top-area?" + urlencode({"city_slug": city})
        key = "themes"
    else:
        path = "/plans?" + urlencode({"editorial_only": "true", "city_slug": city})
        key = "plans"
    status, data = fetch(path)
    if status != 200:
        raise ValueError(f"feed_http_{status}")
    feed = json_object(data)
    if key not in feed:
        raise ValueError(f"feed_missing_{key}")
    return object_list(feed[key], nullable=True)


def verify_edition(
    fetch: Fetch,
    *,
    edition: Edition,
    slug: str,
    cards: list[JsonObject],
    state: PreviewState,
) -> None:
    """Check public discoverability and detail availability for the same edition."""
    matching = [card for card in cards if card.get("slug") == slug]
    detail_status, body = fetch(f"/lists/details/{slug}")
    if state == "withdrawn":
        if matching or detail_status != 404:
            raise ValueError(
                f"withdrawal_feed_{len(matching)}_detail_http_{detail_status}"
            )
        return
    if len(matching) != 1:
        raise ValueError(f"active_feed_card_count_{len(matching)}")
    if detail_status != 200:
        raise ValueError(f"detail_http_{detail_status}")
    detail = json_object(json_object(body).get("list"))
    check_detail(detail, edition, slug)
    if edition.kind == "plan":
        if matching[0].get("stops_count") != len(edition.venues):
            raise ValueError("feed_stop_count")
    else:
        check_theme_card(matching[0], detail, edition)


def check_theme_card(card: JsonObject, detail: JsonObject, edition: Edition) -> None:
    """Verify the rank and image used by the Discover card itself."""
    if card.get("theme_key") != edition.key:
        raise ValueError("feed_theme_key")
    card_venues = object_list(card.get("venues"))
    entries = object_list(detail.get("entries"))
    if len(card_venues) != len(entries):
        raise ValueError("feed_venue_count")
    for position, (card_venue, entry) in enumerate(
        zip(card_venues, entries, strict=True), 1
    ):
        if (card_venue.get("place_id"), card_venue.get("image_url")) != (
            entry.get("place_id"),
            entry.get("image_url"),
        ):
            raise ValueError(f"feed_venue_{position}_image_or_identity")


def verify_batch(
    payload: bytes, *, digest: str, state: PreviewState, fetch: Fetch
) -> list[JsonObject]:
    """Report all edition failures from a consistent feed response per city and kind."""
    if hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError("The batch bytes do not match the reviewed SHA-256.")
    editions = read_editions(payload)
    feeds: dict[tuple[str, str], list[JsonObject] | TypeError | ValueError] = {}
    for city, kind in sorted({(edition.city, edition.kind) for edition in editions}):
        try:
            feeds[city, kind] = read_feed(fetch, city, kind)
        except (TypeError, ValueError) as error:
            feeds[city, kind] = error
    return [
        edition_result(fetch, edition, digest, state, feeds[edition.city, edition.kind])
        for edition in editions
    ]


def edition_result(
    fetch: Fetch,
    edition: Edition,
    digest: str,
    state: PreviewState,
    feed: list[JsonObject] | TypeError | ValueError,
) -> JsonObject:
    """Retain evidence for other editions when one feed or detail fails."""
    slug = edition_slug(edition, digest)
    report: JsonObject = {"city": edition.city, "kind": edition.kind, "slug": slug}
    try:
        if isinstance(feed, (TypeError, ValueError)):
            raise feed
        verify_edition(fetch, edition=edition, slug=slug, cards=feed, state=state)
    except (TypeError, ValueError) as error:
        report["hold"] = str(error)
    else:
        report["verified_entries"] = len(edition.venues) if state == "active" else 0
    return report


def main() -> None:
    """Write a read-only API receipt for the exact requested batch and state."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", choices=("active", "withdrawn"))
    parser.add_argument("batch", type=Path)
    parser.add_argument("--reviewed-sha256", required=True)
    parser.add_argument("--api", default=STAGING_URL)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        origin = api_origin(args.api)
        editions = verify_batch(
            args.batch.read_bytes(),
            digest=args.reviewed_sha256,
            state=args.state,
            fetch=lambda path: get_json(origin, path),
        )
        report = {
            "api_origin": origin,
            "state": args.state,
            "batch_sha256": args.reviewed_sha256,
            "checked_at": datetime.now(UTC).isoformat(),
            "editions": editions,
        }
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
            output.write("\n")
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))
    if any("hold" in edition for edition in editions):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
