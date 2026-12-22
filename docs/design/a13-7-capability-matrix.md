# A13.7 capability matrix (#2793)

State of **2026-12-23**, for row A13.7 of the
[Roadmap](../../tools/llmtool/ROADMAP.md). The rows are what an outside user
of llmtool can meet. Each row has one of three words:

- **Supported**: a real run is recorded. The row names it with its date and
  its pull request or issue comment, and holds only for what that run did.
- **Tested only**: automatic tests on main show it, and no real run is
  recorded.
- **Not verified**: neither was found, or it is not part of version 1. Code
  may be on main all the same.

A run in llmtool's own repository or on the Owner's own machines is named as
such. It is not a run of an outside user and alone makes no row supported.

This is not the final matrix. The final one is made from the three real runs
R1, R2 and R3 of A13.7, laid out in section 4 of the
[2026-12-12 inventory](a13-requirements-inventory-20261212.md). None of them
is recorded yet. The evidence here comes only from the status pages, gap pages
and guides linked below; no test and no source file was read for it. What
those pages do not show is written as not verified.

Two records are named more than once:

- **Run 5**: 2026-12-19, a fresh Linux ARM64 machine with Python 3.9, the
  package packed locally from main `4f978ab2`
  ([issue 3094, comment 7869952227](https://github.com/davidcatcat/davidcattoolsproject/issues/3094#issuecomment-7869952227);
  described in the [A13.4 setup status](a13-4-setup-status.md)). It was a
  check made by this project, and no project was registered and no Issue was
  worked on in it. The pages do not say who owns the machine.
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
| System | Linux ARM64 | **Supported** | Run 5, 2026-12-19, issue 3094, comment 7869952227: install, setup and `doctor`, with Python 3.9. Development from an Issue to a merge was not part of it. |
| System | Linux x86_64 | **Not verified** | No run is named in the [A13.7 readiness](a13-7-readiness-on-main-2793.md), section 2, row 11. |
| System | macOS on ARM | **Not verified** | The [A13.4 setup status](a13-4-setup-status.md) says macOS is not verified. |
| System | macOS on Intel | **Not verified** | As for macOS on ARM. |
| System | Windows | **Not verified** | Not part of version 1 ([install guide draft](../guides/a13-install-guide-draft.md)). |
| npm package | Install from a locally packed file, for one user | **Supported** | Run 5, 2026-12-19, issue 3094, comment 7869952227: installed in a per-user folder; `llmtool --help` and `llmtool --version` ran. Linux ARM64 only. |
| npm package | Install from the public npm registry | **Not verified** | No package is published; its name and the release wait for the Owner ([A13.6 gap page](a13-6-gap-on-main-2793.md)). |
| npm package | Update to a newer version | **Not verified** | The [install guide draft](../guides/a13-install-guide-draft.md) has the steps with npm and says none was shown on a clean machine. |
| npm package | Update that was interrupted | **Not verified** | As for the update; what npm leaves behind is unknown. |
| npm package | Going back to an earlier version | **Not verified** | As for the update: npm and `llmtool lifecycle restore`, steps written, not shown. |
| npm package | Report before an uninstall (`llmtool uninstall-report`) | **Supported** | Run 5, 2026-12-19, issue 3094, comment 7869952227: the read-only report ran. Linux ARM64 only. |
| npm package | Uninstall with npm | **Not verified** | No uninstall on a clean machine is recorded ([A13.6 gap page](a13-6-gap-on-main-2793.md)). |
| Setup | Guided form, with questions | **Supported** | Run 5, 2026-12-19, issue 3094, comment 7869952227: applied on a fresh home. Linux ARM64 only, without a project registration. |
| Setup | Form without questions (`--plan`, then `--apply`) | **Supported** | Run 5, 2026-12-19, issue 3094, comment 7869952227: planned and applied on a fresh home, every Worker paused. Linux ARM64 only, without a project registration. Afterwards `doctor` still reports `WORKER_REPOSITORY_CONFIG_INVALID` until the owner trust file exists. |
| Setup | Setup that was interrupted and is run again | **Tested only** | `test_setup_interrupt_recovery_3094.py`, [pull request 4568](https://github.com/davidcatcat/davidcattoolsproject/pull/4568). Run 5 did not run this step. |
| Setup | Setup run again to change settings | **Tested only** | `test_setup_reconfigure_3094.py`, [pull request 4573](https://github.com/davidcatcat/davidcattoolsproject/pull/4573). |
| Project | Registration | **Not verified** | Run 5 did not show it, because the step refused then; the correction is merged by pull request 4651 and its showing is still to be run ([A13.4 setup status](a13-4-setup-status.md)). The pages name no test that shows the registration by itself. |
| Project | Change of a registered project's settings | **Not verified** | The command is merged by pull request 4826 ([ruling page](a13-1-o7-update-ruling.md)); the pages name no run and no test. |
| Project | Removal from the list of projects | **Not verified** | The library step is merged by pull request 4819; its command is not merged as of 2026-12-22 ([ruling page](a13-1-o7-update-ruling.md)). |
| AI as Developer | Claude | **Not verified** | No run of an outside user and no test is named in the pages. |
| AI as Developer | OpenCode | **Not verified** | As for Claude; where its sign-in settings come from is still open ([A13.5 gap page](a13-5-gap-on-main-2793.md)). |
| AI as Developer | AGY | **Not verified** | As for OpenCode. |
| AI as Developer | Codex | **Not verified** | As for Claude. A loop with Codex alone comes after the first release ([A13.7 readiness](a13-7-readiness-on-main-2793.md), answer 8). |
| AI as Developer | Home LLM (`gw-agent`) | **Not verified** | Not offered to others in version 1 and stays paused ([A13.5 gap page](a13-5-gap-on-main-2793.md), answer 3). |
| AI as Reviewer | Codex | **Not verified** | No run of an outside user and no test is named in the pages. |
| AI as Reviewer | Claude | **Not verified** | As for Codex as Reviewer. |
| AI as Reviewer | AGY | **Not verified** | As for Codex as Reviewer. |
| AI as Reviewer | OpenCode or home LLM | **Not verified** | The [install guide draft](../guides/a13-install-guide-draft.md) names no Reviewer role for them. |
| Number of AIs | One AI only | **Not verified** | The setting is on main ([A13.5 gap page](a13-5-gap-on-main-2793.md)); the loop with it is not shown. |
| Number of AIs | Several AIs | **Not verified** | In use in llmtool's own repository only ([inventory](a13-requirements-inventory-20261212.md), section 3), which does not count. |
| Place of the Developer | Own machine | **Not verified** | Nothing beyond the Owner's test runs is recorded, and they do not count. |
| Place of the Developer | Remote host | **Not verified** | In use by this project for Claude and OpenCode ([inventory](a13-requirements-inventory-20261212.md), section 1.1), which does not count. A project Task on a remote host was refused when the [A13.3 gap page](a13-3-gap-on-main-2793.md) was read. |
| Place of the tests | Own machine | **Not verified** | The Owner's test runs used local checks; they do not count, and the pages name no test on main for it. |
| Place of the tests | Remote host | **Not verified** | Remote checks of a project are refused; this piece waits ([A13.2 gap page](a13-2-gap-on-main-2793.md)). |
| Place of the tests | GitHub | **Not verified** | Reading a project's GitHub checks at the merge is merged by pull request 4824 ([A13.2 gap page](a13-2-gap-on-main-2793.md)); no run is recorded. |
| Projects | Two projects at once | **Tested only** | One test module with two projects in one Task store, [pull request 4812](https://github.com/davidcatcat/davidcattoolsproject/pull/4812), merge `f4651af5`; the check of the GitHub sign-in is not part of it ([A13.3 gap page](a13-3-gap-on-main-2793.md)). |
| Projects | A project without checks | **Not verified** | The [A13.2 gap page](a13-2-gap-on-main-2793.md) says llmtool stops it with `NOT_TESTED` before the pull request; the change is ruled but not recorded as merged. |
| Target platform | Android | **Not verified** | No build was run; listed so by the [Roadmap](../../tools/llmtool/ROADMAP.md). |
| Target platform | iOS | **Not verified** | As for Android. |

## Rows that the three runs will fill

The split is the one of the
[inventory](a13-requirements-inventory-20261212.md), section 4. A run fills a
row only for the system and the AI services it really uses.

- **R1**: install on a clean machine; registration; Claude as Developer and as
  Reviewer; one AI only; the Developer on the own machine; tests on the own
  machine.
- **R2**: several AIs, with the services used as Developer and as Reviewer;
  the Developer on a remote host; tests on GitHub; two projects at once.
- **R3**: tests on a remote host; update, also an interrupted one; going back
  to an earlier version; uninstall with npm.
- **By the machine chosen for each run**: the row of its system. The pages do
  not say yet which systems these are.
- **By none of the three as laid out**: Windows, Android and iOS; the home LLM;
  Codex as Developer; change and removal of a project; a project without
  checks; install from the public npm registry, which waits for the release.
  They stay as they are until another run or test is recorded.
