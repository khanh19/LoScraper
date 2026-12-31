"""Assemble an immutable Discover review packet from evidence and draft Plans."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

from trending.live_discovery_photo_audit import read_live_photo_receipt
from trending.live_discovery_photo_holds import (
    PhotoHolds,
    check_photo_holds,
    read_photo_holds,
    venue_photo_hold,
)
from trending.live_discovery_rank import (
    BranchPhotoIndex,
    rank_theme,
    read_candidates,
    reviewed_branch_photos,
)
from trending.live_discovery_review import (
    RANKED_VENUE_COUNT,
    Edition,
    ReviewedPhotoError,
    VenueEvidence,
    check_cached_photo,
    edition_record,
    read_editions,
    review_batch,
)
from trending.live_discovery_sample import CATALOG, CITY_NAMES
from trending.plan_audience import plan_audience_expiry, plan_audience_hold

ThemeStatus = Literal[
    "no_evidence_submitted", "insufficient_verified_venues", "awaiting_review"
]


@dataclass(frozen=True)
class ThemeInput:
    """Identify the exact reviewed candidate bytes for one city and theme."""

    city: str
    theme: str
    payload: bytes


@dataclass(frozen=True)
class ReviewPacket:
    """Keep approval bytes separate from ranking results and holds."""

    candidate: bytes | None
    report: dict[str, object]


@dataclass(frozen=True)
class ApprovedBatch:
    """Identify an earlier approved packet and its current live photo receipt."""

    content: bytes
    sha256: str
    live_photo_receipt: bytes | None


def retention_review(
    approved: ApprovedBatch, *, ranked: ReviewPacket, as_of: date, holds: PhotoHolds,
    photo_directory: Path, now: datetime, candidate_live_receipt: bytes | None = None,
) -> list[dict[str, str]]:
    """Flag retention eligibility without changing the approved list or database."""
    if hashlib.sha256(approved.content).hexdigest() != approved.sha256:
        raise ValueError("The previous approved packet does not match its pinned SHA-256.")
    previous = read_editions(approved.content)
    fresh = {
        (row["city"], row["key"])
        for row in candidate_live_review(ranked.candidate, candidate_live_receipt, now=now)
        if row["kind"] == "theme" and row["status"] == "live_verified"
    }
    current_photos = verified_audit_photos(approved, editions=previous, now=now)
    results = []
    for item in previous:
        if item.kind != "theme" or (item.city, item.key) in fresh:
            continue
        try:
            check_photo_holds([item], holds)
            payload = json.dumps([edition_record(item)]).encode()
            review_batch(payload, as_of=as_of, photo_directory=photo_directory, require_theme_ranking=True)
        except ValueError as error:
            status, reason = "withdrawal_review_required", str(error)
        else:
            live_ok = all(
                (venue.place_id, venue.photo_url, venue.photo_sha256) in current_photos for venue in item.venues
            )
            status, reason = (
                ("eligible_to_retain_for_review", "Prior ranked evidence and live photos remain current.")
                if live_ok else ("live_recheck_required", "A current live photo receipt is missing or failed.")
            )
        results.append({"city": item.city, "theme": item.key, "status": status, "reason": reason})
    return results


def verified_audit_photos(
    approved: ApprovedBatch, *, editions: list[Edition], now: datetime
) -> set[tuple[str, str, str]]:
    """Read only the verified photos from a complete, digest-pinned audit."""
    if approved.live_photo_receipt is None:
        return set()
    try:
        checks = read_live_photo_receipt(
            approved.live_photo_receipt, editions=editions, expected_digest=approved.sha256, now=now,
        )
    except (TypeError, ValueError):
        return set()
    return {(check.place_id, check.url, check.sha256) for check in checks if check.status == "verified"}


def candidate_live_review(
    candidate: bytes | None, receipt: bytes | None, *, now: datetime,
) -> list[dict[str, object]]:
    """Report each candidate edition against the live audit of its exact digest."""
    if candidate is None:
        return []
    editions = read_editions(candidate)
    batch = ApprovedBatch(candidate, hashlib.sha256(candidate).hexdigest(), receipt)
    verified = verified_audit_photos(batch, editions=editions, now=now)
    results: list[dict[str, object]] = []
    for edition in editions:
        held = [
            venue.place_id for venue in edition.venues
            if (venue.place_id, venue.photo_url, venue.photo_sha256) not in verified
        ]
        results.append({
            "city": edition.city, "key": edition.key, "kind": edition.kind,
            "status": "live_recheck_required" if held else "live_verified",
            "photo_rechecks": held,
        })
    return results


@dataclass(frozen=True, kw_only=True)
class ThemeProgress:
    """Show the exact remaining work for one city and theme."""

    city: str
    theme: str
    category: str
    title_vi: str
    eligible_count: int
    held_count: int
    venues_needed: int
    status: ThemeStatus


def _progress_row(
    *,
    city: str,
    theme: str,
    category: str,
    title_vi: str,
    ranking: dict[str, object] | None,
) -> ThemeProgress:
    """Keep unsubmitted themes distinct from reviewed evidence gaps."""
    eligible: object = ranking["eligible_count"] if ranking else 0
    held: object = ranking["held_count"] if ranking else 0
    if type(eligible) is not int or type(held) is not int:
        raise TypeError("Expected candidate counts in the weekly ranking.")
    needed = max(0, RANKED_VENUE_COUNT - eligible)
    status: ThemeStatus = "no_evidence_submitted"
    if ranking is not None:
        status = "insufficient_verified_venues" if needed else "awaiting_review"
    return ThemeProgress(
        city=city,
        theme=theme,
        category=category,
        title_vi=title_vi,
        eligible_count=eligible,
        held_count=held,
        venues_needed=needed,
        status=status,
    )


def _catalog_progress(rankings: list[dict[str, object]]) -> dict[str, object]:
    """Pin the catalog and report every city-theme pair, even for empty batches."""
    payload = CATALOG.read_bytes()
    catalog = json.loads(payload)
    by_identity = {(row["city"], row["theme"]): row for row in rankings}
    rows = [
        _progress_row(
            city=city,
            theme=item["id"],
            category=item["category"],
            title_vi=item["vi"],
            ranking=by_identity.get((city, item["id"])),
        )
        for city in CITY_NAMES
        for item in catalog["themes"]
        if city in item["cities"]
    ]
    return {
        "catalog_sha256": hashlib.sha256(payload).hexdigest(),
        "by_city": {
            city: {
                "catalog_themes": sum(row.city == city for row in rows),
                "evidence_submitted": sum(
                    row.city == city and row.status != "no_evidence_submitted"
                    for row in rows
                ),
                "qualified": sum(
                    row.city == city and row.status == "awaiting_review" for row in rows
                ),
            }
            for city in CITY_NAMES
        },
        "themes": [asdict(row) for row in rows],
    }


def assemble_packet(
    *,
    inputs: list[ThemeInput],
    plans: bytes | None,
    as_of: date,
    photo_directory: Path,
    photo_hold_payload: bytes | None = None,
    reuse_photo_payload: bytes | None = None,
) -> ReviewPacket:
    """Rank all supplied themes, preserve holds and freeze the exact review bytes."""
    if not photo_directory.is_dir():
        raise ValueError("The reviewed photo cache directory is missing.")
    ordered = sorted(inputs, key=lambda item: (item.city, item.theme))
    identities = {(item.city, item.theme) for item in ordered}
    if len(identities) != len(ordered):
        raise ValueError("Supply one evidence file for each city and theme.")
    photo_holds = read_photo_holds(photo_hold_payload) if photo_hold_payload is not None else {}
    photos = reviewed_branch_photos(reuse_photo_payload) if reuse_photo_payload is not None else {}
    rankings = [
        _rank_input(item, as_of=as_of, photo_holds=photo_holds, photo_directory=photo_directory, photos=photos)
        for item in ordered
    ]
    editions = []
    for ranking in rankings:
        edition = ranking.pop("edition")
        if edition is not None:
            editions.append(edition)
    plan_rows, plan_holds, plan_evidence_dates = (
        _review_plans(plans, as_of=as_of, photo_holds=photo_holds, photo_directory=photo_directory)
        if plans is not None else ([], [], [])
    )
    editions.extend(plan_rows)

    week = as_of.isocalendar()
    report: dict[str, object] = {
        "as_of": as_of.isoformat(),
        "week": f"{week.year}-W{week.week:02d}",
        "status": "no_candidate_editions",
        "theme_rankings": rankings,
        "catalog_progress": _catalog_progress(rankings),
        "plan_holds": plan_holds,
        "plan_evidence_dates": plan_evidence_dates,
        "plan_input_sha256": hashlib.sha256(plans).hexdigest() if plans is not None else None,
    }
    if photo_hold_payload is not None:
        report["photo_hold_input_sha256"] = hashlib.sha256(photo_hold_payload).hexdigest()
    if reuse_photo_payload is not None:
        report["photo_reference_input_sha256"] = hashlib.sha256(reuse_photo_payload).hexdigest()
    if not editions:
        return ReviewPacket(None, report)
    return _attach_candidate(editions, report=report, photo_directory=photo_directory, as_of=as_of)


def _rank_input(
    item: ThemeInput, *, as_of: date, photo_holds: PhotoHolds, photo_directory: Path,
    photos: BranchPhotoIndex,
) -> dict[str, object]:
    candidates = []
    rejected = []
    cache_holds = []
    for candidate in read_candidates(item.payload, photos=photos):
        hold = venue_photo_hold(candidate.venue, photo_holds)
        if hold is not None:
            rejected.append(hold.record())
            continue
        cache_hold = _cached_photo_hold(candidate.venue, directory=photo_directory)
        if cache_hold is not None:
            cache_holds.append(cache_hold)
            continue
        candidates.append(candidate)
    ranked = rank_theme(candidates, city=item.city, theme=item.theme, as_of=as_of)
    if rejected:
        ranked["reviewed_photo_holds"] = rejected
    if cache_holds:
        ranked["photo_cache_holds"] = cache_holds
    rank_hold_count = ranked["held_count"]
    assert isinstance(rank_hold_count, int)
    ranked["held_count"] = rank_hold_count + len(rejected) + len(cache_holds)
    ranked["input_sha256"] = hashlib.sha256(item.payload).hexdigest()
    return ranked


def _cached_photo_hold(venue: VenueEvidence, *, directory: Path) -> dict[str, str] | None:
    try:
        check_cached_photo(venue, directory)
    except ReviewedPhotoError as error:
        return {"place_id": venue.place_id, "photo_sha256": venue.photo_sha256, "reason": str(error)}
    return None


def _review_plans(
    payload: bytes, *, as_of: date, photo_holds: PhotoHolds, photo_directory: Path,
) -> tuple[list[object], list[dict[str, object]], list[dict[str, str]]]:
    editions = read_editions(payload)
    if any(edition.kind != "plan" for edition in editions):
        raise ValueError("The Plan input may only contain Plans. Themes must come from ranking evidence.")
    candidates: list[object] = []
    holds: list[dict[str, object]] = []
    evidence_dates: list[dict[str, str]] = []
    for edition in editions:
        rejected = [hold.record() for venue in edition.venues if (hold := venue_photo_hold(venue, photo_holds))]
        if rejected:
            holds.append({
                "city": edition.city, "plan": edition.key,
                "reason": "reviewed_photo_hold", "rejected_photos": rejected,
            })
            continue
        reason = plan_audience_hold(edition, as_of=as_of)
        if reason:
            holds.append({"city": edition.city, "plan": edition.key, "reason": reason})
            continue
        cache_holds = [
            cache_hold for venue in edition.venues
            if (cache_hold := _cached_photo_hold(venue, directory=photo_directory)) is not None
        ]
        if cache_holds:
            holds.append({
                "city": edition.city, "plan": edition.key,
                "reason": "photo_cache_hold", "rejected_photos": cache_holds,
            })
            continue
        expiry = plan_audience_expiry(edition, as_of=as_of)
        assert expiry is not None
        evidence_dates.append({
            "city": edition.city, "plan": edition.key, "valid_through": expiry.isoformat(),
        })
        candidates.append(edition_record(edition))
    evidence_dates.sort(key=lambda row: (row["valid_through"], row["city"], row["plan"]))
    return candidates, holds, evidence_dates


def _attach_candidate(
    editions: list[object],
    *,
    report: dict[str, object],
    photo_directory: Path,
    as_of: date,
) -> ReviewPacket:
    candidate = (json.dumps(editions, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    preflight = review_batch(candidate, photo_directory=photo_directory, as_of=as_of, require_theme_ranking=True)
    missing = preflight["missing_theme_categories_by_city"]
    if not isinstance(missing, dict):
        raise TypeError("Expected theme coverage from batch preflight.")
    report["preflight"] = preflight
    report["status"] = (
        "ready_for_human_review"
        if preflight["plan_launch_target_met"] and not any(missing.values())
        else "coverage_incomplete"
    )
    return ReviewPacket(candidate, report)


def main() -> None:
    """Write a private weekly candidate and review report without contacting the database."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--theme", nargs=3, action="append", metavar=("CITY", "THEME", "FILE"), default=[])
    parser.add_argument("--plans", type=Path)
    parser.add_argument("--photo-holds", type=Path)
    parser.add_argument(
        "--reuse-photos-from", type=Path,
        help="Resolve explicit same-branch photo references using this prior reviewed packet.",
    )
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--photo-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--previous-approved", type=Path)
    parser.add_argument("--previous-approved-sha256")
    parser.add_argument("--previous-approved-live-photos", type=Path)
    parser.add_argument("--candidate-live-photos", type=Path)
    args = parser.parse_args()
    if bool(args.previous_approved) != bool(args.previous_approved_sha256) or (
        args.previous_approved_live_photos and not args.previous_approved
    ):
        parser.error("Provide the previous approved packet and its pinned SHA-256 together.")
    try:
        packet = assemble_packet(
            inputs=[ThemeInput(city, theme, Path(path).read_bytes()) for city, theme, path in args.theme],
            plans=args.plans.read_bytes() if args.plans else None,
            as_of=args.as_of,
            photo_directory=args.photo_dir,
            photo_hold_payload=args.photo_holds.read_bytes() if args.photo_holds else None,
            reuse_photo_payload=args.reuse_photos_from.read_bytes() if args.reuse_photos_from else None,
        )
        now = datetime.now(UTC)
        candidate_live_receipt = args.candidate_live_photos.read_bytes() if args.candidate_live_photos else None
        if args.candidate_live_photos:
            packet.report["candidate_live_review"] = candidate_live_review(
                packet.candidate, candidate_live_receipt, now=now,
            )
        if args.previous_approved:
            approved = ApprovedBatch(
                args.previous_approved.read_bytes(), args.previous_approved_sha256,
                args.previous_approved_live_photos.read_bytes() if args.previous_approved_live_photos else None,
            )
            holds = read_photo_holds(args.photo_holds.read_bytes()) if args.photo_holds else {}
            packet.report["previous_approved_sha256"] = approved.sha256
            packet.report["retention_review"] = retention_review(
                approved, ranked=packet, as_of=args.as_of, holds=holds,
                photo_directory=args.photo_dir, now=now, candidate_live_receipt=candidate_live_receipt,
            )
        args.output_dir.mkdir(mode=0o700)
        if packet.candidate is not None:
            (args.output_dir / "candidate.json").write_bytes(packet.candidate)
        (args.output_dir / "review.json").write_text(
            json.dumps(packet.report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
