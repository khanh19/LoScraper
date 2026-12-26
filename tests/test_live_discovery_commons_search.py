"""Check Commons query provenance without network access."""

from unittest import TestCase
from unittest.mock import patch

from trending.live_discovery_commons_search import file_leads, search_photos


class LiveDiscoveryCommonsSearchTests(TestCase):
    """Keep original file leads distinct from verified license evidence."""

    def test_filters_missing_and_nonfile_pages_and_deduplicates_hits(self) -> None:
        results = {
            "query": {
                "search": [
                    {"ns": 6, "title": "File:Bảo tàng.jpg"},
                    {"ns": 6, "title": "File:Bảo tàng.jpg"},
                    {"ns": 0, "title": "File:Wrong namespace.jpg"},
                    {"ns": 6, "title": "Category:Corrupt"},
                    {"ns": 6},
                ]
            }
        }
        leads = file_leads(results)
        self.assertEqual(len(leads), 1)
        self.assertEqual(
            leads[0].source,
            "https://commons.wikimedia.org/wiki/File:B%E1%BA%A3o_t%C3%A0ng.jpg",
        )

    def test_uses_bounded_exact_phrase_and_rejects_syntax_overrides(self) -> None:
        with patch("trending.live_discovery_commons_search.requests.get") as api:
            api.return_value.__enter__.return_value.json.return_value = {
                "query": {"search": []}
            }
            self.assertEqual(search_photos("  Bảo tàng Đà Nẵng "), [])
            with self.assertRaisesRegex(ValueError, "unquoted place name"):
                search_photos('Bảo tàng"')
        self.assertEqual(api.call_count, 1)
        params = api.call_args.kwargs["params"]
        self.assertEqual(params["srsearch"], '"Bảo tàng Đà Nẵng"')
        self.assertEqual(params["srnamespace"], "6")
