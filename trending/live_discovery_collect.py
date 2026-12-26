"""Build and run a bounded weekly source-search queue for Discover."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from trending.live_discovery_review import PLAN_COUNT, review_batch
from trending.live_discovery_sample import (
    CATALOG,
    CITY_NAMES,
    DEFAULT_SEARCH_RESERVE,
    Search,
    record,
    run_sample,
)
from trending.providers import ProviderDisabled

CATEGORIES = ("restaurant", "cafe", "bar", "bakery", "park", "museum", "shopping")
WEEKLY_LANES = len(CATEGORIES) + 2
WEEKLY_SEARCH_LIMIT = len(CITY_NAMES) * WEEKLY_LANES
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
    missing = report["missing_theme_categories_by_city"]
    plans = report["plans_by_city"]
    if not isinstance(missing, dict) or not isinstance(plans, dict):
        raise TypeError("Expected category and Plan coverage in the batch report.")
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    categories = {
        item["id"]: item["category"]
        for item in catalog["themes"] + catalog["proposed_themes"]
    }

    def is_gap(search: Search) -> bool:
        category = categories.get(search.theme)
        if category is None:
            count = plans[search.city]
            if not isinstance(count, int):
                raise TypeError("Expected a Plan count for every city.")
            return count < PLAN_COUNT
        return category in missing[search.city]

    return sorted(searches, key=lambda search: not is_gap(search))


def weekly_searches(*, as_of: date) -> list[Search]:
    """Rotate queue priority so limited quota reaches every category and city."""
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    themes = catalog["themes"] + catalog["proposed_themes"]
    rotation = (as_of - ROTATION_START).days // 7
    cycle, first_lane = divmod(rotation, WEEKLY_LANES)
    # A lane advances one theme each time it comes back to the front.
    theme_index = first_lane + cycle
    cities = list(CITY_NAMES)
    first_city = theme_index % len(cities)
    ordered_cities = cities[first_city:] + cities[:first_city]
    lanes = plan_searches(ordered_cities)
    for category in CATEGORIES:
        lanes.append(
            [
                theme_search(themes, city=city, category=category, index=theme_index)
                for city in ordered_cities
            ]
        )
    prioritized = lanes[first_lane:] + lanes[:first_lane]
    return [search for lane in prioritized for search in lane]


def theme_search(
    themes: list[dict[str, str | list[str]]], *, city: str, category: str, index: int
) -> Search:
    """Select a city-specific catalog theme for a single search lane."""
    options = [
        item
        for item in themes
        if item["category"] == category and city in item["cities"]
    ]
    if not options:
        raise ValueError(f"Search catalog has no theme for {city}/{category}.")
    item = options[index % len(options)]
    title, theme_id = item["vi"], item["id"]
    if not isinstance(title, str) or not isinstance(theme_id, str):
        raise TypeError(f"Search catalog has an invalid theme for {city}/{category}.")
    return Search(
        city, theme_id, f"{CITY_NAMES[city]} {title.removeprefix('Top 10 ')} địa chỉ"
    )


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
    for item in catalog["themes"] + catalog["proposed_themes"]:
        if item["id"] == theme and city in item["cities"]:
            label = item["vi"].removeprefix("Top 10 ")
            query = f"{CITY_NAMES[city]} {label} địa chỉ"
            return [
                Search(city, theme, query),
                Search(city, theme, f"{query} site:tiktok.com"),
                Search(city, theme, f"{query} site:instagram.com"),
            ]
    raise ValueError("Select a catalog theme offered in the chosen city.")


def collect(
    path: Path,
    *,
    as_of: date,
    reserve: int,
    execute: bool,
    city: str = "",
    theme: str = "",
    coverage: ReviewedCoverage | None = None,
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
    key = os.environ.get("SERPAPI_API_KEY") if execute else None
    if execute and not key:
        raise ValueError("SERPAPI_API_KEY is required for live collection.")
    with path.open("x", encoding="utf-8") as output:
        if key:
            run_sample(output, searches=searches, key=key, reserve=reserve)
        else:
            for search in searches:
                record(output, status="planned", search=search)


def main() -> None:
    """Generate the queue for a Vietnam date and optionally collect source leads."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--as-of", type=date.fromisoformat, default=datetime.now(VIETNAM).date()
    )
    parser.add_argument("--reserve", type=int, default=DEFAULT_SEARCH_RESERVE)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--city", default="", choices=tuple(CITY_NAMES))
    parser.add_argument(
        "--theme", default="", help="Catalog theme ID for a targeted run."
    )
    parser.add_argument("--coverage-batch", type=Path)
    parser.add_argument("--coverage-sha256")
    parser.add_argument("--coverage-photo-dir", type=Path)
    args = parser.parse_args()
    if args.reserve < 0:
        parser.error("--reserve must be zero or greater")
    if bool(args.city) != bool(args.theme):
        parser.error("--city and --theme must be provided together")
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
        )
    except (OSError, ProviderDisabled, TypeError, ValueError) as error:
        parser.exit(
            2,
            f"Discover source collection stopped ({error}). Review the receipt before retrying.\n",
        )


if __name__ == "__main__":
    main()
