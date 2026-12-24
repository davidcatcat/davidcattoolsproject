# A13.7 Acceptance Plan: Runs R1, R2 and R3 (#2793)

**Plan only.** This page allows no run, install, external repository write or
publication by itself. Recorded evidence holds no secrets, tokens,
credentials, real account names, real host names or private paths (replace
home paths with `<home>`; follow [the run evidence check guide](../guides/a13-run-evidence-check.md)). The earlier fifteen-scenario draft is in the Git
history.

This plan covers runs R1, R2 and R3 of the
[2026-12-12 inventory](a13-requirements-inventory-20261212.md) (section 4), in
the form of [Running two projects at once](../guides/a13-3-two-project-run.md).
R1 is **done** (recorded on 2026-12-23 in [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985)).
R2 is **done** on 2026-12-24 (recorded in [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649);
the run was not a clean one and its findings are in the record), except its
parts on a remote Developer host and on a full or unreachable host, which are
**out of scope for version 1** per the Owner's 2026-12-24 decision (relayed
from the chat with the Owner, not a comment by the Owner): version 1 does not
support the development of a user's own project on a remote host, `#4478` waits
for a later version, and a project Task on a remote Claude or OpenCode host
stays refused with `PROJECT_DEVELOPER_ROUTE_UNSUPPORTED`. Checks with mode
`remote` (covered by R3) and remote hosts for the development of `llmtool`
itself are not touched by that decision and stay as they are. R3 is **done** on
2026-12-24 (recorded in [issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769);
with its limits, and an npm run that is really interrupted stays not
verified). On 2026-12-24, the Owner also decided on one further run before
the release: Claude is the PM in a separate account, the user only talks in the
chat, and the run fails when the user must paste a command, sign-ins apart. R4
(Codex-only loop) is out of scope for version 1 per the Owner's 2026-12-23
answers on the [readiness page](a13-7-readiness-on-main-2793.md), and Android
and iOS remain not verified. Commands are not repeated here; each step links
the page and section that holds its commands. What the read pages do not show
is marked **open** and not guessed.

---

## R1 — Claude only, own machine, local checks, clean install

**Done (2026-12-23):** recorded in [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985)
on the Owner's Mac (macOS 15.8 on Intel) in a clean separate account with a
locally packed package from `main` after pull request 5021 (merge `720c96f1`),
in the public practice repository `llmtool-dryrun-game`, with Claude as
Developer without a command tool and formal review set to not required. Follow
the prepared files, the seven steps and the record form on [the R1 run sheet](../guides/a13-r1-run-sheet.md).

Covers: Claude only; own machine only (no remote host, no GitHub Actions);
local test back end; npm install on a clean machine. Also includes **a project
without checks (`NOT_TESTED`)** and **a change of a project's settings**, plus
the setup, consent, local-check and `NOT_TESTED` refusals (tried once here).

### What must be there before

- A clean user account on a Mac with no original repository checkout and no
  Owner-specific paths, plus Python 3.9+, Node.js/npm and the `claude` CLI on
  `PATH` ([Clean-machine check guide](../guides/a13-4-clean-machine-check.md),
  "Rules before you start"). Per the [capability matrix](a13-7-capability-matrix.md):
  macOS on Intel is **Supported** (by R1 on macOS 15.8 x86_64 in a clean
  separate account on the Owner's Mac, with the limits recorded there); macOS on
  ARM is **Not verified**; Linux ARM64 is **Supported** for install, setup and
  `doctor` (without Issue-to-merge development); Linux x86_64 is **Not
  verified**; and Windows is **Not verified** (not part of version 1). The
  Developer start on the user's own machine is macOS-only, because
  `for_platform` in `tools/llmtool/llmtool/developer_routes/write_boundary.py`
  returns the write boundary for macOS only and on Linux the start is refused
  with `BLOCKED_WRITE_ISOLATION`. A Linux machine can still show installation,
  setup, registration of a project and the worktree, but not the start of the
  Developer.
- An authorized external repository and GitHub sign-in for the user and AI
  account ([Install guide draft](../guides/a13-install-guide-draft.md), "Set up your GitHub logins and AI sign-in").
- Owner 2026-12-23 answers (given on the [readiness page](a13-7-readiness-on-main-2793.md)):
  a single-AI user may use the same AI for rule-file security review in an own
  project (marked same-AI); local Workers may be enabled without an issue/PR
  link, starting `PAUSED`; no per-project money or token limit in version 1.

### Steps in order

| # | Step | Page and section with commands | What must be seen to count |
| --- | --- | --- | --- |
| 1 | Pack the npm artifact and install it in a clean user home | [Clean-machine check guide](../guides/a13-4-clean-machine-check.md), "Step 1: Pack the npm package locally and install from that file" (1a and 1b) | Local pack exits `0` with artifact digest; `npm install --global --prefix` installs without administrator rights; `llmtool --help` exits `0` with no launcher refusal. |
| 2 | Run first-run setup (guided and non-interactive) and check readiness and roles | [Clean-machine check guide](../guides/a13-4-clean-machine-check.md), Steps 2, 3 and 5; [Install guide draft](../guides/a13-install-guide-draft.md), "Step 4: Run `llmtool doctor`", "Step 5: Run `llmtool setup`", "Choose models and roles after setup" | Both `--plan`/`--apply` and guided `llmtool setup` exit `0` and print `result=applied`; all Workers start `PAUSED`; `llmtool doctor` and `llmtool roles` report expected readiness and role lines with no secrets or `config_dir` paths. |
| 3 | Try setup and paused-dispatch refusals once | [Clean-machine check guide](../guides/a13-4-clean-machine-check.md), "Step 6: Check paused dispatch, blocked readiness, and interruption behavior" (6a and 6b) | Workers default to `PAUSED`; missing input, non-appliable plan, digest mismatch and non-TTY guided run exit `1` with their named refusal codes (`SETUP_CLI_INPUT_INVALID`, `SETUP_CLI_PLAN_NOT_APPLIABLE`, `SETUP_CLI_PLAN_DIGEST_MISMATCH`, `SETUP_GUIDED_TTY_REQUIRED`) and write nothing. |
| 4 | Configure GitHub logins, register the project and grant consent | [Install guide draft](../guides/a13-install-guide-draft.md), "Set up your GitHub logins and AI sign-in", "Step 6: Register a project", "Step 7: Grant consent interactively" | `llmtool doctor` reports `GITHUB_IDENTITY_OK`; `project register --plan/--apply` exits `0`; `consent grant` records consent after typing `yes <key>`. |
| 5 | Try **a project without checks (`NOT_TESTED`)** and its automatic-merge refusal once | [Install guide draft](../guides/a13-install-guide-draft.md), "First run when no checks are configured (NOT_TESTED)"; [A13.2 gap](a13-2-gap-on-main-2793.md), "The four named rejections" and "Runs made and rulings, 2026-12-22" | With `checks: []`, the PR publishes (`NOT_TESTED` recorded with scope and reason, never `PASS`); automatic merge is refused with `NOT_TESTED_AUTO_MERGE_FORBIDDEN` (no separate validation command exists or is needed). |
| 6 | Try **a change of a project's settings** and consent lapse once | [Install guide draft](../guides/a13-install-guide-draft.md), "Changing a registered project's settings" and "Step 7: Grant consent interactively" | `project update --plan/--apply` updates `checks` (adding local checks), `data_class` or `allowed_providers` and writes `trust.previous.json`; `consent show` reports consent `lapsed (the project trust file changed)`; `consent grant` re-grants consent. |
| 7 | Run one real Issue to merged PR with local checks and one failed-check refusal | [Running two projects at once](../guides/a13-3-two-project-run.md), "The run" (Task record, fetch, worktree, delegate, advance); [A13.2 gap](a13-2-gap-on-main-2793.md), section 2 | A deliberately failing local check refuses with `PROJECT_CHECK_FAILED` / `DECISION_FAILED`. With local checks passing, one real Issue advances through PR to `PROJECT_MERGED` / `PROJECT_MERGE_DONE` using only local checks (same-AI review marked as such where required). *(Single-project installed-tree end-to-end guide page is **open**.)* |

### Evidence to record for R1

- Platform, `main` commit at start, artifact version and digest, and non-secret
  command transcripts (exit statuses and output/refusal lines) for Steps 1–7.
- Project key, Task number, PR, merge commit, start and end times, and
  confirmation that `NOT_TESTED_AUTO_MERGE_FORBIDDEN`, consent lapse after
  `project update`, and `PROJECT_CHECK_FAILED` were observed once.

---

## R2 — Several AIs, remote Developer host, GitHub checks, second project

**Done (2026-12-24):** recorded in [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649).
The run was not a clean one, and its findings are in the record. Per the
Owner's 2026-12-24 decision (relayed from the chat with the Owner, not a
comment by the Owner), version 1 does not support the development of a user's
own project on a remote host (`#4478` waits for a later version), and a project
Task on a remote Claude or OpenCode host stays refused with
`PROJECT_DEVELOPER_ROUTE_UNSUPPORTED` (`task_submission_cli.py`:
`_refuse_project_remote_claude_at_delegate`, `_refuse_project_remote_claude`,
`_refuse_project_remote_opencode_at_delegate`; `agy` via
`run_task_agy_delegate`, `codex` via `run_task_codex_delegate`, and `gw-agent`
via `run_task_gw_agent_delegate` run locally only and have no remote Developer
host runner). Therefore, the parts of R2 on a remote Developer host and on a
full or unreachable host are **out of scope for version 1** and no longer
waiting; the other points of R2 are **done** with the link above. Checks with
mode `remote` (covered by R3) and remote hosts for the development of `llmtool`
itself are not touched by this decision and stay as they are.

Covers: several AIs; GitHub test back end; a second project, isolation and
equal Issue numbers (with R1's project); and **the removal of a project from the
list**, plus cross-project and review refusals (tried once here), with the
remote Developer host and full-host parts out of scope for version 1. Run
sheet: [A13.7 R2 run sheet](../guides/a13-r2-run-sheet.md).

### What must be there before

- **R1 completed first** (R1 is done: [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985); R2 runs alongside R1's registered project).
- Second project: a new small private repository made only for R2, authorized
  for registering, publishing and merging by Owner 2026-12-23 answers 5 and 11
  on the [readiness page](a13-7-readiness-on-main-2793.md), after the PM
  confirms its name, place and push/merge rights with the Owner.
- Both projects use the same GitHub account (Owner 2026-12-23 answer 6); an
  unregistered account is refused.
- AI CLIs and accounts for several AIs (local `claude`, `codex`, `opencode`,
  `agy` as configured); remote Developer host(s) with several places and a
  second host are **out of scope for version 1** per the Owner's 2026-12-24
  decision (`#4478` waits for a later version; project Tasks on a remote Claude
  or OpenCode host stay refused with `PROJECT_DEVELOPER_ROUTE_UNSUPPORTED` in
  `task_submission_cli.py`).

### Steps in order

| # | Step | Page and section with commands | What must be seen to count |
| --- | --- | --- | --- |
| 1 | Configure several AIs, remote Developer hosts/places and GitHub test back end | [Install guide draft](../guides/a13-install-guide-draft.md), "Choose models and roles after setup" and "Step 5: Run `llmtool setup`"; [Clean-machine check guide](../guides/a13-4-clean-machine-check.md), Steps 2 and 5; [A13.7 R2 run sheet](../guides/a13-r2-run-sheet.md), Step 1 | **Done** ([issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649), not a clean run; findings in record): `llmtool roles` exits `0` for configured routes and Reviewer/Debug roles; local `places.json` and `deployment.json` are planned and applied (remote Developer host execution is **out of scope for version 1**, `#4478` waits for a later version); `llmtool doctor` reports readiness. |
| 2 | Register the second project and list both projects | [Running two projects at once](../guides/a13-3-two-project-run.md), "What is needed" and "Before the run"; [A13.7 R2 run sheet](../guides/a13-r2-run-sheet.md), Step 2 | **Done** ([issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649)): `llmtool project list` shows both R1's project and the second project in separate non-overlapping folders. |
| 3 | Start Tasks on both projects concurrently with equal Issue and branch numbers | [Running two projects at once](../guides/a13-3-two-project-run.md), "The run" (steps 1 and 2); [A13.7 R2 run sheet](../guides/a13-r2-run-sheet.md), Step 3 | **Done** ([issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649), not a clean run; findings in record): second Task starts before the first Task merges; identical Issue and branch numbers do not collide; remote Developer host execution is **out of scope for version 1** (`#4478` waits for a later version; `PROJECT_DEVELOPER_ROUTE_UNSUPPORTED` in `task_submission_cli.py`). |
| 4 | Try cross-project, full-host and missing-review refusals once | [Running two projects at once](../guides/a13-3-two-project-run.md), "The run" (step 3); [A13.2 gap](a13-2-gap-on-main-2793.md), section 2; [2026-12-12 inventory](a13-requirements-inventory-20261212.md), section 1.1; [A13.7 R2 run sheet](../guides/a13-r2-run-sheet.md), Step 4 | **Done** ([issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649), not a clean run; findings in record): `task advance` with mismatched `LLMTOOL_PROJECT` refuses `PROJECT_CONTEXT_MISMATCH` (as the run gave) and changes nothing; the remote full/unreachable host refusal is **out of scope for version 1** (`#4478` waits for a later version; project Tasks on a remote Claude or OpenCode host stay refused with `PROJECT_DEVELOPER_ROUTE_UNSUPPORTED`); missing formal review (when enabled) gives `DISPATCH_REVIEW` (as the run gave it), and nothing merges before a formal review `PASS`. |
| 5 | Complete both PRs to merge with GitHub checks | [Running two projects at once](../guides/a13-3-two-project-run.md), "The run" (step 4) and "When it counts"; [A13.2 gap](a13-2-gap-on-main-2793.md), "Runs made and rulings, 2026-12-22" (item 5) | **Done** ([issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649), not a clean run; findings in record): only the second project had a GitHub check, and its exact-head GitHub check is read and passes; both PRs merge cleanly with nothing from one project appearing in the other. |
| 6 | **Remove the second project from the list** | [Install guide draft](../guides/a13-install-guide-draft.md), "Taking a project off the list" | **Done** ([issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649)): `llmtool project unregister <key> --plan` prints the removal plan and `plan_digest=<digest>` without writing; `--apply --plan-digest <digest>` removes only the project's entry from `registry.json` (`project <key> unregistered`, merged by pull request 4834, merge `67a8dd41`), while the project's folder (`projects/<key>/`), Task records, worktrees and repository stay on disk; a project with unfinished Tasks is refused with `PROJECT_TASKS_UNFINISHED` (`unfinished_tasks=<N>`). |

### Evidence to record for R2

- Recorded on 2026-12-24 in [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649)
  (not a clean run; findings are in the record): `main` commit at start, both
  project keys, both Task numbers, both PRs, both merge commits, start and end
  times, and the observed `PROJECT_CONTEXT_MISMATCH` and other named refusals
  (no GitHub account name and no private path; remote Developer host and
  full-host parts are out of scope for version 1).

---

## R3 — Remote test back end, update, rollback and uninstall

**Done (2026-12-24):** recorded in [issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769)
on macOS on Intel in a separate user account that earlier runs had used, with
two locally packed packages (`0.0.1` from the merge of pull request 5069,
`9a321c43`, and `0.0.2` from the merge of pull request 5075, `6f73f2ea`). One
real Issue went to a merge by llmtool with Claude as Developer and Codex as
formal Reviewer, and one declared remote check passed on an SSH host at
exactly the merged head; then a backup and the update, an incomplete package
with its refusals, going back with a restore, and the uninstall with npm were
done, and the settings, consents, check records and one unfinished Task were
unchanged at each of the four later points. Limits: four starts of the run
script and not one uninterrupted run, not a clean account, one Mac on Intel,
one remote host, one small check, and the incomplete package was made by
renaming one file and not by an npm run that was really interrupted (so an npm
run that is really interrupted stays not verified).

Covers: remote test back end; npm update, rollback (including an interrupted
upgrade) and uninstall. Run sheet: [A13.7 R3 run sheet](../guides/a13-r3-run-sheet.md).

### What must be there before

- A clean user account on a supported platform (per the [capability matrix](a13-7-capability-matrix.md):
  macOS on Intel is **Supported** by R1; Linux ARM64 is **Supported** for
  install, setup and `doctor`; macOS on ARM, Linux x86_64 and Windows are
  **Not verified**) with Python 3.9+, Node.js/npm and an authorized repository
  and GitHub sign-in ([Clean-machine check guide](../guides/a13-4-clean-machine-check.md),
  "Rules before you start").
- The user's own test host reached over SSH from the user's settings: an `ssh`
  place in `places.json` and a project entry in `remote-checks.json` mapping
  the project key to `place_id` and `repo_path` (which `llmtool setup` can
  write from `places` and `remote_checks`, or the user writes by hand with mode
  `0600`), with `BatchMode=yes` SSH access, `python3`, `git` at the host repo
  path, writable `/tmp`, and the check command executable on the host ([A13.7 R3 run sheet](../guides/a13-r3-run-sheet.md)).
- Two versions of the npm package (either two locally packed tarballs or
  published versions once #3182 release decisions are complete).

### Steps in order

| # | Step | Page and section with commands | What must be seen to count |
| --- | --- | --- | --- |
| 1 | Pack, install and set up with the remote test back end | [Clean-machine check guide](../guides/a13-4-clean-machine-check.md), Steps 1 and 2; [Install guide draft](../guides/a13-install-guide-draft.md), "Step 5: Run `llmtool setup`"; [A13.7 R3 run sheet](../guides/a13-r3-run-sheet.md), Step 1 | Package installs cleanly; `setup` configures the user's own SSH test host in `places.json` and `remote-checks.json`, and `project register` declares the `remote` check; `llmtool doctor` reports ready. |
| 2 | Run one real Issue to merged PR with the remote test back end | [A13.7 R3 run sheet](../guides/a13-r3-run-sheet.md), Step 2 | `publish_checks` in `project_check_step.py` allows `remote` checks at publish; in the merge step at the published commit, `_advance_project_merge` in `task_advance.py` calls `run_project_remote_checks` in `project_remote_checks.py` to run declared `remote` checks on the user's SSH test host from the settings, and `decide_project_task_merge` in `project_merge_decision.py` checks both local and remote check records before merging to `PROJECT_MERGED` / `PROJECT_MERGE_DONE`. R3 ([issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769)): one real Issue went to a merge by llmtool with Claude as Developer and Codex as formal Reviewer, and one declared remote check passed on an SSH host at exactly the merged head. |
| 3 | Back up per-user files and update to the newer package version | [Install guide draft](../guides/a13-install-guide-draft.md), "Updating and going back to an earlier version" ("To update") | `llmtool lifecycle backup` creates a verified 12-file backup set; `npm install` updates only the package tree and `bin` link; `llmtool doctor` and `llmtool lifecycle inventory` succeed. R3 ([issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769)): the backup check answered `OK`, the newer package was verified, and the recorded files were unchanged. |
| 4 | Try an interrupted upgrade and its write-gate refusals once | [Install guide draft](../guides/a13-install-guide-draft.md), "If an upgrade was interrupted" | Unverified/partial install tree refuses write commands (`setup --apply`, `project register`, `project update`, `lifecycle backup/restore`, `consent grant/revoke`, `task` writes) with `LLMTOOL_ARTIFACT_*`, while read-only commands (`doctor`, `roles`, `uninstall-report`, `lifecycle inventory/check`, `setup --plan`) still run. R3 ([issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769)): with the package made incomplete by moving one file away, three commands that write were tried and refused (`llmtool lifecycle backup`, `llmtool setup --apply --plan-digest <digest> --user-config <file>`, and `llmtool project update <key> --apply`); the other commands of the expected answer were not tried; `doctor`, `roles`, `uninstall-report`, `lifecycle inventory`, and `lifecycle check` answered, and `setup --plan --user-config <file>` answered but ended with exit `1`; an npm run that is really interrupted stays not verified. |
| 5 | Roll back to the earlier package version and restore the backup | [Install guide draft](../guides/a13-install-guide-draft.md), "Updating and going back to an earlier version" ("To go back to an earlier version") | Reinstalling the earlier version with `npm install`, verifying with `llmtool lifecycle check`, and running `llmtool lifecycle restore` restores the 12 per-user files while keeping `registry.json` projects (`the list of projects was kept`). R3 ([issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769)): the older package was verified, the backup check answered `OK`, the restore ended with exit `0`, and the recorded files were unchanged; the line that the list of projects was kept did not appear, because the list had not changed, so this case was not shown. |
| 6 | Run `uninstall-report` and uninstall the package | [Clean-machine check guide](../guides/a13-4-clean-machine-check.md), Step 7; [Install guide draft](../guides/a13-install-guide-draft.md), "Uninstalling" | `llmtool uninstall-report` exits `0` and lists kept data directories and metadata; `npm uninstall` removes only the package tree and command link and leaves per-user config, `projects/` and state intact. R3 ([issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769)): `llmtool uninstall-report` exited `0`, `npm uninstall` removed the package tree and command link, and per-user config, `projects/` and state stayed unchanged. |

### Evidence to record for R3

- Platform, `main` commit, old and new package versions/digests, backup folder
  path (redacted), `LLMTOOL_ARTIFACT_*` refusal output, `lifecycle check` and
  `lifecycle restore` output, `uninstall-report` output, and before/after
  inventory of preserved per-user files (no secrets or home paths).

---

## What still stops each run

Items marked **Code**, **Owner**, **Provide** or **Earlier run**; the code stops are listed only on the [readiness page](a13-7-readiness-on-main-2793.md#stops-now-2026-12-23), section "Stops now, 2026-12-23":

### R1

1. **Code:** none for the recorded run; **R1 is done** (recorded on 2026-12-23 in [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985)).
2. **Provide:** macOS on Intel is **Supported** by R1 (with the limits recorded in the [capability matrix](a13-7-capability-matrix.md): public practice repository, no formal review, no Claude as Reviewer, no GitHub check, no private repository, no remote host, no other AI as Developer). For other systems: macOS on ARM, Linux x86_64 and Windows remain **Not verified**, and Linux ARM64 is **Supported** only for install, setup and `doctor`.
3. **Earlier run:** none.

### R2

1. **Code:** none for version 1; **R2 is done** (recorded on 2026-12-24 in
   [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649);
   not a clean run, findings are in the record). Per the Owner's 2026-12-24
   decision (relayed from the chat with the Owner, not a comment by the Owner),
   version 1 does not support the development of a user's own project on a
   remote host (`#4478` waits for a later version), and a project Task on a
   remote Claude or OpenCode host stays refused with
   `PROJECT_DEVELOPER_ROUTE_UNSUPPORTED` (`task_submission_cli.py`), so the
   remote-Developer-host and full/unreachable-host parts of R2 are **out of
   scope for version 1** and no longer waiting.
2. **Owner / Provide:** none remaining for R2 (remote Developer hosts with
   several places and a second host are out of scope for version 1).
3. **Earlier run:** **R1** (done: [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985)).

### R3

1. **Code:** none for the recorded run; **R3 is done** (recorded on 2026-12-24 in [issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769), with its limits: four starts of the run script and not one uninterrupted run, not a clean account, one Mac on Intel, one remote host, one small check, and an incomplete package made by renaming one file rather than an npm run that was really interrupted, so an npm run that is really interrupted stays not verified).
2. **Owner / Provide:** #3182 release decisions — chosen: public repository `davidcatcat/llmtool`, package name `@davidcatcat/llmtool` (after the npm account of the Owner), and initial version `0.1.0`; still open (each needs an Owner word): publication of the source, the workflow file, the npm access, and the release GO. Testing with a published npm package waits on #3182 release GO.
3. **Earlier run:** none named by the inventory for R3.
