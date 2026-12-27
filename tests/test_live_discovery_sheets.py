"""Test workbook ownership boundaries and repeatable writeback."""

import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from trending.live_discovery_sheets import (
    HUMAN_CURATED,
    RESULTS,
    RUNS,
    Seed,
    Workbook,
    fresh_results,
    prepare,
    ready_gap_themes,
    seed_rows,
    upsert_rows,
    work_queue,
)


class WorkbookSyncTests(TestCase):
    def test_prepare_uses_only_the_current_catalog_and_keeps_original_row_ids(self) -> None:
        book = Mock()
        book.read.side_effect = lambda tab, _cells: [[
            "HN-NH-06-1", "Nhà hàng", "Top 10 quán ngon dưới 100k", "1",
            "https://example.org/venue", "Website", "Test venue",
        ]] if tab == "Hà Nội" else []
        with TemporaryDirectory() as directory:
            output = Path(directory)
            prepare(book, output=output, week=0, priority=frozenset({("hanoi", "restaurants-6")}))
            rows = json.loads((output / "seeds.json").read_bytes())
        self.assertEqual([(row["row_id"], row["theme"]) for row in rows], [("HN-NH-06-1", "restaurants-6")])
        book.write.assert_not_called()

    def test_private_intake_reads_filled_curated_slots_without_writing_them(self) -> None:
        template = ["Hà Nội", "MAN-1", "Nhà hàng", "Top 10 quán ngon dưới 100k"]
        linked = [*template, "", "https://example.org/menu", "", "Meal stall", "1 Example Street"]
        address_only = [*template[:1], "MAN-2", *template[2:], "", "", "", "Other stall", "2 Example Street"]
        blank = [*template[:1], "MAN-3", *template[2:]]
        book = Mock()
        book.read.side_effect = lambda tab, _cells: [linked, address_only, blank] if tab == HUMAN_CURATED else []
        with TemporaryDirectory() as directory:
            output = Path(directory)
            prepare(book, output=output, week=0, include_human_curated=True)
            seeds = json.loads((output / "seeds.json").read_bytes())
            queue = [json.loads(line) for line in (output / "queue.jsonl").read_text().splitlines()]
        self.assertEqual([seed["row_id"] for seed in seeds], ["MAN-1", "MAN-2"])
        self.assertEqual(seeds[1]["branch_address"], "2 Example Street")
        self.assertTrue(all(seed["human_curated"] for seed in seeds))
        self.assertEqual(queue[0]["leads"], [{"url": "https://example.org/menu"}])
        book.write.assert_not_called()

    def test_fresh_search_waits_for_all_leads_and_prefers_the_closest_list(self) -> None:
        seeds = [
            Seed("hanoi", "restaurants-6", "HN-1", "Stall", "https://example.org/a"),
            Seed("hanoi", "restaurants-6", "MAN-1", "Shop", ""),
            Seed("hcmc", "hcmc-2", "HCM-1", "Market", "https://example.org/b"),
        ]
        def outcome(city: str, theme: str, branch: str, row_ids: str, status: str) -> list[str]:
            row = [""] * 20
            row[0], row[4], row[11], row[18], row[19] = (
                f"{city}|{theme}|{branch}", branch, status, "2026-12-27", row_ids,
            )
            return row
        existing = [["Result key"], outcome("hanoi", "restaurants-6", "one", "HN-1", "Verified"),
                    outcome("hcmc", "hcmc-2", "two", "HCM-1", "Held")]
        day = date(2026, 12, 27)
        self.assertEqual(ready_gap_themes(seeds, existing, as_of=day), [("hcmc", "hcmc-2")])
        existing.append(outcome("hanoi", "restaurants-6", "three", "MAN-1", "Held"))
        self.assertEqual(ready_gap_themes(seeds, existing, as_of=day), [("hanoi", "restaurants-6"), ("hcmc", "hcmc-2")])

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

    def test_only_machine_owned_grids_grow_and_replay_keeps_fixed_coordinates(
        self,
    ) -> None:
        book = Workbook("test-workbook", "test-token")
        with (
            patch("trending.live_discovery_sheets.requests.get") as read,
            patch("trending.live_discovery_sheets.requests.post") as write,
        ):
            for result_grid_size, result_columns in ((1000, 13), (1001, 20)):
                read.return_value.json.return_value = {
                    "sheets": [
                        {
                            "properties": {
                                "title": RESULTS,
                                "sheetId": 1,
                                "gridProperties": {
                                    "rowCount": result_grid_size,
                                    "columnCount": result_columns,
                                },
                            }
                        },
                        {
                            "properties": {
                                "title": RUNS,
                                "sheetId": 2,
                                "gridProperties": {"rowCount": 1000, "columnCount": 26},
                            }
                        },
                        {
                            "properties": {
                                "title": "Human Curated",
                                "sheetId": 3,
                                "gridProperties": {"rowCount": 1000, "columnCount": 26},
                            }
                        },
                    ]
                }
                book.write(
                    {
                        RESULTS: [(1001, ["branch-key", *([""] * 19)])],
                        RUNS: [(2, ["run-key"])],
                    }
                )
            with self.assertRaisesRegex(ValueError, "only write"):
                book.write({"Human Curated": [(2, ["protected"])]})
        self.assertEqual(write.call_count, 3)
        resize, first_write, replay = write.call_args_list
        self.assertEqual(
            resize.kwargs["json"],
            {
                "requests": [
                    {
                        "appendDimension": {
                            "sheetId": 1,
                            "dimension": "ROWS",
                            "length": 1,
                        }
                    },
                    {
                        "appendDimension": {
                            "sheetId": 1,
                            "dimension": "COLUMNS",
                            "length": 7,
                        }
                    },
                ],
            },
        )
        self.assertEqual(first_write.kwargs["json"], replay.kwargs["json"])
        self.assertEqual(
            first_write.kwargs["json"]["data"][0]["range"], "'LoScraper Results'!A1001"
        )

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
