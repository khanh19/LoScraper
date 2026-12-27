"""Verify the live photo check stops on changed bytes and provider throttling."""

import json
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch

from PIL import Image

from trending.http import FetchError
from trending.live_discovery_flickr import FLICKR_PAGE_LIMIT
from trending.live_discovery_panoramax import ITEM_METADATA_LIMIT, PANORAMAX_LICENSE
from trending.live_discovery_photo_audit import (
    DEFAULT_IMAGE_HOSTS,
    PhotoCheck,
    audit_photos,
    audit_venues,
    check_photo,
    verify_live_photo_receipt,
)
from trending.live_discovery_photographer import PHOTOGRAPHER_LICENSE, PUBLISHER_DEED
from trending.live_discovery_review import (
    PHOTO_STORAGE_PREFIX,
    VenueEvidence,
    photo_matches_source,
    read_editions,
)

HOSTS = frozenset({"photos.example.org", "images.example.org"})
PHOTO = "https://photos.example.org/venue.jpg?width=960"
PANORAMAX_COLLECTION = "aaaaaaaa-1111-2222-3333-555555555555"
PANORAMAX_ITEM = "aabbccdd-1111-2222-3333-444444444444"
PANORAMAX_SOURCE = f"https://api.panoramax.xyz/api/collections/{PANORAMAX_COLLECTION}/items/{PANORAMAX_ITEM}"
PANORAMAX_IMAGE = "https://images.panoramax.basi.re/derivates/aa/bb/cc/dd/1111-2222-3333-444444444444/sd.jpg"
PANORAMAX_PROPERTIES = {
    "license": "CC-BY-SA-4.0",
    "geovisio:visibility": "anyone",
    "geovisio:status": "ready",
    "geovisio:producer": "Test photographer",
}
FLICKR_IMAGE = "https://live.staticflickr.com/65535/12345678_aabbcc_b.jpg"
FLICKR_SOURCE = "https://www.flickr.com/photos/12345678@N02/12345678/"
FLICKR_ORIGINAL = "https://www.flickr.com/photos/test-photographer/12345678/"
FLICKR_LICENSE = "https://creativecommons.org/licenses/by-sa/2.0/"
MIRROR_HOST = "aaaaaaaaaaaaaaaaaaaa.supabase.co"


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


def flickr_source_payload(**overrides: object) -> bytes:
    """Represent the published Flickr record for the same photo ID."""
    image = {
        "@type": "ImageObject",
        "acquireLicensePage": FLICKR_ORIGINAL,
        "contentUrl": FLICKR_IMAGE,
        "creator": {"name": "Test photographer"},
        "license": FLICKR_LICENSE,
    }
    data = json.dumps({"@graph": [{**image, **overrides}]})
    return f'<script type="application/ld+json">{data}</script>'.encode()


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

    def test_mirrored_photo_uses_original_grant_and_checks_mirror_bytes(self) -> None:
        with BytesIO() as buffer:
            Image.new("RGB", (8, 8), "red").save(buffer, format="JPEG")
            photo = buffer.getvalue()
        venue = reviewed_venue(photo)
        mirror = f"https://{MIRROR_HOST}{PHOTO_STORAGE_PREFIX}{venue.photo_sha256}.jpg"
        venue = replace(
            venue, photo_url=mirror, photo_original_url=FLICKR_IMAGE,
            photo_source=FLICKR_SOURCE, photo_license=FLICKR_LICENSE,
        )
        with (
            patch("trending.live_discovery_photo_audit.public_url"),
            patch("trending.live_discovery_photo_audit.fetch_photo") as fetch,
        ):
            self.assertEqual(check_photo(venue, allowed_hosts=DEFAULT_IMAGE_HOSTS).reason, "unapproved_image_host")
            fetch.assert_not_called()
            hosts = frozenset({MIRROR_HOST})
            fetch.side_effect = [flickr_source_payload(), photo, flickr_source_payload(), b"wrong bytes"]
            self.assertEqual(check_photo(venue, allowed_hosts=hosts).status, "verified")
            self.assertEqual(check_photo(venue, allowed_hosts=hosts).reason, "photo_digest_mismatch")
            self.assertEqual(fetch.call_args_list, [
                call(FLICKR_SOURCE, byte_limit=FLICKR_PAGE_LIMIT), call(mirror),
                call(FLICKR_SOURCE, byte_limit=FLICKR_PAGE_LIMIT), call(mirror),
            ])

    def test_mirror_rejects_unrelated_original_and_unpinned_delivery_path(self) -> None:
        venue = reviewed_venue(b"original")
        mirror = f"https://{MIRROR_HOST}{PHOTO_STORAGE_PREFIX}{venue.photo_sha256}.jpg"
        venue = replace(
            venue, photo_url=mirror, photo_original_url=FLICKR_IMAGE,
            photo_source=FLICKR_SOURCE, photo_license=FLICKR_LICENSE,
        )
        invalid = [
            replace(venue, photo_original_url=PHOTO),
            replace(venue, photo_url=mirror.replace(venue.photo_sha256, "e" * 64)),
            replace(venue, photo_url=f"{mirror}?download=true"),
            replace(venue, photo_original_url=None),
        ]
        with patch("trending.live_discovery_photo_audit.fetch_photo") as fetch:
            for draft in invalid:
                self.assertEqual(
                    check_photo(draft, allowed_hosts=frozenset({MIRROR_HOST})).reason, "photo_source_mismatch",
                )
            fetch.assert_not_called()

    def test_restore_writes_only_the_decodable_reviewed_photo(self) -> None:
        with BytesIO() as buffer:
            Image.new("RGB", (2, 2), "blue").save(buffer, format="PNG")
            photo = buffer.getvalue()
        venue = reviewed_venue(photo)
        with (
            TemporaryDirectory() as directory,
            patch("trending.live_discovery_photo_audit.public_url"),
            patch(
                "trending.live_discovery_photo_audit.fetch_photo",
                side_effect=[b"changed", photo],
            ),
        ):
            cache = Path(directory) / "reviewed"
            held = check_photo(venue, allowed_hosts=HOSTS, photo_cache=cache)
            self.assertEqual(held.reason, "photo_digest_mismatch")
            self.assertFalse(cache.exists())
            verified = check_photo(venue, allowed_hosts=HOSTS, photo_cache=cache)
            self.assertEqual(verified.status, "verified")
            self.assertEqual((cache / venue.photo_sha256).read_bytes(), photo)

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

    def test_youtube_source_mismatch_and_uncleared_license_stop_before_fetch(self) -> None:
        venue = replace(
            reviewed_venue(b"reviewed photo", url="https://i.ytimg.com/vi/Exact123_45/hq1.jpg"),
            photo_source="https://youtu.be/Other123_45",
        )
        denied = replace(
            venue,
            photo_source="https://youtu.be/Exact123_45",
            photo_license="https://creativecommons.org/licenses/by-nc/4.0/",
        )
        with patch("trending.live_discovery_photo_audit.public_url") as validate:
            mismatch = check_photo(venue, allowed_hosts=DEFAULT_IMAGE_HOSTS)
            uncleared = check_photo(denied, allowed_hosts=DEFAULT_IMAGE_HOSTS)
        self.assertEqual(mismatch.reason, "photo_source_mismatch")
        self.assertEqual(uncleared.reason, "unverified_photo_license")
        validate.assert_not_called()

    def test_youtube_preview_sheet_requires_exact_video_and_digest_pinned_mirror(self) -> None:
        source = "https://www.youtube.com/watch?v=Exact123_45"
        preview = "https://i.ytimg.com/sb/Exact123_45/storyboard3_L3/M10.jpg"
        venue = replace(reviewed_venue(b"display frame", url=preview), photo_source=source)
        mirror = f"https://{MIRROR_HOST}{PHOTO_STORAGE_PREFIX}{venue.photo_sha256}.jpg"
        reviewed = replace(venue, photo_url=mirror, photo_original_url=preview)
        self.assertTrue(photo_matches_source(reviewed))
        self.assertFalse(photo_matches_source(venue))
        for rejected in (
            replace(reviewed, photo_source="https://www.youtube.com/watch?v=Other123_45"),
            replace(reviewed, photo_original_url=preview + "?signature=temporary"),
            replace(reviewed, photo_original_url=preview.replace("i.ytimg.com", "img.youtube.com")),
            replace(reviewed, photo_url=mirror.replace(venue.photo_sha256, "f" * 64)),
        ):
            self.assertFalse(photo_matches_source(rejected))

    def test_panoramax_checks_current_grant_and_display_asset_before_fetching_photo(self) -> None:
        with BytesIO() as buffer:
            Image.new("RGB", (2, 2)).save(buffer, format="JPEG")
            photo = buffer.getvalue()
        venue = replace(
            reviewed_venue(photo, url=PANORAMAX_IMAGE),
            photo_source=PANORAMAX_SOURCE, photo_license=PANORAMAX_LICENSE,
        )
        item = {
            "id": PANORAMAX_ITEM, "collection": PANORAMAX_COLLECTION,
            "properties": PANORAMAX_PROPERTIES,
            "assets": {"sd": {"href": PANORAMAX_IMAGE, "type": "image/jpeg"}},
        }
        with (
            patch("trending.live_discovery_photo_audit.public_url"),
            patch(
                "trending.live_discovery_photo_audit.fetch_photo",
                side_effect=[json.dumps(item).encode(), photo],
            ) as fetch,
        ):
            result = check_photo(venue, allowed_hosts=DEFAULT_IMAGE_HOSTS)
        self.assertEqual(result.status, "verified")
        self.assertEqual(fetch.call_args_list, [
            call(PANORAMAX_SOURCE, byte_limit=ITEM_METADATA_LIMIT), call(PANORAMAX_IMAGE),
        ])

    def test_panoramax_holds_a_withdrawn_grant_or_replaced_display_asset(self) -> None:
        venue = replace(
            reviewed_venue(b"reviewed photo", url=PANORAMAX_IMAGE),
            photo_source=PANORAMAX_SOURCE, photo_license=PANORAMAX_LICENSE,
        )
        item = {
            "id": PANORAMAX_ITEM, "collection": PANORAMAX_COLLECTION,
            "properties": PANORAMAX_PROPERTIES,
            "assets": {"sd": {"href": PANORAMAX_IMAGE, "type": "image/jpeg"}},
        }
        rejected = (
            dict(item, properties={**PANORAMAX_PROPERTIES, "geovisio:visibility": "private"}),
            dict(item, properties={**PANORAMAX_PROPERTIES, "license": "CC-BY-NC-4.0"}),
            dict(item, assets={"sd": {"href": "https://another.example/sd.jpg", "type": "image/jpeg"}}),
        )
        for changed_item in rejected:
            with (
                self.subTest(item=changed_item),
                patch("trending.live_discovery_photo_audit.public_url"),
                patch(
                    "trending.live_discovery_photo_audit.fetch_photo",
                    return_value=json.dumps(changed_item).encode(),
                ) as fetch,
            ):
                result = check_photo(venue, allowed_hosts=DEFAULT_IMAGE_HOSTS)
            self.assertEqual(result.reason, "unverified_photo_source")
            fetch.assert_called_once_with(PANORAMAX_SOURCE, byte_limit=ITEM_METADATA_LIMIT)

    def test_panoramax_source_throttle_applies_across_image_hosts(self) -> None:
        first = replace(
            reviewed_venue(b"reviewed photo", url=PANORAMAX_IMAGE),
            photo_source=PANORAMAX_SOURCE, photo_license=PANORAMAX_LICENSE,
        )
        second = replace(first, photo_url=PANORAMAX_IMAGE.replace(
            "images.panoramax.basi.re/derivates", "panoramax.mapcomplete.org/derivatives",
        ))
        with (
            patch("trending.live_discovery_photo_audit.public_url"),
            patch("trending.live_discovery_photo_audit.fetch_photo", side_effect=FetchError("photo_http_429")) as fetch,
        ):
            checks = audit_venues([first, second], allowed_hosts=DEFAULT_IMAGE_HOSTS)
        self.assertEqual([check.reason for check in checks], ["photo_source_throttled", "photo_source_throttled"])
        fetch.assert_called_once_with(PANORAMAX_SOURCE, byte_limit=ITEM_METADATA_LIMIT)

    def test_flickr_checks_the_live_license_before_the_reviewed_bytes(self) -> None:
        with BytesIO() as buffer:
            Image.new("RGB", (2, 2)).save(buffer, format="JPEG")
            photo = buffer.getvalue()
        venue = replace(
            reviewed_venue(photo, url=FLICKR_IMAGE), photo_source=FLICKR_SOURCE,
            photo_license=f"{FLICKR_LICENSE}deed.en",
        )
        with (
            patch("trending.live_discovery_photo_audit.public_url"),
            patch(
                "trending.live_discovery_photo_audit.fetch_photo",
                side_effect=[flickr_source_payload(), photo],
            ) as fetch,
        ):
            result = check_photo(venue, allowed_hosts=DEFAULT_IMAGE_HOSTS)
        self.assertEqual(result.status, "verified")
        self.assertEqual(fetch.call_args_list, [
            call(FLICKR_SOURCE, byte_limit=FLICKR_PAGE_LIMIT), call(FLICKR_IMAGE),
        ])

    def test_flickr_holds_incomplete_or_changed_live_grant(self) -> None:
        venue = replace(
            reviewed_venue(b"reviewed photo", url=FLICKR_IMAGE), photo_source=FLICKR_SOURCE,
            photo_license=FLICKR_LICENSE,
        )
        cases = (
            flickr_source_payload(license="https://creativecommons.org/licenses/by-nc/2.0/"),
            flickr_source_payload(acquireLicensePage=FLICKR_ORIGINAL.replace("12345678", "76543210")),
            flickr_source_payload(contentUrl=FLICKR_IMAGE.replace("aabbcc", "ccbbaa")),
            flickr_source_payload(creator={"name": " "}),
            flickr_source_payload(acquireLicensePage="https://["),
        )
        for body in cases:
            with (
                self.subTest(body=body),
                patch("trending.live_discovery_photo_audit.public_url"),
                patch("trending.live_discovery_photo_audit.fetch_photo", return_value=body) as fetch,
            ):
                result = check_photo(venue, allowed_hosts=DEFAULT_IMAGE_HOSTS)
            self.assertEqual(result.reason, "unverified_photo_source")
            fetch.assert_called_once_with(FLICKR_SOURCE, byte_limit=FLICKR_PAGE_LIMIT)

    def test_photographer_preview_requires_matching_live_cc_by_grant(self) -> None:
        source = "https://foto.wuestenigel.com/venue-photo/"
        image_path = "/photos/preview/venue-photo.webp"
        with BytesIO() as buffer:
            Image.new("RGB", (2, 2)).save(buffer, format="WEBP")
            photo = buffer.getvalue()
        venue = replace(
            reviewed_venue(photo, url=f"https://foto.wuestenigel.com{image_path}"),
            photo_source=source,
            photo_license=PHOTOGRAPHER_LICENSE,
        )
        record = {
            "@type": "ImageObject",
            "acquireLicensePage": source,
            "contentUrl": image_path,
            "creditText": "Test photographer",
            "license": PUBLISHER_DEED,
        }
        for license, status in ((PUBLISHER_DEED, "verified"), ("all-rights-reserved", "held")):
            with self.subTest(status=status):
                data = json.dumps(dict(record, license=license))
                page = f'<script type="application/ld+json">{data}</script>'.encode()
                with (
                    patch("trending.live_discovery_photo_audit.public_url"),
                    patch("trending.live_discovery_photo_audit.fetch_photo", side_effect=[page, photo]) as fetch,
                ):
                    result = check_photo(venue, allowed_hosts=DEFAULT_IMAGE_HOSTS)
                self.assertEqual(result.status, status)
                self.assertEqual(fetch.call_count, 2 if status == "verified" else 1)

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

    def test_publish_receipt_binds_recent_successes_to_the_exact_batch(self) -> None:
        now = datetime(2026, 12, 26, 12, tzinfo=UTC)
        venue = reviewed_venue(b"reviewed bytes")
        row = asdict(
            PhotoCheck(venue.place_id, venue.photo_url, venue.photo_sha256, "verified")
        )
        edition = {
            "kind": "plan",
            "key": "walk",
            "city": "hanoi",
            "venues": [asdict(venue)],
        }
        batch = json.dumps([edition, {**edition, "key": "repeat"}]).encode()
        digest = sha256(batch).hexdigest()
        report = {
            "batch_sha256": digest,
            "checked_at": (now - timedelta(minutes=5)).isoformat(),
            "checked": 1,
            "verified": 1,
            "photos": [row],
        }
        editions = read_editions(batch)
        verify_live_photo_receipt(
            json.dumps(report).encode(),
            editions=editions,
            expected_digest=digest,
            now=now,
        )

        cases = (
            ("digest", {"batch_sha256": "b" * 64}, "reviewed batch SHA-256"),
            (
                "stale",
                {"checked_at": (now - timedelta(hours=25)).isoformat()},
                "past 24 hours",
            ),
            (
                "future",
                {"checked_at": (now + timedelta(seconds=1)).isoformat()},
                "past 24 hours",
            ),
            ("held", {"photos": [{**row, "status": "held"}]}, "unverified image"),
            (
                "wrong-venue",
                {"photos": [{**row, "place_id": "other"}]},
                "cover every reviewed image",
            ),
            ("duplicate", {"photos": [row, row]}, "cover every reviewed image"),
            ("counts", {"checked": True}, "counts do not match"),
        )
        for label, patch_report, message in cases:
            with (
                self.subTest(label=label),
                self.assertRaisesRegex(ValueError, message),
            ):
                verify_live_photo_receipt(
                    json.dumps({**report, **patch_report}).encode(),
                    editions=editions,
                    expected_digest=digest,
                    now=now,
                )
