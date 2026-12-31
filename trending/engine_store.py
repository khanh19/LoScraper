"""Durable, conservative campaign accounting. Dollar amounts are integer microdollars.

Unknown/failed requests keep their full reservation. New campaign names cannot
reset the lifetime OpenAI ceiling. Never initialize this store as a replacement
for the lost legacy Bright Data/SerpAPI ledger.
"""
import hashlib
import json
from datetime import timedelta

from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from .providers import ProviderDisabled

CAMPAIGN = 'multimodal-v1'
LIVE_DISCOVERY_CAMPAIGN = 'live-discovery-v1'
LIVE_DISCOVERY_TOTAL_CAP = 200_000_000
LIVE_DISCOVERY_OPENAI_CAP = 100_000_000
LEGACY_WEB_SEARCH_LIMIT = 30
LIVE_DISCOVERY_WEB_SEARCH_LIMIT = 36
INSTAGRAM_WEEKLY_OPERATION = 'instagram_hashtag_weekly'
INSTAGRAM_WEEKLY_RESERVE = 1_000_000
INSTAGRAM_WEEKLY_RUN_CAP = 20
INSTAGRAM_WEEKLY_MAX_UNITS = 12
YOUTUBE_SEARCH_LIMIT = 12
ACCOUNTING_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('lo-engine-accounting',0))"
CAPS = {'openai': 30_000_000, 'apify': 3_000_000, 'youtube': 0, 'brightdata': 0}
# 2026-11-15: user requested continued Instagram review within five weeks.
# Bounded extension of 24 outputs; historical usage and $3 ceiling preserved.
# User continuation: six additional creators, <=3 outputs each (18 total).
UNIT_CAPS = {'apify': 132, 'youtube': 1200, 'brightdata': 150, 'openai': 500}


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


class EngineStore:
    def __init__(self, store, *, live_discovery: bool = False):
        self.store, self.db = store, store.db
        self.campaign = LIVE_DISCOVERY_CAMPAIGN if live_discovery else CAMPAIGN

    def key(self, provider: str, operation: str, inputs: object) -> str:
        return digest([self.campaign, provider, operation, inputs])

    def get(self, key: str) -> DictRow | None:
        return self.db.execute('SELECT * FROM discovery_engine_requests WHERE id=%s', (key,)).fetchone()

    def reserve(self, provider, operation, inputs, micros, units=1, remaining=None, verified_at=None,
                *, remaining_micros: int | None = None):
        if provider not in CAPS or type(micros) is not int or micros < 0 or type(units) is not int or units < 1:
            raise ValueError('invalid_reservation')
        instagram = provider == 'apify' and operation == INSTAGRAM_WEEKLY_OPERATION
        if instagram and (
            self.campaign != LIVE_DISCOVERY_CAMPAIGN
            or micros != INSTAGRAM_WEEKLY_RESERVE or units > INSTAGRAM_WEEKLY_MAX_UNITS
        ):
            raise ValueError('invalid_weekly_instagram_reservation')
        key = self.key(provider, operation, inputs)
        with self.db.transaction():
            self.db.execute(ACCOUNTING_LOCK)
            old = self.get(key)
            if old:
                return old, False
            if self.db.execute('SELECT 1 FROM discovery_engine_requests WHERE actual_usd_micros > reserved_usd_micros LIMIT 1').fetchone():
                raise ProviderDisabled('accounting_overrun_requires_review')
            operation_cap = self.operation_cap(provider, operation)
            if operation_cap and self.db.execute('SELECT count(*) n FROM discovery_engine_requests WHERE campaign=%s AND provider=%s AND operation=%s',
                    (self.campaign,provider,operation)).fetchone()['n'] >= operation_cap:
                raise ProviderDisabled('operation_budget_exhausted')
            totals = self.db.execute('''SELECT
                coalesce(sum(greatest(reserved_usd_micros,coalesce(actual_usd_micros,0))) FILTER(WHERE campaign=%s),0) campaign_usd,
                coalesce(sum(units) FILTER(WHERE campaign=%s AND operation <> 'instagram_hashtag_weekly'),0) campaign_units,
                coalesce(sum(greatest(reserved_usd_micros,coalesce(actual_usd_micros,0))),0) lifetime
                FROM discovery_engine_requests WHERE provider=%s''', (self.campaign,self.campaign,provider)).fetchone()
            provider_cap = self.provider_cap(provider)
            units_exhausted = not instagram and totals['campaign_units'] + units > UNIT_CAPS[provider]
            if totals['campaign_usd'] + micros > provider_cap or units_exhausted:
                raise ProviderDisabled('campaign_budget_exhausted')
            if self.campaign == LIVE_DISCOVERY_CAMPAIGN and self.rollout_reserved() + micros > LIVE_DISCOVERY_TOTAL_CAP:
                raise ProviderDisabled('campaign_budget_exhausted')
            if provider == 'openai' and totals['lifetime'] + micros > 250_000_000:
                raise ProviderDisabled('openai_lifetime_budget_exhausted')
            if remaining is not None or remaining_micros is not None:
                # Snapshot balances may lag; count all use since verification and
                # unresolved older reservations, never just completed jobs.
                pending = self.db.execute('''SELECT
                        coalesce(sum(units),0) AS units,
                        coalesce(sum(greatest(reserved_usd_micros,coalesce(actual_usd_micros,0))),0) AS micros
                        FROM discovery_engine_requests
                    WHERE provider=%s AND (created_at >= %s OR status <> 'complete')''',
                    (provider,verified_at)).fetchone()
                if remaining is not None and units + pending['units'] > remaining:
                    raise ProviderDisabled('verified_allowance_exhausted')
                if remaining_micros is not None and micros + pending['micros'] > remaining_micros:
                    raise ProviderDisabled('verified_allowance_exhausted')
            row = self.db.execute('''INSERT INTO discovery_engine_requests
                (id,campaign,provider,operation,status,reserved_usd_micros,units,input_hash)
                VALUES (%s,%s,%s,%s,'reserved',%s,%s,%s) RETURNING *''',
                (key,self.campaign,provider,operation,micros,units,digest(inputs))).fetchone()
            return row, True

    def operation_cap(self, provider: str, operation: str) -> int | None:
        """Bound fallback requests without changing any monetary ceiling."""
        if (provider, operation) == ("openai", "web_search"):
            if self.campaign == LIVE_DISCOVERY_CAMPAIGN:
                return LIVE_DISCOVERY_WEB_SEARCH_LIMIT
            return LEGACY_WEB_SEARCH_LIMIT
        if (provider, operation) == ("apify", INSTAGRAM_WEEKLY_OPERATION):
            return INSTAGRAM_WEEKLY_RUN_CAP
        if (provider, operation) == ("youtube", "search"):
            return YOUTUBE_SEARCH_LIMIT
        return None

    def provider_cap(self, provider: str) -> int:
        """Keep previous campaign limits in place and cap OpenAI in the rollout."""
        if self.campaign != LIVE_DISCOVERY_CAMPAIGN or provider not in {'openai', 'apify'}:
            return CAPS[provider]
        return LIVE_DISCOVERY_OPENAI_CAP if provider == 'openai' else LIVE_DISCOVERY_TOTAL_CAP

    def rollout_reserved(self) -> int:
        """Count each request at its largest known charge, including unresolved requests."""
        row = self.db.execute(
            """SELECT coalesce(sum(greatest(reserved_usd_micros, coalesce(actual_usd_micros, 0))), 0) AS total
               FROM discovery_engine_requests WHERE campaign = %s""",
            (LIVE_DISCOVERY_CAMPAIGN,),
        ).fetchone()
        return int(row['total'])

    def update(self, key, status, result=None, usage=None, actual=None, provider_id=None):
        with self.db.transaction():
            self.db.execute(ACCOUNTING_LOCK)
            self.db.execute('''UPDATE discovery_engine_requests SET status=%s,
                result=coalesce(%s,result),usage=coalesce(usage,'{}'::jsonb)||coalesce(%s,'{}'::jsonb),
                actual_usd_micros=coalesce(%s,actual_usd_micros),
                provider_job_id=coalesce(%s,provider_job_id),updated_at=now() WHERE id=%s''',
                (status,Jsonb(result) if result is not None else None,Jsonb(usage) if usage is not None else None,
                 actual,provider_id,key))

    def evidence(self, package, extraction=None, judgment=None, reasons=()):
        identity = digest([package['url'],package['content_hash'],package['city_hint'],'lo-evidence-v2'])
        # No data URLs/audio/video bytes are persisted. Media URLs are references.
        record = json.loads(json.dumps({k:v for k,v in package.items() if k not in {'image_inputs','audio_bytes'}},default=str))
        self.db.execute('''INSERT INTO discovery_engine_evidence
            (id,source_url,platform,city_hint,content_hash,fetched_at,retain_until,record,extraction,judgment,model_versions,reasons)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(id) DO UPDATE SET record=CASE WHEN excluded.extraction IS NULL THEN discovery_engine_evidence.record ELSE excluded.record END,extraction=coalesce(excluded.extraction,discovery_engine_evidence.extraction),
            judgment=coalesce(excluded.judgment,discovery_engine_evidence.judgment),reasons=CASE WHEN excluded.extraction IS NULL THEN discovery_engine_evidence.reasons ELSE excluded.reasons END,updated_at=now()''',
            (identity,package['url'],package['platform'],package['city_hint'],package['content_hash'],package['fetched_at'],
             package['fetched_at']+timedelta(days=29),Jsonb(record),Jsonb(extraction) if extraction is not None else None,Jsonb(judgment) if judgment is not None else None,
             Jsonb({'extractor':'gpt-5.4-mini-2026-03-17','judge':'gpt-6-astra','prompt':'lo-evidence-v2'}),Jsonb(list(reasons))))
        return identity

    def health(self):
        rows = self.db.execute('''SELECT provider,operation,status,count(*) requests,sum(units) units,
            sum(reserved_usd_micros) reserved_usd_micros,sum(actual_usd_micros) actual_usd_micros
            FROM discovery_engine_requests GROUP BY 1,2,3 ORDER BY 1,2,3''').fetchall()
        evidence = self.db.execute('''SELECT city_hint,platform,coalesce(judgment->>'verdict','not_judged') verdict,
            count(*) records FROM discovery_engine_evidence GROUP BY 1,2,3 ORDER BY 1,2,3''').fetchall()
        reasons=self.db.execute("SELECT reason,count(*) records FROM discovery_engine_evidence CROSS JOIN LATERAL jsonb_array_elements_text(reasons) reason GROUP BY reason ORDER BY records DESC,reason").fetchall()
        modalities=self.db.execute("SELECT platform,count(*) records,sum(jsonb_array_length(coalesce(record->'analyzed_images','[]'))) analyzed_images,count(*) FILTER(WHERE discovery_item_id IS NOT NULL) linked_items FROM discovery_engine_evidence GROUP BY platform ORDER BY platform").fetchall()
        totals=self.db.execute("SELECT coalesce(sum(actual_usd_micros),0) estimated_cost FROM discovery_engine_requests").fetchone()
        published=self.db.execute("SELECT count(DISTINCT discovery_item_id) n FROM discovery_engine_evidence WHERE discovery_item_id IS NOT NULL").fetchone()['n']
        return {'label':'Local accounting, not provider balance','requests':rows,'evidence':evidence,'held_reasons':reasons,'modality_coverage':modalities,
                'cost_per_linked_item_usd':totals['estimated_cost']/1000000/published if published else None,
                'cost_note':'OpenAI usage cost estimated from published rates; reservations remain conservative. Apify reports provider usage.',
                'campaign':CAMPAIGN,'openai_campaign_cap_usd':30,'openai_lifetime_cap_usd':250,
                'routine_social_publication':False,'human_calibration':'pending'}

    def expire_content(self, now):
        # Keep accounting forever while removing cached content within 30 days.
        self.db.execute("UPDATE discovery_engine_requests SET result=NULL WHERE created_at < %s-interval '29 days' AND result IS NOT NULL",(now,))
        self.db.execute('DELETE FROM discovery_engine_evidence WHERE retain_until < %s',(now,))
