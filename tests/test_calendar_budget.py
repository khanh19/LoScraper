"""Cover ranking of discovery leads without granting trust to listing metadata."""

from datetime import UTC, datetime
from unittest import TestCase
from unittest.mock import Mock

from bs4 import BeautifulSoup

from trending.adapters import CollectionSource, category, collect_source
from trending.calendar_queue import CalendarQueue

NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)
CITY = "https://lifeofdanang.com/vi/danang"
GUIDE = "https://lifeofdanang.com/weekly"
DECEMBER = f"{CITY}/thang/2026-12"
JANUARY = f"{CITY}/thang/2027-01"
CONFIG: CollectionSource = {
    "name": "Life of Da Nang",
    "seeds": [GUIDE],
    "hosts": ["lifeofdanang.com"],
}


def page(html: str) -> BeautifulSoup:
    """Supply a publisher page without calling a live service."""
    return BeautifulSoup(f"<main>{html}</main>", "html.parser")


class CalendarBudgetTests(TestCase):
    """Check the final request order against the same cap used in scheduled discovery."""

    def test_rollover_reserves_both_windows_and_checks_detail_evidence(self) -> None:
        """Old archives and off-city links must not consume January's share."""
        client = Mock()
        client.get.side_effect = [
            page("""<section><h2>Thứ Hai, 28 tháng 12</h2><a href="/vi/danang/old">Music</a></section>
                <section><h2>Thứ Năm, 31 tháng 12</h2>
                <a href="/vi/danang/other">Hội An, 42 Phố</a>
                <a href="/vi/danang/unnumbered">Workshop</a></section>"""),
            page("""<section><h2>Thứ Sáu, 1 tháng 1</h2>
                <a href="https://wrong.example/vi/danang/offsite">Music, 11 Main</a>
                <a href="/vi/danang/local">Workshop, 12 Trần Phú</a></section>
                <section><h2>Thứ Tư, 20 tháng 1</h2><a href="/vi/danang/plan">Market</a></section>"""),
            page("Weekly"),
            page("Missing details"),
            page("Missing details"),
        ]
        events, failures = collect_source("lifeofdanang", CONFIG, client, NOW, limit=2)
        urls = [call.args[0] for call in client.get.call_args_list]
        self.assertEqual(
            urls, [DECEMBER, JANUARY, GUIDE, f"{CITY}/local", f"{CITY}/plan"]
        )
        self.assertFalse(failures)
        self.assertEqual(len(events), 2)
        for event in events:
            self.assertIn("unverified_destination", event.validate(NOW))

    def test_guide_is_reachable_even_when_the_calendar_is_full(self) -> None:
        """Avoid losing the weekly guide or repeating a multi-date event."""
        queue = CalendarQueue(
            weekly=["a"] * 20 + list("bcdefghijkl"), planning=["one", "two"]
        )
        links = queue.ordered([GUIDE])
        self.assertEqual(links[:3], ["a", "one", "b"])
        self.assertIn(GUIDE, links[:10])
        self.assertEqual(len(links), len(set(links)))

    def test_explicit_lead_and_refresh_skip_listing_order(self) -> None:
        """A known event must remain recheckable when removed from the calendar."""
        client = Mock()
        client.get.return_value = page("Withdrawn")
        url = f"{CITY}/withdrawn"
        collect_source(
            "lifeofdanang",
            CONFIG,
            client,
            NOW,
            limit=1,
            extra_urls=[url],
            existing_only=True,
        )
        self.assertEqual([call.args[0] for call in client.get.call_args_list], [url])

    def test_grapevine_city_tabs_precede_archive(self) -> None:
        """Retain the publisher's ongoing exhibitions even if their URL is older."""
        origin = "https://hanoigrapevine.com"
        config: CollectionSource = {
            "name": "Hanoi Grapevine",
            "seeds": [origin],
            "hosts": ["hanoigrapevine.com"],
        }
        client = Mock()
        client.get.side_effect = [
            page("""<a href="/vi/2026/12/call">Archive</a>
                 <div class="tabcontents"><div class="wpb_tab">
                 <a href="/vi/2025/12/ongoing">Exhibition</a></div></div>"""),
            page("Detail"),
        ]
        collect_source("hanoigrapevine", config, client, NOW, limit=1)
        self.assertEqual(client.get.call_args.args[0], f"{origin}/vi/2025/12/ongoing")

    def test_liveshow_is_a_music_event(self) -> None:
        """Recognize TicketGo's Vietnamese spelling while retaining word boundaries."""
        self.assertEqual(category("Liveshow Tết Vạn Lộc"), "music")
        self.assertEqual(category("Live Show"), "music")
        self.assertEqual(category("liveshowroom"), "")

    def test_only_labelled_nightlife_address_can_follow_an_arrow(self) -> None:
        """An event's booking footer may mark both address and phone lines with arrows."""
        client = Mock()
        client.get.return_value = page("""<div class="p-detail-1"><h1>Live show</h1>
           <li>Place: Club</li><li>Time: Every Friday</li>
           <p>→ Address: 72-74 Hung Vuong, Da Nang<br>→ Reservations: 123</p></div>""")
        config: CollectionSource = {
            "name": "Nightlife",
            "seeds": [],
            "hosts": ["vietnamnightlife.com"],
        }
        events, _ = collect_source(
            "vietnamnightlife",
            config,
            client,
            NOW,
            extra_urls=["https://vietnamnightlife.com/en/event-123-15.html"],
        )
        self.assertEqual(events[0].address, "72-74 Hung Vuong, Da Nang")
