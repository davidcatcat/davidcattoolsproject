# A13 Project Tests and Data Category (`data_class`): Inventory and Proposal

- **Status:** Inventory and design proposal only (decides nothing; changes no code or setting).
- **Pinned `main` SHA:** `27dc515fa5215d96bbfe8ddeb0aa778d604d7b02`
- **How to read this note:** Every factual claim about `main` is marked **Read in code** (directly observed in the files listed in the Task `read_paths` at `source_sha`). Proposals, trade-offs, options, recommendations, and package cuts are marked **Writer's reasoning**.

---

## 1. Verification of Facts 1–4 Against `main`

### Fact 1 — Project worktrees, lifecycle, and gaps (**Read in code**)

- **Verified:** A registered project is a separate repository validated by [project_trust_schema.py](../../tools/llmtool/llmtool/project_trust_schema.py) (`validate_project_trust`), requiring `schema_version == 1`, `project_id`, `repository_identity`, `root_identity`, `canonical_root`, `workspace_root`, `tasks_root`, `repository`, `target_branch`, `github_identity`, `permissions`, `ci_trust`, `checks`, and `tools`.
- **Verified:** [d6_worktree_lifecycle.py](../../tools/llmtool/scripts/d6_worktree_lifecycle.py) implements `--project <key>` (`_selected_project`, `_load_project_trust`, `_refuse_own_repository`, `_verify_project_origin`, `_refuse_project_environment`, `_treeguard_create`), recording `llmtool_environment: 'NONE_PROJECT_WORKTREE'` and `retention_paths: []`, and refusing `--resume-task-id` and `--execute-approved-lifecycle` for project worktrees (also documented in [worktree-lifecycle.md](../../.claude/skills/safe-git/worktree-lifecycle.md)).
- **Verified:** Task-record project binding is implemented in [task_project_binding.py](../../tools/llmtool/llmtool/task_project_binding.py) (`resolve_task_project_binding`), and Developer worktree validation / bootstrap bypass is implemented in [task_submission_cli.py](../../tools/llmtool/llmtool/task_submission_cli.py) (`_project_worktree`, `_recover_direct_child_dispatch`, and `run_task_codex_delegate` skipping `_bootstrap_registered_d6` when `project_worktree` is true).
- **Verified:** AI Debug supports projects in [high_debug.py](../../tools/llmtool/llmtool/high_debug.py) (`run_high_debug` reads `os.environ.get(PROJECT_ENV)`, validates `registration.project_id == selected_project` and `project_git_reads_safe`, and passes `project=project` to `_create_d6`).
- **Correction / Gaps found on `main`:**
  1. **Reviewer D6 creation:** [review_dispatch.py](../../tools/llmtool/llmtool/review_dispatch.py) (`_create_d6`) invokes `d6_worktree_lifecycle.py` with `--repo-root str(repo_root)` and does **not** pass `--project`; `dispatch_review` does not read `PROJECT_ENV` or `task['project_id']` for D6 creation.
  2. **Advance / publish / merge:** [task_advance.py](../../tools/llmtool/llmtool/task_advance.py) `_publish_task` calls `_record_d6_result` (which calls `d6_worktree_lifecycle.record_result` without a project selector), `_publish_created_pr` hardcodes `--base main` instead of `target_branch`, and `_merge_main_gate` hardcodes `branches/main`.
  3. **Rules loading:** [own_repository_rules.py](../../tools/llmtool/llmtool/own_repository_rules.py) (`resolve_rules_main`) intentionally reads `load_own_repository_trust()` (llmtool's own `main` rules on GitHub) even when `LLMTOOL_PROJECT` is set.

### Fact 2 — Test selection and remote testing (**Read in code**)

- **Verified:** [test_selection.py](../../tools/llmtool/llmtool/test_selection.py) (`select_test_plan`) hardcodes `_LLMTOOL_CWD = "tools/llmtool"`, `_L0_COMMAND = ("make", "syntax")`, `_L3_COMMAND = ("make", "check")`, `_TEST_ROOT = "tools/llmtool/tests/"`, `IMPACT_TEST_MAP`, `HIGH_RISK_PREFIXES`, and `HIGH_RISK_FILES` (all llmtool paths), and sets `executes_tests: False` and `pipeline_integrated: False`.
- **Verified:** [test_place_selection.py](../../tools/llmtool/llmtool/test_place_selection.py) (`read`, `Selection`) reads `settings_migration.read_new_settings` for `exact_head` places (`ssh`, `ci`, `local`) and hardcodes `migration.WORKFLOW` for `ci`.
- **Verified:** [remote_test.py](../../tools/llmtool/llmtool/remote_test.py) loads `remote_test_part1` through `remote_test_part4` for llmtool's remote test execution.
- **Verified:** [task_submission_cli.py](../../tools/llmtool/llmtool/task_submission_cli.py) (`_remote_task_test_paths`, `_remote_receipt_test_policy`, `_direct_result_tests`, `run_task_complete`) and [task_advance.py](../../tools/llmtool/llmtool/task_advance.py) (`_pinned_test_modules_for_repo`, `_pr_changed_test_modules`, `_pr_docs_only`, `_run_remote_test`, `RUN_REMOTE_TEST`) assume `tools/llmtool/tests/test_*.py`, `TestProfile`, `ci_path_classes`, and `MAC_CI_PR_PATHS`.

### Fact 3 — Data category (`data_class`) and provider egress (**Read in code**)

- **Verified with precision:** [gw_agent_wiring.py](../../tools/llmtool/llmtool/gw_agent_wiring.py) (`plan_run`, `_plan_resumed_run`) requires a non-empty `data_class` string for the `gw-agent` route and enforces equality on resume.
- **Verified:** [review_authority.py](../../tools/llmtool/llmtool/review_authority.py) (`ProviderRoutePolicy`) and [task_review.py](../../tools/llmtool/llmtool/task_review.py) (`run_review`) define `data_classes = ('DIFF', 'REVIEW_METADATA', 'SOURCE')` / `('SOURCE', 'DIFF', 'REVIEW_METADATA')` on Host-only / `UnavailableReviewAuthority` structures that are not wired into `review_dispatch.py`.
- **Verified:** [project_trust_schema.py](../../tools/llmtool/llmtool/project_trust_schema.py) (`_TOP_LEVEL_KEYS`) has **no** `data_class` or `allowed_providers` field. Neither [review_dispatch.py](../../tools/llmtool/llmtool/review_dispatch.py), [high_debug.py](../../tools/llmtool/llmtool/high_debug.py) (`run_high_debug`), nor non-`gw-agent` Developer routes in [task_submission_cli.py](../../tools/llmtool/llmtool/task_submission_cli.py) read a project `data_class` or allowed-provider setting.

### Fact 4 — Existing `project_*` modules (**Read in code**)

- [project_trust_schema.py](../../tools/llmtool/llmtool/project_trust_schema.py) (`validate_project_trust`): validates the full project trust JSON schema, including `target_branch`, `permissions` (`worktree_write`, `branch_push`, `pull_request_write`, `issue_write`, `merge`), `ci_trust`, and `checks`.
- [project_active_selection.py](../../tools/llmtool/llmtool/project_active_selection.py) (`load_selected`): loads the selected `ProjectTrustConfig` by project key.
- [project_checks.py](../../tools/llmtool/llmtool/project_checks.py) (`validate_project_checks`): validates `checks` entries. An empty list `[]` is valid and represents `NOT_TESTED`. Each non-empty entry has `name`, `mode` (`'local'`, `'remote'`, or `'github'`), `command` (for `local`/`remote`), `github_check` (for `github`, required to be covered by `ci_trust` workflows' `code_check` or `docs_check`), and `required` (defaults to `True`).
- [project_local_checks_run.py](../../tools/llmtool/llmtool/project_local_checks_run.py) (`run_project_local_checks`): runs each `local`-mode check on a clean export via `selfdev_local_check.run_selfdev_local_check` and persists results via `local_check_result_store.save_local_check_result`, skipping `remote` and `github`. **Nothing calls this module yet.**
- [project_merge_gate.py](../../tools/llmtool/llmtool/project_merge_gate.py) (`decide_project_merge`): plans `github` checks (`plan_github_checks`), reads GitHub check results (`read_check_result`), assembles check evidence (`assemble_check_evidence`), and calls `decide_merge_gate`. `remote`-mode checks have no runner on `main` and fail closed. **Nothing calls this module yet.**
- [project_policy_gate.py](../../tools/llmtool/llmtool/project_policy_gate.py) (`require_operation_permission`, `require_target_branch`): enforces `permissions.<op>` and target branch equality. **Not yet wired into `task_advance.py`.**
- [project_policy_unconfigured.py](../../tools/llmtool/llmtool/project_policy_unconfigured.py) (`check_project_policy_configured`): checks whether a project has configured checks/policy for CI evidence or approval refs. **Not yet wired into `task_advance.py`.**

---

## 2. Part 1 — Tests of a Project

### 2.1 Step-by-step behaviour on `main` (Developer result to ready-to-merge) (**Read in code**)

When a Task belongs to a registered project, the steps from Developer result to ready-to-merge behave on `main` as follows:

1. **Direct Developer Result Verification — `run_task_direct_result_event` ([task_submission_cli.py](../../tools/llmtool/llmtool/task_submission_cli.py))**
   - Calls `_direct_result_tests(task, evidence, result, developer)`.
   - Unless `evidence['test_policy'] == 'REMOTE_RECEIPT'`, it calls `task_completion.run_bounded_worktree_tests(...)`.
   - `_remote_receipt_test_policy` calls `_remote_task_test_paths(task, read_paths=developer['read_paths'])`, which only accepts `tools/llmtool/tests/test_*.py` paths. For any project repo, `_remote_task_test_paths` returns `()`, so `test_policy` defaults to `'LOCAL'` and `run_bounded_worktree_tests` runs llmtool-shaped worktree tests against the project worktree.

2. **Task Completion — `run_task_complete` ([task_submission_cli.py](../../tools/llmtool/llmtool/task_submission_cli.py))**
   - If `remote_receipt_route` (Claude route or `REMOTE_RECEIPT`), calls `_docs_only_completion_tests` or `_remote_task_test_paths` + `_matching_remote_test_receipt`; otherwise calls `task_completion.run_bounded_tests(...)`. None of these read `ProjectTrustConfig.checks` or call `run_project_local_checks`.
   - For PR/CI evidence, calls `task_completion.collect_github_evidence(...)` (or `formal_review_setting.no_review_evidence(...)` when formal review is disabled), using llmtool's CI rules rather than `project_merge_gate.decide_project_merge`.

3. **Publish PR — `_publish_task` ([task_advance.py](../../tools/llmtool/llmtool/task_advance.py))**
   - Calls `_record_d6_result` -> `d6_worktree_lifecycle.record_result` without passing a project selector.
   - Screens commits via `developer_diff_screen.developer_diff_sensitive` (content-based, works for any repo) and checks `task_paths` against `guidance_refresh.GUIDANCE_FILES` (llmtool paths).
   - Pushes to `origin` `refs/heads/{branch}` and calls `_publish_created_pr`, which hardcodes `--base main` rather than reading `ProjectTrustConfig.target_branch` or `project_policy_gate.require_operation_permission`.

4. **Exact-head Test Step — `RUN_REMOTE_TEST` / `_run_remote_test` ([task_advance.py](../../tools/llmtool/llmtool/task_advance.py))**
   - Uses `_pinned_test_modules_for_repo`, `_pr_changed_test_modules`, and `_pr_docs_only`, which rely on `_admission_test_profile` (`test_profile.default_profile()`) and `_ci_path_classes().classify_path` (both llmtool-specific).
   - Reads `test_place_selection.read()` and invokes `remote_test.run_remote_test` / `task_submission_cli.run_task_remote_test` with `ref=f'refs/pull/{number}/head'`. On `main`, this runs llmtool's own remote test environment, not a project's declared `checks`.

5. **Pre-review CI Gate & Review Dispatch — `_review_ci_gate` / `DISPATCH_REVIEW` ([task_advance.py](../../tools/llmtool/llmtool/task_advance.py)) & `dispatch_review` ([review_dispatch.py](../../tools/llmtool/llmtool/review_dispatch.py))**
   - `_review_ci_gate` checks `_required_linux_checks` (`_ci_path_classes().linux_flags` + `ci_profile`) and `_check_workflow_runs` against hardcoded llmtool workflow/path rules.
   - `dispatch_review` runs `_head_passes_test_gate` -> `_head_passes_test_gate_with` (calling `task_advance` helpers) and creates the Reviewer D6 via `_create_d6` without passing `--project`.

6. **Merge Gate — `_merge_once` / `_merge_checks` ([task_advance.py](../../tools/llmtool/llmtool/task_advance.py))**
   - Evaluates `_resolve_ci_profile`, `_required_linux_checks`, `_mac_ci_runs` (hardcoded `MAC_CI_PR_PATHS`), `_owner_acceptance_required` (hardcoded TUI paths), `_merge_main_gate` (hardcoded `branches/main`), and `merge_import_gate.check`.
   - Does **not** call `project_merge_gate.decide_project_merge`, `project_policy_gate.require_operation_permission`, `project_policy_gate.require_target_branch`, or `project_policy_unconfigured.check_project_policy_configured`.

---

### 2.2 What a project must declare for its own tests (**Read in code** + **Writer's reasoning**)

- **Read in code:** [project_checks.py](../../tools/llmtool/llmtool/project_checks.py) (`validate_project_checks`) and [project_trust_schema.py](../../tools/llmtool/llmtool/project_trust_schema.py) (`validate_project_trust`) already define the declaration surface:
  - `target_branch`: branch PRs target and merge into.
  - `permissions`: `worktree_write`, `branch_push`, `pull_request_write`, `issue_write`, `merge`.
  - `ci_trust`: GitHub workflow trust config covering `code_check` / `docs_check` workflow names.
  - `checks`: list of `{name, mode, command | github_check, required}` entries (or `[]` when `NOT_TESTED` is explicit).

---

### 2.3 Options for Project Tests (**Writer's reasoning**)

#### Option T1 (Recommended): Wire `project_local_checks_run` + `project_merge_gate` for project Tasks

- **How it works:**
  - For a Task bound to a registered project (`task['project_id']` / `ProjectTrustConfig`), skip llmtool's `test_selection.py`, `TestProfile`, `ci_path_classes`, `MAC_CI_PR_PATHS`, and `remote_test.py`.
  - Run `mode == 'local'` checks from `ProjectTrustConfig.checks` via [project_local_checks_run.py](../../tools/llmtool/llmtool/project_local_checks_run.py) (`run_project_local_checks`) on a clean Git export of the project's worktree/head during completion / exact-head testing.
  - Evaluate `mode == 'github'` checks (and assembled local check results, or `NOT_TESTED` when `checks == []`) via [project_merge_gate.py](../../tools/llmtool/llmtool/project_merge_gate.py) (`decide_project_merge`) at `_review_ci_gate` and `_merge_checks`. Keep `mode == 'remote'` fail-closed until a project remote runner is built.
- **Changes by file and function:**
  - `task_submission_cli.py`: `_direct_result_tests`, `run_task_complete` (route project Tasks to `run_project_local_checks` for `local` checks instead of `run_bounded_worktree_tests` / `run_bounded_tests` / `_remote_task_test_paths`).
  - `task_advance.py`: `_publish_task` (pass project to `_record_d6_result` and use `target_branch` in `_publish_created_pr`), `RUN_REMOTE_TEST` / `_run_remote_test` (run `run_project_local_checks` or skip remote llmtool test when no `local` check exists), `_review_ci_gate`, `_merge_checks`, and `_merge_once` (call `project_policy_unconfigured.check_project_policy_configured`, `project_policy_gate.require_operation_permission` / `require_target_branch`, and `project_merge_gate.decide_project_merge`).
  - `review_dispatch.py`: `_create_d6` (pass `--project`), `_head_passes_test_gate_with` (accept project local check receipts / `NOT_TESTED` instead of llmtool `TestProfile` modules).
- **Safety and execution location:**
  - `run_project_local_checks` executes `local` commands on a **clean Git export** on the Mac (not inside the live D6 worktree and not on llmtool's remote EC2 host), matching `selfdev_local_check`. Because project repositories can contain arbitrary build/test scripts, only `checks` declared in the Owner-trusted `ProjectTrustConfig` (never untrusted PR files) are executed, and `remote` checks remain fail-closed.

#### Option T2: No llmtool-run tests for projects; project's own GitHub CI is the only test gate

- **How it works:**
  - Bypass all llmtool local and remote test runners (`run_bounded_worktree_tests`, `run_bounded_tests`, `RUN_REMOTE_TEST`) whenever `project_id` is set.
  - Require `checks` to contain only `mode == 'github'` entries (or `[]` for `NOT_TESTED`), and gate PR review/merge solely on GitHub check-runs via `project_merge_gate.decide_project_merge` and `ci_trust`.
- **Changes by file and function:**
  - `task_submission_cli.py`: `_direct_result_tests`, `run_task_complete` (record `NOT_APPLICABLE_PROJECT_CI_ONLY` / skip local test execution).
  - `task_advance.py`: `RUN_REMOTE_TEST` (skip for project Tasks), `_review_ci_gate` and `_merge_checks` (call `project_merge_gate.decide_project_merge` and `project_policy_gate`).
  - `project_checks.py` / `project_local_checks_run.py`: `local` checks remain unused (or rejected).
- **Safety and execution location:**
  - Zero project test code runs on the Mac; all tests execute in the project's own GitHub Actions / CI runners. However, it cannot catch failures locally before pushing a PR and leaves `project_local_checks_run.py` dead code.

- **Recommendation (**Writer's reasoning**):** **Option T1.** `project_local_checks_run.py` and `project_merge_gate.py` are already implemented and tested on `main` for this exact split (`local` on clean export + `github` via `ci_trust`), and projects with no local checks (`checks: []` or `github`-only) automatically get Option T2 behaviour under T1.

---

## 3. Part 2 — Data Category (`data_class`) of a Project's Code

### 3.1 Every place project code or diff leaves the machine for a provider (**Read in code**)

1. **Developer routes — [task_submission_cli.py](../../tools/llmtool/llmtool/task_submission_cli.py)**
   - **`gw-agent`** (`run_task_gw_agent_delegate` -> [gw_agent_wiring.py](../../tools/llmtool/llmtool/gw_agent_wiring.py) `plan_run`, `_plan_resumed_run`): Requires a non-empty `data_class` string on CLI dispatch and binds it across resumes. Sends context/code to the home LLM API Agent Gateway.
   - **`codex`** (`run_task_codex_delegate` and text `codex` in `run_task_delegate`), **`claude`** (`run_task_claude_delegate`), **`opencode`** (`run_task_opencode_delegate`), **`agy`** (`run_task_agy_delegate`): Send prompt + read-only/D6 repo access to external model providers. Checked by `worker_dispatch` (worker authorization) and `developer_diff_screen.developer_diff_sensitive` (credential/secret patterns), **not** by any per-project `data_class` or allowed-provider check.

2. **Formal & Security Reviewer + Dispute Arbiter — [review_dispatch.py](../../tools/llmtool/llmtool/review_dispatch.py)**
   - `dispatch_review` (`_dispatch_codex`, `_dispatch_agy`, `_dispatch_claude_security`, and Claude formal review) and `dispatch_arbiter`: Send review prompt, diff (`_security_diff_section`), and read-only D6 repo access to `codex-reviewer`, `claude-reviewer`, or `agy-reviewer`.
   - `dispatch_review` checks `worker_dispatch` (`_policy`) and `reviewer_setting`, **not** any project `data_class` or allowed-provider policy. ([review_authority.py](../../tools/llmtool/llmtool/review_authority.py) and [task_review.py](../../tools/llmtool/llmtool/task_review.py) carry `data_classes = ('DIFF', 'REVIEW_METADATA', 'SOURCE')` on unwired Host-only structures.)

3. **AI Debug — [high_debug.py](../../tools/llmtool/llmtool/high_debug.py)**
   - `run_high_debug`: Invokes `_run_codex` or `_run_claude` with `cwd=diagnosis_root` (read-only access to the project D6). Does **not** read or enforce any `data_class` or allowed-provider setting.

---

### 3.2 Options for Per-Project `data_class` / Allowed-Provider Declaration (**Writer's reasoning**)

#### Option D1 (Recommended): `data_class` + `allowed_providers` in `project_trust_schema.py`, enforced at all egress gates

- **How it works:**
  - Add `data_class` (e.g. `PUBLIC`, `INTERNAL`, `RESTRICTED`, `LOCAL_ONLY`) and `allowed_providers` (explicit list of permitted route/provider families, e.g. `['gw-agent']` or `['claude', 'codex', 'agy', 'opencode', 'gw-agent']`) to [project_trust_schema.py](../../tools/llmtool/llmtool/project_trust_schema.py) (`_TOP_LEVEL_KEYS`, `validate_project_trust`).
  - Enforce fail-closed before any provider invocation in Developer dispatch (`task_submission_cli.py`), Reviewer/Arbiter dispatch (`review_dispatch.py`), and AI Debug (`high_debug.py`).
  - When dispatching `gw-agent`, derive or validate `data_class` from `ProjectTrustConfig.data_class` instead of trusting an unconstrained CLI flag.
- **Changes by file and function:**
  - `project_trust_schema.py`: `_TOP_LEVEL_KEYS`, `validate_project_trust`, `ProjectTrustConfig` (validate `data_class` and `allowed_providers`).
  - `task_submission_cli.py`: `run_task_delegate` and `run_task_gw_agent_delegate` / `run_task_codex_delegate` / `run_task_claude_delegate` / `run_task_opencode_delegate` / `run_task_agy_delegate` (check project `allowed_providers` and pass/validate `data_class`).
  - `review_dispatch.py`: `dispatch_review`, `dispatch_arbiter` (refuse `REVIEWER_PROVIDER_NOT_ALLOWED_FOR_PROJECT` if reviewer's provider is outside `allowed_providers`).
  - `high_debug.py`: `run_high_debug` (refuse if debug provider is outside `allowed_providers`).
  - `gw_agent_wiring.py`: `plan_run` (accept/verify project-derived `data_class`).

#### Option D2: Single `home_llm_only` boolean in `project_trust_schema.py`

- **How it works:**
  - Add a boolean `home_llm_only` (default `False`) to [project_trust_schema.py](../../tools/llmtool/llmtool/project_trust_schema.py). When `True`, refuse every external Developer, Reviewer, Arbiter, and AI Debug route, permitting only `gw-agent`.
- **Changes by file and function:**
  - `project_trust_schema.py`: `_TOP_LEVEL_KEYS`, `validate_project_trust`.
  - `task_submission_cli.py` (`run_task_delegate`), `review_dispatch.py` (`dispatch_review`, `dispatch_arbiter`), `high_debug.py` (`run_high_debug`): refuse non-`gw-agent` routes when `home_llm_only` is `True`.
- **Trade-off:** Simpler than Option D1, but cannot express per-provider restrictions (for example allowing Claude/Codex while excluding another provider) and does not populate `data_class` for `gw_agent_wiring.plan_run`.

- **Recommendation (**Writer's reasoning**):** **Option D1.** It gives a single explicit policy in `ProjectTrustConfig`, directly feeds `gw_agent_wiring.plan_run`'s `data_class` requirement, and covers Developer, Reviewer, and AI Debug uniformly.

---

### 3.3 The One Question for the Owner (**Writer's reasoning**)

> **Question for Owner:**
> For external repositories registered as llmtool projects, should each project's trust config declare a **data category and allowed provider list** (`data_class` + `allowed_providers`, Option D1) or just a **single `home_llm_only` switch** (Option D2) — and if a project is restricted to `gw-agent` only (no external model providers allowed), should formal cross-family review be **waived/manual** for that project, since all current formal Reviewers (`codex-reviewer`, `claude-reviewer`, `agy-reviewer`) send code to external providers?
>
> **Writer's recommendation:** Adopt **Option D1** (`data_class` + `allowed_providers` in `project_trust_schema.py`, enforced at Developer, Reviewer, and AI Debug dispatch), and if a project restricts all external providers, require `formal_review_setting` / Owner-recorded waiver rather than silently bypassing the cross-family review gate.

---

## 4. Package Split (**Writer's reasoning**)

The remaining A13 work can be cut into three sequential/independent packages:

1. **Package A13-P1 — Project Worktree, PR Base, and Reviewer D6 Plumbing**
   - *Scope:* Fix the remaining `main`-hardcoded lifecycle and Git calls for project Tasks (does not depend on the Owner `data_class` decision).
   - *Product files:*
     - `tools/llmtool/llmtool/review_dispatch.py` (`_create_d6` passing `--project`)
     - `tools/llmtool/llmtool/task_advance.py` (`_record_d6_result`, `_publish_created_pr` using `target_branch`, `_merge_main_gate` using `target_branch`)
     - `tools/llmtool/scripts/d6_worktree_lifecycle.py` (any `record-result` project-flag parity if needed)

2. **Package A13-P2 — Project Tests and Merge Gate Wiring (Option T1)**
   - *Scope:* Replace llmtool-only test selection (`test_selection.py` / `TestProfile` / `remote_test.py` / `MAC_CI_PR_PATHS`) with `project_local_checks_run` + `project_merge_gate` + `project_policy_gate` + `project_policy_unconfigured` for project Tasks.
   - *Product files:*
     - `tools/llmtool/llmtool/task_submission_cli.py` (`_direct_result_tests`, `run_task_complete`)
     - `tools/llmtool/llmtool/task_advance.py` (`RUN_REMOTE_TEST`, `_run_remote_test`, `_review_ci_gate`, `_merge_checks`, `_merge_once`)
     - `tools/llmtool/llmtool/review_dispatch.py` (`_head_passes_test_gate_with`)
     - `tools/llmtool/llmtool/project_local_checks_run.py`, `tools/llmtool/llmtool/project_merge_gate.py`, `tools/llmtool/llmtool/project_policy_gate.py`, `tools/llmtool/llmtool/project_policy_unconfigured.py` (integration / minor adapter adjustments)

3. **Package A13-P3 — Project `data_class` and Provider Egress Gate (gated on Owner question in §3.3)**
   - *Scope:* Add `data_class` / `allowed_providers` to project trust schema and enforce fail-closed across Developer, Reviewer, Arbiter, and AI Debug dispatch.
   - *Product files:*
     - `tools/llmtool/llmtool/project_trust_schema.py`
     - `tools/llmtool/llmtool/task_submission_cli.py`
     - `tools/llmtool/llmtool/review_dispatch.py`
     - `tools/llmtool/llmtool/high_debug.py`
     - `tools/llmtool/llmtool/gw_agent_wiring.py`

---

## 5. Related Documents

- [A13 Project Context Consumer Handoff](./a13-project-context-consumer-handoff.md)
- [Worktree Lifecycle Skill](../../.claude/skills/safe-git/worktree-lifecycle.md)
