# A13 Binding Inventory — Part 4 (OSR-22 to OSR-27 and post-OSR items)

Status: documentation only. No code, CI, runtime or release changes. This part
does not close A13.0.

Read at main `340ac5ac9b252f06227769d575ab59a810ee6333` (the Task source
SHA). Every row below was read from the files at that commit, or is marked
where the needed file was not read. No line numbers are used; locations name
file and function, constant or TOML table.

## Totals and state terms

The historical totals **43** binding points (9 trust anchors + 3 deny-list
points) and **40** recheck rows (18 resolved, 8 partial, 13 still hard-coded,
1 gone) are recorded in
[a13-inventory-count-reconciliation.md](./a13-inventory-count-reconciliation.md).
They cannot be recovered as item lists from the read files and are **not
reproduced** here. The 30 rows below are this part's own rows, read for
OSR-22 to OSR-27 and the post-OSR items. They are not added to, subtracted
from, or used to derive either historical total, and no aggregate is treated
as an item list.

State terms follow the reconciliation note's recheck vocabulary, with one
added term for rows the read files cannot decide:

| State | Meaning in this part |
|---|---|
| resolved | The read code and the cited note close the binding. |
| partial | The binding is present and read, but an owning phase or evidence item remains open. |
| still hard-coded | A fixed value, path, name or platform assumption is bound to this repository, its Owner, this Mac or its CI. |
| gone | The OSR note names a binding that the read code no longer contains; a replacement is named when the code shows one. |
| unverified | The read files cannot decide the row because a named file is not in the read list or was not read. |

**This part has 30 rows: resolved 0, partial 13, still hard-coded 10,
unverified 6, gone 1.** The gone row is the hard-coded legacy remote module
selection that OSR-27 names: it is not in the read module and is replaced by
the `TestProfile`-based `expected_remote_modules`, whose replacement row is
recorded. The two CI rows whose workflow file was not read are `unverified`,
not `gone`. The 43/40 totals are not reconciled to these 30 rows.

## Read limits

- `review_dispatch.py` and `llmtool_monitor.py` are too large for this
  part's reads and were not read. OSR-22's rows name them as not read.
- No workflow file was read. OSR-25's CI rows therefore come from
  `pyproject.toml` and the notes only, and the Darwin-only CI row in OSR-27
  is marked `unverified`.
- `test_profile.py` and `task_store.py` are imported by the read code but
  were not in the read list; rows that depend on their live values say so.
- `a13-dry-run-acceptance-crosswalk.md` and the cited #2793 comments were not
  in the read list, so the two trial-run findings are keyed only by their
  order in the read notes.
- The code files read for these rows are `role_config.py`, `high_debug.py`,
  `opencode_worker.py`, `project_context.py`, `review_authority.py`,
  `remote_test.py`, `remote_test_part1.py`, `executor_test_evidence.py`,
  `task_completion.py`, `test_selection.py`, `diagnostics_store.py`,
  `task_submission_cli.py`, `scripts/d6_worktree_lifecycle.py` and
  `pyproject.toml`.

Rows R-25-2 and R-27-7 are note-only CI records: no workflow file was read,
so they name the missing file and assert nothing about code. Rows R-DR-1 and
R-DR-2 likewise name the missing dry-run note. Every other row carries a
file and a function, constant or TOML table from the read code.

## OSR-22 — Personal default routes and task-manifest discovery

Source: [a13-osr-personal-defaults-crosswalk.md](./a13-osr-personal-defaults-crosswalk.md)
(OSR-22-a, OSR-22-b, OSR-22-x, OSR-22-y). The item's disposition is a
verified subset with first-run portability open; this part keeps that state.

| Row | source_id | Location (file · function/constant) | Binds to | Consumer | State | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| R-22-1 | OSR-22-a | `role_config.py` · `resolve_role` (`ROUTE_ROLES`, `LEGACY_ROLE_ALIASES`, `_load_user`, `_env_values`) | Developer role ids to `developer-routes.json` routes; user role/account configuration; configured provider config directories; CLI/env one-shot precedence | `high_debug.py` · `_resolve_debug_role`; `review_dispatch.py` · `_resolve_reviewer_role` (not read) | partial | A13.5; A13.7 | UNKNOWN — historical duplicate identity not verified |
| R-22-2 | OSR-22-a | `high_debug.py` · `_resolve_debug_role` | The High Debug route to `role_config.resolve_role` and the shared registry model check | High Debug launch path | partial | A13.5 | UNKNOWN |
| R-22-3 | OSR-22-a | `review_dispatch.py` · `_resolve_reviewer_role` — **file not read** (module too large for this part) | The Reviewer route to `role_config.resolve_role`, as the personal-defaults note states | Review dispatch | unverified — `review_dispatch.py` not read | A13.5 | UNKNOWN |
| R-22-4 | OSR-22-b | `llmtool_monitor.py` · `scan_tasks`, `TASK_GLOB` — **file not read** (script too large for this part) | Task-manifest discovery to a required regular manifest and the macOS temporary-directory default pattern | Monitor `scan_tasks` | unverified — `llmtool_monitor.py` not read | A13.7 | UNKNOWN |

OSR-22-x (provider account setup and clean-machine runtime evidence) and
OSR-22-y (discovery portability and clean-install evidence) are the open
parts carried by the note; they add no separate code binding in the read
files. No row claims the launchers work on a clean machine.

## OSR-23 — Apple Silicon runtime siginfo path

Source: [a13-osr-platform-crosswalk.md](./a13-osr-platform-crosswalk.md).
The note says a configured ARM runner does not prove that the path ran.

| Row | source_id | Location (file · function/constant) | Binds to | Consumer | State | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| R-23-1 | OSR-23 | `opencode_worker.py` · `_libc_waitid_binding` (`_SigInfo`, `_WAITID_FALLBACK`); consumed by `_observe_exit_without_reap` | The Darwin/Apple `waitid(2)` signature and the empirically pinned `siginfo_t` prefix (104-byte structure; `si_signo`, `si_errno`, `si_code`, `si_pid`, `si_uid`, `si_status` at the documented offsets) | OpenCode worker child-exit observation and cleanup evidence | partial — code path present; no ARM run is proven | A13.4; A13.7 | Unknown (preserved) |

No `diagnostics_store.py` platform gate is asserted as part of OSR-23: the
note's OSR-23 row names the siginfo path, and `diagnostics_store.py` ·
`persistence_supported` is a separate persistence-platform check, not that
path.

## OSR-24 — Registration and packaging metadata

Source: [a13-osr-registration-packaging-crosswalk.md](./a13-osr-registration-packaging-crosswalk.md).
The note records source- and metadata-level observations only; no installed
artifact or wheel run is claimed.

| Row | source_id | Location (file · function/constant) | Binds to | Consumer | State | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| R-24-1 | OSR-24 | `pyproject.toml` · `[project]` | Distribution identity and metadata (`name = "llmtool"`, `version = "0.1.0"`, description); no `readme`, `license`, `urls` or `authors` fields at this snapshot | Installer and release-metadata consumers | partial — absence recorded; A13.4 owns metadata | A13.4 | Unverified — no duplicate identity; OSR-08 is cross-referenced, not duplicated |
| R-24-2 | OSR-24 | `pyproject.toml` · `[build-system]` | Build backend and build requirement (`setuptools>=68`, `setuptools.build_meta`) | Installer/build consumers | still hard-coded | A13.4 | Unverified |
| R-24-3 | OSR-24 | `pyproject.toml` · `[project.scripts]` | Installed console script `llmtool = "llmtool.entrypoint:main"` | Installed CLI entry point | still hard-coded | A13.4 | Unverified |
| R-24-4 | OSR-24 | `pyproject.toml` · `[tool.setuptools.data-files]` | Installed data file `worker-dispatch.json` under the `llmtool` data destination | Worker-dispatch policy loading (OSR-01) | still hard-coded | A13.4 | Not a duplicate; cross-reference OSR-08 |

The note's update/removal evidence, artifact inspection and installed-layout
verification remain A13.4 work. No wheel or installation is claimed.

## OSR-25 — Platform and CI scheduling

Source: [a13-osr-platform-crosswalk.md](./a13-osr-platform-crosswalk.md).
Only the packaging file and the note were read; no workflow file was read.

| Row | source_id | Location (file · function/constant) | Binds to | Consumer | State | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| R-25-1 | OSR-25 | `pyproject.toml` · `[project] requires-python` | Declared interpreter floor `>=3.9` | Installer and CI consumers | partial — floor verified at the file; the note's CI selectors are not verified here | A13.4; A13.7 | Unknown (preserved) |
| R-25-2 | OSR-25 | CI workflow selector — **no workflow file read**; the platform note names no file | CI scheduling facts from the note: normal Linux CI selects 3.14, optional Linux 3.9 is configured, Mac CI selects 3.13 | Linux and Mac CI | unverified — workflow file not in the read list, so the selectors are note facts only | A13.4; A13.7 | Unknown (preserved) |

No CI run, platform support claim or clean-install result is made. The note's
"no runs are claimed" limit is preserved.

## OSR-26 — Project registration and the single repository binding

Sources: [a13-osr-crosswalk.md](./a13-osr-crosswalk.md) (OSR-26 row) and
[a13-osr-trust-roots-crosswalk.md](./a13-osr-trust-roots-crosswalk.md)
(OSR-04 context). OSR-26 remains partial: D6 create and review registration
impose the common-dir basename restriction, and the remaining guarded layout
limit stays open.

| Row | source_id | Location (file · function/constant) | Binds to | Consumer | State | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| R-26-1 | OSR-26 | `project_context.py` · `ProjectContext.from_trust` (`_validate_slug`, `_validate_origins`) | Project identity to one GitHub slug and exactly the GitHub SSH/HTTPS origins derived from that slug | Project registration and origin-gated review | partial | A13.1 | Unverified — no historical matching-row linkage |
| R-26-2 | OSR-26 | `project_context.py` · `_validate_roots` | The three configured roots (`canonical_root`, `workspace_root`, `tasks_root`); the tasks root is a strict child of the workspace root and the canonical root is kept apart | Project registration and project context | partial | A13.1 | Unverified |
| R-26-3 | OSR-26 | `d6_worktree_lifecycle.py` · `_load_trust` (`_read_trust_bytes`, `_recheck_trust_after_lock`) | D6 trust to the user's private `trust.json`, exactly one repository slug, its allowed origins, the three roots and the CI-trust fields | D6 create, resume and result recording | partial | A13.1 | Unverified |
| R-26-4 | OSR-26 | `d6_worktree_lifecycle.py` · `create_worktree` | D6 worktree root to the trusted tasks root, the canonical checkout and the trusted origin; the common directory name must be `.git` | D6 creation | partial | A13.1 | Unverified |
| R-26-5 | OSR-26 | `review_authority.py` · `RegisteredAgent` | A registered review agent to an allowed origin, a `common_dir` ending in `/.git`, and a venv at `<root>/tools/llmtool/.venv` | Review-host registration | still hard-coded | A13.1 | Unverified |

No project-registration acceptance or every-consumer revalidation is claimed.
The ProjectContext deferral recorded in the closing record stays open.

## OSR-27 — Remote execution and the CI/remote boundary

Source: [a13-osr-ci-remote-crosswalk.md](./a13-osr-ci-remote-crosswalk.md).
The note's pinned-base disposition is pending on the hard-coded legacy remote
module selection and the Darwin-only exclusion. This reading finds the
hard-coded selection gone from the read module, replaced by the
`TestProfile`-based `expected_remote_modules` (row R-27-0); the Darwin-only
exclusion remains unverified and the full three-mode implementation remains
A13.2. The note's 2026-11-28 follow-up records a same-head hosted PASS for PR
#2860, not the full implementation.

| Row | source_id | Location (file · function/constant) | Binds to | Consumer | State | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| R-27-0 | OSR-27 | Hard-coded legacy remote module selection — not in the read code; replacement at `executor_test_evidence.py` · `expected_remote_modules` | The historical fixed remote module list named by the note; replaced in the read module by admission from the default `TestProfile` | Remote test evidence | gone — replaced; the historical location is not in the read files | A13.2 | UNKNOWN |
| R-27-1 | OSR-27 | `executor_test_evidence.py` · `expected_remote_modules` (`_unittest_entries`, `_is_remote`) | Remote module admission to the default `TestProfile` unittest entries and the `test_` stem rule; the note's hardcoded legacy selection is not located in the read files | Executor test evidence (read code says not wired) | partial — remote set read from `TestProfile`; historical hardcode not located | A13.2 | Possible overlap with the test-mode item (unverified); not collapsed |
| R-27-2 | OSR-27 | `remote_test_part1.py` · `_HOSTED_WORKFLOW_PATH`, `_HOSTED_JOB_NAME`, `_HOSTED_LABELS`, `_HOSTED_RUNNER_GROUP` | GitHub mode to `.github/workflows/llmtool-remote-test.yml`, job `remote-test`, label `ubuntu-24.04`, runner group `GitHub Actions` | Hosted remote-test dispatcher | still hard-coded | A13.2 | Possible overlap with the test-mode item (unverified) |
| R-27-3 | OSR-27 | `remote_test_part1.py` · `_GH_PATH` | GitHub CLI lookup to `/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin`, a Mac/Homebrew path | Remote-test host-side `gh` lookup | still hard-coded | A13.2 | UNKNOWN |
| R-27-4 | OSR-27 | `remote_test_part1.py` · `_REMOTE_SCRIPT` | Remote mode to the EC2 Linux layout: `/tmp` work/log directories, `sudo -n -u nobody`, a Python venv and `unittest discover` | SSH remote execution | still hard-coded | A13.2 | UNKNOWN |
| R-27-5 | OSR-27 | `remote_test_part1.py` · `_select_host` (`_hosts_config`, `DEFAULT_HOST_NAME`) | Remote host selection to configured host names and the default host name imported from `task_store` (that module was not read) | Remote-test host selection | partial — selector read; default host value not read | A13.2 | UNKNOWN |
| R-27-6 | OSR-27 | `task_completion.py` · `_MAC_CHECK`, `_GITHUB_ACTIONS_APP_ID` | Completion CI to the default profile's Mac check name and GitHub Actions app id `15368` | Completion/CI evidence collector | still hard-coded | A13.1; A13.2 | UNKNOWN |
| R-27-7 | OSR-27 | Darwin-only CI exclusion — **workflow file not read** | The note's Darwin-only exclusion of the Mac check from the Linux-only path | Linux CI and completion evidence | unverified — the workflow file is not in the read list | A13.2 | UNKNOWN |

No remote run, hosted run, portable mode or full three-mode implementation is
claimed for these rows. The possible test-mode overlap is recorded, not
collapsed.

## Items found after the OSR list

The closing record [a13-exit-evidence.md](./a13-exit-evidence.md) places the
trial-run findings and the test-mode handoff outside the 27 OSR identifiers;
the reconciliation note records them as separate counting units. They are
listed here with the same fields, not merged into the OSR rows or into 43/40.

### Trial run of #1230 — two dry-run findings

The read notes name "2 dry-run findings" (#1230) but do not give their
individual names or code locations. The dry-run crosswalk and the cited
#2793 comment 6723140835 are not in the read list. Each row is therefore keyed
by its order in those notes, and no code is asserted about it.

| Row | source_id | Location (file · function/constant) | Binds to | Consumer | State | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| R-DR-1 | Dry-run finding 1 of 2 (#1230) | unknown — `a13-dry-run-acceptance-crosswalk.md` not in the read list; #2793 comment 6723140835 not readable | Trial-run finding, distinct from the 40 recheck rows and the 27 OSR findings | UNKNOWN | unverified — the naming note is not in the read list | A13.0 | UNKNOWN |
| R-DR-2 | Dry-run finding 2 of 2 (#1230) | unknown — `a13-dry-run-acceptance-crosswalk.md` not in the read list; #2793 comment 6723140835 not readable | Second trial-run finding, same distinct counting unit | UNKNOWN | unverified — the naming note is not in the read list | A13.0 | UNKNOWN |

### Test-execution-mode item

The closing record calls this the "Test mode interface handoff" (met at the
interface) and the reconciliation note calls it the test-mode requirement
(#2793 comment 7208490147). Its possible overlap with OSR-27 is recorded in
the CI/remote note and is not counted twice. `test_profile.py` supplies the
runner-kind boundary but was not in the read list.

| Row | source_id | Location (file · function/constant) | Binds to | Consumer | State | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| R-TM-1 | Test-mode requirement | `test_selection.py` · `select_test_plan` (`REQUIRED_GATES`, `IMPACT_TEST_MAP`, `_LLMTOOL_CWD`, `_TEST_ROOT`) | Advisory L0-L3 test tiers to the repository layout `tools/llmtool`, `make syntax`/`make check`, and gates `exact_head_ci`, `security`, `mac_native` | No runner; the module states it is advisory and executes nothing | still hard-coded | A13.2 | OSR-27 (possible overlap, unverified) |
| R-TM-2 | Test-mode requirement | `executor_test_evidence.py` · `expected_remote_modules` | Remote-module admission to the default `TestProfile` (module not read) | Executor test evidence; read code says not wired | partial | A13.2 | OSR-27 (possible overlap, unverified) |
| R-TM-3 | Test-mode requirement | `task_completion.py` · `_test_profile_snapshot`, `_classify_test_path` (`_profile_kind`) | Live test-path classification to one `TestProfile` snapshot and its `kind_for`/`default_profile` boundary in `test_profile.py` (not read) | Completion gate test evidence | partial | A13.2 | OSR-27 (possible overlap, unverified) |
| R-TM-4 | Test-mode requirement | `remote_test_part1.py` · `_HOSTED_WORKFLOW_PATH`, `_HOSTED_LABELS` | GitHub execution mode to one repository workflow path and the `ubuntu-24.04` hosted runner | Hosted remote-test dispatcher | still hard-coded | A13.2 | OSR-27 (possible overlap, unverified) |

The interface handoff is recorded as met in the closing record; these rows do
not claim a runtime validation, a full three-mode implementation or A13.2
completion.

## Links and gates

Relative links in this document point to notes in this same directory; the
code paths are inline code, not links. No anchor is used.

- Exact-head hosted docs check on the commit that carries this file.
- Formal review by `codex-reviewer` before acceptance.

Docs only: no code, tests, CI, runtime or external-repository mutation. Tests
were not run in the D6.
