"""Check that the Discover preview endpoint guard confines writes to Lo_DB_DEV."""

import unittest
from unittest.mock import Mock, patch

from trending.live_discovery_preview import (
    inspect_preview,
    missing_preview_write_grants,
    staging_connection_parameters,
    unsafe_preview_permissions,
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
        theme = Edition("theme", "restaurants-1", "hanoi", [])
        plan = Edition("plan", "walk-to-the-park", "hanoi", [])
        previous_slug = "weekly-hanoi-restaurants-1-aaaaaaaaaaaa"
        db.execute.return_value.fetchall.return_value = [(previous_slug, digest, False)]
        with (
            patch("trending.live_discovery_preview.unsafe_preview_permissions", return_value=[]),
            patch("trending.live_discovery_preview.check_theme_catalog"),
            patch("trending.live_discovery_preview.active_city_id", return_value="hanoi-id"),
            patch(
                "trending.live_discovery_preview.missing_preview_write_grants",
                return_value=[],
            ),
            patch(
                "trending.live_discovery_preview.resolve_edition_places",
                side_effect=[[("place", "Restaurant", 21.0, 106.0)], ValueError("Missing current branch photo.")],
            ),
        ):
            report = inspect_preview(db, editions=[theme, plan], digest=digest)
        self.assertEqual(report["status"], "staging_read_checks_blocked")
        self.assertEqual(report["conflicting_slugs"], [previous_slug])
        self.assertEqual(report["missing_write_grants"], [])
        self.assertEqual(report["editions"], [
            {"city": "hanoi", "kind": "theme", "key": "restaurants-1", "matching_branches": 1},
            {"city": "hanoi", "kind": "plan", "key": "walk-to-the-park", "hold": "Missing current branch photo."},
        ])

    def test_complete_sources_are_held_when_writer_lacks_withdraw_permission(
        self,
    ) -> None:
        db = Mock()
        db.execute.return_value.fetchall.return_value = []
        digest = "a" * 64
        hold = "UPDATE on public.place_lists (is_active)"
        with (
            patch("trending.live_discovery_preview.unsafe_preview_permissions", return_value=[]),
            patch("trending.live_discovery_preview.missing_preview_write_grants", return_value=[hold]),
        ):
            report = inspect_preview(db, editions=[], digest=digest)
        self.assertEqual(report["status"], "staging_read_checks_blocked")
        self.assertEqual(report["missing_write_grants"], [hold])

    def test_permission_report_names_the_exact_missing_columns(self) -> None:
        db = Mock()
        db.execute.return_value.fetchall.side_effect = [
            [],
            [("is_active",)],
            [],
            [("gen_z_review_until",), ("gen_z_source_hash",)],
        ]
        self.assertEqual(
            missing_preview_write_grants(db),
            [
                "UPDATE on public.place_lists (is_active)",
                "INSERT on public.discovery_editorial_lists (gen_z_review_until, gen_z_source_hash)",
            ],
        )

    def test_permission_audit_reports_excess_rights_and_inactive_rls(self) -> None:
        db = Mock()
        db.execute.return_value.fetchall.side_effect = [
            [("public.places", False, False), ("public.place_lists", True, True)],
            [
                ("public.place_lists", "UPDATE", "is_active"),
                ("public.place_lists", "UPDATE", "title"),
                ("public.places", "INSERT", "name"),
            ],
        ]
        self.assertEqual(unsafe_preview_permissions(db), [
            "Inactive row security on public.places",
            "Unexpected DELETE, TRUNCATE or TRIGGER on public.place_lists",
            "Unexpected UPDATE on public.place_lists (title)",
            "Unexpected INSERT on public.places (name)",
        ])

    def test_preflight_holds_when_preview_writer_can_modify_shared_places(self) -> None:
        db = Mock()
        db.execute.return_value.fetchall.return_value = []
        with (
            patch("trending.live_discovery_preview.missing_preview_write_grants", return_value=[]),
            patch(
                "trending.live_discovery_preview.unsafe_preview_permissions",
                return_value=["Unexpected UPDATE on public.places (name)"],
            ),
        ):
            report = inspect_preview(db, editions=[], digest="a" * 64)
        self.assertEqual(report["status"], "staging_read_checks_blocked")
        self.assertEqual(report["unsafe_permissions"], ["Unexpected UPDATE on public.places (name)"])
