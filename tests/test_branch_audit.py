"""Exercise offline branch review without provider or database credentials."""

import unittest
from uuid import UUID

from trending.branch_audit import Case, Listing, issue


class BranchAuditTest(unittest.TestCase):
    """A known ID alone does not establish a correct, available branch."""

    def test_eligibility(self) -> None:
        """Distinguish address drift, city errors and closures from missing branches."""
        case = Case("hanoi", UUID(int=1), "Street 1")
        self.assertIsNone(issue(case, Listing("hanoi", case.address, True)))
        self.assertEqual(issue(case, None), "missing")
        self.assertEqual(issue(case, Listing("hcmc", case.address, True)), "wrong city")
        self.assertEqual(issue(case, Listing("hanoi", None, True)), "address changed")
        self.assertEqual(
            issue(case, Listing("hanoi", case.address, False)), "inactive or closed"
        )
