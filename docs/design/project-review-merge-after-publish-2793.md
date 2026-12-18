# Project review and merge after publish (#2793)

Design for the steps after publish of a project Task, read on main at
`711d64a6455c2d39e40a483594071b70c86399cb`. Later code pieces are cut
from section 6. Each fact names the module of the llmtool package it was
read from. Anything this note proposes is marked as proposed, and every
question it cannot settle from those modules is marked **Open**. It
decides no Owner question.

Earlier notes in this folder:
[project-publish-git-status-2793.md](project-publish-git-status-2793.md),
[project-checks-status-2793.md](project-checks-status-2793.md) and
[project-checks-run-before-push-2793.md](project-checks-run-before-push-2793.md).

## 1. What main does after publish

### Publish in project mode, by step

`task_advance.py`'s `_publish_task` runs these steps in order for a
project Task. Each one stops with the code shown.

| Step | Code on refusal |
| --- | --- |
| The target branch must be main (`project_target_branch_guard`) | that guard's `ProjectTargetBranchUnsupportedError.code` |
| `worktree_write` permission (`project_policy_gate.require_operation_permission`) | `PROJECT_PERMISSION_DENIED` |
| `branch_push` permission; a denial is kept and given at the push | `PROJECT_PERMISSION_DENIED` |
| Scan of the added commits' paths | `PUBLISH_COMMAND_FAILED` or an out-of-scope refusal |
| Paths that would trigger the guidance refresh, before staging | `PROJECT_GUIDANCE_UNSUPPORTED` |
| Staging and commit with the fixed identity | `PUBLISH_COMMAND_FAILED` or an out-of-scope refusal |
| Record the result on the project record | `PUBLISH_RESULT_RECORD_FAILED` |
| The kept push denial, if any | its code (`PROJECT_PERMISSION_DENIED`) |
| Declared checks (`_require_project_checks`) | `PROJECT_DECLARED_CHECKS_REFUSED`, `NOT_TESTED`, `PROJECT_CHECK_FAILED` or `PROJECT_CHECK_NOT_FINISHED` |
| Head read again after the checks | `PUBLISH_HEAD_MOVED` |
| Trust digest read again before the push (`_require_project_trust`) | `PROJECT_DECLARED_CHECKS_REFUSED` |
| Push of the exact tested head, never forced | `PUBLISH_PUSH_FAILED` or `PUBLISH_HEAD_MOVED` |
| Pushed head equals local head (`_require_published_head`) | `PUBLISH_HEAD_MOVED` |
| `pull_request_write` permission | `PROJECT_PERMISSION_DENIED` |
| Trust digest read again before the pull request | `PROJECT_DECLARED_CHECKS_REFUSED` |
| Find or open the pull request (`_project_publish_pr`) | `PUBLISH_GITHUB_FAILED` |

Publish then returns the pull request number and the head. The
`project_check_store.py` record for project, Task, head and trust digest
holds the check decision that let it go on.

### Every step after the recorded pull request

In `task_advance.py`'s advance entry, project mode is decided by
`_project_mode` before any worktree read. A refusal there is
`PROJECT_MODE_MISMATCH` or `PROJECT_SELECTION_UNAVAILABLE`. Then a
project Task is refused `PROJECT_STEP_UNSUPPORTED` when any of these
holds:

- `--merge` is asked;
- a pull request number is given, or an integration pull request;
- an executor override is given;
- the record already holds a pull request (`_pr_number(record, None)`).

This refusal comes before any GitHub read, D6 read, review claim or
repair. After publish the record holds the pull request, so on main
every later advance of a project Task stops here with
`PROJECT_STEP_UNSUPPORTED`. That covers tests, review dispatch, review
repair, completion, integration and merge.

Two more refusals on main come later in the same function and are
reached only while no pull request is recorded:

- `_repair_chain_refusal` gives `PROJECT_REPAIR_CHAIN_UNSUPPORTED`
  (section 5).
- After `decide`, any step other than `PUBLISH` is refused
  `PROJECT_STEP_UNSUPPORTED`, with the decided step in `decided_step`.

In project mode advance replaces its GitHub reader with
`_project_gh_refused`, which raises `PROJECT_GITHUB_CLI_UNSUPPORTED`.

### Other commands

- `task_submission_cli.py`: the test step of a project Task refuses
  `PROJECT_TESTS_NOT_WIRED` before any process starts.
- `task_submission_cli.py`: a project Task on a remote Claude host
  refuses `PROJECT_DEVELOPER_ROUTE_UNSUPPORTED`.
- `review_dispatch.py`: `dispatch_review` and `dispatch_arbiter` have
  project handling, described in section 2.
- **Open:** whether `task repair` (`task_submission_cli.py`'s
  `run_task_repair`, which calls `review_repair.repair_review`) refuses
  a project Task. `review_repair.py` is not in this note's read set.

## 2. Review

### Whether a project pull request needs a formal review

On main, llmtool's own pull requests follow the machine's formal review
setting through `formal_review_setting.required()`:

- In `task_advance.py`'s merge path, while the setting is off, no
  formal PASS is read. The Task's completion must be ready at this exact
  head (`_completion_ready_at`, else `MERGE_COMPLETION_NOT_READY`). A
  head that needs a security review needs its security PASS
  (`formal_review_setting.security_gate_code`). While the setting is on,
  a formal PASS claim at the head is required (`_merge_pass_claim`).
- In `task_advance.py`'s `DISPATCH_REVIEW` step, while the setting is
  off, no formal review is dispatched. The step goes on to completion or
  integration after the same security gate.
- In `task_submission_cli.py`'s task complete, while the setting is off,
  a pull request alone completes with no Reviewer Task.

Proposed: a project pull request follows the same setting in the same
way. No project setting of its own and no other rule. The setting is
read at the step, as for llmtool's own pull requests.

**Open:** whether the security gate of `formal_review_setting` applies
to a project pull request as it is. Which paths of a project need a
security review is not in this note's read set.

### How a Reviewer reads a project pull request

`review_dispatch.py`'s `dispatch_review` (and `dispatch_arbiter`)
already handle a project:

- `_review_project_config` compares the selected project
  (`LLMTOOL_PROJECT`) with the Developer worktree record's project.
  The record must be a whole project record of the selected project,
  with the project's no-environment marker and a common directory in
  the project's canonical repository. Otherwise it refuses
  `REVIEWER_D6_PROJECT_MISMATCH`. This runs before any claim is read or
  written and before any Reviewer worktree.
- `_refuse_unless_project_allows` refuses a Reviewer route whose
  provider the project did not declare or does not allow
  (`PROJECT_PROVIDER_UNDECLARED` or `PROJECT_PROVIDER_NOT_ALLOWED`).
- The Reviewer worktree is created and bound through the lifecycle
  script's project mode (`_create_d6` and `_bind_d6` pass `--project`).

Facts that a project review would meet and that this note cannot settle:

- **Open:** `_preflight` reads the pull request through
  `task_completion._github_get(f'pulls/{pr_number}')`. Which repository
  that reads is not visible in this note's read set. It must be the
  project's repository and never llmtool's own.
- **Open:** `_preflight` calls `task_completion.collect_git_snapshot`
  on the Developer worktree. Whether that runs through the protected
  runner of the earlier pieces is not visible in this note's read set.
- **Open:** `_create_issue_comment` posts the verdict with
  `repos/{owner}/{repo}/...`, resolved by `gh` from its working
  directory. In project mode that would be a comment in the project's
  repository. The status note records that publish writes no comment to
  a project's repository. Whether a verdict may be posted there, or must
  be kept only in the Task record, is an Owner question.
- Advance cannot dispatch a project review today, because of
  `PROJECT_STEP_UNSUPPORTED` (section 1).

## 3. The merge decision at the exact head

### Inputs that exist on main

- **The stored check decision.** `project_check_store.py`'s
  `load_project_check_record(project, task, head, trust_digest)` gives
  the record or `None`. A complete record has the declared check names,
  one entry per check with `PASS`, `FAIL`, `NOT_FINISHED` or `REFUSED`,
  and an overall decision (`PASSED`, `FAILED`, `NOT_FINISHED` or
  `REFUSED`). Publish goes on only with `PASSED` (`task_advance.py`'s
  `_require_project_checks`).
- **The trust digest.** `ProjectMode.trust_digest`, read by
  `task_advance.py`'s `_load_project` from the selected trust bytes,
  which must equal the selected trust's digest. `_require_project_trust`
  compares it again.
- **The GitHub check settings.** The registered trust's `ci_trust` and
  its `github` mode checks, validated by
  `project_checks.validate_project_checks`. The Task states that this
  project has none. That is not read here; the trust file is not in this
  note's read set. On main, `_declared_checks` refuses any `remote`
  check, and an empty declaration stops publish with `NOT_TESTED`. The
  checks note proposed refusing a project with GitHub checks only;
  whether `project_check_step.py` does so is not in this note's read
  set (**Open**).
- **The formal review result, where required.** As
  `merge_gate_decision.FormalPass(passed, head)`. The decision refuses
  `FORMAL_PASS_MISSING`, `FORMAL_PASS_INVALID`, `FORMAL_PASS_NOT_PASSED`
  or `FORMAL_PASS_HEAD_MISMATCH`.
- **The permissions and target branch.**
  `project_policy_gate.require_operation_permission(permissions,
  'merge')` and `require_target_branch(target_branch, requested)`.
  `write_operation_class.classify_write_action('pr_merge')` gives
  `merge`.

### The unused join of A13.2

Two modules join these, and nothing calls either on main.

- `project_merge_gate.decide_project_merge` takes the validated checks,
  `ci_trust`, the repository, the head, the `FormalPass`, the merge kind
  (`automatic` or `manual`), a GitHub read function and
  `local_results`. Then:
  - it plans GitHub checks (`github_check_plan`);
  - it reads each one through the read function
    (`github_check_reader`);
  - it assembles evidence (`check_evidence_assembly`);
  - it calls `merge_gate_decision.decide_merge_gate`;
  - its own refusal is `PROJECT_MERGE_GATE_INVALID`;
  - it never raises.
- `project_head_decision.decide_project_head` wraps it. It runs
  `project_local_checks_run.run_project_local_checks` on a work tree
  and reads results back with
  `local_check_result_store.load_local_check_results(project, head)`.
  Its own refusal is `PROJECT_HEAD_DECISION_INVALID`.

Proposed: take `project_merge_gate.decide_project_merge` directly, not
`decide_project_head`:

- `decide_project_head` runs the checks again, in the work tree and not
  in the private export of the checks note.
- It keys stored results by project and head only, not by Task and
  trust digest.
- The checks note forbids reusing a result by name and head alone.

The caller would build its inputs this way:

- `local_results` from the complete `project_check_store` record for
  the four keys, and only when its decision is `PASSED` and its check
  names equal the declared local checks;
- `formal_pass` from the review record at the head;
- `read` as a function that refuses, since this project has no GitHub
  check, so a planned GitHub check fails closed.

**Open:** these questions stay open.

- `decide_project_merge` wants each local result as a
  `local_check_runner.LocalCheckResult`. The store keeps only an outcome
  word per check. How a stored `PASS` becomes the evidence
  `check_evidence_assembly` accepts is not visible in this note's read
  set. Section 6 piece 2 settles it in code.
- `decide_merge_gate` always asks for a `FormalPass`; with `None` it
  refuses `FORMAL_PASS_MISSING`. The join has no form for "formal review
  not required". The way it should take the setting of section 2 (a new
  input, or a caller that stops before the join) is a design choice for
  the PM and Advisor.
- Which merge kind a project merge is: `automatic` or `manual`.
  `NOT_TESTED` never reaches the merge, because publish refuses it.

## 4. The merge itself

Proposed rules. Each one is a refusal before any GitHub call.

- **Only the Task's own pull request:** the number recorded by publish
  for this Task, in `ProjectMode.slug`. No number from the caller (main
  already refuses `--pr` in project mode) and no other pull request of
  the same branch.
- **Only into the registered target branch:** the pull request's base
  must equal `ProjectMode.target_branch`
  (`project_policy_gate.require_target_branch`, else
  `PROJECT_TARGET_BRANCH_MISMATCH`). Publish already refuses a target
  other than main.
- **Only with the merge permission:**
  `project_policy_gate.require_operation_permission(permissions,
  'merge')` must pass, else `PROJECT_PERMISSION_DENIED`. As the gate
  says, that allow is only an upper bound.
- **Never forced:** no admin override, no bypass of branch protection,
  and no change to the branch or its protection.
- **The head checked again just before:** read the pull request head
  right before the merge call, and require it to equal the head of the
  section 3 decision and of the stored check record. Proposed: also
  bind the merge call to that exact head, so that GitHub refuses a
  moved head. A difference stops with `PUBLISH_HEAD_MOVED` or a new
  fixed code. **Open:** which code.
- The trust digest is compared again before the call, as publish does
  (`_require_project_trust`).
- **The caller boundary:** the call is made from `project_publish.py`,
  the only module that may use the network leg. Like publish's pull
  request call, it names the project's repository and runs in a private
  empty directory. `task_advance.py` keeps `_project_gh_refused` for
  every other GitHub call in project mode.
- **What happens after:** **Open:** the cleanup of llmtool's own
  merges (`_fast_forward_after_merge`, `_record_own_merge_event` and
  lineage close in `task_advance.py`) and how much of it applies to a
  project merge. The installed checkout is llmtool's own and must not be
  fast-forwarded for a project merge.

**Owner authorization.** Merging in any repository other than the test
repository the Owner named needs the Owner's word naming that
repository. Per the status note, the Owner's answer so far does not
cover merging in a project's repository. The merge permission in a
project's trust is not that word. Building and testing the pieces
below with throwaway repositories runs nothing against a real one.
**Open:** whether merging in the named test repository itself is
already covered, or waits for a relayed Owner answer.

## 5. One review repair in project mode

### On main

- Every review repair of a project Task is refused. After publish, the
  recorded pull request makes advance refuse `PROJECT_STEP_UNSUPPORTED`
  before `decide` (section 1). So no `REPAIR_REVIEW` step is reached.
- `task_advance.py`'s `_repair_chain_refusal` refuses
  `PROJECT_REPAIR_CHAIN_UNSUPPORTED` in project mode in two cases, both
  before any fetch or Git read:
  - the chain has PM continuation repair members;
  - a review repair claim, or a member, started on another head than the
    D6 now has, so the full check would judge the chain.
- `task_submission_cli.py`'s `result_head_admitted` already has a
  project form: with `_result_project_mode` true it admits a head only
  as the recorded result plus main without a fetch
  (`_head_adds_only_main_without_fetch`), or as the end of a Task-bound
  repair chain judged with `project_mode=True` (`_repair_head_admitted`,
  main commit never fetched). `review_dispatch.py`'s `_preflight` uses it
  for a head newer than the recorded result.

### Proposed

Allow exactly one review repair of a project Task, with no
continuation members.

- The repair Task is a project Task of the same project, in the same
  D6, through the project route checks that exist for a Developer.
- Its result goes through the publish of section 1 again: record, the
  declared checks on the new head with a new store record, push and the
  existing pull request.
- A second repair, or any chain with continuation members, keeps
  `PROJECT_REPAIR_CHAIN_UNSUPPORTED`.

**Open:**

- How `_repair_chain_refusal`'s full check (which reads the
  authenticated main and calls `task_completion.ensure_main_commit`)
  gets a project form without a fetch.
- Whether `review_repair.repair_review` has any project handling. It is
  not in this note's read set.

## 6. Code pieces, in order

Each piece is one pull request. Its tests use throwaway repositories
and injected readers, never a real project.

1. **Review dispatch in project mode.** Let advance take the
   `DISPATCH_REVIEW` step for a project Task with a recorded pull
   request, following `formal_review_setting.required()` as in
   section 2, through `review_dispatch.dispatch_review`'s project
   handling. First settle in code the section 2 opens on the pull
   request read and the worktree snapshot. Every other step stays
   `PROJECT_STEP_UNSUPPORTED`. Merged, in pull request 4546.
2. **Merge decision.** In a new module, build the inputs of section 3
   from the `project_check_store` record, the trust and the review
   record, and call `project_merge_gate.decide_project_merge`. It has no
   caller yet. Its tests pin a refusal for each missing, stale or
   mismatched input. Merged, in pull request 4536.
3. **Merge call.** Add the exact-head merge to `project_publish.py`
   behind the rules of section 4. It has no caller yet. Its tests trace
   every GitHub call and check that it names the project's repository.
   Merged, in pull request 4537.
4. **Wiring the merge.** Advance's merge in project mode calls pieces 2
   and 3 in that order and stops on any refusal. Its first real use
   waits for the Owner's word naming the repository. Merged, in pull
   request 4540.
5. **One review repair.** Section 5, after piece 4. Merged, in pull
   request 4550.

Out of scope:

- registering a project;
- any credential or account;
- GitHub checks (`ci_trust`) for a project;
- `remote` checks;
- target branches other than main;
- the guidance refresh;
- PM continuation repairs;
- more than one review repair;
- labels, comments and closing pull requests in a project's repository;
- merges by any other path than advance;
- any change to llmtool's own merge path.

With these pieces, the project review and merge chain is complete on
main. A project pull request follows the same formal review setting as
llmtool's own, as the Owner's answer recorded on issue 2793, comment
7846691164. The earlier sections describe the design as proposed
before these pieces.
