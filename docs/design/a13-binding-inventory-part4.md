# A13 Binding Inventory — Part 4 (OSR-22 to OSR-27 and post-OSR items)

Status: documentation only. No code, CI, runtime or release changes. This part
does not close A13.0.

Read at main `340ac5ac9b252f06227769d575ab59a810ee6333`, the commit this
part's code rows were read at. Every row below was read from the files at that
commit, or is marked where the needed file was not read or was not present. The
cited notes carry their own pin, `a402c1483974ee21b055f3d6d56baac8f0487e6e`,
the reference main named in the reconciliation note; facts taken only from those
notes, such as the 43/40 totals and R-25-2, are note facts, while every row that
cites code was read at `340ac5ac`. No line numbers are used; locations name file
and function, constant or TOML table.

The rows are the bindings found in the read files during this work and its
reviews; this part does not claim that no other binding exists, and a binding
found later is added through a follow-up Issue.

## Totals and state terms

The historical totals **43** binding points (9 trust anchors + 3 deny-list
points) and **40** recheck rows (18 resolved, 8 partial, 13 still hard-coded,
1 gone) are recorded in
[a13-inventory-count-reconciliation.md](./a13-inventory-count-reconciliation.md).
They cannot be recovered as item lists from the read files and are **not
reproduced** here. The reconciliation note says the aggregate sources use
different counting units (inventory entries, findings, recheck rows,
requirements) and provide no row-level mapping; the read files contain no item
list for either total. The **82** rows below are this part's own rows, read for
OSR-22 to OSR-27 and the post-OSR items. They are not added to, subtracted
from, or used to derive either historical total, and no aggregate is treated as
an item list.

Every table uses the reconciliation note's six fields: `source_id`,
`evidence_at_pinned_sha`, `consumer`, `disposition`, `target_milestone` and
`duplicate_of`. State terms follow that note's recheck vocabulary, with one
added term for rows the read files cannot decide:

| State | Meaning in this part's `disposition` |
|---|---|
| resolved | The read code and the cited note close the binding. |
| partial | The binding is present and read, but an owning phase or evidence item remains open. |
| still hard-coded | A fixed value, path, name or platform assumption is bound to this repository, its Owner, this Mac or its CI. |
| gone | The OSR note names a binding that the read code no longer contains; a replacement is named when the code shows one. |
| unverified | The read files cannot decide the row because a named file is not in the read list or was not read. |

**This part has 82 rows: resolved 0, partial 17, still hard-coded 57,
unverified 7, gone 1.** The gone row is the hard-coded legacy remote module
selection that OSR-27 names: it is not in the read module and is replaced by
the `TestProfile`-based selector in `remote_test_part3.py` ·
`_task_path_modules` with `remote_test_part5.py` · `_remote_test_profile` and
`remote_required_modules`, whose rows are recorded. The separate
`executor_test_evidence.py` · `expected_remote_modules` helper says of itself
that it is not wired in and is not the replacement (R-27-1). The CI workflow
selector row whose workflow file was not read is `unverified`, not `gone`.
The 43/40 totals are not reconciled to these 82 rows.

## Read limits

- `review_dispatch.py` and `llmtool_monitor.py` are not in the read list and
  were not read. OSR-22's rows name them as not read.
- No workflow file was read. OSR-25's CI rows therefore come from
  `pyproject.toml` and the notes only. The Darwin-only exclusion in OSR-27 is
  read from `remote_test_part5.py`; no assertion is made about the workflow
  that schedules it.
- `ci_profile.py`, `test_profile.py`, `github_identity.py` and
  `task_advance.py` are imported or called by the read code but were not read
  in this pass; rows that depend on their live values say so.
- `remote_test_part2.py` was read at its head only (its imports and the start
  of `_validate_remote_receipt`); `remote_test_part4.py` was read. `part4`
  loads `remote_test_part5.py` and `remote_test_local.py`; those loadings have
  their own rows.
- `a13-dry-run-acceptance-crosswalk.md` and the cited #2793 comment
  6723140835 were not in the read list, so the two trial-run findings are
  keyed only by their order in the read notes.
- `tools/llmtool/tests/test_single_ai_mode_t1_setting.py` is named in the read
  list but was not present in the read tree; row R-TM-5 says so and asserts
  nothing about its code.
- The code files read for these rows are `role_config.py`, `high_debug.py`,
  `opencode_worker.py`, `project_context.py`, `project_identity.py`,
  `project_trust_schema.py`, `project_checks.py`, `review_authority.py`,
  `trust.py`, `remote_test.py`, `remote_test_part1.py`,
  `remote_test_part3.py`, `remote_test_part4.py`, `remote_test_part5.py`,
  `remote_test_part2.py` (head only), `executor_test_evidence.py`,
  `task_completion.py`, `task_store.py`, `test_selection.py`,
  `diagnostics_store.py`, `preload.py`,
  `scripts/d6_worktree_lifecycle.py` and `pyproject.toml`.
  `task_submission_cli.py` was also consulted as route context and contributes
  no separate row.

Rows R-22-3, R-22-4, R-25-2, R-27-6a, R-DR-1, R-DR-2 and R-TM-5 are the
rows whose deciding file was not read or not present; each names that file.
R-25-2 is a note-only CI record: no workflow file was read, and the note
names no workflow file, so it asserts nothing about the workflow. R-27-7 is
read from the code-side Darwin-only classifier, not from a workflow file.
Every other row carries a file and a function, constant or TOML table from the
read code.

## OSR-22 — Personal default routes and task-manifest discovery

Source: [a13-osr-personal-defaults-crosswalk.md](./a13-osr-personal-defaults-crosswalk.md)
(OSR-22-a, OSR-22-b, OSR-22-x, OSR-22-y). The item's disposition is a
verified subset with first-run portability open; this part keeps that state.

| Row | `source_id` | `evidence_at_pinned_sha` | `consumer` | `disposition` | `target_milestone` | `duplicate_of` |
|---|---|---|---|---|---|---|
| R-22-1 | OSR-22-a | `role_config.py` · `resolve_role` (`ROUTE_ROLES`, `LEGACY_ROLE_ALIASES`, `_load_user`, `_env_values`, `_validate_account_dir`) — Developer role ids to `developer-routes.json` routes; user role/account configuration; configured provider config directories; CLI/env one-shot precedence | `high_debug.py` · `_resolve_debug_role`; `review_dispatch.py` · `_resolve_reviewer_role` (not read) | partial — code read; clean-machine route evidence remains open | A13.5; A13.7 | UNKNOWN — historical duplicate identity not verified |
| R-22-2 | OSR-22-a | `high_debug.py` · `_resolve_debug_role` — the High Debug route to `role_config.resolve_role` and the shared registry model check | High Debug launch path | partial | A13.5 | UNKNOWN |
| R-22-3 | OSR-22-a | `review_dispatch.py` · `_resolve_reviewer_role` — **file not read** (module too large for this part); no code is asserted from the unread file | Review dispatch | unverified — `review_dispatch.py` not read | A13.5 | UNKNOWN |
| R-22-4 | OSR-22-b | `llmtool_monitor.py` · `scan_tasks`, `TASK_GLOB` — **file not read** (script too large for this part); the personal-defaults note records the regular-manifest and macOS temporary-directory default, but no code is asserted from the unread file | Monitor `scan_tasks` | unverified — `llmtool_monitor.py` not read | A13.7 | UNKNOWN |
| R-22-5 | OSR-22-x | `opencode_worker.py` · `MODELS`, `AGENT`, `configuration` — fixed free model ids `opencode/deepseek-v4.1-flash-free` and `opencode/glm-5.3-flash-free`, agent `llmtool-worker`, and the provider permission for `opencode` | `configuration` and the OpenCode worker job | still hard-coded — provider/model defaults are fixed; account-setup runtime evidence is open | A13.5 | UNKNOWN |

OSR-22-x (provider account setup and clean-machine runtime evidence) and
OSR-22-y (discovery portability and clean-install evidence) are the open
parts carried by the note; they add no separate code binding in the read
files. No row claims the launchers work on a clean machine.

## OSR-23 — Apple Silicon runtime siginfo path

Source: [a13-osr-platform-crosswalk.md](./a13-osr-platform-crosswalk.md).
The note says a configured ARM runner does not prove that the path ran.

| Row | `source_id` | `evidence_at_pinned_sha` | `consumer` | `disposition` | `target_milestone` | `duplicate_of` |
|---|---|---|---|---|---|---|
| R-23-1 | OSR-23 | `opencode_worker.py` · `_libc_waitid_binding` (`_SigInfo`; Darwin `waitid(2)` signature; 104-byte `siginfo_t` prefix at offsets 0/4/8/12/16/20) — consumed by `_observe_exit_without_reap` | OpenCode worker child-exit observation and cleanup evidence | partial — code path present; no ARM run is proven | A13.4; A13.7 | Unknown (preserved) |
| R-23-2 | OSR-23 | `diagnostics_store.py` · `persistence_supported` — opt-in diagnostics persistence to Darwin or Linux and to the presence of `O_NOFOLLOW`, `O_DIRECTORY` and `geteuid`; `_publish_run_directory` selects `renameatx_np` on Darwin and `renameat2` elsewhere | `DiagnosticsStore.start` | still hard-coded — the POSIX platform allow-list is fixed; this is a separate persistence-platform check, not OSR-23's siginfo path, and no runtime run is claimed | A13.4; A13.7 | Not a duplicate of R-23-1 (separate platform binding) |

## OSR-24 — Registration and packaging metadata

Source: [a13-osr-registration-packaging-crosswalk.md](./a13-osr-registration-packaging-crosswalk.md).
The note records source- and metadata-level observations only; no installed
artifact or wheel run is claimed.

| Row | `source_id` | `evidence_at_pinned_sha` | `consumer` | `disposition` | `target_milestone` | `duplicate_of` |
|---|---|---|---|---|---|---|
| R-24-1 | OSR-24 | `pyproject.toml` · `[project]` — distribution identity and metadata (`name = "llmtool"`, `version = "0.1.0"`, description); no `readme`, `license`, `urls` or `authors` fields at this snapshot | Installer and release-metadata consumers | partial — absence recorded; A13.4 owns metadata | A13.4 | Unverified — no duplicate identity; OSR-08 is cross-referenced, not duplicated |
| R-24-2 | OSR-24 | `pyproject.toml` · `[build-system]` — build backend and build requirement (`setuptools>=68`, `setuptools.build_meta`) | Installer/build consumers | still hard-coded | A13.4 | Unverified |
| R-24-3 | OSR-24 | `pyproject.toml` · `[project.scripts]` — installed console script `llmtool = "llmtool.entrypoint:main"` | Installed CLI entry point | still hard-coded | A13.4 | Unverified |
| R-24-4 | OSR-24 | `pyproject.toml` · `[tool.setuptools.data-files]` — installed data file `worker-dispatch.json` under the `llmtool` data destination | Worker-dispatch policy loading (OSR-01) | still hard-coded | A13.4 | Not a duplicate; cross-reference OSR-08 |

The note's update/removal evidence, artifact inspection and installed-layout
verification remain A13.4 work. No wheel or installation is claimed.

## OSR-25 — Platform and CI scheduling

Source: [a13-osr-platform-crosswalk.md](./a13-osr-platform-crosswalk.md).
Only the packaging file and the note were read; no workflow file was read.

| Row | `source_id` | `evidence_at_pinned_sha` | `consumer` | `disposition` | `target_milestone` | `duplicate_of` |
|---|---|---|---|---|---|---|
| R-25-1 | OSR-25 | `pyproject.toml` · `[project] requires-python` — declared interpreter floor `>=3.9` | Installer and CI consumers | partial — floor verified at the file; the note's CI selectors are not verified here | A13.4; A13.7 | Unknown (preserved) |
| R-25-2 | OSR-25 | CI workflow selector — **no workflow file read**; the platform note names no file and states normal Linux CI selects 3.14, optional Linux 3.9 is configured, Mac CI selects 3.13 | Linux and Mac CI | unverified — workflow file not in the read list, so the selectors are note facts only | A13.4; A13.7 | Unknown (preserved) |

No CI run, platform support claim or clean-install result is made. The note's
"no runs are claimed" limit is preserved.

## OSR-26 — Project registration and the single repository binding

Sources: [a13-osr-crosswalk.md](./a13-osr-crosswalk.md) (OSR-26 row) and
[a13-osr-trust-roots-crosswalk.md](./a13-osr-trust-roots-crosswalk.md)
(OSR-04 context). OSR-26 remains partial: D6 create and review registration
impose the common-dir basename restriction, and the remaining guarded layout
limit stays open.

| Row | `source_id` | `evidence_at_pinned_sha` | `consumer` | `disposition` | `target_milestone` | `duplicate_of` |
|---|---|---|---|---|---|---|
| R-26-1 | OSR-26 | `project_context.py` · `ProjectContext.from_trust` (`_validate_slug`, `_validate_origins`) — project identity to one GitHub slug and exactly the GitHub SSH/HTTPS origins derived from that slug | Project registration and origin-gated review | partial | A13.1 | Unverified — no historical matching-row linkage |
| R-26-2 | OSR-26 | `project_context.py` · `_validate_roots` — the three configured roots (`canonical_root`, `workspace_root`, `tasks_root`); the tasks root is a strict child of the workspace root and the canonical root is kept apart | Project registration and project context | partial | A13.1 | Unverified |
| R-26-3 | OSR-26 | `d6_worktree_lifecycle.py` · `_load_trust` (`_read_trust_bytes`, `_recheck_trust_after_lock`) — D6 trust to the user's private `trust.json` under `~/.config/llmtool`, exactly one repository slug, its GitHub SSH/HTTPS origins, the three roots and the CI-trust fields | D6 create, resume and result recording | partial | A13.1 | Unverified |
| R-26-4 | OSR-26 | `d6_worktree_lifecycle.py` · `create_worktree` — D6 worktree root to the trusted tasks root, the canonical checkout and the trusted origin; the common directory name must be `.git` | D6 creation | partial | A13.1 | Unverified |
| R-26-5 | OSR-26 | `review_authority.py` · `RegisteredAgent` — a registered review agent to an allowed origin, a `common_dir` ending in `/.git`, and a venv at `<root>/tools/llmtool/.venv` | Review-host registration | still hard-coded | A13.1 | Unverified |
| R-26-6 | OSR-26 | `trust.py` · `_validate_schema` (`_SLUG`, `_WORKFLOW`, `_RUNNER`; `github_actions_app_id` must equal `15368`; origins are exactly the GitHub SSH/HTTPS forms), `_origins_consistent`, `verify_repository` (`/usr/bin/git`) | `load_trust` and `verify_repository` | still hard-coded — repository host, app id and Git path are fixed | A13.1 | Unverified |
| R-26-7 | OSR-26 | `project_trust_schema.py` · `_validate_repository_identity` (host `github.com`) and `_PLACEHOLDER_CI_TRUST` (app id `15368`, placeholder workflow path/name, `ubuntu-latest`) | `validate_project_trust` | still hard-coded | A13.1 | Unverified |
| R-26-8 | OSR-26 | `project_identity.py` · `_validate_slug` — placeholder trust payload fixes a GitHub origin, app id `15368`, `.github/workflows/ci.yml` and `ubuntu-latest` | `verify_repository_identity`, `check_identity_uniqueness` | still hard-coded | A13.1 | `R-26-7` (same placeholder app id and `ubuntu-latest` label; the `ci.yml` placeholder path is recorded in this row) |
| R-26-9 | OSR-26 | `project_checks.py` · `_GITHUB_ACTIONS_APP_ID` (`15368`), `_WORKFLOW_PATH_RE`, `_RUNNER_NAME_RE`, `_is_valid_hosted_label` — GitHub check coverage to the fixed app id and `.github/workflows/*.ya?ml` paths | `_covered_github_checks`, `validate_project_checks` | still hard-coded | A13.1 | Unverified |
| R-26-10 | OSR-26 | `d6_worktree_lifecycle.py` · `TREEGUARD_SETTING_PATH`, `TREEGUARD_SETTING_ALTERNATE_PATH`, `_treeguard_operations`, `_treeguard_environment` — fixed `~/.config/llmtool/treeguard.json` and `worktrees.json` paths and the Homebrew/usr PATH | `create_worktree` | still hard-coded | A13.1 | Unverified |

No project-registration acceptance or every-consumer revalidation is claimed.
The ProjectContext deferral recorded in the closing record stays open.

## OSR-27 — Remote execution and the CI/remote boundary

Source: [a13-osr-ci-remote-crosswalk.md](./a13-osr-ci-remote-crosswalk.md).
The note's pinned-base disposition is pending on the hard-coded legacy remote
module selection and the Darwin-only exclusion. This reading finds the
hard-coded selection gone from the read module; the active selector is the
`TestProfile`-based `_task_path_modules` in `remote_test_part3.py` with
`_remote_test_profile` and `remote_required_modules` in
`remote_test_part5.py` (rows R-27-0, R-27-10 to R-27-12). The separate
`executor_test_evidence.expected_remote_modules` helper is read but says of
itself that it is not wired in, so it is not named as the replacement
(R-27-1). The Darwin-only exclusion is now read from `remote_test_part5.py`
(row R-27-7), not inferred from a workflow note. The full three-mode
implementation remains A13.2. The note's 2026-11-28 follow-up records a
same-head hosted PASS for PR #2860, not the full implementation.

| Row | `source_id` | `evidence_at_pinned_sha` | `consumer` | `disposition` | `target_milestone` | `duplicate_of` |
|---|---|---|---|---|---|---|
| R-27-0 | OSR-27 | Hard-coded legacy remote module selection — not in the read code; replacement is the `TestProfile`-based selector at `remote_test_part3.py` · `_task_path_modules` with `remote_test_part5.py` · `_remote_test_profile` and `remote_required_modules` | Pre-review remote-test admission (`_admitted_modules`) and required coverage (`remote_required_modules`) | gone — replaced by the active profile-based selector; the historical location is not in the read files | A13.2 | UNKNOWN |
| R-27-1 | OSR-27 | `executor_test_evidence.py` · `expected_remote_modules` (`_unittest_entries`, `_is_remote`) — a pure helper deriving remote modules from the default `TestProfile` unittest entries and the `test_` stem rule; its own module docstring says it is not wired in, so it is not the replacement for R-27-0 | None — the read module says it is not wired in; the active selector is R-27-0's replacement | partial — helper read but not wired into any consumer | A13.2 | Not a duplicate; canonical row for the unwired helper binding |
| R-27-2a | OSR-27 | `remote_test_part1.py` · `_HOSTED_WORKFLOW_PATH` — `.github/workflows/llmtool-remote-test.yml`; consumed by `remote_test_part3.py` · `_hosted_find_run`, and by `_hosted_workflow_state` through part4 `_HOSTED_WORKFLOW_API_PATH` | Hosted run selection and workflow-state check | still hard-coded | A13.2 | Not a duplicate; canonical row for the hosted workflow path |
| R-27-2b | OSR-27 | `remote_test_part1.py` · `_HOSTED_JOB_NAME` — job name `remote-test`; consumed by `remote_test_part3.py` · `_hosted_job` | Hosted job selection | still hard-coded | A13.2 | Not a duplicate; canonical row for the hosted job name |
| R-27-2c | OSR-27 | `remote_test_part1.py` · `_HOSTED_LABELS` — runner label tuple `('ubuntu-24.04',)`; consumed by `remote_test_part3.py` · `_hosted_job` and `remote_test_part4.py` · `_hosted_outcome` | Hosted runner-label trust | still hard-coded | A13.2 | Not a duplicate; canonical row for the hosted labels |
| R-27-2d | OSR-27 | `remote_test_part1.py` · `_HOSTED_RUNNER_GROUP` — runner group `GitHub Actions`; consumed by `remote_test_part3.py` · `_hosted_job` and `remote_test_part4.py` · `_hosted_outcome` | Hosted runner-group trust | still hard-coded | A13.2 | Not a duplicate; canonical row for the hosted runner group |
| R-27-2e | OSR-27 | `remote_test_part1.py` · `_HOSTED_DISPATCH_PATH` — dispatch path `actions/workflows/llmtool-remote-test.yml/dispatches`; consumed by `remote_test_part3.py` · `_hosted_post` through `_hosted_dispatch` | Hosted dispatch POST | still hard-coded | A13.2 | `R-27-2a` (same workflow file name embedded as a literal; the dispatch path is a separate constant) |
| R-27-2f | OSR-27 | `remote_test_part1.py` · `_HOSTED_TITLE_PREFIX` — run-title prefix `llmtool remote-test `; consumed by `remote_test_part3.py` · `_hosted_find_run` | Hosted run matching | still hard-coded | A13.2 | Not a duplicate; canonical row for the run-title prefix |
| R-27-2g | OSR-27 | `remote_test_part1.py` · `_HOSTED_ARTIFACT_PREFIX` — receipt-artifact name prefix `remote-test-receipt-`; consumed by `remote_test_part4.py` · `_hosted_artifact` | Hosted receipt-artifact selection | still hard-coded | A13.2 | Not a duplicate; canonical row for the artifact prefix |
| R-27-2h | OSR-27 | `remote_test_part4.py` · `_HOSTED_WORKFLOW_API_PATH` — `actions/workflows/llmtool-remote-test.yml`, derived from `_HOSTED_WORKFLOW_PATH`; consumed by `_hosted_workflow_state` | Hosted workflow-state check | still hard-coded | A13.2 | `R-27-2a` (derived from the same workflow path) |
| R-27-2i-1 | OSR-27 | `remote_test_part1.py` · `_HOSTED_ARTIFACT_PAGE_LIMIT` — artifact page cap `10`; consumed by `remote_test_part4.py` · `_hosted_artifact` (artifact page loop) | Hosted artifact page selection | still hard-coded | A13.2 | Not a duplicate; canonical row for the hosted artifact page limit |
| R-27-2i-2 | OSR-27 | `remote_test_part1.py` · `_HOSTED_ZIP_LIMIT` — artifact zip cap `65536`; consumed by `remote_test_part4.py` · `_hosted_artifact` (`size_in_bytes` and downloaded-zip length) and by `remote_test_part3.py` · `_hosted_get_bytes` (default `limit = _HOSTED_ZIP_LIMIT + 1`) | Hosted artifact size limits | still hard-coded | A13.2 | Not a duplicate; canonical row for the hosted zip limit |
| R-27-2i-3 | OSR-27 | `remote_test_part1.py` · `_HOSTED_MEMBER_LIMIT` — receipt member cap `32768`; consumed by `remote_test_part4.py` · `_hosted_artifact` (`info.file_size` and `member_bytes` checks) | Hosted receipt-member size limit | still hard-coded | A13.2 | Not a duplicate; canonical row for the hosted member limit |
| R-27-2i-4 | OSR-27 | `remote_test_part1.py` · `_HOSTED_ZIP_MEMBER_LIMIT` — `32768`; no consumer in the read files | None in the read files | still hard-coded | A13.2 | `R-27-2i-3` (same numeric value as the consumed `_HOSTED_MEMBER_LIMIT`; separate constant) |
| R-27-2i-5 | OSR-27 | `remote_test_part1.py` · `_ARTIFACT_ZIP_PATH` — artifact download path regex `actions/artifacts/[0-9]+/zip`; consumed by `remote_test_part3.py` · `_hosted_get_bytes` (path validation) | Hosted artifact download path validation | still hard-coded | A13.2 | Not a duplicate; canonical row for the artifact zip path validator |
| R-27-2i-6 | OSR-27 | `remote_test_part1.py` · `_HOSTED_PAGE_LIMIT` — `10`; no consumer in the read files | None in the read files | still hard-coded | A13.2 | `R-27-2i-1` (same numeric value as the consumed `_HOSTED_ARTIFACT_PAGE_LIMIT`; separate constant) |
| R-27-2i-7 | OSR-27 | `remote_test_part1.py` · `_ZIP_LIMIT` — `65536`; no consumer in the read files | None in the read files | still hard-coded | A13.2 | `R-27-2i-2` (same numeric value as the consumed `_HOSTED_ZIP_LIMIT`; separate constant) |
| R-27-2i-8 | OSR-27 | `remote_test_part1.py` · `_ZIP_MEMBER_LIMIT` — `32768`; no consumer in the read files | None in the read files | still hard-coded | A13.2 | `R-27-2i-3` (same numeric value as the consumed `_HOSTED_MEMBER_LIMIT`; separate constant) |
| R-27-2i-9 | OSR-27 | `remote_test_part1.py` · `_MEMBER_LIMIT` — `32768`; no consumer in the read files (`merge_train._MEMBER_LIMIT` is a different module) | None in the read files | still hard-coded | A13.2 | `R-27-2i-3` (same numeric value as the consumed `_HOSTED_MEMBER_LIMIT`; separate constant) |
| R-27-2j | OSR-27 | `remote_test_part3.py` · `_hosted_dispatch` and `_hosted_find_run` — the fixed `main` branch: the dispatch body sends `ref: 'main'`, the run query selects `branch=main`, and a run is kept only when `head_branch` is `main`; consumed by `_hosted_start` and `_hosted_find_run` | Hosted remote-test dispatch and run selection | still hard-coded | A13.2 | Not a duplicate; canonical row for the fixed main branch |
| R-27-3 | OSR-27 | `remote_test_part1.py` · `_GH_PATH` — GitHub CLI lookup to `/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin`, a Mac/Homebrew path; consumed by `_hosted_post` and `_hosted_get_bytes` | Remote-test host-side `gh` lookup | still hard-coded | A13.2 | UNKNOWN |
| R-27-4 | OSR-27 | `remote_test_part1.py` · `_REMOTE_SCRIPT` — remote mode to the EC2 Linux layout: `/tmp` work/log directories, `sudo -n -u nobody`, a Python venv and `unittest discover` | SSH remote execution | still hard-coded | A13.2 | UNKNOWN |
| R-27-5 | OSR-27 | `remote_test_part1.py` · `_select_host` (`_hosts_config`, `DEFAULT_HOST_NAME`) — remote host selection to configured host names and the default host name imported from `task_store`; the live default value is not asserted here | Remote-test host selection | partial — selector read; default host value not read | A13.2 | UNKNOWN |
| R-27-6a | OSR-27 | `task_completion.py` · `_MAC_CHECK` — the Mac CI check name taken from `ci_profile.default_profile().macos_check`; `ci_profile.py` was not read, so the live check name is not asserted | Completion gate CI evidence (`_collect_ci_evidence` in `task_completion_part4.py`; consuming module not read) | unverified — `ci_profile.py` not read | A13.1; A13.2 | UNKNOWN |
| R-27-6b | OSR-27 | `task_completion.py` · `_GITHUB_ACTIONS_APP_ID` — the fixed GitHub Actions app id `15368` as a literal; consumed by the completion gate CI evidence | Completion gate CI evidence | still hard-coded — the app id is a literal | A13.1; A13.2 | `R-26-9` (same fixed GitHub Actions app id `15368`; R-26-9 is the canonical app-id row; separate constant) |
| R-27-6c | OSR-27 | `task_completion.py` · `_GITHUB_HOSTED_RUNNER_GROUP` — the fixed runner group `GitHub Actions`; consumed by the completion gate CI evidence | Completion gate CI evidence | still hard-coded | A13.1; A13.2 | `R-27-2d` (same fixed runner group `GitHub Actions`; separate constant) |
| R-27-7 | OSR-27 | `remote_test_part5.py` · `_darwin_only_modules` (`_darwin_skip`, `_MAC_MANIFEST`, `_TESTS_DIR`) and `_darwin_candidates` (`_DEFAULT_TESTS_PREFIX`), consumed by `remote_required_modules` — Linux remote-test exclusion of Darwin-only test modules to this repository's `tools/llmtool/ci/mac-modules.txt` and `tools/llmtool/tests/` | `remote_required_modules` | still hard-coded — fixed repository paths and manifest; no workflow file was read, so no CI scheduler claim is made | A13.2 | UNKNOWN |
| R-27-8 | OSR-27 | `task_completion.py` · `_GH_PATH`, consumed by `_github_get` and `high_debug.py` · `_post_github_record` — the same fixed Mac/Homebrew PATH as R-27-3 | GitHub evidence reads and Debug comment posting | still hard-coded | A13.2 | `R-27-3` (same fixed PATH value; separate constant) |
| R-27-9a | OSR-27 | `remote_test.py` · `_load_part('remote_test_part1.py')` — the fixed part1 source filename, loaded into the `remote_test` module namespace | All remote-test entry points through the `remote_test` namespace | still hard-coded | A13.2 | Not a duplicate; canonical row for the part1 loading |
| R-27-9b | OSR-27 | `remote_test.py` · `_load_part('remote_test_part2.py')` — the fixed part2 source filename, loaded into the `remote_test` module namespace | All remote-test entry points through the `remote_test` namespace | still hard-coded — the fixed filename is present; part2 was read at its head only, so its full contents are not asserted | A13.2 | Not a duplicate; canonical row for the part2 loading |
| R-27-9c | OSR-27 | `remote_test.py` · `_load_part('remote_test_part3.py')` — the fixed part3 source filename, loaded into the `remote_test` module namespace | All remote-test entry points through the `remote_test` namespace | still hard-coded | A13.2 | Not a duplicate; canonical row for the part3 loading |
| R-27-9d | OSR-27 | `remote_test.py` · `_load_part('remote_test_part4.py')` — the fixed part4 source filename, loaded into the `remote_test` module namespace | All remote-test entry points through the `remote_test` namespace | still hard-coded | A13.2 | Not a duplicate; canonical row for the part4 loading |
| R-27-9e | OSR-27 | `remote_test_part4.py` · `_load_part('remote_test_part5.py')` — the fixed part5 filename; loads the profile selector and required-module set into the `remote_test` namespace | `remote_test_part3.py` · `_task_path_modules`, `_admitted_modules`, `remote_required_modules` and `_pr_changed_test_modules_for_admission` | still hard-coded | A13.2 | Not a duplicate; canonical row for the part4-to-part5 loading |
| R-27-9f | OSR-27 | `remote_test_part4.py` · `_load_part('remote_test_local.py')` — the fixed local-backend filename; loads the local exact-head backend into the `remote_test` namespace | `remote_test_local.py` · `_run_local` and the `run_remote_test(local=True)` path | still hard-coded | A13.2 | Not a duplicate; canonical row for the part4-to-local loading |
| R-27-9g | OSR-27 | `preload.py` · `EXCLUDED` — `remote_test_part1` through `remote_test_part5` are excluded from package preloading because they are executed only through `llmtool.remote_test` | `module_names`, `preload_package` | still hard-coded | A13.2 | Not a duplicate; canonical row for the preload exclusion of remote parts |
| R-27-10 | OSR-27 | `remote_test_part5.py` · `_remote_test_profile` — the live default `TestProfile` to `test_profile.default_profile()` and its `unittest`/`script` entries (that module was not read); an unusable profile admits nothing | `_task_path_modules`, `_admitted_modules`, `remote_required_modules` and `_pr_changed_test_modules_for_admission` | partial — profile selection read; the live profile entries are not read | A13.2 | Not a duplicate; separate profile-selection binding |
| R-27-11 | OSR-27 | `remote_test_part3.py` · `_task_path_modules` and `_admitted_modules` — remote module admission to the Task's declared `read_paths`/`write_paths` through the profile, and to completion or direct-result test evidence when no declared path selects a module | Pre-review remote-test admission | partial — selection read; the profile that decides the stems was not read | A13.2 | Not a duplicate; separate Task-path admission binding |
| R-27-12 | OSR-27 | `remote_test_part5.py` · `remote_required_modules` — required remote modules to `extra_modules` (PR-changed), `pinned_modules` (D6-pinned) and `_task_path_modules`, minus Darwin-only modules | Linux remote receipt coverage | partial — set construction read; the pinned-module search in `task_advance.py` and the live profile were not read | A13.2 | Not a duplicate; separate required-set binding |
| R-27-13 | OSR-27 | `remote_test_part5.py` · `_pr_changed_test_modules_for_admission` — PR-changed module admission to the exact-head PR file list and the ordered `TestProfile` unittest rule; unreadable PR data yields `()` | Pre-review EC2 admission widening | partial — selection read; the `task_advance` helper and the live profile were not read | A13.2 | Not a duplicate; separate PR-changed admission binding |
| R-27-14 | OSR-27 | `remote_test_part1.py` · `_HOSTED_APP_ID` — hosted check-run trust to the fixed GitHub Actions app id `15368`; consumed by `remote_test_part3.py` · `_hosted_job` | Hosted remote-test job validation | still hard-coded | A13.2 | `R-26-9` (same fixed GitHub Actions app id `15368`; R-26-9 is the canonical app-id row; separate constant) |
| R-27-15 | OSR-27 | `remote_test_part1.py` · `_HOSTED_ACTORS` — hosted run trust to the repository Owner and AI logins from `github_identity.owner_login()` and `github_identity.ai_login()` (that module was not read); consumed by `remote_test_part3.py` · `_hosted_find_run` for `actor` and `triggering_actor` | Hosted remote-test run selection | still hard-coded — fixed to this Owner and AI identity; live login values not read | A13.2 | Not a duplicate; separate actor-identity binding |
| R-27-16a | OSR-27 | `task_store.py` · `_REMOTE_TEST_ACTIONS_WORKFLOW_PATH` — stored hosted receipt provenance to `.github/workflows/llmtool-remote-test.yml`; consumed by `_valid_remote_test_actions` from `_validate_remote_test_receipts` | Task-store remote-test receipt validation | still hard-coded | A13.2 | `R-27-2a` (same workflow path; separate constant) |
| R-27-16b | OSR-27 | `task_store.py` · `_REMOTE_TEST_ACTIONS_LABELS` — stored hosted receipt provenance to `('ubuntu-24.04',)`; consumed by `_valid_remote_test_actions` from `_validate_remote_test_receipts` | Task-store remote-test receipt validation | still hard-coded | A13.2 | `R-27-2c` (same runner labels; separate constant) |
| R-27-16c | OSR-27 | `task_store.py` · `_REMOTE_TEST_ACTIONS_RUNNER_GROUP` — stored hosted receipt provenance to `GitHub Actions`; consumed by `_valid_remote_test_actions` from `_validate_remote_test_receipts` | Task-store remote-test receipt validation | still hard-coded | A13.2 | `R-27-2d` (same runner group; separate constant) |
| R-27-16d | OSR-27 | `task_store.py` · `_REMOTE_TEST_ACTIONS_FIELDS` — the exact stored hosted-run provenance field set (`run_id`, `run_attempt`, `job_id`, `check_run_id`, `workflow_path`, `workflow_sha`, `labels`, `runner_group`, `nonce`); consumed by `_valid_remote_test_actions` from `_validate_remote_test_receipts` | Task-store remote-test receipt validation | still hard-coded | A13.2 | Not a duplicate; canonical row for the stored hosted-actions field set |
| R-27-16e | OSR-27 | `task_store.py` · `_REMOTE_TEST_ACTIONS_ID_MAX` — stored hosted-run ID ceiling `2 ** 53`; consumed by `_valid_remote_test_actions` from `_validate_remote_test_receipts` | Task-store remote-test receipt validation | still hard-coded | A13.2 | Not a duplicate; canonical row for the stored hosted-actions ID ceiling |
| R-27-16f | OSR-27 | `task_store.py` · `_REMOTE_TEST_ACTIONS_ATTEMPT_MAX` — stored hosted-run attempt ceiling `100`; consumed by `_valid_remote_test_actions` from `_validate_remote_test_receipts` | Task-store remote-test receipt validation | still hard-coded | A13.2 | Not a duplicate; canonical row for the stored hosted-actions attempt ceiling |
| R-27-17 | OSR-27 | `project_checks.py` · `_GITHUB_ACTIONS_APP_ID` — fixed app id `15368` in the GitHub-check coverage gate | `_covered_github_checks`, `validate_project_checks` | still hard-coded | A13.1; A13.2 | `R-26-9` (same app-id binding; canonical OSR-26 row) |
| R-27-18 | OSR-27 | `trust.py` · `_validate_schema` — fixed `github_actions_app_id == 15368` in CI trust | `load_trust`, `verify_repository` | still hard-coded | A13.1; A13.2 | `R-26-9` (same fixed GitHub Actions app id `15368`; R-26-9 is the canonical app-id row; separate constant) |
| R-27-19 | OSR-27 | `project_trust_schema.py` · `_PLACEHOLDER_CI_TRUST` — fixed app id `15368` and placeholder hosted workflow/labels | `validate_project_trust` | still hard-coded | A13.1; A13.2 | `R-26-7` (same placeholder CI binding; canonical OSR-26 row) |
| R-27-20 | OSR-27 | `project_identity.py` · `_validate_slug` — fixed app id `15368` and placeholder hosted workflow `ci.yml`/`ubuntu-latest` in the identity validation payload | `verify_repository_identity`, `check_identity_uniqueness` | still hard-coded | A13.1; A13.2 | `R-26-7` (same placeholder app id and `ubuntu-latest` label; canonical placeholder-CI row) |

No remote run, hosted run, portable mode or full three-mode implementation is
claimed for these rows. The possible test-mode overlap is recorded, not
collapsed. The prior note-only Darwin row is replaced by the code-side row
R-27-7; the workflow that schedules the Mac check remains unread.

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

| Row | `source_id` | `evidence_at_pinned_sha` | `consumer` | `disposition` | `target_milestone` | `duplicate_of` |
|---|---|---|---|---|---|---|
| R-DR-1 | Dry-run finding 1 of 2 (#1230) | unknown — `a13-dry-run-acceptance-crosswalk.md` not in the read list; #2793 comment 6723140835 not readable | UNKNOWN | unverified — the naming note is not in the read list | A13.0 | UNKNOWN |
| R-DR-2 | Dry-run finding 2 of 2 (#1230) | unknown — `a13-dry-run-acceptance-crosswalk.md` not in the read list; #2793 comment 6723140835 not readable | UNKNOWN | unverified — the naming note is not in the read list | A13.0 | UNKNOWN |

### Test-execution-mode item

The closing record calls this the "Test mode interface handoff" (met at the
interface) and the reconciliation note calls it the test-mode requirement
(#2793 comment 7208490147). Its possible overlap with OSR-27 is recorded in
the CI/remote note and is not counted twice. `test_profile.py` supplies the
runner-kind boundary but was not in the read list.

| Row | `source_id` | `evidence_at_pinned_sha` | `consumer` | `disposition` | `target_milestone` | `duplicate_of` |
|---|---|---|---|---|---|---|
| R-TM-1 | Test-mode requirement | `test_selection.py` · `select_test_plan` (`REQUIRED_GATES`, `IMPACT_TEST_MAP`, `_LLMTOOL_CWD`, `_TEST_ROOT`) — advisory L0-L3 test tiers to the repository layout `tools/llmtool`, `make syntax`/`make check`, and gates `exact_head_ci`, `security`, `mac_native` | No runner; the module states it is advisory and executes nothing | still hard-coded | A13.2 | Not a duplicate; related to OSR-27 |
| R-TM-2 | Test-mode requirement | `executor_test_evidence.py` · `expected_remote_modules` — remote-module admission to the default `TestProfile` (the `test_profile.py` module was not read) | None — the read module says it is not wired; R-27-1 is the canonical row | partial | A13.2 | `R-27-1` (same binding; possible overlap, unverified) |
| R-TM-3 | Test-mode requirement | `task_completion.py` · `_test_profile_snapshot`, `_classify_test_path` (`_profile_kind`) — live test-path classification to one `TestProfile` snapshot and its `kind_for`/`default_profile` boundary in `test_profile.py` (not read) | Completion gate test evidence | partial | A13.2 | Not a duplicate; related to R-27-1 |
| R-TM-4a | Test-mode requirement | `remote_test_part1.py` · `_HOSTED_WORKFLOW_PATH` — GitHub execution mode to one repository workflow path; consumed by `remote_test_part3.py` · `_hosted_find_run` (and through `remote_test_part4.py` · `_HOSTED_WORKFLOW_API_PATH` in `_hosted_workflow_state`) | Hosted remote-test dispatcher | still hard-coded | A13.2 | `R-27-2a` (same workflow path; canonical row) |
| R-TM-4b | Test-mode requirement | `remote_test_part1.py` · `_HOSTED_LABELS` — GitHub execution mode to the `ubuntu-24.04` hosted runner tuple; consumed by `remote_test_part3.py` · `_hosted_job` and `remote_test_part4.py` · `_hosted_outcome` | Hosted remote-test dispatcher | still hard-coded | A13.2 | `R-27-2c` (same runner labels; canonical row) |
| R-TM-5 | Test-mode requirement | `tools/llmtool/tests/test_single_ai_mode_t1_setting.py` — **file not present in the read tree**; the read list names the path, but the file could not be read | UNKNOWN | unverified — the named test file is missing, so no code or test purpose is asserted | A13.2 | UNKNOWN — nothing read establishes a duplicate; the named test file was not present |

The interface handoff is recorded as met in the closing record; these rows do
not claim a runtime validation, a full three-mode implementation or A13.2
completion.

## Corrections and duplicate handling

This revision corrects the prior draft without adding a new requirement:

- The reading pin moved from the reference main
  `a402c1483974ee21b055f3d6d56baac8f0487e6e` named in the reconciliation note
  to main `340ac5ac9b252f06227769d575ab59a810ee6333`, the tree the code rows
  were read from; the note pin stays a note pin and no code row is recorded
  against it. This replaces the prior draft's Task-branch commit
  `16f803f167f92b00d50315149971818d5d71006f`, and the prior draft's statement
  that `task_store.py`, `remote_test_part2.py` and `remote_test_part4.py` were
  not in the read list is corrected. Rows R-26-7 to R-26-9, R-27-0, R-27-1,
  R-27-6a, R-27-9f, R-27-9g and R-TM-2 were rechecked at the new pin; that
  recheck changed no disposition. The row-count changes below come only from
  the row splits.
- Every OSR-27 hosted value now has its own row instead of one grouped row:
  R-27-2a to R-27-2j cover the workflow path, job name, labels, runner group,
  dispatch path, title prefix, artifact prefix, workflow API path, the fixed
  main branch, and the nine artifact-download constants now split into
  R-27-2i-1 to R-27-2i-9. R-27-6b and R-27-6c cover the completion app id and
  runner group; R-27-14 and R-27-15 cover the part1 app id and actor identity;
  R-27-16a to R-27-16f cover the task-store hosted-actions provenance
  constants separately.
- The former R-27-2i is split one row per constant read at
  `remote_test_part1.py`: `_HOSTED_ARTIFACT_PAGE_LIMIT`, `_HOSTED_ZIP_LIMIT`,
  `_HOSTED_MEMBER_LIMIT` and `_ARTIFACT_ZIP_PATH` name their consumers in
  `remote_test_part4.py` and `remote_test_part3.py`; `_HOSTED_ZIP_MEMBER_LIMIT`,
  `_HOSTED_PAGE_LIMIT`, `_ZIP_LIMIT`, `_ZIP_MEMBER_LIMIT` and `_MEMBER_LIMIT`
  say "no consumer in the read files". The unconsumed constants that repeat a
  consumed number link one way to that consumed constant's row.
- R-TM-4 is split into R-TM-4a (workflow path, linked to R-27-2a) and R-TM-4b
  (runner labels, linked to R-27-2c), so each value links to one row.
- R-27-9a to R-27-9d record the `remote_test.py` loading of parts 1-4, one row
  per part, and R-27-9e to R-27-9g record the part4-to-part5 loading, the
  part4-to-local loading and the preload exclusion of the remote parts.
- R-27-0 names the active profile-based selector, not the unwired
  `executor_test_evidence.expected_remote_modules` helper; R-27-1 records that
  helper as read but unwired.
- R-27-6 is split into R-27-6a (the profile-supplied Mac check name,
  `unverified` because `ci_profile.py` was not read), R-27-6b (the literal
  completion app id, `still hard-coded`) and R-27-6c (the literal completion
  runner group).
- The repeated fixed hosted values now link one way to one canonical row:
  R-27-2e and R-27-16a name R-27-2a for the workflow path; R-27-16b names
  R-27-2c for the labels; R-27-6c and R-27-16c name R-27-2d for the runner
  group; R-27-6b, R-27-14, R-27-17 and R-27-18 name R-26-9 for the app id; and
  R-26-8, R-27-19 and R-27-20 name R-26-7 for the placeholder app id and
  `ubuntu-latest` label. R-26-7 stays the canonical placeholder-CI row and no
  row points back.
- R-27-8 is linked to R-27-3 as the same fixed PATH value in a separate
  constant; R-27-2h links to R-27-2a as a path derived from the same workflow
  file. Each pair points one way only, so no two rows name each other as
  duplicate.
- R-TM-2 names R-27-1 as the canonical row for the same
  `expected_remote_modules` binding; R-TM-4a and R-TM-4b name R-27-2a and
  R-27-2c for the same hosted-workflow bindings; R-TM-5 records the duplicate
  as unknown because the named test file is missing, so it names no row and
  the possible OSR-27 overlap stays unverified. The canonical rows do not
  point back.
- R-22-5 adds the fixed OpenCode free-model, agent and provider-permission
  binding; R-26-10 adds the fixed TreeGuard setting paths.
- The counts are recounted for 82 rows: resolved 0, partial 17, still
  hard-coded 57, unverified 7, gone 1.

No formal review, acceptance or runtime run is claimed here.

## Links and gates

Relative links in this document point to notes in this same directory; the
code paths are inline code, not links. No anchor is used.

- Exact-head hosted docs check on the commit that carries this file.
- Formal review by `codex-reviewer` before acceptance.

Docs only: no code, tests, CI, runtime or external-repository mutation. Tests
were not run in the D6.
