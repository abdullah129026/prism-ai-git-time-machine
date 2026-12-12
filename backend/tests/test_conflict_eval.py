"""Conflict validation harness tests (v2 item 5).

Ground truth is a real git merge per fixture pair. The pinned counts
include the predictor's current false positives (same function far
apart, identical change) and misses (delete vs edit, same line in a
text file): improving or regressing either changes the counts and
fails here until fixtures.json is re-pinned deliberately.
"""

from app.services.conflict_eval import format_report, load_fixtures, run_eval


def test_fixture_counts_match_the_pin():
    report = run_eval()
    assert report["matches_expected"], format_report(report)
    assert report["counts"] == {
        "true_positives": 2,
        "false_positives": 2,
        "false_negatives": 2,
        "true_negatives": 2,
    }


def test_every_case_reports_predicted_vs_actual():
    report = run_eval()
    names = [c["name"] for c in report["cases"]]
    assert names == [c["name"] for c in load_fixtures()["cases"]]
    by_name = {c["name"]: c for c in report["cases"]}
    assert by_name["same_line_same_function"]["outcome"] == "true_positives"
    assert by_name["delete_vs_edit"]["outcome"] == "false_negatives"
    assert by_name["identical_change"]["outcome"] == "false_positives"
    text = format_report(report)
    assert "matched 2" in text and "missed 2" in text
