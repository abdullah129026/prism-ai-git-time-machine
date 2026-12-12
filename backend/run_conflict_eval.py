"""Validate conflict prediction against real merge outcomes (v2 item 5).

Usage (from backend/): python run_conflict_eval.py
Prints per-case predicted vs actual and the matched / false alarm /
missed / clean counts. Exits 1 when the counts differ from the pin in
eval/conflict/fixtures.json, so a predictor regression fails loudly.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services.conflict_eval import format_report, run_eval


def main() -> int:
    report = run_eval()
    print(format_report(report))
    return 0 if report["matches_expected"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
