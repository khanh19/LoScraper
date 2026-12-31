"""Read the live reuse notice for a publisher-provided YouTube still."""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from trending.live_discovery_review import youtube_video_id

YOUTUBE_GRANT_HOST = "www.youtube.com"
YOUTUBE_WATCH_LIMIT = 2_000_000
YOUTUBE_REUSE_LICENSE = "https://creativecommons.org/licenses/by/4.0/"
LICENSE_CONTAINER = re.compile(r'"metadataRowContainerRenderer"\s*:\s*')
REUSE_NOTICE = "Creative Commons Attribution license (reuse allowed)"


def watch_url(source: str) -> str | None:
    """Resolve an exact watch page without following an embed or share redirect."""
    try:
        identifier = youtube_video_id(urlsplit(source))
    except ValueError:
        return None
    if identifier is None:
        return None
    return f"https://{YOUTUBE_GRANT_HOST}/watch?v={identifier}&hl=en"


def first_run_text(value: object) -> object:
    """Read the first labeled text segment of a video metadata field."""
    runs = value.get("runs") if isinstance(value, dict) else None
    if isinstance(runs, list) and runs and isinstance(runs[0], dict):
        return runs[0].get("text")
    return None


def published_reuse_notice(rows: object) -> bool:
    """Look for the license label in YouTube's structured metadata rows."""
    if not isinstance(rows, list):
        return False
    for wrapper in rows:
        row = wrapper.get("metadataRowRenderer") if isinstance(wrapper, dict) else None
        if not isinstance(row, dict) or first_run_text(row.get("title")) != "License":
            continue
        values = row.get("contents")
        return isinstance(values, list) and any(
            first_run_text(value) == REUSE_NOTICE for value in values
        )
    return False


def youtube_grant_matches(payload: bytes, *, source_url: str) -> bool:
    """Check the exact video page, named uploader and license supplied by YouTube."""
    text = payload.decode("utf-8", errors="replace")
    soup = BeautifulSoup(text, "html.parser")
    canonical = soup.select_one('link[rel="canonical"][href]')
    author = soup.select_one('span[itemprop="author"] link[itemprop="name"][content]')
    address = canonical.get("href") if canonical is not None else None
    credit = author.get("content") if author is not None else None
    if (
        not isinstance(address, str)
        or watch_url(address) != source_url
        or not isinstance(credit, str)
        or not credit.strip()
    ):
        return False
    decoder = json.JSONDecoder()
    for match in LICENSE_CONTAINER.finditer(text):
        try:
            record, _ = decoder.raw_decode(text, match.end())
        except ValueError:
            continue
        if isinstance(record, dict) and published_reuse_notice(record.get("rows")):
            return True
    return False
