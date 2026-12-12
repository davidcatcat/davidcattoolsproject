# A13: requirements inventory and roadmap alignment (2026-12-12)

Status: inventory and alignment record, no code. Read at main `66d12087`
(2026-12-12). Author: the Advisor, on the Owner's instruction of 2026-12-12
(chat): take stock of the requirements, architecture decisions and merged work
since A13 was created on 2026-11-26, then revise A13.0 to A13.7 in place.

This note is the evidence behind the 2026-12-12 revision of the
[Roadmap](../../tools/llmtool/ROADMAP.md). It is not a dispatch grant, not a
refactoring grant and not a release authorization. No line anchors are used;
names of modules and constants were searched on the pinned main.

Classes used below, never mixed:

- **IMPLEMENTED**: merged on main and used, or covered by merged tests.
- **IN DEVELOPMENT**: part merged, part open.
- **DESIGNED ONLY**: a note or Issue text exists, no code.
- **WAITING DECISION**: cannot proceed without an Owner decision.

"Product" means needed by an open-source user. "Owner setup" means a value or
file of this Owner's own environment that must not ship as a product default.

## 1. Inventory by requirement

### 1.1 AI provider, roles and where a run happens

| Issue | Owner requirement (latest decision) | State on main | In A13 before this revision | Product or Owner setup |
| --- | --- | --- | --- | --- |
| #3830 single-AI mode | 2026-12-08: A first (the mode), B later (one Reviewer setting source); 2026-12-11: go on at the larger size | IN DEVELOPMENT. Design note `single-ai-mode-3830.md`; T1 merged (the value, its reader, the label reader); T2 in an open PR; T3 to T6 not started. B: not designed. Codex Developer for open-source users (Owner 2026-12-08): not designed | Not mentioned. A13 text required an independent review that no preset may disable, with no path for a user who has one AI family | Product. The mode value is read from the repository file `policy.json`, which an installed user cannot edit without touching the install tree: gap |
| #3718 Claude Developer on a host | 2026-12-07: "this counts as the A13 part where llmtool connects AIs on other machines"; account and model must be changeable on the host; 2026-12-11: places per host raised by setting | IMPLEMENTED and in use: host entries, places, several hosts, full-host answer, dead-link detection, a start that found no place is not counted | Not mentioned. A13.5 named remote only for tests | Product mechanism; the host entries live in a per-user file. Owner setup: the two hosts themselves |
| #3987 OpenCode Developer on a host | 2026-12-11: several Tasks at once on a host; when the host is full or unreachable run on the own machine, as a setting | IMPLEMENTED: same mechanism, per-user file | Not mentioned | Product mechanism |
| #4028 other AIs on a host | 2026-12-11: connect the other CLIs the same way | IN DEVELOPMENT: several hosts for OpenCode merged; AGY sandbox merged, route not wired. Reviewer and Debug on a host: DESIGNED ONLY (`remote-reviewer-4028.md`, with Owner questions not yet asked) | Not mentioned | Product, optional. Not a first-release blocker |
| #289 roles, routes, dispatch | 2026-12-08: "do not bind which AI and model in code; the code must be general"; Reviewer order and choice are settings; load hold | IMPLEMENTED: dispatch switches, Reviewer order from policy, user's Reviewer choice file, load hold. Still fixed in code: the three Reviewer keys and their families | A13.5 lists "roles, available routes" without these mechanisms | Mixed. `worker-dispatch.json` and `policy.json` in the repository carry this Owner's switches: they need neutral, all-paused product defaults |
| #3643 Developer limits alike | 2026-12-06: remove the special limit | IMPLEMENTED | No conflict | Product |
| #3932 quota and resource monitor GUI | 2026-12-09 specification through the Coordinator; says of itself it is no dispatch order | Nothing designed or built; its Phase 0 needs the Owner | Not in A13 | Optional product surface, outside the A13 exit |

Facts that matter for A13:

- Developer execution place and test back end are two settings read from
  different per-user files. A13 text treated "remote" as a test notion only.
- A full or unreachable host is answered by an explicit setting (run on the
  own machine), never by an inferred fallback. This matches the A13 rule of no
  silent fallback and is kept.
- The Task record does not yet say where a run happened (#3963, in review).
  Token, quota and resource use per run are recorded for some routes only;
  there is no single record a user can read. Gap, small.
- Two cases of a link cut while the run was alive are logged on #3718; the
  work of such a run is lost. Not yet a design item: three cases first.

### 1.2 Test environment

| Issue | Owner requirement | State on main | In A13 before | Product or Owner setup |
| --- | --- | --- | --- | --- |
| #3560 Local, remote, GitHub back ends | 2026-12-05: the user's own machine is an option, switchable to GitHub or in parallel; "the user may have no EC2"; part of A13 planning, PM sets priority | Mixed. Self-development back-end choice (local, remote host, GitHub-hosted): IMPLEMENTED, per-user file. External-project GitHub checks: IN DEVELOPMENT (pure modules merged, not called by the merge gate). Parallel back ends and later steps: DESIGNED ONLY | A13 has the three modes and the check combination rule; the text predates the merged back-end choice | Product. Owner setup still in code: the default back end is the remote host; the hosted workflow path; merge check names in the default CI profile |
| #3561 roadmap PR for #3560 | none of its own | Open since 2026-12-05, unmerged, six changes asked | Superseded by this revision | n/a |
| #3920 several remote test hosts | 2026-12-09: the new host joins; hosts are named by number | IMPLEMENTED: host list in a per-user file | Not mentioned | Product mechanism. Owner setup in code: the host-name pattern and the default host name |

Today a user can run the pre-review test step locally, with no remote host.
A whole delivery without GitHub Actions is not yet possible: the merge checks
come from the default CI profile, and the per-project check flow is not wired
into the merge gate. This is the main open piece of A13.2.

### 1.3 TreeGuard and worktree lifecycle

| Issue | Owner requirement | State on main | In A13 before | Product or Owner setup |
| --- | --- | --- | --- | --- |
| #2787 TreeGuard, separate tool | 2026-11-26: split the worktree tool out as its own tool; 2026-12-07: any Developer may work on it | Phase 1 IMPLEMENTED in `tools/treeguard`, no dependency on llmtool | "A separate product, not a dependency or special case of A13" | Product, separate |
| #3989 llmtool changes over to TreeGuard | 2026-12-10: build first, then take the old one down | Mixed. Setting and create through TreeGuard: IMPLEMENTED, off unless the user's setting names the operation. Removal through TreeGuard: IN DEVELOPMENT. Taking the old code down: DESIGNED ONLY | Not mentioned. Seventeen A13 notes build on the old lifecycle script | Product. The TreeGuard location is fixed to a path inside this repository: gap for an installed package |
| #3364 Task end and cleanup | 2026-12-10: remove a worktree when its Task ends; no schedule, no threshold | IMPLEMENTED (revised design), plus a second look for Tasks that ended earlier | Not mentioned | Product |
| #4026 old Tasks | 2026-12-11 (chat) | IMPLEMENTED: a command ends dead runs, with a plan first | Not in A13 | Product, maintenance |

The earlier A13 sentence and #3989 do not both hold. TreeGuard stays its own
tool and its project is no A13 exit condition; but llmtool's worktree work now
goes through it, so A13 must not extend the old lifecycle code.

### 1.4 Setup, release and principles

| Issue | Owner requirement | State on main | In A13 before | Product or Owner setup |
| --- | --- | --- | --- | --- |
| #3094 setup wizard, doctor, agent setup | 2026-11-30: a wizard that builds the user's environment and settings; v1 installs nothing and the user brings Python | IN DEVELOPMENT. `doctor`, `user-config` plan and apply, `project register` plan and apply: IMPLEMENTED. The wizard is a library with no command. Provider and route onboarding, the `setup` command and clean-machine acceptance: not started | In A13.4; the text predates the mode, hosts and back ends | Product |
| #3182 one-way public release | 2026-12-01: this repository stays the only development source; a separate repository is for publication | IN DEVELOPMENT for the build (tree from one exact commit, canonical manifest). Release itself: DESIGNED ONLY and WAITING DECISION (repository name, visibility, licence, npm name, publishing rights, GO) | In A13.6 | Product |
| #2680 convergence | 2026-12-03: one code standard so that new features do not diverge again | P1 IMPLEMENTED (one classifier, guard test). The split of the large CLI module is on demand only | Not mentioned | Product quality rule |
| #3662 cause before counts | 2026-12-06: limits are robot-flow design; an AI finds the cause and solves it within the rules | IN DEVELOPMENT: several counted stops replaced by a cause; timeout cause and Reviewer fallback open | Not mentioned | Product behaviour |
| #3953 efficiency first | 2026-12-10: delivery first, graded defects, proportionate tests, lean acceptance; gates stay | IMPLEMENTED as rule text | Not mentioned; A13 exit rows ask for wide matrices | Principle for A13 acceptance |

What the wizard and doctor cover today, against what a current product
setup needs:

| Setting | Covered today |
| --- | --- |
| Single-AI or several AIs | No |
| Provider, model, role | Part: one provider profile; routes file; CLI presence. No role step |
| Developer runs on the own machine or on a host | No (doctor reports one remote line) |
| Several hosts and places | No |
| Test back end | No (registration carries check fields only) |
| GitHub identity | Part: sign-in check and a registration field; no permission probe |
| Project registration | Yes, as its own command |
| User data directories | Part |

### 1.5 Owner decisions outside the given list

Found by search of relayed records since 2026-11-26. Those that change
product behaviour:

- #3657 (2026-12-06): no fixed number of tries when the test host is busy;
  the next in line is called when the host is free. Merged.
- #1019 (2026-11-29): llmtool reminds the PM of idle routes. Merged.
- #1019 (2026-11-26, 2026-11-30) and #3572: Reviewer order and the map from
  author route to Reviewer are settings, not code.
- #1019 (2026-11-28): a third Reviewer route through another CLI.
- #3347 (2026-12-07): no default time limit on snapshot reads.
- #683 (2026-11-27): the TUI moves to maintenance; no new TUI requirements.
- #3447, #3286, #2367: monitor and board behaviour (GUI line).
- #2793 (2026-11-30): A12 work package #1144 is part of A13 delivery.

The rest are this Owner's working process (review spread, convergence round
and its lifting, sweep and reporting) and do not change the product.

## 2. Where the A13 text and the current system differ

| # | A13 text before this revision | Current system or decision | Handling in the revision |
| --- | --- | --- | --- |
| D1 | Independent formal review can never be disabled by a preset; cross-family is assumed in eleven places of the notes | #3830: a user with one AI family reviews in the same family, marked as such; the self-development project keeps cross-family review | A13.5 takes single-AI mode as a product mode. The floor becomes: a formal review in a separate read-only context is always required; whether it must be another family is the project's mode. The Owner project's policy is unchanged |
| D2 | "Remote" exists only for tests | Developer runs on hosts with places, several hosts, full-host setting | A13.5 separates the execution place from the test back end and takes the merged mechanism as it is. No second system |
| D3 | TreeGuard is no dependency of A13 | #3989: llmtool is changing over to it | TreeGuard stays a separate tool and no exit condition. A13.1 and A13.3 add nothing to the old lifecycle script; the release packs whichever implementation is the default at release time |
| D4 | A13.4 wizard text lists setup, registration and doctor | Mode, hosts, places and back ends exist as per-user files written by hand | A13.4 names them as wizard inputs; no new mechanism, the existing plan-and-apply writes them |
| D5 | Exit rows ask for five external scenarios including Android and iOS builds, a platform matrix and a second stack | Owner 2026-12-10 and 2026-12-12: fewest real runs that prove the function; nothing unverified is claimed | A13.7 is rebuilt as four real runs covering the nine situations of section 4. Android and iOS move to the capability matrix as not verified |
| D6 | A13.0 asks to revalidate "the historical 43 binding points" | That list exists nowhere; the inventory was rebuilt by item in four documents (three merged, the fourth in review) | A13.0 names the item-level inventory as its evidence |
| D7 | The mode value, the dispatch switches and the Reviewer keys sit in repository files or code | An installed user cannot edit the install tree | A13.5 lists them as bindings to move to per-user or per-project settings with neutral defaults |
| D8 | Test defaults name the Owner's remote host | #3560: the user's own machine is the default for new users | A13.2 and A13.5: the product default is local; host names and the default host are settings |
| D9 | No word on cause-first stops, graded findings, proportionate tests | #3662, #3953 | Added to the boundaries as the working principles of A13 packages |
| D10 | GUI not addressed beyond "no speculative GUI" | Monitor, board and quota GUI work exists on its own line | Stated: optional, outside the A13 exit |

No merged A13 work is invalidated by these differences. The project
registration, check gates, launcher and profile modules stand as they are.

## 3. Can a user with one AI family close the loop?

**Claude only.** Not yet. Needed:

1. #3830 T2 to T6 (verdict acceptance, security Reviewer, arbiter, repair
   tables, dispatch). In development.
2. The mode read from a per-user or per-project setting (D7).
3. An Owner decision on the security review of rule and sign-in related files
   in single-AI mode (design note question 2). Until then such a change stops
   at the security gate for a one-family user.
4. Neutral dispatch defaults and the wizard step (D4, D7).

**Codex only.** Not designed. The Codex Developer route is retired in this
project by Owner decision, and the single-AI note leaves a Codex Developer
for open-source users out. The Owner said on 2026-12-08 that a Codex
Developer should be able to write code "in the open-source way". Whether a
Codex-only loop is part of the first release is an Owner scope decision; if
yes it needs its own design note before any package.

**Several AIs.** Works today in the self-development project. For an
installed user it depends on D7 and on A13.2's per-project checks.

## 4. Final acceptance: situations and the fewest real runs

| Situation | Run |
| --- | --- |
| Claude only | R1 |
| Own machine only, no remote host, no GitHub Actions | R1 |
| Local test back end | R1 |
| npm install on a clean machine | R1 |
| Several AIs | R2 |
| Developer on a remote host; several hosts and places; full-host setting | R2 |
| GitHub test back end | R2 |
| Second project, isolation, same Issue numbers | R2 (with R1's project) |
| Remote test back end | R3 |
| npm update, rollback, uninstall | R3 |
| Codex only | R4, only if the Owner puts it in the first release |

Each run is one real Issue to merged PR in an authorized repository with the
installed artifact, a different user home and GitHub identity. Negative gate
cases (failed, stale or missing evidence, wrong project, missing review) are
taken once, in the run where they arise naturally, not in every run.
Anything not run is listed as not verified in the capability matrix.

## 5. Necessary work not yet done, with dependencies

In dependency order. Sizes are not estimated here.

1. **A13.2 check flow wired into the merge gate** (#3560 S3-4). Without it no
   external project can merge on its own checks. Depends on nothing open.
2. **Bindings to settings** (D7, D8): mode value, dispatch defaults, default
   back end, host names, hosted workflow path, default check names, the three
   Reviewer keys (the last one is #3830 option B). The item-level inventory is
   the list.
3. **#3830 T2 to T6.** T2 in review; T3 waits for the security decision only
   for its rule-file case.
4. **Task records carry the project** (A13.3): one pure rule merged, no caller.
5. **TreeGuard location for an installed package** and the removal step
   (#3989 stage C). The old code is taken down only after that.
6. **Wizard command and its new inputs** (#3094 R-1, S-1) after 2 and 3.
7. **Release build** (#3182 R2 to R5): neutral templates, owner literals out
   of the exported tree, licence inventory, preflight. After 2.
8. **Acceptance runs** R1 to R3 (R4 by decision).

Optional, not blocking a first release: Reviewer and Debug on a host (#4028),
AGY on a host, parallel test back ends (#3560 S4), the quota GUI (#3932),
result recovery after a cut link.

## 6. For the Owner

1. **Security review in single-AI mode.** May a one-family user's rule-file
   and sign-in related changes be security-reviewed in the same family? Kept
   cross-family until answered.
2. **Codex-only in the first release?** If yes: a product Codex Developer
   route is designed; this project's own rule (Codex writes no code here)
   stays as it is.
3. **Android and iOS.** The revision moves them from exit conditions to "not
   verified". Say if they must stay exit conditions.
4. **Release decisions of #3182**: names, visibility, licence, publishing
   rights, GO. Not needed before the release build is ready.

## 7. For the PM

No Task is to be re-dispatched because of this revision, and A11c is not
touched. Suggested order when routes are free, priority being the PM's:
item 1 of section 5, then 2 in small packages from the item-level inventory,
#3830 as it runs, then 4 and 5. New A13 packages do not write
`scripts/d6_worktree_lifecycle.py` except for #3989's own steps. PR #3561 is
superseded by this revision and can be closed by the PM.
