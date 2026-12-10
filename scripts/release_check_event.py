"""Import the same controlled release-check event twice via the scraper store."""
from datetime import datetime, timedelta, timezone
import json
import os
from urllib.parse import urlsplit

from trending.model import Candidate, Occurrence
from trending.store import Store


def main() -> None:
    """Print the stable event identity for the shared API and app check."""
    dsn = os.environ["LO_DATABASE_URL"]
    connection = urlsplit(dsn)
    if connection.hostname != "127.0.0.1" or connection.path != "/lo_setup_check_release":
        raise ValueError("The release check requires its disposable loopback database")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    source_url = "https://example.invalid/lo-release-check/hanoi-workshop"
    candidate = Candidate(
        "release-check", "Release check", source_url, "Xưởng thủ công kiểm thử", "event",
        venue_name="Xưởng kiểm thử", address="12 Tràng Tiền, Hà Nội", city_slug="hanoi",
        category="workshop", published_at=now.isoformat(), verified_at=now.isoformat(),
        location_evidence=source_url,
        occurrences=[Occurrence(
            (now + timedelta(minutes=45)).isoformat(),
            (now + timedelta(minutes=105)).isoformat(),
        )],
    )
    store = Store(dsn)
    try:
        store.register(candidate.source_slug, candidate.source_name, True)
        first = store.upsert(candidate, now)
        second = store.upsert(candidate, now)
        if first != second:
            raise RuntimeError(f"Reimport changed the event ID from {first} to {second}")
        print(json.dumps({"id": str(first), "title": candidate.title, "source_url": source_url}))
    finally:
        store.close()


if __name__ == "__main__":
    main()
