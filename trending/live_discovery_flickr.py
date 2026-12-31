"""Verify a Flickr display asset against its original public license record."""

from __future__ import annotations

import json
from collections.abc import Iterator
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from trending.live_discovery_commons import license_url
from trending.live_discovery_review import flickr_photo_matches_source

FLICKR_PAGE_HOSTS = frozenset({"flickr.com", "www.flickr.com"})
FLICKR_PAGE_LIMIT = 1_000_000


def image_records(payload: bytes) -> Iterator[dict[str, object]]:
    """Read Flickr's published image records without loading scripts or media."""
    soup = BeautifulSoup(payload, "html.parser")
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.get_text())
        except ValueError:
            continue
        graph = data.get("@graph") if isinstance(data, dict) else None
        if not isinstance(graph, list):
            continue
        for entry in graph:
            if isinstance(entry, dict) and entry.get("@type") == "ImageObject":
                yield entry


def flickr_grant_matches(
    payload: bytes, *, source_url: str, image_url: str, reviewed_license: str
) -> bool:
    """Require a credited original with the same display URL and reuse grant."""
    source, image = urlsplit(source_url), urlsplit(image_url)
    grant = license_url(reviewed_license)
    if grant is None or not flickr_photo_matches_source(source, image):
        return False
    for record in image_records(payload):
        original_page = record.get("acquireLicensePage")
        published_license = record.get("license")
        creator = record.get("creator")
        name = creator.get("name") if isinstance(creator, dict) else None
        if (
            record.get("contentUrl") == image_url
            and isinstance(original_page, str)
            and isinstance(published_license, str)
            and isinstance(name, str)
            and bool(name.strip())
        ):
            try:
                original = urlsplit(original_page)
                if (
                    original.scheme == "https"
                    and original.netloc in FLICKR_PAGE_HOSTS
                    and flickr_photo_matches_source(original, image)
                    and license_url(published_license) == grant
                ):
                    return True
            except ValueError:
                continue
    return False
