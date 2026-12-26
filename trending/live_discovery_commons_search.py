"""Find original Commons file-page leads for an exact venue name."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import quote

import requests

from trending.providers import ProviderDisabled

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
FILE_PAGE = "https://commons.wikimedia.org/wiki/"
RESULT_LIMIT = 15
QUERY_LIMIT = 160


@dataclass(frozen=True)
class PhotoLead:
    """Record the original file link without assuming the pictured subject."""

    title: str
    source: str


def file_leads(payload: object) -> list[PhotoLead]:
    """Accept only file namespace search hits and preserve provider order."""
    if not isinstance(payload, dict):
        raise TypeError("Commons returned an invalid search response.")
    error = payload.get("error")
    if isinstance(error, dict) and isinstance(code := error.get("code"), str):
        raise ProviderDisabled(f"Commons search was unavailable ({code[:80]}).")
    results = payload.get("query")
    if not isinstance(results, dict) or not isinstance(results.get("search"), list):
        raise TypeError("Commons did not return its expected search list.")
    leads = []
    seen: set[str] = set()
    for row in results["search"]:
        if not isinstance(row, dict) or row.get("ns") != 6:
            continue
        title = row.get("title")
        if not isinstance(title, str) or not title.startswith("File:") or title in seen:
            continue
        seen.add(title)
        source = FILE_PAGE + quote(title.replace(" ", "_"), safe=":")
        leads.append(PhotoLead(title, source))
    return leads


def search_photos(query: str) -> list[PhotoLead]:
    """Ask the public Commons API for an exact phrase in the file namespace."""
    terms = query.strip()
    if (
        not 1 <= len(terms) <= QUERY_LIMIT
        or '"' in terms
        or any(ord(character) < 32 for character in terms)
    ):
        raise ValueError(
            f"Supply an unquoted place name of up to {QUERY_LIMIT} characters."
        )
    with requests.get(
        COMMONS_API,
        params={
            "action": "query",
            "list": "search",
            "srnamespace": "6",
            "srprop": "",
            "srsearch": f'"{terms}"',
            "srlimit": str(RESULT_LIMIT),
            "format": "json",
        },
        headers={"User-Agent": "LoDiscoveryBot/1.0 (+https://www.lodiscover.com/)"},
        timeout=(8, 12),
    ) as response:
        response.raise_for_status()
        return file_leads(response.json())


def main() -> None:
    """Write original file-page leads for later rights and subject review."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        with args.output.open("x", encoding="utf-8") as output:
            try:
                leads = search_photos(args.query)
            except (ProviderDisabled, TypeError, ValueError, requests.RequestException):
                json.dump(
                    {"status": "held_commons_search", "query": args.query},
                    output,
                    ensure_ascii=False,
                )
                output.write("\n")
                raise
            json.dump(
                {
                    "status": "unverified_photo_leads",
                    "query": args.query,
                    "leads": [asdict(lead) for lead in leads],
                },
                output,
                ensure_ascii=False,
                indent=2,
            )
            output.write("\n")
    except (
        OSError,
        ProviderDisabled,
        TypeError,
        ValueError,
        requests.RequestException,
    ) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
