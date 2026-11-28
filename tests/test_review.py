import unittest

from trending.review import render, review_rows, run_summary


class DiscoveryReviewTest(unittest.TestCase):
    def test_candidate_results_and_database_attribution(self):
        source = dict(id="1", city_slug="hanoi", source_slug="test", title_vi="Festival",
                      source_url="https://example.com/festival", verified_at=None,
                      evidence_status="active", enabled=True, reason="eligible", section="weekly")
        report = dict(mode="discovery", pilot=True,
                      accepted=[dict(source_slug="example", title="Pilot")],
                      rejected=[dict(source="example", reasons=["confirmed_schedule_conflict"],
                                     sample={"title": "Schedule conflict"}),
                                dict(source="example", reasons=["unverified_city"],
                                     sample={"title": "Unknown city"}),
                                dict(source="example", reasons=["TypeError"], failed=True)])
        rows = review_rows([report], [dict(source, attributed=True), dict(source, attributed=False)])
        self.assertEqual([r[0] for r in rows],
                         ["Published", "Held", "Held", "Rejected", "Held", "Held"])
        self.assertIn("Eligible and attributed in weekly", render(rows, [report]))
        self.assertIn("confirmed_schedule_conflict", render(rows, [report]))

    def test_public_summary_and_html_escaping(self):
        report = dict(sources={"web": {"accepted": 2}},
                      rejected=[dict(source="web", reasons=["<script>"],
                                     sample=dict(title="<img src=x>", source_url="javascript:alert(1)"))])
        summary = run_summary([report])
        page = render(review_rows([report], []), [report])
        self.assertIn("| collection | web | 2 |", summary)
        self.assertNotIn("javascript:", summary + page)
        self.assertNotIn("<img src=x>", page)
        self.assertIn("&lt;img src=x&gt;", page)
