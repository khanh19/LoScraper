"""Verify that original source capture keeps useful evidence and explicit holds."""

import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from bs4 import BeautifulSoup

from trending.http import FetchError
from trending.live_discovery_extract import read_source
from trending.live_discovery_fetch import (
    SourceLink,
    collect_sources,
    read_page,
    receipt_links,
)


class LiveDiscoveryFetchTests(TestCase):
    """Keep source evidence separate from provider snippets or access errors."""

    def test_url_inputs_deduplicate_tracking_and_ignore_provider_snippets(self) -> None:
        rows = [
            {
                "status": "complete",
                "city": "hanoi",
                "leads": [
                    {"url": "https://example.org/plan/?id=11&utm_source=x"},
                    {"url": "https://example.org/plan?id=11"},
                    {"url": "https://account:secret@example.org"},
                    {"url": "https://example.org:8443"},
                    {"url": "https://127.0.0.1"},
                ],
            },
            {
                "status": "deferred_quota",
                "city": "hanoi",
                "leads": [{"url": "https://example.org/skip"}],
            },
        ]
        data = "\n".join(json.dumps(row) for row in rows)
        self.assertEqual(
            receipt_links(data),
            [SourceLink("hanoi", "https://example.org/plan/?id=11")],
        )

    def test_writes_original_text_and_rightfully_holds_failed_sources(self) -> None:
        article = (
            "Start at the neighborhood bookshop and continue to the art gallery on the same street. "
            * 3
        )
        html = (
            '<meta property="article:published_time" content="2026-12-07">'
            f"<main><article>{article}<script>injected markup</script></article></main>"
        )
        original = SourceLink("hanoi", "https://example.org/outing/")
        other = SourceLink("danang", "https://other.example.org/outing/")
        blocked = SourceLink("hcmc", "https://example.org/blocked/")
        shell = SourceLink("hanoi", "https://example.org/shell/")
        client = Mock()
        client.get.side_effect = [
            BeautifulSoup(html, "html.parser"),
            FetchError("http_403"),
            BeautifulSoup("<body>Sign in to see a post.</body>", "html.parser"),
        ]
        with TemporaryDirectory() as directory:
            destination = Path(directory) / "sources"
            collect_sources(
                [original, other, blocked, shell],
                destination=destination,
                client=client,
                allowed_hosts={"example.org"},
                as_of=date(2026, 12, 26),
            )
            rows = [
                json.loads(line)
                for line in (destination / "manifest.jsonl").read_text().splitlines()
            ]
            source = read_source(destination / rows[0]["filename"])
        self.assertEqual(source.source_text, article.strip())
        self.assertEqual(rows[0]["publisher_date"], "2026-12-07")
        self.assertEqual(
            [row["reason"] for row in rows[1:]],
            ["host_needs_review", "http_403", "no_article_body"],
        )
        self.assertEqual(client.get.call_count, 3)

    def test_refresh_fetches_workbook_leads_before_reusing_them_in_gap_search(self) -> None:
        article = "Current venue address, independent source, local restaurant opening and menu information. " * 3
        client = Mock()
        client.get.return_value = BeautifulSoup(f"<article>{article}</article>", "html.parser")
        seed = SourceLink("hanoi", "https://example.org/seed")
        fresh = SourceLink("hanoi", "https://example.org/fresh")
        with TemporaryDirectory() as directory:
            destination = Path(directory) / "sources"
            collect_sources([seed], destination=destination, client=client,
                            allowed_hosts={"example.org"}, as_of=date(2026, 12, 26))
            collect_sources([seed, fresh], destination=destination, client=client,
                            allowed_hosts={"example.org"}, as_of=date(2026, 12, 26), extend=True)
            rows = [json.loads(line) for line in (destination / "manifest.jsonl").read_text().splitlines()]
        self.assertEqual([row["url"] for row in rows], [seed.url, fresh.url])
        self.assertEqual([row["filename"] for row in rows], ["source-01.json", "source-02.json"])
        self.assertEqual(client.get.call_count, 2)

    def test_publisher_story_body_takes_precedence_over_related_cards(self) -> None:
        text = (
            "The museum is on 31 Trần Phú and the exhibit explains the history of the site. "
            * 2
        ).strip()
        for body_class in ("ai-blog-post-content-section42", "article__body cms-body", "article-content"):
            with self.subTest(body_class=body_class):
                page = BeautifulSoup(
                    '<meta property="article:published_time" content="2026-11-28">'
                    "<article>Related story about a different museum</article>"
                    f'<div class="{body_class}"><p>{text}</p><aside>Another city</aside></div>',
                    "html.parser",
                )
                self.assertEqual(read_page(page), (text, "2026-11-28"))

    def test_one_fetch_keeps_separate_city_evidence(self) -> None:
        url = "https://example.org/two-cities/"
        variant = "https://example.org/two-cities?utm_source=workbook"
        article = (
            "Independent venue reporting covering two distinct locations and operating hours. "
            * 3
        )
        client = Mock()
        client.get.return_value = BeautifulSoup(
            f"<article>{article}</article>", "html.parser"
        )
        with TemporaryDirectory() as directory:
            destination = Path(directory) / "sources"
            collect_sources(
                [SourceLink("hanoi", url), SourceLink("hanoi", variant)],
                destination=destination,
                client=client,
                allowed_hosts={"example.org"},
                as_of=date(2026, 12, 26),
            )
            collect_sources(
                [SourceLink("hcmc", variant)],
                destination=destination,
                client=client,
                allowed_hosts={"example.org"},
                as_of=date(2026, 12, 26),
                extend=True,
            )
            rows = [
                json.loads(line)
                for line in (destination / "manifest.jsonl").read_text().splitlines()
            ]
            sources = [read_source(destination / row["filename"]) for row in rows]
            self.assertEqual(
                [(source.city, source.url) for source in sources],
                [("hanoi", url), ("hcmc", variant)],
            )
        client.get.assert_called_once_with(url, {"example.org"})
