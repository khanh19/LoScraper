"""Verify exact reviewed workbook IDs and retry-safe result coordinates."""

import json
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from trending.live_discovery_photo_audit import PhotoCheck
from trending.live_discovery_review import VENUE_REVIEW_DAYS
from trending.live_discovery_sheets import RESULTS
from trending.live_discovery_sheets_review import (
    EXPIRED_REVIEW,
    REVIEW_COLUMNS,
    read_decisions,
    sync_decisions,
)

DAY = date(2026, 12, 27)
PHOTO = "https://example.org/venue-photo.jpg"
DIGEST = "a" * 64
SOURCE_HEADER = [f"Source column {column}" for column in range(1, 14)]


def decision(theme: str) -> dict[str, object]:
    """Represent one exact branch reviewed for its own theme."""
    return {
        "result_id": f"hanoi|{theme}|venue-1",
        "city_id": "hanoi",
        "theme_id": theme,
        "venue_id": "venue-1",
        "display_name": "Venue One",
        "branch_address": "1 Example Street",
        "source_url": "https://example.org/independent",
        "branch_source_url": "https://example.org/branch",
        "operating_source_url": "https://example.org/hours",
        "photo_url": PHOTO,
        "photo_source_url": "https://example.org/creator",
        "photo_license_url": "https://creativecommons.org/licenses/by/4.0/",
        "photo_credit": "Creator",
        "photo_sha256": DIGEST,
        "verified_on": DAY.isoformat(),
        "source_row_ids": ["HN-NH-09-1"],
        "status": "verified_branch_theme_fit",
        "reason": "Exact branch review.",
    }


class ReviewedWorkbookTests(TestCase):
    def test_exact_ids_replay_and_one_live_check_for_a_shared_branch_photo(
        self,
    ) -> None:
        decisions = read_decisions(
            json.dumps([decision("restaurants-9"), decision("restaurants-1")]).encode(),
            as_of=DAY,
        )
        book = Mock()
        book.read.side_effect = [[SOURCE_HEADER], [SOURCE_HEADER]]
        with (
            TemporaryDirectory() as directory,
            patch("trending.live_discovery_sheets_review.audit_venues") as audit,
        ):
            output = Path(directory) / "review.json"
            audit.return_value = [PhotoCheck("venue-1", PHOTO, DIGEST, "verified")]
            sync_decisions(
                book,
                decisions,
                as_of=DAY,
                allowed_hosts=frozenset({"example.org"}),
                evidence_path=output,
            )
            image_inputs = list(audit.call_args.args[0])
            self.assertEqual(len(image_inputs), 1)
            initial = book.write.call_args.args[0]
            rows = [row for _, row in initial[RESULTS]]
            self.assertEqual(rows[0], [*SOURCE_HEADER, *REVIEW_COLUMNS])
            metadata = dict(zip(REVIEW_COLUMNS, rows[1][13:], strict=True))
            self.assertEqual(
                metadata["Theme evidence URL"], "https://example.org/independent"
            )
            self.assertEqual(metadata["Display photo URL"], PHOTO)
            self.assertEqual(metadata["Photo credit"], "Creator")
            self.assertEqual(metadata["Theme reviewed on"], DAY.isoformat())
            self.assertEqual(metadata["Workbook lead IDs"], "HN-NH-09-1")
            book.read.side_effect = [[rows[0]], [row[:13] for row in rows]]
            sync_decisions(
                book,
                decisions,
                as_of=DAY,
                allowed_hosts=frozenset({"example.org"}),
                evidence_path=output,
            )
            self.assertEqual(book.write.call_args.args[0], initial)
            evidence = json.loads(output.read_bytes())
            self.assertEqual(
                {row["result_id"] for row in evidence}, {row[0] for row in rows[1:]}
            )
            self.assertTrue(all(row["live_status"] == "verified" for row in evidence))

    def test_existing_results_columns_are_protected(self) -> None:
        decisions = read_decisions(
            json.dumps([decision("restaurants-9")]).encode(), as_of=DAY
        )
        book = Mock()
        book.read.return_value = [[*SOURCE_HEADER, "My notes"]]
        with (
            TemporaryDirectory() as directory,
            self.assertRaisesRegex(ValueError, "already in use"),
        ):
            sync_decisions(
                book,
                decisions,
                as_of=DAY,
                allowed_hosts=frozenset({"example.org"}),
                evidence_path=Path(directory) / "review.json",
            )
        book.write.assert_not_called()

    def test_invalid_key_and_duplicate_rows_fail_before_any_write(self) -> None:
        original = decision("restaurants-9")
        invalid = {**original, "result_id": "hcmc|restaurants-9|venue-1"}
        for rows in ([invalid], [original, original]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                read_decisions(json.dumps(rows).encode(), as_of=DAY)

    def test_review_holds_keep_the_exact_result_id_without_fetching_a_missing_photo(
        self,
    ) -> None:
        original = decision("restaurants-9")
        hold = {
            key: value
            for key, value in original.items()
            if not key.startswith("photo_")
        }
        hold.update(
            status="held", reason="Exact branch has no photo cleared for reuse."
        )
        book = Mock()
        old_row = [original["result_id"], *([""] * 12)]
        book.read.side_effect = [[SOURCE_HEADER], [SOURCE_HEADER, old_row]]
        with (
            TemporaryDirectory() as directory,
            patch(
                "trending.live_discovery_sheets_review.audit_venues", return_value=[]
            ) as audit,
        ):
            output = Path(directory) / "review.json"
            sync_decisions(
                book,
                read_decisions(json.dumps([hold]).encode(), as_of=DAY),
                as_of=DAY,
                allowed_hosts=frozenset({"example.org"}),
                evidence_path=output,
            )
            self.assertEqual(list(audit.call_args.args[0]), [])
            _, (row_number, result) = book.write.call_args.args[0][RESULTS]
            self.assertEqual(row_number, 2)
            self.assertEqual(result[0], original["result_id"])
            self.assertEqual(result[11:13], ["Held", hold["reason"]])
            [evidence] = json.loads(output.read_bytes())
            self.assertEqual(evidence["live_status"], "not_checked")
            self.assertIsNone(evidence["live_checked_on"])
        with self.assertRaises(ValueError):
            read_decisions(
                json.dumps([{**hold, "status": original["status"]}]).encode(), as_of=DAY
            )

    def test_expired_review_updates_existing_key_without_blocking_current_venue(
        self,
    ) -> None:
        expired = decision("restaurants-9")
        expired_day = DAY - timedelta(days=VENUE_REVIEW_DAYS + 1)
        expired["verified_on"] = expired_day.isoformat()
        current = decision("restaurants-1")
        current["verified_on"] = (expired_day + timedelta(days=1)).isoformat()
        current["result_id"] = "hanoi|restaurants-1|venue-2"
        current["venue_id"] = "venue-2"
        decisions = read_decisions(json.dumps([expired, current]).encode(), as_of=DAY)
        book = Mock()
        old_row = [expired["result_id"], *([""] * 12)]
        book.read.side_effect = [[SOURCE_HEADER], [SOURCE_HEADER, old_row]]
        check = PhotoCheck("venue-2", PHOTO, DIGEST, "verified")
        with (
            TemporaryDirectory() as directory,
            patch(
                "trending.live_discovery_sheets_review.audit_venues",
                return_value=[check],
            ) as audit,
        ):
            output = Path(directory) / "review.json"
            sync_decisions(
                book,
                decisions,
                as_of=DAY,
                allowed_hosts=frozenset(),
                evidence_path=output,
            )
            self.assertEqual(
                [venue.place_id for venue in audit.call_args.args[0]], ["venue-2"]
            )
            _, (position, stale_row), (_, current_row) = book.write.call_args.args[0][
                RESULTS
            ]
            self.assertEqual((position, stale_row[0]), (2, expired["result_id"]))
            self.assertEqual(stale_row[11:13], ["Held", EXPIRED_REVIEW])
            self.assertEqual(current_row[11], "Verified")
            stale, _ = json.loads(output.read_bytes())
            self.assertIsNone(stale["live_checked_on"])
            self.assertEqual(stale["live_hold"], EXPIRED_REVIEW)

    def test_future_review_still_fails(self) -> None:
        row = decision("restaurants-9")
        row["verified_on"] = (DAY + timedelta(days=1)).isoformat()
        with self.assertRaisesRegex(ValueError, "future review date"):
            read_decisions(json.dumps([row]).encode(), as_of=DAY)
