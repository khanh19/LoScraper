"""Check a planned visit against structured hours for the exact public branch."""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from unicodedata import normalize
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from trending.http import FetchError, PublicClient
from trending.live_discovery_review import CLOCK_TIME, public_https

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
VIETNAM = ZoneInfo("Asia/Ho_Chi_Minh")


@dataclass(frozen=True)
class Branch:
    """Match a reviewed publisher record using its full name and street address."""

    name: str
    address: str


@dataclass(frozen=True)
class Visit:
    """Describe one suggested stop within the recurring week."""

    weekday: str
    arrival: str
    minutes: int


@dataclass(frozen=True)
class OpeningWindow:
    """Retain the regular window reported by the publisher."""

    weekday: str
    opens: str
    closes: str


def structured_nodes(soup: BeautifulSoup) -> Iterator[dict[str, object]]:
    """Read public JSON-LD data, including ordinary lists and named graphs."""
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            payload = json.loads(script.get_text(strip=True))
        except json.JSONDecodeError:
            continue
        nodes = payload if isinstance(payload, list) else [payload]
        for node in nodes:
            if isinstance(node, dict):
                yield node
                graph = node.get("@graph")
                if isinstance(graph, list):
                    yield from (member for member in graph if isinstance(member, dict))


def normalized(value: str) -> str:
    """Ignore representational Unicode, casing and whitespace differences only."""
    return " ".join(normalize("NFC", value).casefold().split())


def branch_matches(node: dict[str, object], branch: Branch) -> bool:
    """Require an exact name and complete address so a sibling store cannot match."""
    name, address = node.get("name"), node.get("address")
    if not isinstance(name, str) or not isinstance(address, dict):
        return False
    street = address.get("streetAddress")
    return (
        isinstance(street, str)
        and normalized(street) == normalized(branch.address)
        and normalized(name) == normalized(branch.name)
    )


def opening_windows(soup: BeautifulSoup, *, branch: Branch) -> list[OpeningWindow]:
    """Read explicit regular hours from one matching branch record."""
    matches = [node for node in structured_nodes(soup) if branch_matches(node, branch)]
    if len(matches) != 1:
        raise ValueError("Expected one exact publisher record for this branch.")
    records = matches[0].get("openingHoursSpecification")
    if not isinstance(records, list):
        records = [records]
    return sorted(
        {window for record in records for window in regular_windows(record)},
        key=lambda window: (DAYS.index(window.weekday), window.opens, window.closes),
    )


def regular_windows(record: object) -> Iterator[OpeningWindow]:
    """Accept recurring windows only, excluding date-limited schedules."""
    if not isinstance(record, dict) or any(
        key in record for key in ("validFrom", "validThrough")
    ):
        return
    opens, closes, weekdays = (
        record.get(key) for key in ("opens", "closes", "dayOfWeek")
    )
    if not isinstance(opens, str) or not isinstance(closes, str):
        return
    if (
        not CLOCK_TIME.fullmatch(opens)
        or not CLOCK_TIME.fullmatch(closes)
        or opens == closes
    ):
        return
    for day in weekdays if isinstance(weekdays, list) else [weekdays]:
        if isinstance(day, str):
            name = day.removeprefix("https://schema.org/").removeprefix(
                "http://schema.org/"
            )
            if name in DAYS:
                yield OpeningWindow(name, opens, closes)


def minute_of_day(clock: str) -> int:
    """Read exact clock minutes for unambiguous visit comparisons."""
    hour, minute = (int(part) for part in clock.split(":"))
    return hour * 60 + minute


def fits_regular_window(visit: Visit, windows: list[OpeningWindow]) -> bool:
    """Require the whole stop to fit one window, including overnight hours."""
    if (
        visit.weekday not in DAYS
        or not CLOCK_TIME.fullmatch(visit.arrival)
        or not 1 <= visit.minutes <= 360
    ):
        raise ValueError(
            "Provide a valid weekday, arrival time and visits of one to 360 minutes."
        )
    day = DAYS.index(visit.weekday)
    arrival = minute_of_day(visit.arrival)
    for window in windows:
        offset = (day - DAYS.index(window.weekday)) % len(DAYS)
        opens, closes = minute_of_day(window.opens), minute_of_day(window.closes)
        finish = closes + (1440 if closes < opens else 0)
        start = arrival + offset * 1440
        if opens <= start and start + visit.minutes <= finish:
            return True
    return False


def check_visit(
    soup: BeautifulSoup,
    *,
    source: str,
    branch: Branch,
    visit: Visit,
    as_of: date,
) -> dict[str, object]:
    """Report publisher-backed hours while keeping access and closures for review."""
    windows = opening_windows(soup, branch=branch)
    fits = fits_regular_window(visit, windows)
    return {
        "status": "fits_reviewed_regular_hours"
        if fits
        else "held_missing_or_conflicting_hours",
        "source": source,
        "checked_on": as_of.isoformat(),
        "branch": asdict(branch),
        "visit": asdict(visit),
        "regular_hours": [asdict(window) for window in windows],
    }


def main() -> None:
    """Fetch a known public publisher page and save the exact branch check."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("--allow-host", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--address", required=True)
    parser.add_argument("--weekday", choices=DAYS, required=True)
    parser.add_argument("--arrival", required=True)
    parser.add_argument("--minutes", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    client = PublicClient()
    try:
        if (
            not public_https(args.source)
            or urlsplit(args.source).hostname != args.allow_host
        ):
            raise ValueError(
                "Use an exact HTTPS URL on the reviewed publisher hostname."
            )
        soup = client.get(args.source, {args.allow_host})
        if not isinstance(soup, BeautifulSoup):
            raise FetchError("unsupported_content")
        receipt = check_visit(
            soup,
            source=args.source,
            branch=Branch(args.name, args.address),
            visit=Visit(args.weekday, args.arrival, args.minutes),
            as_of=datetime.now(VIETNAM).date(),
        )
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(receipt, output, ensure_ascii=False, indent=2)
            output.write("\n")
    except (FetchError, OSError, ValueError) as error:
        parser.error(str(error))
    finally:
        client.close()


if __name__ == "__main__":
    main()
