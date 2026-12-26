"""Check that the first provider sample stays within its free search allowance."""

import json
import unittest
from io import StringIO
from unittest.mock import patch

from trending.live_discovery_sample import CATALOG, CITY_NAMES, SEARCH_LIMIT, run_sample, sample_queries
from trending.providers import ProviderDisabled

FREE_ACCOUNT = {"account_status": "Active", "plan_monthly_price": 0, "plan_id": "free"}


class LiveDiscoverySampleTests(unittest.TestCase):
    """Check the provider query plan without a network connection."""

    def test_records_deferred_queries_when_only_one_search_is_above_reserve(self) -> None:
        searches = sample_queries()
        output = StringIO()
        with (
            patch("trending.live_discovery_sample.api_json", return_value={**FREE_ACCOUNT, "plan_searches_left": 16}),
            patch("trending.live_discovery_sample.search_sources", return_value=[]) as search,
        ):
            run_sample(output, searches=searches, key="test", reserve=15)

        search.assert_called_once_with(searches[0].query, "test")
        statuses = [json.loads(line)["status"] for line in output.getvalue().splitlines()]
        self.assertEqual(statuses, ["submitted", "complete"] + ["deferred_quota"] * 11)

    def test_stops_after_provider_failure_and_records_the_attempt(self) -> None:
        output = StringIO()
        with (
            patch("trending.live_discovery_sample.api_json", return_value={**FREE_ACCOUNT, "plan_searches_left": 25}),
            patch("trending.live_discovery_sample.search_sources", side_effect=ProviderDisabled("provider_http_429")),
            self.assertRaises(ProviderDisabled),
        ):
            run_sample(output, searches=sample_queries(), key="test", reserve=15)

        statuses = [json.loads(line)["status"] for line in output.getvalue().splitlines()]
        self.assertEqual(statuses, ["submitted", "provider_unavailable"])

    def test_sample_covers_each_city_without_duplicate_queries(self) -> None:
        searches = sample_queries()
        self.assertEqual(len(searches), SEARCH_LIMIT)
        self.assertEqual(len(set(searches)), len(searches))
        for city in CITY_NAMES:
            city_searches = [search.theme for search in searches if search.city == city]
            self.assertEqual(city_searches, ["restaurants-1", "cafes-1", "bars-1", "plans"])

    def test_catalog_includes_all_bilingual_titles_once(self) -> None:
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        themes = catalog["themes"]
        self.assertEqual(len(themes), 80)
        self.assertEqual(len({theme["id"] for theme in themes}), 80)
        self.assertTrue(all(theme["en"] and theme["vi"] for theme in themes))
        self.assertTrue(all(theme["category"] in catalog["categories"] for theme in themes))


    def test_proposed_themes_cover_all_four_additional_categories(self) -> None:
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        proposed = catalog["proposed_themes"]
        self.assertEqual({theme["category"] for theme in proposed}, {"bakery", "park", "museum", "shopping"})
        self.assertEqual(len({theme["id"] for theme in proposed}), 12)
        self.assertTrue(all(set(theme["cities"]) == set(CITY_NAMES) for theme in proposed))
        original_ids = {theme["id"] for theme in catalog["themes"]}
        self.assertTrue(original_ids.isdisjoint(theme["id"] for theme in proposed))
