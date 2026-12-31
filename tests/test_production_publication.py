"""Production connection and workflow checks with no external requests."""

import os
import subprocess
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import Mock, patch

from trending.__main__ import run
from trending.production import PRODUCTION_PROJECT, validate_production_url
from trending.store import DatabaseTargetError, Store, database_target

ROOT = Path(__file__).resolve().parents[1]
PIN = "a" * 64
PRODUCTION_URL = (
    f"postgresql://collector.{PRODUCTION_PROJECT}:example@"
    "aws-1-ap-southeast-1.pooler.supabase.com:5432/postgres?sslmode=verify-full"
)


def remote_connection(*, sslmode: str = "verify-full") -> Mock:
    connection = Mock()
    connection.info.host = "pool.example"
    connection.info.hostaddr = "203.0.113.2"
    connection.info.port = 5432
    connection.info.dbname = "postgres"
    connection.info.user = "collector"
    connection.info.get_parameters.return_value = {"sslmode": sslmode}
    return connection


class ProductionTarget(unittest.TestCase):
    def test_production_accepts_only_restricted_project_connection(self) -> None:
        validate_production_url(PRODUCTION_URL, PIN)
        validate_production_url(
            f"postgresql://collector:example@db.{PRODUCTION_PROJECT}.supabase.co/postgres?sslmode=verify-full",
            PIN,
        )
        for url, pin in (
            (PRODUCTION_URL, None),
            (PRODUCTION_URL.replace(PRODUCTION_PROJECT, "otherproject"), PIN),
            (PRODUCTION_URL.replace("collector.", "postgres."), PIN),
            (PRODUCTION_URL.replace("verify-full", "require"), PIN),
            (PRODUCTION_URL.replace("/postgres?", "/unexpected?"), PIN),
            (PRODUCTION_URL + "&hostaddr=203.0.113.1", PIN),
        ):
            with self.subTest(url=url, pin=pin), self.assertRaises(DatabaseTargetError):
                validate_production_url(url, pin)

    def test_remote_writer_never_executes_before_pin_and_tls(self) -> None:
        for tls, pin_valid in (("verify-full", False), ("require", True)):
            db = remote_connection(sslmode=tls)
            pin = database_target(db) if pin_valid else None
            with (
                patch("trending.store.psycopg.connect", return_value=db),
                self.assertRaises(DatabaseTargetError),
            ):
                Store(PRODUCTION_URL, expected_target=pin)
            db.execute.assert_not_called()
            db.close.assert_called_once()

    def test_generic_writer_cannot_use_production_even_with_a_valid_pin(self) -> None:
        db = remote_connection()
        db.info.host = f"db.{PRODUCTION_PROJECT}.supabase.co"
        with (
            patch("trending.store.psycopg.connect", return_value=db),
            self.assertRaisesRegex(
                DatabaseTargetError, "production_target_requires_explicit_mode"
            ),
        ):
            Store(PRODUCTION_URL, expected_target=database_target(db))
        db.execute.assert_not_called()

    def test_explicit_mode_accepts_only_production_endpoint(self) -> None:
        db = remote_connection()
        with (
            patch("trending.store.psycopg.connect", return_value=db),
            self.assertRaisesRegex(
                DatabaseTargetError, "production_target_requires_explicit_mode"
            ),
        ):
            Store(PRODUCTION_URL, expected_target=database_target(db), production=True)
        db.execute.assert_not_called()
        db.info.host = f"db.{PRODUCTION_PROJECT}.supabase.co"
        with patch("trending.store.psycopg.connect", return_value=db):
            store = Store(
                PRODUCTION_URL, expected_target=database_target(db), production=True
            )
            store.close()
        db.execute.assert_called_once()

    def test_localhost_name_does_not_bypass_remote_hostaddr(self) -> None:
        db = remote_connection()
        db.info.host = "localhost"
        with (
            patch("trending.store.psycopg.connect", return_value=db),
            self.assertRaises(DatabaseTargetError),
        ):
            Store(PRODUCTION_URL)
        db.execute.assert_not_called()

    def test_pilot_rejects_actual_remote_connection_even_with_a_pin(self) -> None:
        db = remote_connection()
        db.info.host = "localhost"
        store = Mock(db=db)
        args = Namespace(
            sources="ticketbox",
            city="hanoi",
            write_db=True,
            pilot=True,
            providers=False,
            browser=False,
            supplemental=False,
            limit=1,
            out=None,
        )
        with (
            patch.dict(
                os.environ,
                {
                    "DATABASE_URL": "postgresql://localhost/postgres",
                    "LO_DISCOVERY_DATABASE_TARGET": PIN,
                },
                clear=True,
            ),
            patch("trending.__main__.Store", return_value=store),
            self.assertRaisesRegex(
                DatabaseTargetError, "pilot_requires_local_database"
            ),
        ):
            run(args)
        store.close.assert_called_once()
        store.sync_image_permissions.assert_not_called()

    def test_production_script_blocks_disabled_writes_and_inspects_without_collection(
        self,
    ) -> None:
        script = (ROOT / "scripts/publish_production.sh").read_text(encoding="utf-8")
        recorder = 'python() { echo "$*"; }\n'
        base_env = {
            "PATH": os.environ["PATH"],
            "DATABASE_ROOT_CA": "fixture",
            "GITHUB_REF": "refs/heads/main",
            "CITY": "hanoi",
        }
        for mode, enabled, expected in (
            ("full", "false", 1),
            ("inspect", "false", 0),
            ("full", "true", 0),
            ("refresh", "true", 0),
        ):
            with self.subTest(mode=mode, enabled=enabled):
                result = subprocess.run(
                    ["bash", "-s"],
                    cwd=ROOT,
                    env={**base_env, "MODE": mode, "PUBLISH_ENABLED": enabled},
                    input=recorder + script,
                    text=True,
                    capture_output=True,
                    check=False,
                    timeout=10,
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertEqual("--write-db" in result.stdout, enabled == "true")
                if expected == 0:
                    self.assertIn("-m trending.production\n", result.stdout)
                    self.assertIn("--require-target-match", result.stdout)

    def test_production_writer_blocks_non_main_before_database_access(self) -> None:
        for ref in ("refs/heads/feature", "refs/tags/main", "", "refs/pull/42/merge"):
            for mode in ("full", "refresh"):
                with self.subTest(ref=ref, mode=mode):
                    result = subprocess.run(
                        ["bash", "scripts/publish_production.sh"],
                        cwd=ROOT,
                        env={"PATH": os.environ["PATH"], "GITHUB_REF": ref,
                             "MODE": mode, "PUBLISH_ENABLED": "true"},
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("requires the main branch", result.stderr)

    def test_legacy_workflow_has_no_database_credentials(self) -> None:
        legacy = (ROOT / ".github/workflows/scrape-events.yml").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("secrets.DATABASE_URL", legacy)
        self.assertNotIn("--write-db", legacy)
