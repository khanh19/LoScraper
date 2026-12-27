"""Use metered OpenAI search for a small set of deferred Discover queries."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import psycopg

from trending.live_discovery_sample import CITY_NAMES
from trending.live_discovery_search import QUERY_LIMIT, EvidenceSearch, write_receipt
from trending.providers import ProviderDisabled

MAX_FALLBACK_SEARCHES = len(CITY_NAMES)
ELIGIBLE_STATUSES = ("deferred_quota", "provider_unavailable", "deferred_provider")
PLAN_THEMES = ("plans", "plans-social", "plans-web")


def deferred_queries(payload: str) -> list[EvidenceSearch]:
    """Take at most one deferred query per city, preserving collection order."""
    rows: list[dict[str, object]] = []
    for line in payload.splitlines():
        row = json.loads(line)
        if not isinstance(row, dict):
            raise TypeError(
                "Expected an object on each line of the collection receipt."
            )
        rows.append(row)
    recovered = {
        (city, theme, query)
        for row in rows
        if row.get("status") == "complete"
        and isinstance(row.get("leads"), list)
        and row["leads"]
        and isinstance(city := row.get("city"), str)
        and isinstance(theme := row.get("theme"), str)
        and isinstance(query := row.get("query"), str)
    }
    selected: dict[str, EvidenceSearch] = {}
    for row in rows:
        if (
            row.get("provider") == "bing_news_rss"
            or row.get("status") not in ELIGIBLE_STATUSES
        ):
            continue
        city, theme, query = (row.get(field) for field in ("city", "theme", "query"))
        if (
            not isinstance(city, str)
            or city not in CITY_NAMES
            or not isinstance(theme, str)
        ):
            raise ValueError("Deferred receipt contains an invalid city or theme.")
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= QUERY_LIMIT:
            raise ValueError("Deferred receipt contains an invalid query.")
        if (city, theme, query) in recovered:
            continue
        section = "plans" if theme in PLAN_THEMES else "top10"
        selected.setdefault(city, EvidenceSearch(city, section, query))
    return list(selected.values())


def run_fallback(
    destination: Path, *, requests: list[EvidenceSearch], execute: bool
) -> None:
    """Save the plan and hold incomplete attempts for review before another run."""
    destination.mkdir(mode=0o700)
    plan = [
        {"city": request.city, "section": request.section, "query": request.query}
        for request in requests
    ]
    (destination / "plan.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    if execute:
        for request in requests:
            write_receipt(destination / f"{request.city}.json", request=request)


def main() -> None:
    """Plan fallback offline or run it on the canonical rollout accounting host."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=MAX_FALLBACK_SEARCHES)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.limit <= MAX_FALLBACK_SEARCHES:
        parser.error(f"--limit must be between 1 and {MAX_FALLBACK_SEARCHES}")
    try:
        queries = deferred_queries(args.receipt.read_text(encoding="utf-8"))
        run_fallback(
            args.output_dir, requests=queries[: args.limit], execute=args.execute
        )
    except psycopg.Error:
        parser.exit(
            2,
            "The canonical rollout accounting database could not record the request.\n",
        )
    except (OSError, ProviderDisabled, TypeError, ValueError) as error:
        parser.exit(
            2,
            f"Discover fallback stopped ({error}). Review the receipt before retrying.\n",
        )


if __name__ == "__main__":
    main()
