# A13.2 Check Flow: Configuration to Merge Decision

Status: **inventory and trace on `main`** (tracking [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793)).
This note traces how one configured required check travels from project configuration to the llmtool merge-gate decision on `main`, and records what is merged, in flight, or missing. Facts come only from the inspected design notes and `main` modules; any uninspected detail is marked `UNKNOWN`. No code change or new format is proposed here.

## Summary of hops

| Hop | Component | Status | File | Function |
|---|---|---|---|---|
| 1a | Project `checks` & `ci_trust` schema | Proposed design (not implemented on `main`) | `docs/design/a13-1-registration-trust-design.md` | — |
| 1b | O6 checks validator | In flight (PR #3102) | `UNKNOWN` | `UNKNOWN` |
| 1c | Execution mode parser | Merged | `tools/llmtool/llmtool/execution_mode.py` | `parse_execution_mode`, `require_evidence_for_mode` |
| 2a | `local` check runner | In flight (PR #3114) | `UNKNOWN` | `UNKNOWN` |
| 2b | `github` check result reader | Merged | `tools/llmtool/llmtool/github_check_result.py` | `check_result` |
| 2c | `remote` check runner | Missing (no module yet) | — | — |
| 3 | Evidence binding check | Merged (not wired in) | `tools/llmtool/llmtool/evidence_binding.py` | `evidence_binding_status` |
| 4a | `github` check gate | In flight (PR number `UNKNOWN`) | `UNKNOWN` | `UNKNOWN` |
| 4b | `local` check glue | Merged (not wired in) | `tools/llmtool/llmtool/local_check_gate.py` | `build_required_check_evidence` |
| 4c | `remote` check glue | Missing | — | — |
| 5a | `NOT_TESTED` value builder | Merged (not wired in) | `tools/llmtool/llmtool/not_tested_record.py` | `build_not_tested_record` |
| 5b | `NOT_TESTED` gate | In flight (PR number `UNKNOWN`) | `UNKNOWN` | `UNKNOWN` |
| 6 | Merge gate decision | Merged (not wired in) | `tools/llmtool/llmtool/merge_gate_decision.py` | `decide_merge_gate` |

---

## Hop-by-hop trace

### 1. Configuration and O6 checks entry

- **Proposed trust schema** (design only, `docs/design/a13-1-registration-trust-design.md`; runner boundary in `docs/design/a13-test-execution-modes.md`):
  - Data shape (proposed): project trust file `checks` is a list of required check objects (may be empty; every entry is required in v1). Each entry has a unique `name`, `mode` (`'local'`, `'github'`, or `'remote'`), and exactly one of `command` (argument list, no shell, for `local` or `remote`) or a GitHub check-run name (for `github`). `ci_trust` is `null` or a trusted-workflow object and is required whenever a `github` check exists in `checks`.
  - Runner kind (`TestProfile.kind_for`, `default_profile` in `tools/llmtool/llmtool/test_profile.py`, referenced by `docs/design/a13-test-execution-modes.md`) classifies test paths as `unittest` or `script` and carries no execution mode or evidence.
- **O6 checks validator**:
  - Status: **in flight (PR #3102)**.
  - File, function, and data shape: `UNKNOWN`.
- **Execution mode validation**:
  - Status: **merged**.
  - File and functions: `tools/llmtool/llmtool/execution_mode.py` — `parse_execution_mode(mode)` and `require_evidence_for_mode(mode, can_produce_evidence)`.
  - Data shape:
    - Input: `mode` (exact `str` in `EXECUTION_MODES = ('local', 'github', 'remote')`); `can_produce_evidence` (strictly `True` for `require_evidence_for_mode`).
    - Output / refusal: returns the validated mode `str`, or raises `ExecutionModeError` with a fixed upper-case code (`EXECUTION_MODE_MISSING`, `EXECUTION_MODE_MULTIPLE`, `EXECUTION_MODE_INVALID`, `EXECUTION_MODE_EVIDENCE_UNAVAILABLE`). Pure; no file, Git, `gh`, or network access.

### 2. Check runners

Per `docs/design/a13-test-execution-modes.md`, each automated check has one explicitly selected execution mode with no inference or cross-mode fallback. For this repository, pre-PR testing uses `remote` mode and GitHub CI is a PR-stage gate only (the GitHub pre-PR run option is closed).

- **`local` runner**:
  - Status: **in flight (PR #3114)**.
  - File, function, and data shape: `UNKNOWN`.
- **`github` check result reader**:
  - Status: **merged**.
  - File and function: `tools/llmtool/llmtool/github_check_result.py` — `check_result(listing, check_name, head_sha, app_id)`.
  - Data shape:
    - Input:
      - `listing`: `dict` (parsed GitHub check-runs JSON for `head_sha`) with `total_count: int` (`>= 0`, must equal `len(check_runs)`) and `check_runs: list[dict]`. Each relevant item requires `name: str`, `head_sha: str`, `app: {'id': int}`, `id: int` (`>= 1`), `status: str` (`'queued'`, `'in_progress'`, or `'completed'`), and when `'completed'`, `conclusion: str` in `'success'`, `'failure'`, `'timed_out'`, `'skipped'`, `'neutral'`, `'cancelled'`, `'stale'`, or `'action_required'`.
      - `check_name`: non-empty, non-whitespace `str`.
      - `head_sha`: 40-character lowercase hexadecimal `str`.
      - `app_id`: `int` (`>= 1`, trusted GitHub Actions app id).
    - Output / refusal: returns `CheckResult(status, run_id)` where `status` is `'PASS'` (`CHECK_RESULT_PASS`), `'FAIL'` (`CHECK_RESULT_FAIL`), `'PENDING'` (`CHECK_RESULT_PENDING`), or `'NOT_RUN'` (`CHECK_RESULT_NOT_RUN`), and `run_id` is `Optional[int]`: `None` when no run matches, or the newest matching `run_id` (`int`) for `'PASS'`, `'FAIL'`, `'PENDING'`, and also for `'NOT_RUN'` when the newest matching completed run has conclusion `'skipped'`, `'neutral'`, `'cancelled'`, `'stale'`, or `'action_required'`. Raises `GithubCheckResultError` with `GITHUB_CHECK_RESULT_INCOMPLETE` or `GITHUB_CHECK_RESULT_INVALID`. Pure; performs no network, file, Git, or `gh` access.
- **`remote` runner**:
  - Status: **missing** (no module yet).
  - File, function, and data shape: `UNKNOWN`.

### 3. Evidence binding

- Status: **merged** (pure; not wired into any caller).
- File and function: `tools/llmtool/llmtool/evidence_binding.py` — `evidence_binding_status(evidence, *, expected)`.
- Data shape:
  - Input:
    - `expected`: `dict` with `project: str` (non-empty), `commit: str` (40-character hex, normalized to lowercase), `mode: str` (in `MODES = {'local', 'github', 'remote'}`), and `selection: list[str] | tuple[str, ...]` (non-empty, unique non-empty test names).
    - `evidence`: `dict` with `project: str`, `commit: str` (40-character hex), `mode: str`, and `results: dict[str, str]` mapping the exact `selection` key set to outcomes in `OUTCOMES = {'PASS', 'FAIL', 'ERROR', 'SKIP'}`.
  - Output: `(accepted: bool, code: Optional[str])` — `(True, None)` when all four bindings match and every selected test has a valid outcome; otherwise `(False, <CODE>)` with one of `EVIDENCE_MISSING`, `EVIDENCE_ARGUMENT_INVALID`, `EVIDENCE_UNVERIFIED`, `EVIDENCE_PROJECT_MISMATCH`, `EVIDENCE_COMMIT_AMBIGUOUS`, `EVIDENCE_COMMIT_MISMATCH`, `EVIDENCE_MODE_MISMATCH`, `EVIDENCE_SELECTION_AMBIGUOUS`, `EVIDENCE_SELECTION_MISMATCH`, `EVIDENCE_OUTCOME_INVALID`.

### 4. Merge-gate evidence adapters

- **`github` check gate**:
  - Status: **in flight** (PR number `UNKNOWN`).
  - File, function, and data shape: `UNKNOWN`.
- **`local` check glue**:
  - Status: **merged** (pure; not wired into any caller).
  - File and function: `tools/llmtool/llmtool/local_check_gate.py` — `build_required_check_evidence(project, head, configured_check, result)`.
- **`remote` check glue**:
  - Status: **missing** (no `remote` runner module yet).
  - File, function, and data shape: `UNKNOWN`.

### 5. `NOT_TESTED` path and gate

- **`NOT_TESTED` value builder**:
  - Status: **merged** (pure; not wired into any caller).
  - File and function: `tools/llmtool/llmtool/not_tested_record.py` — `build_not_tested_record(required_checks, scope, reason)`.
  - Data shape:
    - Input: `required_checks` (must be an exact built-in empty `list`, `tuple`, `set`, `frozenset`, or `dict`; non-empty refuses with `NOT_TESTED_REQUIRED_CHECKS_PRESENT`, any other type refuses with `NOT_TESTED_CHECKS_UNKNOWN`), `scope` (non-empty stripped `str`, max length `160`), `reason` (non-empty stripped `str`, max length `500`).
    - Output / refusal: `NotTestedRecord(status='NOT_TESTED', scope: str, reason: str)` with `automated_pass == False`, or raises `NotTestedRecordError`.
- **`NOT_TESTED` gate**:
  - Status: **in flight** (PR number `UNKNOWN`).
  - File, function, and data shape: `UNKNOWN`.

### 6. Merge gate decision

- Status: **merged** (pure; not wired into any caller in the inspected files).
- File and function: `tools/llmtool/llmtool/merge_gate_decision.py` — `decide_merge_gate(*, merge_kind, project, head, formal_pass, configured_checks, required_checks, not_tested, human_acceptance=None)`.
- Data shape:
  - Input:
    - `merge_kind: str` (`'automatic'` or `'manual'`).
    - `project: str` (non-empty stripped `str`).
    - `head: str` (40-character lowercase hex `[0-9a-f]{40}`).
    - `formal_pass: Optional[FormalPass]` (`FormalPass(passed: bool, head: str)`).
    - `configured_checks: Sequence[ConfiguredCheck]` (`ConfiguredCheck(name: str, mode: str, tests: Sequence[str])`, where `mode` is in `{'local', 'github', 'remote'}` and `tests` are unique non-empty stripped strings).
    - `required_checks: Sequence[RequiredCheckEvidence]` (`RequiredCheckEvidence(name: str, state: str, project: Optional[str] = None, head: Optional[str] = None, recorded_mode: Optional[str] = None, selected_tests: Optional[Sequence[str]] = None, test_outcomes: Optional[Sequence[TestOutcome]] = None)`, with `TestOutcome(name: str, outcome: str)`). Requires `state == 'passed'`, matching `project`, `head`, `recorded_mode`, exact `selected_tests` set, and every `TestOutcome.outcome == 'passed'`.
    - `not_tested: NotTestedStatus` (`NotTestedStatus(active: bool, scope: Optional[str] = None, reason: Optional[str] = None)`). When `active=True`, prohibits `'automatic'` merge, requires zero `configured_checks` and `required_checks`, non-empty `scope` and `reason`, and a valid `HumanAcceptance`.
    - `human_acceptance: Optional[HumanAcceptance]` (`HumanAcceptance(accepted: bool, project: str, head: str, authorized: bool = False)`).
  - Output: `MergeGateDecision(allowed: bool, code: str)` — `(True, 'MERGE_ALLOWED')` or `(False, '<REFUSAL_CODE>')`.

---

## Missing glue

1. **Configuration-to-decision loader / adapter**: nothing on `main` yet loads the O6 `checks` and `ci_trust` entries from a project trust file (PR #3102 in flight) into `ConfiguredCheck` values and `parse_execution_mode` / `require_evidence_for_mode` calls.
2. **Live `gh` fetch and `ci_trust` app-id resolution for `github` checks**: `github_check_result.py` (`check_result`) is pure and takes a pre-parsed `listing` and `app_id`; the caller that fetches exact-head check runs from GitHub and resolves `app_id` from `ci_trust` is `UNKNOWN` (expected in the in-flight `github` check gate or an uninspected caller).
3. **`local` runner-to-merge-gate glue**: `local` runner is in flight (PR #3114), and the glue that converts its run output into `evidence_binding_status` / `RequiredCheckEvidence` is missing ("not yet cut").
4. **`remote` runner and glue**: no `remote` runner module or merge-gate adapter exists yet.
5. **Evidence-binding wiring**: `evidence_binding.py` (`evidence_binding_status`) is not called by any module on `main`. In addition, its outcome vocabulary (`'PASS'`, `'FAIL'`, `'ERROR'`, `'SKIP'`) and mixed-case hex `commit` acceptance differ from `merge_gate_decision.py` (`state='passed'`, `TestOutcome.outcome='passed'`, lowercase `head`), so an adapter or caller must bridge or align them.
6. **`NOT_TESTED` wiring**: `not_tested_record.py` (`build_not_tested_record` returning `NotTestedRecord`) is not called by any module on `main`, and must connect to `NotTestedStatus` and `HumanAcceptance` in `decide_merge_gate` (addressed by the in-flight `NOT_TESTED` gate, details `UNKNOWN`).
7. **Merge-caller wiring**: `merge_gate_decision.py` (`decide_merge_gate`) is pure and has no caller in the inspected files; the llmtool merge command wiring is `UNKNOWN`.

## Open questions

1. **Where does `evidence_binding_status` apply relative to the `github` check gate?** `check_result` in `tools/llmtool/llmtool/github_check_result.py` returns `CheckResult(status, run_id)` without `project`, `commit`, `mode`, or `selection`/`results`, whereas `evidence_binding_status` in `tools/llmtool/llmtool/evidence_binding.py` requires all four bindings and `decide_merge_gate` in `tools/llmtool/llmtool/merge_gate_decision.py` re-checks `project`, `head`, `recorded_mode`, `selected_tests`, and `test_outcomes`. It is `UNKNOWN` whether the `github` check gate constructs an evidence dict and calls `evidence_binding_status` before building `RequiredCheckEvidence`, whether `evidence_binding_status` is called after the gate, or how `CheckResult` is mapped to `selection`/`results`.
2. **What are the exact file paths, functions, and data shapes of the in-flight PRs?** The contracts of the O6 checks validator (PR #3102), `local` runner (PR #3114), `github` check gate (PR number `UNKNOWN`), and `NOT_TESTED` gate (PR number `UNKNOWN`) are `UNKNOWN` on `main`.
3. **How do `evidence_binding_status` and `decide_merge_gate` reconcile their outcome and commit representations?** `evidence_binding_status` uses upper-case `OUTCOMES` (`'PASS'`, `'FAIL'`, `'ERROR'`, `'SKIP'`) and accepts mixed-case 40-char hex `commit`, while `decide_merge_gate` expects lowercase `state='passed'`, `TestOutcome.outcome='passed'`, and lowercase `[0-9a-f]{40}` `head`; where normalization happens is `UNKNOWN`.
4. **How will `remote` mode produce structured per-test outcomes?** No `remote` runner module exists yet; how it will report `project`, `head`, `recorded_mode`, `selected_tests`, and `test_outcomes` is `UNKNOWN`.
5. **Where are `HumanAcceptance` records stored and verified?** `decide_merge_gate` requires `HumanAcceptance(accepted=True, project=..., head=..., authorized=True)` for manual merge of a `NOT_TESTED` revision, and `docs/design/a13-1-registration-trust-design.md` notes manual acceptance is a separate record per project and head; its storage and verification module are `UNKNOWN`.
