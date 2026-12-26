# A13.7 readiness on main: the three real runs (#2793)

`llmtool` `0.1.0` is released on npm as `@davidcatcat/llmtool` — see [State after the release of 0.1.0, 2026-12-26](#state-after-the-release-of-010-2026-12-26).

Readiness note for row A13.7 of the [Roadmap](../../tools/llmtool/ROADMAP.md),
on main `bbe337ac`. It answers the three questions of the Task in the form of
[A13.3 on main](a13-3-gap-on-main-2793.md). File names without a folder are in
`tools/llmtool/llmtool/`. **UNKNOWN** means the deciding code or page was not in
the read set. This page changes no code, no setting and no other page, and
decides nothing for the Owner. For the current state of what still stops R1,
R2 and R3, see
[State after the last pieces for R1, 2026-12-23](#state-after-the-last-pieces-for-r1-2026-12-23),
[State after run R1, 2026-12-23](#state-after-run-r1-2026-12-23),
[State after run R2, 2026-12-24](#state-after-run-r2-2026-12-24) (where R2 is
**done** on 2026-12-24 in [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649),
and version 1 does not support a remote Developer host for a user's own
project), and
[State after run R3, 2026-12-24](#state-after-run-r3-2026-12-24) (where R3 is
**done** on 2026-12-24 in [issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769),
with its limits, and an npm run that is really interrupted stays not
verified).

State sources for the step tables below are the page named in the command
column and the stops in section 3; a `ready` state rests on the command and
page existing and no stop being known.

The three runs are those of the
[2026-12-12 inventory](a13-requirements-inventory-20261212.md), section 4:
R1, R2 and R3. R4 exists only if the Owner puts a Codex-only loop in the first
release. Each run is one real Issue to merged PR in an authorized repository
with the installed artifact, a different user home and GitHub identity; negative
gate cases are taken once, where they arise naturally (inventory, section 4).
The page does not plan beyond that and claims no result for any run not made.
Where a status page is pinned to an older main than `bbe337ac`, the difference
was not examined. The status and gap pages read are:
[A13.4 setup status](a13-4-setup-status.md),
[A13.3 gap](a13-3-gap-on-main-2793.md) (with its 2026-12-22 state),
[A13.5 gap](a13-5-gap-on-main-2793.md) (with its 2026-12-22 state),
[A13.2 check flow](a13-2-check-flow.md),
[A13.1 O7 update ruling](a13-1-o7-update-ruling.md),
[A13.6 lifecycle inventory](a13-6-lifecycle-inventory.md),
[the older A13.7 draft](a13-7-acceptance-plan-draft.md) and
[the guides](../../docs/guides/a13-4-clean-machine-check.md) named below.

State words in section 1 describe readiness on main, not results:

- **ready**: the command and page exist on main and no stop in section 3 is
  known for that step in that run.
- **partly**: some of the step is merged or recorded, but a stop in section 3
  or an UNKNOWN remains.
- **stopped**: the step cannot be completed until a stop in section 3 is
  cleared.

## 1. The three runs, step by step

Install and first-run commands are those of the
[clean-machine check guide](../guides/a13-4-clean-machine-check.md) Steps 1 to
7 and the [install guide draft](../guides/a13-install-guide-draft.md). The
inventory gives only the shape of the real Issue-to-merge work; the read set
names no end-to-end commands for it. `cli.py` (`parser_for_cli`, `main`,
`TASK_ACTIONS`) has the `task` command and its actions, but the exact
Issue-to-merge sequence is UNKNOWN here.

### R1 — Claude only, own machine, local checks, clean install

Inventory section 4 assigns R1: Claude only; own machine only, no remote host
and no GitHub Actions; local test back end; npm install on a clean machine.

| # | Step | Command or page a user follows | State |
| --- | --- | --- | --- |
| 1 | Pack the npm artifact locally | Clean-machine check guide Step 1a: `python3 tools/llmtool/npm/build_tree.py ...`, copy package and launcher files, `python3 tools/llmtool/npm/vendor_yaml.py ...`, `python3 tools/llmtool/npm/pack_manifest.py <tree>`, `npm pack <tree>`; `build_tree.py` `build_tree`, `pack_manifest.py` `write_manifest` named in the A13.4 status merged rows | ready |
| 2 | Install the packed artifact and start the CLI | Clean-machine check guide Step 1b: `npm install --global --prefix <home>/<prefix> <tarball>`, `llmtool --help`; install guide draft Steps 1 to 3 | partly |
| 3 | Run first-run setup for Claude only, own machine and local tests | `llmtool setup --plan --user-config <file>`, `llmtool setup --apply --plan-digest <digest> --user-config <file>`, or guided `llmtool setup` (clean-machine check guide Steps 2 to 3); `setup_cli.py` `add_setup_parser`, `run_setup`, `_apply_plan`; optional settings pages in [optional user settings](../guides/optional-user-settings.md) | partly |
| 4 | Register the project and give consent | Clean-machine check guide Step 4: `llmtool setup --plan --project <key> --project-config <file>`, then `llmtool setup --apply --plan-digest <digest> --project <key> --project-config <file>`; or `llmtool project register <key> --plan --config <file>`, then `--apply --config <file> --plan-digest <hex>` (`project_cli.py` `add_project_parser`, `run_project_register`) | partly |
| 5 | Check readiness and roles | Clean-machine check guide Step 5: `llmtool doctor`, `llmtool roles`; `cli.py` `main`; `setup_cli.py` `_roles_report`; `roles_cli.py` `role_lines`, `run_roles` named in the A13.4 status | ready |
| 6 | Configure an independent user's dispatch and Reviewer settings | [Optional user settings](../guides/optional-user-settings.md); install guide draft, "Choose models and roles after setup" and "Where per-user role and account settings live"; `worker_dispatch.py` `_parse_policy`, `user_config_plan.py` `_plan_routes`, `role_config.py` `validate_role_config` named in the A13.5 gap | stopped |
| 7 | Run one real Issue to merged PR with local checks and the negative gate case that arises | Inventory section 4; page for the end-to-end Task flow not in the read set (commands UNKNOWN); `cli.py` `TASK_ACTIONS`, `main` | stopped |
| 8 | Uninstall at the end of the lifecycle | Inventory section 4 assigns update, rollback and uninstall to R3, not R1. Path shown by clean-machine check guide Step 7 (`llmtool uninstall-report`) and install guide draft, "Uninstalling" (`npm uninstall '<PACKAGE_NAME>'`); `uninstall_report.py` `run_uninstall_report`, `build_report` | partly |

### R2 — several AIs, remote Developer host, GitHub checks, second project

Inventory section 4 assigns R2: several AIs; Developer on a remote host with
several hosts and places and the full-host setting; GitHub test back end; a
second project, isolation and equal Issue numbers, with R1's project.

| # | Step | Command or page a user follows | State |
| --- | --- | --- | --- |
| 1 | Pack and install the artifact in a clean home with a different GitHub identity | Clean-machine check guide Steps 1a and 1b; inventory section 4 | partly |
| 2 | Set up several AIs, hosts and places, and the GitHub test back end | `llmtool setup --plan --user-config <file>` and `llmtool setup --apply --plan-digest <digest> --user-config <file>` (clean-machine check guide Steps 2 to 3; install guide draft Step 5); `user_config_places_plan.py` `plan_extra_files`, `place_catalogue.py` `check_planned_catalogue`, `developer_place_selection.py` `select`, `test_place_selection.py` `read` named in the A13.5 gap | partly |
| 3 | Register both projects and view them side by side | `llmtool project list` (`project_cli.py` `run_project_list`); `llmtool setup --project ...` or `llmtool project register ...` (clean-machine check guide Step 4; `project_cli.py` `run_project_register`, `setup_cli.py` `_apply_step`); guide [Working on two projects at once](../guides/pm-two-projects-at-once.md) | partly |
| 4 | Run the real Issue-to-merge work with both projects, several AIs, a remote Developer host with several places and the second host, and GitHub checks | Inventory section 4; [Working on two projects at once](../guides/pm-two-projects-at-once.md); exact end-to-end commands UNKNOWN; `remote_developer_run.py` `run_remote_developer`, `developer_place_selection.py` `select`, `place_run.py` `run`, `test_place_selection.py` `read` named in the A13.5 gap; `cli.py` `TASK_ACTIONS` | stopped |
| 5 | Take the negative gate cases that arise, including cross-project evidence and wrong selection, and merge | Inventory section 4; A13.2 check flow, "Missing glue"; `merge_gate_decision.py` `decide_merge_gate`; A13.3 gap, "Evidence and credentials of another project are rejected" | stopped |
| 6 | Uninstall at the end of the lifecycle | Inventory section 4 assigns update, rollback and uninstall to R3, not R2; clean-machine check guide Step 7 and install guide draft, "Uninstalling" | partly |

### R3 — remote test back end, update, rollback and uninstall

Inventory section 4 assigns R3: remote test back end; npm update, rollback and
uninstall.

| # | Step | Command or page a user follows | State |
| --- | --- | --- | --- |
| 1 | Pack and install the artifact in a clean home with a different GitHub identity | Clean-machine check guide Steps 1a and 1b; inventory section 4 | partly |
| 2 | Set up the remote test back end | `llmtool setup --plan --user-config <file>` and `llmtool setup --apply --plan-digest <digest> --user-config <file>` (clean-machine check guide Steps 2 to 3; install guide draft Step 5); `test_place_selection.py` `read`, `developer_place_selection.py` `select` named in the A13.5 gap | stopped |
| 3 | Update the installed artifact to a new locally packed version | Command UNKNOWN: `lifecycle_cli.py` `add_lifecycle_parser` offers only `inventory`, `backup`, `check`, `restore` and `_run_action` accepts no other action; A13.1 O7 update ruling, "Reading on main" | stopped |
| 4 | Roll back to the previous packaged version | Command UNKNOWN; A13.1 O7 update ruling states rollback stays open and refused | stopped |
| 5 | Run one real Issue to merged PR with the remote test back end and the negative gate case that arises | Inventory section 4; A13.2 check flow, "Missing glue"; exact end-to-end commands UNKNOWN; `cli.py` `TASK_ACTIONS` | stopped |
| 6 | Interrupt an upgrade and check recovery | Command UNKNOWN; A13.6 row in the Roadmap and A13.6 lifecycle inventory; A13.1 O7 update ruling, "Reading on main" | stopped |
| 7 | Uninstall and check preserved data | Clean-machine check guide Step 7: `llmtool uninstall-report`; install guide draft, "Uninstalling": `npm uninstall '<PACKAGE_NAME>'`; `lifecycle_cli.py` `add_lifecycle_parser`, `run_lifecycle`; `uninstall_report.py` `run_uninstall_report`, `build_report` | partly |

## 2. The older draft's list of missing pieces, now

Each row is one item of the draft's "Missing pieces before the plan can run"
([A13.7 acceptance plan draft](a13-7-acceptance-plan-draft.md)).

| # | Draft item | Now on main | Page or function that shows it |
| --- | --- | --- | --- |
| 1 | Installable artifact provider | **merged** for the provider code and local pack/install path; clean-machine evidence is Linux only and public npm publication is still missing | [A13.4 setup status](a13-4-setup-status.md), scope and exit-evidence rows (pull requests 4578, 4579, 4581, 4588, 4617; `build_tree.py` `build_tree`, `pack_manifest.py` `write_manifest`, `source_freshness.py` `require_fresh_source`, `install_mode.py` `decide_install_mode`, `artifact_identity.py` `check_artifact_identity`, `artifact_freshness.py` `decide_artifact_freshness`) |
| 2 | Resolved artifact identity | **merged** for install metadata, manifest and identity checks; public npm integrity and provenance remain UNKNOWN until publication | A13.4 setup status, exit-evidence and "Merged design notes" (pull requests 4579 and 4581; functions named there); [A13 release build draft](../guides/a13-release-build-draft.md), Step 3 |
| 3 | Setup provider and wizard review | **merged** for the setup command and its guided and non-interactive forms; provider, model and role onboarding is still missing; a setup-wizard review is not named in the read set (UNKNOWN) | A13.4 setup status, scope rows (pull request 4561; `setup_cli.py` `run_setup`, `_apply_plan`, `add_setup_parser`; `setup_guided.py` `run_guided_setup` named there); A13.5 gap, section 1 and section 3 pieces 2 and 4 |
| 4 | Doctor provider | **merged** | A13.4 setup status, doctor, GitHub identity and roles rows (pull requests 4787 and 4797; `setup_plan.py` `build_setup_plan`; `doctor.py` `_check_github_identity`, `_check_agent_clis`, `_roles_report_json`, `_doctor_json_report` named there; `cli.py` `main`); install guide draft, Step 4 |
| 5 | Registration and consent provider | **merged** for project registration plan/apply and project listing; the interactive form is not built and refuses; consent record and migration command are not shown in the read set (UNKNOWN) | `project_cli.py` `add_project_parser`, `run_project_register`, `run_project_list`; `setup_cli.py` `_apply_step`, `_apply_plan`; A13.4 setup status, project registration row (pull request 4651, merge `ae919230`; `setup_plan.py` `_project_register_step` named there); `cli.py` `main` registers the consent command, whose module was not read |
| 6 | Interruption and rerun provider | **still missing**; clean-machine showing and full resumable recovery remain missing or UNKNOWN; tests are merged | A13.4 setup status, interruption recovery rows (pull request 4568; `tests/test_setup_interrupt_recovery_3094.py` `SetupInterruptRecoveryTests`; `setup_cli.py` `_apply_plan`, `run_setup`); clean-machine check guide Step 6b |
| 7 | `NOT_TESTED` enforcement | **still missing** in the merge path: the pure modules are merged, but they are not wired into a caller | A13.2 check flow, sections 5 and 6 and "Missing glue" items 6 and 7 (`not_tested_record.py` `build_not_tested_record`, `not_tested_gate.py` `build_not_tested_status`, `merge_gate_decision.py` `decide_merge_gate`); open question 5 there |
| 8 | Second-project isolation provider | **still missing** as a whole; pieces 1 to 3 are merged and pieces 4 and 6 are in work; the Task brief states that pull request 4812 shows two registered projects side by side in a test, but that test was not read (function UNKNOWN) | A13.3 gap, "State on main, 2026-12-22" (pull requests 4794, 4807, 4795, 4810 and 4812; pieces 1 to 7) and section 2; [Working on two projects at once](../guides/pm-two-projects-at-once.md), "What is not shown yet" |
| 9 | Lifecycle provider | **still missing** for update and rollback; lifecycle inventory, backup, check, restore and the uninstall report are merged | [A13.6 lifecycle inventory](a13-6-lifecycle-inventory.md), "Later state, 2026-12-22" (pull requests 4589, 4596, 4600, 4604, 4609, 4584, 4599 and 4661); `lifecycle_cli.py` `add_lifecycle_parser`, `_run_action`, `run_lifecycle`; `uninstall_report.py` `build_report`, `run_uninstall_report`; [A13.1 O7 update ruling](a13-1-o7-update-ruling.md), opening and "Reading on main" |
| 10 | Credential-leak screening procedure | **still missing**; no screening method, detector, allowed exception or evidence format is named in the read pages | A13.4 clean-machine check guide, "Rules before you start" (privacy and redaction); `uninstall_report.py` `build_report` reads only names, paths, presence and schema versions and no credential content; A13.5 gap, section 1, GitHub sign-in row (`github_identity_readiness.py` `github_identity_readiness` named there); release build draft, "Non-authorization and release gates" |
| 11 | Platform evidence | **still missing**; runs 1 to 5 are recorded on fresh Linux ARM64 machines only, macOS is not verified and Linux x86_64 is not named | A13.4 setup status, install and setup exit-evidence rows (run 5 on main `4f978ab2`, issue 3094; supported platforms row `missing`) and "What is still missing before exit evidence" |
| 12 | Provider status records | **no longer needed** as a missing product piece: the draft recorded a limit of its old read set; current status and gap pages give pull request numbers and merged or in-work states | A13.4 setup status; A13.3 gap, "State on main, 2026-12-22"; A13.5 gap, "State on main, 2026-12-22"; A13.6 lifecycle inventory, "Later state, 2026-12-22"; A13.1 O7 update ruling, "Reading on main" |

## 3. What still stops each run, in order

Tags: **Code** is a code piece or its wiring; **Owner** is an Owner answer;
**Provide** is an account, repository or machine somebody has to provide;
**Earlier run** is a run that has to come first. A piece that a gap page lists
is named by that page and its item number only.

### R1

1. **Code:** A13.2 check-flow note, "Missing glue" items 1 to 7, for wiring
   project checks to merge evidence (items 1, 3, 5, 6 and 7 serve the local
   path; item 4 is the remote runner).
2. **Code:** A13.5 gap, section 3 pieces 2 and 4 (both wait for the Owner).
3. **Owner:** A13.5 gap, "Questions only the Owner can answer", questions 2
   and 3; question 1 if a rule-file or sign-in change arises in single-AI mode.
4. **Provide:** a clean supported machine and a different user home; an
   authorized repository and its GitHub sign-in; the user's AI CLI and account
   (A13.4 clean-machine check guide, "Rules before you start" and "Before you
   start"; inventory section 4). Run 6, with the GitHub sign-in, waits for the
   Owner (A13.4 setup status, "What is still missing before exit evidence";
   Task brief).
5. **Earlier run:** none; R1 is first in inventory section 4.

### R2

1. **Code:** A13.3 gap, section 3 pieces 4, 5 and 6 (piece 4 is in pull
   request 4810 and piece 6 in pull request 4812, without its sign-in part, as
   of the A13.3 state; piece 5 waits for the Owner); A13.3 gap, piece 7 comes
   after those.
2. **Code:** A13.5 gap, section 3 pieces 2, 4, 5 and 6 (piece 5 follows pull
   request 4810 and piece 6 is last, per the A13.5 state).
3. **Code:** A13.2 check-flow note, "Missing glue" items 1 to 7 and "Open
   questions" 1 to 5, for the GitHub check path and the merge decision.
4. **Owner:** A13.3 gap, "Questions only the Owner can answer", questions 1 to
   4; A13.5 gap, questions 2, 3 and 4, and question 1 if a rule-file or
   sign-in change arises.
5. **Provide:** a second authorized repository and GitHub account or sign-in;
   a second clean home on a supported machine; remote Developer hosts with
   several places and a second host; the AI CLIs and accounts for several AIs
   (inventory section 4; A13.5 gap, section 1; A13.4 setup status, "What is
   still missing before exit evidence"). Run 6 and the second repository wait
   for the Owner (Task brief; A13.4 setup status).
6. **Earlier run:** R1 must come first, because R2 uses R1's project
   (inventory section 4).

### R3

1. **Code:** update is not merged: the A13.1 O7 update ruling says the library
   step is in work and the command follows, neither merged, and rules on
   update only; rollback stays open and refused there. `lifecycle_cli.py`
   `add_lifecycle_parser` and `_run_action` have no update or rollback action.
2. **Code:** A13.2 check-flow note, "Missing glue" item 4 (remote runner and
   glue), and items 1 to 7 for the merge decision; "Open questions" 4.
3. **Owner:** release decisions of issue #3182 (names, visibility, licence,
   publishing rights and GO) before a published npm package is used
   (inventory section 6 question 4; A13.4 setup status, public npm publication
   row; A13 release build draft, Step 7). The A13.1 O7 ruling already covers
   update only; rollback remains open and refused.
4. **Provide:** a clean supported machine and different user home; an
   authorized repository and GitHub sign-in; user-owned remote test settings
   and their backend (inventory section 4; A13.5 gap, section 1, test back end
   row; A13.4 setup status). The exact remote test provider is UNKNOWN in the
   read files. Run 6 waits for the Owner (Task brief).
5. **Earlier run:** none named by inventory section 4 for R3; whether update
   or rollback requires an artifact from another run is UNKNOWN.

## Corrections, 2026-12-22

1. The ruling page `a13-1-o7-update-ruling.md` is about changing the settings
   of a registered project. It has nothing to do with an update or a rollback
   of the installed npm package. For run R3, steps 3, 4 and 6, and the first
   stop of R3, the source is the page `a13-6-gap-on-main-2793.md`: there is no
   update or rollback command of llmtool; the user installs the other version
   with npm, and a backup and a restore of the user files go with it. The
   install guide has sections on a backup, on an update and on going back to
   an earlier version since pull request 4823, merge `836f16e4`.
2. The page `a13-2-check-flow.md` describes main of early December 2026. Its
   list of missing glue is out of date, since the project check step and the
   project merge decision are used by the advance command now. So the stops
   of the three runs that name this list, and row 7 of the table of the older
   draft, are not confirmed; the page `a13-2-gap-on-main-2793.md` is merged by
   pull request 4822 and counts now.
3. Pull request 4812 is merged, merge `f4651af5`: one test module shows two
   registered projects side by side.
4. Five real runs in the Owner's test repository were made on 2026-12-18,
   each from a pull request to a merge by the advance command, with local
   checks. The page `a13-2-gap-on-main-2793.md` records them. That page does
   not show them with an installed npm package, so they do not replace the
   run R1 of this page.

Where it differs from the text above, this section applies.

## Answers of the Owner, 2026-12-23

On 2026-12-23 the Owner answered seven questions in one sentence, all as
recommended (recorded on issue 2793, comment 7958670100):

1. **Question 1 — Answered:** a user with one AI may let the same AI do the
   security review of rule files in an own project, marked as same-AI, while
   llmtool's own repository keeps a different AI.
2. **Question 2 — Answered:** other users may allow their own Workers in local
   settings without a link, and all starts paused.
3. **Question 3 — Partly answered, partly open:** the home LLM (`gw-agent`) is
   not offered to others in version 1 and stays paused. **Still open:** the
   source of the sign-in settings for `opencode` and `agy`, which is a
   technical point of the Advisor.
4. **Question 4 — Settled without a new answer:** remote hosts are shown for
   one CLI, by the A13.5 row of the Roadmap.
5. **Question 5 — Answered:** the second repository is a new small private one
   made only for this, and llmtool may register, publish to and merge in this
   one; llmtool's own repository was not chosen for it.
6. **Question 6 — Answered:** both projects use the same GitHub account, and an
   account that is not the registered one is refused.
7. **Question 7 — Answered:** no money or token limit for each project in
   version 1.
8. **Question 8 — Settled without a new answer:** a Codex-only loop comes
   after the first release, by the Owner's answer on issue 4110.
9. **Question 9 — Settled without a new answer:** Android and iOS are listed
   as not verified.
10. **Question 10 — Partly answered, partly open:** the licence is MIT. **Still
    open:** names, visibility, export, publishing rights and GO of the release.
11. **Question 11 — Partly answered, partly open:** for R2's second
    repository, a new small private one made only for this is authorized for
    registering, publishing and merging (alongside the named test repository
    from the 2026-12-18 runs). **Still open:** external-repository and
    clean-machine/GitHub sign-in provisioning for R1 to R3 (and for R2, the
    PM confirms the second repository's name, place, and push/merge rights
    with the Owner before anything is created).

## State on main, 2026-12-23

The steps of the three runs are now those of
[A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), which pull request
4866 (merge `963178cb`) turned into the plan of R1, R2 and R3. Section 2 of
this page compares with the earlier form of that plan. Item 10 of section 2
is now [the run evidence check guide](../guides/a13-run-evidence-check.md),
and no run has used it yet.

Recent merges on `main` recorded here or in the read pages:

- Pull request 4853 (merge `e6cf242d`): setup can write the routes `agy`,
  `claude` and `opencode` and the models of the Reviewer and Debug roles
  ([A13.4 setup status](a13-4-setup-status.md); non-interactive input only,
  guided form and broader coverage remain open).
- Pull request 4857 (merge `8c2738d5`): a user of an installed llmtool may
  allow an own Worker in the local settings without a link.
- Pull request 4865 (merge `50a3a072`): the guide
  [a13-github-checks.md](../guides/a13-github-checks.md) for a project's own
  GitHub checks.

### Stops from section 3 that are gone

- **A13.2 local and GitHub check glue (section 3, R1 item 1, R2 item 3, R3
  item 2):** local check wiring is merged (PR 4822,
  [A13.2 gap](a13-2-gap-on-main-2793.md) and Corrections, 2026-12-22); reading
  a project's exact-head GitHub checks at merge is merged by pull request 4824
  (merge `1a883704`, [A13.2 gap](a13-2-gap-on-main-2793.md) and
  [a13-github-checks.md](../guides/a13-github-checks.md)); the GitHub-checks
  guide is merged by pull request 4865 (merge `50a3a072`).
- **A13.3 provider check and two-project test (section 3, R2 item 1):**
  Developer start refusing a disallowed provider (A13.3 piece 4) is merged by
  pull request 4810 (merge `66462b87`), and the two-project store test (A13.3
  piece 6, without its sign-in part) is merged by pull request 4812 (merge
  `f4651af5`, [A13.3 gap](a13-3-gap-on-main-2793.md)).
- **A13.5 local Worker allowance and route setup input (section 3, R1 item 2,
  R2 item 2):** allowing an own Worker in local settings without a link (A13.5
  piece 2) is merged by pull request 4857 (merge `8c2738d5`), and
  non-interactive setup input for `agy`, `claude` and `opencode` routes and
  Reviewer/Debug models (part of A13.5 piece 4) is merged by pull request 4853
  (merge `e6cf242d`, [A13.4 setup status](a13-4-setup-status.md)).
- **A13.6 lifecycle restore, install-guide update/rollback, and TreeGuard
  packing (section 3, R3 item 1):** keeping the current project list on
  `lifecycle restore` is merged by pull request 4809 (merge `8723d806`),
  update/rollback sections in the install guide by pull request 4823 (merge
  `836f16e4`), non-Python owner-literal checks by pull request 4821 (merge
  `228ff262`), TreeGuard packing by pull request 4828 (merge `024e11cc`),
  the core-and-licences list by pull request 4837 (merge `a8e882cf`), PyYAML
  licence verification by pull request 4840 (merge `f04af106`), release
  preflight by pull request 4847 (merge `efccca10`), and Node.js/OS engines
  in `package.json` by pull request 4851 (merge `9d3ac523`)
  ([A13.6 gap](a13-6-gap-on-main-2793.md)).
- **A13.2 `NOT_TESTED` (`checks: []`) publishing and merge-gate refusal (section 3, R1 item 1):**
  a project without checks (`checks: []`) can publish its pull request and
  automatic merge is refused with `NOT_TESTED_AUTO_MERGE_FORBIDDEN`, merged by
  pull request 4849 (merge `1136af74`). No separate validation command exists
  or is needed.
- **Project removal from `registry.json` (R2 step 6):**
  `llmtool project unregister <key> --plan` and `--apply --plan-digest <digest>`
  (leaving the project's folder and Task records on disk, and refusing
  unfinished Tasks with `PROJECT_TASKS_UNFINISHED`) is merged by pull request
  4834 (merge `67a8dd41`), with the section "Taking a project off the list" in
  [Install guide draft](../guides/a13-install-guide-draft.md).
- **Owner questions answered or settled (section 3, R1 item 3, R2 item 4, R3
  item 3):** A13.5 questions 1, 2 and 4, A13.3 questions 1 to 4, A13.7
  questions 8 and 9, and the MIT licence in question 10 are answered or settled
  (Answers of the Owner, 2026-12-23; [A13.3 gap](a13-3-gap-on-main-2793.md);
  [A13.5 gap](a13-5-gap-on-main-2793.md);
  [A13.6 gap](a13-6-gap-on-main-2793.md)). `gw-agent` stays paused in version
  1 (A13.5 question 3).

### R1

1. **Code:** three code pieces stand before R1 (none is merged on `main` as of
   this update):
   - `task advance` (`task_advance.py`) does not notice a pull request that the
     user merged on GitHub by hand, which is what a project without checks
     (`checks: []`) asks for (not merged on `main`).
   - An installed `llmtool` has no command to create the worktree of a project
     Task (`cli.py`, not merged on `main`). A dedicated guide for one project
     from an Issue to a merge with an installed `llmtool` remains **open** and
     follows this piece
     ([A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R1 step 7).
   - An installed `llmtool` without `llmtool`'s own trust file—which
     `trust init` makes only from a checkout of `llmtool`—refuses every Worker
     (`worker_dispatch.py` `_dispatch_repository` / `load_own_repository_trust`)
     and every project worktree (found on 2026-12-23 by a check of a packed
     tree with an empty home for the Workers, and by reading the script for the
     worktree; not merged on `main`).
2. **Provide:** a clean supported machine (macOS and Linux `x86_64`
   verification are still missing; Linux ARM64 is shown in Runs 5 and 6A), a
   different user home, an authorized external repository with GitHub sign-in,
   and the user's `claude` CLI and account
   ([A13.4 setup status](a13-4-setup-status.md);
   [A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R1).
3. **Earlier run:** none
   ([A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R1).

### R2

1. **Code:** A13.3 piece 5 (checking that the signed-in GitHub account matches
   the project's registered account before push, pull request, review comment
   or merge) and the sign-in part of piece 6
   ([A13.3 gap](a13-3-gap-on-main-2793.md), "State on main, 2026-12-22" items 4
   and 5).
2. **Code:** the remainder of A13.5 piece 4 (`user_config_plan.py` and
   `role_config.py` support beyond pull request 4853, including `codex-developer`
   and guided prompts, after the Advisor settles the `opencode` and `agy`
   sign-in settings source) and A13.5 piece 5 (`developer.run_place` and
   `place_run._record` for all Developer routes, not started)
   ([A13.5 gap](a13-5-gap-on-main-2793.md), section 3 and "State on main,
   2026-12-22"; [A13.4 setup status](a13-4-setup-status.md)).
3. **Owner:** confirm the second private repository's name, place, and
   push/merge rights before anything is created (Answers of the Owner,
   2026-12-23, item 11;
   [A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R2).
4. **Provide:** the second private repository, a clean home on a supported
   machine, the shared GitHub sign-in, remote Developer hosts with several
   places and a second host, and AI CLIs and accounts for several AIs
   ([A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R2;
   [A13.4 setup status](a13-4-setup-status.md)).
5. **Earlier run:** **R1** must complete first, because R2 runs alongside
   R1's registered project
   ([A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R2).

### R3

1. **Owner:** A13.2 question 1 (`remote` runner option and trust/verification
   bar, before implementing the `remote` runner;
   [A13.2 gap](a13-2-gap-on-main-2793.md), section 3 item 4 and question 1),
   issue #3182 release decisions (clean-history public repository name and
   visibility, export authorization, npm package name and initial release
   version, publishing rights and release `GO` if testing with published
   packages), and A13.6 question 4 (backup scope for consents and
   `projects/<key>/trust.json`)
   ([A13.6 gap](a13-6-gap-on-main-2793.md), questions 1, 2 and 4;
   [A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R3).
2. **Code:** `remote` test back end runner and merge-gate adapter (currently
   refused by `task_advance.py`, `project_check_step.py` and
   `check_evidence_assembly.py`; [A13.2 gap](a13-2-gap-on-main-2793.md),
   section 3 item 4; [A13.7 acceptance plan](a13-7-acceptance-plan-draft.md),
   R3 step 2).
3. **Code:** remaining Owner literals in the allowlisted files, the clean
   one-way export helper, and non-placeholder `package.json` metadata (with
   compatible schema migration waiting for the first `schema_version: 2`
   change; [A13.6 gap](a13-6-gap-on-main-2793.md), section 3 items 3, 6 and 7
   and "State and rulings, 2026-12-22" items 3, 6 and 9).
4. **Provide:** a clean supported machine, a different user home, an
   authorized repository, GitHub sign-in, and user-owned remote test
   host/backend settings (the exact remote test provider is **UNKNOWN** in the
   read pages; [A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R3).
5. **Earlier run:** none named by the inventory for R3
   ([A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R3).

Where it differs from the text above, this section applies.

## Stops now, 2026-12-23

Most of the stops listed below have since been merged; for the current state,
see
[State after the last pieces for R1, 2026-12-23](#state-after-the-last-pieces-for-r1-2026-12-23).

This section updates [State on main, 2026-12-23](#state-on-main-2026-12-23)
against this Task's source (`58a4cca3`),
[A13.4 own-checkout needs](a13-4-own-checkout-needs-2793.md) and
[A13.4 installed-copy card pin and receipt](a13-4-installed-receipt-design-2793.md).
Code that is not on `main` is marked **not on main** without a pull request
number, date or merge order.

### R1

**Gone since `State on main, 2026-12-23`:**

- The gate that refused every Worker in an installed copy without llmtool's
  own trust file, merged by pull request 4882 (merge `eefe9ca4`):
  `worker_dispatch.py` `_reference_patterns_for_layout()` returns no policy
  link patterns when that file is missing in an installed copy and
  `_parse_policy()` decides the policy without them.
- The command that makes the worktree of a project Task, merged by pull request
  4886 (merge `67f10819`): `project_cli.py` `add_project_parser()` adds the
  `project worktree` action and `run_project_worktree()` runs it; `cli.py`
  `main()` dispatches it.
- The worktree script that asked for llmtool's own trust file, merged by pull
  request 4889 (merge `ac3c25f0`): `scripts/d6_worktree_lifecycle.py`
  `_own_trust_for_project()` and `_selected_project()` use the project's trust
  alone in an installed copy (`_running_copy_is_installed()` decides it).
- **TreeGuard lookup is no stop:** a tree packed from main `8b5830b8` on
  2026-12-23 holds TreeGuard in `python/treeguard`, the folder that
  `OWN_TREEGUARD_ROOT` of the packed `scripts/d6_worktree_lifecycle.py` names;
  no installed copy has run it yet.

The dedicated single-project installed-tree end-to-end guide remains **open**.

**Still missing for R1:**

1. **Code (not on main):**
   - **Verified-package detector (`card_source.py` / `running_source()`):**
     needed at **Step 7** (Developer start, card build, pin and receipt, and
     Reviewer/Debug rule lookup if review runs). Comes after
     `source_freshness.py` `install_state()` and the packed tree (Developer
     cards are already packed on `main` by PR 4890, merge `318be0e6`;
     Reviewer/Debug card packing is still missing below).
   - **Developer role cards built from the installed package
     (`own_repository_cards.py` and `skill_manifest.py`):** needed at
     **Step 7** (`task_submission_cli.py` `_developer_card_prefix()` and
     `_record_skill_delivery()`), so `common-core.md` and `developer.md` are
     read from the package without `trust.json`, a checkout or GitHub. Needs
     the verified-package detector first.
   - **Card-delivery pin and receipt, pieces A to C (`skill_ledger.py` and
     `task_submission_cli.py`):** needed at **Step 7** (Developer start and
     `run_task_complete()` / `skill_gate.py` `check_completion()`), so
     `DISPATCH_PIN` and `CONTROLLER_DELIVERED` record `package_version` and
     `package_digest` instead of `base_commit`. Order: Piece A (`_row_source()`
     in `skill_ledger.py`, needs nothing) → Piece B (writing package pins and
     receipts in `skill_ledger.py`, needs Piece A, the verified-package
     detector and package card building) → Piece C (`_developer_card_prefix()`
     and `_record_skill_delivery()` in `task_submission_cli.py`, needs Piece B).
   - **Reviewer and Debug cards and rules (`build_tree.py`,
     `own_repository_rules.py`, `skill_manifest.py`, `review_dispatch.py`
     `_review_rules()`, `high_debug.py` `_debug_rules()`):** needed at
     **Step 7** only if formal review, security review or Debug runs. Needs
     packing `reviewer.md`, `debug.md`, `formal-verdict.md` and
     `high-debug-report.md` in `tools/llmtool/npm/build_tree.py`, plus the
     verified-package detector. **Setting to avoid this stop for formal
     review (and Debug):** set `~/.config/llmtool/formal-review.json` to
     `{"formal_review": "not_required"}`; `formal_review_setting.py`
     `required()` then returns `False`, so `task_advance.py`
     `_advance_project_merge()` (via `project_merge_decision.decide_project_task_merge()`)
     and `task_submission_cli.py` `run_task_complete()` skip formal review.
   - **Same-AI security review in a user's own project:** even when
     `formal_review_setting.py` `required()` is `False`,
     `formal_review_setting.py` `security_gate_code()` and
     `review_dispatch.py` `_select_reviewer()` (`kind='security'`, calling
     `_first_usable_reviewer(..., formal=False)`) still refuse
     `SECURITY_REVIEWER_SAME_FAMILY` in Claude-only mode if a PR touches a rule
     file or sensitive path. Needed at **Step 7** only if the R1 Issue touches
     a rule file or sensitive path; otherwise avoided by choosing an R1 Issue
     that touches neither.
   - **GitHub sign-in check before push, PR, review comment or merge (A13.3
     piece 5):** checks that the signed-in GitHub account matches the
     project's registered account at **Step 7**. Not required to avoid a
     collision in single-account R1 (R1 uses one project and one GitHub account,
     and `llmtool doctor` / `github_identity_readiness.py` already checks
     readiness at **Step 4**).
   - **Manual GitHub merge detection (`task_advance.py`):** needed at **Step 5**
     only to close the `NOT_TESTED` (`checks: []`) Task after the user merges
     its PR on GitHub by hand (`NOT_TESTED_AUTO_MERGE_FORBIDDEN` itself is
     already on `main` via PR 4849, merge `1136af74`). Needs nothing before it.
2. **Provide:** a clean supported machine (macOS and Linux `x86_64` verification
   are still missing; Linux ARM64 is shown in Runs 5 and 6A), a different user
   home, an authorized external repository with GitHub sign-in, and the user's
   `claude` CLI and account
   ([A13.4 setup status](a13-4-setup-status.md);
   [A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R1).
3. **Earlier run:** none
   ([A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R1).

### R2

**Gone since `State on main, 2026-12-23`:**

- The record of the place where a run was made (`developer.run_place` for
  `codex`, `agy` and `gw-agent`), merged by pull request 4854 (merge `4eb88d65`).
- The sign-in sources for `opencode` and `agy`, settled by the Advisor and
  merged by pull request 4905 (merge `330e8c88`; [A13.5 gap](a13-5-gap-on-main-2793.md)).
- The guided questions on routes and models, merged by pull request 4885
  (merge `94b284ac`).
- The installed-copy pieces gone under R1 above (Worker dispatch without
  `trust.json`, the project worktree command and script, and the TreeGuard
  lookup) no longer stop R2.

**Still missing for R2:**

1. **Code (not on main):** all installed-copy pieces still listed under R1 above
   (including `task_submission_cli.py` `_bind_codex_native_session()` for `agy`
   and `opencode`, and formal/security Reviewer card delivery and rules in
   `review_dispatch.py` `_review_rules()` when `formal_review_setting.py`
   `required()` is `True`).
2. **Code (not on main):** A13.3 piece 5 (checking that the signed-in GitHub
   account matches the project's registered account before push, pull request,
   review comment or merge) and the sign-in part of piece 6
   ([A13.3 gap](a13-3-gap-on-main-2793.md)).
3. **Code (not on main):** the remainder of A13.5 piece 4 beyond pull requests
   4853 and 4885 (`codex-developer` setup input, and `role_config.py`
   account/credential validation for `agy` and `opencode`;
   [A13.5 gap](a13-5-gap-on-main-2793.md)).
4. **Owner:** confirm the second private repository's name, place, and
   push/merge rights before anything is created (Answers of the Owner,
   2026-12-23, item 11;
   [A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R2).
5. **Provide:** the second private repository, a clean home on a supported
   machine, the shared GitHub sign-in, remote Developer hosts with several
   places and a second host, and AI CLIs and accounts for several AIs
   ([A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R2;
   [A13.4 setup status](a13-4-setup-status.md)).
6. **Earlier run:** **R1** must complete first, because R2 runs alongside
   R1's registered project
   ([A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R2).

### R3

**Gone since `State on main, 2026-12-23`:**

- The ruling on remote checks (`remote` runner option, trust bar and piece
  plan), merged by pull request 4896 (merge `47f59804`;
  [A13.2 remote mode options](a13-2-remote-mode-options.md), sections 5 and 6).
- The ruling on the scope of a backup (12 `PER_USER_FILES` only, excluding
  `projects/<key>/trust.json`, `consents/` and `acceptances/`), merged by pull
  request 4913 (merge `952cd3fe`; [A13.6 gap](a13-6-gap-on-main-2793.md)).
- The uninstall report naming the `projects`, `consents` and `acceptances`
  folders, merged by pull request 4909 (merge `8b5830b8`):
  `uninstall_report.py` `_record_lines()` lists all three and `build_report()`
  includes them.

**Still missing for R3:**

1. **Code (not on main):** `remote` test back end runner and merge-gate glue:
   `task_advance.py` (`_declared_checks()`) still refuses `remote` checks, and
   the `remote` SSH runner, per-user `ssh` place setting/reader, check-step/store
   wiring, merge-gate adapter, setup/doctor wiring and user guide
   ([A13.2 remote mode options](a13-2-remote-mode-options.md), section 6) are
   not on `main`.
2. **Code (not on main):** remaining Owner literals in
   `tools/llmtool/llmtool/worker_dispatch.py` (`_GW_AGENT_PAUSED_REF` and
   `_GW_AGENT_OWNER_REF`), the clean one-way export helper, and non-placeholder
   `package.json` metadata (`llmtool-placeholder`, `0.0.0-placeholder`,
   `"private": true`) (with compatible schema migration waiting for the first
   `schema_version: 2` change;
   [A13.6 gap](a13-6-gap-on-main-2793.md)).
3. **Owner:** issue #3182 release decisions (clean-history public repository
   name and visibility, export authorization, npm package name and initial
   release version, publishing rights and release `GO` if testing with
   published packages; [A13.6 gap](a13-6-gap-on-main-2793.md), questions 1 and 2;
   [A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R3).
4. **Provide:** a clean supported machine, a different user home, an
   authorized repository, GitHub sign-in, and user-owned remote test
   host (`ssh` place) settings
   ([A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R3).
5. **Earlier run:** none named by the inventory for R3
   ([A13.7 acceptance plan](a13-7-acceptance-plan-draft.md), R3).

Where it differs from the text above, this section applies.

## Remote checks on main, 2026-12-23

Point 1 of the list of what is missing for R3 in [Stops now, 2026-12-23](#stops-now-2026-12-23) is merged in five pull requests:

- Pull request 4899, merge `6f513ba2`: `remote_check_runner.py` `run_remote_check` runs one declared check at one exact commit on the user's SSH host through `remote_run_dir.py` (`prepare`, `remove`).
- Pull request 4900, merge `76bb22e4`: `remote_check_setting.py` `read_remote_check_setting` reads the user's setting (`<home>/.config/llmtool/remote-checks.json` and `<home>/.config/llmtool/places.json` via `place_catalogue.py` `read_place_catalogue`) that names the host.
- Pull request 4916, merge `fad8dc6b`: `project_merge_decision.py` `decide_project_task_merge` can use the stored results of remote checks alongside local check records.
- Pull request 4955, merge `565168a7`: `project_remote_checks.py` `run_project_remote_checks` runs the declared remote checks at one commit in declaration order and keeps their results in `project_check_store.py`.
- Pull request 4971, merge `39268bca`: `task_advance.py` `_advance_project_merge` runs them in the merge step (after verifying the open pull request at the published commit and before formal review and merge), and the merge (`project_merge_decision.py` `decide_project_task_merge`) asks for them.

What remains open from that point: `setup` (`user_config_places_plan.py` `plan_extra_files`) can write `remote-checks.json` now (from the `remote_checks` section of the input file, pull request 5001, merge `eef3678b`), and `doctor` (`doctor.py` `collect_doctor_components`) does not report on `remote-checks.json` on this `main`; the user may still write `remote-checks.json` by hand with mode `0600`.

Points 2 to 5 of the list of what is missing for R3 stay.

Where it differs from the text above, this section applies.

## State after the last pieces for R1, 2026-12-23

Source: `main` after pull request 4995, merge `cced47ef`.

### R1

**Merged from `Still missing for R1` in [Stops now, 2026-12-23](#stops-now-2026-12-23):**

1. **Verified-package detector (`card_source.py` `running_source()`):** merged by
   pull request 4893, merge `58a4cca3`.
2. **Developer role cards built from the installed package
   (`own_repository_cards.py` and `skill_manifest.py`):** merged by pull
   request 4895, merge `d86c908d`.
3. **Card-delivery pin and receipt (`skill_ledger.py` and
   `task_submission_cli.py`):** merged by pull request 4908, merge `e6491035`,
   pull request 4947, merge `43f45f73`, and pull request 4975, merge `75d8b4fe`.
4. **Reviewer and Debug cards and rules (`build_tree.py`,
   `own_repository_rules.py`, `skill_manifest.py`, `review_dispatch.py`
   `_review_rules()`, `high_debug.py` `_debug_rules()`):** merged by pull
   request 4892, merge `074982cd`, and pull request 4948, merge `ebdf9322`.
5. **Same-AI security review in a user's own project
   (`formal_review_setting.py` `security_gate_code()`, `review_dispatch.py`
   `_select_reviewer()`):** merged by pull request 4894, merge `96c0c547`,
   and pull request 4963, merge `6776beac`.
6. **GitHub account check (A13.3 piece 5):** merged by pull request 4881,
   merge `0b324c11`.
7. **Manual GitHub merge detection (`task_advance.py`):** merged by pull
   request 4934, merge `64fe97be`.

**Also merged (not on that list):**

- **Worktree script of the package:** pull request 4942, merge `2281256c`.
- **Record of the result:** pull request 4946, merge `935bd6ad`.
- **Binding of the Developer's session:** pull request 4936, merge `fbb63808`,
  and pull request 4981, merge `d1c62133`.
- **Security question at the merge of a user's project:** pull request 4985,
  merge `c613f7e1`.
- **Account folder in setup:** pull request 4989, merge `de7f43f6`.
- **Guided setup for the Claude account folder:** pull request 5002.
- **First publish when `main` moved during the Task:** pull request 5004.
- **Pull request conflicting with `main`:** pull request 5013 (stops with
  `PROJECT_PULL_REQUEST_CONFLICT`).
- **Claude Developer account folder in `doctor`:** pull request 5016 (`doctor.py`
  `collect_doctor_components()` and `_check_claude_developer_account()` report it
  as the optional component `claude_developer_account`).

**State and what remains for R1:**

No stop in the code is known for R1. That is not a result, because push, pull
request, review and merge from an installed copy have not been run anywhere, and
R1 is the run that shows them.

On 2026-12-23, `installed_copy_walk.py` with `--until-push` ran once from
`main` after pull request 4999 (merge `ee859bf6`), on a Linux host in a
sandbox without network, with the `opencode` route, and ended with exit 0. It
showed with an installed copy: build, installation, setup, allowing one Worker,
registration of a project, consent, the recorded Task, the worktree, the
Developer's run, and `task advance` with the commit made and recorded. Then
`task advance` stopped with `PROJECT_PERMISSION_DENIED`, which is wanted,
because the project of the walk gives no right to push. The AI and GitHub were
stand-ins. It did not show the push, the pull request, the review, the merge, a
local check of the project, the bundled PyYAML (because no archive was given),
or Claude as Developer on macOS. This is no real run, and R1 stays the first
one (see [the installed-copy check guide](../guides/a13-installed-copy-check.md)
for the walk itself).

A second walk with an installed copy ran on 2026-12-23, on macOS on an Intel
Mac, in a separate ordinary account without llmtool files, with
`installed_copy_walk.py` and the options `--route claude` and `--until-push`
and with the PyYAML archive. Done were build, the bundled PyYAML,
installation, setup, allowing the Worker, registration, consent, the recorded
Task, the worktree, the start of Claude as Developer under llmtool's write
protection, and the commit with its record; then came the wanted stop
`PROJECT_PERMISSION_DENIED`. The AI, the session of the PM and GitHub were
stand-ins, no real Claude and no sign-in took part, and push, pull request,
review, merge and a local check of the project are still not shown. This is
also no real run, and R1 stays the first one.

What a person must still provide for R1 is the external repository, and the
sign-ins of `claude` and of GitHub in that account; the machine and the account
are there (and Claude as Developer on the user's own machine needs macOS,
`write_boundary.py` `for_platform()`).

One limit remains for R1: the repair after a failed security review in a user's
own project is merged now (pull request 4995, merge `cced47ef`; llmtool starts
the one repair, publishes it and asks for the review again), with the limit of
one repair for each pull request; a second failed review, formal or security,
stops with `PROJECT_REPAIR_CHAIN_UNSUPPORTED`.

### R2

- **Point 2** of the R2 list in
  [Stops now, 2026-12-23](#stops-now-2026-12-23) is merged by pull request
  4881, merge `0b324c11`.
- Of **point 3**, the Codex Developer in setup is merged by pull request 4928,
  merge `72c733c0`.
- **Points 4 to 6** stay.

### R3

- Of **point 2** of the R3 list in
  [Stops now, 2026-12-23](#stops-now-2026-12-23), the fixed links for the home
  LLM (`gw-agent`) are gone by pull request 4930, merge `68af49a4`, and the
  rest of point 2 stays.
- Writing `remote-checks.json` from the `remote_checks` section of the setup
  input file (`user_config_places_plan.py` `plan_extra_files`) is merged by
  pull request 5001, merge `eef3678b`, and pull request 5003 added the optional
  component `remote_checks` to `doctor` (`doctor.py`
  `collect_doctor_components()`).
- **Points 3 to 5** stay.

Where it differs from the text above, this section applies.

## State after run R1, 2026-12-23

Run R1 is done, as recorded on [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985). It was made on 2026-12-23 on macOS 15.8 on Intel (x86_64), in a clean separate account on the Owner's Mac, with a package packed locally from `main` after pull request 5021 (merge `720c96f1`), in the public practice repository `llmtool-dryrun-game`. Claude was the Developer on the same Mac without a command tool, and formal review was set to not required. The Owner ran it with commands given by the PM.

Shown: install; setup by plan and apply, and a second apply with a changed input; three refusals of setup; registration of a project without checks; consent, which lapsed after each change of the project's settings and was given again; a first Task whose pull request llmtool did not merge (`NOT_TESTED_AUTO_MERGE_FORBIDDEN`) and whose merge by hand it then found; two changes of the project's settings; a second Task that stopped with `PROJECT_CHECK_FAILED` before the push and, after the change to the real check, went to a pull request and a merge by llmtool; removal of both worktrees.

Not shown: a formal review, Claude as Reviewer, a check on GitHub, a private repository, a remote host, another AI as Developer.

R1 is done with these limits. The earlier-run point of R2 is therefore met. Where it differs from the text above, this section applies.

## State after run R2, 2026-12-24

Run R2 is **done** on 2026-12-24, recorded in [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649). The run was not a clean one, and its findings are in the record.

On 2026-12-24, the Owner decided (a relayed answer from the chat with the Owner, not a comment by the Owner) that version 1 does not support the development of a user's own project on a remote host: the work for it, `#4478`, waits for a later version, and a project Task on a remote Claude or OpenCode host stays refused with `PROJECT_DEVELOPER_ROUTE_UNSUPPORTED` (`task_submission_cli.py`: `_refuse_project_remote_claude_at_delegate`, `_refuse_project_remote_claude`, `_refuse_project_remote_opencode_at_delegate`).

Therefore:

- The parts of R2 on a remote Developer host and on a full or unreachable host are **out of scope for version 1** and no longer waiting.
- The other points of R2 are **done**, with the record in [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649).
- Checks with mode `remote`, which run R3 covers, are not touched by this decision and stay as they are; so do remote hosts for the development of `llmtool` itself.
- On the same day (2026-12-24), the Owner also decided on one further run before the release: Claude is the PM in a separate account, the user only talks in the chat, and the run fails when the user must paste a command, sign-ins apart.

Where it differs from the text above, this section applies.

## State after run R3, 2026-12-24

Run R3 is **done** on 2026-12-24, recorded in [issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769). It was made on macOS on Intel, in a separate user account that earlier runs had used, with two locally packed packages (`0.0.1` from the merge of pull request 5069, `9a321c43`, and `0.0.2` from the merge of pull request 5075, `6f73f2ea`).

Shown: one real Issue went to a merge by llmtool with Claude as Developer and Codex as formal Reviewer, and one declared remote check passed on an SSH host at exactly the merged head; then a backup and the update, an incomplete package with its refusals, going back with a restore, and the uninstall with npm were done, and the settings, consents, check records and one unfinished Task were unchanged at each of the four later points.

Limits: four starts of the run script and not one uninterrupted run, not a clean account, one Mac on Intel, one remote host, one small check, and the incomplete package was made by renaming one file and not by an npm run that was really interrupted (so an npm run that is really interrupted stays not verified).

Where it differs from the text above, this section applies.

## State after the release of 0.1.0, 2026-12-26

1. `llmtool` `0.1.0` is released on npm as `@davidcatcat/llmtool`; the release record is at [#2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8073462031).
2. This answers the open release points on this page (Question 10 below and R3 item 3): the public repository `davidcatcat/llmtool`, the package name `@davidcatcat/llmtool`, the `MIT` licence, and the Owner's release approval at [#2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8070745567).
3. Publishing from a GitHub workflow and npm access for an AI are not set up and each needs its own word of the Owner.
4. The independent security review of the release is settled and A13.7 is closed for `0.1.0` with its recorded limits; see the [closure check in a13-exit-evidence.md](a13-exit-evidence.md#closure-check-of-a136-and-a137-for-llmtool-010).

Where it differs from the text above, this section applies.

## Questions only the Owner can answer

Nothing here is decided on the Owner's behalf.

1. In single-AI mode, may a same-family Reviewer also perform the security
   review of rule files, or must rule-file security review stay cross-family?
   (A13.5 gap, question 1; inventory section 6, question 1)
2. Must an independent user's local `worker-dispatch.json` keep the Owner as
   policy decider and the repository issue and pull request evidence URLs, or
   may a user-owned dispatch format be accepted? (A13.5 gap, question 2)
3. Which source is authoritative for a new user's `opencode` and `agy`
   credentials, and is `gw-agent` in scope for independent users or paused by
   default? (A13.5 gap, question 3)
4. For A13.5 exit evidence, must a remote-host run with more than one place
   and a second host be shown for every Developer CLI, or is one CLI enough?
   (A13.5 gap, question 4)
5. Which repository is the second one for R2, and are registering it,
   publishing to it and merging in it allowed? Must both be registered
   outside repositories, or may llmtool's own repository count as one of the
   two? (A13.3 gap, questions 1 and 2)
6. Will both projects use the same GitHub account? If so, is refusing an
   account that is not the registered one enough for credentials to count as
   rejected, or must each project have its own sign-in? (A13.3 gap, question
   3)
7. Does the Roadmap word "budgets" ask for a spending or token limit for each
   project, or are the present repair limits and usage on each Task enough?
   (A13.3 gap, question 4)
8. Is a Codex-only loop in the first release, which would add the fourth run
   R4? (inventory section 6, question 2; section 4)
9. Must Android and iOS stay exit conditions, or may they remain not
   verified? (inventory section 6, question 3)
10. What are the release decisions of issue #3182: names, visibility, licence,
    publishing rights and GO? (inventory section 6, question 4; A13.4 setup
    status, public npm publication row; A13 release build draft, Step 7)
11. Which repositories and external mutations are authorized for R1 to R3,
    and who provides the clean machine, repository and GitHub sign-in that
    run 6 waits for? (Roadmap A13.1 and A13.7 rows; A13.4 setup status; Task
    brief; A13.3 gap, question 1)
