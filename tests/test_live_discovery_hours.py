"""Exercise exact branch matching and conservative scheduled visit checks."""

import json
from datetime import date
from unittest import TestCase

from bs4 import BeautifulSoup

from trending.live_discovery_hours import Branch, Visit, check_visit, opening_windows

SOURCE = "https://example.org/branch"
HANOI = Branch("Quán Bánh Mì", "66 Tô Hiến Thành, Hà Nội")


def page(*records: dict[str, object]) -> BeautifulSoup:
    """Build one publisher graph without using external requests."""
    payload = json.dumps({"@graph": records})
    return BeautifulSoup(
        f'<script type="application/ld+json">{payload}</script>', "html.parser"
    )


def branch_record(branch: Branch, *hours: dict[str, object]) -> dict[str, object]:
    """Represent a publisher record carrying a complete address."""
    return {
        "name": branch.name,
        "address": {"streetAddress": branch.address},
        "openingHoursSpecification": hours,
    }


class LiveDiscoveryHoursTests(TestCase):
    """Preserve exact branch identity and room for the entire visit."""

    def test_requires_full_address_and_one_matching_record(self) -> None:
        wrong_branch = Branch(HANOI.name, "660 Tô Hiến Thành, Hà Nội")
        with self.assertRaisesRegex(ValueError, "one exact"):
            opening_windows(page(branch_record(wrong_branch)), branch=HANOI)
        exact = branch_record(HANOI)
        with self.assertRaisesRegex(ValueError, "one exact"):
            opening_windows(page(exact, exact), branch=HANOI)

    def test_requires_one_continuous_regular_window_for_visit(self) -> None:
        soup = page(
            branch_record(
                HANOI,
                {
                    "dayOfWeek": "https://schema.org/Saturday",
                    "opens": "08:00",
                    "closes": "10:30",
                },
                {"dayOfWeek": ["Saturday"], "opens": "12:00", "closes": "20:00"},
                {
                    "dayOfWeek": "Sunday",
                    "opens": "08:00",
                    "closes": "22:00",
                    "validThrough": "2026-12-27",
                },
            )
        )
        observed = date(2026, 12, 26)
        for visit, expected in (
            (Visit("Saturday", "10:00", 30), "fits_reviewed_regular_hours"),
            (Visit("Saturday", "10:15", 30), "held_missing_or_conflicting_hours"),
            (Visit("Sunday", "10:00", 30), "held_missing_or_conflicting_hours"),
        ):
            with self.subTest(visit=visit):
                receipt = check_visit(
                    soup, source=SOURCE, branch=HANOI, visit=visit, as_of=observed
                )
                self.assertEqual(receipt["status"], expected)

    def test_overnight_window_covers_week_boundary(self) -> None:
        soup = page(
            branch_record(
                HANOI,
                {"dayOfWeek": "Sunday", "opens": "21:00", "closes": "01:30"},
            )
        )
        receipt = check_visit(
            soup,
            source=SOURCE,
            branch=HANOI,
            visit=Visit("Monday", "00:45", 45),
            as_of=date(2026, 12, 26),
        )
        self.assertEqual(receipt["status"], "fits_reviewed_regular_hours")
