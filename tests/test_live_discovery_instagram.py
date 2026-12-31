"""Verify hashtag source attribution and weekly collector behavior."""

import io
import json
from dataclasses import replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trending.live_discovery_collect import collect, instagram_targets
from trending.live_discovery_instagram import (
    branch_checks,
    collect_hashtags,
    post_leads,
)
from trending.live_discovery_sample import Lead, Search
from trending.live_discovery_sheets_review import BranchDecision
from trending.providers import ProviderDisabled

DAY = date(2026, 12, 27)


class InstagramDiscoveryTests(TestCase):
    def test_weekly_default_includes_both_configured_themes_in_each_city(self) -> None:
        targets = instagram_targets([], explicit=False, as_of=DAY)
        self.assertEqual(len(targets), 6)
        self.assertIn("cafehocbaihanoi", targets)
        self.assertIn("cocktailbarsaigon", targets)
        for city in ("hanoi", "hcmc", "danang"):
            self.assertEqual(
                {
                    s.theme
                    for searches in targets.values()
                    for s in searches
                    if s.city == city
                },
                {"cafes-2", "bars-6"},
            )

    def test_exact_review_requires_current_post_city_and_theme_and_keeps_both_branches(
        self,
    ) -> None:
        post = "https://www.instagram.com/p/example/"
        decision = BranchDecision(
            city_id="hanoi",
            theme_id="cafes-2",
            venue_id="example-branch-1",
            display_name="Example Cafe",
            branch_address="1 Example Street",
            source_url=f"{post}?igsh=example",
            branch_source_url="https://example.test/branch",
            operating_source_url="https://example.test/hours",
            verified_on=DAY.isoformat(),
            source_row_ids=[],
            status="verified_branch_theme_fit",
            reason="Reviewed example",
        )
        lead = Lead(post, "Example", "", "instagram")
        search = Search("hanoi", "cafes-2", "#cafehocbaihanoi")
        other = replace(
            decision, venue_id="example-branch-2", branch_address="2 Example Street"
        )
        checks = branch_checks((lead,), search, as_of=DAY, decisions=[decision, other])
        self.assertEqual(
            [check["venue_id"] for check in checks],
            ["example-branch-1", "example-branch-2"],
        )
        for mismatch in (
            replace(decision, city_id="hcmc"),
            replace(decision, theme_id="cafes-8"),
            replace(decision, status="held"),
            replace(decision, verified_on="2026-01-01"),
            replace(decision, source_url="https://www.instagram.com/p/different/"),
        ):
            self.assertEqual(
                branch_checks((lead,), search, as_of=DAY, decisions=[mismatch])[0][
                    "status"
                ],
                "held_needs_exact_branch_and_theme",
            )

    def test_targeted_run_does_not_expand_to_other_cities(self) -> None:
        output = io.StringIO()
        search = Search("hcmc", "bars-6", "#cocktailsaigon")
        row = {
            "inputUrl": "https://www.instagram.com/explore/tags/cocktailsaigon/",
            "url": "https://www.instagram.com/p/example/",
            "timestamp": "2026-12-26T04:00:00Z",
            "caption": "Public post, venue still to verify",
        }
        with patch(
            "trending.live_discovery_instagram.hashtag_posts", return_value=[row]
        ) as fetch:
            collect_hashtags(output, {"cocktailsaigon": [search]}, as_of=DAY)
        fetch.assert_called_once_with(["cocktailsaigon"], as_of=DAY)
        receipt = json.loads(output.getvalue())
        self.assertEqual(receipt["provider"], "apify_instagram_hashtag")
        self.assertEqual(receipt["city"], "hcmc")
        self.assertEqual(receipt["leads"][0]["url"], row["url"])

    def test_unrelated_tags_old_posts_and_non_post_urls_are_excluded(self) -> None:
        valid = {
            "inputUrl": "https://www.instagram.com/explore/tags/cafehanoi",
            "url": "https://www.instagram.com/p/example/",
            "timestamp": "2026-12-26T04:00:00Z",
        }
        rows = [
            valid,
            valid,
            {**valid, "inputUrl": "https://www.instagram.com/explore/tags/cafedanang"},
            {**valid, "url": "https://www.instagram.com/profile/"},
            {**valid, "timestamp": "2026-05-01T00:00:00Z"},
            {**valid, "error": "no_items"},
        ]
        self.assertEqual(
            [lead.url for lead in post_leads(rows, tag="cafehanoi", as_of=DAY)],
            [valid["url"]],
        )

    def test_pending_receipt_can_be_replayed_without_reporting_a_completed_search(
        self,
    ) -> None:
        output = io.StringIO()
        with patch(
            "trending.live_discovery_instagram.hashtag_posts",
            side_effect=ProviderDisabled("instagram_job_pending"),
        ):
            collect_hashtags(
                output,
                {"cafehanoi": [Search("hanoi", "cafes-2", "#cafehanoi")]},
                as_of=DAY,
            )
        self.assertEqual(json.loads(output.getvalue())["status"], "submitted")

    def test_collector_is_opt_in_and_dry_run_does_not_call_apify(self) -> None:
        with (
            TemporaryDirectory() as directory,
            patch("trending.live_discovery_collect.collect_hashtags") as instagram,
            patch.dict("os.environ", {}, clear=True),
        ):
            root = Path(directory)
            collect(
                root / "dry.jsonl",
                as_of=DAY,
                reserve=15,
                execute=False,
                instagram_hashtags=True,
            )
            instagram.assert_not_called()
            collect(
                root / "live.jsonl",
                as_of=DAY,
                reserve=15,
                execute=True,
                instagram_hashtags=True,
            )
            targets = instagram.call_args.args[1]
            self.assertEqual(len(targets), 6)
