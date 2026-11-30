# A13.2 Design Note: Remote Mode Runner Options (#2793)

Status: design options note for A13.2 `remote` execution mode on external projects. Docs only; no option is selected and no code is proposed.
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
