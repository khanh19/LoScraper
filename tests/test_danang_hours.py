"""Daily opening times require matching publisher dates and an explicit daily instruction."""

import json
from datetime import UTC, datetime
from unittest import TestCase
from unittest.mock import Mock

from bs4 import BeautifulSoup

from trending.adapters import CollectionSource, collect_source
from trending.model import Candidate

AGENDA = "Thứ Sáu, 18 tháng 12 đến Chủ Nhật, 20 tháng 12"
DESCRIPTION = "Ba ngày, từ thứ Sáu 18/12 đến Chủ Nhật 20/12, 14h đến 21h mỗi ngày."
URL = "https://lifeofdanang.com/vi/danang/market"
CONFIG: CollectionSource = {"seeds": [], "name": "Life of Da Nang", "hosts": ["lifeofdanang.com"]}


def market(*, text: str = DESCRIPTION, agenda: str = AGENDA, status: str = "EventScheduled") -> Candidate:
    """Replay date-only structured data and the matching primary agenda through the adapter."""
    structured = json.dumps(
        {
            "@type": "Event",
            "name": "Chợ Giáng sinh Han River",
            "eventStatus": f"https://schema.org/{status}",
            "description": text,
            "startDate": "2026-12-18",
            "endDate": "2026-12-20",
            "location": {"name": "Courtyard by Marriott", "address": "58 Bạch Đằng, Đà Nẵng"},
        }
    )
    client = Mock()
    client.get.return_value = BeautifulSoup(
        f"<main><dt>Thời gian</dt><dd><span>{agenda}</span></dd></main>"
        f'<script type="application/ld+json">{structured}</script>',
        "html.parser",
    )
    results, _ = collect_source(
        "lifeofdanang",
        CONFIG,
        client,
        datetime(2026, 12, 15, tzinfo=UTC),
        extra_urls=[URL],
        existing_only=True,
    )
    return results[0]


class DailyTimeTests(TestCase):
    """A multi-day market closes each night and keeps its last session."""

    def test_each_open_day_has_one_session(self) -> None:
        """Check the complete local range including the final Sunday."""
        sessions = market().occurrences
        self.assertEqual(len(sessions), 3)
        for day, session in enumerate(sessions, start=18):
            self.assertEqual(session.starts_at, f"2026-12-{day}T14:00:00+07:00")
            self.assertEqual(session.ends_at, f"2026-12-{day}T21:00:00+07:00")
            self.assertEqual(session.precision, "time")

    def test_unclear_dates_or_hours_preserve_original_precision(self) -> None:
        """Missing or contradictory details must never grant an exact session."""
        for event in (
            market(text=DESCRIPTION.replace("mỗi ngày", "ngày khai mạc")),
            market(text=DESCRIPTION.replace("18/12", "19/12")),
            market(text=DESCRIPTION.replace("21h", "01h")),
            market(text=DESCRIPTION + " Riêng ngày cuối đóng cửa lúc 19h."),
            market(text=DESCRIPTION + " Trừ thứ Bảy."),
            market(agenda=AGENDA.replace("20", "21")),
            market(status="EventCancelled"),
        ):
            self.assertEqual(len(event.occurrences), 1)
            self.assertEqual(event.occurrences[0].precision, "date")
