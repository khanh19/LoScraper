"""Prevent ambiguous permission changes before syncing any part of a manifest."""

import json
import unittest
from datetime import UTC, datetime
from unittest.mock import patch

from trending.images import authorize, permissions
from trending.model import Candidate

NOW = datetime(2026, 11, 1, tzinfo=UTC)
GRANT = {
    "id": "event-photo",
    "creator": "Organizer",
    "scope": "asset",
    "source_slug": "ticketbox",
    "license_name": "permission",
    "license_url": "https://example.org/license",
    "evidence_url": "https://example.org/review",
    "image_url": "https://example.org/event.jpg",
    "reviewed_at": NOW.isoformat(),
}


class PermissionManifest(unittest.TestCase):
    def test_current_manifest_is_valid_for_collection(self) -> None:
        # Validate the file a real run would read, using the actual clock.
        permissions(datetime.now(UTC))

    def test_future_grant_is_rejected(self) -> None:
        with patch("pathlib.Path.read_text", return_value=json.dumps([GRANT])):
            with self.assertRaisesRegex(ValueError, "invalid_permission_review_date"):
                permissions(NOW.replace(year=2025))

    def test_explicit_withdrawal_requires_a_boolean(self) -> None:
        for value in ("false", 1, None):
            with self.subTest(value=value):
                raw = json.dumps([{**GRANT, "revoked": value}])
                with (
                    patch("pathlib.Path.read_text", return_value=raw),
                    self.assertRaisesRegex(
                        TypeError, "invalid_image_permission_revocation"
                    ),
                ):
                    permissions(NOW)

    def test_conflicting_rows_do_not_depend_on_file_order(self) -> None:
        withdrawn = {**GRANT, "revoked": True}
        for rows in ([GRANT, withdrawn], [withdrawn, GRANT]):
            with (
                patch("pathlib.Path.read_text", return_value=json.dumps(rows)),
                self.assertRaisesRegex(ValueError, "duplicate_image_permission_id"),
            ):
                permissions(NOW)

    def test_expired_or_invalid_approval_cannot_reauthorize_an_image(self) -> None:
        """The expiry instant is exclusive even when the image URL still matches."""
        event = Candidate(
            "ticketbox",
            "Ticketbox",
            "https://example.org/event",
            "Show",
            "event",
            image_url="https://example.org/event.jpg",
            image_association_verified=True,
        )
        for expiry in (NOW.isoformat(), "unknown", None):
            with self.subTest(expiry=expiry):
                authorize(event, NOW, [{**GRANT, "expires_at": expiry}])
                self.assertFalse(event.image_permitted)
                self.assertIsNone(event.image_permission)
