# A13.3 state inventory: per-user state outside a repository

Status: **inventory only. Proposes no code change and no file format.**
Tracking: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793).
Sources: [ROADMAP](../../tools/llmtool/ROADMAP.md) (milestone A13.3), [A13.1 registration and trust design](./a13-1-registration-trust-design.md), and the 12 `tools/llmtool/llmtool/` modules listed below. Facts come only from those read files; anything not established there is marked `UNKNOWN`.

## Later state, 2026-12-22

- **Snapshot date:** this page describes the code of 2026-11-30; most project code came later.
- **Later page:** the [`a13-3-gap-on-main-2793.md`](./a13-3-gap-on-main-2793.md) page in this folder describes main of 2026-12-22 and applies where the two differ.
- **Main change since then:** the one Task store stays shared, and each Task record carries the project it belongs to: a command sees only the Tasks of the selected project, through `task_ids` and `get` of `TaskStore` in `task_store.py` and the rule in `task_project_binding.py`.
- **Entries below:** the entries below that call the Task store global are still right about the place of the files, and no longer about who can read them.

## Scope and reading rules

- **Scope:** every place `llmtool` keeps or reads per-user state outside a repository that the read modules show.
- **Keying:** each entry states whether the path is **project-keyed**, **global** (per-user), or **keyed by something else** (for example `task_id`, `native_session_id`, `executor_task_id`, or `store.root`).
- **A13.3 isolation items:** `tasks`, `leases`, `worktrees`, `logs`, `evidence`, `budgets`, `credentials`.
- **No proposals:** this note records current code behaviour and A13.1 design references only; it proposes no new paths, file formats, or code changes.

## Inventory by module

### `tools/llmtool/llmtool/project_paths.py`

| Function | Path pattern | Keying | A13.3 isolation items | Notes |
| --- | --- | --- | --- | --- |
| `registry_paths` | `<home_dir>/.config/llmtool/trust.json` | Global | `worktrees`, `evidence`, `credentials` | Legacy single-repository trust file (`PurePosixPath`). |
| `registry_paths` | `<home_dir>/.config/llmtool/registry.json` | Global | `tasks`, `worktrees`, `evidence` | Proposed A13.1 project index and `legacy_migration` marker (see [A13.1 design](./a13-1-registration-trust-design.md)). |
| `registry_paths` | `<home_dir>/.config/llmtool/registry.lock` | Global | `leases` | Proposed A13.1 registry writer / legacy-reader lock. |
| `registry_paths` | `<home_dir>/.config/llmtool/projects/<key>/trust.json` | Keyed by project (`project_key`) | `worktrees`, `evidence`, `credentials` | Proposed A13.1 per-project trust and policy; A13.1 states `github_identity` is stored without credentials. |

### `tools/llmtool/llmtool/task_store.py`

| Function / symbol | Path pattern | Keying | A13.3 isolation items | Notes |
| --- | --- | --- | --- | --- |
| `default_root`, `TaskStore.__init__` | `<HOME>/.local/state/llmtool/tasks` (unless `root` is passed) | Global (default) / caller `root` | `tasks`, `leases`, `worktrees`, `evidence`, `budgets` | Default store root is global per user. |
| `TaskStore._name`, `TaskStore._read_raw_at`, `TaskStore._write` | `<store.root>/<task_id>.json` | Keyed by `task_id` | `tasks`, `worktrees`, `evidence`, `budgets` | Holds task state, D6 bindings, completion/remote-test/review/debug evidence, and usage/repair budgets. |
| `TaskStore._update`, `TaskStore.check_external_action`, `TaskStore.release_split_child` | `<store.root>/.<task_id>.json.lock` | Keyed by `task_id` | `leases`, `tasks` | Per-task update lock. |
| `TaskStore._advance_lease_name`, `TaskStore.advance_lease`, `TaskStore._take_advance_lease_exclusive` | `<store.root>/.<task_id>.json.advance.lock` | Keyed by `task_id` | `leases`, `tasks` | Shared/exclusive advance lease sidecar. |
| `TaskStore.direct_dispatch_lease` | `<store.root>/.<task_id>.json.direct-dispatch.lock` | Keyed by `task_id` | `leases`, `tasks`, `worktrees` | Exclusive direct-launch controller lease. |
| `TaskStore.repair_dispatch_lock` | `<store.root>/.<repair_task_id>.json.repair-dispatch.lock` | Keyed by `repair_task_id` | `leases`, `tasks` | Exclusive repair-continuation dispatch lock. |
| `TaskStore.chain_lock` | `<store.root>/.<chain_key>.json.chain.lock` | Keyed by `chain_key` (oldest `task_id`) | `leases`, `tasks`, `budgets` | Continuation chain lock for repair/debug counts. |
| `TaskStore.continues_lock` | `<store.root>/.task-continues.lock` (`CONTINUES_LOCK_NAME`) | Global to `store.root` | `leases`, `tasks` | Store-wide `--continues` lock. |
| `TaskStore._read_worker_availability_at`, `TaskStore._lock_worker_availability`, `TaskStore.record_worker_observation` | `<store.root>/.worker-availability.json`, `<store.root>/.worker-availability.lock` | Global to `store.root` (entries keyed by `(worker_key, layer)`) | `budgets`, `leases` | Persists worker quota/rate-limit observations and route-pause state. |
| `TaskStore._read_d6_journal_at`, `TaskStore._append_d6_journal_at`, `TaskStore._d6_commit` | `<store.root>/.d6-binding-journal.json`, `<store.root>/.claude-d6-binding.lock` | Global to `store.root` (entries keyed by `(d6_sha256, task_id)`) | `leases`, `worktrees` | Enforces one live writer per D6 within a single `store.root` (does not coordinate across separate `TaskStore` roots). |
| `ASSIGNMENTS_NAME`, `ASSIGNMENTS_LOCK_NAME`, `_validate_assignments`, `TaskStore._read_assignments_at`, `TaskStore._write_assignments_at`, `TaskStore._with_assignments` | `<store.root>/.developer-assignments.json`, `<store.root>/.developer-assignments.lock` | Global to `store.root` (entries keyed by `assignment_id`, `d6_task_id`, `pm_session_id`) | `tasks`, `leases`, `worktrees` | Sidecar schema, constants, and locked reader/writer live here (`get_developer_assignments`, `record_developer_assignment`, `claim_developer_assignment`); any callers in unread modules are `UNKNOWN` from read files. |

### `tools/llmtool/llmtool/active_pm_inbox.py`

| Function | Path pattern | Keying | A13.3 isolation items | Notes |
| --- | --- | --- | --- | --- |
| `claude_session_file`, `observe_claude_session`, `claude_session_present` | `<CLAUDE_CONFIG_DIR or resolve_role('pm')['config_dir'] or <HOME>/.claude>/projects/<encoded-cwd>/<native_session_id>.jsonl` | Keyed by `cwd` (encoded) and `native_session_id` under Claude config dir | `logs`, `credentials` | Reads external Claude Code session transcript; `resolve_role` account config lookup details are `UNKNOWN` from read files. |
| `observe_codex_session` | `<CODEX_HOME or <HOME>/.codex>/sessions/.../*-<native_session_id>.jsonl` | Keyed by `CODEX_HOME` and `native_session_id` (verified against `cwd`) | `logs`, `credentials` | Walks Codex sessions tree and verifies `session_meta.payload.cwd == cwd`. |
| `adopt_pm_session` | `<state_root or <HOME>/.local/state/llmtool/pm-runtime>` | Global default / caller `state_root` | `leases`, `tasks` | Uses `pm_runtime._session_state_root`, `pm_runtime.transfer_lock`, `pm_runtime.read_session_fence`, and `pm_runtime.write_session_fence`. |
| `read_inbox`, `peek_inbox`, `wait_inbox`, `ack`, `record_ready_event`, `_reconcile_terminal` | `<store.root>` (via `TaskStore`) | Keyed by `store.root` and `task_id` | `tasks`, `evidence`, `leases` | Delegates to `TaskStatusIndex`, `idle_route_notes`, and `developer_assignment_inbox`; any separate files those helper modules write are `UNKNOWN` from read files. |

### `tools/llmtool/llmtool/pm_runtime.py`

| Function | Path pattern | Keying | A13.3 isolation items | Notes |
| --- | --- | --- | --- | --- |
| `_session_state_root`, `current_binding`, `list_bindings`, `select_binding`, `create_dedicated_pm`, `PMRuntime.open`, `read_history` | `<state_root or <HOME>/.local/state/llmtool/pm-runtime>` | Global (default) / caller `state_root` | `leases`, `tasks`, `logs`, `budgets`, `credentials` | Base directory for PM runtime state. |
| `current_binding`, `select_binding`, `create_dedicated_pm` | `<pm-runtime-root>/current-binding.json` | Global to `pm-runtime-root` | `leases`, `tasks` | Pointer to the current dedicated PM `native_session_id`. |
| `_binding_path`, `current_binding`, `list_bindings`, `create_dedicated_pm`, `PMRuntime._finish` | `<pm-runtime-root>/<native_session_id>.binding.json` | Keyed by `native_session_id` | `leases`, `credentials` | Stores `cwd`, `runtime`, `account`, and `session_started`. |
| `_history_path`, `PMRuntime._history_read`, `PMRuntime._history_write`, `read_history` | `<pm-runtime-root>/pm-<native_session_id>.history.json` | Keyed by PM session (`pm-<native_session_id>`) | `logs`, `budgets` | Bounded turn history (`MAX_HISTORY_TURNS`) and per-turn `usage`. |
| `_runtime_state_path`, `PMRuntime._recent_clean_close`, `PMRuntime._record_clean_close` | `<pm-runtime-root>/pm-<native_session_id>.runtime.json` | Keyed by PM session | `leases` | Records `clean_closed_at` timestamp for liveness checks. |
| `_fence_path`, `write_session_fence`, `read_session_fence`, `refuse_fenced_session` | `<pm-runtime-root>/pm-<native_session_id>.fence.json` | Keyed by PM session | `leases` | Transfer fence preventing reconnection after adoption. |
| `transfer_lock`, `PMRuntime.open` | `<pm-runtime-root>/pm-<native_session_id>.lock` | Keyed by PM session | `leases` | Exclusive `flock` held by the active driver or session adoption. |

`PMRuntime.open` also invokes `github_identity.ai_github_env` and `role_config.resolve_role`; any credential or config paths inside those modules are `UNKNOWN` from read files.

### `tools/llmtool/llmtool/pm_session_liveness.py`

| Function | Path pattern | Keying | A13.3 isolation items | Notes |
| --- | --- | --- | --- | --- |
| `_collect`, `_load_binding`, `_codex_thread_id`, `_lock_evidence` | `<state_root or <HOME>/.local/state/llmtool/pm-runtime>` | Keyed by `native_session_id` / PM session | `leases` | Reads binding, runtime state, and lock via `pm_runtime`. |
| `_claude_config_dirs`, `_registry_evidence`, `_registry_entry_evidence`, `_transcript_evidence` | `<config_dir>/sessions/*.json`, `<config_dir>/projects/<encoded-cwd>/<native_session_id>.jsonl` | Keyed by `config_dir` (and `cwd` for transcripts) | `leases`, `logs`, `credentials` | Scans `user_config_path(home)` (exact path `UNKNOWN` from read files), `pm_runtime.claude_config_dir`, `CLAUDE_CONFIG_DIR`, and `<HOME>/.claude`. |

### `tools/llmtool/llmtool/skill_ledger.py`

| Function | Path pattern | Keying | A13.3 isolation items | Notes |
| --- | --- | --- | --- | --- |
| `_path`, `verify_chain` | `<HOME>/.local/state/llmtool/skill-ledger.jsonl` | Global (entries carry `task_id`, `run_id`, `session_id`, `repo`, `head`) | `evidence` | Hash-chained ledger for `DISPATCH_PIN`, `CARD_PREPARED`, `CONTROLLER_DELIVERED`, and `NOT_DELIVERED`. |
| `_anchor_path`, `_read_anchor`, `_write_anchor` | `<HOME>/.local/state/llmtool/skill-ledger.jsonl.head` (temp `.head.<hex>.tmp`) | Global | `evidence` | Chain head anchor and pending append intent. |
| `_locked` | `<HOME>/.local/state/llmtool/skill-ledger.jsonl.lock` | Global | `leases` | Untimed exclusive `flock`. |

### `tools/llmtool/llmtool/diagnostics_settings.py`

| Function | Path pattern | Keying | A13.3 isolation items | Notes |
| --- | --- | --- | --- | --- |
| `resolve_diagnostics_home` | `LLMTOOL_HOME` env var; else `win32`: `<LOCALAPPDATA>/llmtool`; `linux*`: `<XDG_STATE_HOME>/llmtool` or `<home>/.local/state/llmtool`; `darwin`: `<home>/Library/Application Support/llmtool` | Global | `logs` | Pure location resolution; creates no store. |
| `resolve_diagnostics_settings` | Reads `user_config_path(home)` (exact path in `config.py` is `UNKNOWN`) | Global | `logs`, `budgets` | Reads `diagnostics` retention/size limits (`max_runs`, `max_total_bytes`, `max_age_days`, `max_run_bytes`). |

### `tools/llmtool/llmtool/gw_agent_sessions.py`

| Function | Path pattern | Keying | A13.3 isolation items | Notes |
| --- | --- | --- | --- | --- |
| `classify_homes`, `sweep`, `_remove_home`, `_orphan_newest_mtime` | `<store.root.parent>/<gw-agent-sessions-dir>/<executor_task_id>` (uses `_SESSION_HOME_PARENT_DIR` from `developer_routes.gw_agent`; exact literal string `UNKNOWN` from read files) | Keyed by `store.root.parent` and `executor_task_id` | `leases`, `logs`, `worktrees`, `credentials`, `budgets` | Holds `_SESSION_LOCK_FILE` (literal name `UNKNOWN`), `sessions/<session_id>/history.json`, `sessions/<session_id>/meta.json`, `history.json`, and `meta.json`. |

### `tools/llmtool/llmtool/review_dispatch.py`

| Function | Path pattern | Keying | A13.3 isolation items | Notes |
| --- | --- | --- | --- | --- |
| `_write_refusal_receipt`, `_refusal_receipt_path`, `read_refusal_receipt`, `mark_refusal_rerun` | `<store.root.parent>/review-refusals/<task_id>-<head>-<version>.json` (`_REVIEW_REFUSALS_DIR`) | Keyed by `store.root.parent` and `(task_id, head, version)` | `evidence`, `logs` | Private refusal receipts, pruned to 64 files (`_RECEIPT_PRUNE_LIMIT`). |
| `_verdict_post_dir`, `_verdict_post_name`, `_acquire_post_lock`, `_read_receipt`, `_write_receipt` | `<store.root.parent>/review-verdict-posts/<task_id>-<reviewer_task>.json`, `<store.root.parent>/review-verdict-posts/<task_id>-<reviewer_task>.lock` (`_VERDICT_POSTS_DIR`) | Keyed by `store.root.parent` and `(task_id, reviewer_task)` | `leases`, `evidence` | Exclusive post lock and durable verdict-post receipt. |
| `_create_d6`, `_bind_d6` | Invokes `scripts/d6_worktree_lifecycle.py` with `--repo-root` and `--task-id` | Keyed by `task_id` and `repo_root` (exact external D6 path `UNKNOWN`) | `worktrees`, `leases` | Reviewer D6 creation/binding; `d6_worktree_lifecycle.py` is not in read files. Debug D6 creation is not in `review_dispatch.py` (`UNKNOWN` from read files). |
| `_dispatch_agy` | `tempfile.mkdtemp(prefix='llmtool-agy-reviewer-')/agy.log` | Ephemeral per-run temp dir | `logs` | Removed in `finally`; passes `HOME` (`os.path.expanduser('~')`) to `agy`. |

### `tools/llmtool/llmtool/source_freshness.py`

| Function | Path pattern | Keying | A13.3 isolation items | Notes |
| --- | --- | --- | --- | --- |
| `pin_path`, `read_pin` | `<HOME>/.local/state/llmtool/approved-install.json` | Global | `evidence` | Per-user approved source SHA pin. |

### `tools/llmtool/llmtool/owner_inbox_cli.py`

| Function | Path pattern | Keying | A13.3 isolation items | Notes |
| --- | --- | --- | --- | --- |
| `_default_path`, `_add_path` | `<HOME>/.local/state/llmtool/owner-instruction-inbox/inbox.json` (unless `--path` is passed) | Global | `tasks`, `leases` | Local Owner instruction inbox; internal lock/state mechanics in `owner_instruction_inbox.py` are `UNKNOWN` from read files. |

### `tools/llmtool/llmtool/board_check_part1.py`

| Function | Path pattern | Keying | A13.3 isolation items | Notes |
| --- | --- | --- | --- | --- |
| `default_ledger_path`, `BoardLedger.__init__`, `BoardLedger.locked` | `<HOME>/.local/state/llmtool/board-ledger.json`, `<ledger_path>.lock` (unless `path` is passed) | Global (claims keyed by `row` and `task_id`) | `leases`, `tasks` | Cooperative claim ledger for `pm-board` reconciliation. |

## Invariants to keep

- **One writer per D6 (within a `TaskStore` root):** `TaskStore._d6_commit` and `.d6-binding-journal.json` / `.claude-d6-binding.lock` enforce that at most one live Task within the same `store.root` holds a given `executor_task_id` (D6 worktree) at a time; separate `TaskStore` roots are not coordinated by this code.
- **No cross-project evidence:** as established in [A13.1 design](./a13-1-registration-trust-design.md), every path, repository, Task, worktree record, and evidence item used by a project-scoped operation must belong to that selected project; equal issue or branch numbers across projects must not collide or satisfy another project's checks.
- **Explicit project selection:** no default project and no inference from `cwd`, origin URL, slug, or environment, even when only one project is registered.
- **No cross-project credential or identity leakage:** project-scoped operations must verify `github_identity` and `repository_identity` per project and never fall back to legacy `trust.json` or another project's configuration.
- **Fail closed on unsafe, unreadable, or ambiguous state:** symlink walks (`O_NOFOLLOW`), owner-only permissions (`0700` dirs / `0600` files), SHA-256 digests, and bounded lock waits must refuse rather than guess or fall back when state is missing, corrupt, or contested.
- **Append-only and monotonic state transitions:** `dispatch_audit`, `skill-ledger.jsonl`, `completion_event_tombstones`, and `pm-runtime` transfer fences must never be silently rewritten or replayed across sessions or projects.

## Open questions

- **Project scoping of `TaskStore` and its siblings:** `TaskStore.default_root` (`~/.local/state/llmtool/tasks`) and its sibling directories (`review-refusals`, `review-verdict-posts`, `gw-agent-sessions`) are currently global per user (or keyed only by `store.root`); how they will be partitioned or filtered by `project_id` under A13.3 is open.
- **Global singletons under concurrent projects:** `pm-runtime/current-binding.json`, `skill-ledger.jsonl`, `board-ledger.json`, `owner-instruction-inbox/inbox.json`, `diagnostics` (`resolve_diagnostics_home`), and `approved-install.json` are currently global per user; whether each stays global (with project-bound records) or becomes project-scoped is open.
- **Shared-worker availability and budgets:** `.worker-availability.json` is global to `store.root` and keyed by `(worker_key, layer)`; how shared-worker quota/rate-limit observations and route pauses interact with per-project budgets and controlled scheduling in A13.3 is open.
- **D6 and Debug worktree isolation and cross-root enforcement:** `review_dispatch._create_d6` delegates to `scripts/d6_worktree_lifecycle.py` and Debug D6 creation is not in the read files; how D6 worktree paths, branch names, and `gw-agent-sessions` homes avoid collisions across projects with identical issue or task numbers is `UNKNOWN` from the read files, and how one-writer-per-D6 enforcement would work across separate `TaskStore` roots or projects (since `TaskStore._d6_commit` locks and scans only its own `store.root`) is open for A13.3.
- **External CLI session stores:** `active_pm_inbox` and `pm_session_liveness` read external `~/.claude` (`CLAUDE_CONFIG_DIR`) and `~/.codex` (`CODEX_HOME`) stores keyed by `cwd` and `native_session_id`; how multiple concurrent projects sharing a user account or provider profile isolate session transcripts and registries is open.
