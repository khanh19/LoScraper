"""Check that the Discover preview endpoint guard confines writes to Lo_DB_DEV."""

import unittest
from unittest.mock import Mock, patch

from trending.live_discovery_preview import (
    inspect_preview,
    staging_connection_parameters,
)
from trending.live_discovery_review import Edition


class PreviewConnectionTests(unittest.TestCase):
    def test_staging_accepts_dedicated_direct_and_pooler_connections(self) -> None:
        direct = "host=db.xofbxjbrzpsocnjdsmmk.supabase.co user=lo_discovery_preview_writer"
        pooler = "host=aws-1-ap-southeast-1.pooler.supabase.com user=lo_discovery_preview_writer.xofbxjbrzpsocnjdsmmk"
        for connection in (direct, pooler):
            with self.subTest(connection=connection):
                params = staging_connection_parameters(f"{connection} dbname=postgres sslmode=verify-full")
                self.assertEqual(params["sslmode"], "verify-full")

    def test_refuses_production_shadow_hosts_admin_and_libpq_overrides(self) -> None:
        pooler = "host=aws-1-ap-southeast-1.pooler.supabase.com"
        role = "lo_discovery_preview_writer.xofbxjbrzpsocnjdsmmk"
        staging = f"{pooler} user={role} dbname=postgres"
        denied = (
            f"{pooler} user=lo_discovery_preview_writer.zwbmusysibpkssnyqrws dbname=postgres sslmode=verify-full",
            f"{pooler} user=lo_discovery_preview_writer.ohrlderlzycrpoesdywr dbname=postgres sslmode=verify-full",
            f"{pooler} user=postgres.xofbxjbrzpsocnjdsmmk dbname=postgres sslmode=verify-full",
            f"host=maliciouspooler.supabase.com user={role} dbname=postgres sslmode=verify-full",
            f"{staging} sslmode=require",
            f"{staging} sslmode=verify-full hostaddr=127.0.0.1",
            f"{staging} sslmode=verify-full options='-c role=postgres'",
            f"{staging} sslmode=verify-full service=other",
        )
        for dsn in denied:
            with self.subTest(dsn=dsn), self.assertRaisesRegex(ValueError, "Lo_DB_DEV"):
                staging_connection_parameters(dsn)

    def test_inspection_holds_withdrawn_preview_and_identifies_missing_photo(self) -> None:
        db = Mock()
        digest = "a" * 64
        theme = Edition("theme", "green-walks", "hanoi", [])
        plan = Edition("plan", "walk-to-the-park", "hanoi", [])
        previous_slug = "weekly-hanoi-green-walks-aaaaaaaaaaaa"
        db.execute.return_value.fetchall.return_value = [(previous_slug, digest, False)]
        with (
            patch("trending.live_discovery_preview.check_theme_catalog"),
            patch("trending.live_discovery_preview.active_city_id", return_value="hanoi-id"),
            patch(
                "trending.live_discovery_preview.resolve_edition_places",
                side_effect=[[("place", "Park", 21.0, 106.0)], ValueError("Missing current branch photo.")],
            ),
        ):
            report = inspect_preview(db, editions=[theme, plan], digest=digest)
        self.assertEqual(report["status"], "staging_read_checks_blocked")
        self.assertEqual(report["conflicting_slugs"], [previous_slug])
        self.assertEqual(report["editions"], [
            {"city": "hanoi", "kind": "theme", "key": "green-walks", "matching_branches": 1},
            {"city": "hanoi", "kind": "plan", "key": "walk-to-the-park", "hold": "Missing current branch photo."},
        ])
