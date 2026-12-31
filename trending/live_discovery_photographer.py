"""Validate display assets from a photographer who publishes image-level grants."""

from __future__ import annotations

import json
import re
from urllib.parse import SplitResult, urljoin, urlsplit

from bs4 import BeautifulSoup

PHOTOGRAPHER_HOST = "foto.wuestenigel.com"
PHOTOGRAPHER_LICENSE = "https://creativecommons.org/licenses/by/2.0/"
PUBLISHER_DEED = f"https://{PHOTOGRAPHER_HOST}/licenses/by/2.0/deed.de"
PHOTO_PAGE = re.compile(r"/([a-z0-9]+(?:-[a-z0-9]+)*)/")


def matches_photographer_photo(source: SplitResult, image: SplitResult) -> bool:
    """Pin the published preview to its exact original image page slug."""
    for url in (source, image):
        if (
            url.scheme != "https"
            or url.netloc != PHOTOGRAPHER_HOST
            or url.query
            or url.fragment
        ):
            return False
    page = PHOTO_PAGE.fullmatch(source.path)
    return page is not None and image.path == f"/photos/preview/{page[1]}.webp"


def photographer_grant_matches(
    payload: bytes, *, source_url: str, image_url: str
) -> bool:
    """Require the live original to identify the image, credit and reuse grant."""
    if not matches_photographer_photo(urlsplit(source_url), urlsplit(image_url)):
        return False
    for script in BeautifulSoup(payload, "html.parser").select(
        'script[type="application/ld+json"]'
    ):
        try:
            record = json.loads(script.get_text())
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("@type") != "ImageObject":
            continue
        content = record.get("contentUrl")
        credit = record.get("creditText")
        if (
            isinstance(content, str)
            and urljoin(source_url, content) == image_url
            and record.get("acquireLicensePage") == source_url
            and record.get("license") == PUBLISHER_DEED
            and isinstance(credit, str)
            and credit.strip()
        ):
            return True
    return False
