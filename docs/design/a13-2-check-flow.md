# A13.2 Check Flow: Configuration to Merge Decision

Status: **inventory and trace on `main`** (updated 2026-12-05; tracking [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793)).

This page is kept as the record of its date and is not brought up to date. The project check step and the project merge decision are used by the advance command now, so the words `not wired in` and `missing` in the table and in `Missing glue` no longer hold for local and GitHub checks; checks on a remote host are still refused for a project. The page [a13-2-gap-on-main-2793.md](a13-2-gap-on-main-2793.md) in the same folder counts for the present state.

This note traces how one configured required check travels from project configuration to the llmtool merge-gate decision on `main`, and records what is merged, in flight, or missing. Facts come only from the inspected design notes and `main` modules; any uninspected detail is marked `UNKNOWN`. No code change or new format is proposed here.

## Summary of hops

| Hop | Component | Status | File | Function |
|---|---|---|---|---|
| 1a | Project `checks` & `ci_trust` schema | Proposed design (not implemented on `main`) | `docs/design/a13-1-registration-trust-design.md` | — |
| 1b | O6 checks validator | Merged (called by `project_trust_schema.py` via `validate_project_trust` / `_validate_checks`; other callers `UNKNOWN`) | `tools/llmtool/llmtool/project_checks.py` | `validate_project_checks` |
| 1c | Execution mode parser | Merged | `tools/llmtool/llmtool/execution_mode.py` | `parse_execution_mode`, `require_evidence_for_mode` |
| 2a | `local` check runner | Merged (no caller in inspected `tools/llmtool/llmtool` modules; other `tools/llmtool/llmtool` callers `UNKNOWN`) | `tools/llmtool/llmtool/local_check_runner.py` | `run_local_check` |
| 2b | `github` check result reader | Merged | `tools/llmtool/llmtool/github_check_result.py` | `check_result` |
| 2c | `remote` check runner | Missing (no module yet) | — | — |
| 3 | Evidence binding check | Merged (called by `github_check_gate.py` and `local_check_gate.py`; other callers not verified) | `tools/llmtool/llmtool/evidence_binding.py` | `evidence_binding_status` |
| 4a | `github` check gate | Merged (not wired in) | `tools/llmtool/llmtool/github_check_gate.py` | `build_required_check_evidence` |
| 4b | `local` check glue | Merged (not wired in) | `tools/llmtool/llmtool/local_check_gate.py` | `build_required_check_evidence` |
| 4c | `remote` check glue | Missing | — | — |
| 5a | `NOT_TESTED` value builder | Merged (called by `not_tested_gate.py`; other callers not verified) | `tools/llmtool/llmtool/not_tested_record.py` | `build_not_tested_record` |
| 5b | `NOT_TESTED` gate | Merged (not wired in) | `tools/llmtool/llmtool/not_tested_gate.py` | `build_not_tested_status` |
| 6 | Merge gate decision | Merged (not wired in) | `tools/llmtool/llmtool/merge_gate_decision.py` | `decide_merge_gate` |

---

## Hop-by-hop trace

### 1. Configuration and O6 checks entry

- **Proposed trust schema** (design only, `docs/design/a13-1-registration-trust-design.md`; runner boundary in `docs/design/a13-test-execution-modes.md`):
  - Data shape (proposed): project trust file `checks` is a list of required check objects (may be empty; every entry is required in v1). Each entry has a unique `name`, `mode` (`'local'`, `'github'`, or `'remote'`), and exactly one of `command` (argument list, no shell, for `local` or `remote`) or a GitHub check-run name (for `github`). `ci_trust` is `null` or a trusted-workflow object and is required whenever a `github` check exists in `checks`.
  - Runner kind (`TestProfile.kind_for`, `default_profile` in `tools/llmtool/llmtool/test_profile.py`, referenced by `docs/design/a13-test-execution-modes.md`) classifies test paths as `unittest` or `script` and carries no execution mode or evidence.
- **O6 checks validator**:
  - Status: **merged** (called by `tools/llmtool/llmtool/project_trust_schema.py` via `_validate_checks` inside `validate_project_trust`; any other callers on `main` are `UNKNOWN` / not verified).
  - File and function: `tools/llmtool/llmtool/project_checks.py` — `validate_project_checks(checks, ci_trust=None)`.
  - Data shape:
    - Input: `checks` (`list` or `tuple` of check mappings; an empty sequence is valid and returns `NOT_TESTED`; each entry allows keys `name`, `mode`, `command`, `github_check`, `required` where `required` if present must be `True`, `mode` is parsed by `parse_execution_mode` in `tools/llmtool/llmtool/execution_mode.py`, and exactly one of `command` — non-empty `list` of non-empty text strings for `'local'`/`'remote'` — or `github_check` — non-empty text string covered by `ci_trust` — is present); `ci_trust` (optional mapping or `TrustConfig`, required to cover `github_check` names when any `'github'` check is present).
    - Output / refusal: returns `ProjectChecksResult(status, checks)` where `status` is `'NOT_TESTED'` (`NOT_TESTED`, with `checks=()`) or `'CONFIGURED'` (`CONFIGURED`, with `checks` a tuple of `ProjectCheck(name, mode, command=None, github_check=None, required=True)`), or raises `ProjectChecksError` with a fixed upper-case code (`PROJECT_CHECKS_INVALID`, `PROJECT_CHECK_INVALID`, `PROJECT_CHECK_NAME_MISSING`, `PROJECT_CHECK_NAME_INVALID`, `PROJECT_CHECK_NAME_DUPLICATE`, `PROJECT_CHECK_REQUIRED_ONLY`, `PROJECT_CHECK_TARGET_MISSING`, `PROJECT_CHECK_CONFLICTING_TARGET`, `PROJECT_CHECK_FIELD_MODE_MISMATCH`, `PROJECT_CHECK_COMMAND_INVALID`, `PROJECT_CHECK_GITHUB_CHECK_INVALID`, `PROJECT_CHECK_GITHUB_UNTRUSTED`, or `EXECUTION_MODE_MISSING` / `EXECUTION_MODE_MULTIPLE` / `EXECUTION_MODE_INVALID`). Pure; no file, Git, `gh`, or network access.
- **Execution mode validation**:
  - Status: **merged**.
  - File and functions: `tools/llmtool/llmtool/execution_mode.py` — `parse_execution_mode(mode)` and `require_evidence_for_mode(mode, can_produce_evidence)`.
  - Data shape:
    - Input: `mode` (exact `str` in `EXECUTION_MODES = ('local', 'github', 'remote')`); `can_produce_evidence` (strictly `True` for `require_evidence_for_mode`).
    - Output / refusal: returns the validated mode `str`, or raises `ExecutionModeError` with a fixed upper-case code (`EXECUTION_MODE_MISSING`, `EXECUTION_MODE_MULTIPLE`, `EXECUTION_MODE_INVALID`, `EXECUTION_MODE_EVIDENCE_UNAVAILABLE`). Pure; no file, Git, `gh`, or network access.

### 2. Check runners

Per `docs/design/a13-test-execution-modes.md`, each automated check has one explicitly selected execution mode with no inference or cross-mode fallback. For this repository, pre-PR testing uses `remote` mode and GitHub CI is a PR-stage gate only (the GitHub pre-PR run option is closed).

- **`local` runner**:
  - Status: **merged** (no caller of `run_local_check` in the inspected `tools/llmtool/llmtool` modules; `tools/llmtool/llmtool/local_check_gate.py` imports `LocalCheckResult`, `LOCAL_EXECUTION_MODE`, `STATUS_EXITED`, and `STATUS_TIMEOUT` only; any other caller in `tools/llmtool/llmtool` is `UNKNOWN` / not verified).
  - File and function: `tools/llmtool/llmtool/local_check_runner.py` — `run_local_check(argv, cwd, timeout_seconds, max_output_bytes, env)`.
  - Data shape:
    - Input: `argv` (non-empty `list` or `tuple` of non-empty `str` without NUL; executed with `shell=False`), `cwd` (absolute `str` or `pathlib.Path` to an existing directory), `timeout_seconds` (`int` or `float`, `0 < timeout <= MAX_TIMEOUT_SECONDS` = `3600.0`), `max_output_bytes` (`int`, `0 <= max_output_bytes <= MAX_OUTPUT_BYTES` = `16 * 1024 * 1024`), `env` (`Mapping` of valid env key/value `str` pairs; parent environment is never inherited).
    - Output / refusal: returns `LocalCheckResult(status, exit_code, duration_seconds, stdout, stderr, execution_mode='local')` where `status` is `'EXITED'` (`STATUS_EXITED`) or `'TIMEOUT'` (`STATUS_TIMEOUT`), `exit_code` is `Optional[int]`, and `stdout`/`stderr` are `StreamDigest(sha256, bytes_seen, bytes_read, bytes_truncated)` (no output text kept). Raises `LocalCheckError` with a fixed upper-case code (`LOCAL_CHECK_ARGV_INVALID`, `LOCAL_CHECK_CWD_INVALID`, `LOCAL_CHECK_TIMEOUT_INVALID`, `LOCAL_CHECK_OUTPUT_BOUND_INVALID`, `LOCAL_CHECK_ENV_INVALID`, `LOCAL_CHECK_SPAWN_FAILED`). Never retries or falls back.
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

- Status: **merged** (pure; called by `tools/llmtool/llmtool/github_check_gate.py` (`build_required_check_evidence`) and `tools/llmtool/llmtool/local_check_gate.py` (`build_required_check_evidence`); any other caller on `main` is `UNKNOWN` / not verified).
- File and function: `tools/llmtool/llmtool/evidence_binding.py` — `evidence_binding_status(evidence, *, expected)`.
- Data shape:
  - Input:
    - `expected`: `dict` with `project: str` (non-empty), `commit: str` (40-character hex, normalized to lowercase), `mode: str` (in `MODES = {'local', 'github', 'remote'}`), and `selection: list[str] | tuple[str, ...]` (non-empty, unique non-empty test names).
    - `evidence`: `dict` with `project: str`, `commit: str` (40-character hex), `mode: str`, and `results: dict[str, str]` mapping the exact `selection` key set to outcomes in `OUTCOMES = {'PASS', 'FAIL', 'ERROR', 'SKIP'}`.
  - Output: `(accepted: bool, code: Optional[str])` — `(True, None)` when all four bindings match and every selected test has a valid outcome; otherwise `(False, <CODE>)` with one of `EVIDENCE_MISSING`, `EVIDENCE_ARGUMENT_INVALID`, `EVIDENCE_UNVERIFIED`, `EVIDENCE_PROJECT_MISMATCH`, `EVIDENCE_COMMIT_AMBIGUOUS`, `EVIDENCE_COMMIT_MISMATCH`, `EVIDENCE_MODE_MISMATCH`, `EVIDENCE_SELECTION_AMBIGUOUS`, `EVIDENCE_SELECTION_MISMATCH`, `EVIDENCE_OUTCOME_INVALID`.

### 4. Merge-gate evidence adapters

- **`github` check gate**:
  - Status: **merged** (pure; not wired into any caller).
  - File and function: `tools/llmtool/llmtool/github_check_gate.py` — `build_required_check_evidence(project, head, configured_check, result)`.
  - Data shape:
    - Input: `project`, `head` (40 lowercase hex chars), `configured_check` (`merge_gate_decision.ConfiguredCheck` with `mode == 'github'` and `tests == (configured_check.name,)`), `result` (`github_check_result.CheckResult`).
    - Output / refusal: maps `CheckResult.status` (`'PASS'` -> `('passed', 'PASS')`, `'FAIL'` -> `('failed', 'FAIL')`, `'PENDING'` -> `('pending', 'SKIP')`, `'NOT_RUN'` -> `('missing', 'SKIP')`), verifies the mapping via `evidence_binding_status` in `tools/llmtool/llmtool/evidence_binding.py`, and returns `RequiredCheckEvidence` with `recorded_mode='github'`, `selected_tests=(name,)`, and `test_outcomes=(TestOutcome(name=name, outcome=state),)`. Never raises; returns fail-closed `RequiredCheckEvidence(name=..., state='unknown')` for invalid input or evidence-binding refusal, or `state='mismatched'` when `configured_check.tests` is not `[name]` / `(name,)`. Performs no file, Git, `gh`, or network access.
- **`local` check glue**:
  - Status: **merged** (pure; not wired into any caller).
  - File and function: `tools/llmtool/llmtool/local_check_gate.py` — `build_required_check_evidence(project, head, configured_check, result)`.
- **`remote` check glue**:
  - Status: **missing** (no `remote` runner module yet).
  - File, function, and data shape: `UNKNOWN`.

### 5. `NOT_TESTED` path and gate

- **`NOT_TESTED` value builder**:
  - Status: **merged** (pure; called by `tools/llmtool/llmtool/not_tested_gate.py` (`build_not_tested_status`); other callers on `main` are `UNKNOWN` / not verified).
  - File and function: `tools/llmtool/llmtool/not_tested_record.py` — `build_not_tested_record(required_checks, scope, reason)`.
  - Data shape:
    - Input: `required_checks` (must be an exact built-in empty `list`, `tuple`, `set`, `frozenset`, or `dict`; non-empty refuses with `NOT_TESTED_REQUIRED_CHECKS_PRESENT`, any other type refuses with `NOT_TESTED_CHECKS_UNKNOWN`), `scope` (non-empty stripped `str`, max length `160`), `reason` (non-empty stripped `str`, max length `500`).
    - Output / refusal: `NotTestedRecord(status='NOT_TESTED', scope: str, reason: str)` with `automated_pass == False`, or raises `NotTestedRecordError`.
- **`NOT_TESTED` gate**:
  - Status: **merged** (pure; not wired into any caller).
  - File and function: `tools/llmtool/llmtool/not_tested_gate.py` — `build_not_tested_status(configured_checks, scope, reason)`.
  - Data shape:
    - Input: `configured_checks`, `scope`, `reason`.
    - Output / refusal: returns `NotTestedStatus(active=False)` without building a record when `configured_checks` is a non-empty built-in `list`, `tuple`, `set`, `frozenset`, or `dict`; otherwise delegates to `build_not_tested_record` in `tools/llmtool/llmtool/not_tested_record.py` (an empty built-in container returns `NotTestedStatus(active=True, scope=record.scope, reason=record.reason)`, and any other shape propagates `NotTestedRecordError` unchanged). Performs no file, repository, GitHub, or network access.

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

1. **Configuration-to-decision loader / adapter**: `tools/llmtool/llmtool/project_checks.py` (`validate_project_checks`) is merged and called by `tools/llmtool/llmtool/project_trust_schema.py` (`validate_project_trust` via `_validate_checks`) to validate `checks` and `ci_trust` on an already-parsed trust object, returning `ProjectChecksResult` / `ProjectCheck` (or raising `TrustError` in `project_trust_schema.py`). However, converting validated `ProjectCheck` entries into `ConfiguredCheck` values and `require_evidence_for_mode` calls—and whether any uninspected module on `main` loads a project trust file via `validate_project_trust`—is `UNKNOWN` (not verified).
2. **Live `gh` fetch and `ci_trust` app-id resolution for `github` checks**: `github_check_result.py` (`check_result`) and `github_check_gate.py` (`build_required_check_evidence`) are pure and take a pre-parsed `listing` / `CheckResult` and `app_id`; the caller that fetches exact-head check runs from GitHub and resolves `app_id` from `ci_trust` is `UNKNOWN` (not verified).
3. **`local` runner-to-merge-gate glue**: `local_check_runner.py` (`run_local_check`) and `local_check_gate.py` (`build_required_check_evidence`) are merged, and `local_check_gate.py` converts `LocalCheckResult` via `evidence_binding_status` into `RequiredCheckEvidence`; however, `local_check_gate.py` has no caller and `run_local_check` has no caller in the inspected modules (whether any uninspected module on `main` wires them together is `UNKNOWN`).
4. **`remote` runner and glue**: no `remote` runner module or merge-gate adapter exists yet.
5. **Evidence-binding wiring**: `evidence_binding.py` (`evidence_binding_status`) is called by `tools/llmtool/llmtool/github_check_gate.py` (`build_required_check_evidence`) and `tools/llmtool/llmtool/local_check_gate.py` (`build_required_check_evidence`), which bridge its outcome vocabulary (`'PASS'`, `'FAIL'`, `'ERROR'`, `'SKIP'`) and lowercase `head` to `merge_gate_decision.py` (`RequiredCheckEvidence`, `TestOutcome`). Whether any other module on `main` (including any future `remote` check glue) calls `evidence_binding_status` is `UNKNOWN` (not verified).
6. **`NOT_TESTED` wiring**: `not_tested_record.py` (`build_not_tested_record`) is called by `not_tested_gate.py` (`build_not_tested_status`) to produce `NotTestedStatus`, but `not_tested_gate.py` is not wired into any caller, and connecting `NotTestedStatus` and `HumanAcceptance` into `decide_merge_gate` remains `UNKNOWN`.
7. **Merge-caller wiring**: `merge_gate_decision.py` (`decide_merge_gate`) is pure and has no caller in the inspected files; the llmtool merge command wiring is `UNKNOWN`.

## Open questions

1. **Where does `evidence_binding_status` apply relative to `remote` mode?** For `github` and `local` modes, `tools/llmtool/llmtool/github_check_gate.py` (`build_required_check_evidence`) and `tools/llmtool/llmtool/local_check_gate.py` (`build_required_check_evidence`) construct `evidence` and `expected` dicts with `selection=(name,)` and call `evidence_binding_status` before returning `RequiredCheckEvidence`. How `remote` mode will construct and verify evidence with `evidence_binding_status` is `UNKNOWN`.
2. **Which uninspected `main` modules (if any) call the merged entry points?** The contracts of `tools/llmtool/llmtool/project_checks.py` (`validate_project_checks`, called by `tools/llmtool/llmtool/project_trust_schema.py` via `validate_project_trust` / `_validate_checks`), `tools/llmtool/llmtool/local_check_runner.py` (`run_local_check`), `tools/llmtool/llmtool/github_check_gate.py` (`build_required_check_evidence`), and `tools/llmtool/llmtool/not_tested_gate.py` (`build_not_tested_status`) are now on `main`; whether any uninspected module on `main` calls `validate_project_trust`, `run_local_check`, `evidence_binding_status`, or `decide_merge_gate` is `UNKNOWN` (not verified).
3. **How do `evidence_binding_status` and `decide_merge_gate` reconcile their outcome and commit representations for `remote` mode?** `github_check_gate.py` and `local_check_gate.py` require 40-char lowercase `[0-9a-f]{40}` `head` and map outcomes to both `evidence_binding_status` (`'PASS'`, `'FAIL'`, `'ERROR'`, `'SKIP'`) and `merge_gate_decision.py` (`'passed'`, `'failed'`, `'pending'`, `'missing'`); where normalization or mapping happens for `remote` mode or upstream callers is `UNKNOWN`.
4. **How will `remote` mode produce structured per-test outcomes?** No `remote` runner module exists yet; how it will report `project`, `head`, `recorded_mode`, `selected_tests`, and `test_outcomes` is `UNKNOWN`.
5. **Where are `HumanAcceptance` records stored and verified?** `decide_merge_gate` requires `HumanAcceptance(accepted=True, project=..., head=..., authorized=True)` for manual merge of a `NOT_TESTED` revision, and `docs/design/a13-1-registration-trust-design.md` notes manual acceptance is a separate record per project and head; its storage and verification module are `UNKNOWN`.

---

## Pinned tests of a changed definition (#3662)

Before the exact-head test of a result, advance compares the D6 base with the result head. The pure function `tools/llmtool/llmtool/pinned_tests.py` `pinned_test_modules` reads each changed production module at both revisions, works out which function, method, class (type) or module-level value definition differs, and returns the test modules present at the result head, classified as tests by the TestProfile, that reference a differing name. An added or removed name is a change too, so the references of a removed name are returned. A name whose definition is identical at both revisions pins nothing.

The pinned modules join the PR-changed test modules as one extra set for the head: the remote-test run request and admission use it, and a PASS receipt must cover it. A head whose declared modules pass but whose pinned module was not run is therefore not ready for review; the next step is another run naming the pinned module. Only test modules present at the result head and classified as unittest test paths are admitted; a path outside the test directories is never run. A Darwin-only pinned module is left to the exact-head Mac gate, exactly as a PR-changed Darwin-only module is.

The search uses the same deadline as the read-scope reference search (`read_scope_advice.PRECISE_SEARCH_MAX_SECONDS`). Before completion is collected the Task's evidence has no result head yet; the D6 registration that remote-test already validates names that exact result SHA, so the pinned set is derivable in that state too. A changed production module that cannot be parsed, a test module that cannot be read or parsed, a named revision that is not readable, a bound D6 missing its executor, a registration without its required result SHA, a D6 that exists but whose registration cannot be read, or a search that reaches the deadline yields one fixed incomplete mark, `PINNED_TESTS_INCOMPLETE`. Advance stops with that code and neither runs a partial list nor dispatches review. When the Task names no D6 location or its D6 location has no repository content, or no production definition changed, the pinned set is complete and empty and advance behaves as before.

One intended behaviour change follows: a PASS receipt that satisfied the declared modules before this rule no longer covers a head whose now-pinned module it did not run.

