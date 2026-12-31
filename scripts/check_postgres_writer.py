"""Exercise the actual writer SQL without sharing private backend code or credentials."""

import os
import unittest

from psycopg.errors import CheckViolation

from trending.engine_store import LIVE_DISCOVERY_WEB_SEARCH_LIMIT
from trending.live_discovery_budget import read_budget
from trending.store import Store


class WriterChecks(unittest.TestCase):
    """Use a fresh connection and temporary tables to isolate each writer scenario."""

    def setUp(self) -> None:
        """Pin the disposable endpoint independently of the collector environment."""
        port = int(os.environ["LO_TEST_POSTGRES_PORT"])
        self.store = Store(f"postgresql://postgres:ci-only@127.0.0.1:{port}/lo_trending_test")
        self.addCleanup(self.store.close)
        self.store.db.execute("SET search_path = pg_temp")
        self.store.db.execute("""
            CREATE TEMP TABLE discovery_image_permissions (
                id text PRIMARY KEY CHECK (id <> ''),
                policy jsonb NOT NULL,
                revoked boolean NOT NULL
            )
        """)

    def test_only_newer_reviews_can_replace_an_active_grant(self) -> None:
        """A delayed manifest must not undo a shorter license or a withdrawal."""
        grant: dict[str, object] = {"id": "event", "reviewed_at": "2026-12-15T08:00:00"}
        limited = dict(grant, reviewed_at="2026-12-15T02:00:00Z", expires_at="2026-12-16T00:00:00Z")
        self.store.sync_image_permissions([grant])
        self.store.sync_image_permissions([limited])
        self.store.sync_image_permissions([grant])
        self.store.sync_image_permissions([dict(grant, reviewed_at=limited["reviewed_at"])])
        rows = self.store.db.execute("SELECT policy FROM discovery_image_permissions")
        self.assertEqual(rows.fetchall(), [{"policy": limited}])
        self.store.sync_image_permissions([dict(grant, revoked=True)])
        rows = self.store.db.execute("SELECT revoked FROM discovery_image_permissions")
        self.assertEqual(rows.fetchall(), [{"revoked": True}])

    def test_empty_and_partial_imports_preserve_existing_grants(self) -> None:
        """A limited scrape cannot withdraw another publisher's grant."""
        self.store.sync_image_permissions([{"id": "first"}, {"id": "second"}])
        self.store.sync_image_permissions([])
        self.store.sync_image_permissions([{"id": "second", "revoked": True}])
        self.store.sync_image_permissions([{"id": "second"}])
        rows = self.store.db.execute(
            "SELECT id, revoked FROM discovery_image_permissions ORDER BY id"
        ).fetchall()
        self.assertEqual(
            rows,
            [{"id": "first", "revoked": False}, {"id": "second", "revoked": True}],
        )

    def test_failed_batch_rolls_back_the_earlier_withdrawal(self) -> None:
        """An invalid second row must leave the previously approved policy intact."""
        self.store.sync_image_permissions([{"id": "first"}])
        with self.assertRaises(CheckViolation):
            self.store.sync_image_permissions([{"id": "first", "revoked": True}, {"id": ""}])
        rows = self.store.db.execute("SELECT policy, revoked FROM discovery_image_permissions")
        self.assertEqual(rows.fetchall(), [{"policy": {"id": "first"}, "revoked": False}])

    def test_partial_run_keeps_final_counts_and_diagnostics(self) -> None:
        """A refresh failure must remain visible after the collector closes its receipt."""
        self.store.db.execute("""
            CREATE TEMP TABLE discovery_ingestion_runs (
                id uuid PRIMARY KEY, source_slug text, city_slug text, status text,
                heartbeat_at timestamptz, finished_at timestamptz,
                requested_cities text[], requested_sources text[], diagnostics jsonb,
                accepted int, rejected int, failed int
            )
        """)
        run_id = self.store.start_run(["source"], ["hanoi"])
        self.store.progress(run_id, 1, 0, 1, {"reason": "http_404"}, status="partial")
        rows = self.store.db.execute("""
            SELECT status, accepted, failed, diagnostics->>'reason' AS reason
            FROM discovery_ingestion_runs WHERE finished_at IS NOT NULL
        """)
        self.assertEqual(
            rows.fetchall(),
            [{"status": "partial", "accepted": 1, "failed": 1, "reason": "http_404"}],
        )

    def test_discover_budget_receipt_accounts_for_pending_and_larger_charges(self) -> None:
        """The approval receipt preserves the same conservative bounds as reservations."""
        self.store.db.execute("""
            CREATE TEMP TABLE discovery_engine_requests (
                campaign text NOT NULL, provider text NOT NULL, operation text NOT NULL, status text NOT NULL,
                reserved_usd_micros bigint NOT NULL, actual_usd_micros bigint, result jsonb
            )
        """)
        self.store.db.execute("""
            INSERT INTO discovery_engine_requests VALUES
                ('live-discovery-v1', 'openai', 'web_search', 'complete', 100, 30, '{"status":"incomplete"}'),
                ('live-discovery-v1', 'openai', 'web_search', 'unknown', 200, NULL, NULL),
                ('live-discovery-v1', 'openai', 'venue_leads', 'complete', 0, 0, NULL),
                ('live-discovery-v1', 'apify', 'actor', 'complete', 300, 400, NULL),
                ('earlier', 'openai', 'web_search', 'complete', 500, 200, NULL)
        """)
        receipt = read_budget(self.store.db)
        self.assertEqual(receipt.openai_limit_usd_micros, 100_000_000)
        self.assertEqual(receipt.rollout_limit_usd_micros, 200_000_000)
        self.assertEqual(receipt.openai_committed_usd_micros, 300)
        self.assertEqual(receipt.rollout_committed_usd_micros, 700)
        self.assertEqual(receipt.openai_web_search_limit, LIVE_DISCOVERY_WEB_SEARCH_LIMIT)
        self.assertEqual(receipt.openai_web_search_requests, 2)
        self.assertEqual(receipt.openai_web_search_remaining, LIVE_DISCOVERY_WEB_SEARCH_LIMIT - 2)
        self.assertTrue(receipt.has_accounting_overrun)
        openai = receipt.providers[1]
        self.assertEqual(openai.provider, "openai")
        self.assertEqual(openai.estimated_actual_usd_micros, 30)
        self.assertEqual(openai.unresolved_requests, 1)
        self.assertEqual(openai.incomplete_responses, 1)
        rows = self.store.db.execute("SELECT count(*) AS total FROM discovery_engine_requests")
        self.assertEqual(rows.fetchone(), {"total": 5})
