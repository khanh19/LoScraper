"""Exercise public Discover verification without touching staging or production."""

import hashlib
import json
import unittest

from trending.live_discovery_rehearse import edition_slug
from trending.live_discovery_review import (
    Edition,
    StopTiming,
    VenueEvidence,
    edition_record,
)
from trending.live_discovery_verify import JsonObject, api_origin, verify_batch


class DiscoverVerifyTests(unittest.TestCase):
    """Keep preview detection tied to exact routes, branch IDs, and photo evidence."""

    def setUp(self) -> None:
        self.venue = VenueEvidence(
            "branch",
            "hanoi",
            "https://example.com/venue",
            "https://example.com/hours",
            "https://example.com/photo-credit",
            "https://creativecommons.org/licenses/by/4.0/",
            "https://example.com/photo.jpg",
            "a" * 64,
        )
        theme = Edition("theme", "green-walks", "hanoi", [self.venue])
        plan = Edition(
            "plan",
            "walk-and-photo",
            "hanoi",
            [self.venue],
            timings=(
                StopTiming(
                    "13:00", 30, 0, activity_type="park", note="Meet at the gate"
                ),
            ),
        )
        self.payload = json.dumps(
            [edition_record(theme), edition_record(plan)]
        ).encode()
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.theme_slug = edition_slug(theme, self.digest)
        self.plan_slug = edition_slug(plan, self.digest)
        self.entry: JsonObject = {
            "stop_order": 1,
            "place_id": "local-branch-id",
            "google_place_id": "branch",
            "image_url": self.venue.photo_url,
            "photo_source_url": self.venue.photo_source,
            "photo_provider": "licensed",
            "photo_credit": "Photographer",
            "time_label": "13:00",
            "activity_type": "park",
            "note": "Meet at the gate",
        }
        self.card_venue: JsonObject = {
            "place_id": "local-branch-id",
            "image_url": self.venue.photo_url,
        }
        self.replies: dict[str, tuple[int, object]] = {
            "/discover/top-area?city_slug=hanoi": (
                200,
                {
                    "themes": [
                        {
                            "slug": self.theme_slug,
                            "theme_key": "green-walks",
                            "venues": [self.card_venue],
                        }
                    ]
                },
            ),
            "/plans?editorial_only=true&city_slug=hanoi": (
                200,
                {"plans": [{"slug": self.plan_slug, "stops_count": 1}]},
            ),
            f"/lists/details/{self.plan_slug}": (
                200,
                {
                    "list": {
                        "city_slug": "hanoi",
                        "slug": self.plan_slug,
                        "entries": [self.entry.copy()],
                    }
                },
            ),
            f"/lists/details/{self.theme_slug}": (
                200,
                {
                    "list": {
                        "city_slug": "hanoi",
                        "slug": self.theme_slug,
                        "entries": [self.entry],
                    }
                },
            ),
        }

    def test_active_requires_both_the_discover_card_and_its_detail(self) -> None:
        result = verify_batch(
            self.payload,
            digest=self.digest,
            state="active",
            fetch=self.replies.__getitem__,
        )
        self.assertEqual([edition["verified_entries"] for edition in result], [1, 1])
        self.card_venue["image_url"] = "https://example.com/wrong.jpg"
        result = verify_batch(
            self.payload,
            digest=self.digest,
            state="active",
            fetch=self.replies.__getitem__,
        )
        self.assertEqual(result[0]["hold"], "feed_venue_1_image_or_identity")
        self.assertNotIn("hold", result[1])

    def test_keeps_branch_and_plan_timing_checks_independent(self) -> None:
        self.entry["google_place_id"] = "wrong-branch"
        changed_plan = {
            **self.entry,
            "google_place_id": "branch",
            "time_label": "13:01",
        }
        self.replies[f"/lists/details/{self.plan_slug}"] = (
            200,
            {
                "list": {
                    "city_slug": "hanoi",
                    "slug": self.plan_slug,
                    "entries": [changed_plan],
                }
            },
        )
        result = verify_batch(
            self.payload,
            digest=self.digest,
            state="active",
            fetch=self.replies.__getitem__,
        )
        self.assertEqual(
            [edition["hold"] for edition in result],
            [
                "venue_1_order_or_identity",
                "venue_1_timing_or_description",
            ],
        )

    def test_withdrawal_requires_detail_404_and_listing_absence(self) -> None:
        self.replies["/discover/top-area?city_slug=hanoi"] = (200, {"themes": None})
        self.replies[f"/lists/details/{self.theme_slug}"] = (404, None)
        self.replies[f"/lists/details/{self.plan_slug}"] = (404, None)
        result = verify_batch(
            self.payload,
            digest=self.digest,
            state="withdrawn",
            fetch=self.replies.__getitem__,
        )
        self.assertEqual(result[0]["verified_entries"], 0)
        self.assertEqual(result[1]["hold"], "withdrawal_feed_1_detail_http_404")

    def test_checks_digest_before_any_calls_and_denies_other_origins(self) -> None:
        with self.assertRaisesRegex(ValueError, "reviewed SHA-256"):
            verify_batch(
                self.payload,
                digest="0" * 64,
                state="active",
                fetch=self.replies.__getitem__,
            )
        self.assertEqual(
            api_origin("http://127.0.0.1:44318/"), "http://127.0.0.1:44318"
        )
        for origin in (
            "https://production.encr.app",
            "http://127.0.0.1:44318/path",
            "http://x@127.0.0.1:44318",
        ):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                api_origin(origin)
