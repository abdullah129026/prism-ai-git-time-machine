"""Tests for the intent evaluation harness (PRISM v2 item 4).

The scorer is mechanical keyword matching; the live provider is never
called here. The runner is exercised only through format_report.
"""
import json

import pytest

from app.services.intent import MAX_PROMPT_DIFF_CHARS, CommitIntent
from app.services.intent_eval import (
    EVAL_SET_VERSION,
    format_report,
    load_eval_set,
    score_intent,
    summarize,
)


def _intent(**overrides):
    base = {
        "sha": "abc123",
        "why": "Cap the read at 200 KB.",
        "bug_fixed": "Huge files cost too much memory.",
        "risk": "Large files are truncated.",
        "confidence": 0.9,
    }
    base.update(overrides)
    return CommitIntent(**base)


LABELS = {
    "why": {"text": "Cap at 200 KB.", "keywords": ["200"]},
    "bug_fixed": {"text": "Huge files cost memory.", "keywords": ["memory"]},
    "risk": {"text": "Truncated files.", "keywords": ["truncat"]},
}


def test_perfect_intent_passes_all_fields():
    score = score_intent(_intent(), LABELS)
    assert score.passed
    assert all(f.passed for f in score.fields.values())


def test_wrong_why_fails_only_why():
    score = score_intent(_intent(why="Some unrelated refactor."), LABELS)
    assert not score.passed
    assert not score.fields["why"].passed
    assert score.fields["why"].missing == ["200"]
    assert score.fields["bug_fixed"].passed
    assert score.fields["risk"].passed


def test_keyword_match_is_case_insensitive():
    score = score_intent(_intent(why="cap the read at 200 kb."), LABELS)
    assert score.fields["why"].passed


def test_invented_bug_fails_when_label_is_none():
    labels = dict(LABELS, bug_fixed=None)
    score = score_intent(_intent(), labels)
    assert not score.fields["bug_fixed"].passed
    assert "expected no bug" in score.fields["bug_fixed"].note


def test_no_bug_reported_passes_when_label_is_none():
    labels = dict(LABELS, bug_fixed=None)
    score = score_intent(_intent(bug_fixed=None), labels)
    assert score.fields["bug_fixed"].passed


def test_missing_bug_fails_when_label_names_one():
    score = score_intent(_intent(bug_fixed=None), LABELS)
    assert not score.fields["bug_fixed"].passed
    assert "expected a bug" in score.fields["bug_fixed"].note


def test_eval_set_loads_and_is_self_consistent():
    """The shipped set: versioned, 8 cases, diffs inside the prompt cap,
    and every label text contains its own keywords (so an intent that
    repeats the label passes)."""
    data = load_eval_set()
    assert data["version"] == EVAL_SET_VERSION
    assert len(data["cases"]) == 8
    for case in data["cases"]:
        assert case["sha"] and case["message"] and case["diff"]
        assert len(case["diff"]) <= MAX_PROMPT_DIFF_CHARS
        labels = case["labels"]
        intent = _intent(
            sha=case["short_sha"],
            why=labels["why"]["text"],
            bug_fixed=(None if labels["bug_fixed"] is None
                       else labels["bug_fixed"]["text"]),
            risk=labels["risk"]["text"],
        )
        assert score_intent(intent, labels).passed, case["short_sha"]


def test_eval_set_rejects_wrong_version(tmp_path, monkeypatch):
    import app.services.intent_eval as intent_eval

    bad = tmp_path / "fixtures.json"
    bad.write_text(json.dumps({"version": 99, "cases": []}))
    monkeypatch.setattr(intent_eval, "FIXTURES_PATH", bad)
    with pytest.raises(ValueError, match="version 99"):
        load_eval_set(bad)


def test_eval_set_rejects_oversized_diff(tmp_path):
    case = {
        "short_sha": "big",
        "message": "m",
        "diff": "x" * (MAX_PROMPT_DIFF_CHARS + 1),
        "labels": {
            "why": {"text": "w", "keywords": []},
            "bug_fixed": None,
            "risk": {"text": "r", "keywords": []},
        },
    }
    bad = tmp_path / "fixtures.json"
    bad.write_text(json.dumps({"version": EVAL_SET_VERSION,
                               "cases": [case]}))
    with pytest.raises(ValueError, match="exceeds the prompt cap"):
        load_eval_set(bad)


def test_summarize_counts_per_field_and_overall():
    passing = score_intent(_intent(sha="a"), LABELS)
    failing = score_intent(_intent(sha="b", why="unrelated"), LABELS)
    summary = summarize([passing, failing])
    assert summary == {
        "total": 2,
        "passed": 1,
        "per_field": {"why": 1, "bug_fixed": 2, "risk": 2},
    }


def test_format_report_names_provider_and_counts():
    scores = [
        score_intent(_intent(sha="a"), LABELS),
        score_intent(_intent(sha="b", why="unrelated"), LABELS),
    ]
    report = format_report(scores, "groq", "openai/gpt-oss-120b")
    assert "provider groq (openai/gpt-oss-120b)" in report
    assert "PASS a" in report
    assert "FAIL b" in report
    assert "why MISSING ['200']" in report
    assert "overall 1/2" in report
