# A13.3 keying options: project scoping of per-user state

Status: **options only. This note makes no choice, proposes no code change and proposes no file format.**
Tracking: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793).
Sources: [A13.3 state inventory](./a13-3-state-inventory.md), [A13.1 registration and trust design](./a13-1-registration-trust-design.md), [ROADMAP](../../tools/llmtool/ROADMAP.md) (milestone A13.3), and the read modules `tools/llmtool/llmtool/project_paths.py`, `tools/llmtool/llmtool/project_selection.py` and `tools/llmtool/llmtool/task_store.py`.

## 1. Reading rules

- Every entry below is a row of `docs/design/a13-3-state-inventory.md` that is marked **Global** or **keyed by something else** and carries at least one of `tasks`, `leases`, `worktrees`, `evidence` or `budgets`.
- Rows marked **keyed by project** are outside this note. Rows that carry only `logs` and/or `credentials` are also outside this note; the inventory still records them, but the goal for this note names only the five items above.
- The inventory row is the source for modules that were not read in this task. For those modules this note repeats the inventory's function names and path patterns; it does not claim a fresh code reading.
- **Keying by project** means the path, record or lock used by an operation is a function of an **explicitly selected project key**, and the operation refuses when no key is selected. The A13.1 key is the value accepted by `project_paths.registry_paths` through `llmtool.project_key.check_key` (A13.1 section 2.1), and selection is checked by `project_selection.check_project_selection` (A13.1 section 2.5).
- **Option A** and **Option B** are conceptual alternatives, not recommendations. This note does not choose between them. No option names a concrete new path, key, field or file format; the notes say only what kind of change the option would require.
- **Migration cost** means the work needed to move or bind existing per-user state without losing evidence and without silently reassigning it to a project. Record counts and effort are `UNKNOWN` unless a read file states them.
- Anything not established by the read files is marked `UNKNOWN`.

### 1.1 The invariant bundle

Every entry below must keep all three concurrency invariants, even where the entry-specific text stresses only one:

1. **One writer per D6.** The inventory records that `TaskStore._d6_commit` and the D6 journal enforce at most one live writer per D6 **within one `store.root`**, and that separate roots are not coordinated by that code.
2. **No cross-project evidence.** A path, repository, Task, worktree record or evidence item used by a project-scoped operation must belong to the selected project; equal issue or branch numbers must not satisfy another project's checks (A13.1 section 2.5).
3. **Explicit selection with no default project.** No project is inferred from `cwd`, origin URL, slug, environment or "only one project is registered" (A13.1 section 2.5; `check_project_selection` refuses a missing key with `PROJECT_SELECTION_REQUIRED`).

The inventory also records the related invariants to keep: fail closed on unsafe or ambiguous state, append-only/monotonic state, and no cross-project credential or identity leakage. Each entry's **Invariant** line names the bundle plus the requirement most at risk for that entry.

## 2. Qualifying inventory entries

| ID | Inventory file and function | Inventory keying | Items |
| --- | --- | --- | --- |
| P1 | `project_paths.py`: `registry_paths` | Global | worktrees, evidence, credentials |
| P2 | `project_paths.py`: `registry_paths` | Global | tasks, worktrees, evidence |
| P3 | `project_paths.py`: `registry_paths` | Global | leases |
| T1 | `task_store.py`: `default_root`, `TaskStore.__init__` | Global default / caller `root` | tasks, leases, worktrees, evidence, budgets |
| T2 | `task_store.py`: `TaskStore._name`, `TaskStore._read_raw_at`, `TaskStore._write` | `task_id` | tasks, worktrees, evidence, budgets |
| T3 | `task_store.py`: `TaskStore._update`, `TaskStore.check_external_action`, `TaskStore.release_split_child` | `task_id` | leases, tasks |
| T4 | `task_store.py`: `TaskStore._advance_lease_name`, `TaskStore.advance_lease`, `TaskStore._take_advance_lease_exclusive` | `task_id` | leases, tasks |
| T5 | `task_store.py`: `TaskStore.direct_dispatch_lease` | `task_id` | leases, tasks, worktrees |
| T6 | `task_store.py`: `TaskStore.repair_dispatch_lock` | `repair_task_id` | leases, tasks |
| T7 | `task_store.py`: `TaskStore.chain_lock` | `chain_key` (oldest `task_id`) | leases, tasks, budgets |
| T8 | `task_store.py`: `TaskStore.continues_lock` | Global to `store.root` | leases, tasks |
| T9 | `task_store.py`: `_read_worker_availability_at`, `_lock_worker_availability`, `record_worker_observation` | Global to `store.root` (entries by `(worker_key, layer)`) | budgets, leases |
| T10 | `task_store.py`: `_read_d6_journal_at`, `_append_d6_journal_at`, `_d6_commit` | Global to `store.root` (entries by `(d6_sha256, task_id)`) | leases, worktrees |
| T11 | `task_store.py`: `ASSIGNMENTS_NAME`, `ASSIGNMENTS_LOCK_NAME`, `_validate_assignments`, `_read_assignments_at`, `_write_assignments_at`, `_with_assignments` | Global to `store.root` (entries by assignment, D6 and PM session) | tasks, leases, worktrees |
| A1 | `active_pm_inbox.py`: `adopt_pm_session` | Global default / caller `state_root` | leases, tasks |
| A2 | `active_pm_inbox.py`: `read_inbox`, `peek_inbox`, `wait_inbox`, `ack`, `record_ready_event`, `_reconcile_terminal` | `store.root` and `task_id` | tasks, evidence, leases |
| R1 | `pm_runtime.py`: `_session_state_root`, `current_binding`, `list_bindings`, `select_binding`, `create_dedicated_pm`, `PMRuntime.open`, `read_history` | Global default / caller `state_root` | leases, tasks, logs, budgets, credentials |
| R2 | `pm_runtime.py`: `current_binding`, `select_binding`, `create_dedicated_pm` | Global to `pm-runtime-root` | leases, tasks |
| R3 | `pm_runtime.py`: `_binding_path`, `current_binding`, `list_bindings`, `create_dedicated_pm`, `PMRuntime._finish` | `native_session_id` | leases, credentials |
| R4 | `pm_runtime.py`: `_history_path`, `PMRuntime._history_read`, `PMRuntime._history_write`, `read_history` | PM session (`pm-<native_session_id>`) | logs, budgets |
| R5 | `pm_runtime.py`: `_runtime_state_path`, `PMRuntime._recent_clean_close`, `PMRuntime._record_clean_close` | PM session | leases |
| R6 | `pm_runtime.py`: `_fence_path`, `write_session_fence`, `read_session_fence`, `refuse_fenced_session` | PM session | leases |
| R7 | `pm_runtime.py`: `transfer_lock`, `PMRuntime.open` | PM session | leases |
| L1 | `pm_session_liveness.py`: `_collect`, `_load_binding`, `_codex_thread_id`, `_lock_evidence` | `native_session_id` / PM session | leases |
| L2 | `pm_session_liveness.py`: `_claude_config_dirs`, `_registry_evidence`, `_registry_entry_evidence`, `_transcript_evidence` | `config_dir`, and `cwd` for transcripts | leases, logs, credentials |
| S1 | `skill_ledger.py`: `_path`, `verify_chain` | Global | evidence |
| S2 | `skill_ledger.py`: `_anchor_path`, `_read_anchor`, `_write_anchor` | Global | evidence |
| S3 | `skill_ledger.py`: `_locked` | Global | leases |
| D1 | `diagnostics_settings.py`: `resolve_diagnostics_settings` | Global | logs, budgets |
| G1 | `gw_agent_sessions.py`: `classify_homes`, `sweep`, `_remove_home`, `_orphan_newest_mtime` | `store.root.parent` and `executor_task_id` | leases, logs, worktrees, credentials, budgets |
| V1 | `review_dispatch.py`: `_write_refusal_receipt`, `_refusal_receipt_path`, `read_refusal_receipt`, `mark_refusal_rerun` | `store.root.parent` and `(task_id, head, version)` | evidence, logs |
| V2 | `review_dispatch.py`: `_verdict_post_dir`, `_verdict_post_name`, `_acquire_post_lock`, `_read_receipt`, `_write_receipt` | `store.root.parent` and `(task_id, reviewer_task)` | leases, evidence |
| V3 | `review_dispatch.py`: `_create_d6`, `_bind_d6` | `task_id` and `repo_root` | worktrees, leases |
| F1 | `source_freshness.py`: `pin_path`, `read_pin` | Global | evidence |
| O1 | `owner_inbox_cli.py`: `_default_path`, `_add_path` | Global | tasks, leases |
| B1 | `board_check_part1.py`: `default_ledger_path`, `BoardLedger.__init__`, `BoardLedger.locked` | Global (claims by `row` and `task_id`) | leases, tasks |

## 3. Registry paths

### P1 — `registry_paths` legacy `trust.json`

**Inventory:** `tools/llmtool/llmtool/project_paths.py` `registry_paths` returns `<home_dir>/.config/llmtool/trust.json`; keying **Global**; carries `worktrees`, `evidence`, `credentials`; described as the legacy single-repository trust file.

**What keying by project would change:** a project-scoped operation would no longer be able to take its trust, repository identity or roots from this one file. Its values would have to come from the selected project's trust record, and this file would describe only the legacy project named by the A13.1 migration marker (A13.1 sections 5.1–5.3). Lookup would become "selected project key first, then that project's trust"; the legacy file could not serve as a fallback for any other project.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, a project-scoped operation must not fall back to this file, because A13.1 section 5.1 forbids using it as a substitute for a project trust file.

**Options:**

- **Option A — Keep the file as a legacy-only input.** Project-scoped reads use only the selected project's trust; legacy entry points keep their current reads and the per-operation legacy separation check. Migration cost: no trust data is relocated, but every legacy call site listed in A13.1 section 5.1 must keep the separation check, and the exact retirement point is `UNKNOWN`.
- **Option B — Treat the file as a one-time migration source.** After migration, project reads use project trust records and the legacy file is no longer consulted for project work. Migration cost: the legacy entry points must be stopped or migrated; A13.1 section 5.1 records their inventory, but the cutover evidence and the effect on callers outside that inventory are `UNKNOWN`.

### P2 — `registry_paths` `registry.json`

**Inventory:** `tools/llmtool/llmtool/project_paths.py` `registry_paths` returns `<home_dir>/.config/llmtool/registry.json`; keying **Global**; carries `tasks`, `worktrees`, `evidence`; the A13.1 project index and `legacy_migration` marker.

**What keying by project would change:** an operation would read only the selected project's registry record rather than a user-wide index. Project enumeration, migration-marker lookup and selection would all need an explicit key; a missing record would have to refuse rather than fall back to another entry.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, the marker and project record must still commit together, as A13.1 section 5.2 requires.

**Options:**

- **Option A — Keep one global index whose entries are project-keyed.** Migration cost: no file relocation; every reader must pass an explicit key and refuse a missing record, and concurrent writers still need the registry lock. Existing index contents need no per-record rewrite, but the compatibility of older builds is `UNKNOWN` (A13.1 O10).
- **Option B — Partition the index by project.** Each project's registration state would live in its own selected partition. Migration cost: existing `registry.json` data must be split or copied, project discovery must change, and the migration-marker placement would need a ruling; the amount of existing data is `UNKNOWN`.

### P3 — `registry_paths` `registry.lock`

**Inventory:** `tools/llmtool/llmtool/project_paths.py` `registry_paths` returns `<home_dir>/.config/llmtool/registry.lock`; keying **Global**; carries `leases`; the A13.1 registry writer / legacy-reader lock.

**What keying by project would change:** lock contention would be scoped either to a project or to the registry as a whole. If only the selected project's records change, a project-scoped lock could let unrelated projects write concurrently; if the registry remains one index, some lock must still serialize index replacement.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, lock failure must fail closed (`PROJECT_REGISTRY_LOCKED`, A13.1 N6) rather than proceed unlocked.

**Options:**

- **Option A — Keep one global registry lock.** Migration cost: no lock migration and no new deadlock ordering; all projects serialize on registry writes, so concurrency between projects is limited by this lock. The acceptable wait bound is `UNKNOWN`.
- **Option B — Use per-project locks plus a separate index lock.** Migration cost: two lock levels need a defined acquisition order and failure behaviour, legacy shared-lock readers must still coordinate with index replacement, and the existing lock has no per-project content to migrate. The exact deadlock and timeout rules are `UNKNOWN`.

## 4. Task store

### T1 — `default_root`, `TaskStore.__init__`

**Inventory:** `tools/llmtool/llmtool/task_store.py` `default_root` / `TaskStore.__init__` uses `<HOME>/.local/state/llmtool/tasks` unless `root` is passed; keying is **Global (default) / caller `root`**; carries `tasks`, `leases`, `worktrees`, `evidence`, `budgets`.

**What keying by project would change:** the store root would become a function of the explicitly selected project (or a project partition inside one root). Task IDs, sidecars, locks and evidence would then be resolved inside the selected project's store, and no operation could use the default user-wide root without a project key.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, selecting a root must be explicit and must not be inferred from the current directory or from the existence of one project.

**Options:**

- **Option A — One store root per selected project.** The explicit selection supplies the root. Migration cost: existing records under the global default must be assigned to a project or kept in a legacy scope; every CLI and helper that constructs `TaskStore` must select a root; the number of existing records is `UNKNOWN`.
- **Option B — Keep one root with an explicit project partition or binding.** `TaskStore` keeps its root but every record and sidecar is checked against the selected project. Migration cost: existing records have no project binding and must either be bound through the A13.1 legacy rule (section 5.3/N34) or refused; the binding is only designed for Task and worktree state, so coverage of other sidecars is `UNKNOWN`.

### T2 — `TaskStore._name`, `_read_raw_at`, `_write` (task records)

**Inventory:** `tools/llmtool/llmtool/task_store.py` `TaskStore._name`, `TaskStore._read_raw_at`, `TaskStore._write` use `<store.root>/<task_id>.json`; keyed by `task_id`; carries `tasks`, `worktrees`, `evidence`, `budgets`; the record holds task state, D6 bindings, completion/remote-test/review/debug evidence and usage/repair budgets.

**What keying by project would change:** a Task would be addressed by (project key, task ID), so the same 32-hex task ID under another project could not read, overwrite or satisfy evidence for this one. The record's embedded D6 bindings, completion/remote-test/review/debug evidence and budgets would be validated as belonging to the selected project before use.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, the record checksum and the record schema must keep refusing a mismatched binding rather than repairing or rebinding it silently.

**Options:**

- **Option A — Project-scoped task directory, unchanged `task_id` filename.** Migration cost: every existing `<task_id>.json` must be moved or bound to a project; task-ID lookup by other modules must learn the project scope; relocation of evidence and budgets is included. Counts are `UNKNOWN`.
- **Option B — One root, unchanged filenames, explicit project binding checked on every read and write.** Migration cost: no file relocation, but every pre-existing record lacks the binding and must be bound through the A13.1 migration rule or refused, and every read/write path must enforce the check. The effect on records created before A13.1 is `UNKNOWN`.

### T3 — `TaskStore._update`, `check_external_action`, `release_split_child`

**Inventory:** `tools/llmtool/llmtool/task_store.py` `TaskStore._update`, `TaskStore.check_external_action`, `TaskStore.release_split_child` use `<store.root>/.<task_id>.json.lock`; keyed by `task_id`; carries `leases`, `tasks`; described as the per-task update lock.

**What keying by project would change:** the update lock would be taken in the selected project's partition, or its holder would be checked against the selected project. A task in another project could not block or be unblocked by this project's update, and lock release would not touch another project's record.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, a contended or stale lock must refuse rather than update without it, and split-child release must remain bound to the same task and project.

**Options:**

- **Option A — Project-scoped lock directory.** The selected project supplies the lock location. Migration cost: in-flight update locks at the global root need a drain or expire policy; orphaned lock files need a rule; the tool's existing lock timeout behaviour is `UNKNOWN`.
- **Option B — Keep per-task lock names, add an explicit project check.** The project check would be made before the lock is useful and before the record is updated. Migration cost: no lock relocation, but every caller must pass the project scope and a mismatched task/project pair must refuse; the number of call sites is `UNKNOWN`.

### T4 — advance lease

**Inventory:** `tools/llmtool/llmtool/task_store.py` `TaskStore._advance_lease_name`, `TaskStore.advance_lease`, `TaskStore._take_advance_lease_exclusive` use `<store.root>/.<task_id>.json.advance.lock`; keyed by `task_id`; carries `leases`, `tasks`; described as the shared/exclusive advance lease sidecar.

**What keying by project would change:** the lease identity would include the selected project, or the lease would live under its partition. Shared and exclusive holders would be coordinated only with the same project's task, and an advance could not be shared across projects.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, the shared/exclusive transition must remain one lease per task and must not downgrade or steal another holder's lease.

**Options:**

- **Option A — Project-scoped advance-lease location.** Migration cost: existing advance leases must be allowed to finish or be drained; any unexpired sidecar at the old root needs a recovery rule; the lease timeout is `UNKNOWN`.
- **Option B — Global per-task sidecar with an explicit project binding.** Migration cost: no relocation, but the holder and the task must both be validated against the selected project before sharing or exclusive use; legacy in-flight leases have no project binding and their disposition is `UNKNOWN`.

### T5 — direct-dispatch lease

**Inventory:** `tools/llmtool/llmtool/task_store.py` `TaskStore.direct_dispatch_lease` uses `<store.root>/.<task_id>.json.direct-dispatch.lock`; keyed by `task_id`; carries `leases`, `tasks`, `worktrees`; described as the exclusive direct-launch controller lease.

**What keying by project would change:** the direct-launch controller would be exclusive per (project, task), and the worktree it controls would have to belong to the same project. A controller in another project could not hold or release this project's D6.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, the exclusive controller lease must remain mutually exclusive for the same D6, including when two projects use identical task or worktree names.

**Options:**

- **Option A — Project-scoped direct-dispatch lease.** Migration cost: a live controller at the old global root must be drained before cutover; the recovery path for an abandoned lease is `UNKNOWN`.
- **Option B — Keep one lease namespace per root with an explicit project/D6 check.** Migration cost: every controller start and release must carry the selected project and verify the D6 binding; existing live leases without that binding are `UNKNOWN`.

### T6 — repair-dispatch lock

**Inventory:** `tools/llmtool/llmtool/task_store.py` `TaskStore.repair_dispatch_lock` uses `<store.root>/.<repair_task_id>.json.repair-dispatch.lock`; keyed by `repair_task_id`; carries `leases`, `tasks`; described as the exclusive repair-continuation dispatch lock.

**What keying by project would change:** repair dispatch exclusivity would be scoped to the selected project's repair task, so a repair task in another project could not contend for or release this lock. The repair task's parent and evidence would have to be in the same project.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, repair continuation must stay exclusive per repair task and must not consume another project's repair counts.

**Options:**

- **Option A — Project-scoped repair-dispatch lock.** Migration cost: in-flight repair dispatches must finish or be drained; abandoned locks need recovery; the current lock timeout is `UNKNOWN`.
- **Option B — Keep one lock namespace, validate project and repair task before dispatch.** Migration cost: no relocation, but every dispatch and release needs the explicit project check, and pre-existing locks have no project binding (`UNKNOWN`).

### T7 — chain lock

**Inventory:** `tools/llmtool/llmtool/task_store.py` `TaskStore.chain_lock` uses `<store.root>/.<chain_key>.json.chain.lock`; keyed by `chain_key` (oldest `task_id`); carries `leases`, `tasks`, `budgets`; described as the continuation chain lock for repair/debug counts.

**What keying by project would change:** the chain identity would include the selected project or be scoped to its partition, so two projects with the same oldest task ID could not share a continuation chain. Repair and debug counts would be counted per project.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, a chain's repair/debug counts must remain monotonic and must not be transferred to another project's chain.

**Options:**

- **Option A — Project-scoped chain lock.** Migration cost: active chains must be bound or drained; chains spanning the migration need a ruling; existing chain counts and durations are `UNKNOWN`.
- **Option B — Global chain lock name with a project check on the chain's tasks.** Migration cost: no relocation, but every chain participant must be verified in the same project, and a legacy chain with no project binding must refuse or be bound (`UNKNOWN`).

### T8 — continues lock

**Inventory:** `tools/llmtool/llmtool/task_store.py` `TaskStore.continues_lock` uses `<store.root>/.task-continues.lock` (`CONTINUES_LOCK_NAME`); keyed **Global to `store.root`**; carries `leases`, `tasks`; described as the store-wide `--continues` lock.

**What keying by project would change:** a project-scoped `--continues` lock would serialize only within the selected project, allowing one `--continues` operation per project at a time. The alternative keeps one lock for all projects using that store root.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, `--continues` must not select or advance a task from another project, and store-wide resources that genuinely need one writer must still be protected.

**Options:**

- **Option A — Make the lock project-scoped.** Migration cost: the meaning of a concurrent `--continues` across projects changes; any shared resource the lock implicitly protected must be identified; existing lock holders must be drained; the shared-resource inventory is `UNKNOWN`.
- **Option B — Keep one store-wide lock.** Migration cost: none for the lock itself, but all projects remain serialized even when their tasks are independent; the concurrency benefit of A13.3 is limited and the acceptable wait is `UNKNOWN`.

### T9 — worker availability

**Inventory:** `tools/llmtool/llmtool/task_store.py` `_read_worker_availability_at`, `_lock_worker_availability`, `record_worker_observation` use `<store.root>/.worker-availability.json` and `<store.root>/.worker-availability.lock`; keyed **Global to `store.root`** with entries by `(worker_key, layer)`; carries `budgets`, `leases`; persists worker quota/rate-limit observations and route-pause state.

**What keying by project would change:** observations and route pauses could be partitioned by project while the shared worker remains one physical resource. A project-scoped view would have to decide whether a pause or quota exhaustion observed for one project also pauses another project's use of the same worker.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, shared-worker scheduling must remain controlled and budget isolation must not be achieved by hiding a real worker limit from another project.

**Options:**

- **Option A — Keep one shared availability store and add explicit project visibility.** The observation stays global, with project-aware read/write and a controlled scheduling decision. Migration cost: existing observations need no per-project split, but the scheduler must be taught which records are visible to which project; the number of projects is `UNKNOWN`.
- **Option B — Per-project availability stores.** Each project records its own observations, with a separate shared arbiter if the worker is shared. Migration cost: existing observations must be copied or re-observed, and two projects could otherwise act on inconsistent quota views; the arbiter's behaviour and the freshness rule are `UNKNOWN`.

### T10 — D6 binding journal

**Inventory:** `tools/llmtool/llmtool/task_store.py` `_read_d6_journal_at`, `_append_d6_journal_at`, `_d6_commit` use `<store.root>/.d6-binding-journal.json` and `<store.root>/.claude-d6-binding.lock`; keyed **Global to `store.root`** with entries by `(d6_sha256, task_id)`; carries `leases`, `worktrees`; enforces one live writer per D6 within one `store.root` and does not coordinate separate roots.

**What keying by project would change:** D6 ownership would have to be tied to the selected project, and a D6 belonging to another project could not be claimed or released. Because the inventory states that separate `TaskStore` roots are not coordinated, project keying must decide whether the journal stays the cross-project one-writer record or whether a project-scoped journal is backed by another cross-project check.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, a D6 must have at most one live writer even when projects have equal issue or task numbers, and the journal must keep its monotonic epoch and its bounded window: `_append_d6_journal_at` retains only the newest `D6_BINDING_JOURNAL_MAX_ENTRIES` entries, so the invariant is the epoch/window contract, not an unbounded append-only history.

**Options:**

- **Option A — One journal per selected store root, with an explicit project binding and a cross-project D6 check.** Migration cost: existing journal entries need project binding; the current checking code scans only its own root, so a new cross-project check is needed; the number of live D6 bindings is `UNKNOWN`.
- **Option B — Per-project journals plus a shared D6 claim record.** Each project's journal is separate, and a shared claim prevents the same D6 being live in two projects. Migration cost: existing bindings must be assigned; the shared claim's location, failure mode and recovery are `UNKNOWN`, and the current code has no such shared record.

### T11 — developer assignments

**Inventory:** `tools/llmtool/llmtool/task_store.py` `ASSIGNMENTS_NAME`, `ASSIGNMENTS_LOCK_NAME`, `_validate_assignments`, `_read_assignments_at`, `_write_assignments_at`, `_with_assignments` use `<store.root>/.developer-assignments.json` and `<store.root>/.developer-assignments.lock`; keyed **Global to `store.root`** with entries by `assignment_id`, `d6_task_id` and `pm_session_id`; carries `tasks`, `leases`, `worktrees`; callers in unread modules are `UNKNOWN`.

**What keying by project would change:** assignment lookup and duplicate-dispatch prevention would be scoped to the selected project, and an assignment's D6 and PM session would have to belong to that project. A same-named assignment in another project could not be claimed or completed here.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, claim and duplicate-dispatch checks must remain atomic under the sidecar lock and must not adopt another project's assignment.

**Options:**

- **Option A — Add an explicit project binding to each assignment and filter reads.** Migration cost: existing assignments have no project binding and must be bound or refused; all callers, including those in unread modules, must pass the project scope; caller coverage is `UNKNOWN`.
- **Option B — Per-project assignment sidecars.** Each project has its own assignments and lock, with a separate check that a D6 is not assigned in another project. Migration cost: existing assignments must be split or reassigned; the duplicate-dispatch check becomes cross-file; the number of live assignments is `UNKNOWN`.

## 5. Active PM inbox

### A1 — `adopt_pm_session`

**Inventory:** `tools/llmtool/llmtool/active_pm_inbox.py` `adopt_pm_session` uses `<state_root or <HOME>/.local/state/llmtool/pm-runtime>`; keyed **Global default / caller `state_root`**; carries `leases`, `tasks`; uses `pm_runtime._session_state_root`, `pm_runtime.transfer_lock`, `pm_runtime.read_session_fence` and `pm_runtime.write_session_fence`.

**What keying by project would change:** adoption would select the PM runtime state of the selected project, so a session adopted for one project could not take over a task or fence belonging to another. The transfer lock and fence would be scoped to the same project's runtime state.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, only one adoption may hold the transfer lock, and a fenced session must remain refused after adoption.

**Options:**

- **Option A — Project-scoped PM runtime state root for adoption.** Migration cost: existing PM sessions have no project binding and their disposition is `UNKNOWN`; adoption callers must pass the explicit project; A13.1 defines no migration rule for PM session state.
- **Option B — Global PM runtime state with an explicit project binding on each adopted session.** Migration cost: no relocation, but every binding, fence and lock holder must be checked against the project; existing session files have no project field and must be bound or refused (`UNKNOWN`).

### A2 — inbox reads and reconciliation

**Inventory:** `tools/llmtool/llmtool/active_pm_inbox.py` `read_inbox`, `peek_inbox`, `wait_inbox`, `ack`, `record_ready_event`, `_reconcile_terminal` use `<store.root>` via `TaskStore`; keyed by `store.root` and `task_id`; carries `tasks`, `evidence`, `leases`; delegates to `TaskStatusIndex`, `idle_route_notes` and `developer_assignment_inbox`, whose separate files are `UNKNOWN`.

**What keying by project would change:** each inbox read, acknowledgement and terminal reconciliation would use the selected project's TaskStore (or a project-filtered view). A task in another project could not be peeked, acknowledged or reconciled by this project's PM.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, an inbox item must be acknowledged for the same task, run and project that produced it, and helper modules must not bypass the project scope.

**Options:**

- **Option A — Give the inbox the selected project's TaskStore.** Migration cost: every inbox entry point must select a store explicitly; existing inbox items under the global store must be bound or left in a legacy scope; helper-module files are `UNKNOWN`.
- **Option B — Keep one store and filter every read by explicit project.** Migration cost: all inbox and helper paths must enforce the filter; a legacy item without a binding must refuse; the filter's effect on reconciliation state is `UNKNOWN`.

## 6. PM runtime

### R1 — PM runtime base directory

**Inventory:** `tools/llmtool/llmtool/pm_runtime.py` `_session_state_root`, `current_binding`, `list_bindings`, `select_binding`, `create_dedicated_pm`, `PMRuntime.open` and `read_history` use `<state_root or <HOME>/.local/state/llmtool/pm-runtime>`; keyed **Global default / caller `state_root`**; carries `leases`, `tasks`, `logs`, `budgets`, `credentials`; the base directory for PM runtime state.

**What keying by project would change:** the PM runtime base would be selected per project, so bindings, history, runtime state, fences and transfer locks would not be shared across projects. A dedicated PM created for one project would not appear in another project's binding list.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, a PM session must not be able to read or fence another project's runtime state, and credentials must not be copied between project scopes.

**Options:**

- **Option A — One PM runtime base per selected project.** Migration cost: existing bindings, history, runtime state and fences must be assigned to a project or kept in a legacy scope; the number of live sessions is `UNKNOWN`.
- **Option B — One base with project-bound records.** Migration cost: no relocation, but every binding, history read, runtime record, fence and lock must enforce an explicit project binding; existing records lack it and their migration is `UNKNOWN`.

### R2 — `current-binding.json`

**Inventory:** `tools/llmtool/llmtool/pm_runtime.py` `current_binding`, `select_binding`, `create_dedicated_pm` use `<pm-runtime-root>/current-binding.json`; keyed **Global to `pm-runtime-root`**; carries `leases`, `tasks`; a pointer to the current dedicated PM `native_session_id`.

**What keying by project would change:** each project would need its own current pointer, or the pointer would have to carry and check the project. Selecting a project could not silently reuse the current binding of another project.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, the pointer and the binding it names must agree on the same session and project.

**Options:**

- **Option A — One current-binding pointer per project.** Migration cost: existing pointers must be assigned; a project with no pointer must refuse rather than borrow another; the current pointer's history is `UNKNOWN`.
- **Option B — One pointer that carries an explicit project binding.** Migration cost: no relocation, but every read and update must verify the project, and a legacy pointer with no binding must refuse (`UNKNOWN`).

### R3 — per-session binding file

**Inventory:** `tools/llmtool/llmtool/pm_runtime.py` `_binding_path`, `current_binding`, `list_bindings`, `create_dedicated_pm` and `PMRuntime._finish` use `<pm-runtime-root>/<native_session_id>.binding.json`; keyed by `native_session_id`; carries `leases`, `credentials`; stores `cwd`, `runtime`, `account` and `session_started`.

**What keying by project would change:** a binding would be valid only for the selected project, and its `cwd` would have to match that project's registered roots rather than merely any directory. Listing bindings for one project would not show another project's sessions.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, the binding must not be reused for another project even when the `cwd` or account string matches.

**Options:**

- **Option A — Store bindings under a project-scoped runtime base.** Migration cost: existing binding files must move or be bound; any session resumed after migration needs an explicit project; the number is `UNKNOWN`.
- **Option B — Keep the global binding filename and add an explicit project check.** Migration cost: no relocation, but every read and write must verify the project and the registered `cwd`; legacy bindings have no project and must refuse or be bound (`UNKNOWN`).

### R4 — per-session history

**Inventory:** `tools/llmtool/llmtool/pm_runtime.py` `_history_path`, `PMRuntime._history_read`, `PMRuntime._history_write`, `read_history` use `<pm-runtime-root>/pm-<native_session_id>.history.json`; keyed by PM session (`pm-<native_session_id>`); carries `logs`, `budgets`; bounded turn history and per-turn `usage`.

**What keying by project would change:** history reads and budget/usage aggregation would be scoped to the selected project, and one project's PM session could not contribute usage to another project's budget or history. The `MAX_HISTORY_TURNS` bound would apply within that scope.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, bounded history must not be silently truncated, merged or reattributed during migration.

**Options:**

- **Option A — Project-scoped history location.** Migration cost: existing histories must be assigned to projects or kept in a legacy scope; usage already recorded must not be double-counted or dropped; totals are `UNKNOWN`.
- **Option B — Global history files with an explicit project binding.** Migration cost: no relocation, but every read and write must verify the owning project and its session; legacy history has no binding, and its budget attribution is `UNKNOWN`.

### R5 — per-session runtime state

**Inventory:** `tools/llmtool/llmtool/pm_runtime.py` `_runtime_state_path`, `PMRuntime._recent_clean_close`, `PMRuntime._record_clean_close` use `<pm-runtime-root>/pm-<native_session_id>.runtime.json`; keyed by PM session; carries `leases`; records `clean_closed_at` for liveness checks.

**What keying by project would change:** liveness would be evaluated against the selected project's runtime state, so a session's clean-close timestamp could not make another project's session appear live or dead.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, a clean-close timestamp must belong to the same session and project and must never be replayed for another session.

**Options:**

- **Option A — Project-scoped runtime-state location.** Migration cost: existing runtime files must be moved or bound; liveness for sessions in flight across migration is `UNKNOWN`.
- **Option B — Global runtime files with an explicit project/session check.** Migration cost: no relocation, but every liveness read and clean-close write must verify both identities; existing files have no project field (`UNKNOWN`).

### R6 — per-session fence

**Inventory:** `tools/llmtool/llmtool/pm_runtime.py` `_fence_path`, `write_session_fence`, `read_session_fence`, `refuse_fenced_session` use `<pm-runtime-root>/pm-<native_session_id>.fence.json`; keyed by PM session; carries `leases`; a transfer fence preventing reconnection after adoption.

**What keying by project would change:** fences would be scoped to the project whose session was adopted, so a fence written for one project could not block or be read by another. The fence read before reconnection would use the same project scope as the adoption.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, a fence must remain monotonic and must never be removed by a different project or by a reconnection that did not adopt the session.

**Options:**

- **Option A — Project-scoped fence location.** Migration cost: existing fences must be assigned or left in a legacy scope; a session whose fence cannot be attributed must refuse; the number is `UNKNOWN`.
- **Option B — Global fence files with an explicit project/session check.** Migration cost: no relocation, but fence reads and writes must verify both identities; legacy fences without a project binding must refuse or be bound (`UNKNOWN`).

### R7 — `transfer_lock`

**Inventory:** `tools/llmtool/llmtool/pm_runtime.py` `transfer_lock` and `PMRuntime.open` use `<pm-runtime-root>/pm-<native_session_id>.lock`; keyed by PM session; carries `leases`; an exclusive `flock` held by the active driver or session adoption.

**What keying by project would change:** the lock would be taken in the selected project's runtime scope, or obtained only after checking that the session belongs to that project. A driver for one project could not hold the lock for another project's session.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, the exclusive lock must remain exclusive for the same session, and lock acquisition failure must refuse rather than open the session unlocked.

**Options:**

- **Option A — Project-scoped lock location.** Migration cost: live drivers must be drained or migrated; an abandoned lock needs a recovery rule; the lock's current timeout is `UNKNOWN`.
- **Option B — Keep per-session locks and check the project before locking.** Migration cost: no relocation, but every open path must pass the explicit project and verify the binding; legacy sessions have no project and their handling is `UNKNOWN`.

## 7. PM session liveness

### L1 — `_collect`, `_load_binding`, `_codex_thread_id`, `_lock_evidence`

**Inventory:** `tools/llmtool/llmtool/pm_session_liveness.py` `_collect`, `_load_binding`, `_codex_thread_id`, `_lock_evidence` use `<state_root or <HOME>/.local/state/llmtool/pm-runtime>`; keyed by `native_session_id` / PM session; carries `leases`; reads binding, runtime state and lock via `pm_runtime`.

**What keying by project would change:** liveness collection would run against the selected project's runtime state, so a session in another project could not supply lock or clean-close evidence for this project. The binding, runtime state and lock would have to agree on the project.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, missing or contradictory liveness evidence must not be smoothed into a live or dead result.

**Options:**

- **Option A — Pass the selected project's runtime base to liveness.** Migration cost: every liveness caller must select a project; existing sessions must be assigned; the caller set is `UNKNOWN`.
- **Option B — Keep one runtime base and filter evidence by explicit project binding.** Migration cost: no relocation, but every evidence read must verify the binding and legacy sessions must refuse or be bound (`UNKNOWN`).

### L2 — Claude/Codex config and transcript evidence

**Inventory:** `tools/llmtool/llmtool/pm_session_liveness.py` `_claude_config_dirs`, `_registry_evidence`, `_registry_entry_evidence`, `_transcript_evidence` use `<config_dir>/sessions/*.json` and `<config_dir>/projects/<encoded-cwd>/<native_session_id>.jsonl`; keyed by `config_dir` (and `cwd` for transcripts); carries `leases`, `logs`, `credentials`; scans `user_config_path(home)` (exact path `UNKNOWN`), `pm_runtime.claude_config_dir`, `CLAUDE_CONFIG_DIR` and `<HOME>/.claude`.

**What keying by project would change:** the scan would have to select only the config roots and encoded-`cwd` transcripts belonging to the selected project, rather than any session under a shared account. A transcript for another project's workspace could not serve as liveness evidence here.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, no credential or transcript is copied between projects; the evidence read must fail closed when a root cannot be attributed, and the exact `user_config_path` is `UNKNOWN`.

**Options:**

- **Option A — Per-project config roots or a project-filtered `cwd` match.** Migration cost: existing sessions must be attributable to a project by their workspace path; shared-account roots may contain both projects' transcripts, so the filter and its false-match behaviour must be ruled on; the exact root is `UNKNOWN`.
- **Option B — Keep shared config roots and accept only an explicit project-bound session record.** Migration cost: no transcript relocation, but a session record must carry or prove the project before its transcript is read; existing records have no such binding, and the cost is `UNKNOWN`.

## 8. Skill ledger

### S1 — hash-chained ledger

**Inventory:** `tools/llmtool/llmtool/skill_ledger.py` `_path`, `verify_chain` use `<HOME>/.local/state/llmtool/skill-ledger.jsonl`; keying **Global** with entries carrying `task_id`, `run_id`, `session_id`, `repo`, `head`; carries `evidence`; a hash-chained ledger for `DISPATCH_PIN`, `CARD_PREPARED`, `CONTROLLER_DELIVERED` and `NOT_DELIVERED`.

**What keying by project would change:** verification would be performed per selected project (or over a project-filtered subset), and a chain entry could not serve as delivery evidence for another project. The `repo` and `head` values would have to match the selected project's registered repository.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, the chain must stay append-only and hash-linked; no entry may be rewritten, reordered or replayed, and a gap or mismatch must refuse.

**Options:**

- **Option A — One global chain with an explicit project binding on new entries and per-project verification.** Migration cost: existing entries remain in place but have no binding; a rule is needed for whether they can ever count for a project; whether the chain can answer per-project queries without rewriting is `UNKNOWN`.
- **Option B — One chain per project.** Migration cost: existing chain entries would have to be split or copied into per-project chains, which conflicts with the existing single hash chain; the ledger's append-only rule means a split strategy needs a ruling. The effort is `UNKNOWN`.

### S2 — ledger anchor

**Inventory:** `tools/llmtool/llmtool/skill_ledger.py` `_anchor_path`, `_read_anchor`, `_write_anchor` use `<HOME>/.local/state/llmtool/skill-ledger.jsonl.head` (temp `.head.<hex>.tmp`); keying **Global**; carries `evidence`; the chain head anchor and pending append intent.

**What keying by project would change:** the anchor would belong to the selected project's chain (or be tagged with the project) and could not validate another project's ledger head. The pending append intent would have to name the same project and chain.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, the anchor must remain the sole head for its chain and must never be accepted as the head of another chain.

**Options:**

- **Option A — One global anchor with an explicit project binding and per-project head checks.** Migration cost: the existing anchor has no project binding and its relation to existing entries is `UNKNOWN`; a binding rule is needed before it can count.
- **Option B — One anchor per project chain.** Migration cost: the existing anchor cannot be split without a ruling on the old chain; temporary append intents must be assigned or discarded; the number of pending intents is `UNKNOWN`.

### S3 — ledger lock

**Inventory:** `tools/llmtool/llmtool/skill_ledger.py` `_locked` uses `<HOME>/.local/state/llmtool/skill-ledger.jsonl.lock`; keying **Global**; carries `leases`; an untimed exclusive `flock`.

**What keying by project would change:** appends could serialize per project chain, or a global lock could remain for one global chain. If the chain stays global, a per-project lock would not by itself serialize the shared file.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, no append may occur without the lock, and the chain must not be interleaved with a concurrent writer.

**Options:**

- **Option A — Keep one global lock.** Migration cost: none for the lock, but all projects serialize on every ledger append; the untimed wait's failure behaviour is `UNKNOWN`.
- **Option B — One lock per project chain.** Migration cost: valid only if the ledger itself is per project; otherwise it would not protect the shared file. The existing lock has no state to migrate, but the chain decision must come first.

## 9. Diagnostics settings

### D1 — `resolve_diagnostics_settings`

**Inventory:** `tools/llmtool/llmtool/diagnostics_settings.py` `resolve_diagnostics_settings` reads `user_config_path(home)` (exact path in `config.py` is `UNKNOWN`); keying **Global**; carries `logs`, `budgets`; reads `diagnostics` retention/size limits (`max_runs`, `max_total_bytes`, `max_age_days`, `max_run_bytes`).

**What keying by project would change:** retention and size limits could apply per project, so one project's diagnostics could not consume another project's budget or cause another project's runs to be pruned. The settings source would have to be selected explicitly.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, a missing or ambiguous settings source must fail closed rather than fall back to a global limit, and no log data is copied between projects.

**Options:**

- **Option A — Keep per-user global diagnostics limits.** Migration cost: no settings migration, but all projects share one retention and size budget; whether the A13.3 budget requirement can accept a shared limit is a ruling, not established here.
- **Option B — Project-scoped diagnostics settings.** Migration cost: the existing settings file location and format are `UNKNOWN` because `config.py` was not read; a per-project source and its migration cannot be costed from the read files.

## 10. gw-agent sessions

### G1 — session homes

**Inventory:** `tools/llmtool/llmtool/gw_agent_sessions.py` `classify_homes`, `sweep`, `_remove_home`, `_orphan_newest_mtime` use `<store.root.parent>/<gw-agent-sessions-dir>/<executor_task_id>`; keyed by `store.root.parent` and `executor_task_id`; carries `leases`, `logs`, `worktrees`, `credentials`, `budgets`; holds the session lock, `sessions/<session_id>/history.json` and `meta.json`, plus `history.json` and `meta.json`.

**What keying by project would change:** a session home would be selected within the project, so equal `executor_task_id` values in two projects could not collide for history, metadata, lock or credential material. Sweep and orphan removal would be scoped to the selected project.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, sweep must not delete another project's live session, and credentials must not move between project homes.

**Options:**

- **Option A — Add the project dimension to the session-home key.** Migration cost: existing homes must be assigned or left in a legacy scope; the sweep's orphan rule and the session lock's exact literal are `UNKNOWN`; relocation of live sessions is `UNKNOWN`.
- **Option B — Use a separate store-root parent per project.** `TaskStore.default_root` returns one per-user root, so separate parents would require a change rather than being current behaviour; migration cost: existing homes under the current parent must be reassigned; sweep and orphan behaviour across parents is `UNKNOWN`; the number of homes is `UNKNOWN`.

## 11. Review dispatch

### V1 — refusal receipts

**Inventory:** `tools/llmtool/llmtool/review_dispatch.py` `_write_refusal_receipt`, `_refusal_receipt_path`, `read_refusal_receipt`, `mark_refusal_rerun` use `<store.root.parent>/review-refusals/<task_id>-<head>-<version>.json`; keyed by `store.root.parent` and `(task_id, head, version)`; carries `evidence`, `logs`; private receipts pruned to 64 files.

**What keying by project would change:** a receipt would be found only for the selected project's task, head and version, so equal task or head values in another project could not read or mark this refusal. Pruning would count within the project scope.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, a receipt must stay bound to the same task/head/version and must not be treated as evidence for another project.

**Options:**

- **Option A — Include the project key in the receipt identity.** Migration cost: existing receipt filenames have no project key and must be re-keyed or left in a legacy scope; pruning would change from one 64-file set to per-project sets; the current count is `UNKNOWN`.
- **Option B — Use a per-project receipt directory.** Migration cost: existing files must move; the `_RECEIPT_PRUNE_LIMIT` scope changes; an interrupted migration must not delete a receipt before it is re-homed (`UNKNOWN`).

### V2 — verdict-post receipts and lock

**Inventory:** `tools/llmtool/llmtool/review_dispatch.py` `_verdict_post_dir`, `_verdict_post_name`, `_acquire_post_lock`, `_read_receipt`, `_write_receipt` use `<store.root.parent>/review-verdict-posts/<task_id>-<reviewer_task>.json` and a `.lock`; keyed by `store.root.parent` and `(task_id, reviewer_task)`; carries `leases`, `evidence`; an exclusive post lock and durable verdict-post receipt.

**What keying by project would change:** the post lock and receipt would be scoped to the selected project, so a reviewer task in another project could not block or reuse this verdict post. The receipt would be read only for the same project's task and reviewer.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, the post lock must remain exclusive per (task, reviewer) and the receipt must not be replayed for another project.

**Options:**

- **Option A — Add the project key to the receipt and lock identity.** Migration cost: existing receipts and lock names must be re-keyed or left in a legacy scope; in-flight locks need draining; the number of receipts is `UNKNOWN`.
- **Option B — Use a per-project verdict-post directory.** Migration cost: existing files must move; lock acquisition and receipt reads must use the selected project; crash recovery across the move is `UNKNOWN`.

### V3 — reviewer D6 creation and binding

**Inventory:** `tools/llmtool/llmtool/review_dispatch.py` `_create_d6`, `_bind_d6` invoke `scripts/d6_worktree_lifecycle.py` with `--repo-root` and `--task-id`; keyed by `task_id` and `repo_root` (external D6 path `UNKNOWN`); carries `worktrees`, `leases`; reviewer D6 creation/binding, while Debug D6 creation is not in `review_dispatch.py` (`UNKNOWN`).

**What keying by project would change:** the lifecycle call would carry the selected project (or an explicit project binding), and the D6 would be created and bound only under that project's roots. Equal task IDs or issue numbers in another project could not create or bind the same D6.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, D6 creation must bind exactly one live writer per D6 and must not use a repository root from another project.

**Options:**

- **Option A — Supply the selected project explicitly to the existing lifecycle invocation.** Migration cost: every reviewer D6 call must select a project; `d6_worktree_lifecycle.py` was not read, so its path rules and migration of existing D6s are `UNKNOWN`.
- **Option B — Record the project binding in the D6 binding journal and resolve D6s by explicit selection.** Migration cost: existing D6 bindings need a project binding; Debug D6 creation is not in the read files; cross-root coordination is `UNKNOWN` because the current journal scans only its own root.

## 12. Source freshness

### F1 — approved-install pin

**Inventory:** `tools/llmtool/llmtool/source_freshness.py` `pin_path`, `read_pin` use `<HOME>/.local/state/llmtool/approved-install.json`; keying **Global**; carries `evidence`; a per-user approved source SHA pin.

**What keying by project would change:** approval could be per project, so a pin approved for one project's source could not satisfy another project's freshness check. The pin would be read only for the selected project, or a global pin's scope would have to be explicit.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, a global install pin must not be presented as project evidence unless a ruling says it may; a missing or mismatched pin must refuse rather than re-approve.

**Options:**

- **Option A — Keep one per-user install pin.** Migration cost: no data move; the pin's scope must be stated, and projects needing their own approval would be refused; whether installation trust is legitimately machine-wide is a ruling, not established here.
- **Option B — One pin per project.** Migration cost: the existing global pin must be assigned or re-approved; the current pin file's history is `UNKNOWN`; per-project approval adds a user step for every project.

## 13. Owner instruction inbox

### O1 — owner inbox

**Inventory:** `tools/llmtool/llmtool/owner_inbox_cli.py` `_default_path`, `_add_path` use `<HOME>/.local/state/llmtool/owner-instruction-inbox/inbox.json` unless `--path` is passed; keying **Global**; carries `tasks`, `leases`; internal lock/state mechanics in `owner_instruction_inbox.py` are `UNKNOWN`.

**What keying by project would change:** an instruction would be visible only to the selected project's PM, or each instruction would carry an explicit project. An instruction for one project could not create or lease another project's task.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, an inbox item must not be consumed or acknowledged twice, and its task and lease must stay in the same project.

**Options:**

- **Option A — Keep one global inbox and require an explicit project on each item.** Migration cost: existing items have no project and must be bound or left unactionable; the internal lock/state mechanics are `UNKNOWN`; the number of pending items is `UNKNOWN`.
- **Option B — One inbox per project.** Migration cost: existing items must be split or reassigned; the Owner channel rule still requires PM recording, so a per-project inbox must not change who records an Owner decision; effort is `UNKNOWN`.

## 14. Board ledger

### B1 — board claim ledger

**Inventory:** `tools/llmtool/llmtool/board_check_part1.py` `default_ledger_path`, `BoardLedger.__init__`, `BoardLedger.locked` use `<HOME>/.local/state/llmtool/board-ledger.json` and `<ledger_path>.lock` unless `path` is passed; keying **Global** (claims by `row` and `task_id`); carries `leases`, `tasks`; a cooperative claim ledger for `pm-board` reconciliation.

**What keying by project would change:** claim identity would include the selected project, so a row or task ID in one project could not be claimed or reconciled for another. The board ledger and its lock would either be project-scoped or explicitly project-filtered.

**Invariant:** one writer per D6; no cross-project evidence; explicit selection with no default project. In addition, a claim must remain exclusive per (project, row, task) and must not be released by another project.

**Options:**

- **Option A — One global ledger with project-qualified claim identity.** Migration cost: existing claims have no project and must be bound or refused; the board's reconciliation queries must filter by project; the number of claims is `UNKNOWN`.
- **Option B — One ledger per project.** Migration cost: existing entries must be split or reassigned; the board must select a ledger explicitly; cross-project reconciliation and the lock's current behaviour are `UNKNOWN`.

## 15. Questions an Advisor ruling must settle

No choice is made above. A ruling is needed on each of these before any concurrency work:

1. For each entry P1–B1, does it become project-scoped, or stay intentionally per-user/global with an explicit project binding on its records?
2. Which option (A or B) applies to each entry, and are any entries left unchanged because their A13.3 item does not actually need isolation?
3. What evidence binds a pre-existing record to a project at each entry? A13.1 defines a legacy migration rule only for Task state and worktree records (section 5.3/N34); PM runtime, skill ledger, board, owner inbox, refusal receipts, verdict posts, gw-agent sessions and the approved-install pin have no such rule in the read files.
4. Does one explicit project selection apply to every state root used by an operation, or does each entry require its own separately supplied key? `check_project_selection` checks one selected key against one registry record; the read files do not state how a single selection would propagate to sibling roots.
5. How is **one writer per D6** enforced across separate `TaskStore` roots and across projects, given the inventory's statement that `_d6_commit` and the journal lock and scan only their own `store.root`?
6. Are worker quota, rate-limit and route-pause observations shared globally or per project, and how is controlled scheduling reconciled with per-project budgets (inventory open question on shared-worker availability)?
7. For global append-only artifacts (skill ledger and anchor, approved-install pin), what makes an item usable as evidence for a project without copying it, and when must it refuse as cross-project evidence?
8. What migration and rollback are permitted for hash-chained or append-only state (skill ledger, verdict receipts, completion evidence) where re-keying could break the chain or replay a record?
9. Are the external Claude and Codex session stores to be isolated per project, and if so by project-specific config roots or by an explicit project-bound session record, given that the exact `user_config_path` and the shared-account behaviour are `UNKNOWN`?
10. Do the entries excluded from this note because they carry only `logs` or `credentials` (for example the Claude/Codex transcript rows) still need project scoping for the A13.3 exit, and if so under which item and invariant?
11. What evidence will demonstrate "two distinct authorized repositories complete real work, first sequentially then concurrently" without relying on a default project, and which of these options can produce that evidence?
