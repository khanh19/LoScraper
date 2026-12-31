"""Hold YouTube stills when the original watch page no longer grants reuse."""

import json
from hashlib import sha256
from io import BytesIO
from unittest import TestCase
from unittest.mock import call, patch

from PIL import Image

from trending.live_discovery_photo_audit import DEFAULT_IMAGE_HOSTS, check_photo
from trending.live_discovery_review import VenueEvidence
from trending.live_discovery_youtube_grant import (
    REUSE_NOTICE,
    YOUTUBE_REUSE_LICENSE,
    YOUTUBE_WATCH_LIMIT,
    youtube_grant_matches,
)

VIDEO_ID = "Example1234"
CANONICAL = f"https://www.youtube.com/watch?v={VIDEO_ID}"
WATCH_PAGE = f"{CANONICAL}&hl=en"
STILL = f"https://i.ytimg.com/vi/{VIDEO_ID}/maxres1.jpg"


def source_page(notice: str) -> bytes:
    """Represent the metadata of a single watch page without related media."""
    row = {
        "metadataRowRenderer": {
            "title": {"runs": [{"text": "License"}]},
            "contents": [{"runs": [{"text": notice}]}],
        },
    }
    record = json.dumps({"metadataRowContainerRenderer": {"rows": [row]}})
    return (
        f'<link rel="canonical" href="{CANONICAL}">'
        '<span itemprop="author"><link itemprop="name" content="Test creator"></span>'
        f"<script>var ytInitialData = {record};</script>"
    ).encode()


class YouTubeGrantTests(TestCase):
    def test_checks_canonical_watch_grant_before_fetching_static_display_image(
        self,
    ) -> None:
        with BytesIO() as buffer:
            Image.new("RGB", (4, 4)).save(buffer, format="JPEG")
            data = buffer.getvalue()
        venue = VenueEvidence(
            place_id="branch",
            city="hanoi",
            branch_source="https://example.org/branch",
            operating_source="https://example.org/hours",
            photo_source=f"https://youtu.be/{VIDEO_ID}",
            photo_license=YOUTUBE_REUSE_LICENSE,
            photo_url=STILL,
            photo_sha256=sha256(data).hexdigest(),
        )
        with (
            patch("trending.live_discovery_photo_audit.public_url"),
            patch(
                "trending.live_discovery_photo_audit.fetch_photo",
                side_effect=[source_page(REUSE_NOTICE), data],
            ) as fetch,
        ):
            result = check_photo(venue, allowed_hosts=DEFAULT_IMAGE_HOSTS)
        self.assertEqual(result.status, "verified")
        self.assertEqual(
            fetch.call_args_list,
            [call(WATCH_PAGE, byte_limit=YOUTUBE_WATCH_LIMIT), call(STILL)],
        )

    def test_license_claim_in_the_description_cannot_replace_the_structured_license(
        self,
    ) -> None:
        body = (
            source_page("Standard YouTube License") + f"<p>{REUSE_NOTICE}</p>".encode()
        )
        self.assertFalse(youtube_grant_matches(body, source_url=WATCH_PAGE))

    def test_verifier_requires_the_same_video_and_a_credited_uploader(self) -> None:
        html = source_page(REUSE_NOTICE)
        self.assertFalse(
            youtube_grant_matches(
                html.replace(b"Example1234", b"Different12"), source_url=WATCH_PAGE
            )
        )
        self.assertFalse(
            youtube_grant_matches(
                html.replace(b"Test creator", b" "), source_url=WATCH_PAGE
            )
        )
