# A13.2 on main: check flow wiring, exit evidence, and what is missing (#2793)

Gap note for row A13.2 of the [Roadmap](../../tools/llmtool/ROADMAP.md),
read at `f4c603cb0886282e158a8de89d1de2255871777a`. It updates the early
December 2026 trace in [a13-2-check-flow.md](a13-2-check-flow.md) and follows
the form of [a13-3-gap-on-main-2793.md](a13-3-gap-on-main-2793.md).

File names without a folder are in `tools/llmtool/llmtool/`. **UNKNOWN** means
the deciding code was not in the read paths for this Task. This page changes
no code, no setting, and no other page, and decides nothing for the Owner.

**In short.** Local checks for a registered project are now wired end-to-end
from `task_advance.py` through `project_check_step.py`,
`project_local_checks_run.py`, `project_check_store.py`,
`project_merge_decision.py`, `project_merge_gate.py`, and
`merge_gate_decision.py`. `check_evidence_assembly.py` joins the `local`,
`github`, and `NOT_TESTED` builders. Three gaps remain in what row A13.2 or its
exit evidence asks for: `task_advance.py` stops a `NOT_TESTED` project at
publish instead of letting it reach the merge gate's `NOT_TESTED` automatic-merge
refusal; `project_merge_decision.py` refuses GitHub reads (`_refuse_read`), so
project `github` checks cannot pass at merge; and no `remote` runner or glue
exists yet.

## 1. Missing glue and open questions from a13-2-check-flow.md

### Missing glue (7 items)

| # | Item | What does it now | State |
| --- | --- | --- | --- |
| 1 | Configuration-to-decision loader / adapter | `task_advance.py` (`_load_project`, `_declared_checks`) loads the selected project's trust document and calls `project_checks.py` (`validate_project_checks`). `github_check_plan.py` (`plan_github_checks`) converts GitHub checks to `ConfiguredCheck`. `project_merge_gate.py` (`_configured_checks`, called by `decide_project_merge`) converts all `ProjectCheck` entries (`local`, `github`, `remote`) to `ConfiguredCheck`. `execution_mode.py` (`require_evidence_for_mode`) is still not called; `project_trust_schema.py` is UNKNOWN. | partly |
| 2 | Live `gh` fetch and `ci_trust` app-id resolution for `github` checks | `github_check_plan.py` (`plan_github_checks`, `_trusted_workflows`) resolves `app_id` and `workflow_path` from `ci_trust`. `project_merge_gate.py` (`_decide`) calls `plan_github_checks` and `github_check_reader.read_check_result`, and `project_head_decision.py` (`_run` in `decide_project_head`) builds `read` via `github_check_fetch.github_check_read` (`github_check_reader.py` and `github_check_fetch.py` are UNKNOWN). However, `project_merge_decision.py` (`decide_project_task_merge`) passes `read=_refuse_read` (`_refuse_read`), which raises `OSError`, so `task_advance.py` cannot fetch live GitHub checks. | partly |
| 3 | `local` runner-to-merge-gate glue | `task_advance.py` (`_publish_task`, `_require_project_checks`) calls `project_check_step.py` (`publish_checks`), which calls `project_local_checks_run.py` (`run_project_local_checks`) and `run_project_local_check`, and saves outcomes in `project_check_store.py` (`claim_project_check_record`, `save_project_check_result`, `save_project_check_decision`). `task_advance.py` (`_advance_project_merge`) calls `project_merge_decision.py` (`decide_project_task_merge`), which loads the store record (`load_project_check_record`) and reaches `local_check_gate.py` (`build_required_check_evidence`) via `project_merge_gate.py` and `check_evidence_assembly.py`. `selfdev_local_check.py` is UNKNOWN. | done |
| 4 | `remote` runner and glue | No `remote` runner or merge-gate adapter exists. `check_evidence_assembly.py` (`_assemble`) refuses non-`local`/`github` modes with `CHECK_EVIDENCE_KIND_UNDECIDED`; `project_check_step.py` (`publish_checks`) refuses non-`local`/`github` modes; `task_advance.py` (`_declared_checks`) refuses `remote` checks (`PROJECT_DECLARED_CHECKS_REFUSED`). | missing |
| 5 | Evidence-binding wiring | `local_check_gate.py` (`build_required_check_evidence`) and `github_check_gate.py` (`build_required_check_evidence`) call `evidence_binding.py` (`evidence_binding_status`). `check_evidence_assembly.py` (`_local_evidence`, `_github_evidence`) calls `local_check_gate.build_required_check_evidence` and `github_check_flow.build_required_check_evidence` (`github_check_flow.py` is UNKNOWN), and is called by `project_merge_gate.py` (`_decide`). `remote` mode has no binding caller. | partly |
| 6 | `NOT_TESTED` wiring | `check_evidence_assembly.py` (`_assemble`) calls `not_tested_gate.py` (`build_not_tested_status`) -> `not_tested_record.py` (`build_not_tested_record`), and `project_merge_gate.py` (`_decide`) passes `assembly.not_tested` into `merge_gate_decision.py` (`decide_merge_gate`) or `_automatic_without_review`. However, `task_advance.py` (`_require_project_checks`) stops `NOT_TESTED` at publish, and `project_merge_decision.py` (`decide_project_task_merge`) refuses when no check-store record exists (`PROJECT_MERGE_RECORD_INVALID`) and passes no `scope`, `reason`, `human_acceptance`, or `merge_kind='manual'`. | partly |
| 7 | Merge-caller wiring | `task_advance.py` (`_advance_step`, `_advance_project_merge`) calls `project_merge_decision.py` (`decide_project_task_merge`), which calls `project_merge_gate.py` (`decide_project_merge`), which calls `merge_gate_decision.py` (`decide_merge_gate` or `_automatic_without_review`), and then calls `project_publish.py` (`merge_project_pull_request`). `project_head_decision.py` (`decide_project_head`) still has no caller in the read modules. | done |

### Open questions (5 items)

| # | Question | State on `f4c603cb` | State |
| --- | --- | --- | --- |
| 1 | Where does `evidence_binding_status` apply relative to `remote` mode? | No `remote` runner or evidence adapter exists; `check_evidence_assembly.py` (`_assemble`) refuses `remote` with `CHECK_EVIDENCE_KIND_UNDECIDED`. | missing |
| 2 | Which uninspected `main` modules call the merged entry points? | `task_advance.py` now calls `validate_project_checks` (`_declared_checks`), `publish_checks` (`_require_project_checks`), and `decide_project_task_merge` (`_advance_project_merge`); `project_check_step.py` calls `run_project_local_checks`; `check_evidence_assembly.py` calls `build_not_tested_status` and `local_check_gate.build_required_check_evidence`; `project_merge_gate.py` calls `decide_merge_gate`. `project_head_decision.py` (`decide_project_head`) and `github_check_gate.py` (`build_required_check_evidence`) have no caller in the read modules; uninspected modules remain UNKNOWN. | partly |
| 3 | How do `evidence_binding_status` and `decide_merge_gate` reconcile outcome and commit representations for `remote` mode? | Reconciled for `local` (`local_check_gate.py`, `_map_local_result`) and `github` (`github_check_gate.py`, `_RESULT_MAP`); no `remote` module exists yet. | missing |
| 4 | How will `remote` mode produce structured per-test outcomes? | No `remote` runner module exists; `project_merge_gate.py` (`_configured_checks`) passes `tests=(check.name,)` for non-`github` checks. | missing |
| 5 | Where are `HumanAcceptance` records stored and verified? | `merge_gate_decision.py` (`decide_merge_gate`, `_check_human_acceptance`), `project_merge_gate.py` (`decide_project_merge`), and `project_head_decision.py` (`decide_project_head`) accept `HumanAcceptance`, but no storage or verification module was found in the read modules, and `task_advance.py` (`_advance_project_merge`) does not pass it. | missing |

## 2. Would the present code show the exit evidence?

For a **registered project with local checks** (and no EC2 or GitHub Actions):

### Issue, dispatch, diff, test results, formal review, one repair, PR, and authorized merge

- **Issue and dispatch:** `task_submission_cli.py` and Developer route modules are
  UNKNOWN. `project_provider_allowance.py` (`project_provider_allowance`,
  `config_provider_allowance`) defines provider allowance checks, and
  `task_advance.py` (`_d6_snapshot`, `_project_registration_refusal`) verifies
  the D6 registration against the selected project.
- **Diff:** In `task_advance.py` (`_advance_step`, `_project_mode`, `decide`,
  `_publish_task`), `_publish_task` verifies `project_target_branch_guard`,
  `worktree_write` permission (`project_policy_gate`), `write_paths`, and
  sensitive content (`_publish_screen_commits`), then commits through
  `project_publish.py` (`project_publish_runner`) and records the D6 result
  (`_record_d6_result`). (`project_git_runner.py`, `project_git_network.py`, and
  `project_policy_gate.py` are UNKNOWN.)
- **Test results:** In `task_advance.py` (`_publish_task`),
  `_require_project_checks` calls `project_check_step.py` (`publish_checks`),
  which claims a 4-key record in `project_check_store.py`
  (`claim_project_check_record`), runs each `local` check through
  `project_local_checks_run.py` (`run_project_local_checks`) ->
  `run_project_local_check`, saves each outcome (`save_project_check_result`),
  and writes `DECISION_PASSED` (`save_project_check_decision`), with no EC2 and
  no GitHub Actions. (If a local check fails, `publish_checks` saves
  `DECISION_FAILED` and `_require_project_checks` stops with
  `PROJECT_CHECK_FAILED`; there is no automatic test-repair loop for project
  local checks.)
- **Pull request:** After `_require_project_checks` passes, `_publish_task`
  (`task_advance.py`) checks `branch_push` and `pull_request_write` permissions,
  pushes via `project_publish_runner`, and opens or finds a same-repository PR
  via `_project_publish_pr` (`project_publish.py`, `project_publish_gh`).
  (`external_write_authorization.py`, `check_external_write`, has no caller in
  the read modules.)
- **Formal review (where the project's review setting requires it):** On the
  next advance, `_advance_step` calls `_advance_project_merge`
  (`task_advance.py`), which calls `project_merge_decision.py`
  (`decide_project_task_merge`). That reads `formal_review_setting.required()`
  (`formal_review_setting.py` is UNKNOWN). When `False`, review and repair are
  skipped and merge proceeds once local checks pass. When `True`,
  `_advance_project_merge` calls `_advance_project_review`, which checks
  `pull_request_write` (`_project_review_permission`) and dispatches review.
  When the claim is `COMPLETED` with PASS, `_advance_project_review` checks
  `_verified_posted_verdict_id` through `_ProjectReview.get` and returns
  `FormalPass(passed=True, head=head)`. **Potential stop:** unlike own mode,
  `_advance_project_review` does not relay an unposted verdict comment; if the
  Reviewer does not post its own verdict, `_advance_project_review` stops with
  `PROJECT_REVIEW_POST_UNVERIFIED`. (`review_dispatch.py` and `review_result.py`
  are UNKNOWN.)
- **One repair (where the project's review setting requires it):** On a
  `COMPLETED` formal FAIL, `_advance_project_review` calls
  `_advance_project_repair` (`task_advance.py`), which refuses a second repair
  (`PROJECT_REPAIR_CHAIN_UNSUPPORTED`), verifies the posted verdict, and calls
  `review_repair.repair_review` (`review_repair.py` is UNKNOWN). When the
  repair Developer responds, `_project_repair_step` calls `_publish_task`
  (`repair_developer=developer`), which commits, re-runs
  `_require_project_checks`, pushes to the bound PR, and updates
  `published_pr`; the next advance dispatches formal review on the new head.
- **Authorized merge:** Once `decide_project_task_merge` returns
  `allowed=True`, `_advance_project_merge` re-checks `_load_project`
  (`MERGE_TRUST_CHANGED`), calls `guard()`, claims `merge_attempt`, and calls
  `project_publish.py` (`merge_project_pull_request`), which verifies the PR,
  `target_branch`, `merge` permission, `trust_digest`, and exact `head` before
  merging via `project_publish_gh`.

### The four named rejections

| Rejection | Present behaviour | State |
| --- | --- | --- |
| Unauthorized target | `task_advance.py` (`_project_mode`, `_d6_snapshot`, `_publish_task`) and `project_publish.py` (`merge_project_pull_request`, `ProjectTarget`) refuse unregistered/mismatched projects (`PROJECT_MODE_MISMATCH`), missing permissions (`PROJECT_PERMISSION_DENIED` / `TrustError`), unsupported target branches, and disallowed origins. `project_operation_scope.py` (`check_project_operation_scope`) also checks path/slug ownership. | would show |
| Failed or missing required evidence | Failed local check: `project_check_step.py` (`publish_checks`) saves `DECISION_FAILED` / `DECISION_NOT_FINISHED`; `_require_project_checks` refuses `PROJECT_CHECK_FAILED` / `PROJECT_CHECK_NOT_FINISHED`; `decide_project_task_merge` refuses `PROJECT_MERGE_RECORD_INVALID`. Missing evidence or missing review: `_require_project_checks` refuses `PROJECT_DECLARED_CHECKS_REFUSED`; `decide_project_task_merge` refuses `PROJECT_MERGE_RECORD_INVALID` or `FORMAL_PASS_MISSING`; `merge_gate_decision.py` (`decide_merge_gate`) refuses `REQUIRED_CHECK_MISSING` / `REQUIRED_CHECK_FAILED`. | would show |
| Cross-project evidence | `task_advance.py` (`_project_mode`, `_project_registration_refusal`) refuses `PROJECT_MODE_MISMATCH`; `project_check_store.py` (`_parse_record`) refuses `PROJECT_CHECK_MISMATCHED`; `evidence_binding.py` (`evidence_binding_status`) refuses `EVIDENCE_PROJECT_MISMATCH`; `merge_gate_decision.py` (`_check_single_required_check`) refuses `REQUIRED_CHECK_MISMATCHED`; `project_publish.py` (`merge_project_pull_request`) refuses `MERGE_PULL_REQUEST_REFUSED`. | would show |
| `NOT_TESTED` automatic merge | `merge_gate_decision.py` (`decide_merge_gate`) and `project_merge_gate.py` (`_automatic_without_review`) refuse `NOT_TESTED_AUTO_MERGE_FORBIDDEN`. However, `task_advance.py` (`_require_project_checks`) stops a zero-check project earlier at publish with `NOT_TESTED`, and `project_merge_decision.py` (`decide_project_task_merge`) refuses `PROJECT_MERGE_RECORD_INVALID` when no check-store record exists, so the merge gate's `NOT_TESTED_AUTO_MERGE_FORBIDDEN` is not reached via `task_advance.py`. | stopped early in `task_advance.py` |

## 3. The missing part, smallest first

Pieces are listed only for what Roadmap row A13.2 or its exit evidence asks for.
`github` checks and `remote` checks of a project are kept separate from `local`
checks.

| # | Outcome | Files written | Waits for |
| --- | --- | --- | --- |
| 1 | A `NOT_TESTED` (`checks: []`) project can publish its PR in `task_advance.py` (`_require_project_checks`) and reach `decide_project_merge` in `project_merge_decision.py` (`decide_project_task_merge`) so an automatic merge is rejected with `NOT_TESTED_AUTO_MERGE_FORBIDDEN` at the merge gate. | `task_advance.py`, `project_merge_decision.py`, and tests | Nothing |
| 2 | If A13.2 requires completing a manual merge on the local, no-CI (`NOT_TESTED`) path: store and verify `HumanAcceptance` per project and head and pass `merge_kind='manual'` from `task_advance.py` and `project_merge_decision.py`. | New `HumanAcceptance` store/CLI module, `project_merge_decision.py`, `task_advance.py`, and tests | Owner question 2 |
| 3 | Project `github` checks (apart from `local` checks): `project_merge_decision.py` (`decide_project_task_merge`) and `task_advance.py` (`_advance_project_merge`) read exact-head GitHub check runs (through `github_check_fetch.github_check_read` / `project_publish_gh`) instead of `_refuse_read`, so `github` checks can pass or refuse at merge. | `project_merge_decision.py`, `task_advance.py` (possibly `github_check_fetch.py`), and tests | Inspecting `github_check_fetch.py` and `github_check_flow.py` |
| 4 | Project `remote` checks (apart from `local` and `github` checks): implement the `remote` runner and evidence adapter using `evidence_binding_status`, and wire them into `check_evidence_assembly.py`, `project_check_step.py`, `project_merge_decision.py`, and `task_advance.py`. | New `remote` runner and gate modules, `check_evidence_assembly.py`, `project_check_step.py`, `project_merge_decision.py`, `task_advance.py`, and tests | Owner question 1 |
| 5 | Confirm unread dispatch/review/repair modules (`task_submission_cli.py`, `review_dispatch.py`, `review_repair.py`) and verdict posting in `_advance_project_review`, then complete the real A13.2 runs (positive target and named rejections) and record the evidence. | Only if a defect is found in those modules; otherwise a run record (no code) | Pieces 1–3 (or Piece 1 for local/no-CI only); Owner question 3 |

## Runs made and rulings, 2026-12-22

1. Real runs in the Owner's test repository `llmtool-dryrun-game` were made on
   2026-12-18, with local checks and without GitHub Actions or a remote test
   host: five project pull requests, numbers 1 to 5, went through llmtool, each
   to a merge by the advance command; the third ran from dispatch to merge on
   one Task. The records are comments on issue 2793. The table of pieces above
   did not know these runs.
2. By the Owner's word of 2026-12-19, relayed on the same issue, a project
   pull request follows the machine's formal review setting, and in that test
   repository passed checks are enough; so no further run there is needed to
   show a review or a repair, and question 3 below is answered for that
   repository.
3. Piece 1 can go, after the open changes to the advance command. A project
   without checks may publish its pull request, and the automatic merge is
   refused.
4. Piece 2 is not needed for this row: the row asks that the automatic merge
   without tests is rejected, and the user can still merge on GitHub by hand.
   So question 2 below is answered by the row.
5. Piece 3 is merged by pull request 4824, merge 1a883704; when llmtool decides
   the merge of a project's pull request, it reads the project's GitHub checks
   at the exact head. Piece 4 waits, since the row asks for local checks
   first and no user has asked for remote checks of a project.

Where it differs from the text above and from the questions below, this
section applies.

## State on main, 2026-12-23

1. Piece 1 is merged by pull request 4849, merge 1136af74. A project
   registered with an empty list of checks can publish its pull request; no
   check record is written, and nothing says that a check passed.
2. The automatic merge of such a pull request is refused at the merge gate
   with `NOT_TESTED_AUTO_MERGE_FORBIDDEN`, and the answer says that the
   project has no checks and that the user can merge the pull request on
   GitHub. Where the machine requires a formal review, the review comes first
   and the refusal follows its PASS. So the row on the automatic merge of a
   `NOT_TESTED` revision in the table of the four rejections no longer stops
   early.
3. Automatic tests cover this; no real run of a project without checks is
   recorded.
4. When the user merges such a pull request on GitHub by hand, llmtool does
   not notice it yet: the next advance gives the same refusal and the Task
   stays unfinished. This is the one piece found new; it is not merged.
5. A guide that tells a user how a project uses its own GitHub checks is
   merged by pull request 4865, merge 50a3a072.

Where it differs from the text above, this section applies.

## Remote mode ruling, 2026-12-23

1. Piece 4 in section 3 (`remote` runner and glue) no longer waits.
2. Question 1 in "Questions only the Owner can answer" below is answered by the Advisor ruling in [a13-2-remote-mode-options.md](a13-2-remote-mode-options.md#5-advisor-ruling-2026-12-23), which selects a user-owned SSH host as the first and only `remote` runner, classifies self-hosted GitHub Actions runners as `github`, and sets out the trust, per-check outcome, per-user `ssh` place setting, fresh-directory cleanup, and no-fallback refusal rules along with the ordered plan of code pieces (where Piece 1, `remote_check_runner.py`, is in work as a Task of its own).
3. `remote_check_setting.py` (`read_remote_check_setting`) is the reader of the
   user's setting that says on which SSH host the remote checks of a project
   run; it is merged by pull request 4900, merge 76bb22e4. Nothing calls it
   yet.
4. The Advisor has corrected the plan on 2026-12-23: local checks run before
   the push as now, and remote checks run after the pull request has the
   commit and before the merge, because the user's host takes the commit from
   the repository on GitHub; their results get a record of their own.
5. A project with a remote check is still refused by the advance command
   until the last of these pieces is merged.

Where it differs from the text above and from question 1 below, this section applies.

## Remote mode on main, after pull request 4971

1. The last piece of the plan in the section "Remote mode ruling,
   2026-12-23" is merged by pull request 4971, merge 39268bca, on
   2026-12-23. The pieces before it are the use of stored remote
   results by a merge decision, pull request 4916, merge fad8dc6b, and
   the module that runs the declared remote checks at one commit and
   keeps their results, pull request 4955, merge 565168a7.
2. A project may declare remote checks now. The command `task
   advance` runs them in the merge step, after the pull request has
   the commit and before a review and the merge, on the SSH host that
   the user names in `remote-checks.json`.
3. Before each check it makes sure that the Task may still act, and
   before the first one that the pull request is open and at exactly
   the recorded commit.
4. A check that fails, runs out of time or cannot be run stops the
   step with a fixed code, and nothing is merged.
5. Automatic tests show this with a stand-in for the host; no real
   run on a user's host is recorded, and the third real run (R3) is
   planned to make one.
6. One piece is open: a review that the user starts by hand does not
   yet read the record of the remote checks.

Where it differs from the text above, this section applies.

## Questions only the Owner can answer

All three questions are answered and kept as the record of what was asked.

1. For project `remote` checks ([a13-2-remote-mode-options.md](a13-2-remote-mode-options.md)): which runner option(s) should A13.2 support (user-owned SSH host, self-hosted CI runner, or user-hosted daemon), and what trust/verification bar is required? Answered by the ruling of the Advisor of 2026-12-23.
2. For the local, no-CI (`NOT_TESTED`) path: is rejecting `NOT_TESTED_AUTO_MERGE_FORBIDDEN` enough for A13.2, or must A13.2 also support a manual merge with a recorded `HumanAcceptance` (and how should `HumanAcceptance` be recorded and authorized)? Answered by point 4 of the section "Runs made and rulings, 2026-12-22".
3. Which external repository is authorized for the A13.2 real run, and should `formal_review_setting` be on or off there for showing formal review and one repair? Answered by point 2 of the section "Runs made and rulings, 2026-12-22".
