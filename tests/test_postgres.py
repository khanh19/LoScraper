"""Real Postgres tests; run only against our dedicated disposable local database."""
import copy
import os
import re
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import TypedDict
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import psycopg
from bs4 import BeautifulSoup
from test_trending import NOW, candidate

from trending.__main__ import run
from trending.coverage import collector_write_blocker, read_coverage
from trending.model import CONFIRMED_SCHEDULE_CONFLICT, ICT, Candidate, Occurrence
from trending.providers import BrightSocial, ProviderDisabled, SerpDiscovery
from trending.store import Store

URL=os.environ.get('TRENDING_TEST_DATABASE_URL')
BACKEND=Path(os.environ.get('LO_BACKEND_ROOT','../LoAppBackend'))


def run_replay(args: Namespace) -> dict:
    # These simulated collection dates predate the live grants. The fixture
    # publishers have no photo rights, regardless of today's production file.
    with patch("trending.images.permissions", return_value=[]):
        return run(args)


class FeedCard(TypedDict, total=False):
    """Selected fields asserted against the JSON from the real Discover query."""

    id: str
    kind: str
    timing_status: str
    authority_type: str
    description_vi: str
    address: str
    sources: list[dict[str, str]]
    image_source: dict[str, str]
    image_credit: dict[str, str] | None
    image_url: str | None
    next_occurrence: dict[str, str]
    place_id: str | None
    title_vi: str
    venue_name: str
    price_text: str | None
    evidence_label: str
    attention_label: str | None
    independent_mentions: int


@unittest.skipUnless(URL and BACKEND.exists(),'set TRENDING_TEST_DATABASE_URL for local Postgres integration tests')
class Persistence(unittest.TestCase):
    store: Store
    sql: str

    @classmethod
    def setUpClass(cls):
        p=urlsplit(URL)
        if p.hostname not in {'127.0.0.1','localhost'} or p.path not in {'/lo_trending_test','/lo_trending_guards_test'}:
            raise RuntimeError('Tests require the disposable local lo_trending_test database')
        cls.store=Store(URL)
        cls.store.db.execute('DROP TABLE IF EXISTS discovery_engine_evidence,discovery_engine_requests,discovery_leads,discovery_verified_venues,discovery_publisher_accounts,discovery_bookmarks,discovery_image_permissions,discovery_pilots,discovery_provider_jobs,discovery_ingestion_runs,discovery_occurrences,discovery_observations,discovery_items,discovery_sources CASCADE')
        cls.store.db.execute((BACKEND/'supabase/migrations/20260422000001_init_auth.sql').read_text())
        # Use the existing parent-table DDL, not a mock of the new migration.
        baseline=(BACKEND/'supabase/migrations/20260523000001_onboarding.sql').read_text()
        for name in ['cities','places']:
            ddl=re.search(r'CREATE TABLE IF NOT EXISTS public\.'+name+r' \([\s\S]*?\n\);',baseline).group()
            cls.store.db.execute(ddl)
        cls.store.db.execute('DROP FUNCTION IF EXISTS public.discovery_evaluate(timestamptz,text)')
        for migration in sorted((BACKEND/'supabase/migrations').glob('*_discovery_*.sql')):
            cls.store.db.execute(migration.read_text())
        cls.sql=(BACKEND/'discovery/trending.sql').read_text()

    @classmethod
    def tearDownClass(cls): cls.store.close()

    def setUp(self):
        # Historical replays start before today's publisher grants. Tests that
        # exercise image permissions supply their own dated records.
        self.enterContext(patch("trending.images.permissions", return_value=[]))
        self.store.db.execute('TRUNCATE discovery_leads,discovery_verified_venues,discovery_publisher_accounts,discovery_bookmarks,discovery_image_permissions,discovery_pilots,discovery_items,discovery_provider_jobs,discovery_ingestion_runs CASCADE')
        self.store.register('ticketbox','Ticketbox',True)

    def feed(
        self, now: datetime = NOW, *, city: str = "hanoi", kind: str = "all", limit: int = 10
    ) -> list[FeedCard]:
        values = [now, city, kind, limit]
        args: list[object] = []

        def sub(match: re.Match[str]) -> str:
            args.append(values[int(match[1]) - 1])
            return "%s"

        sql = re.sub(r"\$(\d)", sub, self.sql)
        rows = self.store.db.execute(sql, args).fetchall()
        return [next(iter(row.values())) for row in rows]

    def test_idle_transaction_guard_is_set_when_reconnecting(self):
        setting = 'idle_in_transaction_session_timeout'
        self.assertEqual(self.store.db.execute(f'SHOW {setting}').fetchone()[setting], '1min')
        self.store.db.execute(f'SET {setting} = 0')
        self.store.reconnect()
        self.assertEqual(self.store.db.execute(f'SHOW {setting}').fetchone()[setting], '1min')

    def test_stable_ids_cross_source_dedupe_and_partial_import(self):
        c=candidate();first=self.store.upsert(c,NOW)
        c.title='Workshop thử nghiệm (cập nhật)'
        self.assertEqual(self.store.upsert(c,NOW),first)
        d=copy.deepcopy(c);d.source_slug='ticketgo';d.source_name='TicketGo';d.source_url='https://ticketgo.vn/event/test'
        # Restore matching identity; the original fingerprint survives a source title edit.
        d.title='Workshop thử nghiệm'
        self.store.register('ticketgo','TicketGo',True)
        self.assertEqual(self.store.upsert(d,NOW),first)
        bad=candidate();bad.city_slug='invalid'
        with self.assertRaises(ValueError):self.store.upsert(bad,NOW)
        self.assertEqual(len(self.feed()),1)
        self.assertEqual(len(self.feed()[0]['sources']),2)

    def test_relocated_program_preserves_the_original_observation_and_item(self):
        original = candidate()
        item_id = self.store.upsert(original, NOW)
        observation_id = self.store.db.execute('SELECT id FROM discovery_observations').fetchone()['id']
        updated = copy.deepcopy(original)
        updated.replaces_source_url = original.source_url
        updated.source_url = 'https://ticketbox.vn/programs'
        updated.entry_key = 'program-2088'
        updated.verified_at = (NOW + timedelta(minutes=1)).isoformat()

        substituted = copy.deepcopy(updated)
        substituted.title = 'Một chương trình khác'
        with self.assertRaisesRegex(ValueError, 'identity_conflict'):
            self.store.upsert(substituted, NOW)
        self.assertEqual(self.store.refresh_targets('ticketbox', NOW)[0]['source_url'], original.source_url)

        self.assertEqual(self.store.upsert(updated, NOW), item_id)
        self.assertEqual(self.store.upsert(updated, NOW), item_id)
        observed = self.store.db.execute('SELECT id,source_url,entry_key FROM discovery_observations').fetchall()
        self.assertEqual(observed, [{'id': observation_id, 'source_url': updated.source_url,
                                     'entry_key': updated.entry_key}])
        self.assertEqual(self.feed(NOW + timedelta(minutes=1))[0]['sources'][0]['url'], updated.source_url)

    def test_coverage_snapshot_counts_eligible_items_by_section_and_platform(self):
        now = self.store.db.execute('SELECT statement_timestamp() AS now').fetchone()['now']
        weekly = candidate()
        weekly.published_at = (now - timedelta(hours=1)).isoformat()
        weekly.verified_at = now.isoformat()
        weekly.occurrences = [Occurrence((now + timedelta(days=1)).isoformat(),
                                         (now + timedelta(days=1, hours=2)).isoformat())]
        item_id = self.store.upsert(weekly, now)
        self.store.register('instagram', 'Instagram', True, 'instagram')
        for source_url in ['https://www.instagram.com/p/test1', 'https://www.instagram.com/p/test2']:
            supporting = copy.deepcopy(weekly)
            supporting.source_slug = supporting.platform = 'instagram'
            supporting.source_url = source_url
            self.assertEqual(self.store.upsert(supporting, now), item_id)
        planning = copy.deepcopy(weekly)
        planning.title = 'Kịch thiếu nhi tháng sau'
        planning.source_url = 'https://ticketbox.vn/event/planning'
        planning.occurrences = [Occurrence((now + timedelta(days=12)).isoformat(),
                                           (now + timedelta(days=12, hours=2)).isoformat())]
        self.store.upsert(planning, now)

        counts, checked_at = read_coverage(self.store.db)
        self.assertGreaterEqual(checked_at, now)
        self.assertEqual(counts['hanoi']['sections'], {'weekly': 1, 'planning': 1})
        self.assertEqual(counts['hanoi']['items_by_supporting_platform'], {'instagram': 1, 'tiktok': 0})
        self.assertEqual(counts['danang']['sections'], {'weekly': 0, 'planning': 0})

    def test_coverage_only_connection_cannot_pass_collector_preflight(self):
        db = self.store.db
        self.assertIsNone(collector_write_blocker(db))
        self.assertEqual(db.execute('SELECT count(*) AS count FROM discovery_ingestion_runs').fetchone()['count'], 0)
        db.execute('SET default_transaction_read_only = on')
        try:
            coverage, _ = read_coverage(db)
            self.assertEqual(set(coverage), {'hanoi', 'hcmc', 'danang'})
            self.assertEqual(collector_write_blocker(db), 'read_only_connection')
        finally:
            db.execute('RESET default_transaction_read_only')

    def test_ticketbox_location_correction_preserves_observation_and_other_cards(self):
        legacy = candidate()
        legacy.source_url = 'https://ticketbox.vn/datnuocthienhungca-26630'
        legacy.venue_name = 'VINPALACE OCEAN CITY'
        legacy.address = 'Tầng 3 Vincom Mega Mall, Thành phố Hà Nội'
        legacy_id = self.store.upsert(legacy, NOW)
        other_id = self.store.upsert(candidate(), NOW)
        migration = BACKEND/'supabase/migrations/20261122120000_discovery_correct_ticketbox_locations.sql'

        self.store.db.execute(migration.read_text())
        self.store.db.execute(migration.read_text())

        observation = self.store.db.execute('''SELECT status, verified_at, facts FROM discovery_observations
                                                WHERE item_id=%s''', (legacy_id,)).fetchone()
        self.assertEqual(observation['status'], 'active')
        self.assertEqual(observation['verified_at'], NOW)
        self.assertNotIn('version', observation['facts'])
        self.assertEqual(observation['facts']['address'], legacy.address)
        self.assertEqual(observation['facts']['location_review']['reason'], 'outside_supported_cities')
        self.assertEqual([row['id'] for row in self.feed()], [str(other_id)])

    def test_city_kind_expiry_and_window(self):
        self.store.upsert(candidate(),NOW)
        p=candidate('place');p.source_url='https://ticketbox.vn/place-12345'
        self.store.upsert(p,NOW)
        self.assertEqual([i['kind'] for i in self.feed()],['event','place'])
        self.assertEqual(len(self.feed(kind='event')),1)
        self.assertEqual(self.feed(city='danang'),[])
        self.assertEqual(self.feed(now=NOW+timedelta(hours=169)),[])
        self.assertEqual(self.feed(now=NOW+timedelta(days=3),kind='event'),[])

    def test_verification_lasts_seven_days_without_renewing_evidence(self):
        c=candidate()
        c.occurrences=[Occurrence(
            (NOW+timedelta(days=6)).isoformat(),(NOW+timedelta(days=9)).isoformat())]
        self.store.upsert(c,NOW)
        for hours in [73,167]:
            self.assertEqual(len(self.feed(now=NOW+timedelta(hours=hours))),1)
        self.assertEqual(self.feed(now=NOW+timedelta(hours=168)),[])

    def test_cancel_immediate_and_disabled_source_hidden(self):
        c=candidate();self.store.upsert(c,NOW)
        self.store.cancel(c.source_slug,c.source_url,NOW)
        self.assertEqual(self.feed(),[])
        self.store.upsert(c,NOW)
        self.store.register('ticketbox','Ticketbox',False)
        self.assertEqual(self.feed(),[])

    def test_publisher_cancellation_preserves_identity_and_rejects_stale_replays(self):
        c = candidate()
        self.store.upsert(c, NOW)
        later = NOW + timedelta(minutes=1)
        for rejected in (
            {'now': NOW - timedelta(seconds=1), 'kind': 'event', 'city': 'hanoi'},
            {'now': later, 'kind': 'event', 'city': 'danang'},
            {'now': later, 'kind': 'place', 'city': 'hanoi'},
        ):
            self.assertFalse(self.store.cancel(c.source_slug, c.source_url, confirmed=True, **rejected))
        self.assertEqual(len(self.feed()), 1)
        self.assertTrue(self.store.cancel(c.source_slug, c.source_url, later, confirmed=True, kind='event', city='hanoi'))
        self.assertEqual(self.feed(later), [])
        row = self.store.db.execute("""SELECT status,verified_at,facts->'publisher_confirmed_cancellation' AS confirmed
            FROM discovery_observations""").fetchone()
        self.assertEqual(row, {'status': 'cancelled', 'verified_at': later, 'confirmed': True})
        self.assertFalse(self.store.cancel(c.source_slug, c.source_url, NOW))
        with self.assertRaisesRegex(ValueError, 'stale_observation'):
            self.store.upsert(c, later)
        checked = later + timedelta(minutes=1)
        c.verified_at = checked.isoformat()
        self.store.upsert(c, checked)
        self.assertEqual(len(self.feed(checked)), 1)

    def test_replay_cama_organizer_notice_keeps_one_saved_event(self) -> None:
        listing = "https://hanoigrapevine.com/2013/09/cama-festival-7-2"
        notice = "https://hanoigrapevine.com/2013/10/cama-festival-7-cancelled"
        before = datetime(2013, 10, 7, 12, tzinfo=ICT)
        after = before + timedelta(days=1)
        event = Candidate(
            "hanoigrapevine", "Hanoi Grapevine", listing, "CAMA Festival 7", "event",
            city_slug="hanoi", venue_name="American Club", address="19–21 Hai Bà Trưng, Hà Nội",
            category="music", location_evidence=listing, verified_at=before.isoformat(),
            published_at="2013-09-16T12:00:00+07:00",
            occurrences=[Occurrence("2013-10-12T13:00:00+07:00", "2013-10-12T23:00:00+07:00")],
        )
        self.store.register(event.source_slug, event.source_name, True)
        item_id = self.store.upsert(event, before)
        snapshot, = self.feed(before)
        self.store.db.execute("""
            WITH owner AS (INSERT INTO users DEFAULT VALUES RETURNING id)
            INSERT INTO discovery_bookmarks(user_id,item_id,snapshot)
            SELECT id,%s,%s FROM owner
        """, (item_id, psycopg.types.json.Jsonb(snapshot)))
        self.replay_grapevine_pages(listing, notice, after)
        self.replay_grapevine_pages(listing, notice, after)
        self.assertEqual(self.feed(after), [])
        saved = self.store.db.execute("""
            SELECT b.item_id::text AS id, o.facts->>'cancellation_notice_url' AS notice
            FROM discovery_bookmarks b JOIN discovery_observations o ON o.item_id = b.item_id
            WHERE o.status='cancelled' AND o.facts->'publisher_confirmed_cancellation'='true'::jsonb
        """).fetchall()
        self.assertEqual(saved, [{"id": item_id, "notice": notice}])

    def replay_grapevine_pages(self, listing: str, notice: str, when: datetime) -> None:
        fixtures = Path(__file__).parent / "fixtures" / "cama"
        pages = {listing: "listing.html", notice: "notice.html"}
        config = {"hanoigrapevine": {"name": "Hanoi Grapevine", "hosts": ["hanoigrapevine.com"],
                                     "seeds": [], "enabled": True}}
        args = Namespace(sources="hanoigrapevine", city=None, write_db=True, providers=False,
                         browser=False, pilot=False, supplemental=False, limit=1, lead_url=[listing], out=None)
        with (patch.dict(os.environ, {"DATABASE_URL": URL}),
              patch("trending.__main__.load_sources", return_value=config),
              patch("trending.__main__.PublicClient") as client,
              patch("trending.__main__.datetime") as clock, redirect_stdout(StringIO())):
            clock.now.return_value = when
            client.return_value.get.side_effect = lambda url, hosts, render=False: BeautifulSoup(
                (fixtures / pages[url]).read_text(), "html.parser")
            report = run_replay(args)
        self.assertEqual(report["sources"]["hanoigrapevine"]["failed"], 0, report["sources"])
        self.assertEqual(client.return_value.get.call_count, 2)

    def test_conflicting_source_dates_are_not_published(self):
        c=candidate();self.store.upsert(c,NOW)
        d=copy.deepcopy(c);d.source_slug='ticketgo';d.source_url='https://ticketgo.vn/event/test'
        self.store.register('ticketgo','TicketGo',True)
        for o in d.occurrences:
            from datetime import datetime
            o.starts_at=(datetime.fromisoformat(o.starts_at)+timedelta(days=2)).isoformat()
            o.ends_at=(datetime.fromisoformat(o.ends_at)+timedelta(days=2)).isoformat()
        self.store.upsert(d,NOW)
        self.assertEqual(self.feed(),[])

    def test_confirmed_schedule_conflict_withholds_existing_item_until_verified(self):
        c = candidate()
        item_id = self.store.upsert(c, NOW)
        self.store.register('ticketgo', 'TicketGo', True)
        other = copy.deepcopy(c)
        other.source_slug, other.source_url = 'ticketgo', 'https://ticketgo.vn/event/test'
        self.assertEqual(self.store.upsert(other, NOW), item_id)
        held_at = NOW + timedelta(minutes=2)
        rejected = copy.deepcopy(c)
        rejected.reasons.append('unresolved_cross_source_session_times')
        self.assertFalse(self.store.hold_schedule(rejected, held_at))
        self.assertEqual(self.feed(held_at)[0]['id'], item_id)
        rejected.reasons.append(CONFIRMED_SCHEDULE_CONFLICT)
        rejected.city_slug = 'danang'
        self.assertFalse(self.store.hold_schedule(rejected, held_at))
        rejected.city_slug = 'hanoi'
        rejected.verified_at = held_at.isoformat()
        args = Namespace(sources='ticketbox', city='hanoi', write_db=True, providers=False,
                         browser=False, pilot=False, supplemental=False, refresh_existing=True, out=None)

        def collect(*args, on_candidate, **kwargs):
            on_candidate(rejected)
            return [], []

        with (patch.dict(os.environ, {'DATABASE_URL': URL}),
              patch('trending.__main__.datetime') as clock,
              patch('trending.__main__.collect_source', side_effect=collect),
              redirect_stdout(StringIO())):
            clock.now.return_value = held_at
            report = run_replay(args)
        self.assertEqual(report['status'], 'complete')
        self.assertEqual(report['sources']['ticketbox']['reasons'][CONFIRMED_SCHEDULE_CONFLICT], 1)
        self.assertFalse(self.store.hold_schedule(rejected, held_at))
        observation = self.store.db.execute("""SELECT id,verified_at,status,schedule_held_at
            FROM discovery_observations WHERE source_slug='ticketbox'""").fetchone()
        self.assertEqual((observation['verified_at'], observation['status'], observation['schedule_held_at']),
                         (NOW, 'active', held_at))
        self.assertEqual(self.feed(held_at), [])
        visibility = self.store.db.execute("""SELECT reason,payload FROM discovery_evaluate_all(%s,'hanoi')
            WHERE item_id=%s""", (held_at, item_id)).fetchone()
        self.assertEqual(visibility, {'reason': 'unresolved_sessions', 'payload': None})
        self.assertEqual(len(self.store.refresh_targets('ticketbox', NOW + timedelta(days=2), 'hanoi')), 1)
        with self.assertRaisesRegex(ValueError, 'stale_observation'):
            self.store.upsert(c, held_at)
        c.verified_at = (held_at + timedelta(minutes=1)).isoformat()
        self.assertEqual(self.store.upsert(c, held_at + timedelta(minutes=1)), item_id)
        resolved = self.store.db.execute("""SELECT id,schedule_held_at FROM discovery_observations
            WHERE source_slug='ticketbox'""").fetchone()
        self.assertEqual(resolved, {'id': observation['id'], 'schedule_held_at': None})
        self.assertFalse(self.store.hold_schedule(rejected, held_at))
        self.assertEqual(self.feed(held_at + timedelta(minutes=1))[0]['id'], item_id)

    def test_catalogue_hold_requires_the_legacy_event_identity_and_preserves_it(self):
        original = candidate()
        item_id = self.store.upsert(original, NOW)
        old = self.store.db.execute('SELECT id FROM discovery_observations').fetchone()['id']
        alternative = copy.deepcopy(original)
        alternative.source_url = 'https://ticketbox.vn/catalogue'
        alternative.entry_key = 'reviewed-event'
        alternative.replaces_source_url = original.source_url
        alternative.reasons = [CONFIRMED_SCHEDULE_CONFLICT]
        checked = NOW + timedelta(minutes=1)
        wrong_title = copy.deepcopy(alternative)
        wrong_title.title = 'Sự kiện khác'
        self.assertFalse(self.store.hold_schedule(wrong_title, checked))
        self.assertEqual(self.feed(checked)[0]['id'], item_id)
        self.assertTrue(self.store.hold_schedule(alternative, checked))
        self.assertEqual(self.feed(checked), [])
        observation = self.store.db.execute("""SELECT id,verified_at,status,schedule_held_at
            FROM discovery_observations""").fetchone()
        self.assertEqual(observation, {'id': old, 'verified_at': NOW, 'status': 'active',
                                       'schedule_held_at': checked})
        recovered = checked + timedelta(minutes=1)
        alternative.verified_at = recovered.isoformat()
        alternative.reasons = []
        self.assertEqual(self.store.upsert(alternative, recovered), item_id)
        self.assertEqual(self.feed(recovered)[0]['sources'][0]['url'], alternative.source_url)
        self.assertEqual(self.store.db.execute(
            'SELECT id,schedule_held_at FROM discovery_observations').fetchone(),
            {'id': old, 'schedule_held_at': None})

    def test_reservations_persist_no_refund_and_monthly_cap(self):
        first=self.store.reserve('serpapi','search-a',1,2,10,{},NOW)
        self.assertTrue(first['created_now'])
        retry=self.store.reserve('serpapi','search-a',1,2,10,{},NOW)
        self.assertFalse(retry['created_now'])
        self.store.update_job('search-a','unknown')
        self.assertTrue(self.store.reserve('serpapi','search-b',1,2,10,{},NOW))
        self.assertIsNone(self.store.reserve('serpapi','search-c',1,2,10,{},NOW))
        self.assertEqual(self.store.job('search-a')['status'],'unknown')

    def test_interrupted_social_job_found_across_days(self):
        url='https://www.tiktok.com/@lo/video/123'
        self.store.reserve('brightdata','yesterday',1,4500,20,{'url':url},NOW)
        self.store.update_job('yesterday','submitted',provider_id='sd_example')
        self.assertEqual(self.store.pending('brightdata',url)['provider_job_id'],'sd_example')
        calls=[]
        def request(method,url,**kwargs):
            calls.append((method,url))
            return {'status':'ready'} if '/progress/' in url else []
        with patch.dict(os.environ,{'BRIGHTDATA_API_KEY':'test-placeholder'}):
            result=BrightSocial(self.store,request).collect(url,NOW+timedelta(days=1))
        self.assertEqual(result,[])
        self.assertTrue(all(method=='GET' for method,url in calls))
        self.assertEqual(self.store.job('yesterday')['status'],'complete')

    def test_dashboard_allowance_counts_completed_and_old_unresolved_jobs(self):
        verified_at=NOW.isoformat()
        self.store.reserve('brightdata','completed',1,4500,2,{},NOW,verified_at=verified_at)
        self.store.update_job('completed','complete')
        # A request predating the receipt may still be awaiting a charge. It
        # must count even when it was launched in a prior billing month.
        self.store.reserve('brightdata','old-pending',1,4500,10,{},NOW-timedelta(days=35))
        self.store.db.execute("UPDATE discovery_provider_jobs SET created_at=%s WHERE job_key='old-pending'",
                              (NOW-timedelta(days=35),))
        self.assertIsNone(self.store.reserve('brightdata','overrun',1,4500,2,{},NOW,verified_at=verified_at))

    def test_concurrent_dashboard_reservations_cannot_reuse_last_credit(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        barrier=Barrier(2)
        def reserve(key):
            store=Store(URL)
            try:
                barrier.wait(timeout=10)
                job=store.reserve('brightdata',key,1,4500,1,{},NOW,verified_at=NOW.isoformat())
                if job:
                    store.update_job(key,'complete')
                return bool(job)
            finally:
                store.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(reserve,['parallel-a','parallel-b'])),1)

    def test_exhausted_provider_allowance_does_not_trigger_search(self):
        calls=[]
        def request(method,url,**kwargs):
            calls.append(url)
            return dict(account_status='Active',plan_id='free',plan_monthly_price=0,plan_searches_left=0)
        with patch.dict(os.environ,{'SERPAPI_API_KEY':'test-placeholder'}):
            with self.assertRaises(ProviderDisabled):SerpDiscovery(self.store,request).search('Hà Nội',NOW)
        self.assertEqual(calls,['https://serpapi.com/account.json'])
        self.assertEqual(self.store.db.execute('SELECT count(*) AS n FROM discovery_provider_jobs').fetchone()['n'],0)

    def test_syndicated_mentions_do_not_inflate_popularity(self):
        c=candidate('place');c.original_text='Same syndicated story'
        self.store.upsert(c,NOW)
        d=copy.deepcopy(c);d.source_slug='ticketgo';d.source_url='https://ticketgo.vn/event/place'
        self.store.register('ticketgo','TicketGo',True)
        self.store.upsert(d,NOW)
        self.assertEqual(self.feed()[0]['evidence_label'],'Mới được nhắc đến')
        d.original_text='An independently authored review with new evidence'
        self.store.upsert(d,NOW)
        self.assertEqual(self.feed()[0]['attention_label'],'Đang được quan tâm')

    def test_observation_facts_control_every_display_field_and_social_cannot_replace(self):
        from psycopg.types.json import Jsonb
        c=candidate();c.price_text='100.000đ';c.image_permitted=True;c.image_association_verified=True;c.image_url='https://ticketbox.vn/a.jpg'
        def permission(source,image):
            return dict(id=source,source_slug=source,scope='asset',image_url=image,creator='Test creator',
                        license_name='Test license',license_url='https://example.org/license',
                        evidence_url='https://example.org/permission',reviewed_at=NOW.isoformat())
        c.image_permission=permission('ticketbox',c.image_url)
        self.store.sync_image_permissions([c.image_permission,permission('ticketgo','https://ticketgo.vn/b.jpg')])
        item_id=self.store.upsert(c,NOW)
        d=copy.deepcopy(c);d.source_slug='ticketgo';d.source_name='TicketGo';d.source_url='https://ticketgo.vn/event/test'
        self.store.register('ticketgo','TicketGo',True)
        self.store.upsert(d,NOW)
        d.title='Tên mới';d.venue_name='Địa điểm mới';d.address='20 Tràng Tiền, Hà Nội';d.price_text='200.000đ'
        d.verified_at=(NOW+timedelta(minutes=1)).isoformat();d.image_url='https://ticketgo.vn/b.jpg'
        d.image_permission=permission('ticketgo',d.image_url)
        self.assertEqual(self.store.upsert(d,NOW),item_id)
        row = self.feed()[0]
        observed = dict(row)
        for field in ['title_vi','description_vi','venue_name','address','price_text','image_url']:
            self.assertEqual(observed[field], d.payload()[field])
        self.assertEqual(row['image_source']['url'],d.source_url)
        self.assertEqual(row['sources'][0]['url'],d.source_url)
        from datetime import datetime
        self.assertEqual(datetime.fromisoformat(row['next_occurrence']['starts_at']),datetime.fromisoformat(d.occurrences[0].starts_at))
        self.assertIsNone(row['place_id'])
        social=copy.deepcopy(c);social.source_slug='tiktok';social.platform='tiktok';social.source_url='https://www.tiktok.com/@test/video/123'
        self.store.register('tiktok','TikTok',True,'tiktok')
        self.store.upsert(social,NOW)
        before=self.feed()[0]
        self.store.db.execute("UPDATE discovery_observations SET facts=%s,verified_at=%s WHERE source_slug='tiktok'",
            (Jsonb(dict(version=1,title_vi='Wrong social title')),NOW+timedelta(minutes=2)))
        self.assertEqual(self.feed()[0]['title_vi'],before['title_vi'])
        # A missing/invalid snapshot falls back to a complete website observation.
        self.store.db.execute("UPDATE discovery_observations SET facts=facts-'address' WHERE source_slug='ticketgo'")
        self.assertEqual(self.feed()[0]['title_vi'],c.payload()['title_vi'])

    def test_equal_verification_tie_and_legacy_facts_are_withheld(self):
        c=candidate();self.store.upsert(c,NOW)
        self.store.register('aaa','First',True)
        d=copy.deepcopy(c);d.source_slug='aaa';d.source_url='https://ticketgo.vn/event/tie'
        self.store.upsert(d,NOW)
        d.price_text='Tie winner';self.store.upsert(d,NOW)
        self.assertEqual(self.feed()[0]['price_text'],'Tie winner')
        self.store.db.execute("UPDATE discovery_observations SET facts='{}'")
        self.assertEqual(self.feed(),[])
        self.assertEqual(self.store.db.execute('SELECT reason FROM discovery_evaluate(%s,%s)',(NOW,'hanoi')).fetchone()['reason'],'incomplete_facts')
        self.store.upsert(c,NOW)
        self.assertEqual(len(self.feed()),1)

    def test_identity_conflict_does_not_change_existing_verification(self):
        c=candidate();item=self.store.upsert(c,NOW)
        c.kind='place';c.occurrences=[];c.verified_at=(NOW+timedelta(minutes=1)).isoformat()
        with self.assertRaisesRegex(ValueError,'identity_conflict'):self.store.upsert(c,NOW)
        c.kind='event';c.occurrences=candidate().occurrences;c.city_slug='danang';c.address='10 Hải Phòng, Đà Nẵng'
        with self.assertRaisesRegex(ValueError,'identity_conflict'):self.store.upsert(c,NOW)
        row=self.store.db.execute('SELECT verified_at FROM discovery_observations WHERE item_id=%s',(item,)).fetchone()
        self.assertEqual(row['verified_at'],NOW)
        self.assertEqual(len(self.feed()),1)

    def test_replay_preserves_unchanged_occurrence_rows(self) -> None:
        from trending.model import Occurrence
        page = candidate()
        item = self.store.upsert(page, NOW)

        def sessions():
            return self.store.db.execute("""
                SELECT s.xmin::text AS version, s.starts_at, s.ends_at, s.precision
                FROM discovery_occurrences s JOIN discovery_observations o ON o.id=s.observation_id
                WHERE o.item_id=%s ORDER BY s.starts_at
            """, (item,)).fetchall()

        original = sessions()
        self.assertEqual(len(original), 1)
        self.store.upsert(page, NOW)
        self.assertEqual(sessions(), original)
        second = Occurrence((NOW + timedelta(days=3)).isoformat(),
                            (NOW + timedelta(days=3, hours=2)).isoformat())
        page.occurrences.append(second)
        self.store.upsert(page, NOW)
        self.assertEqual(sessions()[:1], original)
        self.assertEqual(len(sessions()), 2)
        page.occurrences.pop()
        self.store.upsert(page, NOW)
        self.assertEqual(sessions(), original)

    def test_whole_schedule_requires_symmetric_coverage(self):
        from trending.model import Occurrence
        c=candidate();second=Occurrence((NOW+timedelta(days=2)).isoformat(),(NOW+timedelta(days=2,hours=2)).isoformat())
        c.occurrences.append(second);self.store.upsert(c,NOW)
        self.store.register('ticketgo','TicketGo',True)
        d=copy.deepcopy(c);d.source_slug='ticketgo';d.source_url='https://ticketgo.vn/event/test'
        d.occurrences=d.occurrences[:1];self.store.upsert(d,NOW)
        self.assertEqual(self.feed(),[])
        self.assertEqual(self.store.db.execute('SELECT reason FROM discovery_evaluate(%s,%s)',(NOW,'hanoi')).fetchone()['reason'],'unresolved_sessions')
        d.occurrences.append(copy.deepcopy(second));self.store.upsert(d,NOW)
        self.assertEqual(len(self.feed()),1)
        d.occurrences[1].ends_at=(NOW+timedelta(days=2,hours=3)).isoformat();self.store.upsert(d,NOW)
        self.assertEqual(self.feed(),[])
        # An empty relevant set cannot corroborate a nonempty one.
        self.store.db.execute("DELETE FROM discovery_occurrences WHERE observation_id IN (SELECT id FROM discovery_observations WHERE source_slug='ticketgo')")
        self.assertEqual(self.feed(),[])

    def test_date_only_must_contain_full_timed_session_and_equivalent_timezones(self):
        from datetime import datetime, timezone
        from trending.model import ICT, Occurrence
        c=candidate();self.store.upsert(c,NOW)
        self.store.register('ticketgo','TicketGo',True)
        d=copy.deepcopy(c);d.source_slug='ticketgo';d.source_url='https://ticketgo.vn/event/test'
        for o in d.occurrences:
            o.starts_at=datetime.fromisoformat(o.starts_at).astimezone(ICT).isoformat()
            o.ends_at=datetime.fromisoformat(o.ends_at).astimezone(ICT).isoformat()
        self.store.upsert(d,NOW);self.assertEqual(len(self.feed()),1)
        day=datetime.fromisoformat(d.occurrences[0].starts_at).replace(hour=0,minute=0)
        d.occurrences=[Occurrence(day.isoformat(),(day+timedelta(days=1)).isoformat(),'date')]
        self.store.upsert(d,NOW);self.assertEqual(len(self.feed()),1)
        # date evidence ending during a timed session is insufficient.
        d.occurrences[0].ends_at=(NOW+timedelta(days=1,hours=1)).isoformat()
        self.store.upsert(d,NOW);self.assertEqual(self.feed(),[])

    def test_health_reads_the_combined_window_once_per_city(self) -> None:
        from trending.health import report

        event = candidate()
        event.occurrences = [Occurrence(
            (NOW + timedelta(days=12)).isoformat(),
            (NOW + timedelta(days=12, hours=1)).isoformat(),
        )]
        self.store.upsert(event, NOW)
        db = Mock(wraps=self.store.db)
        cities = ["hanoi", "danang", "hcmc"]
        health = report(db, cities, NOW)
        evaluated = [
            call.args[1] for call in db.execute.call_args_list
            if "discovery_evaluate_all(" in call.args[0]
        ]
        self.assertEqual(evaluated, [(NOW, city) for city in cities])
        hanoi = health["cities"]["hanoi"]
        self.assertEqual(hanoi["eligible_total"], 0)
        self.assertEqual(hanoi["planning_total"], 1)
        self.assertEqual(hanoi["coverage"]["sections"], {"planning": 1})
        self.assertEqual(health["cities"]["danang"]["planning_total"], 0)

    def test_health_agrees_with_api_and_is_read_only(self):
        from trending.health import report
        self.store.upsert(candidate('place'),NOW)
        run=self.store.start_run(['ticketbox'],['hanoi'],'ticketbox')
        self.store.db.execute('UPDATE discovery_ingestion_runs SET heartbeat_at=%s WHERE id=%s',(NOW-timedelta(minutes=31),run))
        health=report(self.store.db,['hanoi','hcmc','danang'],NOW+timedelta(hours=145))
        self.assertEqual(health['cities']['hanoi']['eligible_total'],len(self.feed(now=NOW+timedelta(hours=145))))
        self.assertEqual(len(health['cities']['hanoi']['losing_last_fresh_evidence_within_24h']),1)
        self.assertTrue(health['cities']['danang']['empty'])
        self.assertEqual(health['runs'][0]['status'],'interrupted')
        self.assertEqual(self.store.db.execute('SELECT status FROM discovery_ingestion_runs WHERE id=%s',(run,)).fetchone()['status'],'running')
        self.assertIn('NOT a live',health['provider_accounting']['label'])

    def test_transaction_failure_rolls_back_observation_and_keeps_other_items(self):
        c=candidate();self.store.upsert(c,NOW)
        old=self.store.db.execute('SELECT verified_at,facts FROM discovery_observations').fetchone()
        self.store.db.execute("""CREATE FUNCTION pg_temp.reject_occurrence() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'injected failure'; END $$""")
        self.store.db.execute('CREATE TRIGGER reject_occurrence BEFORE INSERT ON discovery_occurrences FOR EACH ROW EXECUTE FUNCTION pg_temp.reject_occurrence()')
        try:
            c.verified_at=(NOW+timedelta(minutes=1)).isoformat();c.price_text='should roll back'
            with self.assertRaises(psycopg.Error):self.store.upsert(c,NOW)
        finally:
            self.store.db.execute('DROP TRIGGER reject_occurrence ON discovery_occurrences')
        self.assertEqual(self.store.db.execute('SELECT verified_at,facts FROM discovery_observations').fetchone(),old)
        self.assertEqual(len(self.feed()),1)

    def test_multi_session_import_deduplicates_and_replaces_sessions(self):
        event = candidate()
        timed_start = NOW + timedelta(hours=2)
        timed_end = timed_start + timedelta(hours=2)
        date_start = NOW + timedelta(days=5)
        date_end = date_start + timedelta(days=1)
        timed = Occurrence(timed_start.isoformat(), timed_end.isoformat(), 'time')
        day = Occurrence(date_start.isoformat(), date_end.isoformat(), 'date')
        event.occurrences = [timed, timed, day]
        item_id = self.store.upsert(event, NOW)

        def sessions():
            return self.store.db.execute('''SELECT starts_at,ends_at,precision
                FROM discovery_occurrences ORDER BY starts_at''').fetchall()

        self.assertEqual(sessions(), [dict(starts_at=timed_start, ends_at=timed_end, precision='time'),
                                      dict(starts_at=date_start, ends_at=date_end, precision='date')])
        event.occurrences = [day]
        self.assertEqual(self.store.upsert(event, NOW), item_id)
        self.assertEqual(sessions(), [dict(starts_at=date_start, ends_at=date_end, precision='date')])

    def test_connection_loss_reconnects_once_without_retrying_write(self):
        from trending.progress import Progress
        progress=Progress(self.store,['ticketbox'],['hanoi'])
        progress.start_source('ticketbox')
        self.store.db.close()
        with patch.object(self.store,'upsert',wraps=self.store.upsert) as upsert:
            ok,_=progress.call('upsert',candidate(),NOW)
            self.assertFalse(ok);self.assertEqual(upsert.call_count,1)
        self.assertTrue(progress.available);self.assertTrue(progress.reconnect_attempted)
        self.assertTrue(progress.call('upsert',candidate(),NOW)[0])
        self.store.db.close()
        self.assertFalse(progress.call('upsert',candidate(),NOW)[0])
        self.assertFalse(progress.available)
        self.store.reconnect()  # restore the test fixture only, not the run
        self.assertEqual(len(self.feed()),1)

    def test_refresh_existing_filters_new_entries_and_failed_fetch_preserves_time(self):
        from argparse import Namespace
        from contextlib import redirect_stdout
        import io
        existing=candidate();self.store.upsert(existing,NOW)
        before=self.store.db.execute('SELECT verified_at FROM discovery_observations').fetchone()['verified_at']
        self.assertEqual(len(self.store.refresh_targets('ticketbox',NOW)),1)
        self.assertEqual(self.store.refresh_targets('ticketbox',NOW,'danang'),[])
        args=Namespace(sources='ticketbox',city=None,pilot=False,write_db=True,browser=False,
                       supplemental=False,providers=False,refresh_existing=True,limit=12,out=None)
        class Clock:
            @staticmethod
            def now(tz):return NOW+timedelta(hours=1)
        fresh=copy.deepcopy(existing);fresh.verified_at=(NOW+timedelta(hours=1)).isoformat()
        sibling=copy.deepcopy(fresh);sibling.source_url='https://ticketbox.vn/new-unrequested'
        def execute(rows,failures):
            def collect(*args, on_candidate, **kwargs):
                for row in rows:
                    on_candidate(row)
                return [], failures
            with patch.dict(os.environ,{'DATABASE_URL':URL}),patch('trending.__main__.datetime',Clock), \
                 patch('trending.__main__.Store',return_value=self.store),patch.object(self.store,'close'), \
                 patch('trending.__main__.PublicClient'),patch('trending.__main__.collect_source',side_effect=collect), \
                 redirect_stdout(io.StringIO()):
                return run_replay(args)
        failed=execute([], [{'stage':'detail','reason':'http_503'}])
        self.assertNotEqual(failed['status'],'complete')
        self.assertEqual(self.store.db.execute('SELECT verified_at FROM discovery_observations').fetchone()['verified_at'],before)
        incomplete = copy.deepcopy(fresh)
        incomplete.reasons.append('unresolved_individual_sessions')
        success = execute([incomplete, copy.deepcopy(incomplete), fresh, copy.deepcopy(fresh), sibling], [])
        stats = success['sources']['ticketbox']
        self.assertEqual((stats['accepted'], stats['rejected'], stats['failed']), (1, 1, 0))
        self.assertEqual(self.store.db.execute('SELECT count(*) AS n FROM discovery_observations').fetchone()['n'],1)
        self.assertGreater(self.store.db.execute('SELECT verified_at FROM discovery_observations').fetchone()['verified_at'],before)

    def test_default_recheck_saves_other_publishers_and_completed_pages_before_interrupt(self):
        from bs4 import BeautifulSoup
        self.store.register('ticketgo', 'TicketGo', True)
        early = candidate()
        early.source_slug = 'ticketgo'
        early.source_url = 'https://ticketgo.vn/event/first-publisher'
        early.title = 'First publisher'
        saved = candidate()
        pending = candidate()
        pending.title = 'Unfetched event'
        pending.source_url = 'https://ticketbox.vn/z-after-interrupt-12345'
        for row in (early, saved, pending):
            self.store.upsert(row, NOW)

        later = NOW + timedelta(hours=1)
        for row in (early, saved):
            row.verified_at = later.isoformat()
        clock = Mock()
        clock.now.return_value = later
        page = BeautifulSoup('<main></main>', 'html.parser')
        ticketgo = Mock(spec=['fetch', 'parse_many'])
        ticketgo.fetch.return_value = page
        ticketgo.parse_many.return_value = [early]
        ticketbox = Mock(spec=['fetch', 'parse_many'])
        ticketbox.parse_many.return_value = [saved]

        def verification_times():
            return {r['source_url']: r['verified_at'] for r in self.store.db.execute(
                'SELECT source_url,verified_at FROM discovery_observations')}

        def fetch_ticketbox(_client, url):
            self.assertEqual(verification_times()[early.source_url], later)
            if url == pending.source_url:
                self.assertEqual(verification_times()[saved.source_url], later)
                raise KeyboardInterrupt
            return page

        ticketbox.fetch.side_effect = fetch_ticketbox
        args = Namespace(sources=None, city=None, pilot=False, write_db=True, browser=False,
                         supplemental=False, providers=False, refresh_existing=True, limit=12, out=None)
        adapters = {'ticketbox': Mock(return_value=ticketbox), 'ticketgo': Mock(return_value=ticketgo)}
        with patch.dict(os.environ, {'DATABASE_URL': URL}), patch('trending.__main__.datetime', clock), \
             patch('trending.__main__.Store', return_value=self.store), patch.object(self.store, 'close'), \
             patch.dict('trending.adapters.CLASSES', adapters, clear=True), \
             patch('trending.__main__.PublicClient'), redirect_stdout(StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                run_replay(args)

        self.assertEqual(verification_times()[pending.source_url], NOW)
        receipts = {r['source_slug']: (r['status'], r['accepted']) for r in self.store.db.execute(
            'SELECT source_slug,status,accepted FROM discovery_ingestion_runs')}
        self.assertEqual(receipts, {'__run__': ('failed', 2), 'ticketgo': ('complete', 1),
                                    'ticketbox': ('partial', 1)})

    def test_run_continues_after_bad_candidate_failed_write_and_source(self):
        from argparse import Namespace
        from contextlib import redirect_stdout
        from datetime import datetime
        import io
        args=Namespace(sources='ticketbox,ticketgo',city=None,pilot=True,write_db=True,browser=False,
                       supplemental=False,providers=False,limit=12,out=None)
        class Clock:
            @staticmethod
            def now(tz):return NOW
        good=candidate();bad=candidate();bad.title=None
        write_bad=candidate();write_bad.source_url='https://ticketbox.vn/failed'
        other=candidate('place');other.source_url='https://ticketbox.vn/other'
        calls=[]
        real_upsert=self.store.upsert
        def upsert(c,now):
            calls.append(c.source_url)
            if c.source_url.endswith('/failed'):raise psycopg.DataError('secret must never be printed')
            return real_upsert(c,now)
        def collect(slug,*args,**kwargs):
            kwargs['heartbeat']()
            # Receipts already exist while collection is in progress.
            self.assertEqual(self.store.db.execute("SELECT count(*) AS n FROM discovery_ingestion_runs WHERE status='running'").fetchone()['n'],2)
            if slug=='ticketgo':raise RuntimeError('parser exception with secret')
            return [good,bad,write_bad,other],[]
        output=io.StringIO()
        with patch.dict(os.environ,{'DATABASE_URL':URL}),patch('trending.__main__.datetime',Clock),\
             patch('trending.__main__.Store',return_value=self.store),patch.object(self.store,'close'),\
             patch('trending.__main__.PublicClient'),patch('trending.__main__.collect_source',side_effect=collect),\
             patch.object(self.store,'upsert',side_effect=upsert),redirect_stdout(output):
            result=run_replay(args)
        self.assertEqual(result['status'],'partial')
        self.assertEqual(result['sources']['ticketbox']['accepted'],2)
        self.assertEqual(result['sources']['ticketbox']['failed'],2)
        self.assertEqual(result['sources']['ticketgo']['status'],'failed')
        self.assertEqual(len(self.feed()),2)
        self.assertEqual(calls.count(write_bad.source_url),1)
        self.assertNotIn('secret',output.getvalue())
        self.assertEqual(self.store.db.execute('SELECT status FROM discovery_ingestion_runs WHERE id=%s',(result['run_id'],)).fetchone()['status'],'partial')

    def test_handled_interrupt_closes_active_source_receipt_and_preserves_imports(self):
        args = Namespace(sources='ticketbox,ticketgo,vnexpress', city=None, pilot=True,
                         write_db=True, browser=False, supplemental=False, providers=False,
                         limit=12, out=None)
        first = candidate()
        saved = candidate('place')
        saved.source_slug = 'ticketgo'
        saved.source_name = 'TicketGo'
        saved.source_url = 'https://ticketgo.vn/event/saved-before-interrupt'
        interrupted = copy.deepcopy(saved)
        interrupted.source_url = 'https://ticketgo.vn/event/interrupted'
        upsert = self.store.upsert
        clock = Mock()
        clock.now.return_value = NOW

        def import_candidate(candidate, now):
            if candidate is interrupted:
                raise KeyboardInterrupt('private detail')
            return upsert(candidate, now)

        output = StringIO()
        with patch.dict(os.environ, {'DATABASE_URL': URL}), \
             patch('trending.__main__.datetime', clock), \
             patch('trending.__main__.Store', return_value=self.store), patch.object(self.store, 'close'), \
             patch('trending.__main__.PublicClient'), \
             patch('trending.__main__.collect_source', side_effect=[([first], []), ([saved, interrupted], [])]) as collect, \
             patch.object(self.store, 'upsert', side_effect=import_candidate), redirect_stdout(output):
            with self.assertRaises(KeyboardInterrupt):
                run_replay(args)

        rows = self.store.db.execute('''SELECT source_slug,status,accepted,failed,diagnostics
            FROM discovery_ingestion_runs''').fetchall()
        receipts = {row['source_slug']: row for row in rows}
        self.assertEqual(set(receipts), {'__run__', 'ticketbox', 'ticketgo'})
        self.assertEqual(receipts['ticketbox']['status'], 'complete')
        self.assertEqual(receipts['ticketgo']['status'], 'partial')
        self.assertEqual(receipts['ticketgo']['accepted'], 1)
        self.assertEqual(receipts['ticketgo']['failed'], 1)
        self.assertEqual(receipts['ticketgo']['diagnostics']['reasons'], {'KeyboardInterrupt': 1})
        self.assertEqual(receipts['__run__']['status'], 'failed')
        self.assertEqual(receipts['__run__']['accepted'], 2)
        self.assertEqual(collect.call_count, 2)
        self.assertEqual(len(self.feed()), 2)
        self.assertNotIn('private detail', output.getvalue())

    def test_primary_place_match_and_price_follow_selected_observation(self):
        c=candidate();self.store.upsert(c,NOW)
        self.store.register('ticketgo','TicketGo',True)
        d=copy.deepcopy(c);d.source_slug='ticketgo';d.source_url='https://ticketgo.vn/event/test'
        self.store.upsert(d,NOW)
        city=self.store.db.execute("INSERT INTO cities(slug,name,country_code) VALUES ('hanoi','Hanoi','VN') ON CONFLICT(slug) DO UPDATE SET name=excluded.name RETURNING id").fetchone()['id']
        place=self.store.db.execute("INSERT INTO places(city_id,source,name,address) VALUES (%s,'curated','New venue','20 Tràng Tiền, Hà Nội') RETURNING id",(city,)).fetchone()['id']
        try:
            d.venue_name='New venue';d.address='20 Tràng Tiền, Hà Nội';d.price_text='250.000đ'
            d.verified_at=(NOW+timedelta(minutes=1)).isoformat();self.store.upsert(d,NOW)
            row=self.feed()[0]
            self.assertEqual(row['place_id'],str(place));self.assertEqual(row['price_text'],d.price_text)
            self.assertEqual(row['venue_name'],d.venue_name)
            c.verified_at=(NOW+timedelta(minutes=2)).isoformat();self.store.upsert(c,NOW)
            row=self.feed()[0]
            self.assertIsNone(row['place_id']);self.assertIsNone(row['price_text'])
            self.assertEqual(row['venue_name'],c.venue_name)
        finally:
            self.store.db.execute('DELETE FROM places WHERE id=%s',(place,))

    def test_health_detects_publication_expiry_even_with_new_verification(self):
        from trending.health import report
        c=candidate('place');c.published_at=(NOW-timedelta(days=6,hours=12)).isoformat()
        self.store.upsert(c,NOW)
        health=report(self.store.db,['hanoi'],NOW)
        self.assertEqual(len(health['cities']['hanoi']['losing_last_fresh_evidence_within_24h']),1)
        self.assertEqual(self.feed(now=NOW+timedelta(hours=13)),[])

    def test_expired_sessions_do_not_conflict_with_the_upcoming_window(self):
        from trending.model import Occurrence
        c=candidate();self.store.upsert(c,NOW)
        self.store.register('ticketgo','TicketGo',True)
        d=copy.deepcopy(c);d.source_slug='ticketgo';d.source_url='https://ticketgo.vn/event/test'
        d.occurrences.append(Occurrence((NOW-timedelta(days=2)).isoformat(),(NOW-timedelta(days=1)).isoformat()))
        self.store.upsert(d,NOW)
        self.assertEqual(len(self.feed()),1)

    def test_roundup_entries_replay_disappearance_and_scoped_cancellation(self):
        c=candidate();c.entry_key='anchor:a';first=self.store.upsert(c,NOW)
        d=copy.deepcopy(c);d.entry_key='anchor:b';d.title='Second workshop';second=self.store.upsert(d,NOW)
        self.assertNotEqual(first,second)
        self.assertEqual(self.store.upsert(d,NOW),second)
        self.assertEqual(len(self.feed()),2)
        self.store.cancel(c.source_slug,c.source_url,NOW,c.entry_key)
        self.assertEqual([x['id'] for x in self.feed()],[second])

    def test_roundup_publication_cannot_rejuvenate_old_place(self):
        c=candidate('place');c.entry_key='anchor:a';self.store.upsert(c,NOW)
        c.published_at=(NOW+timedelta(days=8)).isoformat()
        c.verified_at=c.published_at
        with self.assertRaisesRegex(ValueError,'stale_roundup_evidence'):
            self.store.upsert(c,NOW+timedelta(days=8))
        row=self.store.db.execute('SELECT verified_at FROM discovery_observations').fetchone()
        self.assertEqual(row['verified_at'],NOW)

    def test_roundup_same_destination_dedupes_source_links(self):
        c=candidate();c.entry_key='anchor:a';first=self.store.upsert(c,NOW)
        c.entry_key='anchor:b';self.assertEqual(self.store.upsert(c,NOW),first)
        self.assertEqual(len(self.feed()[0]['sources']),1)

    def test_pilot_caps_are_durable_and_platform_scoped(self):
        self.store.db.execute("INSERT INTO discovery_pilots(id) VALUES ('coverage-20261108')")
        for platform in ['facebook','instagram','tiktok']:
            for n in range(3):
                self.assertTrue(self.store.reserve('brightdata',f'{platform}-{n}',1,4500,4500,{'platform':platform},NOW,pilot_id='coverage-20261108'))
            self.assertIsNone(self.store.reserve('brightdata',platform+'-overflow',1,4500,4500,{'platform':platform},NOW,pilot_id='coverage-20261108'))
        for n in range(6):
            self.assertTrue(self.store.reserve('serpapi',f'search-{n}',1,200,200,{},NOW,pilot_id='coverage-20261108'))
        self.assertIsNone(self.store.reserve('serpapi','search-overflow',1,200,200,{},NOW,pilot_id='coverage-20261108'))
        from trending.pilot import open_pilot_ledger
        restored = open_pilot_ledger(URL)
        restored.close()
        self.store.update_job('facebook-0','unknown')
        old=self.store.reserve('brightdata','facebook-0',1,4500,4500,{'platform':'facebook'},NOW,pilot_id='coverage-20261108')
        self.assertFalse(old['created_now'])
        self.assertEqual(old['status'],'unknown')

    def test_tiktok_profile_and_post_share_existing_pilot_budget(self):
        pilot = 'coverage-20261108'
        self.store.db.execute('INSERT INTO discovery_pilots(id) VALUES (%s)', (pilot,))
        for n in (1, 2):
            self.store.reserve('brightdata', f'old-post-{n}', 1, 4500, 4500,
                               {'platform': 'tiktok'}, NOW, pilot_id=pilot)
        request = Mock(side_effect=[{'snapshot_id': 'sd_example'}, {'status': 'ready'}, []])
        with patch.dict(os.environ, {'BRIGHTDATA_API_KEY': 'test'}, clear=True), patch(
            'trending.providers.bright_preflight', return_value=(40, NOW.isoformat())
        ):
            client = BrightSocial(self.store, request, pilot_id=pilot)
            self.assertEqual(client.collect_tiktok_profile('https://www.tiktok.com/@venue', NOW), [])
            self.assertEqual(client.collect_tiktok_profile('https://www.tiktok.com/@venue', NOW), [])
            with self.assertRaisesRegex(ProviderDisabled, 'brightdata_monthly_cap'):
                client.collect_tiktok_profile('https://www.tiktok.com/@another', NOW)
        self.assertEqual(request.call_count, 3)
        self.assertEqual(self.store.db.execute("""SELECT sum(reserved_units) AS units
            FROM discovery_provider_jobs WHERE pilot_id=%s AND provider='brightdata'""", (pilot,)).fetchone()['units'], 3)

    def test_register_skips_unchanged_sources_and_applies_edits(self) -> None:
        def version() -> dict[str, object]:
            row = self.store.db.execute(
                "SELECT ctid, name, enabled FROM discovery_sources WHERE slug = 'ticketbox'"
            ).fetchone()
            assert row is not None
            return row

        original = version()
        self.store.register("ticketbox", "Ticketbox", True)
        self.assertEqual(version(), original)
        self.store.register("ticketbox", "New name", False)
        changed = version()
        self.assertEqual(changed["name"], "New name")
        self.assertFalse(changed["enabled"])

    def test_failed_grant_batch_rolls_back_earlier_rows(self) -> None:
        with self.assertRaises(psycopg.errors.NotNullViolation):
            self.store.sync_image_permissions([{"id": "first", "revoked": True}, {"id": None}])
        grants = self.store.db.execute("SELECT id FROM discovery_image_permissions").fetchall()
        self.assertEqual(grants, [])

    def test_refresh_rechecks_the_same_branch_photo_and_credit(self) -> None:
        """Refreshing without a local grant must not discard a reviewed database grant."""
        from trending.images import authorize

        event = candidate()
        event.image_url = "https://example.com/event.jpg"
        event.image_association_verified = True
        permission: dict[str, object] = {
            "id": "reviewed-event", "scope": "asset", "creator": "Organizer",
            "source_slug": event.source_slug, "image_url": event.image_url,
            "license_name": "test", "license_url": "https://example.com/license",
            "evidence_url": "https://example.com/review", "reviewed_at": NOW.isoformat(),
        }
        self.store.sync_image_permissions([permission])
        authorize(event, NOW, [permission])
        self.store.upsert(event, NOW)

        authorize(event, NOW, [])
        self.store.upsert(event, NOW)
        (card,) = self.feed()
        self.assertEqual(card["image_url"], event.image_url)
        credit = card["image_credit"]
        assert credit is not None
        self.assertEqual(credit["creator"], "Organizer")

        event.image_url = "https://example.com/different.jpg"
        self.store.upsert(event, NOW)
        self.assertIsNone(self.feed()[0]["image_url"])

    def test_photo_expiry_is_enforced_between_imports(self) -> None:
        """A delayed collector must not extend the publisher's latest deadline."""
        from trending.images import authorize

        event = candidate()
        event.image_url = "https://example.com/limited.jpg"
        event.image_association_verified = True
        approval: dict[str, object] = {
            "id": "limited", "scope": "asset", "source_slug": event.source_slug,
            "image_url": event.image_url, "creator": "Organizer", "license_name": "test",
            "license_url": "https://example.com/license", "evidence_url": event.source_url,
            "reviewed_at": NOW.isoformat(), "expires_at": (NOW + timedelta(hours=1)).isoformat(),
        }
        self.store.sync_image_permissions([approval])
        authorize(event, NOW, [approval])
        self.store.upsert(event, NOW)
        self.assertEqual(self.feed()[0]["image_url"], event.image_url)
        deadline = NOW + timedelta(hours=1)
        self.assertIsNone(self.feed(deadline)[0]["image_url"])
        older = dict(approval, reviewed_at=(NOW - timedelta(days=1)).isoformat())
        del older["expires_at"]
        self.store.sync_image_permissions([older])
        self.assertIsNone(self.feed(deadline)[0]["image_credit"])

        # A malformed deadline must never take down the event feed.
        newer = dict(approval, reviewed_at=deadline.isoformat(), expires_at="invalid")
        self.store.sync_image_permissions([newer])
        self.assertIsNone(self.feed(deadline)[0]["image_url"])

    def test_revoking_permission_hides_existing_image(self):
        c=candidate();c.image_url='https://example.com/image.jpg';c.image_permitted=True;c.image_association_verified=True
        p: dict[str, object] = {
            "id": "permitted", "scope": "asset", "source_slug": c.source_slug, "image_url": c.image_url,
            "creator": "Publisher", "license_name": "test", "license_url": "https://example.com/license",
            "evidence_url": "https://example.com/permission", "reviewed_at": NOW.isoformat(),
        }
        c.image_permission=p
        self.store.sync_image_permissions([p]);self.store.upsert(c,NOW)
        self.assertEqual(self.feed()[0]['image_url'],c.image_url)
        self.store.sync_image_permissions([])
        self.store.sync_image_permissions([dict(p, id="unrelated")])
        self.assertEqual(self.feed()[0]["image_url"], c.image_url)

        self.store.sync_image_permissions([dict(p, revoked=True)])
        self.store.sync_image_permissions([p])  # A delayed replay cannot undo withdrawal.
        self.assertIsNone(self.feed()[0]['image_url'])

    def test_concurrent_pilot_reservations_cannot_exceed_platform_cap(self):
        from concurrent.futures import ThreadPoolExecutor
        self.store.db.execute("INSERT INTO discovery_pilots(id) VALUES ('coverage-20261108')")
        def reserve(n):
            s=Store(URL)
            try:return bool(s.reserve('brightdata',f'concurrent-{n}',1,4500,4500,{'platform':'facebook'},NOW,pilot_id='coverage-20261108'))
            finally:s.close()
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sum(pool.map(reserve,range(12))),3)

    def test_timely_windows_ongoing_and_planning(self):
        from trending.model import Occurrence
        for days,section in [(6,'weekly'),(7,'planning'),(29,'planning')]:
            c=candidate();c.source_url+=str(days);c.title+=str(days)
            c.occurrences=[Occurrence((NOW+timedelta(days=days)).isoformat(),(NOW+timedelta(days=days,hours=2)).isoformat())]
            item=self.store.upsert(c,NOW)
            row=self.store.db.execute("SELECT payload FROM discovery_evaluate_all(%s,'hanoi') WHERE item_id=%s::uuid AND reason='eligible'",(NOW,item)).fetchone()
            self.assertEqual(row['payload']['section'],section)
            if section=='planning':self.assertNotIn(item,[x['id'] for x in self.feed()])
        c=candidate();c.occurrences=[Occurrence((NOW-timedelta(hours=1)).isoformat(),(NOW+timedelta(hours=1)).isoformat())]
        item=self.store.upsert(c,NOW)
        self.assertEqual(next(x for x in self.feed() if x['id']==item)['timing_status'],'ongoing')
        # A changed evaluation clock must not rejuvenate evidence.
        self.assertEqual(self.feed(NOW+timedelta(hours=169)),[])

    def test_social_authority_requires_reviewed_account_venue_and_gate(self):
        c=candidate();c.platform='instagram';c.source_slug='instagram';c.source_url='https://www.instagram.com/p/sample'
        c.owner_key='organizer';c.authority_type='organizer'
        self.store.register('instagram','Instagram',True,'instagram')
        self.store.db.execute("INSERT INTO discovery_publisher_accounts(publisher_id,platform,owner_key,name,ownership_evidence_url,reviewed_at) VALUES('org','instagram','organizer','Org','https://example.com/official',%s)",(NOW,))
        v=self.store.db.execute("INSERT INTO discovery_verified_venues(publisher_id,name,address,city_slug,evidence_url,reviewed_at) VALUES('org',%s,%s,'hanoi','https://example.com/location',%s) RETURNING id",(c.venue_name,c.address,NOW)).fetchone()['id']
        c.verified_venue_id=str(v);item=self.store.upsert(c,NOW)
        self.assertEqual(self.feed(),[])
        self.store.db.execute("UPDATE discovery_publisher_accounts SET publication_enabled=true")
        self.assertEqual(self.feed()[0]['authority_type'],'organizer')
        self.store.db.execute('UPDATE discovery_verified_venues SET revoked=true')
        self.assertEqual(self.feed(),[])
        self.store.db.execute('UPDATE discovery_verified_venues SET revoked=false')
        # A website disagreeing about the full session holds the same event.
        d=candidate();d.occurrences[0].ends_at=(NOW+timedelta(days=1,hours=3)).isoformat()
        self.assertEqual(self.store.upsert(d,NOW),item)
        self.assertEqual(self.feed(),[])
        result=self.store.db.execute("SELECT reason,payload FROM discovery_evaluate_all(%s,'hanoi') WHERE item_id=%s::uuid",(NOW,item)).fetchone()
        self.assertEqual(result['reason'],'unresolved_sessions');self.assertIsNone(result['payload'])

    def test_creator_authority_places_only_and_recent(self):
        c=candidate('place');c.platform='instagram';c.source_slug='instagram'
        c.source_url='https://www.instagram.com/p/creator';c.owner_key='creator';c.authority_type='creator'
        self.store.register('instagram','Instagram',True,'instagram')
        self.store.db.execute("INSERT INTO discovery_publisher_accounts(publisher_id,platform,owner_key,name,ownership_evidence_url,reviewed_at,authority_type,publication_enabled) VALUES('reviewer','instagram','creator','Reviewer','https://example.com/profile',%s,'creator',true)",(NOW,))
        v=self.store.db.execute("INSERT INTO discovery_verified_venues(publisher_id,name,address,city_slug,evidence_url,reviewed_at) VALUES('reviewer',%s,%s,'hanoi','https://example.com/location',%s) RETURNING id",(c.venue_name,c.address,NOW)).fetchone()['id']
        c.verified_venue_id=str(v);self.store.upsert(c,NOW)
        self.assertEqual(self.feed()[0]['authority_type'],'creator')
        self.store.db.execute("UPDATE discovery_publisher_accounts SET authority_type='organizer'")
        self.assertEqual(self.feed(),[])
        self.store.db.execute("UPDATE discovery_publisher_accounts SET authority_type='creator'")
        self.store.db.execute("UPDATE discovery_observations SET published_at=%s",(NOW-timedelta(days=8),))
        self.assertEqual(self.feed(),[])
        self.store.upsert(c,NOW)
        e=candidate();e.platform='instagram';e.source_slug='instagram';e.source_url='https://www.instagram.com/p/creator-event'
        e.owner_key=c.owner_key;e.authority_type='creator';e.verified_venue_id=str(v)
        self.store.upsert(e,NOW)
        self.assertEqual(self.feed(kind='event'),[])
        self.store.db.execute('UPDATE discovery_verified_venues SET revoked=true')
        self.assertEqual(self.feed(),[])

    def test_publisher_aliases_do_not_inflate_attention(self):
        c=candidate('place');c.original_text='Original review';self.store.upsert(c,NOW)
        d=copy.deepcopy(c);d.source_slug='sister';d.source_url='https://example.com/sister';d.original_text='Different version of same owner review'
        self.store.register('sister','Sister',True);self.store.upsert(d,NOW)
        for owner in ['ticketbox','sister']:
            self.store.db.execute("INSERT INTO discovery_publisher_accounts(publisher_id,platform,owner_key,name,ownership_evidence_url,reviewed_at) VALUES('same-org','web',%s,'Org','https://example.com/ownership',%s)",(owner,NOW))
        self.assertIsNone(self.feed()[0]['attention_label'])
        self.assertEqual(self.feed()[0]['independent_mentions'],1)

    def test_pilot_trailing_slash_reuses_completed_record(self):
        self.store.db.execute("INSERT INTO discovery_pilots(id) VALUES('coverage-20261108')")
        self.store.reserve('brightdata','legacy-url',1,4500,4500,{'url':'https://www.instagram.com/p/example/','platform':'instagram'},NOW,pilot_id='coverage-20261108')
        self.store.update_job('legacy-url','complete',result=[{'url':'https://www.instagram.com/p/example/'}])
        def never(*a,**k):raise AssertionError('must reuse persisted result')
        with patch.dict(os.environ,{'BRIGHTDATA_API_KEY':'test'}):
            self.assertEqual(len(BrightSocial(self.store,never,pilot_id='coverage-20261108').collect('https://www.instagram.com/p/example',NOW)),1)
