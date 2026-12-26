"""Verify deterministic ranking and conservative evidence thresholds."""

import unittest
from datetime import date

from trending.live_discovery_rank import Candidate, Mention, mention_dates, rank_theme
from trending.live_discovery_review import VenueEvidence

TODAY = date(2026, 12, 26)
URL = "https://example.org/source"


def candidate(identifier: str, *, reviewed_on: str = "2026-12-25", independent: bool = True) -> Candidate:
    venue = VenueEvidence(identifier, "hanoi", URL, URL, URL, URL, URL, "a" * 64)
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
        self.assertIsNone(result["edition"])

    def test_ranking_is_deterministic_and_prefers_independent_venues(self) -> None:
        rows = [candidate(str(index)) for index in range(10)] + [candidate("chain", independent=False)]
        first = rank_theme(rows, city="hanoi", theme="restaurants-1", as_of=TODAY)
        second = rank_theme(list(reversed(rows)), city="hanoi", theme="restaurants-1", as_of=TODAY)
        self.assertEqual(first, second)
        self.assertNotIn("chain", {venue["place_id"] for venue in first["edition"]["venues"]})
