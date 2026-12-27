"""Keep unverified search data separate from Flickr original-page permission checks."""

import json
from unittest import TestCase
from unittest.mock import patch

from trending.live_discovery_flickr_search import (
    FlickrLead,
    parse_photo_leads,
    search_flickr,
)
from trending.providers import ProviderDisabled


def search_payload(*rows: object) -> bytes:
    """Make a simple example of the embedded public result shape."""
    model = {
        "main": {
            "search-photos-lite-models": [
                {"data": {"photos": {"data": {"_data": rows}}}},
            ]
        }
    }
    return (
        f"<script>window.flickr = {{modelExport: {json.dumps(model)} }};</script>"
    ).encode()


class LiveDiscoveryFlickrSearchTests(TestCase):
    """Only emit static public page IDs for search results in the allowed families."""

    def test_licensing_filter_and_public_identity(self) -> None:
        open_photo = {
            "ownerNsid": "123456@N04",
            "id": "789",
            "license": 5,
            "title": " Café   gate ",
        }
        model = search_payload(
            {"data": open_photo},
            {"data": open_photo | {"title": "Duplicate"}},
            {"data": open_photo | {"license": 6, "id": "790"}},
            {"data": open_photo | {"ownerNsid": "../elsewhere", "id": "791"}},
            {"data": open_photo | {"id": "123/other"}},
        )
        self.assertEqual(
            parse_photo_leads(model),
            [
                FlickrLead(
                    "Café gate", "https://www.flickr.com/photos/123456@N04/789/"
                ),
            ],
        )

    def test_current_commercial_license_families_reach_original_page_review(self) -> None:
        base = {"ownerNsid": "123456@N04", "title": "Exact venue"}
        licenses = (11, 12, 13, 14, 15, 16)
        rows = [{"data": base | {"id": str(code), "license": code}} for code in licenses]
        payload = search_payload(*rows)
        with patch("trending.live_discovery_flickr_search.requests.get") as get:
            response = get.return_value.__enter__.return_value
            response.status_code = 200
            response.iter_content.return_value = [payload]
            leads = search_flickr("Example venue")
        self.assertEqual([lead.source.rsplit("/", 2)[-2] for lead in leads], ["11", "12"])
        self.assertEqual(get.call_args.kwargs["params"]["license"], "4,5,9,11,12")

    def test_empty_and_missing_indexes_are_distinguishable(self) -> None:
        self.assertEqual(parse_photo_leads(search_payload()), [])
        with self.assertRaisesRegex(ValueError, "public photo search model"):
            parse_photo_leads(b"<html>Service unavailable</html>")

    def test_provider_throttle_stops_without_retry(self) -> None:
        with patch("trending.live_discovery_flickr_search.requests.get") as get:
            get.return_value.__enter__.return_value.status_code = 429
            with self.assertRaisesRegex(ProviderDisabled, "flickr_search_http_429"):
                search_flickr("Hàng Gai")
            get.assert_called_once()
