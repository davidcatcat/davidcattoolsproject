# Design note: wiring a project's declared checks (#2793)

Status: design note only. It changes no code, setting or rule, and it authorizes nothing. Writing to a project's repository (push, pull request) is not authorized and this note does not change that ([project-publish-git-status-2793.md](project-publish-git-status-2793.md), "The authorization boundary"). [worker-dispatch.json](../../tools/llmtool/worker-dispatch.json) remains the sole source of dispatch authority.

Source commit: `52db6ab62f25c9bdb743d07f9f5838c19dc03cc6`.

## Changes since this note

Since this note was written at commit `52db6ab6`, several decisions and merges have changed the picture (recorded on `main` at `0324c651`):

- **Checks on the Owner's Mac and network use:** The Owner decided that a registered project's declared checks may run on the Owner's Mac and may use the network (relayed on issue 2793). This answers open questions 2 and 3, and rule 5 of section 4 and the network probe of piece 2 no longer hold.
- **Project-mode push and pull request:** The Owner allowed project-mode push and pull request to be built (relayed on issue 2793), and both are now merged (pull requests 4487 and 4493). Publish in project mode now commits, pushes the Task's branch, and opens or finds its pull request, never merging.
- **Commit permission gate:** The commit permission gate of piece 5 is merged (pull request 4480).
- **Test step refusal:** The test step of a project Task refuses with a fixed code until the checks are wired (pull request 4483).
- **Project registration:** Project registration no longer checks GitHub permissions (relayed on issue 4501, merged in pull request 4502).
- **Current status:** The short status of this work is kept on [project-checks-status-2793.md](project-checks-status-2793.md) in this folder.

The rest of this note is kept as written, as the record of the design.

This note follows [a13-project-tests-and-data-class.md](a13-project-tests-and-data-class.md) (called **the earlier note** below), whose pinned commit is older. It covers only the tests part of the earlier note. The data category part is out of scope.

## How this note separates facts from reasoning

- **[Code]** read in code at the source commit, in a file of this Task's read list. It names the file and function.
- **[Doc]** taken from a design or status note in the read list, not re-checked in code here.
- **[Reasoning]** the writer's analysis, options, recommendation and cut. None of it is a code fact.
- **UNKNOWN** not read for this note and not guessed.

Files read: [task_advance.py](../../tools/llmtool/llmtool/task_advance.py) (project mode block, `_publish_task`, `_record_d6_result`, `decide`, `_pre_review_action`, the `RUN_REMOTE_TEST` branch of the step body, the step entry that decides project mode, and searches for `--base`, `branches/main`, `MAC_CI_PR_PATHS`), [task_submission_cli.py](../../tools/llmtool/llmtool/task_submission_cli.py) (`_remote_task_test_paths`, `_remote_receipt_test_policy`, `_direct_result_tests`, `_record_project_value`, `_project_worktree`, `_validate_trusted_main_pin`, `_capture_trusted_main_pin`, `_direct_result_main_pin`, `run_task_complete` to the GitHub evidence call, `run_task_direct_result_event` to the READY write), [review_dispatch.py](../../tools/llmtool/llmtool/review_dispatch.py) (`_review_project_config`, `_refuse_unless_project_allows`, `_create_d6` head, `_head_passes_test_gate`, `_head_passes_test_gate_with`, `dispatch_review` head), [project_checks.py](../../tools/llmtool/llmtool/project_checks.py), [project_local_checks_run.py](../../tools/llmtool/llmtool/project_local_checks_run.py), [project_merge_gate.py](../../tools/llmtool/llmtool/project_merge_gate.py), [project_policy_gate.py](../../tools/llmtool/llmtool/project_policy_gate.py), [project_policy_unconfigured.py](../../tools/llmtool/llmtool/project_policy_unconfigured.py), [project_trust_schema.py](../../tools/llmtool/llmtool/project_trust_schema.py), [project_publish.py](../../tools/llmtool/llmtool/project_publish.py), [project_git_runner.py](../../tools/llmtool/llmtool/project_git_runner.py) (module text and constants), [task_project_binding.py](../../tools/llmtool/llmtool/task_project_binding.py), and the design and status notes in the read list.

Not read, so **UNKNOWN** where it matters: `selfdev_local_check` (how the clean export is made, which Git it uses, the environment, the working directory, whether the network can be reached), `local_check_runner` (how `LocalCheckResult` encodes a timeout, the value of `MAX_TIMEOUT_SECONDS`), `local_check_result_store` (where results are kept), `check_evidence_assembly`, `github_check_plan`, `github_check_reader`, `merge_gate_decision`, `task_completion` (`run_bounded_worktree_tests`, `run_bounded_tests`, `ensure_main_commit`), `trust.load_trust`, `project_files_read`, `project_target_branch_guard`, `project_git_network`, the lifecycle script, and every test file. The search for callers covered only the files in the read list; a caller elsewhere is **UNKNOWN**.

## 1. Present state, step by step

Words used: **project Task** is a Task whose record names a registered project; **project mode** is `task advance` on such a Task when the three facts agree (below); **own mode** is everything else.

### 1.1 Developer run

- **[Code]** `task_submission_cli._project_worktree` makes a Developer run start only in a worktree of the Task's own project (or, for a Task with no project, in an llmtool worktree). A record mixing project and llmtool environment values is refused `D6_PROJECT_RECORD_INVALID`; a mismatch is refused `D6_PROJECT_TASK_MISMATCH`.
- **[Code]** No test runs in this step.

### 1.2 Taking the Developer result (direct result route)

- **[Code]** `run_task_direct_result_event` collects the worktree result, then calls `_direct_result_tests`. That function has no project branch: unless the callback's `test_policy` is `REMOTE_RECEIPT` it calls `task_completion.run_bounded_worktree_tests` with the Task's read and write paths.
- **[Code]** The policy comes from `_remote_receipt_test_policy` → `_remote_task_test_paths`, which accepts only `python3 -m unittest discover` commands in llmtool's own unit test folder (`_unittest_command_folders`) taken from the Task contract's `test_commands` or from `test_*.py` read paths, and admits them through `remote_test._admitted_modules`. For a project Task this is llmtool's own layout.
- **UNKNOWN** what `run_bounded_worktree_tests` selects or runs in a project worktree (`task_completion` not read).
- **[Code]** A failing entry sets `missing_gates: ['TEST_FAILED']`.
- **[Code]** `_direct_result_main_pin` then captures a main pin through `_capture_trusted_main_pin`, which binds `repository` to `task_completion._trusted_slug()` and `ref` to `refs/heads/main` (`_validate_trusted_main_pin`), and calls `task_completion.ensure_main_commit(root, sha)` on the Developer worktree root. Neither function branches on project.
- **[Doc]** Per [project-publish-git-2793.md](project-publish-git-2793.md) §1.5, `ensure_main_commit` can call `source_freshness._fetch_origin_main(root)`, a fetch of the remote named `origin` with no hook, fsmonitor or protocol switch. **[Doc]** The status note says the pin is bound to the selected project's repository and always to `main`. **[Reasoning]** If both hold at this commit, a project result can start a fetch in the project worktree outside the protected runner. That has not been checked in code here (§9 Q1).

### 1.3 Completion (PM path, `run_task_complete`)

- **[Code]** It captures or refreshes the same main pin and calls `ensure_main_commit(initial root, pin sha)` (same concern as §1.2).
- **[Code]** Tests: on the Claude route or a `REMOTE_RECEIPT` policy it uses `_remote_task_test_paths` and `_matching_remote_test_receipt` (llmtool's remote receipts); otherwise `task_completion.run_bounded_tests`. Nothing here reads a project's `checks` or calls `run_project_local_checks`.
- **[Code]** With a pull request it calls `task_completion.collect_github_evidence` (or `formal_review_setting.no_review_evidence`), that is, llmtool's CI evidence, not `project_merge_gate`.

### 1.4 `task advance`: deciding project mode

- **[Code]** `_project_mode(record)` reads `LLMTOOL_PROJECT` (`trust.PROJECT_ENV`) and the Task's `project_id`. Neither present: own mode. Any other mismatch: `PROJECT_MODE_MISMATCH`. Then `_load_project` reads the selected trust via `trust.load_trust()`, re-reads the trust file bytes via `project_files_read.read_project_trust(home, key)`, requires the same `sha256`, and takes `slug`, `allowed_origins`, `canonical_root` and `target_branch` from those bytes. `checks` and `ci_trust` are **not** read into `ProjectMode`.
- **[Code]** The third fact, the worktree registration's project, is checked in `_d6_snapshot` through `_project_registration_refusal` before any Git command. In project mode the status is read only through `project_publish.read_worktree_status` (protected runner).
- **[Code]** In project mode a merge, a bound pull request, an `--executor-task` override or a recorded pull request number is refused `PROJECT_STEP_UNSUPPORTED` before any worktree read. After `decide`, any step other than `PUBLISH` is refused `PROJECT_STEP_UNSUPPORTED` (with `decided_step`).
- **[Code]** In project mode every GitHub command line call is replaced by `_project_gh_refused` (`PROJECT_GITHUB_CLI_UNSUPPORTED`); the lookup of an already published pull request is skipped; the repair chain check refuses `PROJECT_REPAIR_CHAIN_UNSUPPORTED` when it would have work.

### 1.5 Publish

- **[Code]** `_publish_task` with `project`: a target branch other than `main` is refused (`project_target_branch_guard.require_supported_target_branch`); every Git command goes through `project_publish.project_publish_runner` (protected runner and network leg); a head behind the remote branch is refused `PUBLISH_NON_FAST_FORWARD` (no adoption); paths that would trigger the guidance refresh are refused `PROJECT_GUIDANCE_UNSUPPORTED`; the commit carries the fixed identity `PROJECT_COMMIT_NAME`/`PROJECT_COMMIT_EMAIL`; the result is recorded with `_record_d6_result(..., project=project.key)`; then publish raises `PROJECT_PUSH_NOT_AUTHORIZED` with the head. Nothing is pushed and no pull request is opened.
- **[Code]** It still reads the remote branch head (`ls-remote`, network leg) and may fetch the recorded main pin's exact commit (network leg) before the stop.
- **[Code]** An llmtool path remains: the ignored-file check exempts `tools/llmtool/.venv/`. No check of `permissions.worktree_write` is made before the local commit (no call of `project_policy_gate` in the read files).
- **[Reasoning]** From `decide`: with no pull request, a later advance decides `PUBLISH` again (`chosen_pr` is not an int), and publish stops again with `PROJECT_PUSH_NOT_AUTHORIZED`. Project mode cannot get past publish on this commit.

### 1.6 Exact-head test step (`RUN_REMOTE_TEST`)

- **[Code]** Chosen by `_pre_review_action` from llmtool's remote test status; runs `_run_remote_test(..., f'refs/pull/{number}/head', ...)` with a place from `test_place_selection.read()` and `selfdev_test_backend` settings. Admission uses `_pinned_test_modules_for_repo`, `_pr_changed_test_modules` and `_pr_docs_only`, which rely on `test_profile.default_profile()` (`_admission_test_profile`) and llmtool's module pattern `tools/llmtool/tests/test_*.py`.
- **[Code]** Unreachable in project mode: the step is refused `PROJECT_STEP_UNSUPPORTED`, and it needs a pull request number that project mode never has.

### 1.7 Pre-review gate and review dispatch

- **[Code]** `review_dispatch.dispatch_review` now checks the project: `_review_project_config` requires the selected project to equal the Developer worktree record's project (`REVIEWER_D6_PROJECT_MISMATCH`), `_refuse_unless_project_allows` applies the project's provider allowance, and `_create_d6(..., project=...)` passes `--project` to the lifecycle script.
- **[Code]** Its test gate `_head_passes_test_gate_with` still uses `task_advance._pre_review_action`, `_remote_test_status`, `_pr_docs_only` and `_pr_changed_test_modules`: llmtool's remote test evidence and TestProfile, not project checks.
- **[Reasoning]** In practice unreachable for a project Task today: review needs a pull request.

### 1.8 Merge gate

- **[Code]** `--merge` in project mode is refused `PROJECT_STEP_UNSUPPORTED`. In own mode `_merge_checks` uses `_required_linux_checks` (llmtool's path classes), `MAC_CI_PR_PATHS`, `_owner_acceptance_required`, `_merge_main_gate` (reads `branches/main`) and `merge_import_gate.check`. `_review_ci_gate` uses the same path classes.
- **[Code]** No file in the read list calls `project_merge_gate`, `project_local_checks_run`, `project_policy_gate` or `project_policy_unconfigured`. The only caller found of `project_checks` is `project_trust_schema._validate_checks`.

## 2. The earlier note: what is now out of date

### 2.1 Its first package (A13-P1)

| Item of A13-P1 | State at the source commit |
|---|---|
| `review_dispatch._create_d6` passes `--project` | **Done** [Code]: `_create_d6(..., project=None)` adds `--project`; `dispatch_review` passes it for a project; `_bind_d6` also takes `project`. |
| `task_advance._record_d6_result` with project | **Done** [Code]: `project` is passed as `project=` to the lifecycle `record_result`; `_publish_task` passes `project.key`. |
| `d6_worktree_lifecycle.py` record-result parity | **Done per the status note** [Doc] (piece 3b); the script was not read. |
| `_publish_created_pr` uses `target_branch` | **Not done** [Code]: still `--base main`. In project mode it is never reached (stop before push, gh refused), and publish refuses a target branch other than `main`. |
| `_merge_main_gate` uses `target_branch` | **Not done** [Code]: still `github_get('branches/main')`. In project mode merge is refused. |

### 2.2 Its other statements

- **[Code]** Out of date: Reviewer D6 without `--project`; `_record_d6_result` without project; "advance has no project branch" (it now has project mode up to the local part of publish).
- **[Code]** Still true: `_direct_result_tests` and `run_task_complete` have no project branch; `RUN_REMOTE_TEST`, `_review_ci_gate`, `_merge_checks` and `_merge_once` use llmtool's own selection and places; no project check module is called.
- **[Code]** Changed but out of scope here: `project_trust_schema` now accepts an optional `data_class` and `allowed_providers` (`_DECLARED_KEYS`), and review dispatch applies a provider allowance.
- **[Reasoning]** Its package list no longer fits: A13-P1 is mostly done or superseded by the publish pieces, and its A13-P2 mixes work that needs no push (local checks) with work that cannot run until a push exists (GitHub checks, review gate, merge gate). §7 cuts by that line.

## 3. What the project modules offer and who calls them

| Module | Offers [Code] | Called on main [Code, read list only] |
|---|---|---|
| `project_checks` | `validate_project_checks(checks, ci_trust)`: `[]` → `NOT_TESTED`; each entry needs a unique `name`, a `mode` of `local`, `remote` or `github`, `command` (non-empty list of non-empty strings, no control characters) for `local`/`remote`, or `github_check` covered by a trusted `ci_trust` workflow's `code_check`/`docs_check` for `github`; `required` may only be `true`. Pure. | `project_trust_schema._validate_checks`, at trust validation. |
| `project_local_checks_run` | `run_project_local_checks(project, checks, repository, head, *, run, save)`: for each `local` check in order, runs the command on a clean export of the full commit `head` through `selfdev_local_check.run_selfdev_local_check(..., timeout_seconds=MAX_TIMEOUT_SECONDS, max_output_bytes=MAX_OUTPUT_BYTES)` and saves the outcome by project, head and name with `local_check_result_store.save_local_check_result`. A failed or timed-out check "is a result and is saved"; a run refusal stops and is returned with its code; `remote` and `github` checks are skipped and not reported; returns names and outcomes or codes only. `run` and `save` are injectable. | None found. |
| `project_merge_gate` | `decide_project_merge(...)`: plans `github` checks, reads each through a caller-supplied `read`, assembles evidence with caller-supplied `local_results`, and calls `decide_merge_gate` with a `formal_pass`; a check of a kind with no runner (`remote` included) is refused fail-closed by the assembly; never raises; module text says "Nothing calls this module yet". | None found. |
| `project_policy_gate` | `require_operation_permission(permissions, op)` for `worktree_write`, `branch_push`, `pull_request_write`, `issue_write`, `merge` (only exact `True` allows); `require_target_branch(target, requested)` (exact string equality). An allow is an upper bound only. | None found. |
| `project_policy_unconfigured` | `check_project_policy_configured(project, needs_ci_evidence=, needs_approval_ref=)`: refuses `PROJECT_POLICY_UNCONFIGURED` when `ci_trust` is null or `approval_refs` is missing, as asked. A pass is not a passed check. | None found. |

- **[Reasoning]** So the declaration surface and the two engines exist, but they have no caller and nothing turns the trust file's `checks` into input for them. `ProjectMode` does not carry `checks` or `ci_trust` (§1.4).

## 4. What must hold before a project's declared check is run

Each condition is **[Reasoning]**, with the code fact it rests on.

1. **Who declared it.** Only an entry of the `checks` list in the project's registered trust document, which the Owner registers. Read from the same digest-bound bytes `_load_project` already uses for `target_branch` (`project_files_read.read_project_trust` with `sha256` equal to `trust.load_trust()`'s), validated by `validate_project_checks` with that document's `ci_trust`. A check that the declaration does not name is never run; a project with `checks: []` runs nothing and is `NOT_TESTED`, which is never a pass.
2. **Never from files a pull request can change.** The argument list comes only from the trust document, which lives in llmtool's state under the user's home (the exact path is **UNKNOWN**), not in the project repository. Not from the worktree, the pull request, the Task contract's `test_commands` (which `_remote_task_test_paths` reads today and which a PM writes), an environment variable or a command-line flag. The code the command runs (a project's test script) is project content and untrusted; only the decision **which** command to run is trusted. That is why conditions 3 to 5 matter.
3. **Where it runs.** On a clean export of the exact recorded result head (a full commit id; `run_project_local_checks` refuses anything else via `is_full_commit_head`), in a fresh private directory, never in the D6 worktree, never in llmtool's own checkout and never on a remote host (`remote` mode stays refused). The export must not consult the worktree's Git settings or attributes. How `selfdev_local_check` makes the export is **UNKNOWN**; `project_git_runner.LOCAL_SUBCOMMANDS` has no `archive` or `checkout-index` [Code], so an export through it does not exist yet. An export with ordinary Git in the project repository would reopen the program-starting routes the #2793 design closed.
4. **What it may read and write.** Read: the export only. Write: only inside its own private directory. Not llmtool's state, the Task store, the result store (llmtool writes the result after the process ends), the D6 worktree or the user's home. The environment is built from nothing: no `GH_*`, no credential helper, no llmtool sign-in, a private `HOME` and `TMPDIR`. Its output is bounded (`MAX_OUTPUT_BYTES`) and is never sent to a provider or GitHub unscreened.
5. **Network.** It must not reach the network. Whether `selfdev_local_check` can prevent that is **UNKNOWN**; the prevention must be proved by a test before any real project check runs, otherwise this is an Owner decision (§9 Q3).
6. **Time.** A time limit is a resource bound, not a verdict. A run stopped by `MAX_TIMEOUT_SECONDS` is recorded as **not finished**: never a pass, never a failure that opens a repair, and never retried automatically. The step stops and names it. How `LocalCheckResult` marks a timeout is **UNKNOWN**; the design needs it to be distinguishable from a failure (§9 Q4).
7. **Mode.** Any `remote` entry in the declaration refuses the whole check step before anything runs, with a fixed code. `github` entries are not run locally; they are judged only by `decide_project_merge`, which needs a push (§7).
8. **Project mode only.** The step runs only when the three facts of `_project_mode` and `_project_registration_refusal` agree; own mode never reaches it and keeps its argument lists unchanged.

## 5. Ways to wire the checks

### W1: a project check step in `task advance`, after the local publish and before the push stop

- **What changes [Reasoning].** Project mode gets one new step, entered when the result is committed and recorded (clean worktree, `recorded_result_head == result_head`) and the result store has no complete set for that head. It loads `checks` from the trust bytes (§4.1), refuses `remote`, runs `run_project_local_checks(project.key, checks, root, head)` with a contained runner (§4.3–4.5), and stops with a fixed code: all passed, a failure, not finished, or a refusal. A re-advance on the same head reads stored results and does not run again. The push stop (`PROJECT_PUSH_NOT_AUTHORIZED`) stays. For project Tasks, the result-taking steps (§1.2, §1.3) stop running llmtool's own selection and record that testing is deferred to the declared checks.
- **Good.** Runs on a real commit (clean export needs one), after llmtool's own write-scope and sensitive screens in publish, with nothing pushed. Needs no push, so it is buildable now. The stored results are what `decide_project_merge` later takes as `local_results`.
- **How it could go wrong.** (a) The export or the run escapes containment (settings, attributes, credentials, network) — the largest risk, closed only by §4.3–4.5 and marker tests. (b) A "deferred" marker in the result step that own mode could reach would silently skip llmtool's tests; it must be keyed to the same three facts and refuse otherwise. (c) Stored results keyed only by head could be reused after the trust file's `checks` changed; the key or the stored record must include the trust digest. (d) A timed-out run turned into a failure would open repairs on a time limit. (e) `task_advance.py` may have a pinned size (**UNKNOWN**); the step logic belongs in a new module with a small hook.

### W2: run the checks where the result is taken (`_direct_result_tests`, `run_task_complete`)

- **What changes [Reasoning].** Replace `run_bounded_worktree_tests` / `run_bounded_tests` for project Tasks with `run_project_local_checks`; results go into the completion evidence as today's `tests` entries.
- **Good.** One place per route; failures reach the PM before advance; fits the existing `TEST_FAILED` gate.
- **How it could go wrong.** A direct result is an uncommitted worktree (`_direct_result_main_pin` text) [Code], so there is no exact commit to export; running in the live worktree breaks §4.3. The checks would run before publish's write-scope and sensitive screens. Two routes (direct and PM completion) must stay in step. The result step also still calls `ensure_main_commit` on the project root (§1.2), so this place already has an unprotected Git question to settle.

### W3: GitHub checks only (the earlier note's T2)

- **What changes [Reasoning].** Never run a project command locally; accept only `github` entries (or `[]`), judged by `decide_project_merge`.
- **Good.** No project code runs on the llmtool machine.
- **How it could go wrong.** Nothing can be judged until a push and a pull request exist, which is not authorized, so it gives no check result now. It makes `local` declarations dead and refuses projects that have no CI. A project's CI runs on code a pull request can change (its workflow files), so the trust rests on `ci_trust`'s workflow and app pins only.

## 6. Recommendation

**[Reasoning]** W1, keeping W3's GitHub judgement as the later half: local checks in a project-mode step after the local publish, GitHub checks and the merge decision through `decide_project_merge` once a push is authorized. W1 is the only way that yields a check result without a push, runs on an exact commit after llmtool's own screens, and uses both existing engines in the roles they were written for. Its main risk (containment of untrusted project code on the llmtool machine) is the same for W2 and is made explicit here as conditions and tests rather than assumed. If the containment test of piece 2 below cannot be met, stop at piece 1 and ask the Owner (§9 Q3) rather than run.

## 7. Cut into pieces

Each piece is one pull request. "Push?" says whether it depends on the push that project mode does not have (status note piece 4). Tests use injected `run`, `save` and `read` where possible; no test contains credential-shaped strings, and environment tests assert variable **names** only (Owner #763 A). No test decides by elapsed time; timeouts are simulated by the injected runner's outcome.

| # | Piece | Files it writes | Tests that pin it | Push? |
|---|---|---|---|---|
| 1 | **Declared checks into project mode.** `_load_project` also takes `checks` and `ci_trust` from the same digest-bound bytes and validates them with `validate_project_checks`; a `remote` entry refuses with a fixed code. | `tools/llmtool/llmtool/task_advance.py` (`ProjectMode`, `_load_project`) or a new `project_check_step.py` it calls | A check-like file in the worktree or a Task contract `test_commands` entry is ignored; digest mismatch refuses; `[]` gives `NOT_TESTED`; a `remote` entry refuses before any run; own mode reads nothing new. | No |
| 2 | **Contained export and run.** A clean export of the exact head that reads no worktree setting or attribute (private repository with the project's objects, as the network leg does), and a run environment built from nothing with a private `HOME`, no credentials and, if provable, no network; a `run` function for `run_project_local_checks`. | a new module next to `project_git_runner.py` (name **UNKNOWN**, decided with the reviewer); possibly `selfdev_local_check.py` (not read) | Marker-program tests in the style of #2793 §8: a filter or diff driver in the worktree settings, an attribute naming a driver, a hooks folder — no marker; a fake check command records its working directory (outside the worktree) and its environment variable names (no sign-in variable); a network-reach probe is refused, or the piece stops for Q3. | No |
| 3 | **The project check step in advance.** Project mode chooses the step after publish has committed and recorded; runs piece 2 through `run_project_local_checks`; stores results keyed with the trust digest; stops with `PASSED`, failed, not finished or refusal codes; no automatic retry; re-advance reuses stored results. The push stop is unchanged. | `tools/llmtool/llmtool/task_advance.py` (small hook), the step module from piece 1 | Order: the step never runs before the commit and record; own-mode argument lists unchanged; a failed check stops without a repair dispatch; a timed-out outcome stops as not finished and is neither pass nor fail; stored results are reused on the same head and digest, and not reused after a digest change; after the step, publish still ends `PROJECT_PUSH_NOT_AUTHORIZED`. | No |
| 4 | **Result steps stop running llmtool's selection for project Tasks.** `_direct_result_tests` and `run_task_complete` record a deferred status for a project Task, decided by the same three facts; own mode unchanged; settle the main-pin fetch in project mode (§9 Q1). | `tools/llmtool/llmtool/task_submission_cli.py` | Project Task: no call of `run_bounded_worktree_tests` / `run_bounded_tests`, deferred status recorded, never counted as passed; own Task with a forged project field: refused, tests still run; no unprotected fetch on a project root. | No |
| 5 | **Permission gates on the local commit.** `require_operation_permission(permissions, 'worktree_write')` before publish's local commit in project mode. | `tools/llmtool/llmtool/task_advance.py` | `worktree_write: false` refuses before `add`/`commit`; `true` proceeds; own mode unchanged. | No |
| 6 | **Push gated by permissions and check results.** `branch_push` and `pull_request_write` permissions, `require_target_branch` on the pull request base, and a complete passing set of local results for the exact head before any push. | `tools/llmtool/llmtool/task_advance.py` | No push without each permission; no push without stored passing results for that head and digest; base equals `target_branch`. | **Yes** |
| 7 | **Project merge decision.** A project-mode merge step that feeds stored local results, a GitHub `read` bound to the project slug, and the formal pass to `decide_project_merge`; `merge` permission; `check_project_policy_configured(needs_ci_evidence=...)` when a `github` check is declared; replaces `_merge_checks`, `_review_ci_gate` and `_merge_main_gate` for project mode only. | `tools/llmtool/llmtool/task_advance.py`, possibly `review_dispatch.py` (`_head_passes_test_gate_with` project branch) | Injected `read`: a missing GitHub check refuses; a `remote` entry refuses; `NOT_TESTED` needs the scope and reason the gate asks for; own-mode merge unchanged. | **Yes** |

**[Reasoning]** Pieces 1 to 5 can be built and merged now; none pushes or opens a pull request. Pieces 6 and 7 wait for the Owner's authorization of piece 4 of the publish work.

## 8. Constraints this design keeps

- No check is run that the Owner's project declaration does not name (§4.1, piece 1).
- Nothing is pushed and no pull request is opened; the `PROJECT_PUSH_NOT_AUTHORIZED` stop stays (pieces 1–5).
- A `remote` check mode stays refused (§4.7, piece 1; `decide_project_merge` also fails it closed).
- No time limit decides an outcome (§4.6, piece 3).

## 9. Open questions for the Advisor or the Owner

1. **Main pin fetch on a project root.** `_direct_result_main_pin` and `run_task_complete` call `ensure_main_commit` on the Developer worktree root with no project branch [Code]. Does it fetch through `_fetch_origin_main` there at this commit (§1.2)? If so, should project mode skip the pin fetch, or use the network leg?
2. **Running project code on the llmtool machine.** A `local` check runs project code on the machine that holds llmtool's state and sign-in. Is that acceptable under containment (§4.3–4.5), or must it run as a separate OS user or on another host? `remote` mode stays refused either way.
3. **Network.** If piece 2 cannot prove that a check process has no network, should local checks be refused, or may the Owner allow network per project in the declaration?
4. **Timeouts.** How does `LocalCheckResult` mark a timed-out run, and does `check_evidence_assembly` treat it differently from a failure? The design needs "not finished" to be neither pass nor fail.
5. **Repair on a failed check.** Project mode has no repair step (`PROJECT_REPAIR_CHAIN_UNSUPPORTED`). Should a failed project check stop for the PM only, as piece 3 proposes, until project repair exists?
6. **Result key.** Should stored local results be keyed by the trust digest as well as project, head and name (piece 3), and does `local_check_result_store` allow that without a schema change (**UNKNOWN**)?
7. **`NOT_TESTED`.** For a project that declares `checks: []`, is a local commit with no checks acceptable to stop at the push boundary, with the merge decision's scope and reason supplied later by whom?
