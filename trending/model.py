"""Normalize discovery evidence before eligibility and persistence use it."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

ICT = ZoneInfo("Asia/Ho_Chi_Minh")
CITIES = {"hcmc": "TP. Hồ Chí Minh", "hanoi": "Hà Nội", "danang": "Đà Nẵng"}
CATEGORIES = {
    "restaurant",
    "cafe",
    "bar",
    "nightlife",
    "workshop",
    "culture",
    "music",
    "experience",
    "sports",
    "market",
}
CONFIRMED_SCHEDULE_CONFLICT = "confirmed_schedule_conflict"
PUBLISHER_CONFIRMED_CANCELLATION = "publisher_confirmed_cancellation"
MAX_TITLE_LENGTH = 500
MAX_METRIC_VALUE = 10**15
MAX_EVIDENCE_TEXT_LENGTH = 2000
VERIFICATION_WINDOW = timedelta(hours=168)
PLACE_MENTION_WINDOW = timedelta(days=7)
UPCOMING_EVENT_WINDOW = timedelta(days=30)
ALLOWED_CLOCK_SKEW = timedelta(minutes=5)
ADDRESS_NUMBER_PREFIX = re.compile(r"^\d+[\d\s/-]*\s")
STREET_WORDS = re.compile(r"\b(street|road|duong|pho|ward|district)\b")


def folded(text: str) -> str:
    """Normalize Vietnamese text for exact comparisons across source spellings."""
    text = unicodedata.normalize("NFKD", text.lower().replace("đ", "d"))
    return re.sub(
        r"[^a-z0-9]+", " ", "".join(c for c in text if not unicodedata.combining(c))
    ).strip()


def canonical(url: str) -> str:
    """Keep source identity stable across tracking-only variants."""
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
    ):
        raise ValueError("unsafe_url")
    query = urlencode(
        sorted(
            (key, value)
            for key, value in parse_qsl(parsed.query)
            if not key.startswith("utm_") and key not in {"fbclid", "gclid"}
        )
    )
    return urlunsplit(
        ("https", parsed.hostname.lower(), parsed.path.rstrip("/") or "/", query, "")
    )


def parse_time(value: object) -> datetime | None:
    """Use Vietnam time for publisher timestamps that omit an offset."""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        return dt.replace(tzinfo=ICT) if dt.tzinfo is None else dt
    except ValueError:
        return None


def outside_supported_cities(address: str) -> bool:
    """Screen nearby regions that appear in supported cities’ source lists."""
    text = folded(address)
    # These nearby destinations are not the three urban destinations in this feed.
    return (
        text == "hue"
        or text.endswith(" hue")
        or bool(
            re.search(
                r"\b(hoi an|vung tau|binh duong|nha trang|phu quoc|tinh quang ninh|yen tu|"
                r"tinh lam dong|tinh khanh hoa|hung yen|vinpalace ocean city|"
                r"vincom mega mall ocean city|vinhomes ocean park [23])\b",
                text,
            )
        )
    )


def city_from_address(address: str) -> str | None:
    """Assign evidence to one supported city only when its address is clear."""
    # Some publishers append a default supported city after another province.
    if outside_supported_cities(address):
        return None
    text = folded(address)
    aliases = {
        "hcmc": r"\b(ho chi minh|hcmc|hcm|tp hcm|tphcm|sai gon|saigon)\b",
        "hanoi": r"\b(ha noi|hanoi)\b",
        "danang": r"\b(da nang|danang)\b",
    }
    matches = [city for city, pattern in aliases.items() if re.search(pattern, text)]
    return matches[0] if len(matches) == 1 else None


@dataclass
class Occurrence:
    """Keep the original date or time precision of one published session."""

    starts_at: str
    ends_at: str
    precision: str = "time"


@dataclass
class Candidate:
    """Carry one source observation and the evidence needed to evaluate it."""

    source_slug: str
    source_name: str
    source_url: str
    title: str
    kind: str
    venue_name: str = ""
    address: str = ""
    city_slug: str | None = None
    category: str = ""
    original_text: str = ""
    published_at: str | None = None
    verified_at: str = ""
    occurrences: list[Occurrence] = field(default_factory=list)
    image_url: str | None = None
    price_text: str | None = None
    image_permitted: bool = False
    location_evidence: str = ""
    status: str = "active"
    reasons: list[str] = field(default_factory=list)
    platform: str = "web"
    authority_type: str = "website"
    verified_venue_id: str = ""
    owner_key: str = ""
    metrics: dict[str, int] = field(default_factory=dict)

    image_association_verified: bool = False
    image_permission: dict[str, object] | None = None
    entry_key: str = ""
    evidence_locator: str = ""
    replaces_source_url: str = ""
    cancellation_notice_url: str | None = None

    def validate(self, now: datetime) -> list[str]:
        """Normalize permitted fields and return stable decisions for audit receipts."""
        reasons = [
            *self.reasons,
            *self._destination_reasons(),
            *self._check_urls(),
            *self._timing_reasons(now),
        ]
        return sorted(set(reasons))

    def _destination_reasons(self) -> list[str]:
        reasons = []
        if not self.title.strip() or len(self.title) > MAX_TITLE_LENGTH:
            reasons.append("invalid_title")
        if self.kind not in {"event", "place"}:
            reasons.append("invalid_kind")
        if (
            self.city_slug not in CITIES
            or city_from_address(self.address) != self.city_slug
        ):
            reasons.append("unverified_city")
        if not self.venue_name.strip() or not self.location_evidence:
            reasons.append("unverified_destination")
        if ADDRESS_NUMBER_PREFIX.match(self.venue_name) and STREET_WORDS.search(
            folded(self.venue_name)
        ):
            reasons.append("address_without_venue_name")
        if self.category not in CATEGORIES:
            reasons.append("irrelevant_category")
        if any(
            not isinstance(value, int)
            or isinstance(value, bool)
            or not 0 <= value <= MAX_METRIC_VALUE
            for value in self.metrics.values()
        ):
            reasons.append("invalid_metrics")
        return reasons

    def _check_urls(self) -> list[str]:
        reasons = []
        try:
            self.source_url = canonical(self.source_url)
        except ValueError:
            reasons.append("invalid_source_url")
        if self.location_evidence:
            try:
                canonical(self.location_evidence)
            except ValueError:
                reasons.append("invalid_location_evidence")
        if self.image_permitted and self.image_url:
            try:
                canonical(self.image_url)
            except ValueError:
                # Ineligible artwork may be dropped while the facts stay eligible.
                self.image_url = None
        return reasons

    def _timing_reasons(self, now: datetime) -> list[str]:
        reasons = []
        verified = parse_time(self.verified_at)
        if (
            not verified
            or not now - VERIFICATION_WINDOW < verified <= now + ALLOWED_CLOCK_SKEW
        ):
            reasons.append("stale_verification")
        if self.status != "active":
            reasons.append(self.status)
        if self.kind == "event":
            reasons.extend(self._occurrence_reasons(now))
        elif self.kind == "place":
            published = parse_time(self.published_at)
            if (
                not published
                or not now - PLACE_MENTION_WINDOW
                <= published
                <= now + ALLOWED_CLOCK_SKEW
            ):
                reasons.append("no_recent_evidence")
        return reasons

    def _occurrence_reasons(self, now: datetime) -> list[str]:
        reasons = []
        has_upcoming_session = False
        for occurrence in self.occurrences:
            start = parse_time(occurrence.starts_at)
            end = parse_time(occurrence.ends_at)
            if (
                not start
                or not end
                or end <= start
                or occurrence.precision not in {"date", "time"}
            ):
                reasons.append("invalid_occurrence")
            elif start < now + UPCOMING_EVENT_WINDOW and end > now:
                has_upcoming_session = True
        if not has_upcoming_session:
            reasons.append("no_upcoming_occurrence")
        return reasons

    def payload(self) -> dict[str, object]:
        """Serialize evidence and the stable identity used by the store."""
        payload: dict[str, object] = asdict(self)
        # Exact destination/title matches only. Never merge branches by name alone.
        identity = [
            self.kind,
            self.city_slug or "",
            folded(self.venue_name),
            folded(self.address),
        ]
        if self.kind == "event":
            identity.append(folded(self.title))
        payload["fingerprint"] = hashlib.sha256("|".join(identity).encode()).hexdigest()
        payload["content_hash"] = hashlib.sha256(
            folded(self.original_text or self.title).encode()
        ).hexdigest()
        payload["owner_key"] = self.owner_key or self.source_slug
        payload["title_vi"] = self.title if self.kind == "event" else self.venue_name
        noun = "Sự kiện" if self.kind == "event" else "Địa điểm mới được nhắc đến"
        payload["description_vi"] = (
            f"{noun} tại {self.venue_name}, {CITIES.get(self.city_slug or '', '')}. Xem nguồn để biết chi tiết."
        )
        payload["original_text"] = self.original_text[:MAX_EVIDENCE_TEXT_LENGTH]
        # Extraction of an OG URL does not itself grant image reuse permission.
        payload["image_url"] = self.image_url if self.image_permitted else None
        return payload
