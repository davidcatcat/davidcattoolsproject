# A13.2 Design Note: Remote Mode Runner Options (#2793)

Status: design options note for A13.2 `remote` execution mode on external projects; Advisor ruling and piece plan added 2026-12-23 (see [section 5](#5-advisor-ruling-2026-12-23) and [section 6](#6-plan-of-the-code-pieces-2026-12-23)). Sections 1 to 4 remain as the pre-ruling record.
Tracking: [Issue #2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793).
Read-only sources inspected: `docs/design/a13-test-execution-modes.md`, `docs/design/a13-5-provider-inventory.md`, `tools/llmtool/ROADMAP.md`, `tools/llmtool/llmtool/evidence_binding.py`, and `tools/llmtool/llmtool/execution_mode.py`.
Scope rule: facts come only from the read files above; anything not established there is marked `UNKNOWN`. Code references name file and function only, without line anchors.

## 1. Context and current state

- **Mode definition (`docs/design/a13-test-execution-modes.md`, `tools/llmtool/llmtool/execution_mode.py`)**:
  - `execution_mode.py` · `EXECUTION_MODES` defines three automated execution modes: `'local'`, `'github'`, and `'remote'`.
  - `execution_mode.py` · `parse_execution_mode()` validates that a check names exactly one mode and rejects missing, multiple, or invalid values (including `TestProfile` runner kinds `'unittest'` and `'script'` from `tools/llmtool/llmtool/test_profile.py` · `TestProfile.kind_for` and `default_profile`).
  - `execution_mode.py` · `require_evidence_for_mode()` requires `can_produce_evidence is True` and otherwise raises `ExecutionModeError(EXECUTION_MODE_EVIDENCE_UNAVAILABLE)`.
  - `docs/design/a13-test-execution-modes.md` defines `remote` as a configured user-owned host where evidence comes from a runner on a host the user owns and has configured.
- **Evidence binding (`tools/llmtool/llmtool/evidence_binding.py`)**:
  - `evidence_binding.py` · `evidence_binding_status()` accepts one automated check's evidence only when `project`, `commit` (full 40-character hexadecimal object name via `_full_commit()`), `mode` (`MODES`), and `results` (a mapping from every configured test in `selection` to an outcome in `OUTCOMES`: `'PASS'`, `'FAIL'`, `'ERROR'`, `'SKIP'`) all match `expected`.
  - Both `execution_mode.py` and `evidence_binding.py` are pure modules with no file, Git, `gh`, or network access; `evidence_binding.py` is not called by any other module yet.
- **Current gap (`tools/llmtool/ROADMAP.md`, `docs/design/a13-5-provider-inventory.md`)**:
  - This repository continues `remote` on the existing Owner EC2 host (`docs/design/a13-5-provider-inventory.md` notes `developer_routes/__init__.py` · `remote_test_timeout()` at `1800` s default / `3600` s cap for EC2 remote tests; the EC2 remote-test implementation, transport, and configuration details are `UNKNOWN` in the read files).
  - For external projects, `tools/llmtool/ROADMAP.md` states that llmtool must not require Owner EC2, Owner paths, Owner credentials, VPN, or Owner infrastructure, and that A13.2/A13.5 must support explicitly configured remote runners (for example, when a target toolchain such as macOS/Xcode or Android lives on a different host from llmtool).
  - There is currently no `remote` runner implementation or configuration schema for external projects (`UNKNOWN` in the read files).

## 2. Invariants

Every `remote` runner option must preserve all three invariants from `docs/design/a13-test-execution-modes.md`, `tools/llmtool/ROADMAP.md`, `tools/llmtool/llmtool/execution_mode.py`, and `tools/llmtool/llmtool/evidence_binding.py`:

1. **No silent fallback**: Each automated check explicitly configures `'remote'` (`execution_mode.py` · `parse_execution_mode()`). Mode is never inferred from failure or environment. If the configured `remote` runner is unreachable, lacks a required target toolchain, or cannot produce valid evidence, the check fails (`execution_mode.py` · `require_evidence_for_mode()` raises `ExecutionModeError(EXECUTION_MODE_EVIDENCE_UNAVAILABLE)`); it never skips, falls back to `'local'` or `'github'`, or downgrades to `NOT_TESTED` or manual acceptance.
2. **No Owner infrastructure**: External-project `remote` execution must not require Owner EC2, Owner macOS/Linux hosts, Owner VPN, Owner credentials, Owner GitHub accounts, or a checkout of `davidcattoolsproject`. Any remote host or runner is user-owned and explicitly configured per project.
3. **No PASS without bound evidence**: Required `remote` evidence is accepted only when `evidence_binding.py` · `evidence_binding_status()` (and the conceptual binding in `docs/design/a13-test-execution-modes.md`) verifies all four bindings: `project`, full 40-character `commit`, `mode == 'remote'`, and per-test `results` matching `selection` with outcomes in `OUTCOMES`. Missing, mismatched, ambiguous, stale, or unverified evidence fails the check and blocks llmtool-mediated merge.

## 3. Candidate options

### Option A: User-owned SSH host (direct remote execution)

The user explicitly configures an SSH-accessible host they own (for example, a personal macOS/Xcode machine, Linux workstation, or user-owned cloud VM) as the `remote` runner for a check.

- **Trust and identity needs**:
  - Explicit user-approved host and project configuration; target repository content is untrusted and cannot authorize host access, execution, or network egress (`tools/llmtool/ROADMAP.md`).
  - Host identity verification and SSH user authentication (exact SSH transport and host-pinning mechanism `UNKNOWN` in the read files).
  - Remote checkout/worktree verification so the host runs only against the registered `project` and exact 40-character `commit` (`evidence_binding.py` · `_full_commit()`).
  - Per-project workspace/lease isolation on the remote host so concurrent or sequential projects do not collide (A13.3 in `tools/llmtool/ROADMAP.md`).
- **Bindable evidence**:
  - `project`: expected registered project/repository identity matched against the remote workspace/repo identity (remote verification mechanism `UNKNOWN`).
  - `commit`: full 40-character hex commit checked out and tested on the SSH host.
  - `mode`: `'remote'` recorded at check time.
  - `selection` and `results`: configured test names and per-test outcomes (`PASS`, `FAIL`, `ERROR`, `SKIP`) captured from the remote runner and checked by `evidence_binding.py` · `evidence_binding_status()`.
- **Credential isolation**:
  - SSH keys/credentials remain with the user (never in repository files, distributed artifacts, or logs).
  - The remote host must not receive Owner credentials, other projects' credentials, or llmtool AI provider keys unless explicitly required and isolated; untrusted repository code running on the host must not read host or cross-project credentials.
- **Failure modes**:
  - Host unreachable, SSH auth failure, or timeout: fails with `EXECUTION_MODE_EVIDENCE_UNAVAILABLE` (no fallback to `'local'` or `'github'`).
  - Missing target toolchain (e.g., missing Xcode or Android SDK): check fails rather than skipping.
  - Dirty/stale remote worktree or abbreviated/mismatched commit: `EVIDENCE_COMMIT_AMBIGUOUS`, `EVIDENCE_COMMIT_MISMATCH`, or `EVIDENCE_UNVERIFIED`.
  - Cross-project directory collision or wrong repository: `EVIDENCE_PROJECT_MISMATCH`.
  - Unparseable or incomplete test output: `EVIDENCE_SELECTION_MISMATCH`, `EVIDENCE_OUTCOME_INVALID`, or `EVIDENCE_UNVERIFIED`.

### Option B: Self-hosted CI runner (user-operated CI agent)

The user operates their own self-hosted CI runner (for example, a self-hosted GitHub Actions runner; `tools/llmtool/ROADMAP.md` notes GitLab CI/Jenkins as later adapter extensions rather than initial release blockers) and configures the check in `'remote'` mode to consume its run results.

- **Trust and identity needs**:
  - Explicit user configuration binding the check to the user-operated runner/CI provider; repository workflow files alone cannot grant trust or execution authority (`tools/llmtool/ROADMAP.md`).
  - User-owned CI/API credentials scoped to the user's repository (exact API/CLI integration `UNKNOWN` in the read files).
  - Verification that the run executed on the intended user-owned runner rather than a different environment, and that it checked out the exact pushed commit rather than a differing PR/merge ref (as noted for PR-trigger checkouts in `docs/design/a13-test-execution-modes.md`).
- **Bindable evidence**:
  - `project`: repository/project identity from the CI run metadata matched against expected `project`.
  - `commit`: full 40-character hex SHA attested by the CI run (`evidence_binding.py` · `_full_commit()`).
  - `mode`: `'remote'` recorded at check time (must stay distinct from `'github'` hosted CI so hosted and self-hosted runs are not silently substituted).
  - `selection` and `results`: configured test names and per-test outcomes (`PASS`, `FAIL`, `ERROR`, `SKIP`). Whether a CI provider exposes per-test outcomes or only job-level status depends on the CI adapter/report format (`UNKNOWN` in the read files).
- **Credential isolation**:
  - CI API tokens and runner registration secrets stay with the user/runner host, isolated per project and never logged or committed.
  - Untrusted repository code executing on the self-hosted runner must be isolated from llmtool's local credentials, other projects' secrets, and Owner infrastructure.
- **Failure modes**:
  - Runner offline, job queued/pending, or CI API unavailable: check fails/blocks merge (`EXECUTION_MODE_EVIDENCE_UNAVAILABLE`), with no fallback to `'local'` or hosted `'github'`.
  - CI checks out a PR/merge ref instead of the exact pushed commit: `EVIDENCE_COMMIT_MISMATCH` or `EVIDENCE_UNVERIFIED`.
  - Job-level-only CI status without per-test mapping to `selection`: `EVIDENCE_SELECTION_MISMATCH` or `EVIDENCE_UNVERIFIED`.
  - Confusion or substitution between `'github'` and `'remote'` modes: `EVIDENCE_MODE_MISMATCH`.
  - Missing required toolchain on the self-hosted runner: check fails rather than skipping.

### Option C: User-hosted remote test daemon / agent endpoint

The user runs a dedicated remote test-runner service on hardware they own (for example, a macOS/Xcode or Android build host) that accepts bounded test requests from llmtool and returns structured evidence.

- **Trust and identity needs**:
  - Explicit user configuration of the endpoint, transport trust, and per-project authorization (protocol and auth mechanism `UNKNOWN` in the read files); repository content cannot configure or authorize endpoints.
  - Mutual identity verification between llmtool and the remote service, plus strict binding to the registered `project` and exact 40-character `commit`.
- **Bindable evidence**:
  - `project`, full 40-character `commit`, `mode == 'remote'`, and `results` (per-test `OUTCOMES` for every item in `selection`) returned directly in a structured payload matching `evidence_binding.py` · `evidence_binding_status()`.
  - Acceptance depends on whether the accepting side can verify that the daemon checked out and ran `commit` for `project` rather than trusting an unverified claim (attestation mechanism `UNKNOWN` in the read files).
- **Credential isolation**:
  - Endpoint auth credentials remain in user-only config/environment, never in repo files, distributed artifacts, or logs.
  - The daemon isolates workspaces, caches, and credentials per project (A13.3) and has no access to Owner infrastructure or llmtool's AI provider keys.
- **Failure modes**:
  - Endpoint unreachable, auth failure, or timeout: `EXECUTION_MODE_EVIDENCE_UNAVAILABLE`, no silent fallback.
  - Stale daemon cache or workspace running an older commit: `EVIDENCE_COMMIT_MISMATCH` or `EVIDENCE_UNVERIFIED`.
  - Cross-project workspace or evidence leakage on a shared daemon: `EVIDENCE_PROJECT_MISMATCH`.
  - Malformed or incomplete evidence payload: `EVIDENCE_ARGUMENT_INVALID`, `EVIDENCE_OUTCOME_INVALID`, or `EVIDENCE_UNVERIFIED`.

## 4. Questions for a ruling

1. Which `remote` runner option(s) should A13.2/A13.5 support first (Option A user-owned SSH host, Option B self-hosted CI runner, Option C user-hosted remote test daemon, or a specific subset)?
2. For Option B, should a self-hosted GitHub Actions runner be classified under `'remote'` (user-owned host) or `'github'` (hosted CI), and how should mode provenance be verified so `evidence_binding.py` · `evidence_binding_status()` enforces `'remote'` without cross-mode substitution?
3. What minimum trust and verification bar is required so `evidence_binding.py` · `evidence_binding_status()` does not reject remote evidence as `EVIDENCE_UNVERIFIED` (e.g., transport auth + runner-reported metadata vs. signed/independent attestation)?
4. When a remote runner (especially CI-based options) reports only job- or suite-level status, must the adapter extract per-test `OUTCOMES` for every item in `selection`, or may a check configure a single suite/command name as its `selection` entry?
5. Where should user `remote` host/runner configuration and credentials live, and how should Owner EC2 `remote-test` configuration (whose implementation is `UNKNOWN` here) be separated from external-project `remote` configuration?
6. What workspace isolation, lease/concurrency, and cleanup guarantees are required when multiple registered projects (A13.3) target the same user-owned remote host?

## 5. Advisor ruling (2026-12-23)

Where it differs from sections 1 to 4 above, this section applies. Because run R3 of the [2026-12-12 requirements inventory](a13-requirements-inventory-20261212.md) needs a `remote` test back end, the Advisor has ruled on all six questions in section 4:

1. **First and only `remote` runner (Question 1):** A host that the user owns and reaches over SSH (Option A) is the first and only `remote` runner. A user-hosted daemon (Option C) and other CI systems (Option B) are not part of the first release.
2. **Self-hosted GitHub Actions runners (Question 2):** A runner that the user registered with GitHub Actions is the mode `github`, because its result is read from GitHub at the exact head (`tools/llmtool/llmtool/github_check_result.py` · `check_result()` and `tools/llmtool/llmtool/github_check_gate.py` · `build_required_check_evidence()`); it never counts as `remote`.
3. **Trust bar for `remote` results (Question 3):** llmtool itself starts the run over the user's own SSH connection, has the host prepare exactly the full 40-character commit, and takes the result only from the answer to this same call. No signature is asked for, and the user's host is trusted by the user.
4. **Selection and per-check outcome (Question 4):** One declared check is one entry of the `selection`, passed or failed by the exit code of its command, as with a `local` check (`tools/llmtool/llmtool/local_check_gate.py` · `build_required_check_evidence()`). Single test names are not read.
5. **Where configuration and credentials live (Question 5):** The project's trust document (`tools/llmtool/llmtool/project_checks.py` · `validate_project_checks()`) names only `mode` (`'remote'`) and `command`. Which host is used, and where the project's repository lies on it (`repo_path`), is set by the user in a file of the user's own settings, per project, and names a place of kind `ssh` from the user's place catalogue (`tools/llmtool/llmtool/place_catalogue.py` · `read_place_catalogue()`). No host of llmtool's Owner is ever a default, and SSH keys stay where the user's `ssh` keeps them.
6. **Workspace isolation, cleanup, and execution privilege (Question 6):** Each run gets its own fresh private directory on the host, which is taken away afterwards (the pattern in `tools/llmtool/llmtool/remote_run_dir.py` · `prepare()` and `remove()`). Two projects share a host without sharing a directory, and the command runs as the login user without a further shield (no `sudo`, `su`, or root).

**Refusal with no fallback:** Without a per-project remote setting, or when the configured `ssh` host is not reached, the check is refused (`tools/llmtool/llmtool/execution_mode.py` · `require_evidence_for_mode()` raises `ExecutionModeError(EXECUTION_MODE_EVIDENCE_UNAVAILABLE)`) and never runs on another host, on the own machine (`local`), or on GitHub (`github`) instead.

## 6. Plan of the code pieces (2026-12-23)

Where it differs from sections 1 to 4 above, this section applies.

### Reuse of `local` run and store functions vs. `local`-only boundaries

- **Already mode-general (support `'remote'`):**
  - `tools/llmtool/llmtool/project_checks.py` · `validate_project_checks()` already validates `mode == 'remote'` with `command` (non-empty list of non-empty strings) and `github_check is None`.
  - `tools/llmtool/llmtool/execution_mode.py` · `parse_execution_mode()` and `require_evidence_for_mode()` already accept `'remote'`.
  - `tools/llmtool/llmtool/evidence_binding.py` · `evidence_binding_status()` already accepts `'remote'`.
  - `tools/llmtool/llmtool/merge_gate_decision.py` · `decide_merge_gate()`, `_validate_configured_checks()`, and `_check_single_required_check()` already accept `'remote'`.
  - `tools/llmtool/llmtool/project_merge_gate.py` · `_configured_checks()` already builds `ConfiguredCheck(name=check.name, mode=check.mode, tests=(check.name,))` for non-`github` checks.
- **Currently `local`-only (cannot run or store `remote` checks unchanged):**
  - `tools/llmtool/llmtool/task_advance.py` · `_declared_checks()` refuses any `remote` check (`if any(check.mode == 'remote' for check in result.checks): return None`).
  - `tools/llmtool/llmtool/project_check_step.py` · `publish_checks()` filters `check.mode == 'local'`, refuses any check with `check.mode not in ('local', 'github')`, and runs via `run_project_local_check()`.
  - `tools/llmtool/llmtool/project_local_checks_run.py` · `run_project_local_checks()` skips `check.mode != 'local'`, invokes `selfdev_local_check.run_selfdev_local_check` by default, and requires `LocalCheckResult`.
  - `tools/llmtool/llmtool/local_check_runner.py` · `run_local_check()` and `LocalCheckResult` hardcode `execution_mode='local'` and run locally via `subprocess.Popen`.
  - `tools/llmtool/llmtool/project_check_store.py` · `outcome_from_result()` requires `LocalCheckResult` with `execution_mode == 'local'`. (`claim_project_check_record()`, `save_project_check_outcome()`, `save_project_check_refusal()`, `save_project_check_decision()`, and `load_project_check_record()` store check names and outcomes without checking mode, so `remote` outcomes can use the same record format if `outcome_from_result()` or `save_project_check_outcome()` is wired for `remote` results.)
  - `tools/llmtool/llmtool/local_check_gate.py` · `build_required_check_evidence()` and `_map_local_result()` require `configured_check.mode == 'local'` and `LocalCheckResult` with `execution_mode == 'local'`.
  - `tools/llmtool/llmtool/check_evidence_assembly.py` · `_assemble()` and `DECIDED_KINDS` accept only `'github'` and `'local'`, refusing `'remote'` with `CHECK_EVIDENCE_KIND_UNDECIDED`.
  - `tools/llmtool/llmtool/project_merge_decision.py` · `decide_project_task_merge()` matches `record.checks` only against `local` check names and passes `local_results` built with `_stored_pass()` (`LocalCheckResult`).

### How a project with `local`, `remote`, and `github` checks together is decided

1. At validation (`project_checks.py` · `validate_project_checks()`), every check in `checks` is required (`required=True`) and keeps its own explicit mode (`local`, `remote`, or `github`).
2. At publish (`task_advance.py` · `_require_project_checks()` -> `project_check_step.py` · `publish_checks()`), `local` and `remote` checks are executed for the exact `head` and their outcomes (`PASS`, `FAIL`, `NOT_FINISHED`, `REFUSED`) and overall decision are stored in `project_check_store.py` keyed by `(project, task, head, trust_digest)`. `github` checks are not executed by llmtool at publish.
3. At merge (`project_merge_decision.py` · `decide_project_task_merge()` -> `project_merge_gate.py` · `decide_project_merge()` -> `check_evidence_assembly.py` · `assemble_check_evidence()` -> `merge_gate_decision.py` · `decide_merge_gate()` or `_automatic_without_review()`), `project_merge_gate.py` · `_configured_checks()` places every check in configured order, `read_check_result()` reads `github` checks at `head`, `project_check_store.py` supplies stored `local` and `remote` outcomes, and `assemble_check_evidence()` builds one `RequiredCheckEvidence` per configured check. The merge is allowed only when **every** configured check (`local`, `remote`, and `github`) has `state == 'passed'`, matching `project`, `head`, `recorded_mode`, and `selected_tests`; any failed, missing, pending, stale, or mismatched check refuses the merge with no cross-mode fallback.

### Ordered pieces

1. **Piece 1 (in work as a Task of its own; not merged):** `tools/llmtool/llmtool/remote_check_runner.py`, a module that runs one command at one commit over SSH and is called by nothing yet.
2. **User's setting and its reader:**
   - **Outcome:** Per-user, per-project setting naming an `ssh` place in `places.json` (`place_catalogue.py`), and a reader that refuses when the setting is missing, malformed, or names a non-`ssh` or absent place, with no fallback.
   - **Files and functions:** New per-user setting/reader module (`UNKNOWN` name until designed); reads `places.json` via `place_catalogue.py` · `read_place_catalogue()` and `check_catalogue_readonly()`; user-config planning via `user_config_places_plan.py` · `plan_extra_files()`.
   - **Tests pinning present refusal:** `UNKNOWN` (test files not in read scope).
   - **Waits for:** Nothing (`place_catalogue.py` is on `main`).
   - **Sensitive path (`tools/llmtool/sensitive-paths.json`):** `place_catalogue.py` and `user_config_places_plan.py` are not in `sensitive-paths.json`; whether the new module is added is `UNKNOWN`.
3. **Step that runs declared `remote` checks and stores their results:**
   - **Outcome:** Run each declared `remote` check at `head` over SSH via Piece 1 using the user's per-project `ssh` place from Piece 2, and store per-check outcomes and overall decision for `(project, task, head, trust_digest)`. Missing setting or unreachable host refuses with no fallback.
   - **Files and functions:** `project_check_step.py` (`publish_checks()`), `project_check_store.py` (`outcome_from_result()`, `save_project_check_outcome()`, `save_project_check_refusal()`, `save_project_check_decision()`, `claim_project_check_record()`), and a new remote check step/runner helper (`UNKNOWN` name; analogous to `project_local_checks_run.py` · `run_project_local_checks()`).
   - **Tests pinning present refusal:** `UNKNOWN` (test files not in read scope).
   - **Waits for:** Piece 1 (`remote_check_runner.py`) and Piece 2 (user's setting and reader).
   - **Sensitive path (`tools/llmtool/sensitive-paths.json`):** `project_check_step.py` and `project_check_store.py` are not in `sensitive-paths.json`. (`remote_run_dir.py` is in `sensitive-paths.json` if touched.)
4. **Merge decision reading stored `remote` results:**
   - **Outcome:** Build `RequiredCheckEvidence` for `mode == 'remote'` checked with `evidence_binding.py` · `evidence_binding_status()`, and read stored `remote` check results from `project_check_store.py` at merge alongside `local` and `github` checks.
   - **Files and functions:** New `remote` check gate module (`UNKNOWN` name; analogous to `local_check_gate.py` · `build_required_check_evidence()`), `check_evidence_assembly.py` (`DECIDED_KINDS`, `_BUILDERS`, `_assemble()`), `project_merge_gate.py` (`decide_project_merge()`, `_decide()`), and `project_merge_decision.py` (`decide_project_task_merge()`).
   - **Tests pinning present refusal:** `UNKNOWN` (test files not in read scope).
   - **Waits for:** Piece 3 (stored `remote` check results).
   - **Sensitive path (`tools/llmtool/sensitive-paths.json`):** `tools/llmtool/llmtool/project_merge_decision.py` is in `sensitive-paths.json` (`exact`). `check_evidence_assembly.py` and `project_merge_gate.py` are not.
5. **End of the refusal in the advance command:**
   - **Outcome:** Remove the `remote`-check refusal in `task_advance.py` so declared `remote` checks run on publish and are evaluated at merge.
   - **Files and functions:** `task_advance.py` (`_declared_checks()`, `_require_project_checks()`, `_advance_project_merge()`).
   - **Tests pinning present refusal:** `UNKNOWN` (test files not in read scope).
   - **Waits for:** Piece 3 and Piece 4.
   - **Sensitive path (`tools/llmtool/sensitive-paths.json`):** `tools/llmtool/llmtool/task_advance.py` is in `sensitive-paths.json` (`exact`).
6. **Setup and doctor:**
   - **Outcome:** Plan/validate the per-project `remote` place setting in setup, and report read-only readiness of configured `ssh` remote test places in doctor without falling back.
   - **Files and functions:** `setup_plan.py` (`build_setup_plan()`, `_user_config_step()`), `user_config_places_plan.py` (`plan_extra_files()`), and `doctor.py` (`collect_doctor_components()`, `readiness()`, `_check_project_registry()`). (CLI setup modules not in read scope: `UNKNOWN`.)
   - **Tests pinning present refusal:** `UNKNOWN` (test files not in read scope).
   - **Waits for:** Piece 2 and Piece 5.
   - **Sensitive path (`tools/llmtool/sensitive-paths.json`):** `setup_plan.py`, `user_config_places_plan.py`, and `doctor.py` are not in `sensitive-paths.json`.
7. **Guide for users:**
   - **Outcome:** Document configuring `remote` checks (`mode: "remote"`, `command`), `ssh` places in `places.json`, per-project binding in user settings, `llmtool doctor` verification, fresh-directory login-user execution without a further shield, and refusal with no fallback when setting or host is missing.
   - **Files and functions:** New user guide under `docs/guides/` (exact filename `UNKNOWN`).
   - **Tests pinning present refusal:** `UNKNOWN` (test files not in read scope).
   - **Waits for:** Piece 5 and Piece 6.
   - **Sensitive path (`tools/llmtool/sensitive-paths.json`):** `docs/guides/**` is not in `sensitive-paths.json`.

## Correction of the plan, 2026-12-23

Piece 3 of section 6 is corrected: remote checks do not run with the local checks before the push. Local checks still run before the push as now. Remote checks run after the pull request has the exact commit and before the merge, because the user's host takes the commit from the repository on GitHub (`tools/llmtool/llmtool/remote_run_dir.py` · `prepare()`), so it can only have a commit that is already pushed.

`tools/llmtool/llmtool/project_remote_checks.py` · `run_project_remote_checks()` runs each declared `remote` check in declaration order at that exact commit through `tools/llmtool/llmtool/remote_check_runner.py` · `run_remote_check()`, using the host and repository path from `tools/llmtool/llmtool/remote_check_setting.py` · `read_remote_check_setting()`. Their results have a record of their own in `tools/llmtool/llmtool/project_check_store.py` beside the record of the local checks, bound to the project, Task, exact commit and trust digest; the record of the local checks keeps its name, form and meaning. A passing, failed or timed-out check is final for that commit, and the first check that does not pass stops the row. A setting that is missing or refuses, an unreachable host or an unusable answer refuses with the refusing module's fixed code, counts nothing as passed, and may be tried again; no other host, the own machine or GitHub stands in. The merge decision has to read both records, the record of the local checks and the record of the remote checks, before it allows the merge.
