"""Retrieve original public text for cited Discover leads and record evidence holds."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Iterable
from copy import copy
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from trending.http import FetchError, PublicClient, fetch_failure_reason
from trending.live_discovery_extract import TEXT_LIMIT, SourceEvidence, read_source
from trending.live_discovery_review import public_https
from trending.live_discovery_sample import CITY_NAMES
from trending.model import canonical

FETCH_LIMIT = 30
MIN_TEXT = 100
VIETNAM = ZoneInfo("Asia/Ho_Chi_Minh")
PUBLISHER_DATE = (
    'meta[property="article:published_time"], meta[itemprop="datePublished"]'
)
# These layouts put the story in a div and use article tags for related cards.
ARTICLE_BODY = (
    '[itemprop="articleBody"], .article__body, .article-content, [class^="ai-blog-post-content-"]'
)
PAGE_CHROME = (
    "script, style, noscript, template, nav, header, footer, aside, form, [hidden]"
)


@dataclass(frozen=True)
class SourceLink:
    """Preserve navigation URL separately from the normalized dedupe key."""

    city: str
    url: str


class SourceClient(Protocol):
    """Use the public HTTP collector without the browser or paid features."""

    def get(self, url: str, allowed_hosts: set[str]) -> object:
        """Fetch one public page restricted to explicitly reviewed hosts."""
        ...


def receipt_links(payload: str) -> list[SourceLink]:
    """Read completed SerpApi lines or a single unverified OpenAI receipt."""
    try:
        document = json.loads(payload)
    except json.JSONDecodeError:
        rows = [json.loads(line) for line in payload.splitlines() if line.strip()]
    else:
        rows = [document]
    links: dict[tuple[str, str], SourceLink] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError("Expected a collection or fallback receipt object.")
        city = row.get("city")
        if not isinstance(city, str) or city not in CITY_NAMES:
            raise ValueError("Expected a supported city in the source receipt.")
        for url in source_urls(row):
            try:
                key = canonical(url)
                if public_https(key):
                    clean_url = (
                        urlsplit(key)._replace(path=urlsplit(url).path or "/").geturl()
                    )
                    links.setdefault((city, key), SourceLink(city, clean_url))
            except ValueError:
                continue
    return list(links.values())


def source_urls(row: dict[str, object]) -> Iterable[str]:
    """Use cited URLs only, leaving provider statements and snippets out."""
    if row.get("status") == "unverified_leads":
        sources = row.get("sources")
        if isinstance(sources, list):
            return [url for url in sources if isinstance(url, str)]
    if row.get("status") == "complete":
        leads = row.get("leads")
        if isinstance(leads, list):
            return [
                url
                for lead in leads
                if isinstance(lead, dict) and isinstance(url := lead.get("url"), str)
            ]
    return []


def read_page(soup: BeautifulSoup) -> tuple[str, str | None]:
    """Require an article body and preserve any explicit publisher date."""
    published = soup.select_one(PUBLISHER_DATE)
    raw_date = published.get("content") if published is not None else None
    page = soup.select_one(ARTICLE_BODY) or soup.select_one("article")
    if page is None:
        page = soup.select_one("main, [role=main]")
    if page is None:
        raise FetchError("no_article_body")
    article = copy(page)
    for element in article.select(PAGE_CHROME):
        element.decompose()
    body = " ".join(article.stripped_strings)
    if len(body) < MIN_TEXT:
        raise FetchError("article_body_too_short")
    return body[:TEXT_LIMIT], raw_date if isinstance(raw_date, str) else None


def fetch_source(
    link: SourceLink,
    *,
    client: SourceClient,
    allowed_hosts: set[str],
    as_of: date,
) -> tuple[SourceEvidence, str | None]:
    """Fetch a reviewed publisher URL and return a typed extraction input."""
    if urlsplit(link.url).hostname not in allowed_hosts:
        raise FetchError("host_needs_review")
    page = client.get(link.url, allowed_hosts)
    if not isinstance(page, BeautifulSoup):
        raise FetchError("unsupported_content")
    text, publisher_date = read_page(page)
    return SourceEvidence(link.url, link.city, as_of.isoformat(), text), publisher_date


def previous_captures(
    destination: Path,
) -> tuple[set[tuple[str, str]], dict[str, tuple[SourceEvidence, str | None] | str]]:
    """Reuse this run's recorded originals and holds in a second collection phase."""
    seen: set[tuple[str, str]] = set()
    captures: dict[str, tuple[SourceEvidence, str | None] | str] = {}
    for line in (
        (destination / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    ):
        row = json.loads(line)
        url_key = canonical(row["url"])
        seen.add((row["city"], url_key))
        if row["status"] == "held":
            captures[url_key] = row["reason"]
        else:
            captures[url_key] = (
                read_source(destination / row["filename"]),
                row.get("publisher_date"),
            )
    return seen, captures


def collect_sources(
    links: list[SourceLink],
    *,
    destination: Path,
    client: SourceClient,
    allowed_hosts: set[str],
    as_of: date,
    extend: bool = False,
) -> None:
    """Write one receipt per source, reusing earlier checks in an extended run."""
    if not extend:
        destination.mkdir(mode=0o700)
    seen, captures = previous_captures(destination) if extend else (set(), {})
    with (destination / "manifest.jsonl").open(
        "a" if extend else "x", encoding="utf-8"
    ) as manifest:
        for link in links:
            url_key = canonical(link.url)
            city_source = (link.city, url_key)
            if city_source in seen:
                continue
            seen.add(city_source)
            result: dict[str, object] = {
                **asdict(link),
                "fetched_on": as_of.isoformat(),
            }
            captured = captures.get(url_key)
            if captured is None:
                captured = capture_source(
                    link, client=client, allowed_hosts=allowed_hosts, as_of=as_of
                )
                captures[url_key] = captured
            if isinstance(captured, str):
                result.update(status="held", reason=captured)
            else:
                source, publisher_date = captured
                source = replace(source, city=link.city, url=link.url)
                filename = f"source-{len(seen):02d}.json"
                data = (
                    json.dumps(asdict(source), ensure_ascii=False, indent=2).encode(
                        "utf-8"
                    )
                    + b"\n"
                )
                (destination / filename).write_bytes(data)
                result.update(
                    status="fetched_unverified",
                    filename=filename,
                    sha256=hashlib.sha256(data).hexdigest(),
                    publisher_date=publisher_date,
                )
            manifest.write(json.dumps(result, ensure_ascii=False) + "\n")
            manifest.flush()


def capture_source(
    link: SourceLink, *, client: SourceClient, allowed_hosts: set[str], as_of: date,
) -> tuple[SourceEvidence, str | None] | str:
    """Keep a single outcome for each public page during this collection run."""
    try:
        return fetch_source(link, client=client, allowed_hosts=allowed_hosts, as_of=as_of)
    except FetchError as error:
        return fetch_failure_reason(error)


def main() -> None:
    """Fetch only on explicit execution and within the reviewed publisher scope."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--allow-host", action="append", default=[])
    parser.add_argument("--limit", type=int, default=FETCH_LIMIT)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--extend", action="store_true", help="Keep checks from the first phase of this run.")
    args = parser.parse_args()
    if not 1 <= args.limit <= FETCH_LIMIT:
        parser.error(f"--limit must be between 1 and {FETCH_LIMIT}")
    try:
        links = receipt_links(args.receipt.read_text(encoding="utf-8"))[: args.limit]
        if not args.execute:
            print(
                json.dumps(
                    {
                        "eligible_urls": len(links),
                        "hosts": sorted(
                            {urlsplit(link.url).hostname for link in links}
                        ),
                    }
                )
            )
            return
        if not args.allow_host:
            parser.error("Provide at least one reviewed --allow-host before fetching.")
        client = PublicClient()
        try:
            collect_sources(
                links,
                destination=args.output_dir,
                client=client,
                allowed_hosts=set(args.allow_host),
                as_of=datetime.now(VIETNAM).date(),
                extend=args.extend,
            )
        finally:
            client.close()
    except (OSError, TypeError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
