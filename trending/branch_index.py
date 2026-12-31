"""Index only editor-approved branch descriptions using the shared search budget."""

import argparse
import hashlib
import json
import os
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from uuid import UUID

import psycopg
from psycopg.rows import class_row

MODEL = "text-embedding-3-small"
DIMENSIONS = 1536
MAX_BRANCHES = 500
TIMEOUT_SECONDS = 12
INDEX_LOCK = 79132281
Embed = Callable[[str], list[float]]
Database = psycopg.Connection[tuple[object, ...]]


@dataclass(frozen=True)
class Branch:
    """Keep identity separate from the text sent to the model."""

    place_id: UUID
    approved_text: str
    fingerprint: str | None

    def digest(self) -> str:
        """Changing model or text requires a fresh vector."""
        return hashlib.sha256(f"{MODEL}:{self.approved_text}".encode()).hexdigest()


def validate(payload: object) -> list[float]:
    """Reject malformed responses before touching the index."""
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise TypeError("Missing embedding data")
    rows = payload["data"]
    if len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError("Expected a single branch")
    vector = rows[0].get("embedding")
    if not isinstance(vector, list) or len(vector) != DIMENSIONS:
        raise ValueError("Unexpected dimensions")
    if not all(type(x) in (float, int) and isfinite(x) for x in vector) or not any(
        vector
    ):
        raise ValueError("Invalid embedding")
    return [float(x) for x in vector]


def embed(text: str) -> list[float]:
    """One request per reservation. Never replay an ambiguous provider response."""
    request = urllib.request.Request(
        "https://api.openai.com/v1/embeddings",
        data=json.dumps({"input": text, "model": MODEL}).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return validate(json.load(response))


def pending(db: Database) -> list[Branch]:
    """Skip expired evidence and unchanged branches before applying the batch limit."""
    with db.cursor(row_factory=class_row(Branch)) as cursor:
        cursor.execute(
            """
            SELECT e.place_id,e.approved_text,v.fingerprint
            FROM lo_search.evidence e
            JOIN public.places p ON p.id=e.place_id
            LEFT JOIN lo_search.vectors v ON v.place_id=e.place_id
            WHERE p.is_active AND e.approved AND e.verified_until>now()
              AND coalesce(p.business_status,'') NOT IN ('CLOSED_PERMANENTLY','CLOSED_TEMPORARILY')
              AND (v.place_id IS NULL OR v.model<>%s)
            ORDER BY e.place_id LIMIT %s
        """,
            (MODEL, MAX_BRANCHES),
        )
        return cursor.fetchall()


def store(db: Database, branch: Branch, vector: list[float]) -> int:
    """Lock and recheck consent so an in-flight request cannot restore revoked data."""
    return db.execute(
        """
        INSERT INTO lo_search.vectors(place_id,model,fingerprint,embedding)
        SELECT place_id,%s,%s,%s FROM lo_search.evidence
        WHERE place_id=%s AND approved_text=%s AND approved AND verified_until>now()
        FOR UPDATE
        ON CONFLICT (place_id) DO UPDATE SET model=excluded.model,
          fingerprint=excluded.fingerprint,embedding=excluded.embedding
    """,
        (
            MODEL,
            branch.digest(),
            json.dumps(vector),
            branch.place_id,
            branch.approved_text,
        ),
    ).rowcount


def refresh(db: Database, provider: Embed) -> int:
    """Serialize scheduled workers. Reserve in a committed statement before each call."""
    if not db.autocommit:
        raise ValueError("Autocommit required")
    lock = db.execute("SELECT pg_try_advisory_lock(%s)", (INDEX_LOCK,)).fetchone()
    if lock != (True,):
        raise RuntimeError("Index already running")
    written = 0
    try:
        for branch in pending(db):
            cost = len(branch.approved_text.encode())
            if db.execute("SELECT lo_search.reserve(%s)", (cost,)).fetchone() != (
                True,
            ):
                raise RuntimeError("Embedding budget exhausted")
            written += store(db, branch, provider(branch.approved_text))
        return written
    finally:
        db.execute("SELECT pg_advisory_unlock(%s)", (INDEX_LOCK,))


def main() -> None:
    """Default to counting pending rows. Use a dedicated direct or session connection."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.apply and not os.environ.get("OPENAI_API_KEY"):
        parser.error("Missing OPENAI_API_KEY")
    with psycopg.connect(os.environ["LO_SEARCH_DATABASE_URL"], autocommit=True) as db:
        if args.apply:
            print("Indexed", refresh(db, embed))
        else:
            print("Pending in batch", len(pending(db)))


if __name__ == "__main__":
    main()
