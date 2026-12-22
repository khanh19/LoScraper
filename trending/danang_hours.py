"""Resolve explicit daily hours for date-only Life of Da Nang event ranges."""

import re
from datetime import date, datetime, time, timedelta

from bs4 import BeautifulSoup

from trending.dates import plain
from trending.model import ICT, Occurrence, folded

WEEKDAYS = ("thu hai", "thu ba", "thu tu", "thu nam", "thu sau", "thu bay", "chu nhat")
NEXT_DAY = timedelta(days=1)
CLOCK = r"([01]?\d|2[0-3])h([0-5]\d)?"


def _date_label(day: date, separator: str) -> str:
    return f"{WEEKDAYS[day.weekday()]} {day.day}{separator}{day.month}"


def _daily_hours(description: str, first: date, last: date) -> tuple[time, time] | None:
    text = plain(description)
    # Avoid combining the hours of different activities or a one-day exception.
    if re.search(r"\b(?:tru|rieng|nghi|dong cua|khong mo cua)\b", text):
        return None
    if len(re.findall(r"\b\d{1,2}(?:h|:)\d*\b", text)) != 2:
        return None
    span = f"tu {_date_label(first, '/')} den {_date_label(last, '/')}"
    match = re.search(rf"\b{span}, {CLOCK} den {CLOCK} moi ngay(?:\.|$)", text)
    if not match:
        return None
    begin = time(int(match[1]), int(match[2] or 0))
    end = time(int(match[3]), int(match[4] or 0))
    return (begin, end) if begin < end else None


def daily_sessions(*, soup: BeautifulSoup, description: str, start: str, end: str) -> list[Occurrence] | None:
    """Require the date range, visible agenda and daily-hours statement to agree."""
    if not all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) for value in (start, end)):
        return None
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        return None
    span = (last - first).days
    if not 1 <= span <= 30:
        return None
    agenda = [
        folded(details.get_text(" ", strip=True))
        for label in soup.select("main dt")
        if folded(label.get_text(" ", strip=True)) == "thoi gian"
        if (details := label.find_next_sibling("dd")) is not None
    ]
    if agenda != [f"{_date_label(first, ' thang ')} den {_date_label(last, ' thang ')}"]:
        return None
    hours = _daily_hours(description, first, last)
    if not hours:
        return None
    begin, finish = hours
    days = (first + i * NEXT_DAY for i in range(span + 1))
    return [
        Occurrence(
            datetime.combine(day, begin, ICT).isoformat(), datetime.combine(day, finish, ICT).isoformat()
        )
        for day in days
    ]
