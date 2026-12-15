"""Protect event identity and bookable dates when expanding Ticketbox coverage."""

import unittest
from datetime import UTC, datetime
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup

from trending.adapters import CollectionSource, Ticketbox, collect_source
from trending.http import FetchError, PublicClient
from trending.model import CONFIRMED_SCHEDULE_CONFLICT, Candidate

NOW = datetime(2026, 12, 15, 12, tzinfo=UTC)
HOME = "https://ticketbox.vn/"
PRIMARY = HOME + "theatre-26629"
EXTRA = HOME + "workshop-26876"
SOURCE: CollectionSource = {"hosts": ["ticketbox.vn"], "seeds": [HOME]}


def showing(day: int, status: str) -> dict[str, object]:
    """Model one timed performance in the publisher response."""
    return {
        "startTime": f"2026-12-{day:02d}T12:00:00Z",
        "endTime": f"2026-12-{day:02d}T15:00:00Z",
        "status": status,
    }


class TicketAvailability(unittest.TestCase):
    """A ticket state is not an organizer's cancellation notice."""

    def event(
        self, *sessions: dict[str, object], status: str = "select_showing"
    ) -> Candidate:
        client = Mock(spec=PublicClient)
        client.get.return_value = {
            "data": {
                "result": {"id": 26629, "status": status, "showings": list(sessions)}
            }
        }
        event = Candidate("ticketbox", "Ticketbox", PRIMARY, "Kịch", "event")
        with (
            patch.object(Ticketbox, "fetch"),
            patch.object(Ticketbox, "parse_many", return_value=[event]),
        ):
            events, failures = collect_source(
                "ticketbox",
                SOURCE,
                client,
                NOW,
                existing_only=True,
                extra_urls=[PRIMARY],
            )
        self.assertEqual(failures, [])
        self.assertEqual(len(events), 1)
        return events[0]

    def test_next_available_performance_survives_a_sold_out_date(self) -> None:
        event = self.event(showing(24, "book_now"), showing(16, "sold_out"))
        self.assertEqual(
            [slot.starts_at for slot in event.occurrences],
            ["2026-12-24T12:00:00+00:00"],
        )
        self.assertEqual(event.reasons, [])

    def test_unavailable_event_is_held_without_a_cancellation(self) -> None:
        for state in (
            "sold_out",
            "not_open_for_registration_yet",
            "not_open_for_sale_yet",
        ):
            with self.subTest(state=state):
                event = self.event(showing(16, "book_now"), status=state)
                self.assertEqual(event.occurrences, [])
                self.assertIn(CONFIRMED_SCHEDULE_CONFLICT, event.reasons)
                self.assertEqual(event.status, "active")

    def test_season_pass_is_not_a_continuous_game_after_opening_day(self) -> None:
        season = showing(14, "book_now")
        season["endTime"] = showing(26, "book_now")["endTime"]
        season["ticketTypes"] = [
            {"name": "VÉ MÙA STANDARD"},
            {"name": "Vé mùa Premium"},
        ]
        event = self.event(
            season, showing(16, "book_now"), showing(26, "not_open_for_sale_yet")
        )
        self.assertEqual(
            [slot.starts_at for slot in event.occurrences],
            ["2026-12-16T12:00:00+00:00"],
        )
        held = self.event(season)
        self.assertIn(CONFIRMED_SCHEDULE_CONFLICT, held.reasons)
        self.assertEqual(held.status, "active")

    def test_mixed_ticket_types_do_not_suppress_real_sessions(self) -> None:
        weekend = showing(18, "book_now")
        weekend["endTime"] = showing(20, "book_now")["endTime"]
        weekend["ticketTypes"] = [{"name": "VÉ MÙA STANDARD"}, {"name": "Vé ngày"}]
        self.assertEqual(len(self.event(weekend).occurrences), 1)

    def test_past_booking_does_not_mask_a_sold_out_future(self) -> None:
        event = self.event(showing(10, "book_now"), showing(16, "sold_out"))
        self.assertIn(CONFIRMED_SCHEDULE_CONFLICT, event.reasons)

    def test_unavailable_session_cannot_turn_an_outer_window_into_a_show(self) -> None:
        window = showing(16, "book_now")
        window["endTime"] = showing(24, "book_now")["endTime"]
        event = self.event(window, showing(16, "sold_out"), showing(24, "book_now"))
        self.assertEqual(
            [slot.starts_at for slot in event.occurrences],
            ["2026-12-24T12:00:00+00:00"],
        )


class ListingBudget(unittest.TestCase):
    """The homepage can fill spare detail reads without bypassing publisher checks."""

    def collect(self, *, limit: int, browser: bool) -> list[str]:
        client = Mock(spec=PublicClient)
        client.browser_enabled = browser
        page = BeautifulSoup(
            f'<a href="{PRIMARY}?utm_source=home">TP.HCM • 16 Th 12</a>'
            '<a href="/renamed-26629">TP.HCM • 16 Th 12</a>'
            '<a href="/soon-12345">Sắp mở bán</a>'
            '<a href="https://example.org/foreign-23330">Hà Nội • 20 Th 12</a>'
            f'<a href="{EXTRA}?utm_source=home">TP.HCM • 18 Th 12</a>'
            '<a href="/third-23111">Hà Nội • 20 Th 12</a>',
            "html.parser",
        )
        client.get.return_value = page
        metrics: dict[str, int] = {}
        with (
            patch.object(Ticketbox, "public_listing_links", return_value=[PRIMARY]),
            patch.object(Ticketbox, "fetch", return_value=page) as fetch,
            patch.object(Ticketbox, "parse_many", return_value=[]),
        ):
            _, failures = collect_source(
                "ticketbox", SOURCE, client, NOW, limit=limit, metrics=metrics
            )
        self.assertEqual(failures, [])
        self.assertEqual(metrics["listing_pages"], 2 if browser and limit > 1 else 1)
        return [call.args[1] for call in fetch.call_args_list]

    def test_new_sales_keep_priority_and_distinct_ids_fill_the_remaining_budget(
        self,
    ) -> None:
        self.assertEqual(self.collect(limit=2, browser=True), [PRIMARY, EXTRA])

    def test_no_render_when_budget_is_full_or_browser_is_disabled(self) -> None:
        self.assertEqual(self.collect(limit=1, browser=True), [PRIMARY])
        self.assertEqual(self.collect(limit=2, browser=False), [PRIMARY])

    def test_failed_homepage_does_not_drop_primary_events(self) -> None:
        client = Mock(spec=PublicClient)
        client.browser_enabled = True
        client.get.side_effect = FetchError("http_503")
        with (
            patch.object(Ticketbox, "public_listing_links", return_value=[PRIMARY]),
            patch.object(Ticketbox, "fetch") as fetch,
            patch.object(Ticketbox, "parse_many", return_value=[]),
        ):
            _, failures = collect_source("ticketbox", SOURCE, client, NOW)
        self.assertEqual(failures, [{"stage": "listing", "reason": "http_503"}])
        fetch.assert_called_once_with(client, PRIMARY)

    def test_render_waits_for_card_metadata_instead_of_the_empty_shell(self) -> None:
        page = Mock()
        PublicClient._wait_for_content(page, HOME)
        page.wait_for_selector.assert_called_once_with(
            'a[href]:has-text("•")', state="attached", timeout=15000
        )
        page.wait_for_selector.reset_mock()
        PublicClient._wait_for_content(page, PRIMARY)
        self.assertIn("main", page.wait_for_selector.call_args.args[0])
