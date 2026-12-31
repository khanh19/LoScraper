"""Find original Commons file pages by venue name, category or coordinates."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import requests

from trending.providers import ProviderDisabled

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
COMMONS_REST_SEARCH = "https://commons.wikimedia.org/w/rest.php/v1/search/page"
FILE_PAGE = "https://commons.wikimedia.org/wiki/"
RESULT_LIMIT = 15
CATEGORY_FILE_LIMIT = 75
NEARBY_RADIUS_METERS = 90
QUERY_LIMIT = 160
PHOTO_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")
SearchEngine = Literal["action", "rest", "category", "nearby"]


@dataclass(frozen=True)
class PhotoLead:
    """Record the original file link without assuming the pictured subject."""

    title: str
    source: str


def action_file_leads(payload: object, *, result_key: str) -> list[PhotoLead]:
    """Read only file-namespace hits from an Action API list response."""
    if not isinstance(payload, dict):
        raise TypeError("Commons returned an invalid search response.")
    error = payload.get("error")
    if isinstance(error, dict) and isinstance(code := error.get("code"), str):
        raise ProviderDisabled(f"Commons search was unavailable ({code[:80]}).")
    results = payload.get("query")
    if not isinstance(results, dict) or not isinstance(
        rows := results.get(result_key), list
    ):
        raise TypeError(f"Commons did not return its expected {result_key} list.")
    return photo_links(
        [
            row.get("title")
            for row in rows
            if isinstance(row, dict) and row.get("ns") == 6
        ]
    )


def file_leads(payload: object) -> list[PhotoLead]:
    """Accept only file namespace search hits and preserve provider order."""
    return action_file_leads(payload, result_key="search")


def rest_file_leads(payload: object) -> list[PhotoLead]:
    """Keep photograph links from a REST search across Commons namespaces."""
    if not isinstance(payload, dict) or not isinstance(
        pages := payload.get("pages"), list
    ):
        raise TypeError("Commons REST did not return its expected page list.")
    return photo_links([row.get("title") for row in pages if isinstance(row, dict)])


def photo_links(titles: list[object]) -> list[PhotoLead]:
    """Keep only supported Commons image files in provider order."""
    leads = []
    seen: set[str] = set()
    for title in titles:
        if not isinstance(title, str) or not title.startswith("File:"):
            continue
        key = title.replace(" ", "_")
        if key in seen or not key.lower().endswith(PHOTO_SUFFIXES):
            continue
        seen.add(key)
        leads.append(PhotoLead(title, FILE_PAGE + quote(key, safe=":")))
    return leads


def nearby_search_params(terms: str) -> dict[str, str]:
    """Use a confirmed venue pin to retrieve one block of geotagged files."""
    error_message = "Supply latitude,longitude in decimal degrees for nearby search."
    try:
        latitude, longitude = (float(value) for value in terms.split(","))
    except ValueError as error:
        raise ValueError(error_message) from error
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise ValueError(error_message)
    return {
        "action": "query",
        "list": "geosearch",
        "gscoord": f"{latitude}|{longitude}",
        "gsradius": str(NEARBY_RADIUS_METERS),
        "gsnamespace": "6",
        "gslimit": str(RESULT_LIMIT),
        "format": "json",
    }


def search_photos(query: str, *, engine: SearchEngine = "action") -> list[PhotoLead]:
    """Query one public Commons endpoint without falling back on a throttle."""
    terms = query.strip()
    if (
        not 1 <= len(terms) <= QUERY_LIMIT
        or '"' in terms
        or any(ord(character) < 32 for character in terms)
    ):
        raise ValueError(
            f"Supply an unquoted place name of up to {QUERY_LIMIT} characters."
        )
    if engine == "rest":
        endpoint = COMMONS_REST_SEARCH
        params = {"q": terms, "limit": str(RESULT_LIMIT)}
    elif engine == "nearby":
        endpoint = COMMONS_API
        params = nearby_search_params(terms)
    elif engine == "category":
        endpoint = COMMONS_API
        params = {
            "action": "query",
            "list": "categorymembers",
            "cmtitle": f"Category:{terms.removeprefix('Category:')}",
            "cmtype": "file",
            "cmlimit": str(CATEGORY_FILE_LIMIT),
            "format": "json",
        }
    else:
        endpoint = COMMONS_API
        params = {
            "action": "query",
            "list": "search",
            "srnamespace": "6",
            "srprop": "",
            "srsearch": f'"{terms}"',
            "srlimit": str(RESULT_LIMIT),
            "format": "json",
        }
    with requests.get(
        endpoint,
        params=params,
        headers={"User-Agent": "LoDiscoveryBot/1.0 (+https://www.lodiscover.com/)"},
        timeout=(8, 12),
    ) as response:
        response.raise_for_status()
        payload = response.json()
    if engine == "rest":
        return rest_file_leads(payload)
    if engine == "category":
        return action_file_leads(payload, result_key="categorymembers")
    if engine == "nearby":
        return action_file_leads(payload, result_key="geosearch")
    return file_leads(payload)


def main() -> None:
    """Write original file-page leads for later rights and subject review."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--engine",
        choices=("action", "rest", "category", "nearby"),
        default="action",
        help="Choose exact phrase, REST keywords, Commons category, or latitude,longitude.",
    )
    args = parser.parse_args()
    try:
        with args.output.open("x", encoding="utf-8") as output:
            try:
                leads = search_photos(args.query, engine=args.engine)
            except (ProviderDisabled, TypeError, ValueError, requests.RequestException):
                json.dump(
                    {
                        "status": "held_commons_search",
                        "query": args.query,
                        "engine": args.engine,
                    },
                    output,
                    ensure_ascii=False,
                )
                output.write("\n")
                raise
            json.dump(
                {
                    "status": "unverified_photo_leads",
                    "query": args.query,
                    "engine": args.engine,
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
