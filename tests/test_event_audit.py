"""Keep the readiness report honest when inventory is empty or duplicated."""

from dataclasses import replace
from unittest import TestCase

from trending.event_audit import EventDecision, decision_summary


class EventAuditTest(TestCase):
    """Exercise the same event identity rules used for the release evidence."""

    def setUp(self) -> None:
        """Build a held event without usable photo or session metadata."""
        self.held = EventDecision(
            city="hanoi",
            event_id="one",
            reason="unverified",
            section=None,
            venue=None,
            precision=None,
            has_image=False,
            source_url=None,
            verified_at=None,
        )

    def test_distinguishes_empty_from_withheld(self) -> None:
        """An expired source must not look like an empty database."""
        live = replace(self.held, event_id="two", reason="eligible", section="weekly")
        report = decision_summary([live, self.held])
        self.assertIn("hanoi · eligible=1, unverified=1", report)
        self.assertIn("danang · no stored events", report)

    def test_duplicate_id_stops_the_audit(self) -> None:
        """Prevent duplicate joins from inflating release evidence."""
        with self.assertRaisesRegex(ValueError, "Duplicate event"):
            decision_summary([self.held, self.held])
