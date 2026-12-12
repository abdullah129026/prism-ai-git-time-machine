"""Conflict prediction validation harness (v2 item 5).

Builds each fixture branch pair in a temp repo, asks the predictor,
then actually merges side_b into side_a so the ground truth is git's
own verdict, not a hand label. A case counts as predicted conflict
when probability >= the fixture threshold. The expected counts in
fixtures.json pin the current predictor, false positives and misses
included: a change in any count fails the test until the pin is
updated deliberately, which is what makes this a regression gate
instead of a one-off measurement.
"""

import json
import subprocess
import tempfile
from pathlib import Path

from app.services import conflict

FIXTURES_PATH = (
    Path(__file__).resolve().parents[2] / "eval" / "conflict" / "fixtures.json"
)


def load_fixtures(path: Path = FIXTURES_PATH) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=check, capture_output=True, text=True)


def _write(repo: Path, files: dict) -> None:
    for entry in repo.iterdir():
        if entry.name != ".git":
            entry.unlink()
    for name, content in files.items():
        (repo / name).write_text(content, encoding="utf-8")


def run_case(case: dict, threshold: float) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.email", "eval@example.com")
        _git(repo, "config", "user.name", "Conflict Eval")
        _write(repo, case["base"])
        _git(repo, "add", "-A")
        _git(repo, "commit", "--allow-empty", "-m", "base")
        for branch, key in (("side-a", "side_a"), ("side-b", "side_b")):
            _git(repo, "checkout", "-b", branch, "main")
            _write(repo, case[key])
            _git(repo, "add", "-A")
            _git(repo, "commit", "--allow-empty", "-m", branch)
        prediction = conflict.predict_conflict(repo, "side-a", "side-b")
        _git(repo, "checkout", "side-a")
        _git(repo, "merge", "--no-edit", "side-b", check=False)
        conflicted = _git(
            repo, "diff", "--name-only", "--diff-filter=U").stdout.strip()
    actual = bool(conflicted)
    predicted = prediction.probability >= threshold
    outcome = (
        "true_positives" if predicted and actual else
        "false_positives" if predicted else
        "false_negatives" if actual else
        "true_negatives")
    return {
        "name": case["name"],
        "probability": prediction.probability,
        "predicted_conflict": predicted,
        "actual_conflict": actual,
        "outcome": outcome,
    }


def run_eval(fixtures: dict | None = None) -> dict:
    fixtures = fixtures if fixtures is not None else load_fixtures()
    results = [run_case(case, fixtures["threshold"])
               for case in fixtures["cases"]]
    counts = {key: 0 for key in (
        "true_positives", "false_positives",
        "false_negatives", "true_negatives")}
    for result in results:
        counts[result["outcome"]] += 1
    return {
        "version": fixtures["version"],
        "threshold": fixtures["threshold"],
        "cases": results,
        "counts": counts,
        "expected_counts": fixtures["expected_counts"],
        "matches_expected": counts == fixtures["expected_counts"],
    }


def format_report(report: dict) -> str:
    lines = [(f"Conflict prediction validation (fixtures v{report['version']}, "
              f"threshold {report['threshold']})")]
    for case in report["cases"]:
        lines.append(
            f"{case['name']:26s} p={case['probability']:.3f} "
            f"predicted={'conflict' if case['predicted_conflict'] else 'clean':8s} "
            f"actual={'conflict' if case['actual_conflict'] else 'clean':8s} "
            f"{case['outcome']}")
    c = report["counts"]
    lines.append(
        f"matched {c['true_positives']}, false alarms {c['false_positives']}, "
        f"missed {c['false_negatives']}, clean {c['true_negatives']}")
    if not report["matches_expected"]:
        lines.append(f"counts differ from pinned {report['expected_counts']}")
    return "\n".join(lines)
