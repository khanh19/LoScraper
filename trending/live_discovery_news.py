"""Collect unverified publisher links from the public Bing News RSS feed."""

from __future__ import annotations

import json
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, TextIO
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import requests

from trending.live_discovery_review import public_https
from trending.live_discovery_sample import CITY_NAMES, Lead, Search, record
from trending.providers import ProviderDisabled

if TYPE_CHECKING:
    from trending.live_discovery_sheets_review import BranchDecision

FEED = "https://www.bing.com/news/search"
VIETNAM = ZoneInfo("Asia/Ho_Chi_Minh")
MAX_FEED_BYTES = 512 * 1024
MAX_STORY_AGE = timedelta(days=90)
MAX_NEWS_LEADS = 10
MAX_BRANCH_QUERIES = 3
MAX_BRANCH_QUERY_LENGTH = 180
DEFERRED_STATUSES = ("deferred_quota", "provider_unavailable", "deferred_provider")


def news_targets(rows: list[dict[str, object]]) -> list[Search]:
    """Reserve one deferred web query per city and section, leaving social lanes separate."""
    targets: dict[tuple[str, str], Search] = {}
    for row in rows:
        status = row.get("status")
        if status not in DEFERRED_STATUSES and not (
            status == "complete" and row.get("leads") == []
        ):
            continue
        city, theme, query = row.get("city"), row.get("theme"), row.get("query")
        if (
            not isinstance(city, str)
            or not isinstance(theme, str)
            or not isinstance(query, str)
        ):
            continue
        if city not in CITY_NAMES or "site:" in query.lower():
            continue
        section = "plans" if theme == "plans-web" else "top10"
        targets.setdefault((city, section), Search(city, theme, query))
    return list(targets.values())


def branch_news_targets(
    decisions: list[BranchDecision], *, selected: frozenset[tuple[str, str]],
) -> list[Search]:
    """Search held exact branches once using the review's name and address."""
    by_branch: dict[tuple[str, str], Search] = {}
    for decision in sorted(decisions, key=lambda item: item.key):
        scope = (decision.city_id, decision.theme_id)
        if decision.status != "held" or scope not in selected:
            continue
        exact = f"{decision.display_name} {decision.branch_address} {CITY_NAMES[decision.city_id]}"
        query = " ".join(exact.split())[:MAX_BRANCH_QUERY_LENGTH].rstrip()
        by_branch.setdefault(
            (decision.city_id, decision.venue_id), Search(*scope, query),
        )
    return list(by_branch.values())[:MAX_BRANCH_QUERIES]


def publisher_link(link: str) -> str | None:
    """Extract Bing's explicit publisher URI without following a tracking redirect."""
    try:
        url = urlsplit(link)
        if url.hostname in {"bing.com", "www.bing.com"}:
            if url.path != "/news/apiclick.aspx":
                return None
            destinations = parse_qs(url.query).get("url", [])
            if len(destinations) != 1:
                return None
            link = destinations[0]
        if public_https(link) and urlsplit(link).hostname not in {
            "bing.com",
            "www.bing.com",
        }:
            return link
    except ValueError:
        return None
    return None


def story_date(text: str) -> date | None:
    """Read the feed date without treating an undated result as fresh."""
    try:
        published = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    return published.astimezone(VIETNAM).date() if published.tzinfo else None


def parse_news_feed(payload: bytes, *, as_of: date) -> list[Lead]:
    """Keep up to ten recent, distinct publisher URLs in feed order."""
    try:
        xml = payload.decode("utf-8")
        if "<!DOCTYPE" in xml.upper():
            raise ProviderDisabled("bing_news_invalid_feed")
        channel = ElementTree.fromstring(xml).find("channel")
    except (UnicodeDecodeError, ElementTree.ParseError) as error:
        raise ProviderDisabled("bing_news_invalid_feed") from error
    if channel is None:
        raise ProviderDisabled("bing_news_invalid_feed")
    leads: dict[str, Lead] = {}
    for item in channel.findall("item"):
        published = story_date(item.findtext("pubDate", default=""))
        if published is None or not as_of - MAX_STORY_AGE <= published <= as_of:
            continue
        url = publisher_link(item.findtext("link", default=""))
        if url is None:
            continue
        title = item.findtext("title", default="").strip()[:250]
        if title:
            leads.setdefault(url, Lead(url, title, "", "website"))
        if len(leads) == MAX_NEWS_LEADS:
            break
    return list(leads.values())


def search_news(query: str, *, as_of: date) -> list[Lead]:
    """Bound public feed downloads and never retry a provider error."""
    try:
        with requests.get(
            FEED,
            params={"q": query, "format": "rss", "setlang": "vi-VN", "cc": "VN"},
            timeout=(5, 12),
            stream=True,
            allow_redirects=False,
        ) as response:
            if response.status_code != 200:
                raise ProviderDisabled(f"bing_news_http_{response.status_code}")
            payload = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                payload.extend(chunk)
                if len(payload) > MAX_FEED_BYTES:
                    raise ProviderDisabled("bing_news_response_too_large")
    except requests.RequestException as error:
        raise ProviderDisabled("bing_news_unavailable") from error
    return parse_news_feed(bytes(payload), as_of=as_of)


def collect_news(
    output: TextIO, *, as_of: date, branch_targets: tuple[Search, ...] = (),
) -> None:
    """Append provider-specific fallback receipts to the existing search run."""
    output.seek(0)
    broad_targets = news_targets([json.loads(line) for line in output])
    targets = dict.fromkeys([*branch_targets[:MAX_BRANCH_QUERIES], *broad_targets])
    for target in targets:
        record(output, status="submitted", search=target, provider="bing_news_rss")
        try:
            leads = search_news(target.query, as_of=as_of)
        except ProviderDisabled as error:
            record(
                output,
                status="provider_unavailable",
                search=target,
                provider="bing_news_rss",
            )
            if str(error) == "bing_news_http_429":
                break
        else:
            record(
                output,
                status="complete",
                search=target,
                leads=tuple(leads),
                provider="bing_news_rss",
            )
