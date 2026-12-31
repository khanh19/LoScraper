"""Prevent incomplete Discover editions from passing structural batch preflight."""

import hashlib
import io
import json
import tempfile
import unittest
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path

from PIL import Image

from trending.live_discovery_rehearse import check_plan_coordinates
from trending.live_discovery_review import (
    Edition,
    Mention,
    MenuPrice,
    ThemeRanking,
    ThemeVenueCheck,
    VenueEvidence,
    photo_matches_source,
    public_https,
    review_batch,
)


class LiveDiscoveryReviewTests(unittest.TestCase):
    def test_theme_requires_exactly_ten_distinct_venues(self) -> None:
        edition = self.theme()
        edition.venues.pop()
        with self.assertRaisesRegex(ValueError, "exactly ten"):
            review_batch(json.dumps([asdict(edition)]).encode())
        edition.venues.append(edition.venues[0])
        with self.assertRaisesRegex(ValueError, "more than once"):
            review_batch(json.dumps([asdict(edition)]).encode())

    def test_plan_requires_route_evidence_and_counts_toward_launch(self) -> None:
        edition = Edition("plan", "walk", "hanoi", self.theme().venues[:4])
        with self.assertRaisesRegex(ValueError, "source evidence"):
            review_batch(json.dumps([asdict(edition)]).encode())
        row = asdict(edition)
        row["route_source"] = "https://example.org/route"
        row["timings"] = [
            {"arrival": f"{hour}:00", "visit_minutes": 30, "travel_minutes": 15 if i else 0,
             "travel_source": "https://example.org/leg" if i else None}
            for i, hour in enumerate(range(10, 14))
        ]
        report = review_batch(json.dumps([row]).encode())
        self.assertEqual(report["plans_by_city"], {"hanoi": 1, "hcmc": 0, "danang": 0})
        self.assertFalse(report["plan_launch_target_met"])
        row["route_link"] = "https://example.org/walking-map"
        review_batch(json.dumps([row]).encode())
        row["route_link"] = "http://localhost/map"
        with self.assertRaisesRegex(ValueError, "public HTTPS Plan route link"):
            review_batch(json.dumps([row]).encode())
        row["route_link"] = None
        row["timings"][2]["arrival"] = "11:40"
        with self.assertRaisesRegex(ValueError, "enough time"):
            review_batch(json.dumps([row]).encode())

    def test_placeholder_and_duplicate_plan_coordinates_are_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "missing valid Plan coordinates"):
            check_plan_coordinates([("first", "First", 0, 0)])
        with self.assertRaisesRegex(ValueError, "shares the previous"):
            check_plan_coordinates([("first", "First", 16.05, 108.2), ("second", "Second", 16.05, 108.2)])

    def test_valid_theme_report_still_requires_human_review(self) -> None:
        report = review_batch(json.dumps([asdict(self.theme())]).encode())
        self.assertEqual(report["status"], "requires_human_evidence_review")
        self.assertEqual(report["editions"], 1)

    def test_photo_requires_commercial_reuse_and_a_commons_record_for_public_domain(self) -> None:
        edition = self.theme()
        venue = edition.venues[0]
        mark = "https://creativecommons.org/publicdomain/mark/1.0/"
        for denied in (
            "https://example.org/all-rights-reserved",
            "https://creativecommons.org/licenses/by-nc/4.0/",
            "https://creativecommons.org/licenses/by-nd/4.0/",
            mark,
        ):
            with self.subTest(license=denied), self.assertRaisesRegex(
                ValueError, "commercial reuse license"
            ):
                edition.venues[0] = replace(venue, photo_license=denied)
                review_batch(json.dumps([asdict(edition)]).encode())

        edition.venues[0] = replace(
            venue,
            photo_license=mark,
            photo_source="https://commons.wikimedia.org/wiki/File:Venue.jpg",
            photo_url="https://upload.wikimedia.org/wikipedia/commons/3/31/Venue.jpg",
        )
        self.assertEqual(review_batch(json.dumps([asdict(edition)]).encode())["editions"], 1)

    def test_commons_license_source_must_identify_the_displayed_photo(self) -> None:
        edition = self.theme()
        venue = replace(
            edition.venues[0],
            photo_source="https://commons.wikimedia.org/wiki/File:V%C3%A9rified%20venue.jpg",
            photo_url=(
                "https://thumb.wikimedia.org/wikipedia/commons/thumb/1/12/"
                "V%C3%A9rified_venue.jpg/960px-V%C3%A9rified_venue.jpg"
            ),
        )
        edition.venues[0] = venue
        self.assertEqual(
            review_batch(json.dumps([asdict(edition)]).encode())["editions"], 1
        )

        edition.venues[0] = replace(
            venue,
            photo_source="https://commons.wikimedia.org/wiki/File:Other_venue.jpg",
        )
        with self.assertRaisesRegex(
            ValueError, "photo URL does not match its source file"
        ):
            review_batch(json.dumps([asdict(edition)]).encode())

    def test_flickr_source_must_identify_the_displayed_photo_or_its_commons_import(
        self,
    ) -> None:
        venue = replace(
            self.theme().venues[0],
            photo_url="https://live.staticflickr.com/7372/12502775644_abcdef_b.jpg",
        )
        for source, matches in (
            ("https://www.flickr.com/photos/example/12502775644/", True),
            ("https://commons.wikimedia.org/wiki/File:Venue_(12502775644).jpg", True),
            ("https://www.flickr.com/photos/example/12502775645/", False),
            ("https://commons.wikimedia.org/wiki/File:Venue_(12502775645).jpg", False),
            ("https://example.org/unrelated-license", False),
        ):
            with self.subTest(source=source):
                self.assertEqual(
                    photo_matches_source(replace(venue, photo_source=source)), matches
                )

    def test_youtube_still_preserves_the_reviewed_original_video(self) -> None:
        edition = self.theme()
        venue = replace(
            edition.venues[0],
            photo_url="https://i.ytimg.com/vi/Exact123_45/hq1.jpg",
        )
        for source in (
            "https://www.youtube.com/watch?v=Exact123_45&t=60s",
            "https://www.youtube.com/shorts/Exact123_45",
            "https://youtu.be/Exact123_45?si=share",
        ):
            with self.subTest(source=source):
                edition.venues[0] = replace(venue, photo_source=source)
                self.assertEqual(review_batch(json.dumps([asdict(edition)]).encode())["editions"], 1)

        for source in (
            "https://www.youtube.com/watch?v=Other123_45",
            "https://www.youtube.com/watch?v=Exact123_45&v=Other123_45",
            "https://www.youtube.com.example.org/watch?v=Exact123_45",
        ):
            with self.subTest(source=source):
                edition.venues[0] = replace(venue, photo_source=source)
                with self.assertRaisesRegex(ValueError, "photo URL does not match its source file"):
                    review_batch(json.dumps([asdict(edition)]).encode())

        edition.venues[0] = replace(
            venue,
            photo_source="https://www.youtube.com/watch?v=Exact123_45",
            photo_url="https://example.org/unrelated.jpg",
        )
        with self.assertRaisesRegex(ValueError, "photo URL does not match its source file"):
            review_batch(json.dumps([asdict(edition)]).encode())

    def test_ranked_batch_rejects_missing_mismatched_or_stale_evidence(self) -> None:
        today = date(2026, 12, 26)
        theme = self.theme()
        with self.assertRaisesRegex(ValueError, "rank evidence for every exact venue"):
            review_batch(json.dumps([asdict(theme)]).encode(), as_of=today, require_theme_ranking=True)

        venues = [replace(venue, photo_sha256=f"{index:064x}") for index, venue in enumerate(theme.venues)]
        url = "https://example.org/report"
        check = ThemeVenueCheck("2026-12-25", url, True, (Mention(url, "publisher", "2026-12-21"),))
        ranking = ThemeRanking(today.isoformat(), {venue.place_id: check for venue in venues})
        edition = replace(theme, venues=venues, theme_ranking=ranking)
        payload = json.dumps([asdict(edition)]).encode()
        self.assertEqual(review_batch(payload, as_of=today, require_theme_ranking=True)["editions"], 1)
        with self.assertRaisesRegex(ValueError, "stale or missing source evidence"):
            review_batch(payload, as_of=date(2027, 1, 25), require_theme_ranking=True)

        reordered = replace(edition, venues=list(reversed(venues)))
        with self.assertRaisesRegex(ValueError, "order does not match"):
            review_batch(json.dumps([asdict(reordered)]).encode(), as_of=today, require_theme_ranking=True)
        reused = replace(edition, venues=[replace(venues[0], photo_sha256=venues[1].photo_sha256), *venues[1:]])
        with self.assertRaisesRegex(ValueError, "same photo bytes"):
            review_batch(json.dumps([asdict(reused)]).encode(), as_of=today, require_theme_ranking=True)

    def test_budget_batch_binds_current_prices_to_each_exact_venue(self) -> None:
        edition = replace(self.theme(), key="restaurants-6")
        today = date(2026, 12, 26)
        with self.assertRaisesRegex(ValueError, "prices for every exact venue"):
            review_batch(json.dumps([asdict(edition)]).encode(), as_of=today)

        proof = MenuPrice("Bánh mì patê", 30_000, "https://example.org/menu", "2026-12-26")
        prices = {venue.place_id: proof for venue in edition.venues}
        priced = replace(edition, menu_prices=prices)
        payload = json.dumps([asdict(priced)]).encode()
        self.assertEqual(review_batch(payload, as_of=today)["editions"], 1)
        with self.assertRaisesRegex(ValueError, "stale"):
            review_batch(payload, as_of=date(2027, 1, 26))

        prices["different-branch"] = prices.pop(edition.venues[0].place_id)
        with self.assertRaisesRegex(ValueError, "prices for every exact venue"):
            review_batch(json.dumps([asdict(priced)]).encode(), as_of=today)

    def test_review_requires_the_exact_photo_bytes_when_a_cache_is_supplied(self) -> None:
        with io.BytesIO() as output:
            Image.new("RGB", (2, 2), "red").save(output, format="PNG")
            image_bytes = output.getvalue()
        digest = hashlib.sha256(image_bytes).hexdigest()
        payload = self.batch_with_photo(digest)
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with self.assertRaisesRegex(ValueError, "missing its reviewed photo file"):
                review_batch(payload, photo_directory=directory)
            (directory / digest).write_bytes(image_bytes + b"unexpected")
            with self.assertRaisesRegex(ValueError, "do not match"):
                review_batch(payload, photo_directory=directory)
            (directory / digest).write_bytes(image_bytes)
            report = review_batch(payload, photo_directory=directory)
        self.assertEqual(report["distinct_photo_files_verified"], 1)
        self.assertEqual(report["status"], "requires_human_evidence_review")

    def test_photo_file_with_correct_digest_must_still_decode(self) -> None:
        content = b"<html>Not an image</html>"
        digest = hashlib.sha256(content).hexdigest()
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / digest).write_bytes(content)
            with self.assertRaisesRegex(ValueError, "could not be decoded"):
                review_batch(self.batch_with_photo(digest), photo_directory=directory)

    def batch_with_photo(self, digest: str) -> bytes:
        edition = self.theme()
        venues = [replace(venue, photo_sha256=digest) for venue in edition.venues]
        return json.dumps([asdict(replace(edition, venues=venues))]).encode()

    def test_public_https_rejects_local_or_credentialed_sources(self) -> None:
        for url in ("https://127.0.0.1/x", "https://test.local./x", "https://a:b@example.org/"):
            with self.subTest(url=url):
                self.assertFalse(public_https(url))

    @staticmethod
    def theme() -> Edition:
        url = "https://example.org/source"
        venues = [VenueEvidence(f"venue-{i}", "hanoi", url, url, url, "https://creativecommons.org/licenses/by/4.0/", url, "a" * 64) for i in range(10)]
        return Edition("theme", "restaurants-1", "hanoi", venues)
