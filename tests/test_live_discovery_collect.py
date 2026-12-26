"""Verify the weekly queue and paid-provider boundary without live requests."""

import hashlib
import json
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trending.live_discovery_collect import (
    CATEGORIES,
    WEEKLY_LANES,
    WEEKLY_SEARCH_LIMIT,
    ReviewedCoverage,
    collect,
    prioritize_gaps,
    targeted_searches,
    weekly_searches,
)
from trending.live_discovery_fallback import deferred_queries
from trending.live_discovery_sample import CATALOG, CITY_NAMES, Search

AS_OF = date(2026, 12, 26)


class LiveDiscoveryCollectTests(TestCase):
    """Keep all city and category lanes in a deterministic, bounded search plan."""

    def test_targeted_theme_uses_web_and_separate_social_queries(self) -> None:
        searches = targeted_searches(city="danang", theme="cafes-8")
        self.assertEqual(len(searches), 3)
        self.assertTrue(all(search.city == "danang" for search in searches))
        self.assertTrue(all(search.theme == "cafes-8" for search in searches))
        self.assertIn("Đà Nẵng quán matcha & trà", searches[0].query)
        self.assertTrue(searches[1].query.endswith("site:tiktok.com"))
        self.assertTrue(searches[2].query.endswith("site:instagram.com"))

    def test_invalid_target_cannot_open_receipt_or_call_provider(self) -> None:
        with (
            TemporaryDirectory() as directory,
            patch("trending.live_discovery_collect.run_sample") as run,
        ):
            path = Path(directory) / "sources.jsonl"
            with self.assertRaisesRegex(ValueError, "catalog theme"):
                collect(
                    path,
                    as_of=AS_OF,
                    reserve=15,
                    execute=True,
                    city="danang",
                    theme="unknown",
                )
            self.assertFalse(path.exists())
        run.assert_not_called()

    def test_out_of_scope_and_other_city_themes_are_rejected(self) -> None:
        for theme in ("city-history", "hanoi-4", "hcmc-2"):
            with (
                self.subTest(theme=theme),
                self.assertRaisesRegex(ValueError, "catalog theme"),
            ):
                targeted_searches(city="danang", theme=theme)

    def test_targeted_plan_reuses_the_matching_lane(self) -> None:
        searches = targeted_searches(city="hanoi", theme="plans-social")
        self.assertEqual(len(searches), 1)
        self.assertIn("site:tiktok.com OR site:instagram.com", searches[0].query)

    def test_rotates_themes_within_each_category_and_city(self) -> None:
        current = weekly_searches(as_of=AS_OF)
        following = weekly_searches(as_of=AS_OF + timedelta(days=7))
        self.assertEqual(current, weekly_searches(as_of=AS_OF - timedelta(days=1)))
        self.assertEqual(len(current), WEEKLY_SEARCH_LIMIT)
        self.assertEqual(len(set(current)), WEEKLY_SEARCH_LIMIT)
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        categories = {
            item["id"]: item["category"]
            for item in catalog["themes"]
        }
        for city in CITY_NAMES:
            themes = [item.theme for item in current if item.city == city]
            self.assertEqual(
                set(themes) - categories.keys(), {"plans-social", "plans-web"}
            )
            self.assertCountEqual(
                (categories[theme] for theme in themes if theme in categories),
                CATEGORIES,
            )
        self.assertNotEqual(current[:3], following[:3])

    def test_scarce_quota_rotates_every_lane_and_included_city(self) -> None:
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        categories = {
            item["id"]: item["category"]
            for item in catalog["themes"]
        }
        offered_lanes: list[str] = []
        for offset in range(WEEKLY_LANES):
            day = AS_OF + timedelta(weeks=offset)
            current = weekly_searches(as_of=day)
            following = weekly_searches(as_of=day + timedelta(weeks=WEEKLY_LANES))
            leading = {categories.get(item.theme, item.theme) for item in current[:3]}
            self.assertEqual(len(leading), 1)
            offered_lanes.extend(leading)
            self.assertEqual({item.city for item in current[:3]}, set(CITY_NAMES))
            self.assertNotEqual(current[0].city, following[0].city)
            if leading.intersection(CATEGORIES):
                self.assertNotEqual(
                    {item.theme for item in current[:3]},
                    {item.theme for item in following[:3]},
                )
        self.assertCountEqual(offered_lanes, (*CATEGORIES, "plans-social", "plans-web"))

    def test_reviewed_gaps_move_first_without_removing_existing_lanes(self) -> None:
        rotation = [
            Search("hanoi", "plans-social", "covered plan"),
            Search("danang", "cafes-1", "missing cafe"),
            Search("danang", "plans-web", "missing plan"),
            Search("hcmc", "restaurants-1", "covered restaurant"),
            Search("hanoi", "cafes-1", "missing cafe"),
        ]
        report = {
            "missing_theme_categories_by_city": {
                "hanoi": ["cafe"],
                "hcmc": [],
                "danang": ["cafe"],
            },
            "plans_by_city": {"hanoi": 6, "hcmc": 6, "danang": 5},
        }
        with TemporaryDirectory() as directory:
            root = Path(directory)
            batch = root / "batch.json"
            batch.write_bytes(b"reviewed bytes")
            coverage = ReviewedCoverage(
                batch, hashlib.sha256(batch.read_bytes()).hexdigest(), root
            )
            with patch(
                "trending.live_discovery_collect.review_batch", return_value=report
            ) as review:
                queue = prioritize_gaps(rotation, coverage=coverage, as_of=AS_OF)
        self.assertEqual(
            queue, [rotation[1], rotation[2], rotation[4], rotation[0], rotation[3]]
        )
        review.assert_called_once_with(
            b"reviewed bytes",
            photo_directory=root,
            as_of=AS_OF,
            require_theme_ranking=True,
        )

    def test_digest_mismatch_stops_before_provider_or_receipt(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            receipt = root / "searches.jsonl"
            batch = root / "batch.json"
            batch.write_bytes(b"changed bytes")
            coverage = ReviewedCoverage(batch, "a" * 64, root)
            with (
                patch("trending.live_discovery_collect.run_sample") as run,
                self.assertRaisesRegex(ValueError, "reviewed SHA-256"),
            ):
                collect(
                    receipt, as_of=AS_OF, reserve=15, execute=True, coverage=coverage
                )
            run.assert_not_called()
            self.assertFalse(receipt.exists())

    def test_plan_only_writes_a_receipt_and_never_calls_provider(self) -> None:
        with (
            TemporaryDirectory() as directory,
            patch("trending.live_discovery_collect.run_sample") as run,
        ):
            path = Path(directory) / "sources.jsonl"
            collect(path, as_of=AS_OF, reserve=15, execute=False)
            with self.assertRaises(FileExistsError):
                collect(path, as_of=AS_OF, reserve=15, execute=False)
            rows = [
                json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines()
            ]
        run.assert_not_called()
        self.assertEqual(len(rows), WEEKLY_SEARCH_LIMIT)
        self.assertTrue(
            all(row["status"] == "planned" and not row["leads"] for row in rows)
        )

    def test_execution_preserves_provider_quota_and_defers_remaining_queries(
        self,
    ) -> None:
        with (
            TemporaryDirectory() as directory,
            patch.dict("os.environ", {"SERPAPI_API_KEY": "test"}),
            patch(
                "trending.live_discovery_sample.api_json",
                return_value={
                    "account_status": "Active",
                    "plan_monthly_price": 0,
                    "plan_id": "free",
                    "plan_searches_left": 18,
                },
            ),
            patch(
                "trending.live_discovery_sample.search_sources", return_value=[]
            ) as search,
        ):
            path = Path(directory) / "sources.jsonl"
            collect(path, as_of=AS_OF, reserve=15, execute=True)
            rows = [
                json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines()
            ]
        self.assertEqual(search.call_count, 3)
        self.assertEqual(sum(row["status"] == "complete" for row in rows), 3)
        self.assertEqual(
            sum(row["status"] == "deferred_quota" for row in rows),
            WEEKLY_SEARCH_LIMIT - 3,
        )

    def test_quota_fallback_also_reaches_top10_and_plan_sources(self) -> None:
        with TemporaryDirectory() as directory:
            sections: set[str] = set()
            for offset in range(WEEKLY_LANES):
                day = AS_OF + timedelta(weeks=offset)
                path = Path(directory) / f"{offset}.jsonl"
                collect(path, as_of=day, reserve=15, execute=False)
                payload = path.read_text(encoding="utf-8").replace(
                    '"planned"', '"deferred_quota"'
                )
                queries = deferred_queries(payload)
                self.assertEqual({query.city for query in queries}, set(CITY_NAMES))
                sections.update(query.section for query in queries)
        self.assertEqual(sections, {"plans", "top10"})
