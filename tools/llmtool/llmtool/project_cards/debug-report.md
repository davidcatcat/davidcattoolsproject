# Debug report format

A diagnosis report is advisory only. It grants no write permission, is not a formal review, and changes no repair count.

## Required sections

Use these exact Markdown `## ` section headings in order:

- `## Identity and source` — Task and debug run IDs, examined 40-hex commit SHA, worker/route identity, failed-repair count, permitted source scope, and report date.
- `## Symptom and reproduction` — Error codes or identifiers, exact reproducer/test and expected vs. actual behavior, confirmed evidence references, and what prior attempts changed and why they failed. Exclude secrets and restricted logs.
- `## Root Cause` — The broken invariant, data/control flow, function call, or boundary condition causing the failure at the examined SHA. Mark `CONFIRMED`, `HYPOTHESIS`, or `UNKNOWN` and explain why; never present inference as proven fact.
- `## Exactly what to modify` — Every repository-relative file path, function/class/config key, and line range or section needed for a fix, with current behavior, exact change, and expected result (including related callers and tests). If unconfirmed, list conditional candidate locations and the smallest safe probe instead of a fabricated patch.
- `## Verification` — Regression test files and test names, verification commands or safe probes with expected results, affected platforms, and required review or CI gates.
- `## Risks and handoff` — Security, compatibility, or performance risks, rollback/containment notes, bounded implementation scope, and single-writer handoff notes.
- `## Outcome/cost` — Must start on its first line with exactly one outcome word: `RCA_CONFIRMED`, `RCA_UNCONFIRMED`, or `BLOCKED` (optionally bolded or followed by `:` / `-` and a short reason, with no other outcome word on that line or another status line). Include usage/cost if known or `UNKNOWN`, remaining uncertainties, and the next action.

## Example skeleton

```markdown
## Identity and source
Task: <id> | Debug run: <id> | Examined SHA: <40-hex> | Date: <YYYY-MM-DD>

## Symptom and reproduction
Error: <code or symptom> | Reproducer: <test or record>

## Root Cause
CONFIRMED | HYPOTHESIS | UNKNOWN
- Mechanism: <source-level explanation at examined SHA>
- Evidence: <path:line or record reference>

## Exactly what to modify
1. `<repo/path/file.py>` :: `<symbol>`, lines `<n-m>` — Before: <...>; Change: <...>; After: <...>
2. `<repo/path/test_file.py>` :: `<test_name>` — <regression coverage>

## Verification
Tests: <test file/name> | Expected: <result> | Gates: <required review/CI>

## Risks and handoff
Risks: <bounded impact> | Scope: <exact write paths>

## Outcome/cost
RCA_CONFIRMED
Usage: UNKNOWN | Next action: assign repair to authorized developer with all listed write paths.
```
