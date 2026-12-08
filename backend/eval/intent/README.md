# Intent evaluation harness (PRISM v2 item 4)

A fixed, versioned set of real commits from this repo, each with
human-checked labels for the `why`, `bug_fixed`, and `risk` fields.
The set and its labels live in `fixtures.json` (version 1, 8 cases).

## How scoring works

Mechanical, never a second model judging the first: each label field
carries the substrings any correct answer must name (e.g. the `200`
in "cap at 200 KB"), and the scorer checks them case-insensitively.
`bug_fixed` is special: when the label is null the generated intent
must also say no bug, and when the label names a bug the generated
intent must name one too. Confidence is reported, never scored.

## Running it

From `backend/`, with a provider key in env:

```
python run_intent_eval.py
```

It prints one PASS/FAIL line per case plus per-field and overall
counts, and exits 1 when any case fails. A live run costs one LLM
call per case (8 calls).

## Changing the set

Labels are human decisions: read the commit's message and diff first,
then edit `fixtures.json` directly. Every label text must contain its
own keywords; `test_intent_eval.py` enforces that for the whole set.
Bump `version` in the JSON and `EVAL_SET_VERSION` in
`app/services/intent_eval.py` together when the schema changes.
