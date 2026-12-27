"""Check that a reviewed Discover batch still serves its exact venue photos."""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image
from requests import RequestException

from trending.http import FetchError, fetch_failure_reason, public_url
from trending.live_discovery_commons import (
    COMMONS_HOST,
    PHOTO_FORMATS,
    cache_photo,
    fetch_photo,
    license_url,
)
from trending.live_discovery_commons_grant import (
    COMMONS_PAGE_LIMIT,
    commons_grant_matches,
)
from trending.live_discovery_flickr import (
    FLICKR_PAGE_HOSTS,
    FLICKR_PAGE_LIMIT,
    flickr_grant_matches,
)
from trending.live_discovery_panoramax import (
    ITEM_METADATA_LIMIT,
    PANORAMAX_IMAGE_HOSTS,
    PANORAMAX_SOURCE_HOST,
    panoramax_grant_matches,
)
from trending.live_discovery_photographer import (
    PHOTOGRAPHER_HOST,
    photographer_grant_matches,
)
from trending.live_discovery_review import (
    YOUTUBE_PHOTO_HOSTS,
    Edition,
    VenueEvidence,
    photo_matches_source,
    public_https,
    read_editions,
    reviewed_photo_license,
)
from trending.live_discovery_youtube_grant import (
    YOUTUBE_GRANT_HOST,
    YOUTUBE_REUSE_LICENSE,
    YOUTUBE_WATCH_LIMIT,
    watch_url,
    youtube_grant_matches,
)

IMAGE_HOSTS_WITH_LIVE_GRANTS = PANORAMAX_IMAGE_HOSTS | {PHOTOGRAPHER_HOST}
GRANT_PAGE_LIMITS = {
    COMMONS_HOST: COMMONS_PAGE_LIMIT,
    PHOTOGRAPHER_HOST: ITEM_METADATA_LIMIT,
    PANORAMAX_SOURCE_HOST: ITEM_METADATA_LIMIT,
    YOUTUBE_GRANT_HOST: YOUTUBE_WATCH_LIMIT,
    **dict.fromkeys(FLICKR_PAGE_HOSTS, FLICKR_PAGE_LIMIT),
}
DEFAULT_IMAGE_HOSTS = frozenset(
    {
        "live.staticflickr.com",
        "thumb.wikimedia.org",
        "upload.wikimedia.org",
    }
) | YOUTUBE_PHOTO_HOSTS | IMAGE_HOSTS_WITH_LIVE_GRANTS
HOST_INTERVAL_SECONDS = 1
LIVE_PHOTO_MAX_AGE = timedelta(hours=24)


@dataclass(frozen=True)
class PhotoCheck:
    """Tie one result to the exact venue, display URL and reviewed photo bytes."""

    place_id: str
    url: str
    sha256: str
    status: str
    reason: str | None = None


def check_live_grant(venue: VenueEvidence) -> str | None:
    """Require the original provider's current grant before loading image bytes."""
    source_url = watch_url(venue.photo_source) or venue.photo_source
    source = urlsplit(source_url)
    if source.hostname != source.netloc:
        return "unverified_photo_source"
    try:
        public_url(source_url)
        payload = fetch_photo(source_url, byte_limit=GRANT_PAGE_LIMITS[source.netloc])
    except (FetchError, RequestException) as error:
        reason = fetch_failure_reason(error)
        return "photo_source_throttled" if reason == "photo_http_429" else reason
    return None if verified_live_grant(venue, payload, source_url=source_url) else "unverified_photo_source"


def verified_live_grant(venue: VenueEvidence, payload: bytes, *, source_url: str) -> bool:
    """Validate the correct provider's file-level license record."""
    source_host = urlsplit(source_url).hostname
    if source_host == YOUTUBE_GRANT_HOST:
        return license_url(venue.photo_license) == YOUTUBE_REUSE_LICENSE and youtube_grant_matches(
            payload, source_url=source_url,
        )
    if source_host == COMMONS_HOST:
        return commons_grant_matches(
            payload=payload, source_url=venue.photo_source, image_url=venue.original_image_url,
            reviewed_license=venue.photo_license,
        )
    if source_host in FLICKR_PAGE_HOSTS:
        return flickr_grant_matches(
            payload, source_url=venue.photo_source, image_url=venue.original_image_url,
            reviewed_license=venue.photo_license,
        )
    verify = (
        photographer_grant_matches
        if source_host == PHOTOGRAPHER_HOST
        else panoramax_grant_matches
    )
    return verify(payload, source_url=venue.photo_source, image_url=venue.original_image_url)


def live_grant_host(venue: VenueEvidence) -> str | None:
    """Group equivalent source hosts into a single rate limit."""
    source_host = urlsplit(venue.photo_source).hostname
    if watch_url(venue.photo_source) is not None:
        return YOUTUBE_GRANT_HOST
    if source_host in FLICKR_PAGE_HOSTS:
        return "www.flickr.com"
    if source_host is not None and source_host in GRANT_PAGE_LIMITS:
        return source_host
    return None


def check_photo(
    venue: VenueEvidence,
    *,
    allowed_hosts: frozenset[str],
    photo_cache: Path | None = None,
) -> PhotoCheck:
    """Fetch the reviewed URL without redirects and verify the bytes decode."""
    url = venue.photo_url
    parts = urlsplit(url)
    host = parts.hostname
    if not public_https(url) or host not in allowed_hosts or parts.netloc != host:
        return PhotoCheck(
            venue.place_id, url, venue.photo_sha256, "held", "unapproved_image_host"
        )
    if not public_https(venue.photo_source) or not reviewed_photo_license(venue):
        return PhotoCheck(
            venue.place_id, url, venue.photo_sha256, "held", "unverified_photo_license"
        )
    if not photo_matches_source(venue):
        return PhotoCheck(
            venue.place_id, url, venue.photo_sha256, "held", "photo_source_mismatch"
        )
    if live_grant_host(venue) and (reason := check_live_grant(venue)) is not None:
        return PhotoCheck(venue.place_id, url, venue.photo_sha256, "held", reason)
    try:
        # Validate the destination without changing the reviewed path or query.
        public_url(url)
        data = fetch_photo(url)
    except (FetchError, RequestException) as error:
        return PhotoCheck(
            venue.place_id, url, venue.photo_sha256, "held", fetch_failure_reason(error)
        )
    if hashlib.sha256(data).hexdigest() != venue.photo_sha256:
        return PhotoCheck(
            venue.place_id, url, venue.photo_sha256, "held", "photo_digest_mismatch"
        )
    try:
        with Image.open(BytesIO(data), formats=PHOTO_FORMATS) as image:
            image.load()
    except (OSError, Image.DecompressionBombError):
        return PhotoCheck(
            venue.place_id, url, venue.photo_sha256, "held", "photo_not_decodable"
        )
    if photo_cache is not None:
        cache_photo(photo_cache / venue.photo_sha256, data)
    return PhotoCheck(venue.place_id, url, venue.photo_sha256, "verified")


def read_photo_check(row: object) -> PhotoCheck:
    """Read the status and exact photo identity from a live audit row."""
    if not isinstance(row, dict):
        raise TypeError("The live photo report has an invalid photo result.")
    place_id, url, digest = row.get("place_id"), row.get("url"), row.get("sha256")
    if (
        not isinstance(place_id, str)
        or not isinstance(url, str)
        or not isinstance(digest, str)
    ):
        raise TypeError("The live photo report has an invalid image identity.")
    status, reason = row.get("status"), row.get("reason")
    if status == "verified" and reason is None:
        return PhotoCheck(place_id, url, digest, "verified")
    if status == "held" and isinstance(reason, str) and reason.strip():
        return PhotoCheck(place_id, url, digest, "held", reason)
    raise ValueError("The live photo report has an unverified image or an inconsistent outcome.")


def verify_live_photo_receipt(
    payload: bytes,
    *,
    editions: list[Edition],
    expected_digest: str,
    now: datetime,
) -> None:
    """Require a recent live fetch and digest match for every photo in the batch."""
    checks = read_live_photo_receipt(payload, editions=editions, expected_digest=expected_digest, now=now)
    if any(check.status != "verified" for check in checks):
        raise ValueError("The live photo report has an unverified image.")


def read_live_photo_receipt(
    payload: bytes,
    *,
    editions: list[Edition],
    expected_digest: str,
    now: datetime,
) -> list[PhotoCheck]:
    """Accept a complete, recent audit for the exact packet, including held photos."""
    report = json.loads(payload)
    if not isinstance(report, dict) or report.get("batch_sha256") != expected_digest:
        raise ValueError(
            "The live photo report does not match the reviewed batch SHA-256."
        )
    stamp = report.get("checked_at")
    if not isinstance(stamp, str):
        raise TypeError("The live photo report has no check timestamp.")
    checked_at = datetime.fromisoformat(stamp)
    if checked_at.tzinfo is None or not now - LIVE_PHOTO_MAX_AGE <= checked_at <= now:
        raise ValueError(
            "The live photo report requires a check within the past 24 hours."
        )
    photos = report.get("photos")
    if not isinstance(photos, list):
        raise TypeError("The live photo report has no photo results.")
    expected = {
        (venue.place_id, venue.photo_url, venue.photo_sha256)
        for edition in editions
        for venue in edition.venues
    }
    checks = [read_photo_check(row) for row in photos]
    observed = {(check.place_id, check.url, check.sha256) for check in checks}
    count = len(expected)
    if observed != expected or len(photos) != count:
        raise ValueError(
            "The live photo report must cover every reviewed image exactly once."
        )
    if (
        type(report.get("checked")) is not int
        or type(report.get("verified")) is not int
        or report["checked"] != count
        or report["verified"] != sum(check.status == "verified" for check in checks)
    ):
        raise ValueError("The live photo report counts do not match its photo results.")
    return checks


def audit_photos(
    payload: bytes,
    *,
    expected_digest: str,
    allowed_hosts: frozenset[str],
    photo_cache: Path | None = None,
) -> list[PhotoCheck]:
    """Verify each distinct reviewed photo and suspend a host at its first 429."""
    if hashlib.sha256(payload).hexdigest() != expected_digest:
        raise ValueError("The batch bytes do not match the reviewed SHA-256.")
    venues = {
        (venue.place_id, venue.photo_url, venue.photo_sha256): venue
        for edition in read_editions(payload)
        for venue in edition.venues
    }
    return audit_venues(
        venues.values(), allowed_hosts=allowed_hosts, photo_cache=photo_cache
    )


def audit_venues(
    venues: Iterable[VenueEvidence],
    *,
    allowed_hosts: frozenset[str],
    photo_cache: Path | None = None,
) -> list[PhotoCheck]:
    """Pace requests per provider so a full batch does not burst a public CDN."""
    checks = []
    throttled: set[str | None] = set()
    last_request: dict[str | None, float] = {}
    for venue in venues:
        host = urlsplit(venue.photo_url).hostname
        source_host = live_grant_host(venue) or host
        if host in throttled or source_host in throttled:
            checks.append(
                PhotoCheck(
                    venue.place_id,
                    venue.photo_url,
                    venue.photo_sha256,
                    "held",
                    "image_host_throttled" if host in throttled else "photo_source_throttled",
                )
            )
            continue
        wait = (
            max(last_request.get(host, float("-inf")), last_request.get(source_host, float("-inf")))
            + HOST_INTERVAL_SECONDS
            - time.monotonic()
        )
        if wait > 0:
            time.sleep(wait)
        result = check_photo(
            venue, allowed_hosts=allowed_hosts, photo_cache=photo_cache
        )
        last_request[host] = time.monotonic()
        last_request[source_host] = last_request[host]
        checks.append(result)
        if result.reason == "photo_http_429":
            throttled.add(host)
        if result.reason == "photo_source_throttled":
            throttled.add(source_host)
    return checks


def main() -> None:
    """Write a digest-pinned live photo report and fail if any venue is held."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("--reviewed-sha256", required=True)
    parser.add_argument("--allow-host", action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--restore-photo-cache",
        type=Path,
        help="Store only decoded photos whose bytes match the reviewed SHA-256.",
    )
    args = parser.parse_args()
    try:
        payload = args.batch.read_bytes()
        with args.output.open("x", encoding="utf-8") as output:
            checks = audit_photos(
                payload,
                expected_digest=args.reviewed_sha256,
                allowed_hosts=DEFAULT_IMAGE_HOSTS.union(args.allow_host),
                photo_cache=args.restore_photo_cache,
            )
            report = {
                "batch_sha256": args.reviewed_sha256,
                "checked_at": datetime.now(UTC).isoformat(),
                "checked": len(checks),
                "verified": sum(check.status == "verified" for check in checks),
                "photos": [asdict(check) for check in checks],
            }
            json.dump(report, output, ensure_ascii=False, indent=2)
            output.write("\n")
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))
    if report["verified"] != report["checked"]:
        parser.exit(
            2, "Some reviewed photos could not be verified. See the audit report.\n"
        )


if __name__ == "__main__":
    main()
