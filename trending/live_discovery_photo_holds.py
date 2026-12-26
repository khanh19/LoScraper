"""Apply reviewed image rejections to exact venue and photo combinations."""

from __future__ import annotations

import json
from dataclasses import dataclass

from trending.live_discovery_review import (
    HEX_DIGEST,
    Edition,
    VenueEvidence,
    public_https,
)


@dataclass(frozen=True)
class PhotoHold:
    """Record why an existing file may not represent this branch."""

    place_id: str
    photo_sha256: str
    reason: str
    source: str


PhotoHolds = dict[tuple[str, str], PhotoHold]


def read_photo_holds(payload: bytes) -> PhotoHolds:
    """Require explicit reasons and original source links for held photos."""
    rows = json.loads(payload)
    if not isinstance(rows, list):
        raise TypeError("Expected an array of reviewed photo holds.")
    holds: PhotoHolds = {}
    for row in rows:
        hold = PhotoHold(**row)
        if not hold.place_id.strip() or not HEX_DIGEST.fullmatch(hold.photo_sha256):
            raise ValueError("A photo hold requires an exact branch and photo digest.")
        if not hold.reason.strip() or not public_https(hold.source):
            raise ValueError("A photo hold requires a reason and original HTTPS evidence.")
        key = (hold.place_id, hold.photo_sha256)
        if key in holds:
            raise ValueError("Duplicate photo hold for an exact branch and digest.")
        holds[key] = hold
    return holds


def venue_photo_hold(venue: VenueEvidence, holds: PhotoHolds) -> PhotoHold | None:
    """Permit replacement evidence for the same branch when its bytes differ."""
    return holds.get((venue.place_id, venue.photo_sha256))


def check_photo_holds(editions: list[Edition], holds: PhotoHolds) -> None:
    """Protect a preview from an approved batch superseded by a photo rejection."""
    for edition in editions:
        if any(venue_photo_hold(venue, holds) for venue in edition.venues):
            raise ValueError(f"{edition.city}/{edition.key} contains a rejected venue photo.")
