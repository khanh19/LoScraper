"""Inspect a public Discover snapshot without querying Google or modifying catalog data."""

import argparse
import csv
import hashlib
import json
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from io import BytesIO
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import requests
from PIL import Image

MAX_SIZE = 12_000_000
MAX_PIXELS = 32_000_000
CITIES = ("hcmc", "hanoi", "danang")
ILLUSTRATION = re.compile("illustrati|ảnh minh họa", re.IGNORECASE)
Status = Literal["ok", "unavailable", "blocked", "invalid", "deferred", "missing"]


@dataclass(frozen=True)
class Asset:
    """Track exact and perceptually similar content independently of its URL."""

    status: Status
    digest: str = ""
    difference_hash: str = ""
    dimensions: str = ""


@dataclass(frozen=True)
class Card:
    """Identify one placement, even if the same branch occurs in many lists."""

    city: str
    slug: str
    title: str
    english: str
    surface: str
    rank: int
    place_id: str
    name: str
    address: str
    url: str
    provider: str
    credit: str
    source: str


def fingerprint(data: bytes) -> Asset:
    """Horizontal brightness changes help spot resized copies across different sources."""
    with Image.open(BytesIO(data)) as image:
        if image.width * image.height > MAX_PIXELS:
            return Asset("invalid")
        image.load()
        small = image.convert("L").resize((9, 8)).tobytes()
        bits = "".join(
            "1" if small[y * 9 + x] > small[y * 9 + x + 1] else "0"
            for y in range(8)
            for x in range(8)
        )
        return Asset(
            "ok",
            hashlib.sha256(data).hexdigest(),
            f"{int(bits, 2):016x}",
            f"{image.width}x{image.height}",
        )


def download(url: str, hosts: set[str], folder: Path) -> Asset:
    """Restrict requests to approved public hosts, including redirect destinations."""
    origin = urlsplit(url)
    if origin.scheme != "https" or origin.netloc not in hosts:
        return Asset("blocked")
    try:
        with requests.get(
            url,
            stream=True,
            allow_redirects=False,
            timeout=18,
            headers={"User-Agent": "LoDiscover/1.0 (photo review)"},
        ) as response:
            if response.status_code != 200:
                return Asset("unavailable")
            buf = bytearray()
            for chunk in response.iter_content(65536):
                buf.extend(chunk)
                if len(buf) > MAX_SIZE:
                    return Asset("invalid")
        result = fingerprint(bytes(buf))
        if result.digest:
            (folder / result.digest).write_bytes(buf)
        return result
    except (
        requests.RequestException,
        OSError,
        ValueError,
        Image.DecompressionBombError,
    ):
        return Asset("unavailable")


def obj(value: object) -> dict[str, object]:
    """Reject unexpected API shapes instead of reporting an empty city as a success."""
    if not isinstance(value, dict):
        raise TypeError("Expected a JSON object")
    return {str(k): v for k, v in value.items()}


def rows(value: object) -> list[dict[str, object]]:
    """Require a collection to be present in every snapshot."""
    if not isinstance(value, list):
        raise TypeError("Missing list in catalog")
    return [obj(item) for item in value]


def placement(
    *, city: str, group: dict[str, object], rank: int, venue: dict[str, object]
) -> Card:
    """Apply only explicit illustration fields when the matching direct photo is absent."""
    slug = str(group.get("slug") or group["category"])
    label = "reviewed_cover" if group.get("cover_photo") else "inferred_cover"
    fallback = venue.get("illustration") if rank else group.get("cover_illustration")
    direct = venue.get("image_url") and not ILLUSTRATION.search(
        str(venue.get("photo_credit"))
    )
    if fallback and not direct:
        art = obj(fallback)
        venue = {
            **venue,
            "image_url": art["image_url"],
            "photo_provider": "illustration",
            "photo_credit": art["credit"],
            "photo_source_url": art["source_url"],
        }
        label = "illustrative_cover"
    return Card(
        city,
        slug,
        str(group.get("title") or slug),
        str(group.get("title_en") or ""),
        "venue" if rank else label,
        rank,
        str(venue.get("place_id") or ""),
        str(venue.get("name") or ""),
        str(venue.get("address") or ""),
        str(venue.get("image_url") or ""),
        str(venue.get("photo_provider") or ""),
        str(venue.get("photo_credit") or ""),
        str(venue.get("photo_source_url") or ""),
    )


def placements(city: str, data: dict[str, object]) -> list[Card]:
    """The legacy cover and detail hero share the first venue unless explicitly set."""
    result: list[Card] = []
    for group in rows(data["themes"]) + rows(data["lists"]):
        venues = rows(group["venues"])
        cover = group.get("cover_photo")
        hero = (
            obj(cover)
            if cover
            else (venues[0] if venues and not group.get("cover_illustration") else {})
        )
        for rank, venue in enumerate([hero, *venues]):
            result.append(placement(city=city, group=group, rank=rank, venue=venue))
    return result


def collect(folder: Path, hosts: set[str], urls: list[str]) -> dict[str, Asset]:
    """Download each direct asset once per snapshot and replay offline."""
    folder.mkdir(exist_ok=True)
    index = folder / "index.json"
    if index.exists():
        cached = obj(json.loads(index.read_text()))
        if sorted(cached) != urls:
            raise ValueError("Use a new folder for a changed snapshot")
        return {url: restore(obj(item), folder) for url, item in cached.items()}
    with ThreadPoolExecutor(4) as pool:
        assets = dict(
            zip(
                urls,
                pool.map(lambda url: download(url, hosts, folder), urls),
                strict=True,
            )
        )
    index.write_text(json.dumps({k: asdict(v) for k, v in assets.items()}, indent=2))
    return assets


def restore(record: dict[str, object], folder: Path) -> Asset:
    """Refuse to certify stale or changed cache bytes on replay."""
    digest = str(record["digest"])
    if record["status"] == "ok" and re.fullmatch("[0-9a-f]{64}", digest):
        asset = fingerprint((folder / digest).read_bytes())
        if asset.digest == digest:
            return asset
        raise ValueError("Asset checksum mismatch")
    if record["status"] == "blocked":
        return Asset("blocked")
    if record["status"] == "invalid":
        return Asset("invalid")
    return Asset("unavailable")


def near_duplicates(assets: dict[str, Asset]) -> set[str]:
    """Flag lookalikes for review without assuming two branches are identical."""
    hashes = {a.digest: int(a.difference_hash, 16) for a in assets.values() if a.digest}
    return {
        a
        for a, x in hashes.items()
        for b, y in hashes.items()
        if a != b and (x ^ y).bit_count() <= 4
    }


def theme_check(card: Card, rules: dict[str, str]) -> str:
    """Triage multilingual subject mismatches. A credit match alone cannot clear a photo."""
    if not card.url:
        return "no_direct_asset"
    subject = f"{card.title} {card.english}".casefold()
    for phrase, pattern in rules.items():
        if phrase.casefold() in subject:
            if re.search(pattern, card.credit, re.IGNORECASE):
                return "subject_hint"
            if card.provider == "illustration" or ILLUSTRATION.search(card.credit):
                return "check_mismatch"
            return "check_branch_and_subject"
    return "visual_review"


def safe_cell(value: str) -> str:
    """Avoid evaluating remote strings as formulas in a spreadsheet."""
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def report(
    *, folder: Path, cards: list[Card], assets: dict[str, Asset], rules: dict[str, str]
) -> None:
    """Keep identical content across multiple themes visible to the reviewer."""
    owners: dict[str, set[str]] = defaultdict(set)
    for card in cards:
        if card.url:
            owners[assets[card.url].digest].add(card.place_id)
    similar = near_duplicates(assets)
    with (folder / "audit.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                *Card.__annotations__,
                *Asset.__annotations__,
                "illustration",
                "multiple_branches",
                "similar",
                "needs_attribution",
                "subject_review",
            ]
        )
        for card in cards:
            absent = Asset("deferred" if card.provider == "google_maps" else "missing")
            asset = assets.get(card.url, absent)
            writer.writerow(
                [
                    *(
                        safe_cell(v) if isinstance(v, str) else v
                        for v in asdict(card).values()
                    ),
                    *asdict(asset).values(),
                    card.provider == "illustration"
                    or bool(ILLUSTRATION.search(card.credit)),
                    bool(asset.digest and len(owners[asset.digest]) > 1),
                    asset.digest in similar,
                    not card.source.startswith("https://") or not card.credit.strip(),
                    theme_check(card, rules),
                ]
            )


def snapshot(folder: Path, origin: str) -> None:
    """Keep the original city responses immutable for offline replays."""
    if urlsplit(origin).scheme != "https":
        raise ValueError("Use the HTTPS Discover origin")
    folder.mkdir(parents=True, exist_ok=False)
    for city in CITIES:
        response = requests.get(
            f"{origin.rstrip('/')}/discover/top-area",
            params={"city_slug": city},
            allow_redirects=False,
            timeout=30,
        )
        response.raise_for_status()
        if not rows(obj(response.json()).get("themes")):
            raise ValueError(f"Empty themed catalog for {city}")
        (folder / f"{city}.json").write_bytes(response.content)


def main() -> None:
    """Audit saved city responses with an explicit network allowlist."""
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--host", action="append", default=[])
    parser.add_argument(
        "--origin", help="Fetch into a fresh directory. Omit to replay."
    )
    parser.add_argument(
        "--rules", type=Path, help="JSON of title phrases and credit patterns"
    )
    args = parser.parse_args()
    folder = Path(args.directory)
    if args.origin:
        snapshot(folder, args.origin)
    rules = (
        {k: str(v) for k, v in obj(json.loads(args.rules.read_text())).items()}
        if args.rules
        else {}
    )
    cards = []
    for city in CITIES:
        catalog = obj(json.loads((folder / f"{city}.json").read_text()))
        cards.extend(placements(city, catalog))
    urls = sorted({c.url for c in cards if c.url})
    assets = collect(folder / "assets", set(args.host), urls)
    report(folder=folder, cards=cards, assets=assets, rules=rules)
    print(
        f"{len(cards)} placements, {len(urls)} direct URLs, {sum(a.status == 'ok' for a in assets.values())} decoded"
    )


if __name__ == "__main__":
    main()
