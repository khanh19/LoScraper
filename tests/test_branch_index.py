"""Regression tests for the branch vector contract."""

import unittest

from trending.branch_index import DIMENSIONS, validate


class BranchIndexTest(unittest.TestCase):
    """Ensure bad provider payloads cannot become search results."""

    def test_rejects_invalid_vectors(self) -> None:
        """Reject missing, empty, non-finite and zero vectors."""
        for vector in ([], [0] * DIMENSIONS, [float("nan")] * DIMENSIONS):
            with self.assertRaises(ValueError):
                validate({"data": [{"embedding": vector}]})

    def test_accepts_valid_vector(self) -> None:
        """Preserve provider dimensions."""
        self.assertEqual(
            len(validate({"data": [{"embedding": [1] * DIMENSIONS}]})), DIMENSIONS
        )
