#!/usr/bin/env python3
"""Score the configured intent provider against the fixed eval set.

Usage (from backend/): python run_intent_eval.py
Needs a provider key in env (Bedrock, Gemini, or Groq). Prints a
per-provider score report and exits 1 when any case fails, 0 when all
pass, 2 when the provider is not configured or a case errors.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services import intent as intent_module  # noqa: E402
from app.services.intent import IntentUnavailableError  # noqa: E402
from app.services.intent_eval import (  # noqa: E402
    format_report,
    load_eval_set,
    score_intent,
)


def main() -> int:
    if not intent_module.is_configured():
        print("no intent provider configured — set PRISM_BEDROCK_API_KEY, "
              "PRISM_GEMINI_API_KEY, or PRISM_GROQ_API_KEY")
        return 2
    provider, model = intent_module._provider()
    eval_set = load_eval_set()
    scores = []
    for case in eval_set["cases"]:
        try:
            intent = intent_module.generate_intent(
                case["short_sha"], case["message"], case["diff"])
        except IntentUnavailableError as exc:
            print(f"ERROR {case['short_sha']}: {exc}")
            return 2
        scores.append(score_intent(intent, case["labels"]))
    print(format_report(scores, provider, model))
    return 0 if all(s.passed for s in scores) else 1


if __name__ == "__main__":
    raise SystemExit(main())
