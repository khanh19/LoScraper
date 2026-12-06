"""Conservative schedule parsing. Publication dates never become event dates."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta

from trending.model import ICT, Occurrence, folded, parse_time

MONTHS = {
    name.lower(): i
    for i, name in enumerate(
        [
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ],
        1,
    )
}


def plain(text: str) -> str:
    """Keep punctuation that distinguishes clock times and date ranges."""
    return (
        "".join(
            c
            for c in unicodedata.normalize("NFKD", text.lower().replace("đ", "d"))
            if not unicodedata.combining(c)
        )
        .replace("–", "-")
        .replace("—", "-")
    )


def schedule_occurrences(text: str, now: datetime) -> list[Occurrence]:
    """Parse a publisher's schedule block, never a whole page with related articles."""
    text = plain(text)
    text = re.sub(r"(?<=\d)\.(?=\d)", "/", text)
    for month, number in MONTHS.items():
        text = re.sub(rf"\b{month}\b", f"/{number}/", text)
    # A compact range shares the month and year of its last date.
    text = re.sub(
        r"(?<![\d/:])(\d{1,2})\s*(?:-|den|to|until)\s*(\d{1,2})/(\d{1,2})/(20\d{2})(?!\d)",
        r"\1/\3/\4 - \2/\3/\4",
        text,
    )
    date_range = re.search(
        r"(\d{1,2})/(\d{1,2})(?:/(20\d{2}))?\s*(?:-|den|to|until)\s*"
        r"(\d{1,2})/(\d{1,2})/(20\d{2})",
        text,
    )
    if date_range:
        return _range_occurrences(text, date_range, now)
    # An incomplete range does not establish a single event on its end date.
    if re.search(r"\d{1,2}/\d{1,2}\s*-", text):
        return []
    return _explicit_dates(text)


def _range_occurrences(
    text: str, date_range: re.Match[str], now: datetime
) -> list[Occurrence]:
    first_day, first_month, first_year, last_day, last_month, last_year = (
        date_range.groups()
    )
    try:
        starts = datetime(
            int(first_year or last_year), int(first_month), int(first_day), tzinfo=ICT
        )
        ends = datetime(int(last_year), int(last_month), int(last_day), tzinfo=ICT)
    except ValueError:
        return []
    if ends < starts or (ends - starts).days > 366:
        return []

    recurring = weekly(text, now)
    if not recurring:
        return [
            Occurrence(
                starts.isoformat(), (ends + timedelta(days=1)).isoformat(), "date"
            )
        ]
    return _recurring_dates(text, recurring, starts=starts, ends=ends)


def _recurring_dates(
    text: str,
    occurrences: list[Occurrence],
    *,
    starts: datetime,
    ends: datetime,
) -> list[Occurrence]:
    hours = re.search(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", text)
    result = []
    for occurrence in occurrences:
        day = parse_time(occurrence.starts_at)
        if day is None or not starts <= day <= ends:
            continue
        if not hours:
            result.append(occurrence)
            continue
        try:
            result.append(_clock_occurrence(day, hours.groups()))
        except ValueError:
            return []
    return result


def _clock_occurrence(day: datetime, hours: tuple[str, ...]) -> Occurrence:
    start_hour, start_minute, end_hour, end_minute = map(int, hours)
    starts_at = day.replace(hour=start_hour, minute=start_minute)
    ends_at = day.replace(hour=end_hour, minute=end_minute)
    if ends_at <= starts_at:
        ends_at += timedelta(days=1)
    return Occurrence(starts_at.isoformat(), ends_at.isoformat())


def _explicit_dates(text: str) -> list[Occurrence]:
    values = []
    pattern = (
        r"(\d{1,2})\s*(?:/|\.|thang)\s*(\d{1,2})\s*(?:/|\.|,?\s*nam\s*|,?\s+)(20\d{2})"
    )
    for day, month, year in re.findall(pattern, text):
        try:
            start = datetime(int(year), int(month), int(day), tzinfo=ICT)
            hours = re.search(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", text)
            if hours:
                values.append(_clock_occurrence(start, hours.groups()))
            else:
                values.append(
                    Occurrence(
                        start.isoformat(),
                        (start + timedelta(days=1)).isoformat(),
                        "date",
                    )
                )
        except ValueError:
            continue
    return list({occurrence.starts_at: occurrence for occurrence in values}.values())


def iso_occurrence(start: str, end: str | None = None) -> Occurrence | None:
    """Track date-only evidence separately from a publisher's clock time."""
    a, b = parse_time(start), parse_time(end)
    if not a:
        return None
    precision = "date" if len(start) == 10 else "time"
    # When the publisher gives only a start, keep the day's precision, not a made-up duration.
    if not b:
        b = (a.astimezone(ICT) + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        precision = "date"
    elif end and len(end) == 10:
        b += timedelta(days=1)
    if b <= a:
        return None
    return Occurrence(a.isoformat(), b.isoformat(), precision)


def ticketbox_sessions(text: str) -> list[Occurrence]:
    """Read the individual sessions rather than Ticketbox's aggregate dates."""
    # The hero and Event JSON-LD aggregate ALL sessions. Only use “Lịch diễn”.
    section = text.split("Lịch diễn", 1)[-1] if "Lịch diễn" in text else ""
    section = section.split("Ban tổ chức", 1)[0]
    pattern = r"(\d{1,2}):(\d{2})\s*[-–]\s*(\d{1,2}):(\d{2}),?\s*(\d{1,2})\s+Tháng\s+(\d{1,2}),?\s+(\d{4})"
    results = []
    for match in re.finditer(pattern, section, re.IGNORECASE):
        day, month, year = map(int, match.groups()[4:])
        try:
            event_day = datetime(year, month, day, tzinfo=ICT)
            results.append(_clock_occurrence(event_day, match.groups()[:4]))
        except ValueError:
            continue
    return list({o.starts_at: o for o in results}.values())


def weekly(schedule: str, now: datetime) -> list[Occurrence]:
    """Used only for an explicit recurring schedule on a live venue/event page."""
    text = folded(schedule)
    if not re.search(
        r"every|hang (tuan|ngay)|thu|daily|monday|tuesday|wednesday|thursday|friday|saturday|sunday",
        text,
    ):
        return []
    days = _recurring_weekdays(text, schedule)
    base = now.astimezone(ICT).replace(hour=0, minute=0, second=0, microsecond=0)
    return [
        Occurrence(
            (base + timedelta(days=i)).isoformat(),
            (base + timedelta(days=i + 1)).isoformat(),
            "date",
        )
        for i in range(8)
        if (base + timedelta(days=i)).weekday() in days
    ]


WEEKDAY_NAMES = (
    r"monday|thu 2|thu hai",
    r"tuesday|thu 3|thu ba",
    r"wednesday|thu 4|thu tu",
    r"thursday|thu 5|thu nam",
    r"friday|thu 6|thu sau",
    r"saturday|thu 7|thu bay",
    r"sunday|chu nhat",
)
WEEKDAY_DASH_RANGE = (
    r"(?:thu\s+\w+|monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"\s*-\s*(?:thu|chu nhat|monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
)


def _recurring_weekdays(text: str, schedule: str) -> list[int]:
    if re.search(r"daily|every day|hang ngay", text):
        return list(range(7))

    positions = {}
    for day, name in enumerate(WEEKDAY_NAMES):
        match = re.search(rf"\b({name})\b", text)
        if match:
            positions[day] = match.start()
    if len(positions) != 2:
        return list(positions)

    is_range = re.search(r"\b(to|through|den)\b", text) or re.search(
        WEEKDAY_DASH_RANGE, plain(schedule)
    )
    if not is_range:
        return list(positions)
    first, last = sorted(positions, key=positions.__getitem__)
    return [(first + offset) % 7 for offset in range((last - first) % 7 + 1)]
