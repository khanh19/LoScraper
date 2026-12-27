"""Regressions for Wikimedia Commons license and display-source verification."""

from unittest import TestCase
from unittest.mock import patch

from trending.live_discovery_commons_grant import (
    COMMONS_PAGE_LIMIT,
    commons_grant_matches,
)
from trending.live_discovery_photo_audit import DEFAULT_IMAGE_HOSTS, check_photo
from trending.live_discovery_review import VenueEvidence

SOURCE = "https://commons.wikimedia.org/wiki/File:Local_venue_(12345678).jpg"
FILENAME = "Local_venue_%2812345678%29.jpg"
ORIGINAL = f"https://upload.wikimedia.org/wikipedia/commons/a/ab/{FILENAME}"
THUMB = f"https://thumb.wikimedia.org/wikipedia/commons/thumb/a/ab/{FILENAME}/960px-{FILENAME}"
LICENSE = "https://creativecommons.org/licenses/by-sa/3.0/"
OPEN_PAGE = f"""
    <div class="fullImageLink"><a href="{ORIGINAL}">Original file</a></div>
    <table><tr><td id="fileinfotpl_aut">Author</td><td>Test photographer</td></tr></table>
    <div class="licensetpl"><a href="{LICENSE}deed.en">CC BY-SA 3.0</a></div>
    <footer><a href="https://creativecommons.org/publicdomain/zero/1.0/">CC0</a></footer>
"""


class CommonsGrantTests(TestCase):
    """Check file-level records and ignore unrelated page footer licenses."""

    def test_original_and_thumbnail_share_the_reviewed_file_and_grant(self) -> None:
        for image in (ORIGINAL, f"{THUMB}?utm_source=commons.wikimedia.org"):
            with self.subTest(image=image):
                self.assertTrue(
                    commons_grant_matches(
                        payload=OPEN_PAGE.encode(),
                        source_url=SOURCE,
                        image_url=image,
                        reviewed_license=LICENSE,
                    )
                )

    def test_missing_or_mismatched_original_rights_hold_before_display_fetch(
        self,
    ) -> None:
        venue = VenueEvidence(
            place_id="branch",
            city="hanoi",
            branch_source="https://example.org/branch",
            operating_source="https://example.org/hours",
            photo_source=SOURCE,
            photo_license=LICENSE,
            photo_url=THUMB,
            photo_sha256="c" * 64,
        )
        cases = (
            OPEN_PAGE.replace(
                LICENSE, "https://creativecommons.org/licenses/by-nc/3.0/"
            ),
            OPEN_PAGE.replace("Test photographer", ""),
            OPEN_PAGE.replace("/a/ab/", "/c/cz/"),
            OPEN_PAGE.replace('class="licensetpl"', 'class="description"'),
        )
        for html in cases:
            with (
                self.subTest(html=html),
                patch("trending.live_discovery_photo_audit.public_url"),
                patch(
                    "trending.live_discovery_photo_audit.fetch_photo",
                    return_value=html.encode(),
                ) as fetch,
            ):
                result = check_photo(venue, allowed_hosts=DEFAULT_IMAGE_HOSTS)
                self.assertEqual(result.reason, "unverified_photo_source")
                fetch.assert_called_once_with(SOURCE, byte_limit=COMMONS_PAGE_LIMIT)

    def test_public_domain_release_requires_a_matching_publisher_template(self) -> None:
        page = (
            OPEN_PAGE.replace('<div class="licensetpl">', "<div>")
            + """
            <table class="licensetpl"><tr><td>
              <span class="licensetpl_short">Public domain</span>
            </td></tr></table>
            <div id="catlinks"><a href="/wiki/Category:PD-user">PD-user</a></div>
        """
        )
        marker = "https://creativecommons.org/publicdomain/mark/1.0/"
        self.assertTrue(
            commons_grant_matches(
                payload=page.encode(),
                source_url=SOURCE,
                image_url=THUMB,
                reviewed_license=marker,
            )
        )
        self.assertFalse(
            commons_grant_matches(
                payload=page.replace('id="catlinks"', "").encode(),
                source_url=SOURCE,
                image_url=THUMB,
                reviewed_license=marker,
            )
        )

    def test_flickr_import_requires_a_link_to_the_original_id(self) -> None:
        image = "https://live.staticflickr.com/7450/12345678_0b0f85f9d2_b.jpg"
        page = (
            OPEN_PAGE
            + '<a href="https://www.flickr.com/photos/author/12345678">Source</a>'
        )
        for candidate, expected in (
            (page, True),
            (page.replace("author/123", "author/987"), False),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(
                    commons_grant_matches(
                        payload=candidate.encode(),
                        source_url=SOURCE,
                        image_url=image,
                        reviewed_license=LICENSE,
                    ),
                    expected,
                )
