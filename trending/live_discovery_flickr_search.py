"""Find original Flickr photo pages without accepting search snippets as rights evidence."""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

import requests

from trending.providers import ProviderDisabled

SEARCH_URL = "https://www.flickr.com/search/"
RESULT_LIMIT = 25
QUERY_LIMIT = 160
RESPONSE_LIMIT = 2_000_000
# Flickr assigns separate IDs to the 2.0 and 4.0 licenses.
# https://www.flickr.com/services/api/flickr.photos.licenses.getInfo.html
INCLUDED_LICENSES = (4, 5, 9, 11, 12)  # CC BY, CC BY-SA, and CC0
MODEL_START = re.compile(r"\bmodelExport:\s*(?=\{)")
OWNER_ID = re.compile(r"[0-9]+@N[0-9]{2}")
PHOTO_ID = re.compile(r"[0-9]+")


@dataclass(frozen=True)
class FlickrLead:
    """Identify the source page to open for venue, creator and license verification."""

    title: str
    source: str


def search_model(payload: bytes) -> list[object]:
    """Read the current public search model without executing Flickr's scripts."""
    text = payload.decode("utf-8")
    start = MODEL_START.search(text)
    if start is None:
        raise ValueError("Flickr did not return its public photo search model.")
    data, _ = json.JSONDecoder().raw_decode(text, idx=start.end())
    try:
        rows = data["main"]["search-photos-lite-models"][0]["data"]["photos"]["data"][
            "_data"
        ]
    except (IndexError, KeyError, TypeError) as error:
        raise ValueError("Flickr did not return its public photo results.") from error
    if not isinstance(rows, list):
        raise TypeError("Flickr returned an unexpected photo result type.")
    return rows


def photo_lead(row: object) -> FlickrLead | None:
    """Use only known public owner and photo IDs to construct an original URL."""
    if not isinstance(row, dict) or not isinstance(data := row.get("data"), dict):
        return None
    owner, photo, license_id = (
        data.get("ownerNsid"),
        data.get("id"),
        data.get("license"),
    )
    if (
        not isinstance(owner, str)
        or not OWNER_ID.fullmatch(owner)
        or not isinstance(photo, str)
        or not PHOTO_ID.fullmatch(photo)
        or type(license_id) is not int
        or license_id not in INCLUDED_LICENSES
    ):
        return None
    title = data.get("title")
    label = " ".join(title.split())[:160] if isinstance(title, str) else ""
    return FlickrLead(
        title=label, source=f"https://www.flickr.com/photos/{owner}/{photo}/"
    )


def parse_photo_leads(payload: bytes) -> list[FlickrLead]:
    """Keep the first page of unique, potentially reusable photo originals."""
    results: dict[str, FlickrLead] = {}
    for row in search_model(payload)[:RESULT_LIMIT]:
        if lead := photo_lead(row):
            results.setdefault(lead.source, lead)
    return list(results.values())


def search_flickr(query: str) -> list[FlickrLead]:
    """Run a single bounded public search with no credentials or retries."""
    if not 1 <= len(query) <= QUERY_LIMIT or any(ord(char) < 32 for char in query):
        raise ValueError(f"Supply a venue query of up to {QUERY_LIMIT} characters.")
    with requests.get(
        SEARCH_URL,
        params={"text": query, "license": ",".join(map(str, INCLUDED_LICENSES))},
        headers={"User-Agent": "LoDiscoveryBot/1.0 (+https://www.lodiscover.com/)"},
        stream=True,
        allow_redirects=False,
        timeout=(8, 12),
    ) as response:
        if response.status_code != 200:
            raise ProviderDisabled(f"flickr_search_http_{response.status_code}")
        payload = bytearray()
        for chunk in response.iter_content(chunk_size=16_384):
            payload.extend(chunk)
            if len(payload) > RESPONSE_LIMIT:
                raise ProviderDisabled("flickr_search_response_too_large")
    return parse_photo_leads(bytes(payload))


def main() -> None:
    """Save leads or an explicit provider hold for the exact requested query."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    query = args.query.strip()
    try:
        with args.output.open("x", encoding="utf-8") as output:
            try:
                leads = search_flickr(query)
            except (
                ProviderDisabled,
                TypeError,
                ValueError,
                requests.RequestException,
            ) as error:
                json.dump(
                    {
                        "status": "held_flickr_search",
                        "query": query,
                        "reason": str(error),
                    },
                    output,
                    ensure_ascii=False,
                )
                output.write("\n")
                raise
            json.dump(
                {
                    "status": "unverified_photo_leads",
                    "query": query,
                    "provider": "flickr",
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
