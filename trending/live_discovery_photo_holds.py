"""Apply reviewed holds to exact venue branches or their photos."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass

from trending.live_discovery_review import (
    HEX_DIGEST,
    Edition,
    VenueEvidence,
    public_https,
)


@dataclass(frozen=True)
class PhotoHold:
    """Record why a branch or a particular photo cannot enter a batch."""

    place_id: str
    photo_sha256: str | None
    reason: str
    source: str
    delivery_url: str | None = None


    def record(self) -> dict[str, object]:
        """Preserve the existing report shape for branch and digest holds."""
        record = asdict(self)
        if self.delivery_url is None:
            del record["delivery_url"]
        return record


PhotoHolds = dict[tuple[str, str | None, str | None], PhotoHold]


def read_photo_holds(payload: bytes) -> PhotoHolds:
    """Require exact branch IDs, reasons and original source links for holds."""
    rows = json.loads(payload)
    if not isinstance(rows, list):
        raise TypeError("Expected an array of reviewed branch or photo holds.")
    holds: PhotoHolds = {}
    for row in rows:
        hold = PhotoHold(**row)
        if not isinstance(hold.place_id, str) or not hold.place_id.strip():
            raise ValueError("A review hold requires an exact branch ID.")
        digest = hold.photo_sha256
        if digest is not None and (not isinstance(digest, str) or not HEX_DIGEST.fullmatch(digest)):
            raise ValueError("Supply a valid photo digest or null to hold the branch.")
        if not hold.reason.strip() or not public_https(hold.source):
            raise ValueError("A review hold requires a reason and original HTTPS evidence.")
        if hold.delivery_url is not None and (digest is None or not public_https(hold.delivery_url)):
            raise ValueError("A delivery hold requires an exact photo digest and HTTPS display URL.")
        key = (hold.place_id, digest, hold.delivery_url)
        if key in holds:
            raise ValueError("Duplicate review hold for the same branch and photo scope.")
        holds[key] = hold
    return holds


def venue_photo_hold(venue: VenueEvidence, holds: PhotoHolds) -> PhotoHold | None:
    """Keep branch and photo holds in force when only the display URL changes."""
    return (
        holds.get((venue.place_id, None, None))
        or holds.get((venue.place_id, venue.photo_sha256, None))
        or holds.get((venue.place_id, venue.photo_sha256, venue.photo_url))
    )


def check_photo_holds(editions: list[Edition], holds: PhotoHolds) -> None:
    """Protect a preview when a later review holds a branch or image."""
    for edition in editions:
        for venue in edition.venues:
            hold = venue_photo_hold(venue, holds)
            if hold is None:
                continue
            if hold.photo_sha256 is None:
                raise ValueError(f"{edition.city}/{edition.key} contains a held venue branch: {hold.place_id}.")
            raise ValueError(f"{edition.city}/{edition.key} contains a rejected venue photo.")
