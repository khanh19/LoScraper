"""Durable, conservative campaign accounting. Dollar amounts are integer microdollars.

Unknown/failed requests keep their full reservation. New campaign names cannot
reset the lifetime OpenAI ceiling. Never initialize this store as a replacement
for the lost legacy Bright Data/SerpAPI ledger.
"""

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from psycopg.types.json import Jsonb

from trending.providers import ProviderDisabled
from trending.store import DatabaseRow, JobStatus, Store

CAMPAIGN = "multimodal-v1"
CAPS = {"openai": 30_000_000, "apify": 3_000_000, "youtube": 0, "brightdata": 0}
# 2026-11-15: user requested continued Instagram review within five weeks.
# Bounded extension of 24 outputs; historical usage and $3 ceiling preserved.
# User continuation: six additional creators, <=3 outputs each (18 total).
UNIT_CAPS = {"apify": 132, "youtube": 1200, "brightdata": 150, "openai": 500}
OPERATION_CAPS = {("youtube", "search"): 12, ("openai", "web_search"): 30}
OPENAI_LIFETIME_LIMIT = 250_000_000
MICRODOLLARS_PER_DOLLAR = 1_000_000
EVIDENCE_RETENTION = timedelta(days=29)


@dataclass(frozen=True, kw_only=True)
class CampaignUsage:
    """Accounting totals read under the same lock as reservation writes."""

    campaign_micros: int | Decimal
    campaign_units: int | Decimal
    lifetime_micros: int | Decimal


def digest(value: object) -> str:
    """Hash equivalent JSON regardless of object-key order."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


class EngineStore:
    """Keep model evidence and metered request receipts in the campaign ledger."""

    def __init__(self, store: Store) -> None:
        self.store, self.db = store, store.db

    def key(self, provider: str, operation: str, inputs: object) -> str:
        """Identify an identical request within this campaign."""
        return digest([CAMPAIGN, provider, operation, inputs])

    def get(self, key: str) -> DatabaseRow | None:
        """Read a previously reserved request before contacting a provider."""
        return self.db.execute(
            "SELECT * FROM discovery_engine_requests WHERE id=%s", (key,)
        ).fetchone()

    def reserve(
        self,
        provider: str,
        operation: str,
        inputs: object,
        micros: int,
        units: int = 1,
        remaining: int | None = None,
        verified_at: str | datetime | None = None,
    ) -> tuple[DatabaseRow, bool]:
        """Reuse a receipt or durably reserve the maximum cost before submission."""
        if (
            provider not in CAPS
            or type(micros) is not int
            or micros < 0
            or type(units) is not int
            or units < 1
        ):
            raise ValueError("invalid_reservation")
        key = self.key(provider, operation, inputs)
        with self.db.transaction():
            self.db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended('lo-engine-accounting',0))"
            )
            old = self.get(key)
            if old:
                return old, False
            self._check_operation(provider, operation)
            totals = self._usage(provider)
            if (
                totals.campaign_micros + micros > CAPS[provider]
                or totals.campaign_units + units > UNIT_CAPS[provider]
            ):
                raise ProviderDisabled("campaign_budget_exhausted")
            if (
                provider == "openai"
                and totals.lifetime_micros + micros > OPENAI_LIFETIME_LIMIT
            ):
                raise ProviderDisabled("openai_lifetime_budget_exhausted")
            if (
                remaining is not None
                and units + self._pending_units(provider, verified_at) > remaining
            ):
                raise ProviderDisabled("verified_allowance_exhausted")
            row = self.db.execute(
                """INSERT INTO discovery_engine_requests
                (id,campaign,provider,operation,status,reserved_usd_micros,units,input_hash)
                VALUES (%s,%s,%s,%s,'reserved',%s,%s,%s) RETURNING *""",
                (key, CAMPAIGN, provider, operation, micros, units, digest(inputs)),
            ).fetchone()
            if row is None:
                raise RuntimeError("expected_reservation_row")
            return row, True

    def _check_operation(self, provider: str, operation: str) -> None:
        overrun = self.db.execute(
            "SELECT 1 FROM discovery_engine_requests WHERE actual_usd_micros > reserved_usd_micros LIMIT 1"
        ).fetchone()
        if overrun:
            raise ProviderDisabled("accounting_overrun_requires_review")
        cap = OPERATION_CAPS.get((provider, operation))
        if cap is None:
            return
        count = self.db.execute(
            "SELECT count(*) n FROM discovery_engine_requests WHERE campaign=%s AND provider=%s AND operation=%s",
            (CAMPAIGN, provider, operation),
        ).fetchone()
        assert count is not None
        used = count["n"]
        assert isinstance(used, int)
        if used >= cap:
            raise ProviderDisabled("operation_budget_exhausted")

    def _usage(self, provider: str) -> CampaignUsage:
        totals = self.db.execute(
            """SELECT
                coalesce(sum(greatest(reserved_usd_micros,coalesce(actual_usd_micros,0))) FILTER(WHERE campaign=%s),0) campaign_usd,
                coalesce(sum(units) FILTER(WHERE campaign=%s),0) campaign_units,
                coalesce(sum(greatest(reserved_usd_micros,coalesce(actual_usd_micros,0))),0) lifetime
                FROM discovery_engine_requests WHERE provider=%s""",
            (CAMPAIGN, CAMPAIGN, provider),
        ).fetchone()
        assert totals is not None
        campaign_micros, campaign_units, lifetime_micros = (
            totals["campaign_usd"],
            totals["campaign_units"],
            totals["lifetime"],
        )
        assert isinstance(campaign_micros, (int, Decimal))
        assert isinstance(campaign_units, (int, Decimal))
        assert isinstance(lifetime_micros, (int, Decimal))
        return CampaignUsage(
            campaign_micros=campaign_micros,
            campaign_units=campaign_units,
            lifetime_micros=lifetime_micros,
        )

    def _pending_units(self, provider: str, verified_at: str | datetime | None) -> int:
        # A balance snapshot can lag. Include subsequent completions and older unresolved jobs.
        row = self.db.execute(
            """SELECT coalesce(sum(units),0) n FROM discovery_engine_requests
                    WHERE provider=%s AND (created_at >= %s OR status <> 'complete')""",
            (provider, verified_at),
        ).fetchone()
        assert row is not None
        pending = row["n"]
        assert isinstance(pending, int)
        return pending

    def update(
        self,
        key: str,
        status: JobStatus,
        result: object = None,
        usage: Mapping[str, object] | None = None,
        actual: int | None = None,
        provider_id: str | None = None,
    ) -> None:
        """Reconcile a known request while keeping its original reservation."""
        self.db.execute(
            """UPDATE discovery_engine_requests SET status=%s,
            result=coalesce(%s,result),usage=coalesce(usage,'{}'::jsonb)||coalesce(%s,'{}'::jsonb),
            actual_usd_micros=coalesce(%s,actual_usd_micros),
            provider_job_id=coalesce(%s,provider_job_id),updated_at=now() WHERE id=%s""",
            (
                status,
                Jsonb(result) if result is not None else None,
                Jsonb(dict(usage)) if usage is not None else None,
                actual,
                provider_id,
                key,
            ),
        )

    def evidence(
        self,
        package: Mapping[str, object],
        extraction: object = None,
        judgment: object = None,
        reasons: Iterable[str] = (),
    ) -> str:
        """Persist reviewable facts and references while keeping media bytes out of the ledger."""
        fetched_at = package["fetched_at"]
        if not isinstance(fetched_at, datetime):
            raise TypeError("expected_evidence_timestamp")
        identity = digest(
            [
                package["url"],
                package["content_hash"],
                package["city_hint"],
                "lo-evidence-v2",
            ]
        )
        # No data URLs/audio/video bytes are persisted. Media URLs are references.
        record = json.loads(
            json.dumps(
                {
                    k: v
                    for k, v in package.items()
                    if k not in {"image_inputs", "audio_bytes"}
                },
                default=str,
            )
        )
        self.db.execute(
            """INSERT INTO discovery_engine_evidence
            (id,source_url,platform,city_hint,content_hash,fetched_at,retain_until,record,extraction,judgment,model_versions,reasons)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(id) DO UPDATE SET record=CASE WHEN excluded.extraction IS NULL THEN discovery_engine_evidence.record ELSE excluded.record END,extraction=coalesce(excluded.extraction,discovery_engine_evidence.extraction),
            judgment=coalesce(excluded.judgment,discovery_engine_evidence.judgment),reasons=CASE WHEN excluded.extraction IS NULL THEN discovery_engine_evidence.reasons ELSE excluded.reasons END,updated_at=now()""",
            (
                identity,
                package["url"],
                package["platform"],
                package["city_hint"],
                package["content_hash"],
                package["fetched_at"],
                fetched_at + EVIDENCE_RETENTION,
                Jsonb(record),
                Jsonb(extraction) if extraction is not None else None,
                Jsonb(judgment) if judgment is not None else None,
                Jsonb(
                    {
                        "extractor": "gpt-5.4-mini-2026-03-17",
                        "judge": "gpt-6-astra",
                        "prompt": "lo-evidence-v2",
                    }
                ),
                Jsonb(list(reasons)),
            ),
        )
        return identity

    def health(self) -> dict[str, object]:
        """Summarize local spend and evidence for operator review."""
        rows = self.db.execute("""SELECT provider,operation,status,count(*) requests,sum(units) units,
            sum(reserved_usd_micros) reserved_usd_micros,sum(actual_usd_micros) actual_usd_micros
            FROM discovery_engine_requests GROUP BY 1,2,3 ORDER BY 1,2,3""").fetchall()
        evidence = self.db.execute("""SELECT city_hint,platform,coalesce(judgment->>'verdict','not_judged') verdict,
            count(*) records FROM discovery_engine_evidence GROUP BY 1,2,3 ORDER BY 1,2,3""").fetchall()
        reasons = self.db.execute(
            "SELECT reason,count(*) records FROM discovery_engine_evidence CROSS JOIN LATERAL jsonb_array_elements_text(reasons) reason GROUP BY reason ORDER BY records DESC,reason"
        ).fetchall()
        modalities = self.db.execute(
            "SELECT platform,count(*) records,sum(jsonb_array_length(coalesce(record->'analyzed_images','[]'))) analyzed_images,count(*) FILTER(WHERE discovery_item_id IS NOT NULL) linked_items FROM discovery_engine_evidence GROUP BY platform ORDER BY platform"
        ).fetchall()
        totals = self.db.execute(
            "SELECT coalesce(sum(actual_usd_micros),0) estimated_cost FROM discovery_engine_requests"
        ).fetchone()
        published_total = self.db.execute(
            "SELECT count(DISTINCT discovery_item_id) n FROM discovery_engine_evidence WHERE discovery_item_id IS NOT NULL"
        ).fetchone()
        assert totals is not None and published_total is not None
        estimated_cost, published = totals["estimated_cost"], published_total["n"]
        assert isinstance(estimated_cost, (int, Decimal)) and isinstance(published, int)
        return {
            "label": "Local accounting, not provider balance",
            "requests": rows,
            "evidence": evidence,
            "held_reasons": reasons,
            "modality_coverage": modalities,
            "cost_per_linked_item_usd": estimated_cost
            / MICRODOLLARS_PER_DOLLAR
            / published
            if published
            else None,
            "cost_note": "OpenAI usage cost estimated from published rates; reservations remain conservative. Apify reports provider usage.",
            "campaign": CAMPAIGN,
            "openai_campaign_cap_usd": 30,
            "openai_lifetime_cap_usd": 250,
            "routine_social_publication": False,
            "human_calibration": "pending",
        }

    def expire_content(self, now: datetime) -> None:
        """Remove expired media references and results while retaining quota records."""
        self.db.execute(
            "UPDATE discovery_engine_requests SET result=NULL WHERE created_at < %s-interval '29 days' AND result IS NOT NULL",
            (now,),
        )
        self.db.execute(
            "DELETE FROM discovery_engine_evidence WHERE retain_until < %s", (now,)
        )
