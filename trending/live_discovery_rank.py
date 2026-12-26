"""Rank reviewed venue candidates and hold city themes with insufficient evidence."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from trending.live_discovery_review import (
    Edition,
    VenueEvidence,
    check_venue,
    public_https,
)
from trending.live_discovery_sample import CATALOG
from trending.model import canonical

VENUE_REVIEW_DAYS = 30
MENTION_WINDOW_DAYS = 90
RECENT_MENTION_DAYS = 30
LIST_SIZE = 10


@dataclass(frozen=True)
class Mention:
    """A reviewer-bound reference to an independent creator or publisher."""

    url: str
    publisher_id: str
    published_on: str


@dataclass(frozen=True)
class MenuPrice:
    """Document the reviewed price of a named dish at the candidate branch."""

    dish: str
    amount_vnd: int
    source: str
    checked_on: str


@dataclass(frozen=True)
class Candidate:
    """Review evidence for an exact venue branch and its fit for a theme."""

    venue: VenueEvidence
    reviewed_on: str
    theme_evidence_url: str
    independent: bool
    mentions: tuple[Mention, ...]
    menu_price: MenuPrice | None = None


@dataclass(frozen=True, order=True)
class Rank:
    """Sort by editorial preference, corroboration, freshness, and stable place identity."""

    chain_penalty: int
    recent_publishers: int
    corroborating_publishers: int
    days_since_latest: int
    place_id: str


def mention_dates(mentions: tuple[Mention, ...], *, as_of: date) -> list[date]:
    """Count each source URL and each independent publisher once."""
    publisher_dates: dict[str, date] = {}
    seen_links: set[str] = set()
    for mention in sorted(mentions, key=lambda item: (item.published_on, item.url, item.publisher_id), reverse=True):
        if not public_https(mention.url) or not mention.publisher_id.strip():
            raise ValueError("A mention requires a source link and a reviewed publisher identity.")
        published = date.fromisoformat(mention.published_on)
        age = (as_of - published).days
        if age < 0:
            raise ValueError("A mention cannot be dated after the ranking day.")
        if age > MENTION_WINDOW_DAYS:
            continue
        identity = canonical(mention.url)
        publisher = mention.publisher_id.strip().casefold()
        if identity not in seen_links:
            seen_links.add(identity)
            publisher_dates.setdefault(publisher, published)
    return list(publisher_dates.values())


def rank_candidate(candidate: Candidate, *, city: str, as_of: date) -> Rank | None:
    """Return a sortable rank only when the reviewed evidence remains current."""
    check_venue(candidate.venue, city=city)
    if not public_https(candidate.theme_evidence_url) or type(candidate.independent) is not bool:
        raise ValueError("A candidate requires theme evidence and a reviewed independence classification.")
    review_age = (as_of - date.fromisoformat(candidate.reviewed_on)).days
    if review_age < 0:
        raise ValueError("A venue review cannot be dated after the ranking day.")
    dates = mention_dates(candidate.mentions, as_of=as_of)
    if review_age > VENUE_REVIEW_DAYS or not dates:
        return None
    ages = [(as_of - published).days for published in dates]
    return Rank(int(not candidate.independent), -sum(age <= RECENT_MENTION_DAYS for age in ages),
                -len(ages), min(ages), candidate.venue.place_id)


def menu_price_qualifies(price: MenuPrice | None, *, ceiling: int, as_of: date) -> bool:
    """Apply the advertised limit to a current, source-backed dish price."""
    if price is None or not isinstance(price.dish, str) or not price.dish.strip():
        return False
    if type(price.amount_vnd) is not int or not 0 < price.amount_vnd < ceiling:
        return False
    if not public_https(price.source) or not isinstance(price.checked_on, str):
        return False
    age = (as_of - date.fromisoformat(price.checked_on)).days
    return 0 <= age <= VENUE_REVIEW_DAYS


def rank_theme(candidates: list[Candidate], *, city: str, theme: str, as_of: date) -> dict[str, object]:
    """Build one ten-venue candidate edition or record why it is held."""
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    entries = catalog["themes"] + catalog["proposed_themes"]
    selected_theme = next((row for row in entries if row["id"] == theme and city in row["cities"]), None)
    if selected_theme is None:
        raise ValueError("Theme is outside this city's catalog.")
    ceiling = selected_theme.get("price_ceiling_vnd")
    if len({candidate.venue.place_id for candidate in candidates}) != len(candidates):
        raise ValueError("Combine evidence for the same venue before ranking.")
    ranked: list[tuple[Rank, VenueEvidence]] = []
    for candidate in candidates:
        if ceiling is not None and not menu_price_qualifies(candidate.menu_price, ceiling=ceiling, as_of=as_of):
            continue
        rank = rank_candidate(candidate, city=city, as_of=as_of)
        if rank is not None:
            ranked.append((rank, candidate.venue))
    ranked.sort(key=lambda pair: pair[0])
    places = [venue for _, venue in ranked[:LIST_SIZE]]
    edition = asdict(Edition("theme", theme, city, places)) if len(places) == LIST_SIZE else None
    return {
        "city": city, "theme": theme, "as_of": as_of.isoformat(),
        "eligible_count": len(ranked), "held_count": len(candidates) - len(ranked),
        "edition": edition, "status": "awaiting_review" if edition else "insufficient_verified_venues",
    }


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
