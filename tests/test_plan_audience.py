"""Enforce current evidence and all-ages access for Plans Near You."""

import hashlib
import io
import json
import tempfile
import unittest
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path

from PIL import Image

from trending.live_discovery_review import (
    Edition,
    PlanAccessCheck,
    PlanAudienceReview,
    PlanTrendMention,
    StopTiming,
    VenueEvidence,
)
from trending.live_discovery_weekly import assemble_packet
from trending.plan_audience import plan_audience_expiry, plan_audience_hold

TODAY = date(2026, 12, 26)
SOURCE = "https://example.org/branch"


def reviewed_plan() -> Edition:
    venues = [VenueEvidence(str(i), "hanoi", SOURCE, SOURCE, SOURCE, "https://creativecommons.org/licenses/by/4.0/", SOURCE, "a" * 64) for i in range(4)]
    access = tuple(PlanAccessCheck(venue.place_id, SOURCE, TODAY.isoformat(), True) for venue in venues)
    mentions = (
        PlanTrendMention("0", "https://example.org/independent/1", "publisher-a", "2026-12-08"),
        PlanTrendMention("1", "https://example.org/independent/2", "publisher-b", "2026-12-12"),
    )
    return Edition("plan", "photo-walk", "hanoi", venues,
                   audience=PlanAudienceReview("editor", "Photo booth and creative workshops", access, mentions))


class PlanAudienceTests(unittest.TestCase):
    def test_historical_plan_stays_in_the_hold_report(self) -> None:
        legacy = replace(reviewed_plan(), audience=None)
        packet = assemble_packet(
            inputs=[], plans=json.dumps([asdict(legacy)]).encode(), as_of=TODAY, photo_directory=Path("."),
        )
        self.assertIsNone(packet.candidate)
        self.assertEqual(packet.report["plan_evidence_dates"], [])
        self.assertEqual(packet.report["plan_holds"], [
            {"city": "hanoi", "plan": "photo-walk", "reason": "gen_z_editorial_review_required"},
        ])

    def test_eligible_plan_enters_weekly_candidate_with_its_evidence(self) -> None:
        plan = reviewed_plan()
        photos = {}
        venues = []
        for index, venue in enumerate(plan.venues):
            with io.BytesIO() as buffer:
                Image.new("RGB", (2, 2), (index, 0, 0)).save(buffer, format="PNG")
                photo = buffer.getvalue()
            digest = hashlib.sha256(photo).hexdigest()
            photos[digest] = photo
            venues.append(replace(venue, photo_sha256=digest))
        timings = (StopTiming("09:00", 30, 0),) + tuple(
            StopTiming(f"{hour}:00", 30, 15, SOURCE) for hour in range(10, 13)
        )
        plan = replace(plan, venues=venues, title="Photo walk", route_source=SOURCE, timings=timings)
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            for digest, photo in photos.items():
                (directory / digest).write_bytes(photo)
            packet = assemble_packet(
                inputs=[], plans=json.dumps([asdict(plan)]).encode(), as_of=TODAY, photo_directory=directory,
            )
        assert packet.candidate is not None
        self.assertEqual(packet.report["plan_holds"], [])
        self.assertEqual(packet.report["plan_evidence_dates"], [
            {"city": "hanoi", "plan": "photo-walk", "valid_through": "2027-01-25"},
        ])
        self.assertEqual(json.loads(packet.candidate)[0]["audience"]["hook"], "Photo booth and creative workshops")

    def test_confirmed_wrong_photo_holds_an_otherwise_eligible_plan(self) -> None:
        plan = reviewed_plan()
        first = plan.venues[0]
        evidence = json.dumps([{
            "place_id": first.place_id,
            "photo_sha256": first.photo_sha256,
            "reason": "Photo depicts a dish without venue provenance.",
            "source": "https://example.org/original-photo",
        }]).encode()
        packet = assemble_packet(
            inputs=[], plans=json.dumps([asdict(plan)]).encode(), as_of=TODAY,
            photo_directory=Path("."), photo_hold_payload=evidence,
        )
        self.assertIsNone(packet.candidate)
        self.assertEqual(packet.report["photo_hold_input_sha256"], hashlib.sha256(evidence).hexdigest())
        self.assertEqual(packet.report["plan_holds"], [{
            "city": "hanoi", "plan": "photo-walk", "reason": "reviewed_photo_hold",
            "rejected_photos": json.loads(evidence),
        }])

    def test_positive_all_ages_access_is_required_for_every_stop(self) -> None:
        plan = reviewed_plan()
        review = plan.audience
        assert review is not None
        self.assertIsNone(plan_audience_hold(plan, as_of=TODAY))
        restricted = replace(review, access=(replace(review.access[0], all_ages=False), *review.access[1:]))
        self.assertEqual(plan_audience_hold(replace(plan, audience=restricted), as_of=TODAY),
                         "current_all_ages_access_required_at_every_stop")
        stale = replace(review, access=(replace(review.access[0], checked_on="2026-11-01"), *review.access[1:]))
        self.assertEqual(plan_audience_hold(replace(plan, audience=stale), as_of=TODAY),
                         "current_all_ages_access_required_at_every_stop")

    def test_expiry_follows_last_supported_day(self) -> None:
        plan = reviewed_plan()
        review = plan.audience
        assert review is not None
        access = (replace(review.access[0], checked_on="2026-12-15"), *review.access[1:])
        self.assertEqual(
            plan_audience_expiry(replace(plan, audience=replace(review, access=access)), as_of=TODAY),
            date(2027, 1, 14),
        )
        short_lived_mentions = (
            replace(review.mentions[0], published_on="2026-11-03"),
            replace(review.mentions[1], published_on="2026-11-04"),
        )
        self.assertEqual(
            plan_audience_expiry(replace(plan, audience=replace(review, mentions=short_lived_mentions)), as_of=TODAY),
            date(2027, 1, 2),
        )

    def test_mentions_must_be_fresh_independent_and_cover_two_stops(self) -> None:
        plan = reviewed_plan()
        review = plan.audience
        assert review is not None
        first, second = review.mentions
        for held in (
            replace(second, place_id=first.place_id),
            replace(second, publisher_id=first.publisher_id),
            replace(second, source=first.source + "?utm_source=copy"),
            replace(second, published_on="2026-10-10"),
        ):
            with self.subTest(held=held):
                candidate = replace(plan, audience=replace(review, mentions=(first, held)))
                self.assertEqual(plan_audience_hold(candidate, as_of=TODAY),
                                 "two_recent_independent_stop_mentions_required")
