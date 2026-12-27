"""Validate the contents of a proposed weekly Discover edition before review."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime
from ipaddress import ip_address
from pathlib import Path
from typing import Literal
from urllib.parse import SplitResult, parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

from PIL import Image

from trending.live_discovery_commons import (
    COMMONS_HOST,
    THUMB_HOST,
    UPLOAD_HOST,
    license_url,
)
from trending.live_discovery_panoramax import (
    PANORAMAX_IMAGE_HOSTS,
    PANORAMAX_LICENSE,
    PANORAMAX_SOURCE_HOST,
    matches_panoramax_item,
)
from trending.live_discovery_photographer import (
    PHOTOGRAPHER_HOST,
    PHOTOGRAPHER_LICENSE,
    matches_photographer_photo,
)
from trending.live_discovery_sample import CATALOG, CITY_NAMES
from trending.model import canonical

EditionKind = Literal["theme", "plan"]
PLAN_COUNT = 6
RANKED_VENUE_COUNT = 10
VENUE_REVIEW_DAYS = 30
MENTION_WINDOW_DAYS = 90
RECENT_MENTION_DAYS = 30
HEX_DIGEST = re.compile(r"[0-9a-f]{64}")
CLOCK_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
YOUTUBE_PHOTO_HOSTS = frozenset({"i.ytimg.com", "img.youtube.com"})
YOUTUBE_WATCH_HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com"})
YOUTUBE_SHORT_HOST = "youtu.be"
PHOTO_STORAGE_HOST = re.compile(r"[a-z0-9]{20}\.supabase\.co")
PHOTO_STORAGE_BUCKET = "discover-licensed"
PHOTO_STORAGE_PREFIX = f"/storage/v1/object/public/{PHOTO_STORAGE_BUCKET}/"


@dataclass(frozen=True)
class VenueEvidence:
    """Bind a verified place, current operating record, and exact photo together."""

    place_id: str
    city: str
    branch_source: str
    operating_source: str
    photo_source: str
    photo_license: str
    photo_url: str
    photo_sha256: str
    photo_original_url: str | None = None

    @property
    def original_image_url(self) -> str:
        """Locate the file named by the photographer's license record."""
        return self.photo_url if self.photo_original_url is None else self.photo_original_url


class ReviewedPhotoError(ValueError):
    """A venue photo failed source, rights, or cache verification."""


@dataclass(frozen=True)
class StopTiming:
    """Record a feasible local visit and its preceding travel allowance."""

    arrival: str
    visit_minutes: int
    travel_minutes: int
    travel_source: str | None = None
    day_offset: int = 0
    activity_type: str = ""
    note: str = ""


@dataclass(frozen=True)
class PlanAccessCheck:
    """Record whether the planned activity at an exact branch admits teens."""

    place_id: str
    source: str
    checked_on: str
    all_ages: bool


@dataclass(frozen=True)
class PlanTrendMention:
    """Bind a recent independent recommendation to a stop in the itinerary."""

    place_id: str
    source: str
    publisher_id: str
    published_on: str


@dataclass(frozen=True)
class PlanAudienceReview:
    """Capture the product review behind an all-ages Gen Z outing."""

    reviewer: str
    hook: str
    access: tuple[PlanAccessCheck, ...]
    mentions: tuple[PlanTrendMention, ...]


@dataclass(frozen=True)
class MenuPrice:
    """Document the reviewed price of a named dish at its exact branch."""

    dish: str
    amount_vnd: int
    source: str
    checked_on: str


@dataclass(frozen=True)
class Mention:
    """Bind a date and original URL to a reviewed independent publisher."""

    url: str
    publisher_id: str
    published_on: str


@dataclass(frozen=True)
class ThemeVenueCheck:
    """Record the review and corroboration for a ranked venue."""

    reviewed_on: str
    theme_evidence_url: str
    independent: bool
    mentions: tuple[Mention, ...]


@dataclass(frozen=True)
class ThemeRanking:
    """Freeze the rank date and supporting evidence by exact branch."""

    ranked_on: str
    venue_checks: dict[str, ThemeVenueCheck]


@dataclass(frozen=True, order=True)
class Rank:
    """Sort independent venues first, then by corroboration and freshness."""

    chain_penalty: int
    recent_publishers: int
    corroborating_publishers: int
    days_since_latest: int
    place_id: str


@dataclass(frozen=True)
class Edition:
    """Preserve the order a reviewer sees on the device."""

    kind: EditionKind
    key: str
    city: str
    venues: list[VenueEvidence]
    route_source: str | None = None
    title: str | None = None
    timings: tuple[StopTiming, ...] = ()
    subtitle: str = ""
    area: str = ""
    audience: PlanAudienceReview | None = None
    route_link: str | None = None
    menu_prices: dict[str, MenuPrice] | None = None
    theme_ranking: ThemeRanking | None = None


def edition_record(edition: Edition) -> dict[str, object]:
    """Omit fields that do not apply to the edition."""
    record = asdict(edition)
    for venue in record["venues"]:
        if venue["photo_original_url"] is None:
            del venue["photo_original_url"]
    if edition.menu_prices is None:
        del record["menu_prices"]
    if edition.theme_ranking is None:
        del record["theme_ranking"]
    return record


def public_https(value: str) -> bool:
    """Require a public HTTPS evidence address without embedded credentials."""
    if not isinstance(value, str):
        return False
    url = urlsplit(value)
    host = (url.hostname or "").rstrip(".")
    try:
        ip_address(host)
    except ValueError:
        return url.scheme == "https" and "." in host and not (
            url.username or url.password or host.endswith((".local", ".localhost", ".internal"))
        )
    return False


def reviewed_photo_license(venue: VenueEvidence) -> bool:
    """Validate supported reuse grants and require a file record for public domain."""
    normalized_license = license_url(venue.photo_license)
    source_host = urlsplit(venue.photo_source).hostname
    if source_host == PANORAMAX_SOURCE_HOST:
        return normalized_license == PANORAMAX_LICENSE
    if source_host == PHOTOGRAPHER_HOST:
        return normalized_license == PHOTOGRAPHER_LICENSE
    if normalized_license is not None:
        return True
    marker = venue.photo_license.rstrip("/")
    if marker not in {
        "https://creativecommons.org/publicdomain/mark/1.0",
        "https://commons.wikimedia.org/wiki/Template:PD-self",
    }:
        return False
    source = urlsplit(venue.photo_source)
    return source.netloc == "commons.wikimedia.org" and source.path.startswith("/wiki/File:")


def commons_display_file(image: SplitResult) -> str | None:
    """Read the original filename from a Commons upload or thumbnail path."""
    parts = unquote(image.path).split("/")
    if parts[:3] != ["", "wikipedia", "commons"]:
        return None
    if len(parts) == 6 and image.hostname == UPLOAD_HOST:
        return parts[-1]
    if len(parts) == 8 and parts[3] == "thumb":
        return parts[-2]
    return None


def flickr_photo_matches_source(source: SplitResult, image: SplitResult) -> bool:
    """Compare Flickr photo IDs, including old filenames imported to Commons."""
    display = re.fullmatch(
        r"/[0-9]+/([0-9]+)_[a-zA-Z0-9_]+\.[a-zA-Z0-9]+", image.path
    )
    if display is None:
        return False
    if source.hostname in {"flickr.com", "www.flickr.com"}:
        original = re.fullmatch(r"/photos/[^/]+/([0-9]+)/?", source.path)
    elif source.hostname == COMMONS_HOST and source.path.startswith("/wiki/File:"):
        original = re.search(r"\(([0-9]+)\)\.[a-zA-Z0-9]+$", unquote(source.path))
    else:
        return False
    return original is not None and original[1] == display[1]


def youtube_video_id(source: SplitResult) -> str | None:
    """Read the video ID from a single public watch, Shorts, or share URL."""
    if source.scheme != "https" or source.netloc != source.hostname:
        return None
    if source.hostname == YOUTUBE_SHORT_HOST:
        match = re.fullmatch(r"/([A-Za-z0-9_-]{11})/?", source.path)
        return match[1] if match is not None else None
    if source.hostname not in YOUTUBE_WATCH_HOSTS:
        return None
    if source.path == "/watch":
        values = parse_qs(source.query, keep_blank_values=True).get("v", [])
        return values[0] if len(values) == 1 else None
    match = re.fullmatch(r"/shorts/([A-Za-z0-9_-]{11})/?", source.path)
    return match[1] if match is not None else None


def youtube_photo_matches_source(
    source: SplitResult, image: SplitResult, *, mirrored: bool,
) -> bool:
    """Tie a thumbnail or a mirrored preview-frame derivative to one video."""
    video_id = youtube_video_id(source)
    thumbnail = re.fullmatch(
        r"/(?:vi|vi_webp)/([A-Za-z0-9_-]{11})/[A-Za-z0-9_-]+\.(?:jpg|webp)",
        image.path,
    )
    if thumbnail is not None:
        return thumbnail[1] == video_id
    if not mirrored or image.netloc != "i.ytimg.com" or image.query or image.fragment:
        return False
    sheet = re.fullmatch(
        r"/sb/([A-Za-z0-9_-]{11})/storyboard3_L[0-9]/M[0-9]+\.jpg",
        image.path,
    )
    return sheet is not None and sheet[1] == video_id


def photo_matches_source(venue: VenueEvidence) -> bool:
    """Cross-check display files against their original provider page."""
    source = urlsplit(venue.photo_source)
    delivery = urlsplit(venue.photo_url)
    if venue.photo_original_url is not None:
        if not public_https(venue.photo_original_url) or not matches_photo_storage(delivery, venue.photo_sha256):
            return False
    elif PHOTO_STORAGE_HOST.fullmatch(delivery.netloc) and delivery.path.startswith(PHOTO_STORAGE_PREFIX):
        return False
    image = urlsplit(venue.original_image_url)
    if venue.photo_original_url is not None and image.netloc != image.hostname:
        return False
    if image.hostname in {THUMB_HOST, UPLOAD_HOST}:
        if source.hostname != COMMONS_HOST or not source.path.startswith("/wiki/File:"):
            return False
        filename = unquote(source.path.removeprefix("/wiki/File:")).replace(" ", "_")
        return filename == commons_display_file(image)
    if image.hostname == "live.staticflickr.com":
        return flickr_photo_matches_source(source, image)
    if image.hostname in YOUTUBE_PHOTO_HOSTS:
        return youtube_photo_matches_source(
            source, image, mirrored=venue.photo_original_url is not None,
        )
    if image.hostname in PANORAMAX_IMAGE_HOSTS or source.hostname == PANORAMAX_SOURCE_HOST:
        return matches_panoramax_item(source, image)
    if PHOTOGRAPHER_HOST in (source.hostname, image.hostname):
        return matches_photographer_photo(source, image)
    return venue.photo_original_url is None and source.hostname not in YOUTUBE_WATCH_HOSTS and source.hostname not in {
        COMMONS_HOST, "flickr.com", "www.flickr.com", YOUTUBE_SHORT_HOST,
    }


def matches_photo_storage(delivery: SplitResult, digest: str) -> bool:
    """Accept only immutable digest-named objects in the dedicated public photo bucket."""
    return (
        delivery.scheme == "https"
        and PHOTO_STORAGE_HOST.fullmatch(delivery.netloc) is not None
        and not delivery.query and not delivery.fragment
        and isinstance(digest, str) and HEX_DIGEST.fullmatch(digest) is not None
        and delivery.path in {f"{PHOTO_STORAGE_PREFIX}{digest}.{extension}" for extension in ("jpg", "png", "webp")}
    )


def check_photo_evidence(venue: VenueEvidence) -> None:
    """Require a public original, reuse grant, matching display file and digest."""
    if not all(public_https(url) for url in (venue.photo_source, venue.photo_license, venue.photo_url)):
        raise ReviewedPhotoError(f"{venue.place_id} needs HTTPS photo and license evidence.")
    if not reviewed_photo_license(venue):
        raise ReviewedPhotoError(f"{venue.place_id} needs a supported commercial reuse license.")
    if not photo_matches_source(venue):
        raise ReviewedPhotoError(f"{venue.place_id} photo URL does not match its source file.")
    if not isinstance(venue.photo_sha256, str) or not HEX_DIGEST.fullmatch(venue.photo_sha256):
        raise ReviewedPhotoError(f"{venue.place_id} needs a verified photo digest.")


def check_venue(venue: VenueEvidence, *, city: str) -> None:
    """Reject missing identity, operating evidence, license, or photo bytes receipt."""
    if venue.city != city or not isinstance(venue.place_id, str) or not venue.place_id.strip():
        raise ValueError("Venue identity or city does not match the edition.")
    if not public_https(venue.branch_source) or not public_https(venue.operating_source):
        raise ValueError(f"{venue.place_id} needs HTTPS venue and operating evidence.")
    check_photo_evidence(venue)


def check_plan_timing(edition: Edition) -> None:
    """Reject a timetable that cannot fit the reviewed travel and visit durations."""
    if len(edition.timings) != len(edition.venues):
        raise ValueError(f"{edition.key} needs a timetable entry for every stop.")
    prior_end = None
    for timing in edition.timings:
        if (
            not isinstance(timing.arrival, str) or not CLOCK_TIME.fullmatch(timing.arrival)
            or type(timing.day_offset) is not int or not 0 <= timing.day_offset <= 1
            or type(timing.visit_minutes) is not int or not 1 <= timing.visit_minutes <= 360
            or type(timing.travel_minutes) is not int or not 0 <= timing.travel_minutes <= 180
            or not isinstance(timing.activity_type, str) or not isinstance(timing.note, str)
        ):
            raise ValueError(f"{edition.key} has an invalid stop timetable.")
        hours, minutes = map(int, timing.arrival.split(":"))
        start = timing.day_offset * 1440 + hours * 60 + minutes
        if prior_end is None:
            if timing.day_offset != 0 or timing.travel_minutes != 0 or timing.travel_source is not None:
                raise ValueError(f"{edition.key} must start on day one without an incoming leg.")
        elif (
            timing.travel_minutes < 1 or not public_https(timing.travel_source or "")
            or start < prior_end + timing.travel_minutes
        ):
            raise ValueError(f"{edition.key} does not leave enough time for a sourced travel leg.")
        prior_end = start + timing.visit_minutes


def check_edition(edition: Edition, *, theme_cities: dict[str, set[str]]) -> None:
    """Check one ranked list or one editorial route without publishing it."""
    if edition.city not in CITY_NAMES or not isinstance(edition.key, str) or not edition.key.strip():
        raise ValueError("Invalid edition identity.")
    if edition.kind == "theme":
        if edition.city not in theme_cities.get(edition.key, set()) or len(edition.venues) != RANKED_VENUE_COUNT:
            raise ValueError(f"{edition.key} must be in its city catalog with exactly ten venues.")
    elif edition.kind == "plan":
        if len(edition.venues) not in (4, 5) or not public_https(edition.route_source or ""):
            raise ValueError(f"{edition.key} needs four or five stops and source evidence for the route.")
        if edition.route_link is not None and not public_https(edition.route_link):
            raise ValueError(f"{edition.key} needs a public HTTPS Plan route link.")
        check_plan_timing(edition)
    else:
        raise ValueError("Unknown edition kind.")
    for venue in edition.venues:
        check_venue(venue, city=edition.city)
    if len({venue.place_id for venue in edition.venues}) != len(edition.venues):
        raise ValueError(f"{edition.key} lists a venue more than once.")


def mention_dates(mentions: tuple[Mention, ...], *, as_of: date) -> list[date]:
    """Count each source URL and each independent publisher once."""
    publisher_dates: dict[str, date] = {}
    seen_links: set[str] = set()
    for mention in sorted(mentions, key=lambda item: (item.published_on, item.url, item.publisher_id), reverse=True):
        if not public_https(mention.url) or not mention.publisher_id.strip():
            raise ValueError("A mention requires a source link and a reviewed publisher identity.")
        published = date.fromisoformat(mention.published_on)
        age = (as_of - published).days
        if age < 0:
            raise ValueError("A mention cannot be dated after the ranking day.")
        if age > MENTION_WINDOW_DAYS:
            continue
        identity = canonical(mention.url)
        publisher = mention.publisher_id.strip().casefold()
        if identity not in seen_links:
            seen_links.add(identity)
            publisher_dates.setdefault(publisher, published)
    return list(publisher_dates.values())


def rank_venue_check(place_id: str, check: ThemeVenueCheck, *, as_of: date) -> Rank | None:
    """Recompute venue eligibility and deterministic order at the given date."""
    if not public_https(check.theme_evidence_url) or type(check.independent) is not bool:
        raise ValueError("A candidate requires theme evidence and a reviewed independence classification.")
    review_age = (as_of - date.fromisoformat(check.reviewed_on)).days
    if review_age < 0:
        raise ValueError("A venue review cannot be dated after the ranking day.")
    dates = mention_dates(check.mentions, as_of=as_of)
    if review_age > VENUE_REVIEW_DAYS or not dates:
        return None
    ages = [(as_of - published).days for published in dates]
    return Rank(
        int(not check.independent), -sum(age <= RECENT_MENTION_DAYS for age in ages),
        -len(ages), min(ages), place_id,
    )


def check_theme_ranking(edition: Edition, *, as_of: date) -> None:
    """Require selected branches to remain eligible in the reviewed sequence."""
    ranking = edition.theme_ranking
    venue_ids = [venue.place_id for venue in edition.venues]
    if ranking is None or set(ranking.venue_checks) != set(venue_ids):
        raise ValueError(f"{edition.key} requires rank evidence for every exact venue.")
    ranked_on = date.fromisoformat(ranking.ranked_on)
    if not 0 <= (as_of - ranked_on).days <= VENUE_REVIEW_DAYS:
        raise ValueError(f"{edition.key} has a future or expired ranking date.")
    ranks = []
    for place_id in venue_ids:
        check = ranking.venue_checks[place_id]
        rank = rank_venue_check(place_id, check, as_of=ranked_on)
        if rank is None or rank_venue_check(place_id, check, as_of=as_of) is None:
            raise ValueError(f"{place_id} has stale or missing source evidence.")
        ranks.append(rank)
    if ranks != sorted(ranks):
        raise ValueError(f"{edition.key} order does not match the reviewed ranking.")


def check_photo_identity(editions: list[Edition]) -> None:
    """Prevent one image file from representing different venue branches."""
    owners: dict[str, str] = {}
    for edition in editions:
        for venue in edition.venues:
            if owners.setdefault(venue.photo_sha256, venue.place_id) != venue.place_id:
                raise ValueError("The same photo bytes cannot represent different venues.")


def menu_price_qualifies(price: MenuPrice | None, *, ceiling: int, as_of: date) -> bool:
    """Apply the advertised limit to a current, source-backed dish price."""
    if price is None or not isinstance(price.dish, str) or not price.dish.strip():
        return False
    if type(price.amount_vnd) is not int or not 0 < price.amount_vnd < ceiling:
        return False
    if not public_https(price.source) or not isinstance(price.checked_on, str):
        return False
    age = (as_of - date.fromisoformat(price.checked_on)).days
    return 0 <= age <= VENUE_REVIEW_DAYS


def check_edition_prices(edition: Edition, *, ceiling: int, as_of: date) -> None:
    """Keep the reviewed dish evidence bound to every published branch."""
    prices = edition.menu_prices or {}
    if set(prices) != {venue.place_id for venue in edition.venues}:
        raise ValueError(f"{edition.key} requires reviewed menu prices for every exact venue.")
    if not all(menu_price_qualifies(price, ceiling=ceiling, as_of=as_of) for price in prices.values()):
        raise ValueError(f"{edition.key} has invalid, stale, or over-budget menu prices.")


def read_plan_audience(data: dict[str, object] | None) -> PlanAudienceReview | None:
    """Decode the optional audience review, keeping historical drafts readable."""
    if data is None:
        return None
    reviewer, hook, access, mentions = (data[key] for key in ("reviewer", "hook", "access", "mentions"))
    if not isinstance(reviewer, str) or not isinstance(hook, str):
        raise TypeError("A Plan audience review requires an editor and a specific outing hook.")
    if not isinstance(access, list) or not isinstance(mentions, list):
        raise TypeError("A Plan audience review needs structured access and trend evidence.")
    return PlanAudienceReview(
        reviewer, hook, tuple(PlanAccessCheck(**row) for row in access),
        tuple(PlanTrendMention(**row) for row in mentions),
    )


def read_menu_prices(data: object) -> dict[str, MenuPrice] | None:
    """Decode branch-keyed evidence and reject unexpected manifest shapes."""
    if data is None:
        return None
    if not isinstance(data, dict):
        raise TypeError("Expected a menu-price object keyed by exact venue ID.")
    return {place_id: MenuPrice(**price) for place_id, price in data.items()}


def read_theme_ranking(data: object) -> ThemeRanking | None:
    """Decode the optional branch-keyed ranking evidence."""
    if data is None:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("venue_checks"), dict):
        raise TypeError("Expected a ranking object keyed by exact venue ID.")
    return ThemeRanking(data["ranked_on"], {
        place_id: ThemeVenueCheck(**{
            **check, "mentions": tuple(Mention(**mention) for mention in check["mentions"]),
        })
        for place_id, check in data["venue_checks"].items()
    })


def read_editions(payload: bytes) -> list[Edition]:
    """Read candidate editions from an operator-prepared document."""
    rows = json.loads(payload)
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Expected a nonempty array of edition records.")
    return [
        Edition(**{
            **row,
            "venues": [VenueEvidence(**venue) for venue in row["venues"]],
            "timings": tuple(StopTiming(**timing) for timing in row.get("timings", [])),
            "audience": read_plan_audience(row.get("audience")),
            "menu_prices": read_menu_prices(row.get("menu_prices")),
            "theme_ranking": read_theme_ranking(row.get("theme_ranking")),
        })
        for row in rows
    ]


def check_cached_photo(venue: VenueEvidence, directory: Path) -> None:
    """Require valid rights evidence and a decodable file with the reviewed bytes."""
    check_photo_evidence(venue)
    try:
        photo = (directory / venue.photo_sha256).read_bytes()
    except FileNotFoundError as error:
        raise ReviewedPhotoError(f"{venue.place_id} is missing its reviewed photo file.") from error
    if hashlib.sha256(photo).hexdigest() != venue.photo_sha256:
        raise ReviewedPhotoError(f"{venue.place_id} photo bytes do not match the reviewed digest.")
    try:
        with Image.open(io.BytesIO(photo), formats=("JPEG", "PNG", "WEBP")) as image:
            image.load()
    except (OSError, Image.DecompressionBombError) as error:
        raise ReviewedPhotoError(f"{venue.place_id} reviewed photo could not be decoded.") from error


def _verify_photo_files(editions: list[Edition], directory: Path) -> int:
    """Decode each reviewed photo and match its bytes to the batch digest.

    The evidence cache names each file by its digest, so the same approved
    image can be checked once and referenced in multiple editions.
    """
    verified: set[str] = set()
    for edition in editions:
        for venue in edition.venues:
            if venue.photo_sha256 in verified:
                continue
            check_cached_photo(venue, directory)
            verified.add(venue.photo_sha256)
    return len(verified)


def review_batch(
    payload: bytes, *, photo_directory: Path | None = None, as_of: date | None = None,
    require_theme_ranking: bool = False,
) -> dict[str, object]:
    """Report structural readiness and freeze the exact document for approval."""
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    themes = catalog["themes"]
    theme_cities = {theme["id"]: set(theme["cities"]) for theme in themes}
    categories_by_theme = {theme["id"]: theme["category"] for theme in themes}
    price_ceilings = {theme["id"]: theme["price_ceiling_vnd"] for theme in themes if "price_ceiling_vnd" in theme}
    editions = read_editions(payload)
    keys = {(edition.kind, edition.city, edition.key) for edition in editions}
    if len(keys) != len(editions):
        raise ValueError("The batch contains duplicate editions.")
    review_day = as_of or datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    for edition in editions:
        check_edition(edition, theme_cities=theme_cities)
        if edition.kind == "theme":
            if require_theme_ranking or edition.theme_ranking is not None:
                check_theme_ranking(edition, as_of=review_day)
            if edition.key in price_ceilings:
                check_edition_prices(edition, ceiling=price_ceilings[edition.key], as_of=review_day)
    if require_theme_ranking:
        check_photo_identity(editions)
    plans = {city: sum(edition.kind == "plan" and edition.city == city for edition in editions) for city in CITY_NAMES}
    missing_categories = {
        city: sorted(set(catalog["categories"]) - {
            categories_by_theme[edition.key]
            for edition in editions if edition.city == city and edition.kind == "theme"
        })
        for city in CITY_NAMES
    }
    report: dict[str, object] = {
        "batch_sha256": hashlib.sha256(payload).hexdigest(),
        "editions": len(editions),
        "plans_by_city": plans,
        "missing_theme_categories_by_city": missing_categories,
        "plan_launch_target_met": all(count >= PLAN_COUNT for count in plans.values()),
        "status": "requires_human_evidence_review",
    }
    if photo_directory is not None:
        report["distinct_photo_files_verified"] = _verify_photo_files(editions, photo_directory)
    return report


def main() -> None:
    """Run read-only preflight on an immutable candidate file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("--photo-dir", type=Path, help="Directory of downloaded photos named by SHA-256.")
    args = parser.parse_args()
    try:
        result = review_batch(args.batch.read_bytes(), photo_directory=args.photo_dir)
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
