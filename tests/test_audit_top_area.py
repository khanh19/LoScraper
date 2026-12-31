"""Keep duplicate detection and offline replay independent of public data."""

import csv
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from PIL import Image

from scripts.audit_top_area import (
    collect,
    download,
    fingerprint,
    placements,
    report,
    theme_check,
)


class AuditTests(unittest.TestCase):
    """Guard the distinction between title hints and a verified venue."""

    def test_subject(self) -> None:
        """An illustration may show a different dish despite a working URL."""
        group = {
            "slug": "t",
            "title": "Rice",
            "venues": [
                {
                    "place_id": "a",
                    "image_url": "x",
                    "photo_credit": "Ảnh minh họa noodles",
                }
            ],
        }
        cards = placements("city", {"themes": [group], "lists": []})
        self.assertEqual(theme_check(cards[1], {"rice": "rice"}), "check_mismatch")
        self.assertEqual(cards[0].surface, "inferred_cover")

    def test_scoped_illustration(self) -> None:
        """A reviewed photo takes priority over temporary artwork."""
        art = {"image_url": "fallback", "source_url": "source", "credit": "artist"}
        group = {
            "slug": "t",
            "cover_illustration": art,
            "venues": [{"place_id": "a", "image_url": "exact", "illustration": art}],
        }
        cover, place = placements("city", {"themes": [group], "lists": []})
        self.assertEqual((cover.url, place.url), ("fallback", "exact"))

    def test_replay(self) -> None:
        """An unapproved host stays offline on the second pass."""
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            url = "https://example.invalid/test"
            self.assertEqual(download(url, set(), folder).status, "blocked")
            first = collect(folder, set(), [url])
            self.assertEqual(first, collect(folder, set(), [url]))

    def test_duplicate_content(self) -> None:
        """Bytes shared across different venue IDs need review even under different URLs."""
        output = BytesIO()
        Image.new("RGB", (8, 8)).save(output, format="PNG")
        asset = fingerprint(output.getvalue())
        group = {
            "slug": "t",
            "venues": [{"place_id": key, "image_url": key} for key in ("a", "b")],
        }
        cards = placements("city", {"themes": [group], "lists": []})
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            report(
                folder=folder, cards=cards, assets={"a": asset, "b": asset}, rules={}
            )
            with (folder / "audit.csv").open(encoding="utf-8-sig") as f:
                self.assertEqual(
                    [r["multiple_branches"] for r in csv.DictReader(f)], ["True"] * 3
                )
