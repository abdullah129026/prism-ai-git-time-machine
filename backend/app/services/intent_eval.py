"""Mechanical scoring for the intent evaluation harness (PRISM v2 item 4).

The fixed eval set lives in backend/eval/intent/fixtures.json: real
commits with human-checked labels. Each label field carries the
substrings any correct answer must name; scoring is a case-insensitive
substring check, never a second LLM judging the first. Confidence is
recorded in the report, never scored: it is the model's own estimate.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from app.services.intent import MAX_PROMPT_DIFF_CHARS, CommitIntent

#: Version of the eval set format. Bump when the fixture schema changes;
#: the loader refuses a set it does not understand.
EVAL_SET_VERSION = 1

FIXTURES_PATH = (
    Path(__file__).resolve().parents[2] / "eval" / "intent" / "fixtures.json"
)

FIELDS = ("why", "bug_fixed", "risk")


@dataclass
class FieldScore:
    passed: bool
    missing: list[str] = field(default_factory=list)
    note: str = ""


@dataclass
class CaseScore:
    short_sha: str
    fields: dict[str, FieldScore]
    confidence: float

    @property
    def passed(self) -> bool:
        return all(s.passed for s in self.fields.values())


def load_eval_set(path: Path = FIXTURES_PATH) -> dict:
    """Load and validate the fixed eval set."""
    data = json.loads(path.read_text())
    if data.get("version") != EVAL_SET_VERSION:
        raise ValueError(
            f"eval set version {data.get('version')} != {EVAL_SET_VERSION}")
    cases = data["cases"]
    for case in cases:
        if len(case["diff"]) > MAX_PROMPT_DIFF_CHARS:
            raise ValueError(
                f"{case['short_sha']} diff exceeds the prompt cap")
        for name in FIELDS:
            if name not in case["labels"]:
                raise ValueError(f"{case['short_sha']} missing label {name}")
    return data


def _check_text(text: str, keywords: list[str]) -> FieldScore:
    lowered = text.lower()
    missing = [kw for kw in keywords if kw.lower() not in lowered]
    return FieldScore(passed=not missing, missing=missing)


def _score_bug(intent_bug: str | None, label: dict | None) -> FieldScore:
    if label is None:
        if intent_bug is None:
            return FieldScore(passed=True)
        return FieldScore(passed=False,
                          note="expected no bug, got one")
    if intent_bug is None:
        return FieldScore(passed=False, note="expected a bug, got none")
    return _check_text(intent_bug, label["keywords"])


def score_intent(intent: CommitIntent, labels: dict) -> CaseScore:
    """Score one generated intent against the case's human-checked labels."""
    fields = {
        "why": _check_text(intent.why, labels["why"]["keywords"]),
        "bug_fixed": _score_bug(intent.bug_fixed, labels["bug_fixed"]),
        "risk": _check_text(intent.risk, labels["risk"]["keywords"]),
    }
    return CaseScore(short_sha=intent.sha, fields=fields,
                     confidence=intent.confidence)


def summarize(scores: list[CaseScore]) -> dict:
    """Per-field and overall pass counts over a scored set."""
    total = len(scores)
    per_field = {
        name: sum(1 for s in scores if s.fields[name].passed)
        for name in FIELDS
    }
    return {
        "total": total,
        "passed": sum(1 for s in scores if s.passed),
        "per_field": per_field,
    }


def format_report(scores: list[CaseScore], provider: str,
                  model: str) -> str:
    """The per-provider score report the runner prints."""
    summary = summarize(scores)
    lines = [
        (f"Intent eval set v{EVAL_SET_VERSION} "
         f"({summary['total']} cases) — provider {provider} ({model})"),
    ]
    for score in scores:
        parts = []
        for name in FIELDS:
            result = score.fields[name]
            if result.passed:
                parts.append(f"{name} ok")
            elif result.missing:
                parts.append(f"{name} MISSING {result.missing}")
            else:
                parts.append(f"{name} FAIL ({result.note})")
        verdict = "PASS" if score.passed else "FAIL"
        lines.append(f"{verdict} {score.short_sha} "
                     f"(confidence {score.confidence:.2f}): "
                     + ", ".join(parts))
    per_field = " ".join(
        f"{name} {count}/{summary['total']}"
        for name, count in summary["per_field"].items())
    lines.append(f"per-field: {per_field} — "
                 f"overall {summary['passed']}/{summary['total']}")
    return "\n".join(lines)
