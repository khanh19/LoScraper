"""Check that a reviewed Discover batch still serves its exact venue photos."""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image
from requests import RequestException

from trending.http import FetchError, fetch_failure_reason, public_url
from trending.live_discovery_commons import PHOTO_FORMATS, fetch_photo
from trending.live_discovery_review import VenueEvidence, public_https, read_editions

DEFAULT_IMAGE_HOSTS = frozenset(
    {
        "live.staticflickr.com",
        "thumb.wikimedia.org",
        "upload.wikimedia.org",
    }
)
HOST_INTERVAL_SECONDS = 1


@dataclass(frozen=True)
class PhotoCheck:
    """Tie one result to the exact venue, display URL and reviewed photo bytes."""

    place_id: str
    url: str
    sha256: str
    status: str
    reason: str | None = None


def check_photo(venue: VenueEvidence, *, allowed_hosts: frozenset[str]) -> PhotoCheck:
    """Fetch the reviewed URL without redirects and verify the bytes decode."""
    url = venue.photo_url
    parts = urlsplit(url)
    host = parts.hostname
    if not public_https(url) or host not in allowed_hosts or parts.netloc != host:
        return PhotoCheck(
            venue.place_id, url, venue.photo_sha256, "held", "unapproved_image_host"
        )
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
    return PhotoCheck(venue.place_id, url, venue.photo_sha256, "verified")


def audit_photos(
    payload: bytes,
    *,
    expected_digest: str,
    allowed_hosts: frozenset[str],
) -> list[PhotoCheck]:
    """Verify each distinct reviewed photo and suspend a host at its first 429."""
    if hashlib.sha256(payload).hexdigest() != expected_digest:
        raise ValueError("The batch bytes do not match the reviewed SHA-256.")
    venues = {
        (venue.place_id, venue.photo_url, venue.photo_sha256): venue
        for edition in read_editions(payload)
        for venue in edition.venues
    }
    return audit_venues(venues.values(), allowed_hosts=allowed_hosts)


def audit_venues(
    venues: Iterable[VenueEvidence],
    *,
    allowed_hosts: frozenset[str],
) -> list[PhotoCheck]:
    """Pace requests per provider so a full batch does not burst a public CDN."""
    checks = []
    throttled: set[str | None] = set()
    last_request: dict[str | None, float] = {}
    for venue in venues:
        host = urlsplit(venue.photo_url).hostname
        if host in throttled:
            checks.append(
                PhotoCheck(
                    venue.place_id,
                    venue.photo_url,
                    venue.photo_sha256,
                    "held",
                    "image_host_throttled",
                )
            )
            continue
        wait = (
            last_request.get(host, float("-inf"))
            + HOST_INTERVAL_SECONDS
            - time.monotonic()
        )
        if wait > 0:
            time.sleep(wait)
        result = check_photo(venue, allowed_hosts=allowed_hosts)
        last_request[host] = time.monotonic()
        checks.append(result)
        if result.reason == "photo_http_429":
            throttled.add(host)
    return checks


def main() -> None:
    """Write a digest-pinned live photo report and fail if any venue is held."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("--reviewed-sha256", required=True)
    parser.add_argument("--allow-host", action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        payload = args.batch.read_bytes()
        with args.output.open("x", encoding="utf-8") as output:
            checks = audit_photos(
                payload,
                expected_digest=args.reviewed_sha256,
                allowed_hosts=DEFAULT_IMAGE_HOSTS.union(args.allow_host),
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
