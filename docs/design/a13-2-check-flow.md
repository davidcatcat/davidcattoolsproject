# A13.2 Check Flow: Configuration to Merge Decision

Status: **inventory and trace on `main`** (updated 2026-12-05; tracking [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793)).
This note traces how one configured required check travels from project configuration to the llmtool merge-gate decision on `main`, and records what is merged, in flight, or missing. Facts come only from the inspected design notes and `main` modules; any uninspected detail is marked `UNKNOWN`. No code change or new format is proposed here.

## Summary of hops

| Hop | Component | Status | File | Function |
|---|---|---|---|---|
| 1a | Project `checks` & `ci_trust` schema | Proposed design (not implemented on `main`) | `docs/design/a13-1-registration-trust-design.md` | — |
| 1b | O6 checks validator | Merged | `tools/llmtool/llmtool/project_checks.py` | `validate_project_checks` |
| 1c | Execution mode parser | Merged | `tools/llmtool/llmtool/execution_mode.py` | `parse_execution_mode`, `require_evidence_for_mode` |
| 2a | `local` check runner | Merged | `tools/llmtool/llmtool/local_check_runner.py` | `run_local_check` |
| 2b | `github` check result reader | Merged | `tools/llmtool/llmtool/github_check_result.py` | `check_result` |
| 2c | `remote` check runner | Missing (no module yet) | — | — |
| 3 | Evidence binding check | Merged (not wired in) | `tools/llmtool/llmtool/evidence_binding.py` | `evidence_binding_status` |
| 4a | `github` check gate | Merged (not wired in) | `tools/llmtool/llmtool/github_check_gate.py` | `build_required_check_evidence` |
| 4b | `local` check glue | Merged (not wired in) | `tools/llmtool/llmtool/local_check_gate.py` | `build_required_check_evidence` |
| 4c | `remote` check glue | Missing | — | — |
| 5a | `NOT_TESTED` value builder | Merged (not wired in) | `tools/llmtool/llmtool/not_tested_record.py` | `build_not_tested_record` |
| 5b | `NOT_TESTED` gate | Merged (not wired in) | `tools/llmtool/llmtool/not_tested_gate.py` | `build_not_tested_status` |
| 6 | Merge gate decision | Merged (not wired in) | `tools/llmtool/llmtool/merge_gate_decision.py` | `decide_merge_gate` |

---

## Hop-by-hop trace

### 1. Configuration and O6 checks entry

- **Proposed trust schema** (design only, `docs/design/a13-1-registration-trust-design.md`; runner boundary in `docs/design/a13-test-execution-modes.md`):
  - Data shape (proposed): project trust file `checks` is a list of required check objects (may be empty; every entry is required in v1). Each entry has a unique `name`, `mode` (`'local'`, `'github'`, or `'remote'`), and exactly one of `command` (argument list, no shell, for `local` or `remote`) or a GitHub check-run name (for `github`). `ci_trust` is `null` or a trusted-workflow object and is required whenever a `github` check exists in `checks`.
  - Runner kind (`TestProfile.kind_for`, `default_profile` in `tools/llmtool/llmtool/test_profile.py`, referenced by `docs/design/a13-test-execution-modes.md`) classifies test paths as `unittest` or `script` and carries no execution mode or evidence.
- **O6 checks validator**:
  - Status: **merged** (callers on `main` `UNKNOWN`).
  - File and function: `tools/llmtool/llmtool/project_checks.py` — `validate_project_checks(checks, ci_trust=None)`.
  - Data shape:
    - Input: `checks` (`list` or `tuple` of check mappings; empty returns `NOT_TESTED`). Each entry allows keys `'name'`, `'mode'`, `'command'`, `'github_check'`, and `'required'` (`True` if present), with a unique non-empty non-whitespace `str` `name`, `mode` parsed by `parse_execution_mode` (`'local'`, `'github'`, or `'remote'`), and exactly one target: `command` (non-empty `list` of non-empty text strings for `'local'` or `'remote'`) or `github_check` (non-empty text string covered by `ci_trust` for `'github'`). `ci_trust` is a `TrustConfig` or `Mapping` with `mode` (`'github-hosted'` or `'self-hosted'`), `github_actions_app_id` (`15368`), `workflows` (1–4 workflow mappings), and `not_run_checks`.
    - Output / refusal: returns `ProjectChecksResult(status, checks)` where `status` is `'NOT_TESTED'` (`NOT_TESTED`, `checks=()`) or `'CONFIGURED'` (`CONFIGURED`, `checks` a `tuple` of `ProjectCheck(name, mode, command=None, github_check=None, required=True)`), or raises `ProjectChecksError` with a fixed upper-case refusal code (`PROJECT_CHECKS_INVALID`, `PROJECT_CHECK_INVALID`, `PROJECT_CHECK_NAME_MISSING`, `PROJECT_CHECK_NAME_INVALID`, `PROJECT_CHECK_NAME_DUPLICATE`, `PROJECT_CHECK_REQUIRED_ONLY`, `PROJECT_CHECK_TARGET_MISSING`, `PROJECT_CHECK_CONFLICTING_TARGET`, `PROJECT_CHECK_FIELD_MODE_MISMATCH`, `PROJECT_CHECK_COMMAND_INVALID`, `PROJECT_CHECK_GITHUB_CHECK_INVALID`, `PROJECT_CHECK_GITHUB_UNTRUSTED`, or `EXECUTION_MODE_*`). Pure; performs no file, Git, `gh`, or network access.
- **Execution mode validation**:
  - Status: **merged**.
  - File and functions: `tools/llmtool/llmtool/execution_mode.py` — `parse_execution_mode(mode)` and `require_evidence_for_mode(mode, can_produce_evidence)`.
  - Data shape:
    - Input: `mode` (exact `str` in `EXECUTION_MODES = ('local', 'github', 'remote')`); `can_produce_evidence` (strictly `True` for `require_evidence_for_mode`).
    - Output / refusal: returns the validated mode `str`, or raises `ExecutionModeError` with a fixed upper-case code (`EXECUTION_MODE_MISSING`, `EXECUTION_MODE_MULTIPLE`, `EXECUTION_MODE_INVALID`, `EXECUTION_MODE_EVIDENCE_UNAVAILABLE`). Pure; no file, Git, `gh`, or network access.

### 2. Check runners

Per `docs/design/a13-test-execution-modes.md`, each automated check has one explicitly selected execution mode with no inference or cross-mode fallback. For this repository, pre-PR testing uses `remote` mode and GitHub CI is a PR-stage gate only (the GitHub pre-PR run option is closed).

- **`local` runner**:
  - Status: **merged** (callers on `main` `UNKNOWN`).
  - File and function: `tools/llmtool/llmtool/local_check_runner.py` — `run_local_check(argv, cwd, timeout_seconds, max_output_bytes, env)`.
  - Data shape:
    - Input: `argv` (non-empty `list` or `tuple` of non-empty `str` arguments without `'\x00'`, run with `shell=False`, `stdin=subprocess.DEVNULL`, `start_new_session=True`), `cwd` (existing absolute directory `str` or `pathlib.Path` without `'\x00'`), `timeout_seconds` (finite `int` or `float` in `(0, MAX_TIMEOUT_SECONDS]` where `MAX_TIMEOUT_SECONDS = 3600.0`), `max_output_bytes` (`int` in `[0, MAX_OUTPUT_BYTES]` where `MAX_OUTPUT_BYTES = 16 * 1024 * 1024`), and `env` (explicit `Mapping` of valid `str` keys/values; parent environment is never inherited).
    - Output / refusal: returns `LocalCheckResult(status, exit_code, duration_seconds, stdout, stderr, execution_mode='local')` where `status` is `'EXITED'` (`STATUS_EXITED`) or `'TIMEOUT'` (`STATUS_TIMEOUT`), `exit_code` is `Optional[int]` (`None` on timeout), and `stdout` / `stderr` are `StreamDigest(sha256, bytes_seen, bytes_read, bytes_truncated)` (no output text kept). Raises `LocalCheckError` with `LOCAL_CHECK_ARGV_INVALID`, `LOCAL_CHECK_CWD_INVALID`, `LOCAL_CHECK_TIMEOUT_INVALID`, `LOCAL_CHECK_OUTPUT_BOUND_INVALID`, `LOCAL_CHECK_ENV_INVALID`, or `LOCAL_CHECK_SPAWN_FAILED`. Never retries or falls back to another execution mode.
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
  - Status: **merged** (pure; not wired into any caller).
  - File and function: `tools/llmtool/llmtool/github_check_gate.py` — `build_required_check_evidence(project, head, configured_check, result)`.
  - Data shape:
    - Input: `project`, `head` (40-character lowercase hex `str`), `configured_check` (`merge_gate_decision.ConfiguredCheck` with `mode == 'github'` and `tests` equal to `(name,)` or `[name]`), and `result` (`github_check_result.CheckResult`).
    - Output / refusal: maps `PASS` -> `state='passed'` (binding `'PASS'`), `FAIL` -> `state='failed'` (binding `'FAIL'`), `PENDING` -> `state='pending'` (binding `'SKIP'`), and `NOT_RUN` -> `state='missing'` (binding `'SKIP'`); verifies the evidence mapping with `evidence_binding_status(evidence, expected=expected)` and returns `RequiredCheckEvidence(name, state, project, head, recorded_mode='github', selected_tests=(name,), test_outcomes=(TestOutcome(name, state),))`. Never raises: returns fail-closed `RequiredCheckEvidence(name=..., state='unknown')` on invalid input, non-`github` mode, invalid `head`, malformed `result`, or refused binding, and `state='mismatched'` when `configured_check.tests` is not `[name]` / `(name,)`. Performs no file, Git, `gh`, or network access.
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
  - Status: **merged** (pure; not wired into any caller).
  - File and function: `tools/llmtool/llmtool/not_tested_gate.py` — `build_not_tested_status(configured_checks, scope, reason)`.
  - Data shape:
    - Input: `configured_checks` (explicit container `list`, `tuple`, `set`, `frozenset`, or `dict`), `scope: str`, `reason: str`.
    - Output / refusal: returns `NotTestedStatus(active=False)` when `configured_checks` is a non-empty built-in container; otherwise delegates to `not_tested_record.build_not_tested_record(configured_checks, scope, reason)` (propagating `NotTestedRecordError` unchanged) and returns `NotTestedStatus(active=True, scope=record.scope, reason=record.reason)`. Pure; reads no file, repository, GitHub, or network state.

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

1. **Configuration-to-decision loader / adapter**: `project_checks.py` (`validate_project_checks`) validates O6 `checks` against `ci_trust` into `ProjectChecksResult` (`ProjectCheck` entries), but whether any caller on `main` loads a project trust file into `validate_project_checks` or converts `ProjectCheck` values into `ConfiguredCheck` values and `parse_execution_mode` / `require_evidence_for_mode` calls is `UNKNOWN`.
2. **Live `gh` fetch and `ci_trust` app-id resolution for `github` checks**: `github_check_result.py` (`check_result`) and `github_check_gate.py` (`build_required_check_evidence`) are pure and perform no file, Git, `gh`, or network access (`github_check_gate.py` is not wired into any caller); the caller that fetches exact-head check runs from GitHub and resolves `app_id` from `ci_trust` is `UNKNOWN`.
3. **`local` runner-to-merge-gate glue**: `local_check_runner.py` (`run_local_check`) is merged and returns `LocalCheckResult`, and `local_check_gate.py` (`build_required_check_evidence`) is merged (not wired in); whether any caller on `main` invokes `run_local_check` or connects its run output to `local_check_gate.py` / `evidence_binding_status` / `RequiredCheckEvidence` is `UNKNOWN`.
4. **`remote` runner and glue**: no `remote` runner module or merge-gate adapter exists yet.
5. **Evidence-binding wiring**: `evidence_binding.py` (`evidence_binding_status`) is not called by any module on `main`. In addition, its outcome vocabulary (`'PASS'`, `'FAIL'`, `'ERROR'`, `'SKIP'`) and mixed-case hex `commit` acceptance differ from `merge_gate_decision.py` (`state='passed'`, `TestOutcome.outcome='passed'`, lowercase `head`), so an adapter or caller must bridge or align them.
6. **`NOT_TESTED` wiring**: `not_tested_record.py` (`build_not_tested_record` returning `NotTestedRecord`) and `not_tested_gate.py` (`build_not_tested_status` returning `NotTestedStatus`) are merged, and `not_tested_gate.py` is not wired into any caller; wiring `NotTestedStatus` and `HumanAcceptance` into `decide_merge_gate` remains `UNKNOWN`.
7. **Merge-caller wiring**: `merge_gate_decision.py` (`decide_merge_gate`) is pure and has no caller in the inspected files; the llmtool merge command wiring is `UNKNOWN`.

## Open questions

1. **How is `github_check_gate.py` (`build_required_check_evidence`) wired into a live caller?** `github_check_gate.py` (`build_required_check_evidence`) constructs the evidence dict (`project`, `commit=head`, `mode='github'`, `results={name: binding_outcome}` mapping `PASS`/`FAIL`/`PENDING`/`NOT_RUN` to `'PASS'`/`'FAIL'`/`'SKIP'`/`'SKIP'`), calls `evidence_binding_status(evidence, expected=expected)`, and returns `RequiredCheckEvidence`, but is not called by any module; how a caller fetches `CheckResult` and passes it to `build_required_check_evidence` and `decide_merge_gate` is `UNKNOWN`.
2. **Which callers on `main` wire `project_checks.py` (`validate_project_checks`) and `local_check_runner.py` (`run_local_check`)?** The four modules (`project_checks.py`, `local_check_runner.py`, `github_check_gate.py`, `not_tested_gate.py`) are merged and their contracts are documented above; `github_check_gate.py` and `not_tested_gate.py` state they are not wired into any caller, while callers on `main` for `project_checks.py` and `local_check_runner.py` are `UNKNOWN`.
3. **How do `evidence_binding_status` and `decide_merge_gate` reconcile their outcome and commit representations?** `evidence_binding_status` uses upper-case `OUTCOMES` (`'PASS'`, `'FAIL'`, `'ERROR'`, `'SKIP'`) and accepts mixed-case 40-char hex `commit`, while `decide_merge_gate` expects lowercase `state='passed'`, `TestOutcome.outcome='passed'`, and lowercase `[0-9a-f]{40}` `head`; where normalization happens is `UNKNOWN`.
4. **How will `remote` mode produce structured per-test outcomes?** No `remote` runner module exists yet; how it will report `project`, `head`, `recorded_mode`, `selected_tests`, and `test_outcomes` is `UNKNOWN`.
5. **Where are `HumanAcceptance` records stored and verified?** `decide_merge_gate` requires `HumanAcceptance(accepted=True, project=..., head=..., authorized=True)` for manual merge of a `NOT_TESTED` revision, and `docs/design/a13-1-registration-trust-design.md` notes manual acceptance is a separate record per project and head; its storage and verification module are `UNKNOWN`.
