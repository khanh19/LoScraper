"""Verify provider fallback selection and its metered execution boundary."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trending.live_discovery_fallback import deferred_queries, run_fallback


class LiveDiscoveryFallbackTests(TestCase):
    """Only quota deferrals and provider failures can enter the fallback."""

    def test_picks_one_eligible_query_per_city(self) -> None:
        rows = [
            {
                "status": "planned",
                "city": "hanoi",
                "theme": "plans-web",
                "query": "planned",
            },
            {
                "status": "complete",
                "city": "hanoi",
                "theme": "plans-web",
                "query": "returned",
            },
            {
                "status": "deferred_quota",
                "city": "hanoi",
                "theme": "plans-social",
                "query": "social",
            },
            {
                "status": "deferred_quota",
                "city": "hanoi",
                "theme": "green-walks",
                "query": "parks",
            },
            {
                "status": "deferred_quota",
                "city": "hcmc",
                "theme": "green-walks",
                "query": "parks",
            },
            {
                "status": "deferred_provider",
                "city": "danang",
                "theme": "plans",
                "query": "web",
            },
        ]
        queries = deferred_queries("\n".join(json.dumps(row) for row in rows))
        self.assertEqual(
            [(q.city, q.section, q.query) for q in queries],
            [
                ("hanoi", "plans", "social"),
                ("hcmc", "top10", "parks"),
                ("danang", "plans", "web"),
            ],
        )

    def test_paid_execution_is_explicit_and_preserves_the_plan_on_failure(self) -> None:
        receipt = '{"status":"deferred_quota","city":"hanoi","theme":"green-walks","query":"parks"}'
        queries = deferred_queries(receipt)
        with (
            TemporaryDirectory() as directory,
            patch(
                "trending.live_discovery_fallback.write_receipt",
                side_effect=ValueError("ledger blocked"),
            ) as write,
        ):
            preview = Path(directory) / "preview"
            run_fallback(preview, requests=queries, execute=False)
            write.assert_not_called()
            output = Path(directory) / "live"
            with self.assertRaisesRegex(ValueError, "ledger blocked"):
                run_fallback(output, requests=queries, execute=True)
            self.assertTrue((output / "plan.json").is_file())
            write.assert_called_once_with(output / "hanoi.json", request=queries[0])
