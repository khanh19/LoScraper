"""Life of Da Nang cards show the event's own photo, not its generated share card."""

import json
import unittest
from datetime import UTC, datetime

from bs4 import BeautifulSoup

from trending.adapters import LifeOfDaNang

NOW = datetime(2026, 12, 22, tzinfo=UTC)
URL = "https://lifeofdanang.com/vi/danang/c-bar-christmas-eve-bands-2026-12-24"
SHARE_CARD = "https://lifeofdanang.com/api/event-og/c-bar-christmas-eve-bands-2026-12-24?p=1&l=vi"


def page(event: dict) -> BeautifulSoup:
    return BeautifulSoup(
        f"""<html><head>
        <meta property="og:image" content="{SHARE_CARD}">
        <script type="application/ld+json">{json.dumps(event)}</script>
        </head><body><main><h1>C Bar Christmas Eve</h1></main></body></html>""",
        "html.parser",
    )


def parse(event: dict):
    adapter = LifeOfDaNang("lifeofdanang", {"name": "Life of Da Nang", "hosts": ["lifeofdanang.com"]})
    return adapter.parse(page(event), URL, NOW)


class LifeOfDaNangImage(unittest.TestCase):
    def test_declared_event_photo_replaces_share_card(self) -> None:
        c = parse({"@type": "Event", "name": "C Bar Christmas Eve", "image": ["/demos/c-bar/hero.jpg"]})
        self.assertEqual(c.image_url, "https://lifeofdanang.com/demos/c-bar/hero.jpg")
        self.assertTrue(c.image_association_verified)

    def test_event_without_photo_stays_unverified(self) -> None:
        c = parse({"@type": "Event", "name": "C Bar Christmas Eve"})
        self.assertFalse(c.image_association_verified)


if __name__ == "__main__":
    unittest.main()
