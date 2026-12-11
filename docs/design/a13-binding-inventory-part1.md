# A13 Binding Inventory — Part 1 (OSR-01 to OSR-05)

Docs only. Item-level list of the places where llmtool is bound to this one
repository, its Owner, this Mac or its CI, for the OSR items OSR-01 to
OSR-05, read from the code as it stands.

## Basis

- **Commit read:** main at `340ac5ac9b252f06227769d575ab59a810ee6333`, the
  source commit named by the Task contract. The files were read in the
  registered D6 at that source; no Git command was run to confirm the
  commit independently.
- **Historical totals not reproduced.** The totals of 43 binding points
  (#396, comment 6552370022) and 40 recheck rows (#2793) are aggregates.
  As the [count reconciliation note](./a13-inventory-count-reconciliation.md)
  records, they do not show which item is which, so they cannot be recovered
  as lists. This part does not reproduce them, map rows to them or count
  towards them. Every row below comes from reading the code.
- **Read set.** Only the files named in the Task read list were read. Code
  in any other file is not described. Where a row depends on such a file,
  the row names the file and its state is `unverified`.
- **Fields.** Each row carries the minimum fields from the
  [reconciliation note](./a13-inventory-count-reconciliation.md#minimum-fields-to-complete-the-mapping):
  `source_id`, `evidence_at_pinned_sha` (file · function or constant, with
  no line numbers), `consumer`, `disposition`, `target_milestone` and
  `duplicate_of`. Two columns are added: **Binds to** and **State**.
- **State terms.** The terms are the recheck-row terms the reconciliation
  note lists (`resolved`, `partial`, `still hard-coded`, `gone`). A row that
  the read files cannot decide is `unverified`, the note's term for an
  unfilled row.
  - `resolved`: the value comes from configuration, not a literal.
  - `partial`: the value comes from configuration, but the shape still
    allows only one repository or one set of roots.
  - `still hard-coded`: a literal in the code names the bound thing.
  - `gone`: the binding is no longer in the code.
- **Target milestones** are copied from the OSR note that carries each item:
  [policy ownership](./a13-osr-policy-ownership-crosswalk.md) (OSR-01),
  [release metadata](./a13-osr-release-metadata-crosswalk.md) (OSR-02),
  [privacy packaging](./a13-osr-privacy-packaging-crosswalk.md) (OSR-03) and
  [trust roots](./a13-osr-trust-roots-crosswalk.md) (OSR-04, OSR-05).

## Row counts per state

| State | Rows |
|---|---|
| resolved | 1 |
| partial | 7 |
| still hard-coded | 3 |
| gone | 0 |
| unverified (needed file not in the read list) | 6 |
| **Total rows in this part** | **17** |

By item: OSR-01 has 5 rows, OSR-02 has 1, OSR-03 has 2, OSR-04 has 5 and
OSR-05 has 4. Every item has at least one row.

**No `gone` rows.** Every symbol named by the OSR-01, OSR-04 and OSR-05
notes is still in the read code:

- `_policy_candidates`, `evaluate`, `_build_reference_patterns` and
  `_read_policy_file` in `worker_dispatch.py`;
- `load_trust` in `trust.py`;
- `create_worktree` in `d6_worktree_lifecycle.py`;
- `protected_roots` in `review_bundle.py`.

The OSR-02 and OSR-03 notes name only `pyproject.toml` and repository-root
files, which are not in the read list (see rows R02-1, R03-1 and R03-2).

## Rows

Code paths are relative to the repository root. Abbreviations:
`wd` = [`tools/llmtool/llmtool/worker_dispatch.py`](../../tools/llmtool/llmtool/worker_dispatch.py),
`tr` = [`tools/llmtool/llmtool/trust.py`](../../tools/llmtool/llmtool/trust.py),
`rb` = [`tools/llmtool/llmtool/review_bundle.py`](../../tools/llmtool/llmtool/review_bundle.py),
`ttw` = [`tools/llmtool/llmtool/test_triage_worker.py`](../../tools/llmtool/llmtool/test_triage_worker.py),
`lc` = [`tools/llmtool/scripts/d6_worktree_lifecycle.py`](../../tools/llmtool/scripts/d6_worktree_lifecycle.py),
`env` = [`tools/llmtool/scripts/d6_worktree_env.py`](../../tools/llmtool/scripts/d6_worktree_env.py).

### OSR-01 — owner and scope of dispatch authorization

`target_milestone` for every OSR-01 row: A13.0, with fresh-install policy
isolation and user-scoped rollout outstanding under A13.1 and A13.4.

| Row | source_id | evidence_at_pinned_sha | Binds to | consumer | State | disposition | duplicate_of |
|---|---|---|---|---|---|---|---|
| R01-1 | OSR-01 | `wd` · `_policy_candidates`, `_policy_path`, `_checkout_policy_path`, `_user_policy_path`, `_installed_layout` | The dispatch policy file `worker-dispatch.json`. There are four candidates: the per-user config directory, the source checkout (`tools/llmtool`), the package directory, and the interpreter data directory. In a source layout, the docstring of `_checkout_policy_path` calls the checkout file the sole source of Owner dispatch authority. A per-user file is admitted there only beside an identical checkout copy. | `wd` · `evaluate_for` (via `evaluate`, `authorize_dispatch`, `authorize_task_store_change`) | partial | A per-user location exists and can decide alone in an installed layout. In a source layout, authority stays bound to this checkout's file, and any differing copy refuses `WORKER_POLICY_AMBIGUOUS`. How the per-user directory is chosen (`user_config_paths.py` · `user_config_dir`) is not in the read list and is not described. | — |
| R01-2 | OSR-01 | `wd` · `_build_reference_patterns`, `owner_comment_ref` | Owner-assignment and policy-evidence URL patterns, built from the repository slug, the dispatch issue and the dispatch evidence PR | `wd` · `_parse_policy`, `evaluate_for` | unverified | No repository literal in this function: the values come from `repository_config()`. Whether that function reads configuration or returns a fixed value is not decided here, because `tools/llmtool/llmtool/config.py` is not in the read list. `tr` · `_validate_schema` does define `approval_refs.worker_dispatch_issue` and `worker_dispatch_evidence_pr`. | — |
| R01-3 | OSR-01 | `wd` · constants `_GW_AGENT_PAUSED_REF`, `_GW_AGENT_OWNER_REF` | Issue 120 of this repository and one fixed comment on it, as the only evidence accepted for the gw-agent PM pause and the gw-agent Owner allow | `wd` · `_parse_policy` (gw-agent entry checks), and so `evaluate_for` | still hard-coded | The literals name this repository's owner/name. They are on the allowlist of [`test_owner_literal_guard.py`](../../tools/llmtool/tests/test_owner_literal_guard.py) under the `GW_AGENT_POLICY_REFS` label, which keeps the list from growing but does not remove the binding. A PAUSED entry decided by the Owner may cite the trusted repository's evidence (the `is_repository_paused` branch), but the ALLOWED entry still needs the fixed comment. The OSR-01 note does not name these constants. They are placed under OSR-01 because they decide dispatch authorization in the same function. | — |
| R01-4 | OSR-01 | `wd` · `_parse_policy` (inline literal in the gw-agent `decided_by == 'PM'` check) | The same issue-120 URL as `_GW_AGENT_PAUSED_REF`, written out a second time | `wd` · `_parse_policy` | still hard-coded | A separate literal with the same value, also on the guard allowlist (`GW_AGENT_POLICY_REFS`) | R01-3 |
| R01-5 | OSR-01 | `pyproject.toml` · `[tool.setuptools.data-files]` (named by the OSR-01 note) | Ships `worker-dispatch.json` as installed data | Installed-layout policy reading (`wd` · `_policy_candidates`, interpreter data-directory candidate) | unverified | `pyproject.toml` is not in the read list. The read code shows only that `_policy_candidates` and `_policy_path` look for an installed data-file copy. | — |

### OSR-02 — license and notices

| Row | source_id | evidence_at_pinned_sha | Binds to | consumer | State | disposition | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|---|
| R02-1 | OSR-02 | Repository root and `tools/llmtool` (`LICENSE`, `COPYING`, `NOTICE`); `pyproject.toml` · `[project]` license field | Distribution terms of this repository's Owner | Release and packaging consumers | unverified | No file needed to decide this row is in the read list: the repository-root and `tools/llmtool` listings and `pyproject.toml` were not read. No code in the read set binds or consumes a license. | A13.4; outstanding: Owner choice and actual release artifact evidence | — |

### OSR-03 — privacy and distribution scope

`target_milestone` for both rows: A13.4, where artifact and history privacy
verification stay open.

| Row | source_id | evidence_at_pinned_sha | Binds to | consumer | State | disposition | duplicate_of |
|---|---|---|---|---|---|---|---|
| R03-1 | OSR-03 | `pyproject.toml` · `[tool.setuptools.packages.find]`, `[tool.setuptools.package-data]` | What the wheel ships from this repository (packages and skill files) | Packaging and distribution | unverified | `pyproject.toml` is not in the read list | — |
| R03-2 | OSR-03 | `pyproject.toml` · `[tool.setuptools.data-files]` | Ships `worker-dispatch.json`. Its gw-agent entry is accepted by `wd` · `_parse_policy` in three cases: a PM-decided PAUSED entry citing the fixed issue-120 URL (R01-3, R01-4); an Owner-decided PAUSED entry citing evidence that matches the policy-evidence pattern built from `repository_config()` (R01-2); or an Owner-decided ALLOWED entry citing the fixed issue-120 comment (R01-3). Only the ALLOWED entry and the PM pause need the fixed literals. | Packaging and distribution; installed policy reading | unverified | `pyproject.toml` is not in the read list. The policy file itself is not in the read list either, so its contents are not described. | R01-5 |

### OSR-04 — trusted D6 roots

`target_milestone` for every OSR-04 row: A13.1. The OSR-04 note records
partial resolution and project registration acceptance.

| Row | source_id | evidence_at_pinned_sha | Binds to | consumer | State | disposition | duplicate_of |
|---|---|---|---|---|---|---|---|
| R04-1 | OSR-04 | `tr` · `_validate_schema`, `_validate_roots`, `TrustConfig`, `_binding`, `load_trust`, `verify_repository` | One repository per user: exactly one `canonical_root`, `workspace_root` and `tasks_root`, with one GitHub slug and one or two `allowed_origins` derived from that slug | Within the read set: `ttw` · `_grant_outside_worktree`; `tr` · `verify_repository`. Other callers of `load_trust` are outside the read list and are not listed. | partial | The values come from the user's trust file. The schema still admits only one repository and one root set. | — |
| R04-2 | OSR-04 | `tr` · `_read_trust_bytes`, `load_trust` | The location of the trust file: `.config/llmtool/trust.json` under the effective user's home from `pwd`, in a private directory and file | All `load_trust` callers | resolved | Per user, not a fixed machine path. A non-POSIX or Windows host refuses `TRUST_UNSUPPORTED_PLATFORM`. | — |
| R04-3 | OSR-04 | `lc` · `_load_trust`, `_read_trust_bytes` (a separate copy marked `llmtool-trust-reader v1`), `_trust_binding_status`, `_rotated_record_root` | The same trust file and single root set, read by the script's own reader | `lc` · `create_worktree`, `resume_worktree`, `record_result`, `bind_native_session`, `rebind_device_tasks`, `retire_worktrees`, `reconcile_registry`, `lease_status_report`, `release_expired_lease`, `release_retained_records`, `owner_approved_retain_release`, `_bootstrap`, `_run_approved_lifecycle`, `_trusted_dispatcher_git` | partial | Correction to the OSR-04 note: `create_worktree` reads trust through this script-local `_load_trust`, not through `tr` · `load_trust`. Registry records are stamped with the same identity digest as `tr` · `_binding`. | R04-1 |
| R04-4 | OSR-04 | `lc` · `create_worktree`, `rebind_device_tasks`, `retire_worktrees`, `reconcile_registry`, `release_expired_lease` (through `_lease_registry`), `release_retained_records`, `owner_approved_retain_release`, `record_result`, `bind_native_session` | The trust `tasks_root` as the default D6 task root, and, in some of these functions, the trust origins and the trust `canonical_root`. The checks and refusal codes differ by function; see [R04-4 checks per function](#r04-4-checks-per-function) below. | The D6 lifecycle commands in those functions | partial | The roots and origins come from configuration, for one repository. Only `create_worktree` compares the supplied canonical root with the trust `canonical_root`. `record_result` and `bind_native_session` check no origin. | — |
| R04-5 | OSR-04 | `env` · `_load_trust`, `_read_trust_bytes` (a third copy) | The same trust file, single root set and origins | `env` · `validate_registered_worktree` (origin check), `main` (`--trust-sha256` pin) | partial | A separate reader of the same binding | R04-1 |

#### R04-4 checks per function

Every function below first resolves the supplied canonical root and checks
that Git reports it as its own top level. The workspace-root check is
skipped when `LLMTOOL_D6_TESTING` is set.

- `create_worktree`: a task root other than the trust `tasks_root` refuses
  `D6_WORKSPACE_ROOT_INVALID`. A canonical root that is not its own top
  level refuses `D6_REPOSITORY_INVALID`. A common directory that fails the
  check refuses `D6_COMMON_DIR_INVALID`. An origin not in the trust origins
  refuses `D6_ORIGIN_INVALID`. A canonical root other than the trust
  `canonical_root` refuses `D6_REPOSITORY_INVALID`, unless
  `LLMTOOL_D6_TESTING` is set. This is the only function in this list that
  makes that comparison.
- `rebind_device_tasks`, `retire_worktrees`: the same workspace-root,
  top-level, common-directory and origin checks, with the same codes
  (`D6_WORKSPACE_ROOT_INVALID`, `D6_REPOSITORY_INVALID`,
  `D6_COMMON_DIR_INVALID`, `D6_ORIGIN_INVALID`). They do not compare the
  supplied canonical root with the trust `canonical_root`.
- `reconcile_registry`, `release_retained_records`,
  `owner_approved_retain_release`, and `release_expired_lease` through
  `_lease_registry`: the same workspace-root and top-level checks and codes.
  An origin not in the trust origins is refused in the same condition as
  the common-directory check, as `D6_COMMON_DIR_INVALID`, not
  `D6_ORIGIN_INVALID`. They do not compare the supplied canonical root with
  the trust `canonical_root`.
- `record_result`: a task root other than the trust `tasks_root` refuses
  `D6_RECORD_RESULT_WORKSPACE_INVALID`. A canonical root that is not its
  own top level refuses `D6_RECORD_RESULT_CANONICAL_ROOT`, and a failed
  common-directory check refuses `D6_RECORD_RESULT_COMMON_DIR_MISMATCH`.
  It checks no origin and does not compare the supplied canonical root with
  the trust `canonical_root`. The registry record is checked against the
  trust through `_require_trust_binding`, which refuses `D6_TRUST_ROTATED`.
- `bind_native_session`: the same shape as `record_result` with its own
  codes (`D6_BIND_NATIVE_SESSION_WORKSPACE_INVALID`,
  `D6_BIND_NATIVE_SESSION_CANONICAL_ROOT`,
  `D6_BIND_NATIVE_SESSION_COMMON_DIR_MISMATCH`). It checks no origin, does
  not compare the supplied canonical root with the trust `canonical_root`,
  and checks the registry record through `_require_trust_binding`
  (`D6_TRUST_ROTATED`).

`_require_trust_binding` uses `_trust_binding_status`. For a record with
no trust stamp, that function compares the record's `git_common_dir` with
the `.git` directory under the trust `canonical_root`. For a stamped record,
it compares the record's binding digest with the current trust binding.

### OSR-05 — protected evidence locations

`target_milestone` for every OSR-05 row: A13.1 (project-scoped validation
carried).

| Row | source_id | evidence_at_pinned_sha | Binds to | consumer | State | disposition | duplicate_of |
|---|---|---|---|---|---|---|---|
| R05-1 | OSR-05 | `rb` · `protected_roots` | The trust `canonical_root` and `workspace_root` as protected locations, read at use time | `rb` · `_private_path` (via `_Inputs.read`, `_Inputs.verify`, `_write_output`) | partial | Roots come from `review_trust()` in `review_origins.py`, which is not in the read list, so the reader behind it is not decided here. Recorded for this consumer only. | — |
| R05-2 | OSR-05 | `rb` · `_private_path`, constant `SECRET_PARTS` | A fixed protected list: `~/.config`, the top-level system directories (including the macOS `System` and `Library`), a secret-name set that includes the macOS login keychain file, and key-file suffixes | `rb` · `_Inputs.read`, `_Inputs.verify`, `_write_output` (including its `stable_parent` recheck) | still hard-coded | A fixed platform list, not read from configuration. It names macOS layout entries alongside Linux ones. It names no repository or Owner value. | — |
| R05-3 | OSR-05 | `safe-git/preflight.py` · `private_write` (named by the OSR-05 note) | Exclusion of the configured protected roots from private writes | Safe-git private writes | unverified | `.claude/skills/safe-git/preflight.py` is not in the read list | — |
| R05-4 | OSR-05 | `ttw` · `_grant_outside_worktree` | The trust `canonical_root` and `workspace_root` (from `tr` · `load_trust`) as locations a phase-0 grant file may not be in | `ttw` · `load_phase0_grant` | partial | A consumer not recorded in the OSR-05 note. Missing or invalid trust fails closed as an invalid grant. One repository's roots, as in R04-1. | — |

## Bindings seen in the read files but not assigned to OSR-01 to OSR-05

The files read for this part also show the bindings below. None of the
OSR-01 to OSR-05 notes names them, and placing them needs the other OSR
notes' items. They are listed as observed. They are given no OSR item and
no state, and they are **not counted** in the totals above.

| Location | Observed binding | Consumer in the read files |
|---|---|---|
| `lc` · constants `OWNER_APPROVED_RETAIN_RELEASE_RE`, `OWNER_APPROVED_DISCARD_RE` | A literal URL pattern for this repository: issues 289 and 529 for retain release, and any issue for discard (guard label `RETAIN_RELEASE_REFS`) | `lc` · `_parse_owner_approved_retain_release`, `owner_approved_retain_release`, `_parse_owner_approved_discard` |
| `lc` · `_retain_release_re` | The same kind of approval pattern, built from the trust `slug` and `approval_refs.retain_release_issues` (configuration, not a literal) | `lc` · `_parse_release_retain`, `release_retained_records` |
| `ttw` · constant `_AUTHORIZER` | A grant authorizer URL pattern fixed to issue 120 of this repository (guard label `TRIAGE_AUTHORIZER`) | `ttw` · `_grant` |
| [`tools/llmtool/llmtool/github_identity.py`](../../tools/llmtool/llmtool/github_identity.py) · constant `_GITHUB_LOGINS` | Two fixed GitHub logins, the Owner and the AI account (guard label `GITHUB_LOGINS`) | `owner_login`, `ai_login`, `github_identity`; also the guard test. Other consumers are outside the read list. |
| `tr` · `_validate_schema` (`github_actions_app_id` must equal 15368) | The GitHub Actions app identity for CI trust | `tr` · `load_trust` |
| `tr` · `verify_repository`; `lc` · `_run_git`, `_trusted_dispatcher_git` | A Git executable fallback or fixed path at `/usr/bin/git` | Repository identity checks |
| `lc` · `_treeguard_environment`, `_run_approved_lifecycle`, `_bootstrap`; `env` · `_bootstrap_environment` | A fixed `PATH` that puts the Homebrew prefix (`/opt/homebrew/bin`) first | D6 bootstrap and treeguard subprocesses |
| `lc` · constant `LSOF_CANDIDATES` | Fixed `lsof` paths | `lc` · `_resolve_lsof` |

The guard test [`test_owner_literal_guard.py`](../../tools/llmtool/tests/test_owner_literal_guard.py)
· `ALLOWLIST` lists eight allowed lines. Every one of them still matches a
line in the read code, so the guard shows no stale entry for these files.

## Limits

- This part describes only the read files. It makes no claim about code
  elsewhere, about installed artifacts, or about any run.
- Duplicate identity against the historical #396 or #2793 rows is not
  established. `duplicate_of` here links rows within this part only.
- This part does not close A13.0 and does not change any decision.

Gates: exact-head hosted docs check; formal review by codex-reviewer.
