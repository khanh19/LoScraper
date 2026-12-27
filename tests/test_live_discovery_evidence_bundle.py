"""Verify that private evidence is pinned and reopened without extra files."""

import json
from hashlib import sha256 as digest_bytes
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from trending.live_discovery_evidence_bundle import (
    download_drive,
    pack_bundle,
    public_receipt,
    sha256,
    unpack_bundle,
)


def write_evidence(root: Path) -> str:
    """Build local files with one selected photo and one unrelated image."""
    evidence = root / "evidence"
    (evidence / "themes").mkdir(parents=True)
    (evidence / "photos").mkdir()
    pixels = b"reviewed photo bytes"
    digest = digest_bytes(pixels).hexdigest()
    (evidence / "photos" / digest).write_bytes(pixels)
    (evidence / "photo-holds.json").write_text("[]")
    (evidence / "themes" / "hanoi__restaurants-6.json").write_text(
        json.dumps([{"venue": {"photo_sha256": digest}}])
    )
    (evidence / "photos" / ("f" * 64)).write_bytes(b"not in the review")
    (evidence / "notes.txt").write_text("not an input manifest")
    return digest


class EvidenceBundleTests(TestCase):
    def test_repeated_pack_and_unpack_preserve_exact_review_inputs(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            photo = write_evidence(root)
            bundle, repeat = root / "review.zip", root / "repeat.zip"
            digest = pack_bundle(root / "evidence", bundle)
            self.assertEqual(pack_bundle(root / "evidence", repeat), digest)
            unpack_bundle(bundle, root / "review", expected_digest=digest)
            members = sorted(
                str(path.relative_to(root / "review"))
                for path in (root / "review").rglob("*")
                if path.is_file()
            )
            self.assertEqual(
                members,
                [
                    "photo-holds.json",
                    f"photos/{photo}",
                    "themes/hanoi__restaurants-6.json",
                ],
            )
            self.assertEqual(sha256(root / "review" / "photos" / photo), photo)

    def test_wrong_digest_and_unexpected_files_leave_no_review_directory(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            bundle = root / "review.zip"
            with ZipFile(bundle, "w") as archive:
                archive.writestr("photo-holds.json", "[]")
                archive.writestr("plans.json", "[]")
                archive.writestr("other.json", "{}")
            output = root / "staged"
            with self.assertRaisesRegex(ValueError, "does not match"):
                unpack_bundle(bundle, output, expected_digest="1" * 64)
            with self.assertRaisesRegex(ValueError, "unexpected file"):
                unpack_bundle(bundle, output, expected_digest=sha256(bundle))
            self.assertFalse(output.exists())

    def test_drive_fetch_uses_one_authenticated_file_endpoint(self) -> None:
        with TemporaryDirectory() as directory:
            output = Path(directory) / "review.zip"
            with patch("trending.live_discovery_evidence_bundle.requests.get") as get:
                response = get.return_value.__enter__.return_value
                response.status_code = 200
                response.iter_content.return_value = [b"exact", b" bytes"]
                download_drive("file_id_123", output, token="test-only")
            self.assertEqual(output.read_bytes(), b"exact bytes")
            self.assertEqual(
                get.call_args.args,
                ("https://www.googleapis.com/drive/v3/files/file_id_123",),
            )
            self.assertEqual(
                get.call_args.kwargs["headers"], {"Authorization": "Bearer test-only"}
            )
            self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_public_receipt_only_contains_counts_and_digests(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            batch = root / "batch"
            batch.mkdir()
            (batch / "candidate.json").write_text("[]")
            (batch / "review.json").write_text(
                json.dumps(
                    {
                        "status": "candidate_ready_for_review",
                        "candidate_live_review": [
                            {
                                "kind": "theme",
                                "status": "live_verified",
                                "source_url": "https://private.example.com/",
                            }
                        ],
                        "theme_rankings": [{"private_note": "Out of place"}],
                    }
                )
            )
            summary = public_receipt(root, bundle_digest="b" * 64)
            self.assertEqual(
                summary,
                {
                    "expected_bundle_sha256": "b" * 64,
                    "status": "candidate_ready_for_review",
                    "candidate_sha256": sha256(batch / "candidate.json"),
                    "verified_themes": 1,
                    "verified_plans": 0,
                    "editions_needing_recheck": 0,
                },
            )
