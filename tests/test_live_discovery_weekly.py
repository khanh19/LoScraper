"""Check weekly candidate assembly and evidence held out of the packet."""

import hashlib
import io
import json
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from PIL import Image

from trending.live_discovery_photo_audit import verify_live_photo_receipt
from trending.live_discovery_photo_holds import (
    check_photo_holds,
    read_photo_holds,
    venue_photo_hold,
)
from trending.live_discovery_rank import (
    PHOTO_FIELDS,
    read_candidates,
    reviewed_branch_photos,
)
from trending.live_discovery_review import read_editions
from trending.live_discovery_weekly import (
    ApprovedBatch,
    ThemeInput,
    assemble_packet,
    candidate_live_review,
    retention_review,
)

REVIEW_DATE = date(2026, 12, 26)
EVIDENCE_URL = "https://example.org/venue"
BRANCH_HOLD = {
    "place_id": "venue-0",
    "photo_sha256": None,
    "reason": "Permanently closed at this address",
    "source": EVIDENCE_URL,
}


class LiveDiscoveryWeeklyTests(unittest.TestCase):
    def test_partial_theme_is_reported_with_its_source_digest_and_no_candidate(self) -> None:
        photo = make_photo(0)
        digest = hashlib.sha256(photo).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            photo_directory = Path(directory)
            (photo_directory / digest).write_bytes(photo)
            source = theme_payload(1, digest=digest)
            packet = assemble_packet(
                inputs=[ThemeInput("hanoi", "restaurants-1", source)], plans=None,
                as_of=REVIEW_DATE, photo_directory=photo_directory,
            )
        self.assertIsNone(packet.candidate)
        self.assertEqual(packet.report["status"], "no_candidate_editions")
        self.assertEqual(packet.report["theme_rankings"], [{
            "city": "hanoi", "theme": "restaurants-1", "as_of": "2026-12-26", "eligible_count": 1,
            "eligible_venue_ids": ["venue-0"],
            "held_count": 0, "status": "insufficient_verified_venues",
            "input_sha256": hashlib.sha256(source).hexdigest(),
        }])
        progress = packet.report["catalog_progress"]
        assert isinstance(progress, dict)
        self.assertEqual(progress["by_city"], {
            "hanoi": {"catalog_themes": 65, "evidence_submitted": 1, "qualified": 0},
            "hcmc": {"catalog_themes": 65, "evidence_submitted": 0, "qualified": 0},
            "danang": {"catalog_themes": 50, "evidence_submitted": 0, "qualified": 0},
        })
        rows = {(row["city"], row["theme"]): row for row in progress["themes"]}
        hanoi = rows["hanoi", "restaurants-1"]
        hcmc = rows["hcmc", "restaurants-1"]
        self.assertEqual(hanoi["venues_needed"], 9)
        self.assertEqual(hanoi["status"], "insufficient_verified_venues")
        self.assertEqual(hcmc["venues_needed"], 10)
        self.assertEqual(hcmc["status"], "no_evidence_submitted")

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
            empty_cache = assemble_packet(
                inputs=[ThemeInput("hanoi", "restaurants-1", source)], plans=None,
                as_of=REVIEW_DATE, photo_directory=photo_directory,
            )
            self.assertIsNone(empty_cache.candidate)
            rankings = empty_cache.report["theme_rankings"]
            assert isinstance(rankings, list)
            self.assertEqual(rankings[0]["eligible_count"], 0)
            self.assertEqual(rankings[0]["held_count"], 10)
            self.assertEqual(len(rankings[0]["photo_cache_holds"]), 10)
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
        progress = packet.report["catalog_progress"]
        assert isinstance(progress, dict)
        self.assertEqual(progress["by_city"]["hanoi"]["qualified"], 1)
        row = next(
            item for item in progress["themes"]
            if (item["city"], item["theme"]) == ("hanoi", "restaurants-1")
        )
        self.assertEqual(row["venues_needed"], 0)
        self.assertEqual(row["status"], "awaiting_review")

    def test_missing_and_corrupt_candidates_do_not_hide_verified_alternates(self) -> None:
        labels = ("venue-0", "venue-1")
        photos = [make_photo(index) for index in range(12)]
        rows = json.loads(theme_payload(12, digest="a" * 64))
        with tempfile.TemporaryDirectory() as directory:
            photo_directory = Path(directory)
            for row, photo in zip(rows, photos, strict=True):
                venue = row["venue"]
                if venue["place_id"] == labels[1]:
                    photo = b"valid digest but unsupported photo"
                digest = hashlib.sha256(photo).hexdigest()
                venue["photo_sha256"] = digest
                if venue["place_id"] != labels[0]:
                    (photo_directory / digest).write_bytes(photo)
            packet = assemble_packet(
                inputs=[ThemeInput("hanoi", "restaurants-1", json.dumps(rows).encode())],
                plans=None, as_of=REVIEW_DATE, photo_directory=photo_directory,
            )
        assert packet.candidate is not None
        editions = json.loads(packet.candidate)
        self.assertEqual({row["place_id"] for row in editions[0]["venues"]},
                         {f"venue-{i}" for i in range(2, 12)})
        rankings = packet.report["theme_rankings"]
        assert isinstance(rankings, list)
        self.assertEqual(
            {hold["place_id"] for hold in rankings[0]["photo_cache_holds"]}, set(labels),
        )

    def test_rejected_photo_blocks_only_the_matching_branch_and_bytes(self) -> None:
        original = make_photo(0)
        digest = hashlib.sha256(original).hexdigest()
        rows = theme_payload(2, digest=digest)
        evidence = json.dumps([{
            "place_id": "venue-0", "photo_sha256": digest,
            "reason": "Unrelated venue", "source": EVIDENCE_URL,
        }]).encode()
        with tempfile.TemporaryDirectory() as directory:
            photo_directory = Path(directory)
            (photo_directory / digest).write_bytes(original)
            packet = assemble_packet(
                inputs=[ThemeInput("hanoi", "restaurants-1", rows)], plans=None,
                as_of=REVIEW_DATE, photo_directory=photo_directory, photo_hold_payload=evidence,
            )
            new_photo = make_photo(1)
            new_digest = hashlib.sha256(new_photo).hexdigest()
            (photo_directory / new_digest).write_bytes(new_photo)
            replacement = json.loads(rows)
            replacement[-1]["venue"]["photo_sha256"] = new_digest
            released = assemble_packet(
                inputs=[ThemeInput("hanoi", "restaurants-1", json.dumps(replacement).encode())],
                plans=None, as_of=REVIEW_DATE, photo_directory=photo_directory, photo_hold_payload=evidence,
            )
        rankings = packet.report["theme_rankings"]
        assert isinstance(rankings, list)
        self.assertEqual(rankings[0]["eligible_count"], 1)
        self.assertEqual(rankings[0]["reviewed_photo_holds"], json.loads(evidence))

        rankings = released.report["theme_rankings"]
        assert isinstance(rankings, list)
        self.assertEqual(rankings[0]["eligible_count"], 2)
        self.assertNotIn("reviewed_photo_holds", rankings[0])

    def test_photo_with_wrong_original_does_not_displace_verified_venues(self) -> None:
        rows = json.loads(theme_payload(11, digest="a" * 64))
        invalid = next(row["venue"] for row in rows if row["venue"]["place_id"] == "venue-0")
        invalid["photo_source"] = "https://www.youtube.com/watch?v=Other123_45"
        invalid["photo_url"] = "https://i.ytimg.com/vi/Exact123_45/hq1.jpg"
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            for index, row in enumerate(rows):
                image = make_photo(index)
                digest = hashlib.sha256(image).hexdigest()
                row["venue"]["photo_sha256"] = digest
                (cache / digest).write_bytes(image)
            packet = assemble_packet(
                inputs=[ThemeInput("hanoi", "restaurants-1", json.dumps(rows).encode())],
                plans=None, as_of=REVIEW_DATE, photo_directory=cache,
            )
        assert packet.candidate is not None
        venues = json.loads(packet.candidate)[0]["venues"]
        self.assertEqual({row["place_id"] for row in venues}, {f"venue-{i}" for i in range(1, 11)})
        rankings = packet.report["theme_rankings"]
        assert isinstance(rankings, list)
        self.assertEqual(rankings[0]["held_count"], 1)
        self.assertEqual(rankings[0]["photo_cache_holds"], [{
            "place_id": "venue-0",
            "photo_sha256": invalid["photo_sha256"],
            "reason": "venue-0 photo URL does not match its source file.",
        }])

    def test_closed_branch_stays_held_even_when_its_photo_is_replaced(self) -> None:
        hold_payload = json.dumps([BRANCH_HOLD]).encode()
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            for index in (1, 2):
                with self.subTest(photo=index):
                    photo = make_photo(index)
                    digest = hashlib.sha256(photo).hexdigest()
                    (cache / digest).write_bytes(photo)
                    packet = assemble_packet(
                        inputs=[ThemeInput("hanoi", "restaurants-1", theme_payload(2, digest=digest))],
                        plans=None, as_of=REVIEW_DATE, photo_directory=cache, photo_hold_payload=hold_payload,
                    )
                    rankings = packet.report["theme_rankings"]
                    assert isinstance(rankings, list)
                    self.assertEqual(rankings[0]["eligible_count"], 1)
                    self.assertEqual(rankings[0]["reviewed_photo_holds"], [BRANCH_HOLD])

    def test_branch_hold_rejects_an_already_reviewed_batch(self) -> None:
        rows = json.loads(theme_payload(1, digest="a" * 64))
        draft = {"kind": "plan", "key": "plan-walk", "city": "hanoi", "venues": [rows[0]["venue"]]}
        payload = json.dumps([draft]).encode()
        holds = read_photo_holds(json.dumps([BRANCH_HOLD]).encode())
        with self.assertRaisesRegex(ValueError, "contains a held venue branch: venue-0"):
            check_photo_holds(read_editions(payload), holds)

    def test_delivery_failure_holds_only_the_unavailable_display_url(self) -> None:
        source = theme_payload(1, digest="a" * 64)
        original, = read_candidates(source)
        rows = json.loads(source)
        rows[0]["venue"]["photo_url"] = "https://example.org/mirror"
        mirror, = read_candidates(json.dumps(rows).encode())
        hold = dict(BRANCH_HOLD, photo_sha256=original.venue.photo_sha256)
        delivery_hold = dict(hold, delivery_url=original.venue.photo_url)
        holds = read_photo_holds(json.dumps([delivery_hold]).encode())
        self.assertIsNotNone(venue_photo_hold(original.venue, holds))
        self.assertIsNone(venue_photo_hold(mirror.venue, holds))
        digest_holds = read_photo_holds(json.dumps([hold, delivery_hold]).encode())
        self.assertIsNotNone(venue_photo_hold(mirror.venue, digest_holds))

    def test_theme_cannot_bypass_ranking_through_plan_input(self) -> None:
        payload = json.dumps([{"kind": "theme", "city": "hanoi", "key": "restaurants-1", "venues": []}])
        with self.assertRaisesRegex(ValueError, "only contain Plans"):
            assemble_packet(inputs=[], plans=payload.encode(), as_of=REVIEW_DATE, photo_directory=Path("."))

    def test_reusing_exact_photo_still_requires_theme_evidence_and_cached_bytes(self) -> None:
        image = make_photo(3)
        digest = hashlib.sha256(image).hexdigest()
        reference, row = photo_reference(digest)
        row["operating_source"] = "https://example.org/current-operating-evidence"
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            draft = {"venue": row, "reviewed_on": REVIEW_DATE.isoformat(), "theme_evidence_url": EVIDENCE_URL,
                     "independent": True, "mentions": []}
            def assemble() -> object:
                packet = assemble_packet(
                    inputs=[ThemeInput("hanoi", "restaurants-1", json.dumps([draft]).encode())],
                    plans=None, as_of=REVIEW_DATE, photo_directory=cache, reuse_photo_payload=reference,
                )
                self.assertEqual(packet.report["photo_reference_input_sha256"], hashlib.sha256(reference).hexdigest())
                rankings = packet.report["theme_rankings"]
                assert isinstance(rankings, list)
                return rankings[0]
            missing_photo = assemble()
            assert isinstance(missing_photo, dict)
            self.assertEqual(len(missing_photo["photo_cache_holds"]), 1)
            (cache / digest).write_bytes(image)
            missing_mention = assemble()
            assert isinstance(missing_mention, dict)
            self.assertEqual(missing_mention["eligible_count"], 0)
            draft["mentions"] = [{"url": EVIDENCE_URL, "publisher_id": "test", "published_on": REVIEW_DATE.isoformat()}]
            verified = assemble()
            assert isinstance(verified, dict)
            self.assertEqual(verified["eligible_count"], 1)
        candidates = read_candidates(json.dumps([draft]).encode(), photos=reviewed_branch_photos(reference))
        self.assertEqual(candidates[0].venue.operating_source, row["operating_source"])

    def test_photo_reuse_rejects_cross_city_and_partial_manual_fields(self) -> None:
        reference, row = photo_reference("a" * 64)
        photos = reviewed_branch_photos(reference)
        payload = json.loads(theme_payload(1, digest="a" * 64))
        payload[0]["venue"] = dict(row, city="hcmc")
        with self.assertRaisesRegex(ValueError, "exact city and branch"):
            read_candidates(json.dumps(payload).encode(), photos=photos)
        payload[0]["venue"] = dict(row, photo_url=EVIDENCE_URL)
        with self.assertRaisesRegex(ValueError, "either a reviewed photo reference or explicit photo fields"):
            read_candidates(json.dumps(payload).encode(), photos=photos)

    def test_photo_reuse_rejects_conflicting_prior_photos(self) -> None:
        reference, _ = photo_reference("a" * 64)
        editions = json.loads(reference)
        other = json.loads(reference)[0]
        other["venues"][0]["photo_sha256"] = "b" * 64
        with self.assertRaisesRegex(ValueError, "conflicting reviewed photos"):
            reviewed_branch_photos(json.dumps(editions + [other]).encode())

    def test_retention_requires_current_independent_evidence_and_live_photo_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            source = make_ranked_theme_files(cache)
            reviewed = assemble_packet(
                inputs=[ThemeInput("hanoi", "restaurants-1", source)],
                plans=None, as_of=REVIEW_DATE, photo_directory=cache,
            )
            assert reviewed.candidate is not None
            prior = read_editions(reviewed.candidate)[0]
            digest = hashlib.sha256(reviewed.candidate).hexdigest()
            now = datetime.combine(REVIEW_DATE, datetime.min.time(), tzinfo=UTC)
            photo_receipt = json.dumps({
                "batch_sha256": digest, "checked_at": now.isoformat(),
                "checked": 10, "verified": 10,
                "photos": [{"place_id": venue.place_id, "url": venue.photo_url,
                            "sha256": venue.photo_sha256, "status": "verified"} for venue in prior.venues],
            }).encode()
            missing = assemble_packet(inputs=[], plans=None, as_of=REVIEW_DATE, photo_directory=cache)
            approved = ApprovedBatch(reviewed.candidate, digest, photo_receipt)
            for day, receipt_time, status in (
                (REVIEW_DATE, now, "eligible_to_retain_for_review"),
                (REVIEW_DATE, now + timedelta(days=2), "live_recheck_required"),
                (REVIEW_DATE + timedelta(days=60), now + timedelta(days=60), "withdrawal_review_required"),
            ):
                with self.subTest(status=status):
                    disposition = retention_review(
                        approved, ranked=missing, as_of=day, holds={}, photo_directory=cache, now=receipt_time,
                    )
                    self.assertEqual([row["status"] for row in disposition], [status])

    def test_prior_photo_failure_requires_a_recheck_only_for_the_affected_list(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            first = make_ranked_theme_files(cache)
            second = json.loads(first)
            replacement = make_photo(10)
            replacement_digest = hashlib.sha256(replacement).hexdigest()
            (cache / replacement_digest).write_bytes(replacement)
            second[-1]["venue"].update(
                place_id="venue-10", photo_url="https://example.org/10.png", photo_sha256=replacement_digest,
            )
            prior = assemble_packet(
                inputs=[
                    ThemeInput("hanoi", "restaurants-1", first),
                    ThemeInput("hanoi", "restaurants-2", json.dumps(second).encode()),
                ],
                plans=None, as_of=REVIEW_DATE, photo_directory=cache,
            )
            assert prior.candidate is not None
            digest = hashlib.sha256(prior.candidate).hexdigest()
            now = datetime.combine(REVIEW_DATE, datetime.min.time(), tzinfo=UTC)
            editions = read_editions(prior.candidate)
            assets = {venue.place_id: venue for item in editions for venue in item.venues}
            photos = [
                {"place_id": venue.place_id, "url": venue.photo_url, "sha256": venue.photo_sha256,
                 "status": "held" if venue.place_id == "venue-10" else "verified",
                 "reason": "photo_http_403" if venue.place_id == "venue-10" else None}
                for venue in assets.values()
            ]
            raw = {"batch_sha256": digest, "checked_at": now.isoformat(), "checked": 11, "verified": 10, "photos": photos}
            receipt = json.dumps(raw).encode()
            empty = assemble_packet(inputs=[], plans=None, as_of=REVIEW_DATE, photo_directory=cache)
            incomplete = json.dumps({**raw, "photos": photos[:-1]}).encode()
            for payload, first_status in (
                (receipt, "eligible_to_retain_for_review"), (incomplete, "live_recheck_required"),
            ):
                dispositions = retention_review(
                    ApprovedBatch(prior.candidate, digest, payload),
                    ranked=empty, as_of=REVIEW_DATE, holds={}, photo_directory=cache, now=now,
                )
                self.assertEqual(
                    [(row["theme"], row["status"]) for row in dispositions],
                    [("restaurants-1", first_status), ("restaurants-2", "live_recheck_required")],
                )
            with self.assertRaisesRegex(ValueError, "unverified image"):
                verify_live_photo_receipt(receipt, editions=editions, expected_digest=digest, now=now)

    def test_failed_candidate_photo_preserves_the_previous_list_for_review(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            ranked = assemble_packet(
                inputs=[ThemeInput("hanoi", "restaurants-1", make_ranked_theme_files(cache))],
                plans=None, as_of=REVIEW_DATE, photo_directory=cache,
            )
            assert ranked.candidate is not None
            digest = hashlib.sha256(ranked.candidate).hexdigest()
            now = datetime.combine(REVIEW_DATE, datetime.min.time(), tzinfo=UTC)
            edition, = read_editions(ranked.candidate)
            rows = [
                {"place_id": venue.place_id, "sha256": venue.photo_sha256, "url": venue.photo_url, "status": "verified"}
                for venue in edition.venues
            ]
            receipt = {"batch_sha256": digest, "checked_at": now.isoformat(), "checked": 10, "verified": 10, "photos": rows}
            approved = ApprovedBatch(ranked.candidate, digest, json.dumps(receipt).encode())
            rows[0].update(status="held", reason="photo_http_403")
            held = json.dumps({**receipt, "verified": 9}).encode()

            [live_result] = candidate_live_review(ranked.candidate, held, now=now)
            self.assertEqual(live_result["photo_rechecks"], [rows[0]["place_id"]])
            self.assertEqual(live_result["status"], "live_recheck_required")
            [retention] = retention_review(
                approved, ranked=ranked, as_of=REVIEW_DATE, holds={}, photo_directory=cache,
                now=now, candidate_live_receipt=held,
            )
            self.assertEqual(retention["status"], "eligible_to_retain_for_review")
            self.assertEqual(retention_review(
                approved, ranked=ranked, as_of=REVIEW_DATE, holds={}, photo_directory=cache,
                now=now, candidate_live_receipt=approved.live_photo_receipt,
            ), [])


def make_ranked_theme_files(cache: Path) -> bytes:
    """Write distinct reviewed photos and matching candidate rows for a full list."""
    rows = json.loads(theme_payload(10, digest="a" * 64))
    for index, row in enumerate(rows):
        photo = make_photo(index)
        digest = hashlib.sha256(photo).hexdigest()
        row["venue"]["photo_sha256"] = digest
        (cache / digest).write_bytes(photo)
    return json.dumps(rows).encode()


def photo_reference(digest: str) -> tuple[bytes, dict[str, object]]:
    """Return a prior venue photo and a new theme row that refers to it."""
    venue = json.loads(theme_payload(1, digest=digest))[0]["venue"]
    prior = json.dumps([{"kind": "theme", "key": "restaurants-2", "city": "hanoi", "venues": [venue]}])
    row = {name: value for name, value in venue.items() if name not in PHOTO_FIELDS}
    row["reuse_reviewed_photo"] = True
    return prior.encode(), row


def theme_payload(count: int, *, digest: str) -> bytes:
    """Make independent, equally ranked evidence so the stable branch ID wins."""
    return json.dumps([
        {
            "venue": {
                "place_id": f"venue-{i}", "city": "hanoi", "branch_source": EVIDENCE_URL,
                "operating_source": EVIDENCE_URL, "photo_source": EVIDENCE_URL,
                "photo_license": "https://creativecommons.org/licenses/by/4.0/", "photo_url": EVIDENCE_URL, "photo_sha256": digest,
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
