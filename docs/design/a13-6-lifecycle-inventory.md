# A13.6 Lifecycle Inventory: Installed Artifact vs. Per-User Data

Status: **inventory only. Proposes no code change and no file format.**
Tracking: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793).
Sources: [ROADMAP](../../tools/llmtool/ROADMAP.md) (milestone A13.6), [A13.3 state inventory](./a13-3-state-inventory.md), [A13.4 packaging resources design](./a13-4-packaging-resources-design.md), `tools/llmtool/llmtool/config.py`, `tools/llmtool/llmtool/config_override.py`, `tools/llmtool/llmtool/project_paths.py`, `tools/llmtool/llmtool/project_trust_schema.py`, and `tools/llmtool/llmtool/user_config_paths.py`. Facts come only from those read files; anything not established there is marked `UNKNOWN`. Code references name file and function only, without line anchors.

## Later state, 2026-12-22

- This page lists what existed before the lifecycle commands were built; the commands below came on 2026-12-19 and 2026-12-20.
- `llmtool lifecycle` (`lifecycle_cli.py`) has four actions: `inventory` lists the user settings files with state and schema version, `backup` makes a set of copies with a manifest, `check` tests such a set, and `restore` puts one back after it has made a new backup of the present files (pull requests 4589, 4596, 4600, 4604 and 4609).
- `llmtool uninstall-report` (`uninstall_report.py`) lists the standard folders and the user settings files and deletes nothing (pull requests 4584, 4599 and 4661).
- The schema version of the user settings files, `UNKNOWN` in the tables and in the open questions below, is now shown by the inventory for each file that has one.
- A backup set holds the user settings files only: it holds no Task records, no other files of the state folder and no project's own settings folder, so a restore does not bring those back.

Where it differs from the text below, the section applies.

## 1. Installed artifact vs. per-user data

Per [A13.4 packaging resources design](./a13-4-packaging-resources-design.md) and [ROADMAP](../../tools/llmtool/ROADMAP.md) (A13.4, A13.6), the Python core (`llmtool*` packages) is retained for the npm distribution. The exact npm package file layout, launcher wrapper files, and checksum/provenance artifact paths are `UNKNOWN` from the read files.

### Installed artifact contents (from read files)

| Item | Current declaration / lookup (file · function) | Status in read files |
| --- | --- | --- |
| Python core packages (`llmtool*`) | Included in `pyproject.toml` (per A13.4 design) | Declared; retained for npm distribution |
| Default worker dispatch policy (`worker-dispatch.json`) | Declared under `[tool.setuptools.data-files]`; read by `worker_dispatch.py` · `_policy_path()`, `_policy_candidates()` (source sibling, package sibling, or `Path(sysconfig.get_path('data')) / 'llmtool' / 'worker-dispatch.json'`) | Declared in `pyproject.toml`; A13.4 proposes shipping it as a read-only default or template, never embedding Owner-specific accounts, models, repository values, task IDs, or credentials |
| Developer routes config (`developer-routes.json`) | Read by `developer_routes/__init__.py` · `load_route_config()`, `role_timeout()`, `remote_test_timeout()` via `Path(__file__).resolve().parents[2] / 'developer-routes.json'` | Not declared in `pyproject.toml`; A13.4 proposes declaring an installed location or generating it per user during onboarding |
| D6 worktree lifecycle helper (`scripts/d6_worktree_lifecycle.py`) | Invoked by `review_dispatch.py` · `_create_d6()`, `_bind_d6()` and `high_debug.py` · `_create_d6()` via `Path(__file__).resolve().parents[1] / 'scripts' / 'd6_worktree_lifecycle.py'` | Not declared in `pyproject.toml` (outside `llmtool*`); A13.4 proposes shipping as package data or replacing with an installed entry point |
| Claude background dispatch helper (`scripts/claude_bg_dispatch.py`) | Invoked by `review_dispatch.py` · `_dispatch()` via `Path(__file__).resolve().parents[1] / 'scripts' / 'claude_bg_dispatch.py'` | Not declared in `pyproject.toml` (outside `llmtool*`); A13.4 proposes shipping as package data or replacing with an installed entry point |
| npm launcher / wrapper / provenance files | `UNKNOWN` | `UNKNOWN` from the read files |

### Per-user data categories

Per-user data lives outside the installed artifact and outside any target repository (except the optional project-local `.llmtool.yaml` read from `cwd` in `config.py` · `_config_view()`). Under [ROADMAP](../../tools/llmtool/ROADMAP.md) A13.6, uninstall must preserve project and user data by default.

- **Configuration:** user config directory (`user_config_paths.py` · `user_config_dir()`) and `config.yaml` (`config.py` · `user_config_path()`).
- **Routes / policy overrides:** `<user_config_dir>/<resource_name>` resolved before shipped defaults (`config_override.py` · `resolve_config_resource()`).
- **Registry and project trust:** `trust.json`, `registry.json`, `registry.lock`, and `projects/<key>/trust.json` (`project_paths.py` · `registry_paths()`).
- **Consents:** no dedicated consent file is defined in the read files (`UNKNOWN`). [ROADMAP](../../tools/llmtool/ROADMAP.md) A13 onboarding requires explicit user confirmation of proposed configuration, and A13.4 proposes materializing an all-paused policy that the user explicitly edits.
- **Install record:** `approved-install.json` (`source_freshness.py` · `pin_path()`, `read_pin()`, cited in A13.3/A13.4) records a per-user approved source SHA pin. Whether installed-artifact mode uses a new per-user install/provenance record is `UNKNOWN` (open in A13.4).
- **Runtime and orchestration state:** task store, locks, availability, D6 binding journal, assignments, PM runtime, skill ledger, diagnostics, `gw-agent` sessions, review refusals/verdicts, owner inbox, board ledger, and external CLI session stores (inventoried in [A13.3 state inventory](./a13-3-state-inventory.md)).

## 2. Per-user items inventory

### Configuration, overrides, registry, and trust (direct code reads)

| Item | Source (file · function) | Path pattern | `schema_version` status | Default uninstall treatment |
| --- | --- | --- | --- | --- |
| User config directory | `user_config_paths.py` · `user_config_dir()`; `config_override.py` · `_resolve_user_config_dir()` | `posixpath.join(env['XDG_CONFIG_HOME'], 'llmtool')` (the `llmtool` subdirectory) if set and an absolute POSIX path, else `posixpath.join(home, '.config/llmtool')`; a set relative or empty value is refused with `CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE` | N/A (directory) | Preserve by default |
| User YAML configuration | `config.py` · `user_config_path()`, `_read_yaml()`, `_apply_user()`, `save_config()`, `init_config()` | `config.yaml` inside `user_config_dir` (`user_config_paths.py` · `user_config_dir()`): the `llmtool` subdirectory of an absolute `env['XDG_CONFIG_HOME']`, else `posixpath.join(home, '.config/llmtool')` | None (no `schema_version` key; `_apply_user()` permits only `providers`, `generation`, `active_provider`, `diagnostics`, `codex_direct`, `repository`, `pm_runtime`, `accounts`, `roles`) | Preserve by default |
| Per-user config/routes/policy override | `config_override.py` · `resolve_config_resource()`, `_check_user_override()` | `<user_config_dir(env, home)>/<resource_name>` (e.g. `developer-routes.json` or `worker-dispatch.json` per A13.4) | `UNKNOWN` from read files (`developer_routes/__init__.py` and `worker_dispatch.py` are not in read files) | Preserve by default |
| Legacy single-repo trust file | `project_paths.py` · `registry_paths()` | `PurePosixPath(home_dir) / '.config/llmtool/trust.json'` | `UNKNOWN` from read files (`trust.py` is not in read files; `project_trust_schema.py` · `_build_legacy_view()` constructs a view from a project trust mapping and does not establish the legacy file's contents) | Preserve by default |
| Project registry index | `project_paths.py` · `registry_paths()` | `PurePosixPath(home_dir) / '.config/llmtool/registry.json'` | `UNKNOWN` | Preserve by default |
| Project registry lock | `project_paths.py` · `registry_paths()` | `PurePosixPath(home_dir) / '.config/llmtool/registry.lock'` | `UNKNOWN` (lock file) | Preserve by default (`UNKNOWN` if inactive lock cleanup applies) |
| Per-project trust file | `project_paths.py` · `registry_paths()`; `project_trust_schema.py` · `validate_project_trust()` | `PurePosixPath(home_dir) / '.config/llmtool/projects' / check_key(key) / 'trust.json'` | Carries `schema_version` (must be `int` equal to `1`, else `TRUST_SCHEMA_VERSION_UNSUPPORTED`) | Preserve by default |

Note: `config.py` · `_config_view()` also reads `(Path.cwd() if cwd is None else Path(cwd)) / '.llmtool.yaml'`. That file is repository/working-directory-scoped rather than per-user outside a repository, and carries no `schema_version` (`_apply_project()` permits only `providers` and `generation`).

### Per-user state, ledgers, and external CLI stores (from [A13.3 state inventory](./a13-3-state-inventory.md))

Because the underlying state modules are not in the read scope, `schema_version` status for every item below is `UNKNOWN` from the read files.

| Item | Source (file · function) | Path pattern | `schema_version` status | Default uninstall treatment |
| --- | --- | --- | --- | --- |
| Task store root | `task_store.py` · `default_root()`, `TaskStore.__init__()` | `<HOME>/.local/state/llmtool/tasks` (unless `root` is passed) | `UNKNOWN` | Preserve by default |
| Task records | `task_store.py` · `TaskStore._name()`, `TaskStore._read_raw_at()`, `TaskStore._write()` | `<store.root>/<task_id>.json` | `UNKNOWN` | Preserve by default |
| Task update, advance, dispatch, repair, chain, and continues locks | `task_store.py` · `TaskStore._update()`, `TaskStore.advance_lease()`, `TaskStore.direct_dispatch_lease()`, `TaskStore.repair_dispatch_lock()`, `TaskStore.chain_lock()`, `TaskStore.continues_lock()` | `<store.root>/.<task_id>.json.lock`, `.<task_id>.json.advance.lock`, `.<task_id>.json.direct-dispatch.lock`, `.<repair_task_id>.json.repair-dispatch.lock`, `.<chain_key>.json.chain.lock`, `.task-continues.lock` | `UNKNOWN` (lock files) | Preserve by default under `<store.root>` (`UNKNOWN` if inactive lock cleanup applies) |
| Worker availability and lock | `task_store.py` · `TaskStore._read_worker_availability_at()`, `TaskStore._lock_worker_availability()`, `TaskStore.record_worker_observation()` | `<store.root>/.worker-availability.json`, `<store.root>/.worker-availability.lock` | `UNKNOWN` | Preserve by default |
| D6 binding journal and lock | `task_store.py` · `TaskStore._read_d6_journal_at()`, `TaskStore._append_d6_journal_at()`, `TaskStore._d6_commit()` | `<store.root>/.d6-binding-journal.json`, `<store.root>/.claude-d6-binding.lock` | `UNKNOWN` | Preserve by default |
| Developer assignments sidecar and lock | `task_store.py` · `_validate_assignments()`, `TaskStore._read_assignments_at()`, `TaskStore._write_assignments_at()`, `TaskStore._with_assignments()` | `<store.root>/.developer-assignments.json`, `<store.root>/.developer-assignments.lock` | `UNKNOWN` | Preserve by default |
| PM runtime root | `pm_runtime.py` · `_session_state_root()`, `PMRuntime.open()`, `read_history()` | `<state_root or <HOME>/.local/state/llmtool/pm-runtime>` | `UNKNOWN` | Preserve by default |
| PM current binding pointer | `pm_runtime.py` · `current_binding()`, `select_binding()`, `create_dedicated_pm()` | `<pm-runtime-root>/current-binding.json` | `UNKNOWN` | Preserve by default |
| PM session binding, history, runtime state, fence, and lock | `pm_runtime.py` · `_binding_path()`, `_history_path()`, `_runtime_state_path()`, `_fence_path()`, `transfer_lock()` | `<pm-runtime-root>/<native_session_id>.binding.json`, `pm-<native_session_id>.history.json`, `pm-<native_session_id>.runtime.json`, `pm-<native_session_id>.fence.json`, `pm-<native_session_id>.lock` | `UNKNOWN` | Preserve by default |
| Skill delivery ledger, anchor, and lock | `skill_ledger.py` · `_path()`, `verify_chain()`, `_anchor_path()`, `_locked()` | `<HOME>/.local/state/llmtool/skill-ledger.jsonl`, `skill-ledger.jsonl.head`, `skill-ledger.jsonl.lock` | `UNKNOWN` | Preserve by default |
| Diagnostics home | `diagnostics_settings.py` · `resolve_diagnostics_home()` | `LLMTOOL_HOME`; else `win32`: `<LOCALAPPDATA>/llmtool`; `linux*`: `<XDG_STATE_HOME>/llmtool` or `<home>/.local/state/llmtool`; `darwin`: `<home>/Library/Application Support/llmtool` | `UNKNOWN` | Preserve by default |
| `gw-agent` session homes | `gw_agent_sessions.py` · `classify_homes()`, `sweep()`, `_remove_home()` | `<store.root.parent>/<gw-agent-sessions-dir>/<executor_task_id>` (holds `sessions/<session_id>/history.json`, `meta.json`, `history.json`, `meta.json`, and lock file; exact dir/lock literals `UNKNOWN`) | `UNKNOWN` | Preserve by default |
| Review refusal receipts | `review_dispatch.py` · `_write_refusal_receipt()`, `_refusal_receipt_path()`, `read_refusal_receipt()` | `<store.root.parent>/review-refusals/<task_id>-<head>-<version>.json` | `UNKNOWN` | Preserve by default |
| Review verdict-post receipts and locks | `review_dispatch.py` · `_verdict_post_dir()`, `_verdict_post_name()`, `_acquire_post_lock()`, `_write_receipt()` | `<store.root.parent>/review-verdict-posts/<task_id>-<reviewer_task>.json`, `<task_id>-<reviewer_task>.lock` | `UNKNOWN` | Preserve by default |
| AGY reviewer log dir | `review_dispatch.py` · `_dispatch_agy()` | `tempfile.mkdtemp(prefix='llmtool-agy-reviewer-')/agy.log` | `UNKNOWN` | Ephemeral per-run temp dir (removed in `finally`) |
| Approved install pin | `source_freshness.py` · `pin_path()`, `read_pin()` | `<HOME>/.local/state/llmtool/approved-install.json` | `UNKNOWN` | Preserve by default |
| Owner instruction inbox | `owner_inbox_cli.py` · `_default_path()`, `_add_path()` | `<HOME>/.local/state/llmtool/owner-instruction-inbox/inbox.json` (unless `--path` is passed) | `UNKNOWN` | Preserve by default |
| Board check ledger and lock | `board_check_part1.py` · `default_ledger_path()`, `BoardLedger.__init__()`, `BoardLedger.locked()` | `<HOME>/.local/state/llmtool/board-ledger.json`, `<ledger_path>.lock` (unless `path` is passed) | `UNKNOWN` | Preserve by default |
| External Claude Code sessions | `active_pm_inbox.py` · `claude_session_file()`, `observe_claude_session()`; `pm_session_liveness.py` · `_claude_config_dirs()` | `<CLAUDE_CONFIG_DIR or resolve_role('pm')['config_dir'] or <HOME>/.claude>/projects/<encoded-cwd>/<native_session_id>.jsonl` and `<config_dir>/sessions/*.json` | `UNKNOWN` | Preserve by default (owned by external Claude CLI) |
| External Codex sessions | `active_pm_inbox.py` · `observe_codex_session()` | `<CODEX_HOME or <HOME>/.codex>/sessions/.../*-<native_session_id>.jsonl` | `UNKNOWN` | Preserve by default (owned by external Codex CLI) |

## 3. Update and rollback risks

1. **Strict unversioned YAML loader in `config.py`:** `config.py` · `_apply_user()`, `_fields()`, `_validate_pm_runtime()`, `_validate_provider()`, and `_validate()` reject any unknown or unsupported key (`forbidden or unsupported field`). Because `config.yaml` has no `schema_version`, an update that renames or removes a key refuses an older `config.yaml`, and a rollback to an older version refuses a `config.yaml` containing newly added keys. In addition, `config.py` · `repository_config()` rejects any `config.yaml` still containing `"repository"` with `RepositoryConfigError("TRUST_LEGACY_REPOSITORY_CONFIG")`.
2. **Strict exact-key and `schema_version == 1` check in `project_trust_schema.py`:** `project_trust_schema.py` · `validate_project_trust()` enforces `schema_version == 1` (`TRUST_SCHEMA_VERSION_UNSUPPORTED`) and `trust._exact(...)` on top-level and nested mappings (`TRUST_SCHEMA_INVALID`). Any schema bump without compatible migration breaks older trust files on update, and any v2 trust file breaks on rollback to a v1 binary.
3. **Fail-closed user overrides in `config_override.py`:** `config_override.py` · `resolve_config_resource()` and `_check_user_override()` never fall back to the shipped default when a user override file exists and fails validation (`USER_OVERRIDE_INVALID`), and [A13.4](./a13-4-packaging-resources-design.md) keeps `load_route_config()` (`ROUTE_CONFIG_INVALID`) and `_parse_policy()` strict. An older per-user `developer-routes.json` or `worker-dispatch.json` override that does not match an updated schema—or a newer override after rollback—causes a hard refusal rather than falling back to the packaged default.
4. **Policy ambiguity across shipped and override/sibling copies:** [A13.4](./a13-4-packaging-resources-design.md) notes `worker_dispatch.py` · `evaluate()` returns `WORKER_POLICY_AMBIGUOUS` when existing candidate policy files disagree; if an update replaces the shipped default while another candidate copy exists with different content, dispatch can refuse depending on candidate precedence.
5. **Split config-directory resolution (`XDG_CONFIG_HOME` vs. hardcoded `.config/llmtool`):** `user_config_paths.py` · `user_config_dir()` and `config_override.py` · `_resolve_user_config_dir()` honor `XDG_CONFIG_HOME` (and fail closed if relative/empty), and since pull request 4621 `config.py` · `user_config_path()` builds `config.yaml` inside `user_config_dir`, so it follows it too; only `project_paths.py` · `registry_paths()` still builds its paths under `.config/llmtool` in the home. Updates or user environments that set `XDG_CONFIG_HOME` can still split `registry.json` and `trust.json` from `config.yaml` and the overrides.
6. **Source freshness and `approved-install.json` on update/rollback:** [A13.4](./a13-4-packaging-resources-design.md) notes `source_freshness.py` · `require_fresh_source()` currently requires a Git checkout and fails closed (`UNKNOWN` / `LLMTOOL_SOURCE_UNKNOWN`) without one. Once installed-artifact mode exists, whether `approved-install.json` (`pin_path()`, `read_pin()`) blocks an updated or rolled-back artifact until re-pinned is `UNKNOWN`.
7. **Monotonic / hash-chained state on rollback:** `skill-ledger.jsonl` (hash-chained with `.head`), `pm-runtime` transfer fences, and task/dispute/tombstone state are append-only or monotonic ([A13.3](./a13-3-state-inventory.md)); rolling back the installed package does not revert state files, risking incompatibility if newer entries were written.

## Invariants

- **Preserve user and project data on uninstall:** Under [ROADMAP](../../tools/llmtool/ROADMAP.md) A13.6, uninstalling an npm-installed `llmtool` preserves per-user configuration, overrides, registry, project trust, and state by default.
- **No Owner-specific data in the distributed artifact:** As established in [A13.4](./a13-4-packaging-resources-design.md), the packaged artifact must not contain Owner-specific paths, accounts, models, repository values, task IDs, or credentials.
- **Fail closed on invalid, oversize, or ambiguous config/trust (and symlinked overrides / broken config symlinks):** `config.py` · `_read_yaml()` refuses invalid, oversize, non-regular, or broken-symlink YAML files (while following symlinks to regular files), `config_override.py` · `_check_user_override()` refuses invalid, oversize, or symlinked user overrides rather than falling back to shipped defaults, and `project_trust_schema.py` · `validate_project_trust()` strictly rejects invalid or unsupported-version trust mappings.
- **Strict schema enforcement remains intact:** Packaging, update, and rollback must not weaken `_fields()`, `validate_project_trust()`, `load_route_config()`, or `_parse_policy()`.
- **External CLI stores remain independent:** `~/.claude` and `~/.codex` session directories belong to their respective CLIs and must not be modified or removed by `llmtool` lifecycle operations.

## Open questions

- **Uninstall scope for lock and ephemeral files:** Which `.lock` sidecars (in `TaskStore`, `registry.lock`, `pm-runtime`, `skill-ledger.jsonl.lock`, `review-verdict-posts`, `board-ledger.json.lock`) and cache/temp artifacts are preserved versus cleaned on uninstall is `UNKNOWN`.
- **`schema_version` of uninspected state, legacy trust, and override files:** Whether legacy `trust.json`, `registry.json`, `developer-routes.json`, `worker-dispatch.json`, `approved-install.json`, `TaskStore` records, `pm-runtime` files, `skill-ledger.jsonl`, `gw-agent` sessions, and ledgers carry a `schema_version` field is `UNKNOWN` from the read files.
- **Install record and consent storage:** Where an npm-installed artifact's version/provenance record (A13.4 §7) and any onboarding consent records live, and whether `approved-install.json` is reused or replaced in installed-artifact mode, is `UNKNOWN`.
- **Migration and rollback strategy for strict loaders:** How `config.yaml` (no `schema_version`), `projects/<key>/trust.json` (`schema_version == 1`), and user overrides (`developer-routes.json`, `worker-dispatch.json`) will support compatible state migration and rollback (A13.6) without violating fail-closed validation is open.
- **Reconciling `XDG_CONFIG_HOME`:** Whether `project_paths.py` · `registry_paths()` will align with `user_config_paths.py` · `user_config_dir()` (and how existing `~/.config/llmtool` files would be migrated if `XDG_CONFIG_HOME` is set) is open.
