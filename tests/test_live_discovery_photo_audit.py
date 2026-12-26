"""Verify the live photo check stops on changed bytes and provider throttling."""

import json
from dataclasses import asdict, replace
from hashlib import sha256
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from trending.http import FetchError
from trending.live_discovery_photo_audit import audit_photos, audit_venues, check_photo
from trending.live_discovery_review import VenueEvidence

HOSTS = frozenset({"photos.example.org", "images.example.org"})
PHOTO = "https://photos.example.org/venue.jpg?width=960"


def reviewed_venue(photo: bytes, *, url: str = PHOTO) -> VenueEvidence:
    """Create an exact-branch review fixture without contacting a provider."""
    evidence = "https://example.org/branch"
    return VenueEvidence(
        "venue-1",
        "hanoi",
        evidence,
        evidence,
        evidence,
        "https://creativecommons.org/licenses/by/4.0/",
        url,
        sha256(photo).hexdigest(),
    )


class LivePhotoAuditTests(TestCase):
    """Keep offline tests independent of live image hosts."""

    def test_verified_image_keeps_original_url_and_query(self) -> None:
        with BytesIO() as buffer:
            Image.new("RGB", (2, 2), "red").save(buffer, format="PNG")
            photo = buffer.getvalue()
        venue = reviewed_venue(photo)
        with (
            patch("trending.live_discovery_photo_audit.public_url"),
            patch(
                "trending.live_discovery_photo_audit.fetch_photo", return_value=photo
            ) as fetch,
        ):
            result = check_photo(venue, allowed_hosts=HOSTS)
        self.assertEqual(result.status, "verified")
        fetch.assert_called_once_with(PHOTO)

    def test_changed_and_undecodable_photos_are_held(self) -> None:
        with (
            patch("trending.live_discovery_photo_audit.public_url"),
            patch(
                "trending.live_discovery_photo_audit.fetch_photo",
                return_value=b"not a photo",
            ),
        ):
            changed = check_photo(reviewed_venue(b"original"), allowed_hosts=HOSTS)
            bad = check_photo(reviewed_venue(b"not a photo"), allowed_hosts=HOSTS)
        self.assertEqual(changed.reason, "photo_digest_mismatch")
        self.assertEqual(bad.reason, "photo_not_decodable")

    def test_unapproved_host_never_reaches_the_network(self) -> None:
        venue = reviewed_venue(
            b"original", url="https://photos.example.org:8080/venue.jpg"
        )
        with patch("trending.live_discovery_photo_audit.public_url") as validate:
            result = check_photo(venue, allowed_hosts=HOSTS)
        self.assertEqual(result.reason, "unapproved_image_host")
        validate.assert_not_called()

    def test_throttled_host_does_not_stop_the_other_provider(self) -> None:
        first = reviewed_venue(b"original")
        second = replace(first, place_id="venue-2")
        third = reviewed_venue(
            b"original", url="https://images.example.org/different.jpg"
        )
        with (
            patch("trending.live_discovery_photo_audit.public_url"),
            patch(
                "trending.live_discovery_photo_audit.fetch_photo",
                side_effect=[
                    FetchError("photo_http_429"),
                    FetchError("photo_http_404"),
                ],
            ) as fetch,
        ):
            checks = audit_venues([first, second, third], allowed_hosts=HOSTS)
        self.assertEqual(
            [check.reason for check in checks],
            ["photo_http_429", "image_host_throttled", "photo_http_404"],
        )
        self.assertEqual(fetch.call_count, 2)

    def test_batch_pin_is_checked_and_reused_photos_are_fetched_once(self) -> None:
        venue = asdict(reviewed_venue(b"original"))
        present = {"kind": "plan", "key": "walk", "city": "hanoi", "venues": [venue]}
        payload = json.dumps([present, {**present, "key": "another-walk"}]).encode()
        with (
            patch("trending.live_discovery_photo_audit.public_url"),
            patch(
                "trending.live_discovery_photo_audit.fetch_photo",
                return_value=b"original",
            ) as fetch,
        ):
            with self.assertRaisesRegex(ValueError, "reviewed SHA-256"):
                audit_photos(payload, expected_digest="a" * 64, allowed_hosts=HOSTS)
            fetch.assert_not_called()
            checks = audit_photos(
                payload,
                expected_digest=sha256(payload).hexdigest(),
                allowed_hosts=HOSTS,
            )
        self.assertEqual(len(checks), 1)
        fetch.assert_called_once_with(PHOTO)
