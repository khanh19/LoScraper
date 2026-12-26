"""Check weekly candidate assembly and evidence held out of the packet."""

import hashlib
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from PIL import Image

from trending.live_discovery_weekly import ThemeInput, assemble_packet

REVIEW_DATE = date(2026, 12, 26)
EVIDENCE_URL = "https://example.org/venue"


class LiveDiscoveryWeeklyTests(unittest.TestCase):
    def test_partial_theme_is_reported_with_its_source_digest_and_no_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = theme_payload(1, digest="a" * 64)
            packet = assemble_packet(
                inputs=[ThemeInput("hanoi", "restaurants-1", source)], plans=None,
                as_of=REVIEW_DATE, photo_directory=Path(directory),
            )
        self.assertIsNone(packet.candidate)
        self.assertEqual(packet.report["status"], "no_candidate_editions")
        self.assertEqual(packet.report["theme_rankings"], [{
            "city": "hanoi", "theme": "restaurants-1", "as_of": "2026-12-26", "eligible_count": 1,
            "held_count": 0, "status": "insufficient_verified_venues",
            "input_sha256": hashlib.sha256(source).hexdigest(),
        }])

    def test_qualified_theme_is_ranked_and_bound_to_verified_photo_bytes(self) -> None:
        with io.BytesIO() as image_bytes:
            Image.new("RGB", (2, 2), "red").save(image_bytes, format="PNG")
            photo = image_bytes.getvalue()
        digest = hashlib.sha256(photo).hexdigest()
        photos = [photo] + [make_photo(index) for index in range(1, 10)]
        digests = [hashlib.sha256(data).hexdigest() for data in photos]
        rows = json.loads(theme_payload(10, digest=digest))
        for row, value in zip(rows, digests, strict=True):
            row["venue"]["photo_sha256"] = value
        source = json.dumps(rows).encode()
        with tempfile.TemporaryDirectory() as directory:
            photo_directory = Path(directory)
            with self.assertRaisesRegex(ValueError, "missing its reviewed photo file"):
                assemble_packet(
                    inputs=[ThemeInput("hanoi", "restaurants-1", source)], plans=None,
                    as_of=REVIEW_DATE, photo_directory=photo_directory,
                )
            for value, data in zip(digests, photos, strict=True):
                (photo_directory / value).write_bytes(data)
            packet = assemble_packet(
                inputs=[ThemeInput("hanoi", "restaurants-1", source)], plans=None,
                as_of=REVIEW_DATE, photo_directory=photo_directory,
            )
        assert packet.candidate is not None
        editions = json.loads(packet.candidate)
        self.assertEqual([row["place_id"] for row in editions[0]["venues"]], [f"venue-{i}" for i in range(10)])
        self.assertEqual(packet.report["status"], "coverage_incomplete")
        preflight = packet.report["preflight"]
        assert isinstance(preflight, dict)
        self.assertEqual(preflight["batch_sha256"], hashlib.sha256(packet.candidate).hexdigest())
        self.assertEqual(preflight["distinct_photo_files_verified"], 10)

    def test_rejected_photo_blocks_only_the_matching_branch_and_bytes(self) -> None:
        rows = theme_payload(2, digest="a" * 64)
        evidence = json.dumps([{
            "place_id": "venue-0", "photo_sha256": "a" * 64,
            "reason": "Unrelated venue", "source": EVIDENCE_URL,
        }]).encode()
        packet = assemble_packet(
            inputs=[ThemeInput("hanoi", "restaurants-1", rows)], plans=None,
            as_of=REVIEW_DATE, photo_directory=Path("."), photo_hold_payload=evidence,
        )
        rankings = packet.report["theme_rankings"]
        assert isinstance(rankings, list)
        self.assertEqual(rankings[0]["eligible_count"], 1)
        self.assertEqual(rankings[0]["reviewed_photo_holds"], json.loads(evidence))

        replacement = json.loads(rows)
        replacement[-1]["venue"]["photo_sha256"] = "b" * 64
        packet = assemble_packet(
            inputs=[ThemeInput("hanoi", "restaurants-1", json.dumps(replacement).encode())],
            plans=None, as_of=REVIEW_DATE, photo_directory=Path("."), photo_hold_payload=evidence,
        )
        rankings = packet.report["theme_rankings"]
        assert isinstance(rankings, list)
        self.assertEqual(rankings[0]["eligible_count"], 2)
        self.assertNotIn("reviewed_photo_holds", rankings[0])

    def test_theme_cannot_bypass_ranking_through_plan_input(self) -> None:
        payload = json.dumps([{"kind": "theme", "city": "hanoi", "key": "restaurants-1", "venues": []}])
        with self.assertRaisesRegex(ValueError, "only contain Plans"):
            assemble_packet(inputs=[], plans=payload.encode(), as_of=REVIEW_DATE, photo_directory=Path("."))


def theme_payload(count: int, *, digest: str) -> bytes:
    """Make independent, equally ranked evidence so the stable branch ID wins."""
    return json.dumps([
        {
            "venue": {
                "place_id": f"venue-{i}", "city": "hanoi", "branch_source": EVIDENCE_URL,
                "operating_source": EVIDENCE_URL, "photo_source": EVIDENCE_URL,
                "photo_license": EVIDENCE_URL, "photo_url": EVIDENCE_URL, "photo_sha256": digest,
            },
            "reviewed_on": REVIEW_DATE.isoformat(), "theme_evidence_url": EVIDENCE_URL, "independent": True,
            "mentions": [{
                "url": EVIDENCE_URL, "publisher_id": "test-publisher", "published_on": REVIEW_DATE.isoformat(),
            }],
        }
        for i in reversed(range(count))
    ]).encode()


def make_photo(index: int) -> bytes:
    """Generate distinct test bytes for each venue in an edition."""
    with io.BytesIO() as output:
        Image.new("RGB", (2, 2), (0, index, 0)).save(output, format="PNG")
        return output.getvalue()
