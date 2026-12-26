"""Build and run a bounded weekly source-search queue for Discover."""

from __future__ import annotations

import argparse
import json
import os
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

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
WEEKLY_SEARCH_LIMIT = len(CITY_NAMES) * (len(CATEGORIES) + 2)
ROTATION_START = date(2026, 1, 5)
VIETNAM = ZoneInfo("Asia/Ho_Chi_Minh")


def weekly_searches(*, as_of: date) -> list[Search]:
    """Rotate one theme per city and category and refresh both Plan source types."""
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    themes = catalog["themes"] + catalog["proposed_themes"]
    rotation = (as_of - ROTATION_START).days // 7
    searches = plan_searches()
    for category in CATEGORIES:
        for city, name in CITY_NAMES.items():
            options = [
                item
                for item in themes
                if item["category"] == category and city in item["cities"]
            ]
            if not options:
                raise ValueError(f"Search catalog has no theme for {city}/{category}.")
            item = options[rotation % len(options)]
            title = item["vi"].removeprefix("Top 10 ")
            searches.append(Search(city, item["id"], f"{name} {title} địa chỉ"))
    return searches


def plan_searches() -> list[Search]:
    """Keep social reels and independent local guides in separate queues."""
    social_searches = []
    web_searches = []
    for city, name in CITY_NAMES.items():
        local = f"đi đâu một ngày {name} đi chơi bạn bè quán local"
        social = f"{local} (site:tiktok.com OR site:instagram.com)"
        social_searches.append(Search(city, "plans-social", social))
        web_searches.append(Search(city, "plans-web", local))
    return social_searches + web_searches


def collect(path: Path, *, as_of: date, reserve: int, execute: bool) -> None:
    """Write a new receipt. Only explicitly enabled runs spend included quota."""
    searches = weekly_searches(as_of=as_of)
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
    args = parser.parse_args()
    if args.reserve < 0:
        parser.error("--reserve must be zero or greater")
    try:
        collect(
            args.output, as_of=args.as_of, reserve=args.reserve, execute=args.execute
        )
    except (OSError, ProviderDisabled, ValueError) as error:
        parser.exit(
            2,
            f"Discover source collection stopped ({error}). Review the receipt before retrying.\n",
        )


if __name__ == "__main__":
    main()
