"""Conflict validation harness tests (v2 item 5).

Ground truth is a real git merge per fixture pair. All eight cases
match as of 2026-12-14: delete vs edit and the identical change were
fixed on 2026-12-13, then same-function-far-apart (symbol overlap
discounted when changed lines are far apart) and same-line text
(a shared changed line with differing content is strong evidence)
on 2026-12-14. Any regression changes the counts and fails here
until fixtures.json is re-pinned deliberately.
"""

from app.services.conflict_eval import format_report, load_fixtures, run_eval


def test_fixture_counts_match_the_pin():
    report = run_eval()
    assert report["matches_expected"], format_report(report)
    assert report["counts"] == {
        "true_positives": 4,
        "false_positives": 0,
        "false_negatives": 0,
        "true_negatives": 4,
    }


def test_every_case_reports_predicted_vs_actual():
    report = run_eval()
    names = [c["name"] for c in report["cases"]]
    assert names == [c["name"] for c in load_fixtures()["cases"]]
    by_name = {c["name"]: c for c in report["cases"]}
    assert by_name["same_line_same_function"]["outcome"] == "true_positives"
    assert by_name["same_function_far_apart"]["outcome"] == "true_negatives"
    assert by_name["same_line_text"]["outcome"] == "true_positives"
    assert by_name["delete_vs_edit"]["outcome"] == "true_positives"
    assert by_name["identical_change"]["outcome"] == "true_negatives"
    text = format_report(report)
    assert "matched 4" in text and "missed 0" in text
