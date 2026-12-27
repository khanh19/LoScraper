"""Verify the free news fallback and its evidence boundaries."""

import json
from dataclasses import asdict, replace
from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlencode
from xml.sax.saxutils import escape

from trending.live_discovery_collect import collect
from trending.live_discovery_fallback import deferred_queries
from trending.live_discovery_fetch import receipt_links
from trending.live_discovery_news import (
    branch_news_targets,
    collect_news,
    news_targets,
    parse_news_feed,
    publisher_link,
)
from trending.live_discovery_sample import Lead, Search
from trending.live_discovery_sheets_review import BranchDecision
from trending.providers import ProviderDisabled

AS_OF = date(2026, 12, 27)


def entry(url: str, *, published: str = "Thu, 03 Dec 2026 02:56:00 GMT") -> str:
    """Supply a small RSS item with the same link form as the public feed."""
    tracking_url = "http://www.bing.com/news/apiclick.aspx?" + urlencode({"url": url})
    return (
        f"<item><title>A Hanoi meal</title><link>{escape(tracking_url)}</link>"
        f"<pubDate>{published}</pubDate></item>"
    )


def held_branch() -> BranchDecision:
    """Keep exact search inputs outside the configured theme catalog."""
    return BranchDecision(
        city_id="hanoi", theme_id="restaurants-28", venue_id="branch-1",
        display_name="Example kitchen", branch_address="1 Example Street",
        source_url="https://publisher.vn/meal", branch_source_url="https://publisher.vn/branch",
        operating_source_url="https://publisher.vn/hours", verified_on=AS_OF.isoformat(),
        source_row_ids=["seed-1"], status="held", reason="Needs exact photo evidence.",
    )


class LiveDiscoveryNewsTests(TestCase):
    """Ensure the free source can supplement collection without further spend."""

    def test_filters_dates_duplicate_links_and_unsafe_destinations(self) -> None:
        fresh = entry("https://publisher.vn/meals")
        previous = entry(
            "https://publisher.vn/older", published="Mon, 01 Jun 2026 09:00:00 GMT"
        )
        undated = entry("https://publisher.vn/undated", published="")
        future = entry(
            "https://publisher.vn/future", published="Mon, 04 Jan 2027 08:00:00 GMT"
        )
        private = entry("https://localhost.internal/meals")
        payload = f"<rss><channel>{fresh}{fresh}{previous}{undated}{future}{private}</channel></rss>"
        self.assertEqual(
            parse_news_feed(payload.encode(), as_of=AS_OF),
            [Lead("https://publisher.vn/meals", "A Hanoi meal", "", "website")],
        )
        self.assertIsNone(publisher_link("https://www.bing.com/search?q=foo"))
        self.assertIsNone(
            publisher_link(
                "https://www.bing.com/news/apiclick.aspx?url=https://a.vn&url=https://b.vn"
            )
        )
        with self.assertRaisesRegex(ProviderDisabled, "invalid_feed"):
            parse_news_feed(b"<!DOCTYPE rss><rss><channel /></rss>", as_of=AS_OF)

    def test_picks_a_web_theme_and_plan_per_city_without_social_fallback(self) -> None:
        rows: list[dict[str, object]] = [
            {
                "status": "deferred_quota",
                "city": "hanoi",
                "theme": "plans-social",
                "query": "site:tiktok.com",
            },
            {
                "status": "complete",
                "city": "hanoi",
                "theme": "cafes-5",
                "query": "first",
                "leads": [],
            },
            {
                "status": "deferred_quota",
                "city": "hanoi",
                "theme": "bars-2",
                "query": "second",
            },
            {
                "status": "deferred_provider",
                "city": "hanoi",
                "theme": "plans-web",
                "query": "day out",
            },
        ]
        self.assertEqual(
            news_targets(rows),
            [
                Search("hanoi", "cafes-5", "first"),
                Search("hanoi", "plans-web", "day out"),
            ],
        )

    def test_free_backup_works_without_a_key_and_satisfies_the_fetch_contract(
        self,
    ) -> None:
        leads = [Lead("https://publisher.vn/meals", "Meals", "", "website")]
        with (
            TemporaryDirectory() as directory,
            patch.dict("os.environ", {}, clear=True),
        ):
            path = Path(directory) / "search.jsonl"
            with patch(
                "trending.live_discovery_news.search_news", return_value=leads
            ) as request:
                collect(
                    path,
                    as_of=AS_OF,
                    reserve=15,
                    execute=True,
                    news_fallback=True,
                    city="hanoi",
                    theme="restaurants-6",
                )
            request.assert_called_once()
            payload = path.read_text(encoding="utf-8")
        links = receipt_links(payload)
        self.assertEqual(
            [(link.city, link.url) for link in links], [("hanoi", leads[0].url)]
        )
        self.assertEqual(len(deferred_queries(payload)), 1)
        self.assertIn("site:tiktok.com", deferred_queries(payload)[0].query)

    def test_free_failure_keeps_original_query_deferred_for_a_later_rehearsal(
        self,
    ) -> None:
        deferred = {
            "status": "deferred_quota",
            "city": "hanoi",
            "theme": "restaurants-6",
            "query": "cheap meals",
        }
        following = {**deferred, "city": "hcmc", "query": "another meal"}
        receipt = StringIO(json.dumps(deferred) + "\n" + json.dumps(following) + "\n")
        with patch(
            "trending.live_discovery_news.search_news",
            side_effect=ProviderDisabled("bing_news_http_429"),
        ) as request:
            collect_news(receipt, as_of=AS_OF)
        request.assert_called_once()
        self.assertEqual(
            [result.query for result in deferred_queries(receipt.getvalue())],
            ["cheap meals", "another meal"],
        )


    def test_exact_held_branches_share_a_bounded_free_search_queue(self) -> None:
        held = held_branch()
        another_theme = replace(held, theme_id="restaurants-6")
        another_city = replace(held, city_id="hcmc")
        extra = [
            replace(held, venue_id=f"branch-{number}", branch_address=f"{number} Example Street")
            for number in range(2, 6)
        ]
        selected = frozenset({("hanoi", "restaurants-28"), ("hanoi", "restaurants-6")})
        targets = branch_news_targets([another_theme, another_city, *extra, held], selected=selected)
        self.assertEqual(len(targets), 3)
        self.assertEqual(len({target.query for target in targets}), 3)
        self.assertEqual(targets[0], Search("hanoi", "restaurants-28", "Example kitchen 1 Example Street Hà Nội"))
        self.assertTrue(all(target.city == "hanoi" for target in targets))

    def test_collect_uses_exact_held_decision_before_broad_news_fallback(self) -> None:
        held = held_branch()
        exact = "Example kitchen 1 Example Street Hà Nội"
        with TemporaryDirectory() as directory, patch.dict("os.environ", {}, clear=True):
            root = Path(directory)
            decisions = root / "held.json"
            decisions.write_text(json.dumps([{"result_id": held.key, **asdict(held)}]))
            with patch("trending.live_discovery_news.search_news", return_value=[]) as request:
                collect(
                    root / "search.jsonl", as_of=AS_OF, reserve=15, execute=True,
                    news_fallback=True, city="hanoi", theme="restaurants-28",
                    branch_decisions=decisions,
                )
            self.assertEqual(request.call_args_list[0].args, (exact,))
            self.assertEqual(request.call_count, 2)
            rows = [json.loads(line) for line in (root / "search.jsonl").read_text().splitlines()]
            self.assertEqual([row["provider"] for row in rows if row["status"] == "submitted"], ["bing_news_rss"] * 2)
