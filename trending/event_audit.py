"""Explain event coverage from the same eligibility rules that Encore reads."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from psycopg import Connection
from psycopg.rows import class_row

# Count events once even when several publishers contribute evidence. The latest
# observation gives reviewers a starting point, not a substitute for the verdict.
EVENT_AUDIT = """
WITH cities(slug) AS (VALUES ('hanoi'), ('hcmc'), ('danang'))
SELECT cities.slug AS city, event.item_id::text AS event_id, event.reason,
       event.payload->>'section' AS section, event.payload->>'venue_name' AS venue,
       event.payload->'next_occurrence'->>'precision' AS precision,
       (nullif(event.payload->>'image_url', '') IS NOT NULL) AS has_image,
       latest.source_url, latest.verified_at
FROM cities
CROSS JOIN LATERAL public.discovery_evaluate_all(now(), cities.slug) event
LEFT JOIN LATERAL (
    SELECT source_url, verified_at
    FROM public.discovery_observations
    WHERE item_id = event.item_id
    ORDER BY verified_at DESC NULLS LAST, source_url, id
    LIMIT 1
) latest ON true
WHERE event.kind = 'event'
ORDER BY cities.slug, event.reason, event.item_id
"""


@dataclass(frozen=True)
class EventDecision:
    """Retain the public source and the evaluator's reason for one event."""

    city: Literal["hanoi", "hcmc", "danang"]
    event_id: str
    reason: str
    section: Literal["weekly", "planning"] | None
    venue: str | None
    precision: Literal["time", "date"] | None
    has_image: bool
    source_url: str | None
    verified_at: datetime | None


def read_decisions(db: Connection[dict[str, object]]) -> list[EventDecision]:
    """Read a consistent snapshot without refreshing or publishing anything."""
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        with db.cursor(row_factory=class_row(EventDecision)) as cursor:
            return cursor.execute(EVENT_AUDIT).fetchall()


def decision_summary(decisions: list[EventDecision]) -> str:
    """Count unique IDs and expose an empty city even if it has no stored rows."""
    counts: dict[str, dict[str, int]] = {"hanoi": {}, "hcmc": {}, "danang": {}}
    seen: set[str] = set()
    for event in decisions:
        if event.event_id in seen:
            raise ValueError("Duplicate event identity from discovery evaluator")
        seen.add(event.event_id)
        city = counts[event.city]
        city[event.reason] = city.get(event.reason, 0) + 1
    lines = []
    for slug, reasons in counts.items():
        detail = ", ".join(f"{key}={value}" for key, value in sorted(reasons.items()))
        lines.append(f"{slug} · {detail or 'no stored events'}")
    return "\n".join(lines)
