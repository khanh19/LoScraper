"""Write reviewed exact branch and theme decisions to the machine-owned workbook tab."""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from trending.live_discovery_photo_audit import DEFAULT_IMAGE_HOSTS, audit_venues
from trending.live_discovery_review import (
    VENUE_REVIEW_DAYS,
    VenueEvidence,
    check_venue,
    public_https,
)
from trending.live_discovery_sample import CATALOG
from trending.live_discovery_sheets import CITY_TABS, RESULTS, Workbook, upsert_rows

SOURCE_COLUMNS = 13
EXPIRED_REVIEW = "Branch and theme evidence needs a fresh review."
REVIEW_COLUMNS = (
    "Branch address",
    "Theme evidence URL",
    "Display photo URL",
    "Original photo file URL",
    "Photo credit",
    "Theme reviewed on",
    "Workbook lead IDs",
)


@dataclass(frozen=True, kw_only=True)
class BranchDecision:
    """Record an exact branch's evidence or the reason it is held."""

    city_id: str
    theme_id: str
    venue_id: str
    display_name: str
    branch_address: str
    source_url: str
    branch_source_url: str
    operating_source_url: str
    verified_on: str
    source_row_ids: list[str]
    status: Literal["verified_branch_theme_fit", "held"]
    reason: str
    photo_url: str = ""
    photo_source_url: str = ""
    photo_license_url: str = ""
    photo_credit: str = ""
    photo_sha256: str = ""
    photo_original_url: str | None = None

    @property
    def key(self) -> str:
        """Derive the stable result ID from the exact branch and theme."""
        return f"{self.city_id}|{self.theme_id}|{self.venue_id}"

    def review_is_current(self, *, as_of: date) -> bool:
        """Check whether an exact branch decision is still eligible for this run."""
        age = (as_of - date.fromisoformat(self.verified_on)).days
        return 0 <= age <= VENUE_REVIEW_DAYS

    def venue(self) -> VenueEvidence:
        """Map the reviewed decision to the same live photo checks used for releases."""
        return VenueEvidence(
            place_id=self.venue_id,
            city=self.city_id,
            branch_source=self.branch_source_url,
            operating_source=self.operating_source_url,
            photo_source=self.photo_source_url,
            photo_license=self.photo_license_url,
            photo_url=self.photo_url,
            photo_sha256=self.photo_sha256,
            photo_original_url=self.photo_original_url,
        )

    def result_row(self, *, checked_on: date, hold_reason: str | None) -> list[str]:
        """Keep the Results keys and add the evidence needed to check each decision."""
        return [
            self.key,
            CITY_TABS[self.city_id].split(" ·")[0],
            self.theme_id,
            self.display_name,
            self.venue_id,
            self.source_row_ids[0] if self.source_row_ids else "",
            self.branch_source_url,
            self.operating_source_url,
            self.photo_source_url,
            self.photo_license_url,
            checked_on.isoformat(),
            "Held" if hold_reason else "Verified",
            hold_reason or self.reason,
            self.branch_address,
            self.source_url,
            self.photo_url,
            self.photo_original_url or self.photo_url,
            self.photo_credit,
            self.verified_on,
            ", ".join(self.source_row_ids),
        ]


def read_decisions(payload: bytes, *, as_of: date) -> list[BranchDecision]:
    """Validate exact stable IDs and review details before checking expiration."""
    catalog = json.loads(CATALOG.read_bytes())
    themes = {
        (city, theme["id"]) for theme in catalog["themes"] for city in theme["cities"]
    }
    rows = json.loads(payload)
    if not isinstance(rows, list):
        raise TypeError("Expected an array of reviewed venue decisions.")
    decisions: dict[str, BranchDecision] = {}
    for raw in rows:
        row = dict(raw)
        key = row.pop("result_id", None)
        decision = BranchDecision(**row)
        if key != decision.key or (decision.city_id, decision.theme_id) not in themes:
            raise ValueError(
                "A venue decision needs an exact stable key in the approved catalog."
            )
        if (
            decision.key in decisions
            or not decision.venue_id.strip()
            or "|" in decision.venue_id
        ):
            raise ValueError(
                "Duplicate or ambiguous exact venue ID in reviewed results."
            )
        if date.fromisoformat(decision.verified_on) > as_of:
            raise ValueError("A venue decision cannot have a future review date.")
        validate_decision(decision)
        decisions[decision.key] = decision
    return list(decisions.values())


def validate_decision(decision: BranchDecision) -> None:
    """Keep identity and source evidence for a hold without inventing photo rights."""
    branch_links = (
        decision.source_url,
        decision.branch_source_url,
        decision.operating_source_url,
    )
    labels = (decision.display_name, decision.branch_address, decision.reason)
    if (
        not all(isinstance(value, str) and value.strip() for value in labels)
        or not all(public_https(link) for link in branch_links)
        or not isinstance(decision.source_row_ids, list)
        or not all(
            isinstance(value, str) and value.strip()
            for value in decision.source_row_ids
        )
    ):
        raise ValueError(
            "A venue decision needs exact branch details and source links."
        )
    if decision.status == "verified_branch_theme_fit":
        if not decision.photo_credit.strip():
            raise ValueError("A verified venue decision needs photo attribution.")
        check_venue(decision.venue(), city=decision.city_id)
        return
    if decision.status != "held":
        raise ValueError("Use a verified or held branch decision.")
    photo_links = (
        decision.photo_url,
        decision.photo_source_url,
        decision.photo_license_url,
        decision.photo_original_url,
    )
    if any(link and not public_https(link) for link in photo_links):
        raise ValueError("A held venue can only record public HTTPS photo leads.")


def sync_decisions(
    book: Workbook,
    decisions: list[BranchDecision],
    *,
    as_of: date,
    allowed_hosts: frozenset[str],
    evidence_path: Path,
) -> None:
    """Check each asset once, then upsert the current evidence for every theme."""
    if not decisions:
        evidence_path.write_text("[]\n", encoding="utf-8")
        return
    headers = book.read(RESULTS, "1:1")
    if not headers or len(headers[0]) < SOURCE_COLUMNS:
        raise ValueError("The Results tab is missing the existing source columns.")
    header = headers[0]
    for current, expected in zip(header[SOURCE_COLUMNS:], REVIEW_COLUMNS):
        if current and current != expected:
            raise ValueError("A Results evidence column is already in use.")
    reviewed_header = [*header[:SOURCE_COLUMNS], *REVIEW_COLUMNS]
    existing = book.read(RESULTS, "A1:M")
    venues = {
        (item.venue_id, item.photo_url, item.photo_sha256): item.venue()
        for item in decisions
        if item.status == "verified_branch_theme_fit"
        and item.review_is_current(as_of=as_of)
    }
    checks = {
        (check.place_id, check.url, check.sha256): check
        for check in audit_venues(venues.values(), allowed_hosts=allowed_hosts)
    }
    rows = []
    evidence = []
    for decision in decisions:
        hold_reason: str | None
        live_checked_on: str | None
        if decision.status == "held":
            live_status = "not_checked"
            hold_reason = decision.reason
            live_checked_on = None
        elif not decision.review_is_current(as_of=as_of):
            live_status = "not_checked"
            hold_reason = EXPIRED_REVIEW
            live_checked_on = None
        else:
            check = checks[
                (decision.venue_id, decision.photo_url, decision.photo_sha256)
            ]
            live_status = check.status
            hold_reason = check.reason
            live_checked_on = as_of.isoformat()
        rows.append(decision.result_row(checked_on=as_of, hold_reason=hold_reason))
        evidence.append(
            {
                **asdict(decision),
                "result_id": decision.key,
                "live_status": live_status,
                "live_hold": hold_reason,
                "live_checked_on": live_checked_on,
            }
        )
    evidence_path.write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    book.write({RESULTS: [(1, reviewed_header), *upsert_rows(existing, rows)]})


def main() -> None:
    """Sync an explicit reviewed evidence artifact using the configured workbook identity."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("decisions", type=Path)
    parser.add_argument("--day", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--allow-host", action="append", default=[])
    args = parser.parse_args()
    try:
        decisions = read_decisions(args.decisions.read_bytes(), as_of=args.day)
        book = Workbook(
            os.environ["DISCOVER_SHEET_ID"], os.environ["DISCOVER_SHEET_TOKEN"]
        )
        sync_decisions(
            book,
            decisions,
            as_of=args.day,
            allowed_hosts=DEFAULT_IMAGE_HOSTS.union(args.allow_host),
            evidence_path=args.output,
        )
    except (OSError, TypeError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
