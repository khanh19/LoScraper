"""Verify deterministic ranking and conservative evidence thresholds."""

import unittest
from dataclasses import replace
from datetime import date

from trending.live_discovery_rank import (
    Candidate,
    rank_theme,
)
from trending.live_discovery_review import (
    Mention,
    MenuPrice,
    VenueEvidence,
    mention_dates,
)

TODAY = date(2026, 12, 26)
URL = "https://example.org/source"


def candidate(identifier: str, *, reviewed_on: str = "2026-12-25", independent: bool = True) -> Candidate:
    venue = VenueEvidence(identifier, "hanoi", URL, URL, URL, "https://creativecommons.org/licenses/by/4.0/", URL, "a" * 64)
    return Candidate(venue, reviewed_on, URL, independent, (Mention(URL, "local-creator", "2026-12-21"),))


class LiveDiscoveryRankTests(unittest.TestCase):
    def test_deduplicates_tracking_links_and_publishers(self) -> None:
        mentions = (
            Mention("https://example.org/video?v=1&utm_source=one", "one", "2026-12-21"),
            Mention("https://example.org/video?v=1&utm_source=two", "mirror", "2026-12-20"),
            Mention("https://example.org/video?v=2", "two", "2026-12-20"),
            Mention("https://example.org/video?v=3", "two", "2026-12-19"),
        )
        self.assertEqual(len(mention_dates(mentions, as_of=TODAY)), 2)

    def test_stale_review_does_not_fill_tenth_place(self) -> None:
        rows = [candidate(str(index)) for index in range(9)] + [candidate("old", reviewed_on="2026-11-25")]
        result = rank_theme(rows, city="hanoi", theme="restaurants-1", as_of=TODAY)
        self.assertEqual(result["eligible_count"], 9)
        self.assertEqual(result["eligible_venue_ids"], [str(index) for index in range(9)])
        self.assertIsNone(result["edition"])
        self.assertEqual(result["venue_holds"], [{
            "place_id": "old", "reason": "current_branch_review_and_mention_required",
        }])

    def test_budget_theme_requires_a_current_menu_price_below_the_limit(self) -> None:
        verified = MenuPrice("Bánh mì patê", 30_000, URL, "2026-12-25")
        rows = [replace(candidate(str(i)), menu_price=verified) for i in range(9)]
        unverified_prices = (
            None,
            replace(verified, amount_vnd=100_000),
            replace(verified, checked_on="2026-11-25"),
            replace(verified, source="https://localhost/menu"),
            replace(verified, dish=" "),
        )
        for price in unverified_prices:
            with self.subTest(price=price):
                tenth = replace(candidate("tenth"), menu_price=price)
                result = rank_theme(rows + [tenth], city="hanoi", theme="restaurants-6", as_of=TODAY)
                self.assertEqual(result["eligible_count"], 9)
                self.assertIsNone(result["edition"])
                self.assertEqual(result["venue_holds"], [{
                    "place_id": "tenth", "reason": "valid_current_menu_price_required",
                }])
        result = rank_theme(
            rows + [replace(candidate("tenth"), menu_price=verified)],
            city="hanoi", theme="restaurants-6", as_of=TODAY,
        )
        self.assertEqual(result["eligible_count"], 10)
        edition = result["edition"]
        assert isinstance(edition, dict)
        self.assertEqual(edition["menu_prices"]["tenth"]["amount_vnd"], 30_000)

    def test_ranking_is_deterministic_and_prefers_independent_venues(self) -> None:
        rows = [candidate(str(index)) for index in range(10)] + [candidate("chain", independent=False)]
        first = rank_theme(rows, city="hanoi", theme="restaurants-1", as_of=TODAY)
        second = rank_theme(list(reversed(rows)), city="hanoi", theme="restaurants-1", as_of=TODAY)
        self.assertEqual(first, second)
        self.assertEqual(first["eligible_venue_ids"], [str(index) for index in range(10)] + ["chain"])
        edition = first["edition"]
        assert isinstance(edition, dict)
        self.assertNotIn("chain", {venue["place_id"] for venue in edition["venues"]})
