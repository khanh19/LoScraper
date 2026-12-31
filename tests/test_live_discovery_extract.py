"""Require source quotes for venue and itinerary leads."""

import unittest
from unittest.mock import Mock

from trending.live_discovery_extract import SourceEvidence, extract


class LiveDiscoveryExtractionTests(unittest.TestCase):
    def test_keeps_only_venue_names_supported_by_verbatim_source(self) -> None:
        source = SourceEvidence("https://example.org/outing", "hanoi", "2026-12-26", "Start at Công viên Thống Nhất.")
        client = Mock()
        client.structured.return_value = {"leads": [
            {"name": "Công viên Thống Nhất", "supporting_quote": "Start at Công viên Thống Nhất."},
            {"name": "Công viên Yên Sở", "supporting_quote": "Start at Công viên Thống Nhất."},
            {"name": "Công viên Thống Nhất", "supporting_quote": "Stop at Công viên Thống Nhất."},
        ]}
        rows = extract(source, client)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_url"], source.url)
        self.assertEqual(rows[0]["city_hint"], "hanoi")
