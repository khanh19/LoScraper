"""Exercise the staging writer boundary without a hosted login or paid collection."""

import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from typing import Literal

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/trending.yml"
STAGING_URL = "postgresql://127.0.0.1:1/unused?sslmode=verify-full"
STAGING_PIN = "a" * 64


DISPATCH_ENV = {
    "TEST_PYTHON": sys.executable,
    "PATH": os.environ["PATH"],
    "EVENT_NAME": "workflow_dispatch",
    "INPUT_CITY": "all",
    "INPUT_PILOT": "false",
    "STAGING_DATABASE_URL": STAGING_URL,
    "SCHEDULE_DATABASE_URL": "scheduled",
    "SCHEDULE_DATABASE_TARGET": "b" * 64,
}
RECORDER = """
python() {
    if [[ "$2" == trending.coverage && -z "$LO_DISCOVERY_DATABASE_TARGET" ]]; then
        "$TEST_PYTHON" "$@"
    else
        echo "$DATABASE_URL $LO_DISCOVERY_DATABASE_TARGET $*"
    fi
}
"""


def run_collection_step(*, mode: Literal["full", "refresh"], pin: str) -> list[str]:
    """Keep the shell routing real while intercepting every collection command."""
    workflow = WORKFLOW.read_text(encoding="utf-8")
    step = workflow.split("- name: Collect and validate\n", 1)[1]
    script = dedent(step.split("        run: |\n", 1)[1].split("\n      #", 1)[0])
    with TemporaryDirectory() as folder:
        summary = Path(folder) / "summary"
        env = {
            **DISPATCH_ENV,
            "MODE": mode,
            "GITHUB_STEP_SUMMARY": str(summary),
            "STAGING_DATABASE_TARGET": pin,
        }
        result = subprocess.run(
            ["bash", "-s"],
            cwd=ROOT,
            env=env,
            input=RECORDER + script,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        if result.returncode != (0 if pin else 1):
            raise AssertionError(result.stderr or result.stdout)
        return result.stdout.splitlines()


class StagingWorkflow(unittest.TestCase):
    """Ensure both manual paths preserve the approved collector identity."""

    def test_missing_pin_blocks_refresh_before_collection(self) -> None:
        """An unset variable must never fall back to the scheduled writer."""
        self.assertEqual(
            run_collection_step(mode="refresh", pin=""),
            ["Discovery target check failed (missing_database_target)."],
        )

    def test_full_run_forwards_the_pin_to_both_writers(self) -> None:
        """Rechecking existing events and importing new ones must use the same target."""
        commands = run_collection_step(mode="full", pin=STAGING_PIN)
        writes = [line for line in commands if "--write-db" in line]
        self.assertEqual(len(writes), 2)
        for line in writes:
            self.assertTrue(
                line.startswith(f"{STAGING_URL} {STAGING_PIN} -m trending ")
            )
