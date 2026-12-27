"""Build and run a bounded weekly source-search queue for Discover."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import date, datetime
from itertools import zip_longest
from pathlib import Path
from unicodedata import normalize
from zoneinfo import ZoneInfo

from trending.live_discovery_instagram import MAX_TAGS, collect_hashtags
from trending.live_discovery_news import branch_news_targets, collect_news
from trending.live_discovery_review import PLAN_COUNT, read_editions, review_batch
from trending.live_discovery_sample import (
    CATALOG,
    CITY_NAMES,
    DEFAULT_SEARCH_RESERVE,
    ReceiptStatus,
    Search,
    record,
    run_sample,
)
from trending.live_discovery_sheets_review import read_decisions
from trending.providers import ProviderDisabled

CATEGORIES = ("restaurant", "cafe", "bar")
SOCIAL_CITY_NAMES = {**CITY_NAMES, "hcmc": "Sài Gòn"}
WEEKLY_LANES = len(CATEGORIES) + 2
WEEKLY_SEARCH_LIMIT = len(CITY_NAMES) * WEEKLY_LANES
PLAN_PRIORITY_INTERVAL = 5
ROTATION_START = date(2026, 1, 5)
VIETNAM = ZoneInfo("Asia/Ho_Chi_Minh")


@dataclass(frozen=True)
class ReviewedCoverage:
    """Pin the exact candidate and photo cache used for coverage prioritization."""

    batch: Path
    sha256: str
    photos: Path


def prioritize_gaps(
    searches: list[Search],
    *,
    coverage: ReviewedCoverage,
    as_of: date,
) -> list[Search]:
    """Keep the weekly rotation within gaps, followed by covered searches."""
    payload = coverage.batch.read_bytes()
    if hashlib.sha256(payload).hexdigest() != coverage.sha256:
        raise ValueError("The coverage batch does not match the reviewed SHA-256.")
    report = review_batch(
        payload,
        photo_directory=coverage.photos,
        as_of=as_of,
        require_theme_ranking=True,
    )
    plans = report["plans_by_city"]
    if not isinstance(plans, dict):
        raise TypeError("Expected Plan coverage in the batch report.")
    covered_themes = {
        (edition.city, edition.key)
        for edition in read_editions(payload)
        if edition.kind == "theme"
    }

    def is_gap(search: Search) -> bool:
        if search.theme in {"plans-social", "plans-web"}:
            count = plans[search.city]
            if not isinstance(count, int):
                raise TypeError("Expected a Plan count for every city.")
            return count < PLAN_COUNT
        return (search.city, search.theme) not in covered_themes

    return sorted(searches, key=lambda search: not is_gap(search))


def weekly_searches(*, as_of: date) -> list[Search]:
    """Keep a weekly query for each lane and reserve the first slot fairly."""
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    theme_lanes = {
        (city, category): theme_searches(
            catalog["themes"], city=city, category=category
        )
        for category in CATEGORIES
        for city in CITY_NAMES
    }
    plan_lanes = {
        (search.city, search.theme): [search]
        for lane in plan_searches(list(CITY_NAMES))
        for search in lane
    }
    rotation = (as_of - ROTATION_START).days // 7
    featured_lane, featured = featured_search(
        theme_lanes, plan_lanes, rotation=rotation
    )
    lanes = list((theme_lanes | plan_lanes).items())
    rest_offset = rotation % len(lanes)
    remaining = [
        searches[rotation % len(searches)]
        for key, searches in lanes[rest_offset:] + lanes[:rest_offset]
        if key != featured_lane
    ]
    return [featured, *remaining]


def featured_search(
    themes: dict[tuple[str, str], list[Search]],
    plans: dict[tuple[str, str], list[Search]],
    *,
    rotation: int,
) -> tuple[tuple[str, str], Search]:
    """Interleave all city themes while reserving every fifth week for Plans."""
    completed_groups, week = divmod(rotation, PLAN_PRIORITY_INTERVAL)
    if week == 0:
        key, searches = list(plans.items())[completed_groups % len(plans)]
        return key, searches[0]
    # Cycling the city and theme with the same index can skip themes forever.
    sequence = [
        (key, search)
        for group in zip_longest(*themes.values())
        for key, search in zip(themes, group, strict=True)
        if search is not None
    ]
    theme_weeks = rotation - completed_groups - 1
    return sequence[theme_weeks % len(sequence)]


def theme_searches(
    themes: list[dict[str, str | list[str]]], *, city: str, category: str
) -> list[Search]:
    """Return the complete catalog search lane for a city and category."""
    options = [
        item
        for item in themes
        if item["category"] == category and city in item["cities"]
    ]
    if not options:
        raise ValueError(f"Search catalog has no theme for {city}/{category}.")
    searches = []
    for item in options:
        title, theme_id = item["vi"], item["id"]
        if not isinstance(title, str) or not isinstance(theme_id, str):
            raise TypeError(
                f"Search catalog has an invalid theme for {city}/{category}."
            )
        searches.append(
            Search(
                city,
                theme_id,
                f"{CITY_NAMES[city]} {title.removeprefix('Top 10 ')} địa chỉ",
            )
        )
    return searches


def plan_searches(cities: list[str]) -> list[list[Search]]:
    """Keep social reels and independent local guides in separate queues."""
    social_searches = []
    web_searches = []
    for city in cities:
        local = f"đi đâu một ngày {CITY_NAMES[city]} đi chơi bạn bè quán local"
        social = f"{local} (site:tiktok.com OR site:instagram.com)"
        social_searches.append(Search(city, "plans-social", social))
        web_searches.append(Search(city, "plans-web", local))
    return [social_searches, web_searches]


def social_keywords(*, city: str, terms: str) -> str:
    """Build a short local query suitable for native social search."""
    return f"{terms} {SOCIAL_CITY_NAMES[city]}"


def local_hashtag(*, city: str, prefix: str) -> str:
    """Build a compact ASCII city tag for social search engines."""
    label = SOCIAL_CITY_NAMES[city].lower().replace("đ", "d")
    city_tag = "".join(char for char in normalize("NFD", label) if char.isascii() and char.isalpha())
    return f"#{prefix}{city_tag}"


def targeted_searches(*, city: str, theme: str) -> list[Search]:
    """Find fresh sources for one known city and catalog theme."""
    if city not in CITY_NAMES:
        raise ValueError("Select an existing Discover city.")
    if theme in {"plans-social", "plans-web"}:
        return [
            search
            for lane in plan_searches([city])
            for search in lane
            if search.theme == theme
        ]
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    for item in catalog["themes"]:
        if item["id"] == theme and city in item["cities"]:
            label = item["vi"].removeprefix("Top 10 ")
            terms = item.get("search_terms")
            web = f"{CITY_NAMES[city]} {terms}" if terms else f"{CITY_NAMES[city]} {label} địa chỉ"
            social = item.get("social_terms")
            keywords = social_keywords(city=city, terms=social) if social else web
            tag_prefix = item.get("social_tag_prefix")
            instagram = f"{keywords} {local_hashtag(city=city, prefix=tag_prefix)}" if tag_prefix else keywords
            return [
                Search(city, theme, web),
                Search(city, theme, f"{keywords} site:tiktok.com"),
                Search(city, theme, f"{instagram} site:instagram.com"),
            ]
    raise ValueError("Select a catalog theme offered in the chosen city.")


def prioritize_searches(
    weekly: list[Search], priorities: tuple[tuple[str, str], ...],
) -> list[Search]:
    """Use the same capped queue for priority web, social, and rotating searches."""
    lanes = [targeted_searches(city=city, theme=theme) for city, theme in priorities]
    targeted = [
        search for group in zip_longest(*lanes) for search in group if search is not None
    ]
    unique: dict[tuple[str, str], Search] = {}
    for search in [*targeted, *weekly]:
        unique.setdefault((search.city, search.query.casefold()), search)
    return list(unique.values())[:WEEKLY_SEARCH_LIMIT]


def instagram_targets(
    searches: list[Search], *, explicit: bool, as_of: date,
) -> dict[str, list[Search]]:
    """Use scoped catalog tags, including the eligible default lanes in weekly runs."""
    options = json.loads(CATALOG.read_text(encoding="utf-8"))["themes"]
    configured = {item["id"]: item for item in options if item.get("social_tag_prefix")}
    scopes = [(search.city, search.theme) for search in searches if search.theme in configured]
    if not explicit:
        for theme, item in configured.items():
            scopes.extend((city, theme) for city in item["cities"])
    targets: dict[str, list[Search]] = {}
    if not explicit and scopes:
        rotation = (as_of - ROTATION_START).days // 7 % len(scopes)
        scopes = scopes[rotation:] + scopes[:rotation]
    for city, theme in dict.fromkeys(scopes):
        item = configured[theme]
        prefix = item.get("weekly_hashtag_prefix", item["social_tag_prefix"])
        tag = local_hashtag(city=city, prefix=prefix).removeprefix("#")
        if tag not in targets and len(targets) == MAX_TAGS:
            continue
        targets.setdefault(tag, []).append(Search(city, theme, f"#{tag}"))
    return targets


def collect(
    path: Path,
    *,
    as_of: date,
    reserve: int,
    execute: bool,
    city: str = "",
    theme: str = "",
    coverage: ReviewedCoverage | None = None,
    news_fallback: bool = False,
    priorities: tuple[tuple[str, str], ...] = (),
    branch_decisions: Path | None = None,
    priority_only: bool = False,
    instagram_hashtags: bool = False,
) -> None:
    """Write a new receipt. Only explicitly enabled runs spend included quota."""
    searches = (
        targeted_searches(city=city, theme=theme)
        if city or theme
        else weekly_searches(as_of=as_of)
    )
    if coverage is not None:
        if city or theme:
            raise ValueError("A coverage batch applies only to the weekly queue.")
        searches = prioritize_gaps(searches, coverage=coverage, as_of=as_of)
    if priorities:
        if city or theme:
            raise ValueError("Weekly priorities cannot be combined with a single targeted search.")
        searches = prioritize_searches([] if priority_only else searches, priorities)
    if priority_only and not priorities:
        raise ValueError("Priority-only collection requires at least one city and theme.")
    branch_targets: list[Search] = []
    reviewed_branches = []
    if branch_decisions is not None:
        if not execute or not (instagram_hashtags or (news_fallback and (city or priorities))):
            raise ValueError("Branch decisions require live Instagram or a scoped free news search.")
        reviewed_branches = read_decisions(branch_decisions.read_bytes(), as_of=as_of)
        if news_fallback and (city or priorities):
            selected = frozenset([(city, theme)] if city else priorities)
            branch_targets = branch_news_targets(reviewed_branches, selected=selected)
    key = os.environ.get("SERPAPI_API_KEY") if execute else None
    if execute and not key and not news_fallback and not instagram_hashtags:
        raise ValueError("SERPAPI_API_KEY is required for live collection.")
    with path.open("x+", encoding="utf-8") as output:
        if key:
            try:
                run_sample(output, searches=searches, key=key, reserve=reserve)
            except ProviderDisabled:
                if not news_fallback and not instagram_hashtags:
                    raise
        else:
            for search in searches:
                status: ReceiptStatus = "deferred_provider" if execute else "planned"
                record(output, status=status, search=search)
        if execute and news_fallback:
            collect_news(output, as_of=as_of, branch_targets=tuple(branch_targets))
        if execute and instagram_hashtags:
            selected_scopes = frozenset(priorities or ([(city, theme)] if city else []))
            scoped = [item for item in searches if not selected_scopes or (item.city, item.theme) in selected_scopes]
            targets = instagram_targets(scoped, explicit=bool(selected_scopes), as_of=as_of)
            collect_hashtags(output, targets, as_of=as_of, decisions=reviewed_branches)


def main() -> None:
    """Generate the queue for a Vietnam date and optionally collect source leads."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--as-of", type=date.fromisoformat, default=datetime.now(VIETNAM).date()
    )
    parser.add_argument("--reserve", type=int, default=DEFAULT_SEARCH_RESERVE)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--news-fallback", action="store_true")
    parser.add_argument("--instagram-hashtags", action="store_true")
    parser.add_argument("--city", default="", choices=tuple(CITY_NAMES))
    parser.add_argument(
        "--theme", default="", help="Catalog theme ID for a targeted run."
    )
    parser.add_argument("--branch-decisions", type=Path, help="Reviewed branch evidence for Instagram or exact-branch news search.")
    parser.add_argument("--coverage-batch", type=Path)
    parser.add_argument("--coverage-sha256")
    parser.add_argument("--coverage-photo-dir", type=Path)
    parser.add_argument("--priority", action="append", default=[], metavar="CITY:THEME")
    parser.add_argument("--priority-only", action="store_true")
    args = parser.parse_args()
    if args.reserve < 0:
        parser.error("--reserve must be zero or greater")
    if bool(args.city) != bool(args.theme):
        parser.error("--city and --theme must be provided together")
    priorities = []
    for pair in args.priority:
        city, delimiter, theme = pair.partition(":")
        if not delimiter or not city or not theme:
            parser.error("Use CITY:THEME for each weekly priority.")
        priorities.append((city, theme))
    coverage = None
    if args.coverage_batch or args.coverage_sha256 or args.coverage_photo_dir:
        if not (
            args.coverage_batch and args.coverage_sha256 and args.coverage_photo_dir
        ):
            parser.error(
                "Provide the coverage batch, reviewed SHA-256 and photo directory together."
            )
        coverage = ReviewedCoverage(
            args.coverage_batch, args.coverage_sha256, args.coverage_photo_dir
        )
    try:
        collect(
            args.output,
            as_of=args.as_of,
            reserve=args.reserve,
            execute=args.execute,
            city=args.city,
            theme=args.theme,
            coverage=coverage,
            news_fallback=args.news_fallback,
            priorities=tuple(priorities),
            branch_decisions=args.branch_decisions,
            priority_only=args.priority_only,
            instagram_hashtags=args.instagram_hashtags,
        )
    except (OSError, ProviderDisabled, TypeError, ValueError) as error:
        parser.exit(
            2,
            f"Discover source collection stopped ({error}). Review the receipt before retrying.\n",
        )


if __name__ == "__main__":
    main()
