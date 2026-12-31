"""Keep weekly photo searches bounded and separate from release approval."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from trending.live_discovery_commons_search import PhotoLead
from trending.live_discovery_photo_leads import collect_targets, select_targets
from trending.live_discovery_sheets_review import BranchDecision
from trending.providers import ProviderDisabled


def branch(city: str, venue_id: str) -> BranchDecision:
    """Build a held branch with a public name and address."""
    return BranchDecision(
        city_id=city,
        theme_id="restaurants-6",
        venue_id=venue_id,
        display_name='Bún "Bà Tư"',
        branch_address="12 Hàng Bông",
        source_url="https://venue.example.com/menu",
        branch_source_url="https://venue.example.com/visit",
        operating_source_url="https://venue.example.com/hours",
        verified_on="2026-12-27",
        source_row_ids=[],
        status="held",
        reason="Needs exact reusable photo.",
    )


class WeeklyPhotoLeadTests(TestCase):
    def test_rotates_cities_and_deduplicates_shared_branches(self) -> None:
        hanoi = branch("hanoi", "a")
        hcmc = branch("hcmc", "b")
        danang = branch("danang", "c")
        held_and_reviewed = branch("hanoi", "d")
        decisions = [
            hanoi,
            hcmc,
            danang,
            branch("hanoi", "e"),
            held_and_reviewed,
            replace(hanoi, theme_id="restaurants-28"),
            replace(
                held_and_reviewed,
                theme_id="restaurants-28",
                status="verified_branch_theme_fit",
            ),
        ]
        first = select_targets(decisions, week=0, limit=3)
        self.assertEqual([target.branch.venue_id for target in first], ["a", "b", "c"])
        self.assertEqual(first[0].themes, ("restaurants-28", "restaurants-6"))
        self.assertEqual(
            first[0].queries, ("Bún Bà Tư 12 Hàng Bông Hà Nội", "Bún Bà Tư Hà Nội")
        )

        next_week = select_targets(decisions[::-1], week=1, limit=4)
        self.assertEqual(
            [target.branch.venue_id for target in next_week], ["e", "b", "c", "a"]
        )

    def test_stops_failed_provider_and_preserves_unverified_originals(self) -> None:
        targets = select_targets(
            [branch("hanoi", "a"), branch("hcmc", "b")], week=0, limit=2
        )
        lead = PhotoLead(
            "Original file", "https://commons.wikimedia.org/wiki/File:Original.jpg"
        )
        with (
            patch(
                "trending.live_discovery_photo_leads.search_flickr",
                side_effect=ProviderDisabled("flickr_search_http_429"),
            ) as flickr,
            patch(
                "trending.live_discovery_photo_leads.search_photos",
                side_effect=[[], [lead, lead], [lead]],
            ) as commons,
        ):
            records = collect_targets(targets)
        flickr.assert_called_once_with(targets[0].queries[0])
        self.assertEqual(commons.call_count, 3)
        self.assertEqual(commons.call_args_list[1].args, (targets[0].queries[1],))
        self.assertEqual(
            records[1]["providers"],
            {
                "flickr": {
                    "status": "deferred",
                    "originals": (),
                    "reason": "earlier_provider_failure",
                    "queries": (),
                },
                "commons": {
                    "status": "awaiting_review",
                    "originals": (lead.source,),
                    "reason": None,
                    "queries": (targets[1].queries[0],),
                },
            },
        )
