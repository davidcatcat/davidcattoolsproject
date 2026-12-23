# Formal verdict format

The work order gives the review version, the binding identifiers (`task`, `run`, `contract`, `head`), and any extra required line (such as a same-family review label). If this format and the work order differ, the work order wins.

All review text must be non-empty and at most 65536 bytes in UTF-8. Every hex identifier uses lowercase hex digits (`0-9a-f`).

## Header lines (exact, in order)

1. **Marker line** (first non-empty line, no extra spaces):
   - Formal review:
     `<!-- activity: type=review_verdict actor=<Actor> target=PM status=<MarkerStatus> -->`
   - Security review:
     `<!-- activity: type=security_review_verdict actor=<Actor> target=PM status=<MarkerStatus> -->`
   - `<Actor>` is `Claude` for `claude-reviewer`, `Codex` for `codex-reviewer`, or `AGY` for `agy-reviewer`.
   - `<MarkerStatus>` is `PASS` for `PASS`. For non-PASS, `codex-reviewer` and `agy-reviewer` use `FIX`; `claude-reviewer` uses `FIX` or `FAIL`.

2. **Verdict line** (second non-empty line):
   `Verdict: <Status> | Version: v<N> | HEAD: <40-hex>`
   - `<Status>` is `PASS`, `FIX`, `FAIL`, or `BLOCKED` (`codex-reviewer` and `agy-reviewer` display `PASS` for `PASS` and `FAIL` for any non-PASS).
   - `N` is an integer `1`..`9999` (`1`..`90` for formal reviews, `91`..`9999` for security reviews).
   - `<40-hex>` is the reviewed commit SHA.

3. **Line of acceptance** (required on `PASS`, exact whole line):
   - Formal review: `FORMAL SECURITY/FUNCTIONAL/QA ACCEPT`
   - Security review: `SECURITY ACCEPT`

4. **Binding line** (exact whole line, nothing after `<40-hex>`):
   - Formal review:
     `LLMTOOL-REVIEW-BINDING v1 task=<32-hex> run=<32-hex> contract=<64-hex> head=<40-hex>`
   - Security review:
     `LLMTOOL-SECURITY-REVIEW-BINDING v1 task=<32-hex> run=<32-hex> contract=<64-hex> head=<40-hex>`

5. **Same-family label** (only when the work order states same-family review is allowed):
   `LLMTOOL-SAME-FAMILY-REVIEW v1 author=<family> reviewer=<family>`
   - Must appear at most once, on line 5 of a `PASS` verdict (after marker, `Verdict:`, acceptance line, binding line) or line 4 of a non-`PASS` verdict (after marker, `Verdict:`, binding line).
   - `<family>` is a lowercase family name (`[a-z][a-z0-9-]{0,31}`).

## Findings

Each finding sits on its own line:
`Finding: F<n> [<severity>] <file:line> <text>`

- Number findings `F1`, `F2`, ... in order (`1`..`999`, no duplicates).
- `<severity>` is one of `Blocker`, `High`, `Medium`, `Low`, or `Advisory`.
- `Low` and `Advisory` are non-blocking; `Blocker`, `High`, and `Medium` are blocking. Any `Finding` line without a valid ID or with a duplicate ID makes every finding blocking.

## JSON reply for `codex-reviewer` and `agy-reviewer`

For `codex-reviewer` and `agy-reviewer`, the final reply must be **exactly one JSON object** with no text before or after it:

- Exact keys: `task_id`, `run_id`, `head`, `verdict`, `review` (an extra `contract_digest` key is ignored).
- `task_id` (`<32-hex>`), `run_id` (`<32-hex>`), and `head` (`<40-hex>`) must equal the dispatched values.
- `verdict` is `"PASS"`, `"FIX"`, `"FAIL"`, or `"BLOCKED"`.
- `review` is the complete formatted verdict text above.

## Examples (placeholder IDs)

### `claude-reviewer` PASS

```text
<!-- activity: type=review_verdict actor=Claude target=PM status=PASS -->
Verdict: PASS | Version: v1 | HEAD: <40-hex>
FORMAL SECURITY/FUNCTIONAL/QA ACCEPT
LLMTOOL-REVIEW-BINDING v1 task=<32-hex> run=<32-hex> contract=<64-hex> head=<40-hex>

Acceptance: A1 met (evidence).
Not covered: security, QA, runtime, bug-hunt.
```

### `claude-reviewer` FAIL

```text
<!-- activity: type=review_verdict actor=Claude target=PM status=FIX -->
Verdict: FAIL | Version: v1 | HEAD: <40-hex>
LLMTOOL-REVIEW-BINDING v1 task=<32-hex> run=<32-hex> contract=<64-hex> head=<40-hex>

Acceptance: A1 not met (main case fails).
Finding: F1 [High] src/app.py:12 Null input raises unhandled error.
Not covered: security, QA, runtime, bug-hunt.
```

### `codex-reviewer` PASS

```json
{"task_id":"<32-hex>","run_id":"<32-hex>","head":"<40-hex>","verdict":"PASS","review":"<!-- activity: type=review_verdict actor=Codex target=PM status=PASS -->\nVerdict: PASS | Version: v1 | HEAD: <40-hex>\nFORMAL SECURITY/FUNCTIONAL/QA ACCEPT\nLLMTOOL-REVIEW-BINDING v1 task=<32-hex> run=<32-hex> contract=<64-hex> head=<40-hex>\n\nAcceptance: A1 met (evidence).\nNot covered: security, QA, runtime, bug-hunt."}
```

### `codex-reviewer` FAIL

```json
{"task_id":"<32-hex>","run_id":"<32-hex>","head":"<40-hex>","verdict":"FIX","review":"<!-- activity: type=review_verdict actor=Codex target=PM status=FIX -->\nVerdict: FAIL | Version: v1 | HEAD: <40-hex>\nLLMTOOL-REVIEW-BINDING v1 task=<32-hex> run=<32-hex> contract=<64-hex> head=<40-hex>\n\nAcceptance: A1 not met (main case fails).\nFinding: F1 [High] src/app.py:12 Null input raises unhandled error.\nNot covered: security, QA, runtime, bug-hunt."}
```

### `agy-reviewer` PASS

```json
{"task_id":"<32-hex>","run_id":"<32-hex>","head":"<40-hex>","verdict":"PASS","review":"<!-- activity: type=review_verdict actor=AGY target=PM status=PASS -->\nVerdict: PASS | Version: v1 | HEAD: <40-hex>\nFORMAL SECURITY/FUNCTIONAL/QA ACCEPT\nLLMTOOL-REVIEW-BINDING v1 task=<32-hex> run=<32-hex> contract=<64-hex> head=<40-hex>\n\nAcceptance: A1 met (evidence).\nNot covered: security, QA, runtime, bug-hunt."}
```

### `agy-reviewer` FAIL

```json
{"task_id":"<32-hex>","run_id":"<32-hex>","head":"<40-hex>","verdict":"FIX","review":"<!-- activity: type=review_verdict actor=AGY target=PM status=FIX -->\nVerdict: FAIL | Version: v1 | HEAD: <40-hex>\nLLMTOOL-REVIEW-BINDING v1 task=<32-hex> run=<32-hex> contract=<64-hex> head=<40-hex>\n\nAcceptance: A1 not met (main case fails).\nFinding: F1 [High] src/app.py:12 Null input raises unhandled error.\nNot covered: security, QA, runtime, bug-hunt."}
```
