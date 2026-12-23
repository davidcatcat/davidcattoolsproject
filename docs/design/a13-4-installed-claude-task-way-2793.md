# A13.4: the way of one Claude Task in an installed copy (#2793)

Status: **a reading of the code and no run.** No Task, push, pull request or
merge was made for this page. A walk with stand-ins
([installed_copy_walk.py](../../tools/llmtool/scripts/installed_copy_walk.py))
cannot go past the push either: from there on the real GitHub answers.

Source read: `46abf7455180b3c80b53ddf483cb44a08bdd2011`. File names without a
folder are in `tools/llmtool/llmtool/`; `scripts/` is `tools/llmtool/scripts/`.
Code is named by file and function, never by line.

The way is that of the first real run (R1): one project Task, llmtool installed
from the npm package, Claude as Developer on the user's own machine, local
checks, no formal review. Related pages:
[own-checkout needs](a13-4-own-checkout-needs-2793.md),
[readiness on main](a13-7-readiness-on-main-2793.md),
[R1 run sheet](../guides/a13-r1-run-sheet.md),
[first project Task](../guides/a13-first-project-task.md).

**Marks.** Each finding has one of three:

- **works**: the code shows no need that an installed copy cannot meet. It does
  not say that the step was seen to work.
- **stops with `CODE`**: the code refuses with that code under the condition named.
- **UNKNOWN**: the code read does not decide it; the reason is given.

**What the package holds.** `tools/llmtool/npm/build_tree.py`
(`ALLOWLIST_PATTERNS`, `_TOP_LEVEL_FILES`) packs the Python files of `llmtool`,
the project cards, the skills, `scripts/claude_bg_dispatch.py`,
`scripts/d6_worktree_lifecycle.py`, TreeGuard, `policy.json` and
`pyproject.toml`. It does not pack `sensitive-paths.json`,
`workflow-grants.json`, `worker-dispatch.json`, `developer-routes.json`,
`scripts/ci_path_classes.py` or `scripts/spec_preflight.py`.

## 1. New stops

Found by this reading and not among the three known ones in section 2. The
first five are on the straight way of R1; the others lie on a branch of it.

| No. | Step | Stops with | When |
| --- | --- | --- | --- |
| N1 | Start | `BLOCKED_WRITE_ISOLATION` | always, when Claude runs on Linux |
| N2 | Start | no code; the message `claude-developer config_dir is unavailable or invalid` | no account folder for the role is set |
| N3 | Start | `D6_CLAUDE_AGENT_REQUIRED` | the worktree was made with the command of the run sheet |
| N4 | Merge decision | formal review starts, then `REVIEWER_NOT_ALLOWED` or a code of N6 | `formal-review.json` was not written by hand |
| N5 | End | worktree kept with `UNIQUE_COMMITS` | the project was not fetched after the push, or GitHub removed the branch |
| N6 | Security review | `SECURITY_REVIEW_REQUIRED` | formal review is on; every pull request |
| N7 | Security review | `REVIEW_REMOTE_TEST_REQUIRED` | the review is started by hand |
| N8 | Security review | `SECURITY_REVIEWER_SAME_FAMILY` or `REVIEWER_NOT_ALLOWED` | Claude is the only AI |
| N9 | Publish | `PUBLISH_BINDING_UNAVAILABLE` | the project's `main` moved on GitHub during the Task |

### N1. Claude on Linux has no write boundary

`developer_routes/write_boundary.py` `for_platform()` knows only macOS
(`/usr/bin/sandbox-exec`) and gives `UnsupportedBoundary` elsewhere;
`task_submission_cli.py` `_claude_mac_write_boundary()` refuses that. It is the
same in a checkout, but the run sheet names "macOS or Linux".

- **Smallest repair:** name macOS as the only machine for R1 with Claude on the
  user's own machine. A Linux boundary would be a piece of its own.
- **Files:** `docs/guides/a13-r1-run-sheet.md`; for the larger way
  `developer_routes/write_boundary.py`.

### N2. Setup writes no account folder for the Claude role

`task_submission_cli.py` `_claude_developer_profile()` needs an absolute
`config_dir` from `role_config.py` `resolve_role()`. That comes only from
`config.yaml` (`accounts` and `roles`, or `config_dir` on the role) or from an
`LLMTOOL_ROLE_...` variable that names an account of that file. `setup_cli.py`,
`setup_guided.py`, `user_config_plan.py` and `user_config_places_plan.py` do not
write `config.yaml`; the install guide calls it optional, and the run sheet does
not name it. The `signin` value of `places.json` is not used in its place.

- **Smallest repair:** add the file to the run sheet and call it required for
  Claude in the install guide. A later piece can let setup write it and give the
  refusal a fixed code.
- **Files:** `docs/guides/a13-r1-run-sheet.md`,
  `docs/guides/a13-install-guide-draft.md`; later `user_config_plan.py`,
  `user_config_apply.py`, `setup_guided.py`, `task_submission_cli.py`.

### N3. The run sheet gives the wrong route name for the worktree

`project_cli.py` `run_project_worktree()` passes `--route` on unchanged as the
agent of the worktree, and `scripts/d6_worktree_lifecycle.py` accepts any
well-formed name. `task_submission_cli.py` `run_task_claude_delegate()` then
wants exactly `claude-developer`. Step 7 of the run sheet says `--route claude`;
the first-Task guide has the right name.

- **Smallest repair:** write `--route claude-developer` in the run sheet. If
  wanted, `run_project_worktree()` can refuse a name that is no Worker.
- **Files:** `docs/guides/a13-r1-run-sheet.md`; optionally `project_cli.py`.

### N4. "No formal review" is not the state after setup

`formal_review_setting.py` `required()` reads
`~/.config/llmtool/formal-review.json` and answers **required** when the file is
absent. No setup module writes it. So `task_advance.py`
`_advance_project_merge()` goes to `_advance_project_review()` instead of the
merge. With every Reviewer still paused the answer is `REVIEWER_NOT_ALLOWED`;
with one allowed it is N6 first, then `REVIEWER_ACCOUNT_UNCONFIGURED` (the
account folder of N2, for `claude-reviewer`) and `REVIEW_RULES_MAIN_UNREADABLE`
(`review_dispatch.py` `_review_rules()` needs llmtool's own checkout).

- **Smallest repair:** the run sheet has the user write
  `{"formal_review": "not_required"}` before the first Task. If it is to be the
  default without a hand-written file, setup asks and writes it, as it does for
  `single-ai-mode.json`.
- **Files:** `docs/guides/a13-r1-run-sheet.md`; for setup `user_config_plan.py`,
  `user_config_apply.py`, `setup_guided.py`.

### N5. After the merge the worktree is kept

`project_git_network.py` `push_commit()` pushes to the address of the
repository, so the push does not make `refs/remotes/origin/<branch>` in the
project. `task_end_worktrees.py` `_unique_commits()` then finds the commits
nowhere else. The way out for a squash merge, `_recorded_squash()`, wants a
GitHub merge event in the Task record; `_advance_project_merge()` stores the
squash commit only in `publish_operations`. It is the same in a checkout.

While the branch is still on GitHub, `git fetch origin` in the project clears
the hold. When GitHub has removed the branch and it was not fetched before, no
step of the way clears it.

- **Smallest repair:** `_recorded_squash()` also accepts the one
  `PROJECT_MERGED` entry of `publish_operations` that agrees with
  `merge_attempt` and `published_pr`. The guide says to fetch the project's
  `main` before the second look, because the worktree script checks the squash
  commit against `origin/main`.
- **Files:** `task_end_worktrees.py`, `docs/guides/a13-first-project-task.md`.

### N6. Every change counts as a change of a rule file

`sensitive_paths.py` `_list_path()` reads `sensitive-paths.json` beside the
package. The file is not packed, and an unreadable list makes `is_sensitive()`
answer yes for every path. So `review_result.py` `security_required()` is true
for every pull request, and `review_dispatch.py` `dispatch_review()` refuses the
formal review until a security review has passed.

- **Smallest repair:** pack the file: add it to `ALLOWLIST_PATTERNS`,
  `_TOP_LEVEL_FILES` and `_REQUIRED_FILES`. Whether llmtool's own list should
  judge a user's project at all is a separate question for the Advisor.
- **Files:** `tools/llmtool/npm/build_tree.py`,
  `tools/llmtool/tests/test_npm_build_tree.py`.

### N7. No way to start the security review of a project Task

`task_advance.py` `_advance_project_review()` starts only formal reviews. By
hand there is `task review-dispatch` with a version from 91 on, but
`review_dispatch.py` `_head_passes_test_gate()` wants a remote test receipt for
the commit, which a project with local checks does not have. Its exception for
documentation, `task_advance.py` `_pr_docs_only()`, loads
`scripts/ci_path_classes.py`, which is not packed, and so answers no. If a
GitHub read fails first, the code is `REVIEW_REMOTE_TEST_INPUT_UNREADABLE`.

- **Smallest repair:** for a project Task the gate accepts the passed private
  check record of the same commit (`project_check_store.py`
  `load_project_check_record()`) in place of the remote receipt.
- **Files:** `review_dispatch.py`; to start it from `task advance` also
  `task_advance.py`.

### N8. The same AI may not do the security review in an installed copy

`same_family_verdict.py` `security_allowed()` allows Claude to review Claude's
work in a user's own project. To know that the project is not llmtool's own,
`_own_project_of_user()` loads llmtool's own trust file. An installed copy has
none, the load raises `TRUST_MISSING`, and the answer is no. With
`claude-reviewer` named, or as the only choice in `reviewers.json`, the code is
`SECURITY_REVIEWER_SAME_FAMILY`; with the built-in list it is
`REVIEWER_NOT_ALLOWED`, because `codex-reviewer` stays a candidate but is paused.

- **Smallest repair:** when the running copy is an installed one and its own
  trust file is missing, treat the selected project as the user's own, as
  `scripts/d6_worktree_lifecycle.py` `_own_trust_for_project()` does. Any other
  trust error still answers no.
- **Files:** `same_family_verdict.py`, reusing the check in `worker_dispatch.py`
  (`_installed_layout()`, `_own_trust_file_missing()`).

### N9. A moved main stops the publish

`task_advance.py` `_publish_base_commits()` needs a published commit that is
present in the project: the branch on GitHub, `main` as GitHub has it now, or
the recorded main of the Task. A first publish has no branch yet, and a project
Task with local checks has no recorded main (step 2). If `main` moved after the
user's fetch, none is left. It is the same in a checkout.
`git fetch origin main` in the project and a second `task advance` go on.

- **Smallest repair:** name the fetch beside this code in the guide. In code,
  the project's network leg could fetch the `main` commit that GitHub just named.
- **Files:** `docs/guides/a13-first-project-task.md`; for the code
  `task_advance.py`.

### Gap without a stop

With formal review off, nothing on the project's merge way asks for a security
review: see step 9. With Claude as Developer the rule files themselves are
stopped earlier (step 8); another Developer could bring a file under
`.claude/skills/` this far. The guide
[Optional user settings](../guides/optional-user-settings.md) says that a needed
one stays needed. The code goes on where the guide says it stops.

## Decisions of 2026-12-23

These repairs are decided and not all merged; see
[State on main, 2026-12-23](#state-on-main-2026-12-23).

- **N1:** the first run uses a Mac; a boundary for Linux is not planned for
  version 1.
- **N2, N3, N4, N5 and N9:** the run sheet and the guides are corrected; for N4
  setup gets an optional field, and for N5 the end of a Task accepts the stored
  merge as evidence.
- **N6:** `sensitive-paths.json` is not packed, because it is about llmtool's
  own files; for a user's own project only `AGENTS.md`, `CLAUDE.md` and files
  under `.claude/skills/` ask for a security review.
- **Gap without a stop:** the code will follow the guide, so llmtool does not
  merge a change of such a file without its security review.
- **N7 and N8:** repaired after the first run, which touches no such file.

## State on main, 2026-12-23

Source: `main` after pull request 4944 (merge `1eadca0c`). These repairs are
shown by tests and by walks with stand-ins, not by a real run.

- **Section 2 — worktree script (pull request 4942, merge `2281256c`):**
  `scripts/d6_worktree_lifecycle.py` (`_own_llmtool_import_paths()`,
  `_llmtool_modules()`) puts the packed `python` and `_vendor` folders first on
  `sys.path` instead of looking one folder too deep.
- **Section 2 — record of the result (pull request 4946, merge `935bd6ad`):**
  `task_advance.py` (`_record_d6_result()`) locates the worktree script in an
  installed copy rather than only in a checkout.
- **Section 2 — role cards (pull request 4908, merge `e6491035`; pull request
  4947, merge `43f45f73`; pull request 4975, merge `75d8b4fe`):**
  `card_source.py` (`running_source()`, `build_package_cards()`) and
  `skill_ledger.py` (`pin_dispatch()`, `record_card_delivery()`) build
  Developer role cards from the verified installed package and record
  package-form pins and receipts without a checkout.
- **N1, N3 and N9 (pull request 4977, merge `68dbe9c6`):**
  [R1 run sheet](../guides/a13-r1-run-sheet.md) and
  [first project Task](../guides/a13-first-project-task.md) name macOS as the
  machine for `claude-developer` (N1), pass `--route claude-developer` to
  `project worktree` (N3), and tell the user to run `git fetch origin main`
  before a retry when `main` moved (N9).
- **N2 (pull request 4977, merge `68dbe9c6`; pull request 4978, merge
  `f9a9c3fa`):** [R1 run sheet](../guides/a13-r1-run-sheet.md),
  [first project Task](../guides/a13-first-project-task.md), and
  [install guide draft](../guides/a13-install-guide-draft.md) state that
  `config.yaml` with the `claude` account and `claude-developer` role must be
  written by hand; setup does not write the account folder on this `main`.
- **N4 (pull request 4970, merge `2c135058`):** `user_config_plan.py`
  (`INPUT_DECLARATION`, `_plan_formal_review()`) plans `formal-review.json`
  from the optional `formal_review` setting so setup can write
  `"not_required"`.
- **N5 (pull request 4959, merge `4f36a236`; pull request 4976, merge
  `ad50f74f`):** `task_end_worktrees.py` (`_recorded_squash()`,
  `_project_squash_commits()`) accepts `PROJECT_MERGED` and
  `PROJECT_MERGE_FOUND` entries in `publish_operations` as squash-merge
  evidence, and [first project Task](../guides/a13-first-project-task.md)
  tells the user to fetch `origin` before `worktree-second-look`.
- **N7 (pull request 4964, merge `ac8d57b3`):** `review_dispatch.py`
  (`_head_passes_test_gate()`) accepts a project Task's passed local check
  record in place of a remote test receipt for the security review gate.
- **N8 (pull request 4963, merge `6776beac`):** `same_family_verdict.py`
  (`own_project_of_user()`, `_apart_from_running_copy()`, `security_allowed()`)
  treats a project apart from the running installed copy as the user's own
  when `llmtool`'s own trust file is absent, allowing a same-family security
  verdict in single-AI mode.
- **Still open on this `main`:** N6 (`sensitive-paths.json` is not packed),
  the gap without a stop (no security review is requested at merge when formal
  review is off), and the record of the delivered cards for a session in an
  installed copy.

Where this section differs from the text above and below, this section
applies.

## 2. The three known stops

Their pull requests were not read here, only the code at the source above.

| Pull request | Step | What stops |
| --- | --- | --- |
| 4942 | Worktree, and again at the end | `scripts/d6_worktree_lifecycle.py` `_llmtool_modules()` looks for the package one folder too deep in the packed tree, so the script does not find its modules. It then cannot tell that it is installed, asks for llmtool's own trust file and stops with `TRUST_MISSING`. |
| 4947 | Start | The role cards need a checkout: `task_submission_cli.py` `_developer_card_prefix()` calls `own_repository_cards.py` `resolve_card_root()`; stops with `TRUST_MISSING`. This is only the first part; two more parts follow under issue 2793. |
| 4946 | Commit | `task_advance.py` `_record_d6_result()` loads the worktree script from its place in a checkout; stops with `PUBLISH_RESULT_RECORD_FAILED`. |

## 3. The way, step by step

"Reads" names only what an installed copy may lack. Where a step lists a known
stop, the marks after it say what the code shows once that stop is gone.

### Step 0. Before the start: settings and worktree

| File and function | Reads | Mark |
| --- | --- | --- |
| `cli.py` `main()`, `source_freshness.py` `require_fresh_source()` | the package's own manifest, no checkout | **works**; a changed package stops with an `LLMTOOL_ARTIFACT_...` code |
| `project_cli.py` `run_project_worktree()` | the packed worktree script | **works** for finding the script |
| `scripts/d6_worktree_lifecycle.py` `_llmtool_modules()` | the llmtool modules, from a process of its own | **stops with `TRUST_MISSING`** (known, 4942) |
| same, `_own_trust_for_project()` | llmtool's own trust file; its absence is accepted in an installed copy | **works**; the folder `~/.config/llmtool` must have mode `0700`, which `project_files_read.py` `read_registry()` already demands at registration |
| same, `_own_treeguard_root()` | TreeGuard, which is packed | **works** |

### Step 1. Start of the Developer

`task_submission_cli.py` `run_task_delegate_checked()`, `run_task_delegate()`,
then `run_task_claude_delegate()`:

| File and function | Reads | Mark |
| --- | --- | --- |
| `read_scope_advice.py` | `scripts/spec_preflight.py`, not packed | **works**: only the advice is missing; errors do not stop the start |
| `task_submission_cli.py` `_check_delegate_repair_cap()` | `policy.json`, packed | **works** |
| `run_task_claude_delegate()`, agent of the worktree | the name given with `--route` | **stops with `D6_CLAUDE_AGENT_REQUIRED`** for the name in the run sheet (N3) |
| `worker_dispatch.py` `evaluate()` | the user's `worker-dispatch.json`; llmtool's trust file is not needed | **stops with `OWNER_PAUSED`** as setup leaves it, on purpose; **works** after the user allows `claude-developer`, as the run sheet says |
| `developer_routes/base.py` `validate_workflow_grants()` | `workflow-grants.json`, not packed, and only when a path is under `.github/workflows` | **works** for other paths; such a path **stops with `WORKFLOW_GRANT_REFUSED`** |
| `developer_routes/__init__.py` `load_route_config()` | the user's `developer-routes.json`; the shipped one is not packed | **works** when setup was given the Claude route |
| `_claude_developer_profile()` | `config.yaml`, which setup does not write | **stops without a code** (N2) |
| `developer_place_selection.py` `select()` | `places.json` and `deployment.json`, which setup can write | **works** for the own machine |
| `shutil.which('claude')` in `run_task_claude_delegate()` | the program `claude` on `PATH` | **works** when it is installed; otherwise stops without a code, `Claude executable is unavailable` |
| `_claude_mac_write_boundary()` | `/usr/bin/sandbox-exec` | **works** on macOS; on Linux **stops with `BLOCKED_WRITE_ISOLATION`** (N1) |
| `_developer_card_prefix()` | a checkout and Git history of llmtool | **stops with `TRUST_MISSING`** (known, 4947) |
| the run of `claude` itself | the user's sign-in and the boundary of the system | **UNKNOWN**: whether the installed `claude` version runs inside the boundary, and whether it gets a command tool, is decided by the run and not by the code |

### Step 2. The Developer's answer

| File and function | Reads | Mark |
| --- | --- | --- |
| `task_submission_cli.py` `_record_skill_delivery()` | the same checkout as the cards | does not stop; prints `CLAUDE_SKILL_LEDGER_OUTCOME_UNKNOWN` (belongs to 4947) |
| `run_task_direct_result_event()`, `skill_gate.py` `check_completion()` | the record of the delivered cards | **UNKNOWN** after 4947: a card pin without a delivery record stops with `SKILL_DELIVERY_RECEIPT_MISSING`; what 4947 records was not read |
| `_direct_result_tests()` | nothing of llmtool | **stops with `PROJECT_TESTS_NOT_WIRED`** in the callback, in a checkout too |

The last line ends only the callback. The Developer stays
`DEVELOPER_RESPONDED`, the command ends with exit code 1, and `task_advance.py`
`decide()` still chooses the publish step. A user must know that this exit code
is no failure of the Task. Because the callback ends here, no main commit is
recorded (N9).

### Step 3. Commit

`task_advance.py` `advance()`, `_advance_step()`, `_publish_task()`:

| File and function | Reads | Mark |
| --- | --- | --- |
| `_project_mode()`, `_load_project()` | the project's trust file, and `owner-anchors.json`, which setup does not write | **works** after the user wrote it by hand, as the run sheet says; otherwise **stops with `PROJECT_IDENTITY_UNVERIFIED`** |
| `project_git_runner.py` `run_project_git()` | `/usr/bin/git` | **works**; without it **stops with `PROJECT_GIT_UNAVAILABLE`** |
| `project_git_network.py`, the first question to GitHub | `gh` and the AI sign-in in `~/.config/gh-ai` | **works** by reading; not run |
| `_publish_base_commits()` | `main` of the project as GitHub has it | **stops with `PUBLISH_BINDING_UNAVAILABLE`** when it moved (N9); otherwise **works** |
| `developer_diff_screen.py` `developer_diff_sensitive()` | no file beside the source | **works** |
| `_publish_task()`, commit | nothing of llmtool | **works** |
| `_record_d6_result()` | the worktree script, in the place of a checkout | **stops with `PUBLISH_RESULT_RECORD_FAILED`** (known, 4946) |
| `scripts/d6_worktree_lifecycle.py` `_record_project_result()` | `policy.json`, packed | **works** |

### Step 4. Local checks

`task_advance.py` `_require_project_checks()`, then `project_check_step.py`
`publish_checks()` and `selfdev_local_check.py` `run_exported_local_check()`.

- **Reads:** the project's declared checks and an export of the commit; nothing
  of llmtool's checkout.
- **works.** A failing check **stops with `PROJECT_CHECK_FAILED`**, on purpose.
- The checks run with an empty environment and only the system folders
  `/usr/bin`, `/bin`, `/usr/sbin` and `/sbin` on `PATH`. The checks of the run
  sheet (`echo`, `sh`) are found there. A program from Homebrew, nvm or
  `/usr/local/bin` is not found by its bare name. For any other check the mark
  is **UNKNOWN**, because it depends on the project.

### Step 5. Push

`task_advance.py` `_require_project_trust()`, `project_git_network.py`
`push_commit()`, `task_advance.py` `_require_published_head()`.

- **Reads:** the project's trust file, `gh`, the AI sign-in, the network;
  nothing of llmtool's checkout.
- **works** by reading; a refusal of GitHub **stops with `PUBLISH_PUSH_FAILED`**.
- **UNKNOWN:** the answer of the real GitHub (rights of the AI account, rules on
  the branch). No walk with stand-ins shows it.

### Step 6. Pull request

`task_advance.py` `_project_publish_pr()` through `project_publish.py`
`project_publish_gh()`.

- **Reads:** as for the push.
- **works** by reading; a refusal **stops with `PUBLISH_GITHUB_FAILED`**, a
  failed record with `PUBLISH_PR_RECORD_FAILED`.
- **UNKNOWN:** the answer of the real GitHub.

### Step 7. Merge decision

| File and function | Reads | Mark |
| --- | --- | --- |
| `formal_review_setting.py` `required()` | `formal-review.json`, which setup does not write | without it the formal review starts and stops (N4) |
| `project_merge_decision.py` `decide_project_task_merge()` | the private check record of this commit | **works** with the review off and at least one passed check |
| same | an empty list of checks | **stops with `NOT_TESTED_AUTO_MERGE_FORBIDDEN`**, on purpose |
| same | a missing or other record | **stops with `PROJECT_MERGE_RECORD_INVALID`** |

### Step 8. The change touches a rule file by path

Two rules of the code stop such a change before any pull request, in a checkout
too:

- **A path with a folder `.claude`** in the write list, so also
  `.claude/skills/`: `developer_routes/claude.py` `validate_request()` **stops
  with `CLAUDE_PROTECTED_WRITE`** in step 1, before Claude runs.
- **`AGENTS.md` or `CLAUDE.md` in the project's root:** `task_advance.py`
  `_publish_task()` compares the paths with `GUIDANCE_FILES` of
  `guidance_refresh.py` and **stops with `PROJECT_GUIDANCE_UNSUPPORTED`** in step
  3, before the commit. Files of the same name in a subfolder are not meant.

So with Claude as Developer no change of these files reaches the security
review of step 9.

### Step 9. A security review is needed because a rule file is touched

`review_result.py` `_is_security_rule_file()` counts `AGENTS.md`, `CLAUDE.md`
and everything under `.claude/skills/`, and then asks the list of
`sensitive_paths.py`. In an installed copy that list is missing, so every file
counts (N6).

| Case | File and function | Mark |
| --- | --- | --- |
| Formal review off (the way of R1) | `task_advance.py` `_advance_project_merge()` does not call `formal_review_setting.py` `security_gate_code()` | **works**, in the sense that nothing stops: the pull request is merged and no security review is asked for, whatever file it changes |
| Formal review on | `review_dispatch.py` `dispatch_review()` | **stops with `SECURITY_REVIEW_REQUIRED`** for every change (N6); with `SECURITY_REVIEW_REQUIRED_UNKNOWN` when GitHub cannot be read |
| Security review started by hand | `review_dispatch.py` `cli_test_gate_refusal()` | **stops with `REVIEW_REMOTE_TEST_REQUIRED`** (N7) |
| behind it, choice of the Reviewer | `_select_reviewer()`, `same_family_verdict.py` `security_allowed()` | **stops with `SECURITY_REVIEWER_SAME_FAMILY`** or **`REVIEWER_NOT_ALLOWED`** when Claude is the only AI (N8) |
| behind it, account of the Reviewer | `dispatch_review()` | **stops with `REVIEWER_ACCOUNT_UNCONFIGURED`** for `claude-reviewer` without an account folder (as N2) |
| behind it, rules for the Reviewer | `_review_rules()`, `own_repository_rules.py` `resolve_rules_main()` | **stops with `REVIEW_RULES_MAIN_UNREADABLE`**: needs a checkout and GitHub `main` of llmtool. Already listed on the readiness page |

So a security review cannot be completed in an installed copy today. If the gap
in section 1 is closed by asking for one on the project's merge way, N6, N7, N8
and the rules for the Reviewer have to be repaired first; otherwise every Task
of an installed copy would stop there.

### Step 10. Merge

`project_publish.py` `merge_project_pull_request()`, called by `task_advance.py`
`_advance_project_merge()`.

- **Reads:** the project's trust file, `gh`, the AI sign-in; nothing of
  llmtool's checkout.
- **works** by reading. Refusals before or at the merge carry
  `PROJECT_PERMISSION_DENIED`, `PROJECT_TARGET_BRANCH_MISMATCH` or a
  `PROJECT_MERGE_...` code.
- **UNKNOWN:** the answer of the real GitHub, for example a rule that wants a
  review or forbids a squash merge.
- No call to the stored consent (`external_write_consent_store.py`) was found in
  the publish and merge functions named here; the permissions of the project's
  trust file decide.

### Step 11. End of the Task and its worktree

| File and function | Reads | Mark |
| --- | --- | --- |
| `task_status.py` `derive_state()` | the merge in the Task record | **works**: the Task counts as `COMPLETED` |
| `task_advance.py` `advance()` | nothing | does not clean up in project mode; the user runs `task worktree-second-look` with `--execute` |
| `task_worktree_second_look.py` `second_look()` | all Task records of the project | **works** for choosing the Task |
| `task_end_worktrees.py` `_process_uses()` | the program `lsof` in `/usr/sbin` or `/usr/bin` | **works** where it is present; without it the worktree is kept with `FACT_UNKNOWN:process_in_use` |
| same, `_unique_commits()`, `_recorded_squash()` | a remote branch in the project, or a merge event | the worktree is kept with **`UNIQUE_COMMITS`** (N5) |
| same, `_lifecycle_remove()` | the packed worktree script | finds the script, which then stops as in step 0 (known, 4942); the worktree is kept, **with `LIFECYCLE_RESULT_UNKNOWN`** as the reason |
| `scripts/d6_worktree_lifecycle.py` `_retire_plan()`, `_treeguard_plan()` | TreeGuard, packed; `lsof` | **UNKNOWN** in an installed copy: this part cannot start before 4942 is repaired, and no run of it is recorded |

A kept worktree does not undo the end of the Task: the merge is already stored.

## 4. What stays UNKNOWN

- Whether 4942, 4946 and 4947 clear their steps completely: they were not read.
  For 4942 the removal at the end uses the same function in a process of its
  own, so it should be tried there too.
- Whether `claude` runs inside the macOS boundary as the installed copy starts it.
- Every answer of the real GitHub at push, pull request and merge.
- Whether a check of a real project finds its programs (step 4).
- Whether further stops stand behind the ones named. A reading follows the code
  past a stop, but only a run shows that nothing else is in the way.
