"""Check that the first provider sample stays within its free search allowance."""

import json
import unittest

from trending.live_discovery_sample import CATALOG, CITY_NAMES, SEARCH_LIMIT, sample_queries


class LiveDiscoverySampleTests(unittest.TestCase):
    """Check the provider query plan without a network connection."""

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
