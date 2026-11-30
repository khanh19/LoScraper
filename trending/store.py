"""Persist discovery evidence and provider reservations in PostgreSQL."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from hashlib import sha256
from typing import Literal, Protocol
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from trending.model import CONFIRMED_SCHEDULE_CONFLICT, Candidate, parse_time

SOURCE_UPSERT = """INSERT INTO discovery_sources(slug,name,enabled,platform) VALUES (%s,%s,%s,%s)
ON CONFLICT(slug) DO UPDATE SET name=excluded.name,enabled=excluded.enabled,platform=excluded.platform"""

IMAGE_PERMISSIONS_REVOKE = (
    "UPDATE discovery_image_permissions SET revoked=true WHERE NOT (id=ANY(%s::text[]))"
)

IMAGE_PERMISSION_UPSERT = """INSERT INTO discovery_image_permissions(id,policy,revoked) VALUES (%s,%s,%s)
ON CONFLICT(id) DO UPDATE SET policy=excluded.policy,revoked=excluded.revoked"""

REFRESH_TARGETS = """SELECT o.source_url,o.entry_key,i.city_slug,o.verified_at
FROM discovery_observations o JOIN discovery_items i ON i.id=o.item_id
JOIN discovery_sources s ON s.slug=o.source_slug
WHERE o.source_slug=%s AND s.platform='web' AND s.enabled AND o.status='active'
AND (%s::text IS NULL OR i.city_slug=%s)
AND ((i.kind='place' AND o.published_at BETWEEN %s::timestamptz-interval '7 days' AND %s)
  OR (i.kind='event' AND (o.schedule_held_at > %s::timestamptz-interval '7 days'
       OR EXISTS (SELECT 1 FROM discovery_occurrences x
       WHERE x.observation_id=o.id AND x.ends_at>%s AND x.starts_at<%s::timestamptz+interval '30 days'))))
ORDER BY GREATEST(o.verified_at,o.schedule_held_at),o.source_url,o.entry_key"""

PLACE_MATCH = """SELECT p.id FROM places p JOIN cities c ON c.id=p.city_id
WHERE p.is_active AND c.slug=%s AND lower(trim(p.name))=lower(trim(%s))
  AND lower(trim(p.address))=lower(trim(%s)) LIMIT 2"""

ITEM_UPDATE = """UPDATE discovery_items SET kind=%s,city_slug=%s,category=%s,title_vi=%s,
description_vi=%s,original_title=%s,venue_name=%s,address=%s,place_id=%s,updated_at=now() WHERE id=%s"""

ITEM_INSERT = """INSERT INTO discovery_items(kind,city_slug,category,title_vi,description_vi,
original_title,venue_name,address,place_id,fingerprint) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id"""

OBSERVATION_UPSERT = """INSERT INTO discovery_observations
(item_id,source_slug,source_url,entry_key,owner_key,content_hash,original_text,location_evidence,published_at,verified_at,status,image_url,metrics,facts)
VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'active',%s,%s,%s)
ON CONFLICT(source_slug,source_url,entry_key) DO UPDATE SET
    owner_key=excluded.owner_key,content_hash=excluded.content_hash,original_text=excluded.original_text,
    location_evidence=excluded.location_evidence,published_at=excluded.published_at,
    previous_metrics=CASE WHEN discovery_observations.verified_at < excluded.verified_at - interval '1 hour'
        THEN discovery_observations.metrics ELSE discovery_observations.previous_metrics END,
    previous_observed_at=CASE WHEN discovery_observations.verified_at < excluded.verified_at - interval '1 hour'
        THEN discovery_observations.verified_at ELSE discovery_observations.previous_observed_at END,
    metrics=excluded.metrics,verified_at=excluded.verified_at,status='active',schedule_held_at=NULL,
    image_url=excluded.image_url,facts=excluded.facts
RETURNING id"""

SESSION_DELETE = "DELETE FROM discovery_occurrences WHERE observation_id=%s"

SESSION_INSERT = """INSERT INTO discovery_occurrences(observation_id,starts_at,ends_at,precision)
SELECT %s, starts_at, ends_at, precision
FROM unnest(%s::timestamptz[], %s::timestamptz[], %s::text[])
    AS sessions(starts_at, ends_at, precision)
ON CONFLICT DO NOTHING"""

RUN_INSERT = """INSERT INTO discovery_ingestion_runs
(id,source_slug,city_slug,status,heartbeat_at,requested_cities,requested_sources,diagnostics)
VALUES (%s,%s,%s,'running',now(),%s,%s,%s)"""

RUN_PROGRESS = """UPDATE discovery_ingestion_runs SET heartbeat_at=now(),
accepted=%s,rejected=%s,failed=%s,diagnostics=%s,status=%s,
finished_at=CASE WHEN %s='running' THEN NULL ELSE COALESCE(finished_at,now()) END WHERE id=%s"""

RUN_CLEANUP = (
    "DELETE FROM discovery_ingestion_runs WHERE started_at < now() - interval '30 days'"
)

ITEM_CLEANUP = "DELETE FROM discovery_items WHERE updated_at < now() - interval '90 days' AND NOT EXISTS (SELECT 1 FROM discovery_observations o WHERE o.item_id=discovery_items.id AND o.verified_at > now() - interval '90 days')"

# Use the collector's statements to check its grants without executing writes.
WEBSITE_COLLECTION_PLANS = (
    ("source_registration", SOURCE_UPSERT),
    ("image_permission_revoke", IMAGE_PERMISSIONS_REVOKE),
    ("image_permission_upsert", IMAGE_PERMISSION_UPSERT),
    ("refresh_selection", REFRESH_TARGETS),
    ("place_match", PLACE_MATCH),
    ("item_update", ITEM_UPDATE),
    ("item_insert", ITEM_INSERT),
    ("observation_upsert", OBSERVATION_UPSERT),
    ("session_replace", SESSION_DELETE),
    ("session_insert", SESSION_INSERT),
    ("receipt_insert", RUN_INSERT),
    ("receipt_update", RUN_PROGRESS),
    ("receipt_cleanup", RUN_CLEANUP),
    ("item_cleanup", ITEM_CLEANUP),
)


class DatabaseTargetError(ValueError):
    """Stop collection when the live connection disagrees with the approved target."""


class ConnectedDatabase(Protocol):
    """Only connection identity is needed when checking the database target."""

    @property
    def info(self) -> psycopg.ConnectionInfo: ...


DatabaseRow = dict[str, object]
PILOT_BRIGHTDATA_LIMIT = 9
PILOT_SERPAPI_LIMIT = 6
PILOT_PLATFORM_LIMIT = 3
RunStatus = Literal["running", "complete", "partial", "failed"]
JobStatus = Literal["reserved", "unknown", "submitted", "complete", "failed"]


@dataclass(frozen=True, kw_only=True)
class ObservationFacts:
    """Represent the facts object queried by the backend eligibility SQL."""

    version: int
    authority_type: str
    verified_venue_id: str
    image_association_verified: bool
    image_permission_id: object
    evidence_locator: str
    kind: str
    city_slug: str | None
    category: str
    title_vi: str
    description_vi: str
    original_title: str
    venue_name: str
    address: str
    price_text: str | None
    place_id: str | None


def validate_expected_target(expected: str | None) -> None:
    """Reject an absent or malformed deployment target before connecting."""
    if not expected:
        raise DatabaseTargetError("missing_database_target")
    if not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise DatabaseTargetError("invalid_database_target")


def database_target(db: ConnectedDatabase, expected: str | None = None) -> str:
    """Identify the connected endpoint and login without exposing connection values."""
    info = db.info
    identity = [
        "lo-discovery-target-v1",
        info.host.lower().rstrip("."),
        info.port,
        info.dbname,
        info.user,
    ]
    fingerprint = sha256(
        json.dumps(identity, separators=(",", ":")).encode()
    ).hexdigest()
    if expected is not None and fingerprint != expected:
        raise DatabaseTargetError("database_target_mismatch")
    return fingerprint


class Store:
    """Own writes, retries and transactions for the discovery collector."""

    def __init__(self, url: str, *, expected_target: str | None = None) -> None:
        self.url = url
        self.expected_target = expected_target
        if expected_target is not None:
            validate_expected_target(expected_target)
        self.initial_reconnect = False
        try:
            self.db = self._connect()
        except (psycopg.OperationalError, psycopg.InterfaceError):
            self.initial_reconnect = True
            self.db = self._connect()

    def _connect(self) -> psycopg.Connection[DatabaseRow]:
        db = psycopg.connect(
            self.url, connect_timeout=10, autocommit=True, row_factory=dict_row
        )
        try:
            if self.expected_target is not None:
                database_target(db, self.expected_target)
            # A pooled session may retain older role defaults. Set the guard for each connection.
            db.execute("SET idle_in_transaction_session_timeout = '60s'")
        except (DatabaseTargetError, psycopg.Error):
            db.close()
            raise
        return db

    def reconnect(self) -> None:
        self.db.close()
        self.db = self._connect()

    def close(self) -> None:
        self.db.close()

    def register(
        self, slug: str, name: str, enabled: bool, platform: str = "web"
    ) -> None:
        self.db.execute(SOURCE_UPSERT, (slug, name, enabled, platform))

    def sync_image_permissions(self, records: list[dict[str, object]]) -> None:
        with self.db.transaction():
            self.db.execute(IMAGE_PERMISSIONS_REVOKE, ([p["id"] for p in records],))
            for p in records:
                self.db.execute(
                    IMAGE_PERMISSION_UPSERT,
                    (p["id"], Jsonb(p), bool(p.get("revoked", False))),
                )

    def refresh_targets(
        self, slug: str, now: datetime, city: str | None = None
    ) -> list[DatabaseRow]:
        """Existing website observations only; oldest checks first, no provider calls."""
        return self.db.execute(
            REFRESH_TARGETS, (slug, city, city, now, now, now, now, now)
        ).fetchall()

    def upsert(self, candidate: Candidate, now: datetime) -> str:
        """Commit one validated observation and its sessions as a unit."""
        reasons = candidate.validate(now)
        if reasons:
            raise ValueError(",".join(reasons))
        payload = candidate.payload()
        with self.db.transaction():
            self.db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended('lo-discovery-import',0))"
            )
            known, moving = self._find_observation(candidate, payload["fingerprint"])
            if known is not None:
                candidate = self._check_observation(candidate, known, now)
                if moving:
                    self.db.execute(
                        "UPDATE discovery_observations SET source_url=%s,entry_key=%s WHERE id=%s",
                        (candidate.source_url, candidate.entry_key, known["id"]),
                    )
            item_id, place_id = self._save_item(candidate, payload=payload, known=known)
            observation_id = self._save_observation(
                candidate,
                item_id=item_id,
                place_id=place_id,
                payload=payload,
            )
            self._replace_sessions(observation_id, candidate)
        return str(item_id)

    def _find_observation(
        self, candidate: Candidate, fingerprint: object
    ) -> tuple[DatabaseRow | None, bool]:
        known = self.db.execute(
            """SELECT o.id,o.item_id,i.kind,i.city_slug,i.fingerprint,o.published_at,o.verified_at,o.schedule_held_at
            FROM discovery_observations o JOIN discovery_items i ON i.id=o.item_id
            WHERE source_slug=%s AND source_url=%s AND entry_key=%s""",
            (candidate.source_slug, candidate.source_url, candidate.entry_key),
        ).fetchone()
        moving = False
        if (
            known is None
            and candidate.replaces_source_url
            and candidate.kind == "event"
            and candidate.platform == "web"
        ):
            known = self.db.execute(
                """SELECT o.id,o.item_id,i.kind,i.city_slug,i.fingerprint,
                o.published_at,o.verified_at,o.schedule_held_at
                FROM discovery_observations o JOIN discovery_items i ON i.id=o.item_id
                WHERE source_slug=%s AND source_url=%s AND entry_key=''""",
                (candidate.source_slug, candidate.replaces_source_url),
            ).fetchone()
            moving = known is not None
            if known is not None and known["fingerprint"] != fingerprint:
                raise ValueError("identity_conflict")
        if known is not None and (
            known["kind"] != candidate.kind or known["city_slug"] != candidate.city_slug
        ):
            raise ValueError("identity_conflict")
        return known, moving

    def _save_item(
        self,
        candidate: Candidate,
        *,
        payload: Mapping[str, object],
        known: DatabaseRow | None,
    ) -> tuple[UUID, UUID | None]:
        existing = (
            known
            or self.db.execute(
                "SELECT id AS item_id FROM discovery_items WHERE fingerprint=%s",
                (payload["fingerprint"],),
            ).fetchone()
        )
        # Only attach a place when its name, address, and city agree.
        matches = self.db.execute(
            PLACE_MATCH, (candidate.city_slug, candidate.venue_name, candidate.address)
        ).fetchall()
        place_id = matches[0]["id"] if len(matches) == 1 else None
        assert place_id is None or isinstance(place_id, UUID)
        values = (
            candidate.kind,
            candidate.city_slug,
            candidate.category,
            payload["title_vi"],
            payload["description_vi"],
            candidate.title,
            candidate.venue_name,
            candidate.address,
            place_id,
        )
        if existing is None:
            item_id = self._required_row(
                ITEM_INSERT, (*values, payload["fingerprint"])
            )["id"]
        else:
            item_id = existing["item_id"]
            if candidate.platform == "web":
                self.db.execute(ITEM_UPDATE, (*values, item_id))
        assert isinstance(item_id, UUID)
        return item_id, place_id

    def _save_observation(
        self,
        candidate: Candidate,
        *,
        item_id: UUID,
        place_id: UUID | None,
        payload: Mapping[str, object],
    ) -> UUID:
        title = payload["title_vi"]
        description = payload["description_vi"]
        assert isinstance(title, str) and isinstance(description, str)
        facts = ObservationFacts(
            version=1,
            authority_type=candidate.authority_type,
            verified_venue_id=candidate.verified_venue_id,
            image_association_verified=candidate.image_association_verified,
            image_permission_id=(candidate.image_permission or {}).get("id"),
            evidence_locator=candidate.evidence_locator,
            kind=candidate.kind,
            city_slug=candidate.city_slug,
            category=candidate.category,
            title_vi=title,
            description_vi=description,
            original_title=candidate.title,
            venue_name=candidate.venue_name,
            address=candidate.address,
            price_text=candidate.price_text,
            place_id=str(place_id) if place_id else None,
        )
        row = self._required_row(
            OBSERVATION_UPSERT,
            (
                item_id,
                candidate.source_slug,
                candidate.source_url,
                candidate.entry_key,
                payload["owner_key"],
                payload["content_hash"],
                payload["original_text"],
                candidate.location_evidence,
                candidate.published_at,
                candidate.verified_at,
                payload["image_url"],
                Jsonb(candidate.metrics),
                Jsonb(asdict(facts)),
            ),
        )
        observation_id = row["id"]
        assert isinstance(observation_id, UUID)
        return observation_id

    @staticmethod
    def _check_observation(
        candidate: Candidate, known: DatabaseRow, now: datetime
    ) -> Candidate:
        checked_at = parse_time(candidate.verified_at)
        verified_at = known["verified_at"]
        held_at = known["schedule_held_at"]
        assert checked_at is not None and isinstance(verified_at, datetime)
        assert held_at is None or isinstance(held_at, datetime)
        if checked_at < verified_at or (held_at and checked_at <= held_at):
            raise ValueError("stale_observation")

        # A rotating roundup date cannot rejuvenate an existing entry.
        original_publication = known["published_at"]
        if (
            not candidate.entry_key
            or candidate.kind != "place"
            or original_publication is None
        ):
            return candidate
        published_at = parse_time(candidate.published_at)
        assert published_at is not None and isinstance(original_publication, datetime)
        if published_at <= original_publication:
            return candidate
        candidate = replace(candidate, published_at=original_publication.isoformat())
        if candidate.validate(now):
            raise ValueError("stale_roundup_evidence")
        return candidate

    def _replace_sessions(self, observation_id: UUID, candidate: Candidate) -> None:
        # Replace sessions for this successfully parsed observation inside the write transaction.
        self.db.execute(SESSION_DELETE, (observation_id,))
        if not candidate.occurrences:
            return
        self.db.execute(
            SESSION_INSERT,
            (
                observation_id,
                [session.starts_at for session in candidate.occurrences],
                [session.ends_at for session in candidate.occurrences],
                [session.precision for session in candidate.occurrences],
            ),
        )

    def _required_row(self, statement: str, params: tuple[object, ...]) -> DatabaseRow:
        row = self.db.execute(statement, params).fetchone()
        if row is None:
            raise RuntimeError("expected_persistence_row")
        return row

    def cancel(
        self,
        source_slug: str,
        url: str,
        now: datetime,
        entry_key: str = "",
        *,
        confirmed: bool = False,
        kind: str | None = None,
        city: str | None = None,
    ) -> bool:
        with self.db.transaction():
            self.db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended('lo-discovery-import',0))"
            )
            result = self.db.execute(
                """UPDATE discovery_observations o SET status='cancelled',verified_at=%s,
                facts=o.facts || jsonb_build_object('publisher_confirmed_cancellation',
                    %s::boolean AND i.kind='event' AND s.platform='web')
                FROM discovery_items i, discovery_sources s
                WHERE o.item_id=i.id AND o.source_slug=s.slug AND s.enabled
                  AND o.source_slug=%s AND o.source_url=%s AND o.entry_key=%s
                  AND (%s::text IS NULL OR i.kind=%s) AND (%s::text IS NULL OR i.city_slug=%s)
                  AND o.verified_at<=%s AND (o.schedule_held_at IS NULL OR o.schedule_held_at<=%s)""",
                (
                    now,
                    confirmed,
                    source_slug,
                    url,
                    entry_key,
                    kind,
                    kind,
                    city,
                    city,
                    now,
                    now,
                ),
            )
            return result.rowcount == 1

    def hold_schedule(self, c: Candidate, now: datetime) -> bool:
        if (
            c.kind != "event"
            or c.platform != "web"
            or CONFIRMED_SCHEDULE_CONFLICT not in c.reasons
        ):
            return False
        previous_identity = (
            c.payload()["fingerprint"] if c.replaces_source_url else None
        )
        with self.db.transaction():
            self.db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended('lo-discovery-import',0))"
            )
            result = self.db.execute(
                """UPDATE discovery_observations o SET schedule_held_at=%s
                FROM discovery_items i, discovery_sources s
                WHERE o.item_id=i.id AND i.kind='event' AND i.city_slug=%s
                  AND s.slug=o.source_slug AND s.enabled AND s.platform='web'
                  AND o.source_slug=%s AND o.status='active'
                  AND ((o.source_url=%s AND o.entry_key=%s)
                    OR (o.source_url=%s AND o.entry_key='' AND i.fingerprint=%s))
                  AND o.verified_at<=%s AND (o.schedule_held_at IS NULL OR o.schedule_held_at<%s)""",
                (
                    now,
                    c.city_slug,
                    c.source_slug,
                    c.source_url,
                    c.entry_key,
                    c.replaces_source_url,
                    previous_identity,
                    now,
                    now,
                ),
            )
            return result.rowcount == 1

    def start_run(
        self,
        sources: list[str],
        cities: list[str],
        source: str = "__run__",
        parent_id: str | None = None,
    ) -> str:
        run_id = str(uuid4())
        self.db.execute(
            RUN_INSERT,
            (
                run_id,
                source,
                cities[0] if len(cities) == 1 else None,
                cities,
                sources,
                Jsonb({"parent_id": parent_id} if parent_id else {}),
            ),
        )
        return run_id

    def progress(
        self,
        run_id: str,
        accepted: int,
        rejected: int,
        failed: int,
        diagnostics: Mapping[str, object],
        status: RunStatus = "running",
    ) -> None:
        self.db.execute(
            RUN_PROGRESS,
            (
                accepted,
                rejected,
                failed,
                Jsonb(dict(diagnostics)),
                status,
                status,
                run_id,
            ),
        )

    def receipt(
        self,
        source: str,
        city: str | None,
        accepted: int,
        rejected: int,
        failures: list[object],
        reasons: Mapping[str, object],
        started: datetime,
    ) -> None:
        # Compatibility for callers writing a finished receipt.
        run_id = self.start_run([source], [city] if city else [], source)
        self.progress(
            run_id,
            accepted,
            rejected,
            len(failures),
            {"failures": failures, "reasons": dict(reasons)},
            "partial" if failures else "complete",
        )

    def reserve(
        self,
        provider: str,
        key: str,
        units: int,
        cap: int,
        remaining: int,
        inputs: Mapping[str, object],
        now: datetime,
        verified_at: str | datetime | None = None,
        pilot_id: str | None = None,
    ) -> DatabaseRow | None:
        month = now.date().replace(day=1)
        if units <= 0 or units > remaining:
            return None
        with self.db.transaction():
            self.db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                ("lo-quota-" + provider,),
            )
            old = self.db.execute(
                "SELECT * FROM discovery_provider_jobs WHERE job_key=%s", (key,)
            ).fetchone()
            if old:
                old["created_now"] = False
                return old
            if pilot_id and not self._pilot_allows(
                pilot_id=pilot_id,
                provider=provider,
                units=units,
                platform=inputs.get("platform"),
            ):
                return None
            if not self._allowance_allows(
                provider=provider,
                month=month,
                units=units,
                cap=cap,
                remaining=remaining,
                verified_at=verified_at,
            ):
                return None
            row = self._required_row(
                """INSERT INTO discovery_provider_jobs(job_key,provider,billing_month,reserved_units,input_data,pilot_id)
                VALUES (%s,%s,%s,%s,%s,%s) RETURNING *""",
                (key, provider, month, units, Jsonb(dict(inputs)), pilot_id),
            )
            row["created_now"] = True
            return row

    def _used_units(self, query: str, params: tuple[object, ...]) -> int:
        units = self._required_row(query, params)["used"]
        if not isinstance(units, int):
            raise TypeError("invalid_reserved_units")
        return units

    def _pilot_allows(
        self, *, pilot_id: str, provider: str, units: int, platform: object
    ) -> bool:
        pilot = self.db.execute(
            "SELECT id FROM discovery_pilots WHERE id=%s FOR UPDATE", (pilot_id,)
        ).fetchone()
        if not pilot:
            raise ValueError("unknown_pilot")
        if provider not in {"brightdata", "serpapi"}:
            raise ValueError("invalid_pilot_provider")
        if provider == "brightdata" and (
            units != 1 or platform not in {"facebook", "instagram", "tiktok"}
        ):
            raise ValueError("invalid_pilot_record")
        total = self._used_units(
            """SELECT COALESCE(sum(reserved_units),0) AS used
            FROM discovery_provider_jobs WHERE pilot_id=%s AND provider=%s""",
            (pilot_id, provider),
        )
        platform_used = self._used_units(
            """SELECT COALESCE(sum(reserved_units),0) AS used FROM discovery_provider_jobs
            WHERE pilot_id=%s AND provider=%s AND input_data->>'platform'=%s""",
            (pilot_id, provider, platform),
        )
        limit = (
            PILOT_BRIGHTDATA_LIMIT if provider == "brightdata" else PILOT_SERPAPI_LIMIT
        )
        return total + units <= limit and (
            provider != "brightdata" or platform_used + units <= PILOT_PLATFORM_LIMIT
        )

    def _allowance_allows(
        self,
        *,
        provider: str,
        month: date,
        units: int,
        cap: int,
        remaining: int,
        verified_at: str | datetime | None,
    ) -> bool:
        used = self._used_units(
            """SELECT COALESCE(sum(reserved_units),0) AS used
            FROM discovery_provider_jobs WHERE provider=%s AND billing_month=%s""",
            (provider, month),
        )
        if verified_at:
            # Count completions since the allowance snapshot and all unresolved reservations.
            pending = self._used_units(
                """SELECT COALESCE(sum(reserved_units),0) AS used FROM discovery_provider_jobs
                WHERE provider=%s AND (created_at >= %s OR status <> 'complete')""",
                (provider, verified_at),
            )
        else:
            # The provider balance may lag this month's in-flight requests.
            pending = self._used_units(
                """SELECT COALESCE(sum(reserved_units),0) AS used FROM discovery_provider_jobs
                WHERE provider=%s AND billing_month=%s AND status <> 'complete'""",
                (provider, month),
            )
        return used + units <= cap and pending + units <= remaining

    def pending(self, provider: str, url: str) -> DatabaseRow | None:
        return self.db.execute(
            """SELECT * FROM discovery_provider_jobs WHERE provider=%s AND input_data->>'url'=%s
            AND status IN ('reserved','unknown','submitted') ORDER BY created_at DESC LIMIT 1""",
            (provider, url),
        ).fetchone()

    def pilot_job_for_url(
        self, provider: str, url: str, pilot_id: str
    ) -> DatabaseRow | None:
        # Reuse legacy trailing-slash URLs without resetting reservations.
        return self.db.execute(
            """SELECT * FROM discovery_provider_jobs WHERE provider=%s AND pilot_id=%s
            AND rtrim(input_data->>'url','/')=rtrim(%s,'/') ORDER BY created_at DESC LIMIT 1""",
            (provider, pilot_id, url),
        ).fetchone()

    def submitted(self, provider: str) -> list[DatabaseRow]:
        return self.db.execute(
            "SELECT * FROM discovery_provider_jobs WHERE provider=%s AND status='submitted' ORDER BY created_at LIMIT 20",
            (provider,),
        ).fetchall()

    def job(self, key: str) -> DatabaseRow | None:
        return self.db.execute(
            "SELECT * FROM discovery_provider_jobs WHERE job_key=%s", (key,)
        ).fetchone()

    def update_job(
        self,
        key: str,
        status: JobStatus,
        provider_id: str | None = None,
        result: object = None,
    ) -> None:
        self.db.execute(
            """UPDATE discovery_provider_jobs SET status=%s,provider_job_id=COALESCE(%s,provider_job_id),
            input_data=CASE WHEN %s::jsonb IS NULL THEN input_data ELSE jsonb_set(input_data,'{result}',%s::jsonb) END,
            updated_at=now() WHERE job_key=%s""",
            (
                status,
                provider_id,
                Jsonb(result) if result is not None else None,
                Jsonb(result) if result is not None else None,
                key,
            ),
        )

    def cleanup(self, *, include_provider_jobs: bool = False) -> None:
        self.db.execute(RUN_CLEANUP)
        if include_provider_jobs:
            self.db.execute(
                "DELETE FROM discovery_provider_jobs WHERE created_at < now() - interval '90 days' AND status='complete' AND pilot_id IS NULL"
            )
        self.db.execute(ITEM_CLEANUP)
