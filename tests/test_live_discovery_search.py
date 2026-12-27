"""Check optional web research uses the shared rollout accounting."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from unittest.mock import Mock, patch

from trending.live_discovery_search import EvidenceSearch, search, tiktok_search


class LiveDiscoverySearchTests(unittest.TestCase):
    def test_keeps_only_cited_public_links_and_reconciled_usage(self) -> None:
        response = {
            "status": "completed",
            "output": [
                {
                    "type": "web_search_call",
                    "action": {"sources": [{"url": "https://consulted.example/post"}]},
                },
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": "Check the published hours.",
                            "annotations": [
                                {"type": "url_citation", "url": "https://venue.example/visit"},
                                {"type": "url_citation", "url": "https://venue.example/visit"},
                                {"type": "url_citation", "url": "https://localhost/private"},
                                {"type": "url_citation", "url": "http://insecure.example/visit"},
                            ],
                        },
                    ],
                },
            ],
        }
        usage = {"total_tokens": 148}
        ledger = Mock()
        ledger.get.return_value = {
            "usage": usage,
            "reserved_usd_micros": 25_000,
            "actual_usd_micros": 9_000,
        }
        request = EvidenceSearch("hanoi", "plans", "Find current museum hours.")
        with patch("trending.live_discovery_search.OpenAI") as provider:
            provider.return_value.call.return_value = response
            receipt = search(request, ledger=ledger, as_of="2026-12-26")

        provider.assert_called_once_with(ledger)
        provider.return_value.call.assert_called_once_with(
            "web_search", request.payload(as_of="2026-12-26")
        )
        ledger.get.assert_called_once_with(ledger.key.return_value)
        self.assertEqual(receipt["sources"], ["https://venue.example/visit"])
        self.assertEqual(receipt["status"], "unverified_leads")
        self.assertEqual(receipt["usage"], usage)
        self.assertEqual(receipt["estimated_actual_usd_micros"], 9_000)

    def test_incomplete_response_preserves_the_billing_receipt(self) -> None:
        response = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}
        ledger = Mock()
        ledger.get.return_value = {
            "usage": {"total_tokens": 1_300},
            "reserved_usd_micros": 25_000,
            "actual_usd_micros": 10_000,
        }
        request = EvidenceSearch("danang", "plans", "Find daytime creative venues.")
        with patch("trending.live_discovery_search.OpenAI") as provider:
            provider.return_value.call.return_value = response
            receipt = search(request, ledger=ledger, as_of="2026-12-26")

        self.assertEqual(receipt["status"], "provider_response_incomplete")
        self.assertEqual(receipt["incomplete_details"], {"reason": "max_output_tokens"})
        self.assertEqual(receipt["estimated_actual_usd_micros"], 10_000)
        self.assertEqual(receipt["sources"], [])

    def test_tiktok_receipt_contains_original_leads_without_media(self) -> None:
        ledger = Mock()
        now = datetime(2026, 12, 27, tzinfo=UTC)
        request = EvidenceSearch("danang", "top10", "exact venue and branch")
        source = "https://www.tiktok.com/@example/video/1000000000000000000"
        with patch("trending.live_discovery_search.ApifyTikTok") as provider:
            provider.return_value.discover.return_value = [{
                "url": source, "description": "A caption", "thumbnail": "https://example.com/cover.jpg",
            }]
            receipt = tiktok_search(request, ledger=ledger, limit=6, now=now)
        provider.assert_called_once_with(ledger)
        provider.return_value.discover.assert_called_once_with(request.query, "danang", now, targeted_results=6)
        self.assertEqual(receipt["status"], "unverified_leads")
        self.assertEqual(receipt["sources"], [{
            "url": source, "description": "A caption", "date_posted": None, "is_ad": None,
            "is_sponsored": None, "_source_verified_at": None,
        }])


if __name__ == "__main__":
    unittest.main()
