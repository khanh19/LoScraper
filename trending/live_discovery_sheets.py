"""Exchange weekly Discover leads and source checks with the review workbook."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import TypeVar
from urllib.parse import urlencode

import requests

from trending.live_discovery_review import (
    RANKED_VENUE_COUNT,
    VENUE_REVIEW_DAYS,
    public_https,
)
from trending.live_discovery_sample import CATALOG
from trending.model import canonical

CITY_TABS = {"hanoi": "Hà Nội", "hcmc": "TP.HCM", "danang": "Đà Nẵng · đề xuất"}
HUMAN_CURATED = "Human Curated"
RESULTS = "LoScraper Results"
RUNS = "LoScraper Runs"
QueueEntry = TypeVar("QueueEntry")


@dataclass(frozen=True)
class Seed:
    """A workbook suggestion linked to its original row ID."""

    city: str
    theme: str
    row_id: str
    venue: str
    url: str
    branch_address: str = ""
    human_curated: bool = False


def seed_rows(
    rows: list[list[str]], *, city: str, themes: dict[str, str]
) -> list[Seed]:
    """Read only the public evidence fields used by source collection."""
    seeds = []
    for row in rows:
        if len(row) < 7 or not row[0] or not public_https(row[4]):
            continue
        label = row[17] if len(row) > 17 and row[17] else row[2]
        seeds.append(
            Seed(city, themes.get(label.casefold(), row[2]), row[0], row[6], row[4])
        )
    return seeds


def human_seed_rows(
    rows: list[list[str]], *, themes: dict[str, str], supported: set[tuple[str, str]],
) -> list[Seed]:
    """Accept filled review slots, including exact-address leads that need a link."""
    cities = {tab.split(" ·")[0].casefold(): city for city, tab in CITY_TABS.items()}
    seeds = []
    for row in rows:
        cells = [*row, *([""] * (19 - len(row)))]
        city = cities.get(cells[0].strip().casefold(), "")
        row_id = cells[1].strip()
        label = cells[18].strip() or cells[3].strip()
        theme = themes.get(label.casefold(), label)
        name, address = cells[7].strip(), cells[8].strip()
        links = (cells[5].strip(), cells[16].strip())
        link = next((value for value in links if public_https(value)), "")
        if row_id and (city, theme) in supported and (link or name or address):
            seeds.append(Seed(city, theme, row_id, name, link, address, True))
    return seeds


def work_queue(
    seeds: list[Seed], *, limit: int, offset: int,
    priority: frozenset[tuple[str, str]] = frozenset(),
) -> list[Seed]:
    """Reserve each city a share and rotate through its distinct source links."""
    queues = []
    for city in CITY_TABS:
        city_seeds = sorted(
            (seed for seed in seeds if seed.city == city and seed.url),
            key=lambda seed: ((seed.city, seed.theme) not in priority, not seed.human_curated),
        )
        urls: dict[str, Seed] = {}
        for seed in city_seeds:
            urls.setdefault(canonical(seed.url), seed)
        selected = [seed for seed in urls.values() if (city, seed.theme) in priority]
        remaining = [seed for seed in urls.values() if (city, seed.theme) not in priority]
        queues.append(rotate(selected, offset) + rotate(remaining, offset))
    return [
        queue[index] for index in range(limit) for queue in queues if index < len(queue)
    ][:limit]


def rotate(entries: list[QueueEntry], offset: int) -> list[QueueEntry]:
    """Advance through equally ranked sources each week."""
    start = offset % len(entries) if entries else 0
    return entries[start:] + entries[:start]


def upsert_rows(
    existing: list[list[str]], incoming: list[list[str]]
) -> list[tuple[int, list[str]]]:
    """Resolve fixed row coordinates, allowing a replay after a lost response."""
    index = {row[0]: number for number, row in enumerate(existing, 1) if row and row[0]}
    if len(index) != sum(bool(row and row[0]) for row in existing):
        raise ValueError("The destination contains duplicate row keys.")
    changes = {}
    next_row = len(existing) + 1
    for row in incoming:
        if row[0] not in index:
            index[row[0]] = next_row
            next_row += 1
        changes[index[row[0]]] = row
    return sorted(changes.items())


class Workbook:
    """Use the access token minted for the GitHub job."""

    def __init__(self, workbook_id: str, token: str) -> None:
        self.endpoint = f"https://sheets.googleapis.com/v4/spreadsheets/{workbook_id}"
        self.headers = {"Authorization": f"Bearer {token}"}

    def read(self, tab: str, cells: str) -> list[list[str]]:
        query = urlencode({"ranges": f"'{tab}'!{cells}"})
        response = requests.get(
            f"{self.endpoint}/values:batchGet?{query}",
            headers=self.headers,
            timeout=30,
        )
        response.raise_for_status()
        return [
            [str(value) for value in row]
            for row in response.json()["valueRanges"][0].get("values", [])
        ]

    def write(self, changes: dict[str, list[tuple[int, list[str]]]]) -> None:
        if changes.keys() - {RESULTS, RUNS}:
            raise ValueError(
                "Workbook sync can only write to the Results and Runs tabs."
            )
        data = [
            {"range": f"'{tab}'!A{number}", "values": [row]}
            for tab, entries in changes.items()
            for number, row in entries
        ]
        if data:
            self.ensure_capacity(
                {
                    tab: (
                        max(number for number, _ in entries),
                        max(len(row) for _, row in entries),
                    )
                    for tab, entries in changes.items()
                    if entries
                }
            )
            response = requests.post(
                f"{self.endpoint}/values:batchUpdate",
                headers=self.headers,
                json={"valueInputOption": "RAW", "data": data},
                timeout=30,
            )
            response.raise_for_status()

    def ensure_capacity(self, required: dict[str, tuple[int, int]]) -> None:
        """Grow the two machine-owned grids before writing new rows or columns."""
        response = requests.get(
            self.endpoint,
            headers=self.headers,
            params={
                "fields": "sheets(properties(sheetId,title,gridProperties(rowCount,columnCount)))"
            },
            timeout=30,
        )
        response.raise_for_status()
        grids = {
            sheet["properties"]["title"]: sheet["properties"]
            for sheet in response.json()["sheets"]
        }
        if required.keys() - grids.keys():
            raise ValueError("The workbook is missing a sync destination tab.")
        expansions = []
        for tab, (last_row, last_column) in required.items():
            grid = grids[tab]
            dimensions = (
                ("ROWS", "rowCount", last_row),
                ("COLUMNS", "columnCount", last_column),
            )
            for dimension, property_name, required_size in dimensions:
                extra = required_size - grid["gridProperties"][property_name]
                if extra > 0:
                    expansions.append(
                        {
                            "appendDimension": {
                                "sheetId": grid["sheetId"],
                                "dimension": dimension,
                                "length": extra,
                            },
                        }
                    )
        if expansions:
            requests.post(
                f"{self.endpoint}:batchUpdate",
                headers=self.headers,
                json={"requests": expansions},
                timeout=30,
            ).raise_for_status()


def reviewed_theme_rows(
    rows: list[list[str]], *, as_of: date,
) -> tuple[dict[tuple[str, str], set[str]], dict[tuple[str, str], set[str]]]:
    """Read current exact-branch decisions, excluding provisional source rows."""
    reviewed: dict[tuple[str, str], set[str]] = {}
    verified: dict[tuple[str, str], set[str]] = {}
    for row in rows[1:]:
        if len(row) < 20 or row[11] not in {"Verified", "Held"}:
            continue
        city, theme, branch = row[0].split("|", 2) if row[0].count("|") == 2 else ("", "", "")
        if city not in CITY_TABS or not branch or branch != row[4] or not row[18]:
            continue
        try:
            review_age = (as_of - date.fromisoformat(row[18])).days
        except ValueError:
            continue
        if not 0 <= review_age <= VENUE_REVIEW_DAYS:
            continue
        scope = (city, theme)
        reviewed.setdefault(scope, set()).update(key.strip() for key in row[19].split(",") if key.strip())
        if row[11] == "Verified":
            verified.setdefault(scope, set()).add(branch)
    return reviewed, verified


def ready_gap_themes(
    seeds: list[Seed], rows: list[list[str]], *, as_of: date,
) -> list[tuple[str, str]]:
    """Rank only incomplete themes whose workbook leads have current dispositions."""
    reviewed, verified = reviewed_theme_rows(rows, as_of=as_of)
    expected: dict[tuple[str, str], set[str]] = {}
    for seed in seeds:
        expected.setdefault((seed.city, seed.theme), set()).add(seed.row_id)
    ready = (
        scope for scope, required in expected.items()
        if required <= reviewed.get(scope, set()) and len(verified.get(scope, set())) < RANKED_VENUE_COUNT
    )
    return sorted(ready, key=lambda scope: (-len(verified.get(scope, set())), scope))


def prepare(
    book: Workbook, *, output: Path, week: int,
    priority: frozenset[tuple[str, str]] = frozenset(),
    include_human_curated: bool = False,
    review_day: date | None = None,
) -> None:
    """Save the complete seed snapshot and a bounded publisher fetch queue."""
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    supported = {
        (city, theme["id"]) for theme in catalog["themes"] for city in theme["cities"]
    }
    if unknown := priority - supported:
        invalid_pairs = ", ".join(f"{city}:{theme}" for city, theme in sorted(unknown))
        raise ValueError(f"Priority themes are outside the approved catalog: {invalid_pairs}")
    aliases = {
        label.casefold(): theme["id"]
        for theme in catalog["themes"]
        for label in (theme["vi"], theme["en"])
    }
    seeds = [
        seed
        for city, tab in CITY_TABS.items()
        for seed in seed_rows(book.read(tab, "A6:R"), city=city, themes=aliases)
    ]
    if include_human_curated:
        seeds.extend(human_seed_rows(
            book.read(HUMAN_CURATED, "A6:S"), themes=aliases, supported=supported,
        ))
    stable_ids = {(seed.city, seed.row_id) for seed in seeds}
    if len(stable_ids) != len(seeds):
        raise ValueError("The input workbook contains a duplicate row ID within a city.")
    output.mkdir(mode=0o700, exist_ok=True)
    (output / "seeds.json").write_text(
        json.dumps([asdict(seed) for seed in seeds]), encoding="utf-8"
    )
    if review_day is not None:
        ready = ready_gap_themes(seeds, book.read(RESULTS, "A1:T"), as_of=review_day)
        if priority:
            ready = [scope for scope in ready if scope in priority]
        (output / "gap-themes.txt").write_text(
            "".join(f"{city}:{theme}\n" for city, theme in ready[:3]), encoding="utf-8",
        )
    with (output / "queue.jsonl").open("w", encoding="utf-8") as receipt:
        for seed in work_queue(seeds, limit=15, offset=week * 5, priority=priority):
            receipt.write(
                json.dumps(
                    {
                        "status": "complete",
                        "city": seed.city,
                        "theme": seed.theme,
                        "leads": [{"url": seed.url}],
                    }
                )
                + "\n"
            )


def publish_checks(
    book: Workbook,
    directory: Path,
    *,
    manifest: Path,
    run_key: str,
    day: str,
) -> None:
    """Report fetched sources as pending review and preserve verified venue rows."""
    seeds = [
        Seed(**row)
        for row in json.loads((directory / "seeds.json").read_text(encoding="utf-8"))
    ]
    captured_manifest = manifest.read_bytes()
    reports = [json.loads(line) for line in captured_manifest.decode("utf-8").splitlines()]
    checks = {(row["city"], canonical(row["url"])): row for row in reports}
    existing = book.read(RESULTS, "A1:M")
    reviewed = {
        row[5] for row in existing[1:] if len(row) > 11 and row[11] == "Verified"
    }
    rows = [
        seed_result(seed, checks[(seed.city, canonical(seed.url))], day=day)
        for seed in seeds
        if seed.url and seed.row_id not in reviewed and (seed.city, canonical(seed.url)) in checks
    ]
    rows.extend(
        seed_result(seed, {"reason": "Human-curated branch needs a public source link."}, day=day)
        for seed in seeds if seed.human_curated and not seed.url and seed.row_id not in reviewed
    )
    seeded_urls = {(seed.city, canonical(seed.url)) for seed in seeds if seed.url}
    rows.extend(
        fresh_results(
            directory / "fresh.jsonl", checks=checks, excluded=seeded_urls, day=day
        )
    )
    verified_keys = {
        row[0] for row in existing[1:] if len(row) > 11 and row[11] == "Verified"
    }
    rows = list({row[0]: row for row in rows if row[0] not in verified_keys}.values())
    summary = [
        run_key,
        day,
        "Weekly source review",
        str(len(seeds)),
        str(len({canonical(seed.url) for seed in seeds if seed.url})),
        str(len(rows)),
        "0",
        str(len(rows)),
        "Source checks only. Branch and photo review still required.",
        "",
    ]
    (directory / "review-intake.json").write_text(
        json.dumps({
            "run_id": run_key,
            "checked_on": day,
            "status": "awaiting_branch_and_photo_review",
            "source_manifest_sha256": hashlib.sha256(captured_manifest).hexdigest(),
            "workbook_seeds": sum(not seed.human_curated for seed in seeds),
            "human_curated_seeds": sum(seed.human_curated for seed in seeds),
            "results": [
                {
                    "id": row[0], "city": row[1], "theme": row[2], "venue": row[3],
                    "original_row_id": row[5], "source_url": row[6], "checked_on": row[10],
                    "status": row[11], "reason": row[12],
                }
                for row in rows
            ],
        }, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    book.write(
        {
            RESULTS: upsert_rows(existing, rows),
            RUNS: upsert_rows(book.read(RUNS, "A1:J"), [summary]),
        }
    )


def fresh_results(
    receipt: Path,
    *,
    checks: dict[tuple[str, str], dict[str, str]],
    excluded: set[tuple[str, str]],
    day: str,
) -> list[list[str]]:
    """Keep new publisher leads visible while they await branch review."""
    rows = []
    for line in receipt.read_text(encoding="utf-8").splitlines():
        search = json.loads(line)
        city, theme = search["city"], search["theme"]
        if search["status"] != "complete":
            continue
        for lead in search["leads"]:
            url = lead["url"]
            key = (city, canonical(url))
            if key in excluded or key not in checks:
                continue
            seed = Seed(city, theme, "", lead["title"], url)
            row = seed_result(seed, checks[key], day=day)
            row[0] = f"{city}|{theme}|source:{key[1]}"
            rows.append(row)
    return rows


def seed_result(seed: Seed, report: dict[str, str], *, day: str) -> list[str]:
    """Keep provisional seed results distinct from exact branch approvals."""
    return [
        f"{seed.city}|{seed.theme}|seed:{seed.row_id}",
        CITY_TABS[seed.city].split(" ·")[0],
        seed.theme,
        seed.venue,
        "Pending exact place ID",
        seed.row_id,
        seed.url,
        "",
        "",
        "",
        day,
        "Held",
        report.get("reason", "Source fetched. Branch and photo review pending."),
    ]


def main() -> None:
    """Prepare source intake or retry writeback for an existing receipt."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "sync"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--week", type=int, default=0)
    parser.add_argument(
        "--priority", action="append", default=[], metavar="CITY:THEME",
        help="Give a city-theme pair first access to that city's source slots. May be repeated.",
    )
    parser.add_argument("--include-human-curated", action="store_true",
                        help="Read filled Human Curated slots in a private run.")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--run-key")
    parser.add_argument("--day")
    args = parser.parse_args()
    book = Workbook(os.environ["DISCOVER_SHEET_ID"], os.environ["DISCOVER_SHEET_TOKEN"])
    if args.operation == "prepare":
        priority = set()
        for pair in args.priority:
            city, delimiter, theme = pair.partition(":")
            if not delimiter or not city or not theme:
                parser.error("Use CITY:THEME for each priority.")
            priority.add((city, theme))
        try:
            prepare(
                book, output=args.directory, week=args.week, priority=frozenset(priority),
                include_human_curated=args.include_human_curated,
                review_day=date.fromisoformat(args.day) if args.day else None,
            )
        except ValueError as error:
            parser.error(str(error))
    elif args.manifest and args.run_key and args.day:
        publish_checks(
            book,
            args.directory,
            manifest=args.manifest,
            run_key=args.run_key,
            day=args.day,
        )
    else:
        parser.error("Sync requires --manifest, --run-key and --day.")


if __name__ == "__main__":
    main()
