"""Prevent ambiguous permission changes before syncing any part of a manifest."""

import json
import unittest
from datetime import UTC, datetime
from unittest.mock import patch

from trending.images import permissions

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
    def test_explicit_withdrawal_requires_a_boolean(self) -> None:
        for value in ("false", 1, None):
            with self.subTest(value=value):
                raw = json.dumps([{**GRANT, "revoked": value}])
                with (
                    patch("pathlib.Path.read_text", return_value=raw),
                    self.assertRaisesRegex(TypeError, "invalid_image_permission_revocation"),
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
