"""Compare reviewed search cases with the public catalog without calling providers."""

import argparse
import csv
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypeGuard
from uuid import UUID

import psycopg
from psycopg.rows import class_row

City = Literal["hanoi", "hcmc", "danang"]


@dataclass(frozen=True)
class Case:
    """Expected identity shared with the backend search benchmark."""

    city: City
    place_id: UUID
    address: str


@dataclass(frozen=True)
class Listing:
    """Only the public fields needed to check eligibility."""

    slug: str
    address: str | None
    eligible: bool


def is_city(value: str) -> TypeGuard[City]:
    """Accept only supported city slugs."""
    return value in {"hanoi", "hcmc", "danang"}


def cases(path: Path) -> Iterator[Case]:
    """Read the backend's five-column CSV without recording query text."""
    with path.open(encoding="utf-8", newline="") as source:
        for city, _, _, key, address in csv.reader(source):
            if not is_city(city):
                raise ValueError("Unknown benchmark city")
            yield Case(city, UUID(key), address)


def issue(case: Case, listing: Listing | None) -> str | None:
    """Keep data gaps distinct from ranking errors."""
    if listing is None:
        return "missing"
    if listing.slug != case.city:
        return "wrong city"
    if not listing.eligible:
        return "inactive or closed"
    if listing.address != case.address:
        return "address changed"
    return None


def audit(path: Path, database: str) -> int:
    """Check one consistent snapshot and report only branch identifiers and reasons."""
    batch = list(cases(path))
    failures = 0
    with (
        psycopg.connect(database) as db,
        db.cursor(row_factory=class_row(Listing)) as cursor,
    ):
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        for case in batch:
            cursor.execute(
                """
                SELECT c.slug, p.address, p.is_active IS TRUE AND
                    coalesce(p.business_status, '') NOT IN ('CLOSED_PERMANENTLY', 'CLOSED_TEMPORARILY')
                    AS eligible
                FROM public.places p JOIN public.cities c ON c.id=p.city_id WHERE p.id=%s
                """,
                (case.place_id,),
            )
            reason = issue(case, cursor.fetchone())
            if reason:
                print(case.city, case.place_id, reason)
                failures += 1
    print(f"{failures} data gaps in {len(batch)} cases")
    return int(bool(failures) or not batch)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    raise SystemExit(audit(parser.parse_args().csv, os.environ["LO_SEARCH_TEST_DB"]))
