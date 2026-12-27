"""Verify live Wikimedia Commons rights on the exact original file page."""

from __future__ import annotations

from urllib.parse import SplitResult, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

from trending.live_discovery_commons import (
    THUMB_HOST,
    UPLOAD_HOST,
    commercial_grants,
    license_url,
)
from trending.live_discovery_review import flickr_photo_matches_source

COMMONS_PAGE_LIMIT = 1_000_000
PUBLIC_DOMAIN_MARK = "https://creativecommons.org/publicdomain/mark/1.0"
SELF_RELEASE_TEMPLATE = "https://commons.wikimedia.org/wiki/Template:PD-self"


def stored_upload(image: SplitResult) -> str | None:
    """Resolve a Commons upload or thumbnail to its underlying storage path."""
    path = unquote(image.path).split("/")
    if image.scheme != "https" or path[:3] != ["", "wikipedia", "commons"]:
        return None
    if image.netloc == UPLOAD_HOST and len(path) == 6:
        return "/".join(path)
    if (
        image.netloc in {THUMB_HOST, UPLOAD_HOST}
        and len(path) == 8
        and path[3] == "thumb"
    ):
        return "/".join(path[:3] + path[4:7])
    return None


def matches_file(soup: BeautifulSoup, *, source_url: str, image: SplitResult) -> bool:
    """Match Wikimedia storage paths or the Flickr link of an imported photo."""
    if image.netloc == "live.staticflickr.com":
        return any(
            isinstance(href := link.get("href"), str)
            and flickr_photo_matches_source(urlsplit(urljoin(source_url, href)), image)
            for link in soup.select('a[href*="flickr.com/photos/"]')
        )
    original = soup.select_one(".fullImageLink a[href]")
    href = original.get("href") if original is not None else None
    display_path = stored_upload(image)
    return (
        isinstance(href, str)
        and display_path is not None
        and display_path == stored_upload(urlsplit(urljoin(source_url, href)))
    )


def is_public_domain_release(soup: BeautifulSoup, *, marker: str) -> bool:
    """Require an explicit public-domain release by the named photographer."""
    public_domain = any(
        node.get_text(" ", strip=True) == "Public domain"
        for node in soup.select(".licensetpl .licensetpl_short")
    )
    if not public_domain:
        return False
    if soup.select_one('#catlinks a[href="/wiki/Category:PD-self"]') is not None:
        return True
    return marker == PUBLIC_DOMAIN_MARK and (
        soup.select_one('#catlinks a[href="/wiki/Category:PD-user"]') is not None
    )


def commons_grant_matches(
    *, payload: bytes, source_url: str, image_url: str, reviewed_license: str
) -> bool:
    """Accept the audited version of a grant only when the original still lists it."""
    soup = BeautifulSoup(payload, "html.parser")
    creator = soup.select_one("#fileinfotpl_aut + td")
    if creator is None or not creator.get_text(" ", strip=True):
        return False
    try:
        if not matches_file(soup, source_url=source_url, image=urlsplit(image_url)):
            return False
        marker = reviewed_license.rstrip("/")
        if marker in {PUBLIC_DOMAIN_MARK, SELF_RELEASE_TEMPLATE}:
            return is_public_domain_release(soup, marker=marker)
        grant = license_url(reviewed_license)
        return grant is not None and grant in commercial_grants(soup, source=source_url)
    except ValueError:
        return False
