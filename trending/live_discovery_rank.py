"""Rank reviewed venue candidates and hold city themes with insufficient evidence."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from trending.live_discovery_review import (
    Edition,
    Mention,
    MenuPrice,
    Rank,
    ThemeRanking,
    ThemeVenueCheck,
    VenueEvidence,
    check_venue,
    edition_record,
    menu_price_qualifies,
    rank_venue_check,
)
from trending.live_discovery_sample import CATALOG

LIST_SIZE = 10


@dataclass(frozen=True)
class Candidate:
    """Review evidence for an exact venue branch and its fit for a theme."""

    venue: VenueEvidence
    reviewed_on: str
    theme_evidence_url: str
    independent: bool
    mentions: tuple[Mention, ...]
    menu_price: MenuPrice | None = None

    def review_check(self) -> ThemeVenueCheck:
        """Freeze the evidence that qualifies the branch and affects rank."""
        return ThemeVenueCheck(self.reviewed_on, self.theme_evidence_url, self.independent, self.mentions)


def rank_candidate(candidate: Candidate, *, city: str, as_of: date) -> Rank | None:
    """Return a sortable rank only when the reviewed evidence remains current."""
    check_venue(candidate.venue, city=city)
    return rank_venue_check(candidate.venue.place_id, candidate.review_check(), as_of=as_of)


def rank_theme(
    candidates: list[Candidate], *, city: str, theme: str, as_of: date
) -> dict[str, object]:
    """Build one ten-venue candidate edition or record why it is held."""
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    entries = catalog["themes"]
    selected_theme = next(
        (row for row in entries if row["id"] == theme and city in row["cities"]), None
    )
    if selected_theme is None:
        raise ValueError("Theme is outside this city's catalog.")
    ceiling = selected_theme.get("price_ceiling_vnd")
    if len({candidate.venue.place_id for candidate in candidates}) != len(candidates):
        raise ValueError("Combine evidence for the same venue before ranking.")
    ranked, holds = _rank_candidates(
        candidates, city=city, ceiling=ceiling, as_of=as_of
    )
    selected = [candidate for _, candidate in ranked[:LIST_SIZE]]
    edition = ranked_edition(
        selected, city=city, theme=theme, priced=ceiling is not None, as_of=as_of
    )
    result: dict[str, object] = {
        "city": city,
        "theme": theme,
        "as_of": as_of.isoformat(),
        "eligible_count": len(ranked),
        "eligible_venue_ids": [candidate.venue.place_id for _, candidate in ranked],
        "held_count": len(holds),
        "edition": edition,
        "status": "awaiting_review" if edition else "insufficient_verified_venues",
    }
    if holds:
        result["venue_holds"] = holds
    return result


def _rank_candidates(
    candidates: list[Candidate],
    *,
    city: str,
    ceiling: int | None,
    as_of: date,
) -> tuple[list[tuple[Rank, Candidate]], list[dict[str, str]]]:
    """Keep a stable branch-specific reason when evidence cannot rank a venue."""
    ranked: list[tuple[Rank, Candidate]] = []
    holds: dict[str, str] = {}
    for candidate in candidates:
        place_id = candidate.venue.place_id
        if ceiling is not None and not menu_price_qualifies(
            candidate.menu_price, ceiling=ceiling, as_of=as_of
        ):
            holds[place_id] = "valid_current_menu_price_required"
            continue
        rank = rank_candidate(candidate, city=city, as_of=as_of)
        if rank is None:
            holds[place_id] = "current_branch_review_and_mention_required"
            continue
        ranked.append((rank, candidate))
    ranked.sort(key=lambda pair: pair[0])
    return ranked, [
        {"place_id": key, "reason": reason} for key, reason in sorted(holds.items())
    ]


def ranked_edition(
    candidates: list[Candidate], *, city: str, theme: str, priced: bool, as_of: date,
) -> dict[str, object] | None:
    """Freeze the selected venues and their required price proof together."""
    if len(candidates) != LIST_SIZE:
        return None
    prices = {
        candidate.venue.place_id: candidate.menu_price
        for candidate in candidates
        if candidate.menu_price is not None
    } if priced else None
    ranking = ThemeRanking(
        as_of.isoformat(), {candidate.venue.place_id: candidate.review_check() for candidate in candidates},
    )
    return edition_record(Edition(
        "theme", theme, city, [candidate.venue for candidate in candidates], menu_prices=prices,
        theme_ranking=ranking,
    ))


def read_candidates(payload: bytes) -> list[Candidate]:
    """Decode reviewed venue and publisher evidence from a local candidate file."""
    rows = json.loads(payload)
    if not isinstance(rows, list):
        raise TypeError("Expected an array of reviewed venue candidates.")
    return [
        Candidate(
            venue=VenueEvidence(**row["venue"]),
            reviewed_on=row["reviewed_on"],
            theme_evidence_url=row["theme_evidence_url"],
            independent=row["independent"],
            mentions=tuple(Mention(**value) for value in row["mentions"]),
            menu_price=MenuPrice(**row["menu_price"]) if row.get("menu_price") is not None else None,
        )
        for row in rows
    ]


def main() -> None:
    """Rank reviewed venue evidence from a local candidate file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidates", type=Path)
    parser.add_argument("--city", required=True)
    parser.add_argument("--theme", required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    try:
        candidates = read_candidates(args.candidates.read_bytes())
        result = rank_theme(candidates, city=args.city, theme=args.theme, as_of=args.as_of)
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
