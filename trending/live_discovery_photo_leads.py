"""Find public photo originals for exact branch holds in the weekly review."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date
from functools import partial
from itertools import zip_longest
from pathlib import Path
from typing import Literal

from requests import RequestException

from trending.live_discovery_commons_search import PhotoLead, search_photos
from trending.live_discovery_flickr_search import FlickrLead, search_flickr
from trending.live_discovery_sample import CITY_NAMES
from trending.live_discovery_sheets import rotate
from trending.live_discovery_sheets_review import BranchDecision, read_decisions
from trending.providers import ProviderDisabled

DEFAULT_LIMIT = 6
MAX_BRANCHES = 12
QUERY_LIMIT = 160
PhotoSearch = Callable[[str], list[FlickrLead] | list[PhotoLead]]
PhotoStatus = Literal[
    "awaiting_review", "no_originals_found", "provider_unavailable", "deferred"
]


@dataclass(frozen=True, kw_only=True)
class PhotoTarget:
    """Search photo originals once for the same branch in several themes."""

    branch: BranchDecision
    themes: tuple[str, ...]

    @property
    def queries(self) -> tuple[str, ...]:
        """Look for the address first, then captions that name only the venue."""
        city = CITY_NAMES[self.branch.city_id]
        name = self.branch.display_name
        phrases = (f"{name} {self.branch.branch_address}", name)
        queries = []
        for phrase in phrases:
            words = " ".join(phrase.replace('"', " ").split())
            terms = words[: QUERY_LIMIT - len(city) - 1].rstrip()
            queries.append(f"{terms} {city}")
        return tuple(dict.fromkeys(queries))


@dataclass(frozen=True, kw_only=True)
class PhotoReceipt:
    """Report search results without granting photo rights or approving a venue."""

    status: PhotoStatus
    originals: tuple[str, ...] = ()
    reason: str | None = None
    queries: tuple[str, ...] = ()


def select_targets(
    decisions: list[BranchDecision], *, week: int, limit: int
) -> list[PhotoTarget]:
    """Reuse reviewed photos and share bounded search slots across cities."""
    by_branch: dict[tuple[str, str], list[BranchDecision]] = {}
    for row in sorted(decisions, key=lambda row: row.key):
        by_branch.setdefault((row.city_id, row.venue_id), []).append(row)
    lanes: dict[str, list[PhotoTarget]] = {city: [] for city in CITY_NAMES}
    for (city, _), rows in by_branch.items():
        if any(row.status == "verified_branch_theme_fit" for row in rows):
            continue
        lanes[city].append(
            PhotoTarget(branch=rows[0], themes=tuple(row.theme_id for row in rows))
        )
    groups = zip_longest(*(rotate(lane, week) for lane in lanes.values()))
    return [target for group in groups for target in group if target is not None][
        :limit
    ]


def collect_source(search: PhotoSearch, *, queries: tuple[str, ...]) -> PhotoReceipt:
    """Leave the original provider URL for manual branch and rights checks."""
    submitted: list[str] = []
    for query in queries:
        submitted.append(query)
        try:
            results = search(query)
        except ProviderDisabled as error:
            return PhotoReceipt(
                status="provider_unavailable",
                reason=str(error),
                queries=tuple(submitted),
            )
        except (RequestException, TypeError, ValueError) as error:
            return PhotoReceipt(
                status="provider_unavailable",
                reason=type(error).__name__,
                queries=tuple(submitted),
            )
        if results:
            originals = tuple(dict.fromkeys(record.source for record in results))
            return PhotoReceipt(
                status="awaiting_review", originals=originals, queries=tuple(submitted)
            )
    return PhotoReceipt(status="no_originals_found", queries=tuple(submitted))


def collect_targets(targets: list[PhotoTarget]) -> list[dict[str, object]]:
    """Stop requests to a provider for this run when it becomes unavailable."""
    providers: dict[str, PhotoSearch] = {
        "flickr": search_flickr,
        "commons": partial(search_photos, engine="rest"),
    }
    unavailable: set[str] = set()
    report: list[dict[str, object]] = []
    for target in targets:
        queries = target.queries
        receipts = {}
        for provider, search in providers.items():
            receipt = (
                PhotoReceipt(status="deferred", reason="earlier_provider_failure")
                if provider in unavailable
                else collect_source(search, queries=queries)
            )
            if receipt.status == "provider_unavailable":
                unavailable.add(provider)
            receipts[provider] = asdict(receipt)
        branch = target.branch
        report.append(
            {
                "city": branch.city_id,
                "venue_id": branch.venue_id,
                "branch_address": branch.branch_address,
                "branch_source_url": branch.branch_source_url,
                "themes": target.themes,
                "reason_held": branch.reason,
                "providers": receipts,
            }
        )
    return report


def main() -> None:
    """Generate a bounded photo-lead receipt alongside weekly editorial review."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("decisions", type=Path)
    parser.add_argument("--day", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--limit", type=int, choices=range(1, MAX_BRANCHES + 1), default=DEFAULT_LIMIT
    )
    args = parser.parse_args()
    try:
        decisions = read_decisions(args.decisions.read_bytes(), as_of=args.day)
        targets = select_targets(
            decisions, week=args.day.toordinal() // 7, limit=args.limit
        )
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(collect_targets(targets), output, ensure_ascii=False, indent=2)
            output.write("\n")
    except (OSError, TypeError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
