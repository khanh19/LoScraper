"""Capture open image license evidence and decodable bytes from Wikimedia Commons."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict, dataclass
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from PIL import Image

from trending.http import FetchError, PublicClient

COMMONS_HOST = "commons.wikimedia.org"
UPLOAD_HOST = "upload.wikimedia.org"
THUMB_HOST = "thumb.wikimedia.org"
BYTE_LIMIT = 8_000_000
PHOTO_WIDTH = 960
PHOTO_FORMATS = ("JPEG", "PNG", "WEBP")
OPEN_LICENSES = {
    f"/licenses/{family}/{version}"
    for family in ("by", "by-sa")
    for version in ("1.0", "2.0", "2.5", "3.0", "4.0")
} | {"/publicdomain/zero/1.0"}


@dataclass(frozen=True)
class CommonsFile:
    """Bind a source file description to its creator and commercial reuse grant."""

    source: str
    photo_url: str
    credit: str
    license: str
    description: str


def license_url(value: str) -> str | None:
    """Normalize only license families allowing commercial reuse."""
    parts = urlsplit(value)
    path = parts.path.rstrip("/").removesuffix("/legalcode")
    last = path.rsplit("/", 1)[-1]
    if last == "deed" or last.startswith("deed."):
        path = path.rsplit("/", 1)[0]
    if (
        parts.scheme not in {"http", "https"}
        or parts.netloc != "creativecommons.org"
        or path not in OPEN_LICENSES
    ):
        return None
    return f"https://creativecommons.org{path}/"


def reviewed_thumbnail(original: str) -> str:
    """Derive a usable display file from the publisher's exact upload path."""
    parts = urlsplit(original)
    file = parts.path.split("/")
    if (
        parts.scheme != "https"
        or parts.netloc != UPLOAD_HOST
        or len(file) != 6
        or file[1:3] != ["wikipedia", "commons"]
        or not file[-1].lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
    ):
        raise ValueError("Expected a direct Commons photograph.")
    return f"https://{THUMB_HOST}/wikipedia/commons/thumb/{'/'.join(file[3:])}/{PHOTO_WIDTH}px-{file[-1]}"


def commercial_grants(soup: BeautifulSoup, *, source: str) -> list[str]:
    """Read commercial licenses from the file's own license boxes."""
    grants = []
    for tag in soup.select(".licensetpl a[href]"):
        href = tag.get("href")
        if isinstance(href, str) and (allowed := license_url(urljoin(source, href))):
            grants.append(allowed)
    return grants


def read_file(soup: BeautifulSoup, *, source: str) -> CommonsFile:
    """Read structured file credit and explicit reuse license from the file page."""
    original = soup.select_one(".fullImageLink a[href]")
    creator = soup.select_one("#fileinfotpl_aut + td")
    description = soup.select_one("#fileinfotpl_desc + td")
    if original is None or creator is None:
        raise ValueError("Commons file lacks an original image or creator credit.")
    licenses = commercial_grants(soup, source=source)
    href = original.get("href")
    name = creator.get_text(" ", strip=True)
    if not isinstance(href, str) or not name or not licenses:
        raise ValueError(
            "Commons file needs a public image and explicit commercial reuse license."
        )
    return CommonsFile(
        source,
        reviewed_thumbnail(urljoin(source, href)),
        name,
        licenses[0],
        description.get_text(" ", strip=True) if description is not None else "",
    )


def fetch_photo(url: str, *, byte_limit: int = BYTE_LIMIT) -> bytes:
    """Read bounded bytes from the caller's reviewed URL without following redirects."""
    headers = {"User-Agent": "LoDiscoveryBot/1.0 (+https://www.lodiscover.com/)"}
    try:
        return _download_photo(url, byte_limit=byte_limit, headers=headers)
    except FetchError as error:
        if (
            urlsplit(url).netloc != "live.staticflickr.com"
            or str(error) != "photo_http_403"
        ):
            raise
    # Some public Flickr photos work only with the uncompressed representation.
    return _download_photo(
        url, byte_limit=byte_limit, headers={**headers, "Accept-Encoding": "identity"}
    )


def _download_photo(url: str, *, byte_limit: int, headers: dict[str, str]) -> bytes:
    """Bound the response bytes before decoding or caching the reviewed asset."""
    with requests.get(
        url, allow_redirects=False, stream=True, timeout=(8, 15), headers=headers
    ) as response:
        if response.status_code != 200:
            raise FetchError(f"photo_http_{response.status_code}")
        photo = bytearray()
        for chunk in response.iter_content(65536):
            photo.extend(chunk)
            if len(photo) > byte_limit:
                raise FetchError("photo_too_large")
    return bytes(photo)


def cache_photo(destination: Path, photo: bytes) -> None:
    """Make complete digest-keyed bytes visible to parallel workers at once."""
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(photo)
            output.close()
            try:
                destination.hardlink_to(temporary)
            except FileExistsError:
                if destination.read_bytes() != photo:
                    raise ValueError("Cached bytes differ from the downloaded image.")
        finally:
            temporary.unlink()


def save_review(file: CommonsFile, *, cache: Path, receipt: Path) -> None:
    """Confirm that bytes decode and save them for exact-venue visual review."""
    photo = fetch_photo(file.photo_url)
    with Image.open(BytesIO(photo), formats=PHOTO_FORMATS) as image:
        image.load()
        dimensions = image.size
    digest = hashlib.sha256(photo).hexdigest()
    cache_photo(cache / digest, photo)
    evidence = {
        **asdict(file),
        "photo_sha256": digest,
        "dimensions": dimensions,
        "status": "pending_exact_venue_visual_review",
    }
    with receipt.open("x", encoding="utf-8") as output:
        json.dump(evidence, output, ensure_ascii=False, indent=2)
        output.write("\n")


def main() -> None:
    """Fetch one public Commons file and capture rights evidence before review."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    client = PublicClient()
    try:
        parts = urlsplit(args.source)
        if (
            parts.scheme != "https"
            or parts.netloc != COMMONS_HOST
            or not parts.path.startswith("/wiki/File:")
        ):
            raise ValueError("Use the exact public Wikimedia Commons file page.")
        soup = client.get(args.source, {COMMONS_HOST})
        if not isinstance(soup, BeautifulSoup):
            raise FetchError("unsupported_content")
        save_review(
            read_file(soup, source=args.source), cache=args.cache, receipt=args.receipt
        )
    except (
        FetchError,
        OSError,
        ValueError,
        requests.RequestException,
        Image.DecompressionBombError,
    ) as error:
        parser.error(str(error))
    finally:
        client.close()


if __name__ == "__main__":
    main()
