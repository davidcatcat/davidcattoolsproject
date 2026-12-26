# A13.7 capability matrix (#2793)

State of **2026-12-26**, for row A13.7 of the
[Roadmap](../../tools/llmtool/ROADMAP.md). The rows are what an outside user
of llmtool can meet. Each row has one of three words:

- **Supported**: a real run is recorded. The row names it with its date and
  its pull request or issue comment, and holds only for what that run did.
- **Tested only**: automatic tests on main show it, and no real run is
  recorded. **Tested only, in part** means that the tests show a part of the
  row's own work; the row says which part.
- **Not verified**: neither was found, or it is not part of version 1. Code
  may be on main all the same. Where a test shows only something beside the
  row's own work, the row stays here and says what the test shows.

A run in the development repository of llmtool itself still makes no row
supported alone. A recorded real run of an installed llmtool package on the
Owner's machines makes a row supported only for what that run did and with the
limits that the row names; no such run is a run of an outside user. R1, R2, R3,
the installation from the public npm registry on 2026-12-25
([issue 2793, comment 8073462031](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8073462031)),
Trial 2 on 2026-12-26
([issue 2793, comment 8086352589](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8086352589)),
and the single-AI run on 2026-12-26
([issue 2793, comment 8089823171](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8089823171))
are such runs, alongside other recorded runs with an installed package such as
run 5 and run 6 named in the rows below.

This is not the final matrix. The final one is made from the three real runs
R1, R2 and R3 of A13.7, laid out in section 4 of the
[2026-12-12 inventory](a13-requirements-inventory-20261212.md). R1 (2026-12-23), R2 (2026-12-24) and R3 (2026-12-24) are recorded. The first version was made only
from the status pages, gap pages and guides linked below. For this version
these test modules in `tools/llmtool/tests` were read too, on main `e6cf242d`
(and on merge `1136af74` for the three modules of a project without checks):

- projects: `test_project_cli.py`, `test_project_register_commit.py`,
  `test_project_settings_update_2793.py`, `test_project_unregister_2793.py`,
  `test_two_projects_one_store_2793.py`;
- checks and merge: `test_project_check_run_2793.py`,
  `test_project_checks_publish_2793.py`, `test_github_check_flow_3560.py`,
  `test_project_merge_decision_2793.py`, `test_project_merge_advance_2793.py`;
- one AI only: `test_single_ai_mode_t3_merge.py`,
  `test_single_ai_mode_t6_dispatch.py`;
- npm package: `test_lifecycle_restore_2793.py`,
  `test_uninstall_report_2793.py`.

The tests were read and not run for this page. They use no real home, no real
GitHub and no real AI service. A row that names no test may still have one in
a module that was not read. Of the two setup modules named in the table only
the names of the tests were looked at; their state is as in the first version.
A pull request is named where the pages name it.

Six records are named more than once:

- **Run R1**: 2026-12-23, on the Owner's Mac in a clean separate account with
  an installed package packed locally from main after pull request 5021, merge
  `720c96f1`, in the public practice repository `llmtool-dryrun-game`
  ([issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985);
  described in the [A13.7 readiness](a13-7-readiness-on-main-2793.md), "State
  after run R1, 2026-12-23"). Claude was the Developer on the same Mac without
  a command tool, and formal review was set to not required. It showed the
  steps listed there and not a formal review, Claude as Reviewer, a check on
  GitHub, a private repository, a remote host, or another AI as Developer.
- **Run R2**: 2026-12-24, one run on macOS on Intel by the Owner in a separate
  account with an installed package
  ([issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649);
  described in the [A13.7 acceptance plan](a13-7-acceptance-plan-draft.md)
  and [A13.7 R2 run sheet](../guides/a13-r2-run-sheet.md)). It was not a clean
  run: a review was started again by hand and one project needed three Tasks.
  It covered OpenCode alongside Claude as Developer, Codex and Claude as formal
  Reviewer, several AIs, a private repository, a GitHub check by a `push` run,
  two projects at once, a cross-project refusal, and taking a project off the
  list with and without unfinished Tasks. A remote Developer host for a
  user's project is not part of version 1, by the Owner's decision of
  2026-12-24 as [a13-7-acceptance-plan-draft.md](a13-7-acceptance-plan-draft.md)
  states it.
- **Run R3**: 2026-12-24, on macOS on Intel in a separate user account that earlier runs had used, with two locally packed packages (`0.0.1` from the merge of pull request 5069, `9a321c43`, and `0.0.2` from the merge of pull request 5075, `6f73f2ea`)
  ([issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769);
  described in the [A13.7 acceptance plan](a13-7-acceptance-plan-draft.md)
  and [A13.7 R3 run sheet](../guides/a13-r3-run-sheet.md)). One real Issue went
  to a merge by llmtool with Claude as Developer and Codex as formal Reviewer,
  and one declared remote check passed on an SSH host at exactly the merged
  head. Then a backup and the update, an incomplete package with its refusals,
  going back with a restore, and the uninstall with npm were done, and the
  settings, consents, check records and one unfinished Task were unchanged at
  each of the four later points. Limits: four starts of the run script and not
  one uninterrupted run, not a clean account, one Mac on Intel, one remote host,
  one small check, and the incomplete package was made by renaming one file and
  not by an npm run that was really interrupted (so an npm run that is really
  interrupted stays not verified).
- **Run 5**: 2026-12-19, a fresh Linux ARM64 machine with Python 3.9, the
  package packed locally from main `4f978ab2`
  ([issue 3094, comment 7869952227](https://github.com/davidcatcat/davidcattoolsproject/issues/3094#issuecomment-7869952227);
  described in the [A13.4 setup status](a13-4-setup-status.md)). It was a
  check made by this project, and no project was registered and no Issue was
  worked on in it. The pages do not say who owns the machine.
- **Run 6, phase A**: 2026-12-22, a reused Linux ARM64 test host with new
  empty homes, not a fresh machine, and a package packed from main `1a883704`
  ([issue 3094, comment 7950808330](https://github.com/davidcatcat/davidcattoolsproject/issues/3094#issuecomment-7950808330);
  described in the [A13.4 setup status](a13-4-setup-status.md)). The install,
  both forms of setup and the three refusals of the setup command worked. The
  steps that need a GitHub sign-in were not run; the status page lists as not
  run the registration, `doctor` with the roles, the interrupted setup and the
  uninstall report.
- **Owner's test runs**: 2026-12-18, pull requests 1 to 5 of the Owner's test
  repository `llmtool-dryrun-game`, each to a merge, with local checks
  (comments on issue 2793; described in the
  [A13.2 gap page](a13-2-gap-on-main-2793.md)). They are the Owner's own runs
  and are not shown with an installed package
  ([A13.7 readiness](a13-7-readiness-on-main-2793.md), corrections, point 4),
  so they make no row supported.

## Matrix

| Area | What the user meets | State | Evidence, or why not |
| --- | --- | --- | --- |
| System | Linux ARM64 | **Supported** | Run 5, 2026-12-19, issue 3094, comment 7869952227: install, setup and `doctor`, with Python 3.9. Also run 6, phase A, 2026-12-22, issue 3094, comment 7950808330: install and setup on a reused host, without `doctor`. Development from an Issue to a merge was not part of it. |
| System | Linux x86_64 | **Not verified** | No run is named in the [A13.7 readiness](a13-7-readiness-on-main-2793.md), section 2, row 11. |
| System | macOS on ARM | **Not verified** | The [A13.4 setup status](a13-4-setup-status.md) says macOS is not verified. |
| System | macOS on Intel | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): macOS 15.8 on Intel (x86_64), on the Owner's Mac in a clean separate account with an installed package. Limits: public practice repository `llmtool-dryrun-game`, Claude as Developer without a command tool, formal review not required; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. Also Run R2, 2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649): macOS on Intel, on the Owner's Mac in a separate account with an installed package. Limits: no remote Developer host, no remote test host, no AGY/Codex/home LLM as Developer, no AGY as Reviewer. |
| System | Windows | **Not verified** | Not part of version 1 ([install guide draft](../guides/a13-install-guide-draft.md)). |
| npm package | Install from a locally packed file, for one user | **Supported** | Run 5, 2026-12-19, issue 3094, comment 7869952227: installed in a per-user folder; `llmtool --help` and `llmtool --version` ran. Also run 6, phase A, 2026-12-22, issue 3094, comment 7950808330: installed into a new prefix on a reused host. Runs 5 and 6 were Linux ARM64 only. Also Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): installed on macOS 15.8 on Intel (x86_64) on the Owner's Mac in a clean separate account, from a package packed locally from main after pull request 5021, merge `720c96f1`. Limits: public practice repository `llmtool-dryrun-game`, Claude as Developer without a command tool, formal review not required; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. |
| npm package | Install from the public npm registry | **Supported** | Shown on 2026-12-25, [issue 2793, comment 8073462031](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8073462031): the public version `0.1.0` of `@davidcatcat/llmtool` was installed from the public npm registry once, with an empty home folder on a Mac, where `llmtool --version` gave `0.1.0` and the guide list opened. No Task was run with this installation yet. |
| npm package | Update to a newer version | **Supported** | Run R3, 2026-12-24, [issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769): backup and update from locally packed `0.0.1` (pull request 5069, merge `9a321c43`) to `0.0.2` (pull request 5075, merge `6f73f2ea`) on macOS on Intel in a separate user account that earlier runs had used; settings, consents, check records and one unfinished Task stayed unchanged. Limits: four starts of the run script and not one uninterrupted run, not a clean account, one Mac on Intel, no published package. |
| npm package | Update that was interrupted | **Not verified** | Run R3, 2026-12-24, [issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769) showed the refusals with an incomplete package (made by renaming one file) and that putting the one missing file back made the package complete again; an npm run that was really interrupted is not verified, and what npm leaves behind is unknown. Limits: four starts of the run script, not a clean account, one Mac on Intel. |
| npm package | Going back to an earlier version | **Supported** | Run R3, 2026-12-24, [issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769): reinstalled locally packed `0.0.1` and ran `llmtool lifecycle restore` on macOS on Intel in a separate user account that earlier runs had used; settings, consents, check records and one unfinished Task stayed unchanged. Limits: four starts of the run script and not one uninterrupted run, not a clean account, one Mac on Intel, no published package. Earlier: `test_lifecycle_restore_2793.py` shows only the restore of the user files from a backup, not the change of the package with npm and not the command. By the ruling in the [A13.6 gap page](a13-6-gap-on-main-2793.md) of 2026-12-23, a backup holds the user's settings files but no trust file of a project, no consent and no acceptance. |
| npm package | Report before an uninstall (`llmtool uninstall-report`) | **Supported** | Run 5, 2026-12-19, issue 3094, comment 7869952227: the read-only report ran. Linux ARM64 only. |
| npm package | Uninstall with npm | **Supported** | Run R3, 2026-12-24, [issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769): `npm uninstall` on macOS on Intel in a separate user account that earlier runs had used; settings, consents, check records and one unfinished Task stayed unchanged. Limits: four starts of the run script and not one uninterrupted run, not a clean account, one Mac on Intel. |
| Setup | Guided form, with questions | **Supported** | Run 5, 2026-12-19, issue 3094, comment 7869952227: applied on a fresh home. Also run 6, phase A, 2026-12-22, issue 3094, comment 7950808330: worked in a real terminal with a new empty home. Linux ARM64 only, without a project registration. |
| Setup | Form without questions (`--plan`, then `--apply`) | **Supported** | Run 5, 2026-12-19, issue 3094, comment 7869952227: planned and applied on a fresh home, every Worker paused. Also run 6, phase A, 2026-12-22, issue 3094, comment 7950808330: the same with a new empty home on a reused host. Runs 5 and 6 were Linux ARM64 only, without a project registration. Afterwards `doctor` still reports `WORKER_REPOSITORY_CONFIG_INVALID` until the owner trust file exists. The input file can also name the Claude account folder (pull request 4989, merge `de7f43f6`) and the host for remote checks (pull request 5001, merge `eef3678b`), shown by the tests in `test_user_config_claude_2793.py` and `test_user_config_remote_checks_2793.py` and by no recorded real run for those inputs. Also Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): setup by plan and apply, and a second apply with a changed input, on macOS 15.8 on Intel (x86_64) on the Owner's Mac in a clean separate account. Limits: public practice repository `llmtool-dryrun-game`, Claude as Developer without a command tool, formal review not required; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. Also Run R2, 2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649): setup by plan and apply for several AIs and required formal review on macOS on Intel in the Owner's separate account. Limits: no remote Developer host and no remote test host. |
| Setup | Setup that was interrupted and is run again | **Supported** | Trial 2, 2026-12-26, [issue 2793, comment 8086352589](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8086352589): on macOS on Intel with the release file of `0.1.0` and separate empty homes, the apply step of setup was ended with `SIGKILL` when one, two and three of its four settings files were there; each time the old plan was refused with `SETUP_CLI_PLAN_DIGEST_MISMATCH`, a new plan and apply gave exit `0`, and all four files were the same as after a setup without an interruption. Limits: included no project registration and no power loss; macOS on ARM and Linux x86_64 stay not verified; an npm run that is interrupted stays not verified. Earlier: `test_setup_interrupt_recovery_3094.py`, [pull request 4568](https://github.com/davidcatcat/davidcattoolsproject/pull/4568). Neither run 5 nor run 6, phase A, ran this step. |
| Setup | Setup run again to change settings | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): a second apply with a changed input, for the form without questions only, on macOS 15.8 on Intel (x86_64) on the Owner's Mac in a clean separate account. Limits: public practice repository `llmtool-dryrun-game`, Claude as Developer without a command tool, formal review not required; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. `test_setup_reconfigure_3094.py`, [pull request 4573](https://github.com/davidcatcat/davidcattoolsproject/pull/4573). Since pull request 4885, merge `94b284ac`, a second run of the guided form keeps the routes and models a user already has, shown by the tests in `test_setup_guided_3094.py` and by no real run. |
| Project | Registration | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): registration of a project without checks on macOS 15.8 on Intel (x86_64) on the Owner's Mac in a clean separate account with an installed package. Limits: public practice repository `llmtool-dryrun-game`, Claude as Developer without a command tool, formal review not required; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. Also Run R2, 2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649): registration of a second project (a private repository with a local check and a GitHub check) on macOS on Intel in the Owner's separate account. Limits: no remote Developer host and no remote test host. Earlier: `test_project_register_commit.py` ([pull request 3576](https://github.com/davidcatcat/davidcattoolsproject/pull/3576)): a confirmed plan writes the project's settings file and its entry in the list of projects, and changed or colliding input is refused; the answers of Git and GitHub are stand-ins. `test_project_cli.py` ([pull request 3581](https://github.com/davidcatcat/davidcattoolsproject/pull/3581) for the command; both by the [exit evidence page](a13-exit-evidence.md)): the command passes the confirmed plan on, with the plan and the write replaced by stand-ins. No test read shows the command and the write together, or a real GitHub repository. Run 5 did not show it, because the step refused then; the correction is merged by pull request 4651, and run 6, phase A, did not run the step ([A13.4 setup status](a13-4-setup-status.md)). |
| Project | Change of a registered project's settings | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): two changes of the project's settings; after each change consent lapsed and was given again, on macOS 15.8 on Intel (x86_64) on the Owner's Mac in a clean separate account. Limits: public practice repository `llmtool-dryrun-game`, Claude as Developer without a command tool, formal review not required; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. Earlier: `test_project_cli.py`, command merged by [pull request 4826](https://github.com/davidcatcat/davidcattoolsproject/pull/4826): plan and confirmed apply through the command change the checks, the kind of data and the allowed providers. `test_project_settings_update_2793.py`, library step merged by [pull request 4814](https://github.com/davidcatcat/davidcattoolsproject/pull/4814): the same three fields one by one, the refusals, and a cut in between. Other settings cannot be changed ([ruling page](a13-1-o7-update-ruling.md)). |
| Project | Removal from the list of projects | **Supported** | Run R2, 2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649): `llmtool project unregister` refused with `PROJECT_TASKS_UNFINISHED` while a Task was unfinished, then removed the second project's entry after its Tasks finished, on macOS on Intel in the Owner's separate account. Limits: macOS on Intel only; the removed project's folder, Task records, worktrees and repository stayed on disk. Earlier: the command is merged by [pull request 4834](https://github.com/davidcatcat/davidcattoolsproject/pull/4834), merge `67a8dd41`; `test_project_cli.py` shows plan and confirmed apply through it: only the project's entry goes, and a project with unfinished Tasks is refused. `test_project_unregister_2793.py` shows the library step, merged by [pull request 4819](https://github.com/davidcatcat/davidcattoolsproject/pull/4819) ([ruling page](a13-1-o7-update-ruling.md)). |
| AI as Developer | Claude | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): Claude as Developer on the same Mac (the Owner's Mac, in a clean separate account), without a command tool, with formal review set to not required. Limits: public practice repository `llmtool-dryrun-game`; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. Also Run R2, 2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649): Claude as Developer on the Owner's Mac in a separate account, with Codex as formal Reviewer. Limits: macOS on Intel only, no remote Developer host. |
| AI as Developer | OpenCode | **Supported** | Run R2, 2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649): OpenCode as Developer on the Owner's Mac in a separate account, with Claude as formal Reviewer, on the second (private) project. Limits: macOS on Intel only, no remote Developer host. The source of the sign-in settings is settled: the program's own sign-in is used, made by the user on each machine, as the [A13.5 sign-in sources page](a13-5-signin-sources-2793.md) says (pull request 4905, merge `330e8c88`). |
| AI as Developer | AGY | **Not verified** | As for OpenCode. |
| AI as Developer | Codex | **Not verified** | As for Claude. A loop with Codex alone comes after the first release ([A13.7 readiness](a13-7-readiness-on-main-2793.md), answer 8). |
| AI as Developer | Home LLM (`gw-agent`) | **Not verified** | Not offered to others in version 1 and stays paused ([A13.5 gap page](a13-5-gap-on-main-2793.md), answer 3). |
| AI as Reviewer | Codex | **Supported** | Run R2, 2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649): Codex as formal Reviewer for Claude as Developer on the Owner's Mac in a separate account. Limits: macOS on Intel only, no remote Developer host. |
| AI as Reviewer | Claude | **Supported** | Run R2, 2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649): Claude as formal Reviewer for OpenCode as Developer on the Owner's Mac in a separate account. Limits: macOS on Intel only, no remote Developer host. |
| AI as Reviewer | AGY | **Not verified** | As for Codex as Reviewer. |
| AI as Reviewer | OpenCode or home LLM | **Not verified** | The [install guide draft](../guides/a13-install-guide-draft.md) names no Reviewer role for them. |
| Number of AIs | One AI only | **Supported** | Recorded on 2026-12-26, [issue 2793, comment 8089823171](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8089823171): the released npm package `0.1.0`, on macOS on Intel in a separate user account, took Issue 19 to pull request 20 of the public practice repository `llmtool-dryrun-game` and merged it by llmtool (head `594d8bde8da74acc9a9723aeac38c96af2acfc17`). Single-AI mode was on, formal review was required, and only `claude-developer` and `claude-reviewer` were allowed (the check for `codex-reviewer` answered `OWNER_PAUSED`); llmtool chose the Reviewer itself, and Claude gave the formal PASS at the exact head with the label naming `claude` as author and reviewer. Limits: a prepared script gave the llmtool commands (not a run by chat); the Reviewer ran no tests; the project has one local check without which llmtool refuses the merge, and the run's log does not show the output of that check; there was no repair; the one AI was Claude, and a loop with Codex only is not shown; macOS on Intel only. Earlier: `test_single_ai_mode_t6_dispatch.py` ([pull request 4340](https://github.com/davidcatcat/davidcattoolsproject/pull/4340), by the [single-AI mode status](single-ai-mode-3830-status.md)) and `test_single_ai_mode_t3_merge.py` (its pull request is not named in the pages), both using stand-ins for the AI and GitHub and no registered project. A security review by the same family stays refused. |
| Number of AIs | Several AIs | **Supported** | Run R2, 2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649): Claude as Developer with Codex as formal Reviewer on the first project, and OpenCode as Developer with Claude as formal Reviewer on the second project, on the Owner's Mac in a separate account. Limits: macOS on Intel only, no AGY/Codex/home LLM as Developer, no AGY as Reviewer, no remote Developer host. |
| Place of the Developer | Own machine | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): Claude as Developer on the Owner's Mac in a clean separate account, without a command tool, with an installed package. Limits: public practice repository `llmtool-dryrun-game`; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. Also Run R2, 2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649): Claude and OpenCode as Developer on the Owner's Mac in a separate account. Limits: macOS on Intel only, no remote Developer host. |
| Place of the Developer | Remote host | **Not verified** | Not part of version 1: a remote Developer host for a user's project is out of scope for version 1 by the Owner's decision of 2026-12-24 as [a13-7-acceptance-plan-draft.md](a13-7-acceptance-plan-draft.md) states it (`task_submission_cli.py`: `_refuse_project_remote_claude_at_delegate`, `_refuse_project_remote_claude`, `_refuse_project_remote_opencode_at_delegate` refuse with `PROJECT_DEVELOPER_ROUTE_UNSUPPORTED`; `run_task_agy_delegate`, `run_task_codex_delegate` and `run_task_gw_agent_delegate` run locally only). In use by this project for llmtool's own development only ([inventory](a13-requirements-inventory-20261212.md), section 1.1), which does not count. |
| Place of the tests | Own machine | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): local checks on macOS 15.8 on Intel (x86_64) on the Owner's Mac in a clean separate account; the second Task stopped with `PROJECT_CHECK_FAILED` before the push, and after the change to the real check went to a pull request and a merge by llmtool. Limits: public practice repository `llmtool-dryrun-game`; no GitHub check, private repository, remote host, formal review or other AI as Developer. `test_project_check_run_2793.py`: a check command runs as a real program on the machine, in a fresh copy that is removed afterwards. `test_project_checks_publish_2793.py`: a project's local checks run on the recorded commit before the push, and a failed or unfinished one stops it. `test_project_merge_decision_2793.py`: without a passed record there is no merge. The copy's content, the outcome of the check command, the push and GitHub are stand-ins where the module needs them. The pages do not name the pull requests. The Owner's earlier test runs used local checks too; they do not count. |
| Place of the tests | Remote host | **Supported** | Run R3, 2026-12-24, [issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769): one real Issue went to a merge by llmtool with Claude as Developer and Codex as formal Reviewer, and one declared remote check passed on an SSH host at exactly the merged head, on macOS on Intel in a separate user account that earlier runs had used. Limits: four starts of the run script and not one uninterrupted run, not a clean account, one Mac on Intel, one remote host, one small check. Earlier: `test_remote_check_runner_2793.py`: `remote_check_runner.py` `run_remote_check` runs one declared check at one exact commit with exit code, stream digests, timeout, and cleanup; no network and no real SSH are used, and the injected transport runs the host programs (`remote_run_dir.py`) as local processes on a temporary repository (or scripted responses). `test_project_remote_checks_2793.py`: `project_remote_checks.py` `run_project_remote_checks` runs declared `remote` checks in declaration order, stores outcomes in a separate remote check record, reuses final decisions, and retries after refusals; the setting reader (`read_remote_check_setting`) and remote runner (`run_remote_check`) are stand-ins, and no SSH process is started. `test_project_remote_checks_open_2793.py` (pull request 4971, merge `39268bca`): `task_advance.py` `advance` runs declared `remote` checks in the merge step (not at publish and not under `--plan`), reads both local and remote records in `project_merge_decision.py` `decide_project_task_merge`, and stops on failure, timeout, or refusal; the setting reader and SSH runner are stand-ins for the user's host, and GitHub and review dispatch are simulated against the fixture repository. Setup can also write the `remote-checks.json` setting from the `remote_checks` section of the input file (`user_config_places_plan.py` `plan_extra_files`, pull request 5001, merge `eef3678b`, shown by `test_user_config_remote_checks_2793.py` and by no real run). |
| Place of the tests | GitHub | **Supported** | Run R2, 2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649): exact-head GitHub check via a `push` run on the second project, on the Owner's Mac in a separate account. Limits: macOS on Intel only, the second project also had a local check (a project with GitHub checks only was not run), no remote test host. Earlier: `test_project_merge_decision_2793.py`, reading merged by [pull request 4824](https://github.com/davidcatcat/davidcattoolsproject/pull/4824) ([A13.2 gap page](a13-2-gap-on-main-2793.md)): at the merge decision a passed GitHub check of the exact head allows the merge, and a failed, running, missing or unreadable one refuses it. `test_github_check_flow_3560.py`: how the answers of GitHub are judged. GitHub's answers are stand-ins, and the project has a local check as well; `test_project_checks_publish_2793.py` shows that a project with GitHub checks only is refused before the push. |
| Projects | A private repository | **Supported** | Run R2, 2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649): the second project was a private repository registered, fetched, pushed, reviewed and merged on the Owner's Mac in a separate account. Limits: macOS on Intel only, shared GitHub AI sign-in, no remote Developer host. |
| Projects | Two projects at once | **Supported** | Run R2, 2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649): two projects beside each other in one Task store, both merged with no cross-project mixing, on the Owner's Mac in a separate account. Limits: macOS on Intel only, shared GitHub AI account, no remote Developer host. Earlier: `test_two_projects_one_store_2793.py`: two projects in turn in one Task store, each to its own merge, with stand-ins for Git, GitHub and the check command; [pull request 4812](https://github.com/davidcatcat/davidcattoolsproject/pull/4812), merge `f4651af5`; the check of the GitHub sign-in is not part of it ([A13.3 gap page](a13-3-gap-on-main-2793.md)). |
| Projects | Command of one project refused on a Task of the other | **Supported** | Run R2, 2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649): `task advance --plan` with the second project's `LLMTOOL_PROJECT` on the first project's Task refused with `PROJECT_CONTEXT_MISMATCH`, on the Owner's Mac in a separate account. Limits: macOS on Intel only, tested via `task advance --plan`. |
| Projects | A project without checks | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): registered a project without checks; its first Task's pull request was not merged by llmtool (`NOT_TESTED_AUTO_MERGE_FORBIDDEN`) and llmtool then found the merge by hand. Limits: public practice repository `llmtool-dryrun-game`, manual GitHub merge needed for that Task; no GitHub check, private repository, remote host, formal review or other AI as Developer. [Pull request 4849](https://github.com/davidcatcat/davidcattoolsproject/pull/4849), merge `1136af74`, with stand-ins for Git and GitHub. `test_project_checks_publish_2793.py`: an empty `checks` list publishes the pull request without running a check or writing a check record, while keeping the trust and head checks. `test_project_merge_decision_2793.py`: the merge gate refuses automatic merge with `NOT_TESTED_AUTO_MERGE_FORBIDDEN` (requiring formal review first when the machine requires it). `test_project_merge_advance_2793.py`: `task_advance` asks for formal review first when required, and after PASS (or with review off) refuses with `NOT_TESTED_AUTO_MERGE_FORBIDDEN` and the message that the project has no checks so llmtool does not merge and the user can merge it on GitHub. |
| Target platform | Android | **Not verified** | No build was run; listed so by the [Roadmap](../../tools/llmtool/ROADMAP.md). |
| Target platform | iOS | **Not verified** | As for Android. |

## Rows that the three runs will fill

The split is the one of the
[inventory](a13-requirements-inventory-20261212.md), section 4. A run fills a
row only for the system and the AI services it really uses. R1 (2026-12-23),
R2 (2026-12-24) and R3 (2026-12-24) are recorded. Registration, tests on the
own machine, OpenCode as Developer, Codex and Claude as formal Reviewer, several
AIs, tests on GitHub, two projects at once, a private repository, a
cross-project refusal, removal of a project, tests on a remote host, update to
a newer version, going back to an earlier version, and uninstall with npm are
recorded by R1, R2 and R3, and setup that was interrupted and is run again is
supported by Trial 2 (2026-12-26,
[issue 2793, comment 8086352589](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8086352589))
with the limits in that row, one AI only is supported by the single-AI run on
2026-12-26
([issue 2793, comment 8089823171](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8089823171))
with the limits in that row, and an npm run that is really interrupted stays not
verified.

- **R1**: recorded (2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985))
  for install on a clean machine; registration; Claude as Developer; the
  Developer on the own machine; and tests on the own machine, with the limits
  in the [A13.7 readiness](a13-7-readiness-on-main-2793.md). From R1's list,
  one AI only had stayed open because R1 had one AI and no review; it is now
  supported by the single-AI run on 2026-12-26
  ([issue 2793, comment 8089823171](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8089823171))
  with the limits in that row. Nothing stays open from R1's list.
- **R2**: recorded (2026-12-24, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649))
  for OpenCode as Developer, Codex and Claude as formal Reviewer, several AIs,
  tests on GitHub by a `push` run, a private repository, two projects at once,
  a command of one project refused on a Task of the other, and taking a project
  off the list with and without unfinished Tasks. A remote Developer host for a
  user's project is not part of version 1 by the Owner's decision of 2026-12-24
  as [a13-7-acceptance-plan-draft.md](a13-7-acceptance-plan-draft.md) states
  it.
- **R3**: recorded (2026-12-24, [issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769))
  for tests on a remote host, update to a newer version, going back to an
  earlier version, and uninstall with npm, plus the refusals with an incomplete
  package and the way back (while an npm run that is really interrupted stays
  not verified), with the limits in the
  [A13.7 readiness](a13-7-readiness-on-main-2793.md).
- **By the machine chosen for each run**: the row of its system. R1, R2 and R3
  all used macOS on Intel.
- **By none of the three as laid out**: Windows, Android and iOS; the home LLM;
  Codex as Developer; and a remote Developer host for a user's project (not part of
  version 1). They stay as they are until another run or test is recorded. Install
  from the public npm registry was shown on 2026-12-25
  ([issue 2793, comment 8073462031](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8073462031)):
  the public version `0.1.0` was installed once with an empty home folder on a Mac,
  `llmtool --version` gave `0.1.0` and the guide list opened, and no Task was run
  with this installation yet.
