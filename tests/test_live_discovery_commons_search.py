"""Check Commons query provenance without network access."""

from unittest import TestCase
from unittest.mock import patch

from requests import HTTPError

from trending.live_discovery_commons_search import (
    COMMONS_API,
    COMMONS_REST_SEARCH,
    file_leads,
    search_photos,
)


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

    def test_rest_filters_documents_and_keeps_original_photo_pages(self) -> None:
        with patch("trending.live_discovery_commons_search.requests.get") as api:
            api.return_value.__enter__.return_value.json.return_value = {
                "pages": [
                    {"title": "File:City guide.pdf"},
                    {"title": "Category:Venues"},
                    {"title": "File:Chợ Khuê Mỹ.jpg"},
                    {"title": "File:Chợ_Khuê_Mỹ.jpg"},
                    {"title": "File:Chợ Hàn.WEBP"},
                ]
            }
            leads = search_photos("Đà Nẵng chợ", engine="rest")
        self.assertEqual(api.call_args.args[0], COMMONS_REST_SEARCH)
        self.assertEqual(
            api.call_args.kwargs["params"], {"q": "Đà Nẵng chợ", "limit": "15"}
        )
        self.assertEqual(
            [lead.title for lead in leads],
            ["File:Chợ Khuê Mỹ.jpg", "File:Chợ Hàn.WEBP"],
        )
        self.assertTrue(
            all(
                lead.source.startswith("https://commons.wikimedia.org/wiki/File:")
                for lead in leads
            )
        )

    def test_category_reads_only_one_bounded_page_of_image_files(self) -> None:
        with patch("trending.live_discovery_commons_search.requests.get") as api:
            api.return_value.__enter__.return_value.json.return_value = {
                "continue": {"cmcontinue": "ignored"},
                "query": {
                    "categorymembers": [
                        {"ns": 14, "title": "Category:Subcategory"},
                        {"ns": 6, "title": "File:Café storefront.jpg"},
                        {"ns": 6, "title": "File:Menu.pdf"},
                    ]
                },
            }
            leads = search_photos("Category:Cafés in Da Nang", engine="category")
        self.assertEqual(api.call_count, 1)
        self.assertEqual(api.call_args.args[0], COMMONS_API)
        self.assertEqual(
            api.call_args.kwargs["params"],
            {
                "action": "query",
                "list": "categorymembers",
                "cmtitle": "Category:Cafés in Da Nang",
                "cmtype": "file",
                "cmlimit": "75",
                "format": "json",
            },
        )
        self.assertEqual(
            [lead.source for lead in leads],
            ["https://commons.wikimedia.org/wiki/File:Caf%C3%A9_storefront.jpg"],
        )

    def test_rate_limit_does_not_switch_endpoints(self) -> None:
        with (
            patch("trending.live_discovery_commons_search.requests.get") as api,
            self.assertRaises(HTTPError),
        ):
            api.return_value.__enter__.return_value.raise_for_status.side_effect = (
                HTTPError("429")
            )
            search_photos("Chợ Đống Đa", engine="rest")
        self.assertEqual(api.call_count, 1)

    def test_nearby_search_keeps_file_leads_with_a_bounded_radius(self) -> None:
        with patch("trending.live_discovery_commons_search.requests.get") as api:
            api.return_value.__enter__.return_value.json.return_value = {
                "query": {
                    "geosearch": [
                        {"ns": 6, "title": "File:Street photo.jpg"},
                        {"ns": 6, "title": "File:Neighborhood plan.pdf"},
                        {"ns": 0, "title": "Venue"},
                    ]
                }
            }
            leads = search_photos("10.7859446, 106.6940651", engine="nearby")
        self.assertEqual(api.call_count, 1)
        self.assertEqual(api.call_args.args[0], COMMONS_API)
        self.assertEqual(
            api.call_args.kwargs["params"],
            {
                "action": "query",
                "list": "geosearch",
                "gscoord": "10.7859446|106.6940651",
                "gsradius": "90",
                "gsnamespace": "6",
                "gslimit": "15",
                "format": "json",
            },
        )
        self.assertEqual([lead.title for lead in leads], ["File:Street photo.jpg"])

    def test_nearby_search_rejects_invalid_coordinates_without_a_request(self) -> None:
        with patch("trending.live_discovery_commons_search.requests.get") as api:
            for terms in ("10.2", "90.1,106.7", "10.2,181", "nan,100", "10,20,30"):
                with (
                    self.subTest(terms=terms),
                    self.assertRaisesRegex(ValueError, "latitude,longitude"),
                ):
                    search_photos(terms, engine="nearby")
        api.assert_not_called()
