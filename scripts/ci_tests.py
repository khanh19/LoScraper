"""Run the offline unittest suite and treat unexpected skips as CI failures."""

import argparse
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POSTGRES_TEST_FILES = frozenset({"test_postgres.py", "test_zz_engine_postgres.py"})


def load_suite(*, include_postgres: bool) -> unittest.TestSuite:
    """Keep database-dependent tests opt-in for offline runs."""
    tests_directory = ROOT / "tests"
    suite = unittest.TestSuite()
    for test_file in sorted(tests_directory.glob("test_*.py")):
        if not include_postgres and test_file.name in POSTGRES_TEST_FILES:
            continue
        suite.addTests(
            unittest.defaultTestLoader.discover(
                str(tests_directory), pattern=test_file.name
            )
        )
    return suite


def main() -> int:
    """Require evidence that the selected suites actually ran."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))

    suite = load_suite(include_postgres=bool(args.postgres))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.testsRun == 0 or result.skipped:
        print("CI requires nonempty tests and zero unexpected skips.", file=sys.stderr)
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
