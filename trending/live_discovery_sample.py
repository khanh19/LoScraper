"""Measure free search lead coverage without writing to the discovery database."""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, TextIO

from trending.providers import ProviderDisabled, api_json, post_platform, serp_allowance

CATALOG = Path(__file__).with_name("live_theme_catalog.json")
CITY_NAMES = {"hanoi": "Hà Nội", "hcmc": "TP.HCM", "danang": "Đà Nẵng"}
SAMPLE_THEMES = ("restaurants-1", "cafes-1", "bars-1")
SEARCH_LIMIT = 12
DEFAULT_SEARCH_RESERVE = 15
ReceiptStatus = Literal[
    "planned",
    "submitted",
    "complete",
    "deferred_quota",
    "provider_unavailable",
    "deferred_provider",
]


@dataclass(frozen=True)
class Search:
    """Identify the city and intended use for each source query."""

    city: str
    theme: str
    query: str


@dataclass(frozen=True)
class Lead:
    """Keep the original link and search context for manual evidence review."""

    url: str
    title: str
    snippet: str
    platform: str


def sample_queries() -> list[Search]:
    """Sample comparable themes and a social itinerary query in each city."""
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    labels = {
        theme["id"]: theme["vi"].removeprefix("Top 10 ") for theme in catalog["themes"]
    }
    searches: list[Search] = []
    for city, name in CITY_NAMES.items():
        searches.extend(
            Search(city, theme, f"{name} {labels[theme]}") for theme in SAMPLE_THEMES
        )
        searches.append(
            Search(
                city,
                "plans",
                f"một ngày đi đâu {name} (site:tiktok.com OR site:instagram.com)",
            )
        )
    return searches


def search_sources(query: str, key: str) -> list[Lead]:
    """Retrieve leads from one included SerpApi search."""
    payload = api_json(
        "GET",
        "https://serpapi.com/search.json",
        params={
            "api_key": key,
            "engine": "google",
            "q": query,
            "hl": "vi",
            "gl": "vn",
            "tbs": "qdr:m",
            "num": 10,
        },
    )
    if not isinstance(payload, dict) or payload.get("error"):
        raise ProviderDisabled("serpapi_search_failed")
    leads = []
    for result in payload.get("organic_results", []):
        if not isinstance(result, dict) or not isinstance(result.get("link"), str):
            continue
        url = result["link"]
        if url.startswith("https://"):
            leads.append(
                Lead(
                    url,
                    str(result.get("title", "")),
                    str(result.get("snippet", "")),
                    post_platform(url) or "website",
                )
            )
    return leads


def record(
    output: TextIO,
    *,
    status: ReceiptStatus,
    search: Search,
    leads: tuple[Lead, ...] = (),
    provider: Literal["serpapi", "bing_news_rss", "apify_instagram_hashtag"] = "serpapi",
    branch_checks: list[dict[str, str]] | None = None,
) -> None:
    """Leave an inspectable receipt even if a request exits without a result."""
    output.write(
        json.dumps(
            {
                "status": status,
                "provider": provider,
                **asdict(search),
                "leads": [asdict(lead) for lead in leads],
                **({"branch_checks": branch_checks} if branch_checks is not None else {}),
            },
            ensure_ascii=False,
        )
        + "\n"
    )
    output.flush()


def run_sample(
    output: TextIO, *, searches: list[Search], key: str, reserve: int
) -> None:
    """Record deferred queries so they can be picked up from other sources."""
    try:
        account = api_json(
            "GET", "https://serpapi.com/account.json", params={"api_key": key}
        )
    except ProviderDisabled:
        for search in searches:
            record(output, status="deferred_provider", search=search)
        raise
    available = max(0, serp_allowance(account) - reserve)
    for index, search in enumerate(searches):
        if index >= available:
            record(output, status="deferred_quota", search=search)
            continue
        record(output, status="submitted", search=search)
        try:
            leads = search_sources(search.query, key)
        except ProviderDisabled:
            record(output, status="provider_unavailable", search=search)
            for pending in searches[index + 1 :]:
                record(output, status="deferred_provider", search=pending)
            raise
        record(output, status="complete", search=search, leads=tuple(leads))


def main() -> None:
    """Run a bounded sample on an account verified to have included searches."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--reserve",
        type=int,
        default=DEFAULT_SEARCH_RESERVE,
        help="included searches to leave available (default: %(default)s)",
    )
    args = parser.parse_args()
    if args.reserve < 0:
        parser.error("--reserve must be zero or greater")
    key = os.environ.get("SERPAPI_API_KEY")
    if not key:
        parser.error("SERPAPI_API_KEY is required")
    searches = sample_queries()
    if len(searches) > SEARCH_LIMIT:
        parser.error("sample exceeds the fixed search limit")
    try:
        with args.output.open("x", encoding="utf-8") as output:
            run_sample(output, searches=searches, key=key, reserve=args.reserve)
    except ProviderDisabled as error:
        parser.exit(
            2,
            f"SerpApi sample stopped ({error}). Review the receipt before retrying.\n",
        )


if __name__ == "__main__":
    main()
