"""Export an approval receipt from the canonical local Discover accounting ledger."""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg.rows import DictRow, class_row

from trending.engine import local_store
from trending.engine_store import (
    LIVE_DISCOVERY_CAMPAIGN,
    LIVE_DISCOVERY_OPENAI_CAP,
    LIVE_DISCOVERY_TOTAL_CAP,
    LIVE_DISCOVERY_WEB_SEARCH_LIMIT,
)
from trending.store import local_database_connection


@dataclass(frozen=True)
class ProviderBudget:
    """Separate the provider charge estimate from amounts charged to the cap."""

    provider: str
    requests: int
    committed_usd_micros: int
    estimated_actual_usd_micros: int
    unresolved_requests: int
    incomplete_responses: int


@dataclass(frozen=True)
class BudgetReceipt:
    """Pin the observed rollout reservations and identify any accounting hold."""

    campaign: str
    checked_at: str
    rollout_limit_usd_micros: int
    openai_limit_usd_micros: int
    rollout_committed_usd_micros: int
    openai_committed_usd_micros: int
    openai_web_search_limit: int
    openai_web_search_requests: int
    openai_web_search_remaining: int
    has_accounting_overrun: bool
    providers: tuple[ProviderBudget, ...]


def read_budget(db: psycopg.Connection[DictRow]) -> BudgetReceipt:
    """Read one consistent local snapshot, with no provider or write calls."""
    if not local_database_connection(db):
        raise ValueError("The budget receipt requires the local accounting ledger.")
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        providers = provider_balances(db)
        row = db.execute(
            """SELECT EXISTS (
                       SELECT 1 FROM discovery_engine_requests
                       WHERE actual_usd_micros > reserved_usd_micros
                   ) AS has_overrun,
                   (SELECT count(*) FROM discovery_engine_requests
                    WHERE campaign = %s AND provider = 'openai' AND operation = 'web_search'
                   ) AS web_search_requests""",
            (LIVE_DISCOVERY_CAMPAIGN,),
        ).fetchone()
        if row is None:
            raise ValueError("The accounting snapshot produced no result.")
    search_requests = int(row["web_search_requests"])
    return BudgetReceipt(
        campaign=LIVE_DISCOVERY_CAMPAIGN,
        checked_at=datetime.now(UTC).isoformat(),
        rollout_limit_usd_micros=LIVE_DISCOVERY_TOTAL_CAP,
        openai_limit_usd_micros=LIVE_DISCOVERY_OPENAI_CAP,
        rollout_committed_usd_micros=sum(
            item.committed_usd_micros for item in providers
        ),
        openai_committed_usd_micros=sum(
            item.committed_usd_micros for item in providers if item.provider == "openai"
        ),
        openai_web_search_limit=LIVE_DISCOVERY_WEB_SEARCH_LIMIT,
        openai_web_search_requests=search_requests,
        openai_web_search_remaining=max(0, LIVE_DISCOVERY_WEB_SEARCH_LIMIT - search_requests),
        has_accounting_overrun=row["has_overrun"],
        providers=providers,
    )


def provider_balances(db: psycopg.Connection[DictRow]) -> tuple[ProviderBudget, ...]:
    """Mirror the ledger's greatest-known-charge rule, including pending reservations."""
    with db.cursor(row_factory=class_row(ProviderBudget)) as cursor:
        cursor.execute(
            """SELECT provider, count(*) AS requests,
                   sum(greatest(reserved_usd_micros, coalesce(actual_usd_micros, 0)))::bigint
                       AS committed_usd_micros,
                   coalesce(sum(actual_usd_micros), 0)::bigint AS estimated_actual_usd_micros,
                   count(*) FILTER (WHERE status <> 'complete') AS unresolved_requests,
                   count(*) FILTER (WHERE result->>'status' = 'incomplete') AS incomplete_responses
               FROM discovery_engine_requests
               WHERE campaign = %s
               GROUP BY provider
               ORDER BY provider""",
            (LIVE_DISCOVERY_CAMPAIGN,),
        )
        return tuple(cursor.fetchall())


def main() -> None:
    """Write a new local receipt without changing the ledger."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        store = local_store(os.environ.get("OPENAI_DATABASE_URL"))
        try:
            receipt = read_budget(store.db)
        finally:
            store.close()
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(asdict(receipt), output, indent=2)
            output.write("\n")
    except (OSError, ValueError, psycopg.Error):
        parser.exit(
            2,
            "Could not read the local accounting ledger or create the budget receipt.\n",
        )


if __name__ == "__main__":
    main()
