"""Verify explicit photo permissions and safe file provenance."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch

from bs4 import BeautifulSoup

from trending.http import FetchError
from trending.live_discovery_commons import (
    cache_photo,
    fetch_photo,
    license_url,
    read_file,
    reviewed_thumbnail,
)

SOURCE = "https://commons.wikimedia.org/wiki/File:Reviewed.jpg"


def file_page(license_link: str) -> BeautifulSoup:
    """Build one ordinary Commons file table with a publisher license."""
    html = (
        '<div class="fullImageLink"><a href="//upload.wikimedia.org/wikipedia/commons/3/31/Reviewed.jpg">'
        'Original</a></div><table><tr><td id="fileinfotpl_aut">Author</td><td>Original author</td></tr>'
        '<tr><td id="fileinfotpl_desc">Description</td><td>Bridge side path</td></tr></table>'
        f'<p class="licensetpl"><a href="{license_link}">License</a></p>'
    )
    return BeautifulSoup(html, "html.parser")


class LiveDiscoveryCommonsTests(TestCase):
    """Keep source license and exact file URL attached to visual review."""

    def test_retries_a_flickr_image_with_uncompressed_bytes(self) -> None:
        url = "https://live.staticflickr.com/65535/1234567890_reviewed_b.jpg"
        initial, uncompressed = MagicMock(), MagicMock()
        initial.__enter__.return_value.status_code = 403
        response = uncompressed.__enter__.return_value
        response.status_code = 200
        response.iter_content.return_value = [b"reviewed photo"]
        with patch("trending.live_discovery_commons.requests.get") as get:
            get.side_effect = [initial, uncompressed]
            self.assertEqual(fetch_photo(url), b"reviewed photo")

        first, second = get.call_args_list
        self.assertEqual(first.args, second.args)
        self.assertNotIn("Accept-Encoding", first.kwargs["headers"])
        self.assertEqual(second.kwargs["headers"]["Accept-Encoding"], "identity")
        self.assertFalse(second.kwargs["allow_redirects"])

    def test_keeps_first_response_for_other_hosts_and_statuses(self) -> None:
        cases = (
            (SOURCE, 403),
            ("https://live.staticflickr.com/65535/1234567890_reviewed_b.jpg", 429),
        )
        for url, status in cases:
            with (
                self.subTest(url=url, status=status),
                patch("trending.live_discovery_commons.requests.get") as get,
            ):
                get.return_value.__enter__.return_value.status_code = status
                with self.assertRaisesRegex(FetchError, f"photo_http_{status}"):
                    fetch_photo(url)
                get.assert_called_once()

    def test_reads_open_commercial_license_credit_and_original_path(self) -> None:
        file = read_file(
            file_page("//creativecommons.org/licenses/by-sa/4.0/deed.en"), source=SOURCE
        )
        self.assertEqual(file.credit, "Original author")
        self.assertEqual(file.description, "Bridge side path")
        self.assertEqual(
            file.license, "https://creativecommons.org/licenses/by-sa/4.0/"
        )
        self.assertEqual(
            file.photo_url,
            "https://thumb.wikimedia.org/wikipedia/commons/thumb/3/31/Reviewed.jpg/960px-Reviewed.jpg",
        )

    def test_rejects_noncommercial_unverified_and_wrong_host_links(self) -> None:
        for url in (
            "https://creativecommons.org/licenses/by-nc/4.0/",
            "https://creativecommons.org/licenses/by-nd/4.0/",
            "https://creativecommons.org/licenses/example/",
            "https://example.org/licenses/by/4.0/",
            "https://creativecommons.org:8443/licenses/by/4.0/",
            "https://creativecommons.org/licenses/by/4.0/deed-other",
        ):
            with self.subTest(url=url):
                self.assertIsNone(license_url(url))
                with self.assertRaisesRegex(
                    ValueError, "explicit commercial reuse license"
                ):
                    read_file(file_page(url), source=SOURCE)
        with self.assertRaisesRegex(ValueError, "direct Commons photograph"):
            reviewed_thumbnail(
                "https://example.org/wikipedia/commons/3/31/Reviewed.jpg"
            )

    def test_parallel_photo_cache_creates_directory_and_keeps_complete_bytes(
        self,
    ) -> None:
        with TemporaryDirectory() as directory:
            destination = Path(directory) / "new-cache" / "digest"
            photo = b"decoded image bytes" * 4096
            with ThreadPoolExecutor(max_workers=2) as workers:
                first = workers.submit(cache_photo, destination, photo)
                second = workers.submit(cache_photo, destination, photo)
                first.result()
                second.result()
            self.assertEqual(destination.read_bytes(), photo)
            self.assertEqual(list(destination.parent.iterdir()), [destination])
            with self.assertRaisesRegex(ValueError, "Cached bytes differ"):
                cache_photo(destination, b"different bytes")
            self.assertEqual(destination.read_bytes(), photo)
