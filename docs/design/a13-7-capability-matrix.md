# A13.7 capability matrix (#2793)

State of **2026-12-23**, for row A13.7 of the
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

A run in llmtool's own repository or on the Owner's own machines is named as
such. It is not a run of an outside user. Such a run alone makes no row
supported, except R1: the rows below that name it are marked Supported with
that limit.

This is not the final matrix. The final one is made from the three real runs
R1, R2 and R3 of A13.7, laid out in section 4 of the
[2026-12-12 inventory](a13-requirements-inventory-20261212.md). R1 is recorded
(2026-12-23); R2 and R3 are not recorded yet. The first version was made only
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

Four records are named more than once:

- **Run R1**: 2026-12-23, on the Owner's Mac in a clean separate account with
  an installed package packed locally from main after pull request 5021, merge
  `720c96f1`, in the public practice repository `llmtool-dryrun-game`
  ([issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985);
  described in the [A13.7 readiness](a13-7-readiness-on-main-2793.md), "State
  after run R1, 2026-12-23"). Claude was the Developer on the same Mac without
  a command tool, and formal review was set to not required. It showed the
  steps listed there and not a formal review, Claude as Reviewer, a check on
  GitHub, a private repository, a remote host, or another AI as Developer.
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
| System | macOS on Intel | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): macOS 15.8 on Intel (x86_64), on the Owner's Mac in a clean separate account with an installed package. Limits: public practice repository `llmtool-dryrun-game`, Claude as Developer without a command tool, formal review not required; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. |
| System | Windows | **Not verified** | Not part of version 1 ([install guide draft](../guides/a13-install-guide-draft.md)). |
| npm package | Install from a locally packed file, for one user | **Supported** | Run 5, 2026-12-19, issue 3094, comment 7869952227: installed in a per-user folder; `llmtool --help` and `llmtool --version` ran. Also run 6, phase A, 2026-12-22, issue 3094, comment 7950808330: installed into a new prefix on a reused host. Runs 5 and 6 were Linux ARM64 only. Also Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): installed on macOS 15.8 on Intel (x86_64) on the Owner's Mac in a clean separate account, from a package packed locally from main after pull request 5021, merge `720c96f1`. Limits: public practice repository `llmtool-dryrun-game`, Claude as Developer without a command tool, formal review not required; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. |
| npm package | Install from the public npm registry | **Not verified** | No package is published; its name and the release wait for the Owner ([A13.6 gap page](a13-6-gap-on-main-2793.md)). |
| npm package | Update to a newer version | **Not verified** | The [install guide draft](../guides/a13-install-guide-draft.md) has the steps with npm and says none was shown on a clean machine. |
| npm package | Update that was interrupted | **Not verified** | As for the update; what npm leaves behind is unknown. |
| npm package | Going back to an earlier version | **Not verified** | As for the update: npm and `llmtool lifecycle restore`, steps written, not shown. `test_lifecycle_restore_2793.py` shows only the restore of the user files from a backup, not the change of the package with npm and not the command. By the ruling in the [A13.6 gap page](a13-6-gap-on-main-2793.md) of 2026-12-23, a backup holds the user's settings files but no trust file of a project, no consent and no acceptance. |
| npm package | Report before an uninstall (`llmtool uninstall-report`) | **Supported** | Run 5, 2026-12-19, issue 3094, comment 7869952227: the read-only report ran. Linux ARM64 only. |
| npm package | Uninstall with npm | **Not verified** | No uninstall on a clean machine is recorded ([A13.6 gap page](a13-6-gap-on-main-2793.md)). |
| Setup | Guided form, with questions | **Supported** | Run 5, 2026-12-19, issue 3094, comment 7869952227: applied on a fresh home. Also run 6, phase A, 2026-12-22, issue 3094, comment 7950808330: worked in a real terminal with a new empty home. Linux ARM64 only, without a project registration. |
| Setup | Form without questions (`--plan`, then `--apply`) | **Supported** | Run 5, 2026-12-19, issue 3094, comment 7869952227: planned and applied on a fresh home, every Worker paused. Also run 6, phase A, 2026-12-22, issue 3094, comment 7950808330: the same with a new empty home on a reused host. Runs 5 and 6 were Linux ARM64 only, without a project registration. Afterwards `doctor` still reports `WORKER_REPOSITORY_CONFIG_INVALID` until the owner trust file exists. The input file can also name the Claude account folder (pull request 4989, merge `de7f43f6`) and the host for remote checks (pull request 5001, merge `eef3678b`), shown by the tests in `test_user_config_claude_2793.py` and `test_user_config_remote_checks_2793.py` and by no recorded real run for those inputs. Also Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): setup by plan and apply, and a second apply with a changed input, on macOS 15.8 on Intel (x86_64) on the Owner's Mac in a clean separate account. Limits: public practice repository `llmtool-dryrun-game`, Claude as Developer without a command tool, formal review not required; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. |
| Setup | Setup that was interrupted and is run again | **Tested only** | `test_setup_interrupt_recovery_3094.py`, [pull request 4568](https://github.com/davidcatcat/davidcattoolsproject/pull/4568). Neither run 5 nor run 6, phase A, ran this step. |
| Setup | Setup run again to change settings | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): a second apply with a changed input, for the form without questions only, on macOS 15.8 on Intel (x86_64) on the Owner's Mac in a clean separate account. Limits: public practice repository `llmtool-dryrun-game`, Claude as Developer without a command tool, formal review not required; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. `test_setup_reconfigure_3094.py`, [pull request 4573](https://github.com/davidcatcat/davidcattoolsproject/pull/4573). Since pull request 4885, merge `94b284ac`, a second run of the guided form keeps the routes and models a user already has, shown by the tests in `test_setup_guided_3094.py` and by no real run. |
| Project | Registration | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): registration of a project without checks on macOS 15.8 on Intel (x86_64) on the Owner's Mac in a clean separate account with an installed package. Limits: public practice repository `llmtool-dryrun-game`, Claude as Developer without a command tool, formal review not required; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. Earlier: `test_project_register_commit.py` ([pull request 3576](https://github.com/davidcatcat/davidcattoolsproject/pull/3576)): a confirmed plan writes the project's settings file and its entry in the list of projects, and changed or colliding input is refused; the answers of Git and GitHub are stand-ins. `test_project_cli.py` ([pull request 3581](https://github.com/davidcatcat/davidcattoolsproject/pull/3581) for the command; both by the [exit evidence page](a13-exit-evidence.md)): the command passes the confirmed plan on, with the plan and the write replaced by stand-ins. No test read shows the command and the write together, or a real GitHub repository. Run 5 did not show it, because the step refused then; the correction is merged by pull request 4651, and run 6, phase A, did not run the step ([A13.4 setup status](a13-4-setup-status.md)). |
| Project | Change of a registered project's settings | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): two changes of the project's settings; after each change consent lapsed and was given again, on macOS 15.8 on Intel (x86_64) on the Owner's Mac in a clean separate account. Limits: public practice repository `llmtool-dryrun-game`, Claude as Developer without a command tool, formal review not required; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. Earlier: `test_project_cli.py`, command merged by [pull request 4826](https://github.com/davidcatcat/davidcattoolsproject/pull/4826): plan and confirmed apply through the command change the checks, the kind of data and the allowed providers. `test_project_settings_update_2793.py`, library step merged by [pull request 4814](https://github.com/davidcatcat/davidcattoolsproject/pull/4814): the same three fields one by one, the refusals, and a cut in between. Other settings cannot be changed ([ruling page](a13-1-o7-update-ruling.md)). |
| Project | Removal from the list of projects | **Tested only** | The command is merged by [pull request 4834](https://github.com/davidcatcat/davidcattoolsproject/pull/4834), merge `67a8dd41`; `test_project_cli.py` shows plan and confirmed apply through it: only the project's entry goes, and a project with unfinished Tasks is refused. `test_project_unregister_2793.py` shows the library step, merged by [pull request 4819](https://github.com/davidcatcat/davidcattoolsproject/pull/4819) ([ruling page](a13-1-o7-update-ruling.md)). |
| AI as Developer | Claude | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): Claude as Developer on the same Mac (the Owner's Mac, in a clean separate account), without a command tool, with formal review set to not required. Limits: public practice repository `llmtool-dryrun-game`; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. |
| AI as Developer | OpenCode | **Not verified** | As for Claude; the source of the sign-in settings is settled: the program's own sign-in is used, made by the user on each machine, as the [A13.5 sign-in sources page](a13-5-signin-sources-2793.md) says (pull request 4905, merge `330e8c88`). No run of an outside user is named. |
| AI as Developer | AGY | **Not verified** | As for OpenCode. |
| AI as Developer | Codex | **Not verified** | As for Claude. A loop with Codex alone comes after the first release ([A13.7 readiness](a13-7-readiness-on-main-2793.md), answer 8). |
| AI as Developer | Home LLM (`gw-agent`) | **Not verified** | Not offered to others in version 1 and stays paused ([A13.5 gap page](a13-5-gap-on-main-2793.md), answer 3). |
| AI as Reviewer | Codex | **Not verified** | No run of an outside user and no test is named in the pages. |
| AI as Reviewer | Claude | **Not verified** | Run R1 made no review, so no run shows Claude as Reviewer. As for Codex as Reviewer. |
| AI as Reviewer | AGY | **Not verified** | As for Codex as Reviewer. |
| AI as Reviewer | OpenCode or home LLM | **Not verified** | The [install guide draft](../guides/a13-install-guide-draft.md) names no Reviewer role for them. |
| Number of AIs | One AI only | **Tested only, in part** | `test_single_ai_mode_t6_dispatch.py` ([pull request 4340](https://github.com/davidcatcat/davidcattoolsproject/pull/4340), by the [single-AI mode status](single-ai-mode-3830-status.md)): a Reviewer of the Developer's own AI family is chosen when no other is allowed, and its formal PASS is kept only with the label that says so. `test_single_ai_mode_t3_merge.py` (its pull request is not named in the pages): the merge step accepts the labelled formal PASS. Both use stand-ins for the AI and GitHub, and no registered project. The loop from an Issue to a merge with one AI is not shown, and a security review by the same family is refused. Run R1 had one AI only and no review, so this row stays as it is. |
| Number of AIs | Several AIs | **Not verified** | In use in llmtool's own repository only ([inventory](a13-requirements-inventory-20261212.md), section 3), which does not count. |
| Place of the Developer | Own machine | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): Claude as Developer on the Owner's Mac in a clean separate account, without a command tool, with an installed package. Limits: public practice repository `llmtool-dryrun-game`; no formal review, Claude as Reviewer, GitHub check, private repository, remote host or other AI as Developer. |
| Place of the Developer | Remote host | **Not verified** | In use by this project for Claude and OpenCode ([inventory](a13-requirements-inventory-20261212.md), section 1.1), which does not count. A project Task on a remote host was refused when the [A13.3 gap page](a13-3-gap-on-main-2793.md) was read. |
| Place of the tests | Own machine | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): local checks on macOS 15.8 on Intel (x86_64) on the Owner's Mac in a clean separate account; the second Task stopped with `PROJECT_CHECK_FAILED` before the push, and after the change to the real check went to a pull request and a merge by llmtool. Limits: public practice repository `llmtool-dryrun-game`; no GitHub check, private repository, remote host, formal review or other AI as Developer. `test_project_check_run_2793.py`: a check command runs as a real program on the machine, in a fresh copy that is removed afterwards. `test_project_checks_publish_2793.py`: a project's local checks run on the recorded commit before the push, and a failed or unfinished one stops it. `test_project_merge_decision_2793.py`: without a passed record there is no merge. The copy's content, the outcome of the check command, the push and GitHub are stand-ins where the module needs them. The pages do not name the pull requests. The Owner's earlier test runs used local checks too; they do not count. |
| Place of the tests | Remote host | **Tested only** | `test_remote_check_runner_2793.py`: `remote_check_runner.py` `run_remote_check` runs one declared check at one exact commit with exit code, stream digests, timeout, and cleanup; no network and no real SSH are used, and the injected transport runs the host programs (`remote_run_dir.py`) as local processes on a temporary repository (or scripted responses). `test_project_remote_checks_2793.py`: `project_remote_checks.py` `run_project_remote_checks` runs declared `remote` checks in declaration order, stores outcomes in a separate remote check record, reuses final decisions, and retries after refusals; the setting reader (`read_remote_check_setting`) and remote runner (`run_remote_check`) are stand-ins, and no SSH process is started. `test_project_remote_checks_open_2793.py` (pull request 4971, merge `39268bca`): `task_advance.py` `advance` runs declared `remote` checks in the merge step (not at publish and not under `--plan`), reads both local and remote records in `project_merge_decision.py` `decide_project_task_merge`, and stops on failure, timeout, or refusal; the setting reader and SSH runner are stand-ins for the user's host, and GitHub and review dispatch are simulated against the fixture repository. Setup can also write the `remote-checks.json` setting from the `remote_checks` section of the input file (`user_config_places_plan.py` `plan_extra_files`, pull request 5001, merge `eef3678b`, shown by `test_user_config_remote_checks_2793.py` and by no real run). |
| Place of the tests | GitHub | **Tested only, in part** | `test_project_merge_decision_2793.py`, reading merged by [pull request 4824](https://github.com/davidcatcat/davidcattoolsproject/pull/4824) ([A13.2 gap page](a13-2-gap-on-main-2793.md)): at the merge decision a passed GitHub check of the exact head allows the merge, and a failed, running, missing or unreadable one refuses it. `test_github_check_flow_3560.py`: how the answers of GitHub are judged. GitHub's answers are stand-ins, and the project has a local check as well; `test_project_checks_publish_2793.py` shows that a project with GitHub checks only is refused before the push. No run is recorded. |
| Projects | Two projects at once | **Tested only** | `test_two_projects_one_store_2793.py`: two projects in turn in one Task store, each to its own merge, with stand-ins for Git, GitHub and the check command; [pull request 4812](https://github.com/davidcatcat/davidcattoolsproject/pull/4812), merge `f4651af5`; the check of the GitHub sign-in is not part of it ([A13.3 gap page](a13-3-gap-on-main-2793.md)). |
| Projects | A project without checks | **Supported** | Run R1, 2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985): registered a project without checks; its first Task's pull request was not merged by llmtool (`NOT_TESTED_AUTO_MERGE_FORBIDDEN`) and llmtool then found the merge by hand. Limits: public practice repository `llmtool-dryrun-game`, manual GitHub merge needed for that Task; no GitHub check, private repository, remote host, formal review or other AI as Developer. [Pull request 4849](https://github.com/davidcatcat/davidcattoolsproject/pull/4849), merge `1136af74`, with stand-ins for Git and GitHub. `test_project_checks_publish_2793.py`: an empty `checks` list publishes the pull request without running a check or writing a check record, while keeping the trust and head checks. `test_project_merge_decision_2793.py`: the merge gate refuses automatic merge with `NOT_TESTED_AUTO_MERGE_FORBIDDEN` (requiring formal review first when the machine requires it). `test_project_merge_advance_2793.py`: `task_advance` asks for formal review first when required, and after PASS (or with review off) refuses with `NOT_TESTED_AUTO_MERGE_FORBIDDEN` and the message that the project has no checks so llmtool does not merge and the user can merge it on GitHub. |
| Target platform | Android | **Not verified** | No build was run; listed so by the [Roadmap](../../tools/llmtool/ROADMAP.md). |
| Target platform | iOS | **Not verified** | As for Android. |

## Rows that the three runs will fill

The split is the one of the
[inventory](a13-requirements-inventory-20261212.md), section 4. A run fills a
row only for the system and the AI services it really uses. R1 is recorded
(2026-12-23); R2 and R3 are not. Registration and tests on the own machine are
recorded by R1, while one AI only, tests on GitHub and two projects at once
are tested only, some in part, until their run is recorded.

- **R1**: recorded (2026-12-23, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985))
  for install on a clean machine; registration; Claude as Developer; the
  Developer on the own machine; and tests on the own machine, with the limits
  in the [A13.7 readiness](a13-7-readiness-on-main-2793.md). Still open from
  R1's list: Claude as Reviewer (R1 made no review), and one AI only, which
  stays tested only, in part because R1 had one AI and no review.
- **R2**: several AIs, with the services used as Developer and as Reviewer;
  the Developer on a remote host; tests on GitHub; two projects at once.
- **R3**: tests on a remote host; update, also an interrupted one; going back
  to an earlier version; uninstall with npm.
- **By the machine chosen for each run**: the row of its system. R1 used macOS
  on Intel; the pages do not say yet which systems R2 and R3 use.
- **By none of the three as laid out**: Windows, Android and iOS; the home LLM;
  Codex as Developer; install from the public npm registry, which waits for the
  release; and the removal of a project, which is tested only. They stay as
  they are until another run or test is recorded.
