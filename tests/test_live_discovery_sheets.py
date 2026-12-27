"""Test workbook ownership boundaries and repeatable writeback."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trending.live_discovery_sheets import (
    Seed,
    fresh_results,
    seed_rows,
    upsert_rows,
    work_queue,
)


class WorkbookSyncTests(TestCase):
    def test_read_public_fields_only(self) -> None:
        data = [
            "HN-1",
            "Café",
            "Study cafés",
            "",
            "https://example.org/study",
            "",
            "Branch",
        ]
        rejected = [
            "HN-2",
            "Café",
            "Study cafés",
            "",
            "http://example.org/insecure",
            "",
            "Branch",
        ]
        self.assertEqual(
            seed_rows([data, rejected], city="hanoi", themes={"study cafés": "study"}),
            [Seed("hanoi", "study", "HN-1", "Branch", "https://example.org/study")],
        )

    def test_queue_deduplicates_and_reserves_a_turn_for_each_city(self) -> None:
        seeds = [
            Seed(city, "study", f"{city}-{i}", "Branch", f"https://example.org/{i}")
            for city in ("hanoi", "hcmc", "danang")
            for i in range(3)
        ]
        repeated = seeds + [Seed("hanoi", "coffee", "dup", "Branch", seeds[0].url)]
        queue = work_queue(repeated, limit=6, offset=2)
        self.assertEqual([seed.city for seed in queue[:3]], ["hanoi", "hcmc", "danang"])
        self.assertEqual(len({(seed.city, seed.url) for seed in queue}), 6)
        self.assertEqual(queue[0], seeds[2])

    def test_replay_updates_the_same_rows_including_existing_pilot(self) -> None:
        old = [["Result key", "Status"], ["old", "Verified"]]
        incoming = [["new", "Held"], ["new", "Held"]]
        self.assertEqual(upsert_rows(old, incoming), [(3, incoming[0])])
        self.assertEqual(upsert_rows(old + [incoming[0]], incoming), [(3, incoming[0])])
        with self.assertRaises(ValueError):
            upsert_rows(old + [old[1]], incoming)

    def test_priority_keeps_city_balance_and_prefers_the_priority_row_for_a_shared_url(self) -> None:
        shared = "https://example.org/multiple-venues"
        seeds = [
            Seed("hanoi", "regular", "HN-1", "Branch", shared),
            Seed("hanoi", "priority", "HN-2", "Branch", shared),
            Seed("hanoi", "priority", "HN-3", "Another branch", "https://example.org/other"),
            Seed("hcmc", "regular", "HCM-1", "Branch", shared),
            Seed("danang", "regular", "DN-1", "Branch", shared),
        ]
        priority = frozenset({("hanoi", "priority")})
        queue = work_queue(seeds, limit=4, offset=1, priority=priority)
        self.assertEqual([seed.row_id for seed in queue], ["HN-3", "HCM-1", "DN-1", "HN-2"])

    def test_fresh_search_only_writes_checked_nonseed_sources(self) -> None:
        receipt = (
            '{"status":"complete","city":"hanoi","theme":"study","leads":'
            '[{"url":"https://example.org/new","title":"New venue source"},'
            '{"url":"https://example.org/seed","title":"Seed source"}]}\n'
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "fresh.jsonl"
            path.write_text(receipt, encoding="utf-8")
            rows = fresh_results(
                path,
                checks={
                    ("hanoi", "https://example.org/new"): {
                        "reason": "host_needs_review"
                    },
                    ("hanoi", "https://example.org/seed"): {},
                },
                excluded={("hanoi", "https://example.org/seed")},
                day="2026-12-27",
            )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][-2:], ["Held", "host_needs_review"])
