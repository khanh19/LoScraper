"""Prevent incomplete Discover editions from passing structural batch preflight."""

import json
import unittest
from dataclasses import asdict

from trending.live_discovery_rehearse import check_plan_coordinates
from trending.live_discovery_review import Edition, VenueEvidence, public_https, review_batch


class LiveDiscoveryReviewTests(unittest.TestCase):
    def test_theme_requires_exactly_ten_distinct_venues(self) -> None:
        edition = self.theme()
        edition.venues.pop()
        with self.assertRaisesRegex(ValueError, "exactly ten"):
            review_batch(json.dumps([asdict(edition)]).encode())
        edition.venues.append(edition.venues[0])
        with self.assertRaisesRegex(ValueError, "more than once"):
            review_batch(json.dumps([asdict(edition)]).encode())

    def test_plan_requires_route_evidence_and_counts_toward_launch(self) -> None:
        edition = Edition("plan", "walk", "hanoi", self.theme().venues[:4])
        with self.assertRaisesRegex(ValueError, "source evidence"):
            review_batch(json.dumps([asdict(edition)]).encode())
        row = asdict(edition)
        row["route_source"] = "https://example.org/route"
        row["timings"] = [
            {"arrival": f"{hour}:00", "visit_minutes": 30, "travel_minutes": 15 if i else 0,
             "travel_source": "https://example.org/leg" if i else None}
            for i, hour in enumerate(range(10, 14))
        ]
        report = review_batch(json.dumps([row]).encode())
        self.assertEqual(report["plans_by_city"], {"hanoi": 1, "hcmc": 0, "danang": 0})
        self.assertFalse(report["plan_launch_target_met"])
        row["timings"][2]["arrival"] = "11:40"
        with self.assertRaisesRegex(ValueError, "enough time"):
            review_batch(json.dumps([row]).encode())

    def test_placeholder_and_duplicate_plan_coordinates_are_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "missing valid Plan coordinates"):
            check_plan_coordinates([("first", "First", 0, 0)])
        with self.assertRaisesRegex(ValueError, "shares the previous"):
            check_plan_coordinates([("first", "First", 16.05, 108.2), ("second", "Second", 16.05, 108.2)])

    def test_valid_theme_report_still_requires_human_review(self) -> None:
        report = review_batch(json.dumps([asdict(self.theme())]).encode())
        self.assertEqual(report["status"], "requires_human_evidence_review")
        self.assertEqual(report["editions"], 1)

    def test_public_https_rejects_local_or_credentialed_sources(self) -> None:
        for url in ("https://127.0.0.1/x", "https://test.local./x", "https://a:b@example.org/"):
            with self.subTest(url=url):
                self.assertFalse(public_https(url))

    @staticmethod
    def theme() -> Edition:
        url = "https://example.org/source"
        venues = [VenueEvidence(f"venue-{i}", "hanoi", url, url, url, url, url, "a" * 64) for i in range(10)]
        return Edition("theme", "restaurants-1", "hanoi", venues)
