# Task store scan cost in four calls (#4380)

Design note for [#4380](https://github.com/davidcatcat/davidcattoolsproject/issues/4380), with the call list from [#4414](https://github.com/davidcatcat/davidcattoolsproject/issues/4414). It names where four calls read the whole Task store, how often each call does so, and which cheaper readers already exist. It also gives options that keep every answer the same while doing fewer full scans.

Basis: the code on `main` at `269c82515829c40bd02d0089684bd3e89756bcbd`, read only. Nothing was run or measured on any machine. No code is changed. Code references give the file and function only. Anything the files read for this note do not settle is marked UNKNOWN.

Files read: [`task_store.py`](../../tools/llmtool/llmtool/task_store.py), [`task_index.py`](../../tools/llmtool/llmtool/task_index.py), [`task_end_worktrees.py`](../../tools/llmtool/llmtool/task_end_worktrees.py), [`gw_agent_sessions.py`](../../tools/llmtool/llmtool/gw_agent_sessions.py), [`task_advance.py`](../../tools/llmtool/llmtool/task_advance.py), [`task_submission_cli.py`](../../tools/llmtool/llmtool/task_submission_cli.py), [`idle_route_notes.py`](../../tools/llmtool/llmtool/idle_route_notes.py) and [`test_store_scan_one_pass_3353.py`](../../tools/llmtool/tests/test_store_scan_one_pass_3353.py). Modules these call but this note could not read are `lineage_counts.py`, `idle_route_reminder.py`, `task_worktree_names.py`, `pm_caller.py`, `merge_train_store.py` and `active_pm_inbox.py`. What happens inside them is UNKNOWN unless a docstring in a read file states it.

## 1. Kinds of full scan

Three levels of cost recur below:

- **LIST**: a directory listing of the store root and nothing else (`TaskStore._all_task_ids`). No record is opened.
- **RAW**: every listed record is opened and read twice (the read is repeated and compared), stat-checked and strictly parsed (`TaskStore._read_raw_at`), with no `_validate`.
- **FULL**: RAW plus `_validate` of each record (`TaskStore._validated_read`). `_validated_read` memoises a record it has already validated, per `TaskStore` instance. The key is the SHA-256 of the raw bytes plus the repository token, and the memo holds at most `TASK_READ_MEMO_MAX` (50000) keys. A second FULL pass on the same instance over unchanged files still opens, reads, parses and hashes every file, but it skips `_validate`.

`TaskStore.task_ids` is LIST outside a command. **In a command it is RAW**, because it reads each record to drop other projects' records. Every CLI path below runs with a command store (`task_submission_cli._command_store`, or a `TaskStore()` built with the default root). So each plain "listing" in these calls is RAW, not LIST.

## 2. Existing readers in `task_store.py` and `task_index.py`

| Reader | Cost | Question it answers |
|---|---|---|
| `TaskStore._all_task_ids` | LIST | Which `<id>.json` names with a valid Task ID exist. It does no project filtering. |
| `TaskStore.task_ids` | RAW in a command, else LIST | Which Task IDs this project can see. An unreadable record stays listed. |
| `TaskStore.get` | one record, FULL | One validated record. |
| `TaskStore.scan_records` | one RAW+FULL pass | Gives the same answer as `task_ids()` followed by `get()` of each ID, but reads each file once instead of twice (#3353). Takes an optional `limit`. |
| `scans_in_one_pass` (module function) | none | Whether a store may use `scan_records` (only a real, unpatched `TaskStore` may). |
| `TaskStore.completion_d6_task_ids` | RAW over every record | Which Tasks' stored `completion.executor_task_id` names this D6. It does not check developer, reviewer or debug worktree names, or `task_id == name`. |
| `TaskStore.continues_links` | `task_ids()` then a RAW read of each record, so each record is read twice in a command | `{id: (continues, abandoned)}` for every visible Task, with the digest checked. |
| `TaskStore.continues_index` | LIST + `stat` of every file + RAW of only the files whose identity differs from the sidecar summary | `({id: continues}, ids in doubt)`. It writes the summary only while the thread holds the continues lock, so `task advance --plan` never refreshes it. |
| `TaskStore.continues_tree_links` | `continues_index` + fresh reads of one Task's continuation tree | `{id: (continues, abandoned)}` for one Task and the Tasks that continue it. |
| `TaskStore.continues_visible` | one record, RAW | The `task_ids()` project rule for one Task: True if it is listed. A record that cannot be read, including a missing file, gives True, so a caller must also check that the file exists. |
| `TaskStore.repair_root_id` | LIST + RAW, a digest check and `_validate_review_repair_claims` on every other record until the first match | Which Task's `review_repair_claims` names this Task (#4380). The match is then FULL-validated. |
| `TaskStore.d6_journal_holder` | one sidecar | The newest binding-journal Task for a D6. |
| `task_index.TaskStatusIndex` (`scan`, `scan_inbox`, `reread`) | `stat` per record + `get()` only where an entry is stale | Per record: `created_at`, `pm_session_id`, readability, an inbox state (NONE, IDLE or PENDING) and a TUI row. It holds no worktree names, links, lineage, repair claims, completion data or Developer route state. |
| `task_index.display_entries`, `task_index.record_key` | index file / one `stat` | The same metadata for display, read only. |

#4414 names `continues_index` and `completion_d6_task_ids`. Section 6 says why each does or does not answer the questions below.

## 3. Call A: `task abandon`

Entry point: `task_submission_cli.run_task_abandon`.

1. `_command_store` → `TaskStore.check_command_project`: one record, RAW.
2. `TaskStore.abandon`: `get()` of the Task (once, or again on a conflict, up to 5 times) and one `_update`. The abandonment change gains no live D6, so `_update` does not reach `_d6_commit` / `_d6_scan_holders`. A search of `task_store.py` finds only two other store-wide listing calls: `_check_split_write` (a split commit) and the D6 scan, and the abandon path reaches neither. Whether `_update_record` reads other Tasks through another module is UNKNOWN, because it was not read in full.
3. **Session-home sweep**: `gw_agent_sessions.sweep_quietly` → `sweep` (section 3.1).
4. **Worktree cleanup**, after the record write: `_with_task_worktrees` → `cleanup_task_worktrees` → `task_end_worktrees.end_task_worktrees` (section 3.2).

Both steps use the same `TaskStore` instance, so they share its validation memo.

### 3.1 Sweep (`gw_agent_sessions.py`)

The scan:

- `_classify_homes_with_listing` calls `_list_task_ids` → `store.task_ids()` (RAW) **once per sweep**. It does this only when the sessions directory has at least one entry, and passes the set as `known_task_ids` to every `_classify_single_home`.
- **Question:** "Is this home's `root_task_id` a stored, visible Task?" If not, the home is an orphan. Then `store.get(root_task_id)` (one FULL record per home whose binding reads) answers "Has the root Task ended?" (`derive_state` is `COMPLETED` or `ABANDONED`).

The repeat:

- `sweep` re-checks under the home lock each home first classified `ENDED` or `ORPHAN_EXPIRED`. It reuses the shared set when the binding's `root_task_id` is in it. Otherwise (the root is not listed, or the first listing failed and returned None), it passes `_USE_STORE_LISTING`. Then `_classify_single_home` calls `_list_task_ids` again: **one more RAW pass per such home**. This happens only when that home's binding reads. A home whose binding does not read becomes an orphan before any listing.
- Each re-checked home also gets one more `get()` of its root.

Count per abandon, on this head: `1 + (homes rechecked whose binding names a root that is not listed) + (all ENDED/ORPHAN_EXPIRED homes, if the first listing failed)` RAW passes. That is 0 if there are no homes. The other homes are rechecked from the shared set.

#4414 says the sweep "lists every Task once per session home". On `269c8251` the listing is shared, and only the cases above list again. Whether #4414 described an older head, or a store where most homes are expired orphans, is UNKNOWN.

### 3.2 Worktree cleanup (`task_end_worktrees.py`)

The scan:

- `default_environment` → inner `task_records`. On a one-pass store it calls `store.scan_records()`: one read per record, FULL for this project's records. Any error raises. Otherwise it runs `store.task_ids()` (RAW) and then `get()` of each ID (FULL), so this project's records are read twice.
- `task_records` raises on any unreadable record. `_handle` then keeps the worktree with `FACT_UNKNOWN`.

The repeat:

- `end_task_worktrees` loops over `worktree_names(record).entries`, the Developer, Reviewer and AI Debug worktree names stored in the abandoned record. `_handle` calls `environment.task_records()` **once per name** that gets past all of these:
  - the Task has ended (`_record_ended`: an abandoned Task counts as ended when `task_status.derive_state` gives `ABANDONED`, which is in `ENDED_STATES`; `task_status.py` was not read);
  - the registry record is valid;
  - the project matches;
  - the name is not `_already_gone`.

  How many names a Task has is UNKNOWN (`task_worktree_names.py` was not read).
- The comment in `task_records` states the intent: "#3353: each call is still a fresh look at the store, reading each record once."

Questions answered from each snapshot, per name (all in memory, with no further store reads):

- `_users_of` (called twice, by `_all_tasks_ended` and `_is_evidence`): which records use this worktree, by `task_id == name` or by `worktree_names(record).names()`. If none does, the answer is unknown and the worktree is kept.
- `_all_tasks_ended` → `line_end` for each user: has that user's `continues` line ended? Each `line_end` rebuilds `_task_lines` over every record.
- `_ended_with_ids`: the repair/correction closure of the ended Task, used only when it merged. An abandoned Task did not merge, so this returns early after `_ended_task_merged` loops over the snapshot.
- `_is_evidence` → `_refusal_sensitive`: does any user carry a `*_SENSITIVE` refusal or `DEVELOPER_RESULT_PERSISTENCE_REJECTED`?
- `_recorded_squash`, only when `_unique_commits` is True: the ended Task's own merge record. It returns None for an abandoned Task.

Not store reads, but repeated per name: `_process_uses` (one `lsof` over the whole host), `_unique_commits`, `_has_unsaved` and `project_git_reads_safe` (Git subprocesses), and, for a deletion, the lifecycle script. How their cost compares with the store scan is UNKNOWN.

### 3.3 Options for call A (answers kept the same)

- **A1. One snapshot per cleanup call.** `end_task_worktrees` reads `task_records()` once, at the first name that reaches it, and passes the list to each `_handle`. With no concurrent writer the answers are the same. This cuts the FULL passes from the number of names reaching `task_records` to 1. It does change one property: today each name gets a fresh look. With A1, a Task that another process writes between two names is seen at the first name's snapshot time, not the second's. The window grows from one name to the whole loop. The PM or Owner would need to accept this, or the option should keep a fresh look only before the lifecycle `remove` (for example, re-check `_users_of` with a fresh `task_records()` only for a name about to be deleted). That variant reads the store once, plus once per deleted name, and never once per kept name.
- **A2. One store pass for both sweep and cleanup.** `scan_records` lists exactly the IDs that `task_ids()` lists (an unreadable record stays in, with its error). So the sweep's shared set could be the ID set of one `scan_records()` taken after the abandon write, and the same entries could feed the cleanup's first `task_records()`. Between the sweep and the cleanup the command itself writes no Task record (the sweep removes session homes only), so the answers are the same unless another process writes. This turns one RAW pass plus one or more FULL passes into one FULL pass. It needs a shared hand-over between `gw_agent_sessions.sweep` and `task_end_worktrees.default_environment`. Today `known_task_ids` already lets the sweep accept a set.
- **A3. Re-check sweep membership for one root, not the whole store.** For the per-home re-list in `sweep`, "is the root listed?" is the same answer as all of these together:
  - `_safe_identifier(root, TASK_ID)` (the `_all_task_ids` name filter);
  - the file is present in `_all_task_ids()` (LIST, no record read);
  - `TaskStore.continues_visible(root)`, which applies the project rule to one record and lists an unreadable one, as `task_ids()` does.

  This replaces a RAW pass per re-checked home with LIST plus one record. The same rule could replace the first shared listing too: one record per home instead of the whole store.
- In-memory work only, with the same answers and no change to store reads: build `_task_lines` and a worktree-name → users map once per snapshot instead of once per user and per name.

Not the same answer: `completion_d6_task_ids` and `continues_index` cannot replace the cleanup scan. `_users_of` needs every record's full worktree names, not only `completion.executor_task_id`. `_task_lines` treats a duplicate or malformed record as doubt. And `task_records` treats a record that fails `_validate` as unreadable, which a RAW-only reader would not.

## 4. Call B: `task advance --plan`

Entry point: `task_submission_cli.run_task_advance` with `--plan`. Before the plan, these run in order:

1. `_command_store` → `check_command_project`: one record, RAW.
2. `pm_caller.check_caller`: UNKNOWN whether it scans (not read).
3. `_pending_split_refusal`: one `get()`.
4. **`_repair_root_task_refusal`**: on a one-pass store, `TaskStore.repair_root_id` (section 2) reads every other record up to the first match. For a Task that is not a repair Task, which is the usual case, that is a full RAW pass with digest and claim checks. Otherwise `_listed_repair_root_id` runs `task_ids()` (RAW) and `get()` of each ID (FULL). **Question:** "Does another Task's repair claim name this Task?" It runs once per call.

Then `task_advance.plan_advance` → `_plan_step` → `_advance_step(plan=True)`. A plan takes no lease and no lock (`run_task_advance` skips `_enter_driver_lock`, and `_advance_step` uses `contextlib.nullcontext()` in place of `continues_summary_hold`). It does no sweep.

- `store.get(task_id)`: one record.
- **Continuation check**: `_newest_live_continuation` → `lineage_counts.continuation_links`. **Question:** "Does a live Task continue this one, and which is the newest?" `lineage_counts.py` was not read. The docstrings of `_newest_live_continuation` and `TaskStore.continues_index` say that on a `TaskStore` this reads only `task_id` and the Tasks that continue it, through `continues_index`. That is LIST, a `stat` of every file, and RAW of each record the summary does not cover. The docstrings also say a plan never writes the summary. So after any record changes, **each plan re-reads every record whose file identity changed since a real advance last wrote the summary**. It runs once per call.
- **`_lineage_ack_start`**: runs even in a plan. Only when the record has `continues`, it calls `lineage_counts.store_records` (per the #3353 test, `scan_records` in one pass, so FULL, with a `STORE_SCAN_MAX` cap). **Question:** "Which earlier Tasks does this correction continue?" (`_earlier_tasks`, which also needs every record's repair claims to find parents.) Then `_dispatched_repairs` makes one `get()` per repair Task reached.
- Conditional, at most once each per call where the read code shows them:
  - `_continuation_result_empty` → `_is_carried_spec_correction_original` → `store_records`. This runs only for a continuation with a `NO_RUN_CHANGES` carried result from a listed route. **Question:** "Is this an established PM_SPEC_CORRECTION original?" (`task_submission_cli._claimed_repair_task_ids` and `_is_psc_original`).
  - `_test_fail_count` → `lineage_counts.lineage_counts`, reached through `_test_family_used_up` on the EC2/CI test-repair branch. **Question:** "How many test repairs has this chain used?" Its scan shape is UNKNOWN.
  - `_closed_train_member_head` → `merge_train_store`: UNKNOWN.
  - The `store_records` calls in the ack path (`_closed_lineage`, and the `_sole_repair_owner` check of the lineage ack) sit behind `_ack_consumed_events`. A plan replaces that with `_plan_unacked`, so as far as was read a plan does not reach them.
- `_advance_step` and the code it calls (14,376 lines) were not read in full. Other scans on project-mode, review, CI or D6 branches are UNKNOWN.

Repetition: no loop in the read code repeats a scan within one plan. One plan can still make 2 to 4 separate full passes: `repair_root_id`, the continuation check (when the summary is stale), `_lineage_ack_start`'s `store_records`, and a second `store_records` for the spec-correction check. Every `task advance --plan` call repeats them all.

### 4.1 Options for call B

- **B1. One `store_records` snapshot per `_advance_step`.** Keep the first `store_records` result (from `_lineage_ack_start`) in `ack_context` and pass it to `_is_carried_spec_correction_original`. A plan is advisory by contract ("the real advance decides again under its own locks"), so one snapshot per plan answers what two snapshots answer when the store does not change during the call. This removes the second FULL pass where both run.
- **B2. Answer the repair-root question from the same snapshot, at the same strictness.** `repair_root_id` fails only on a read, digest or repair-claim fault. A FULL snapshot also fails on a `_validate` fault in an unrelated record, which would give `REPAIR_COUNT_UNAVAILABLE` where today there is none. So the same answer needs either a RAW snapshot with the same per-record checks, shared with the later readers (each then validating only the records it uses), or a stat-keyed summary of `repair_task_id` claims built like the `continues_index` sidecar. That summary does not exist yet.
- **B3. Keep the continues summary current so plans read only what changed.** The summary is written only under the continues lock. A plan's cost therefore depends on how recently a real advance (or another lock holder) rewrote it. A plan refreshing it would be a write, which `plan_advance` forbids, so this is a question of when real advances run, not a code change for the plan. How much stale summaries cost in practice is UNKNOWN.

## 5. Call C: `task idle-note`

Entry point: `idle_route_notes.run_idle_note` → `record`. The CLI module that dispatches it was not found in `task_submission_cli.py` and is UNKNOWN. It builds `TaskStore()`, which is a command store.

1. `_refuse_pm_needed` → `idle_route_reminder.pm_needed(store, rescan=True)`. **Question:** "Which routes hold a Task that needs the PM, and which Tasks are unattributed?" This module's docstring says the scan is "taken afresh here", so this is the full scan. Its reader (`get`, `scan_records`, `TaskStatusIndex` or raw reads) is UNKNOWN, because `idle_route_reminder.py` was not read. **Any exception, or a None result, becomes `IDLE_NOTE_PM_NEEDED_UNREADABLE`**, and the exception type is discarded.
2. If the route holds Tasks: `_gone_tasks` (one `get()` per held Task, plus `pm_session_liveness.session_shown_gone`) and `_step_entries` (one RAW read per held or unattributed Task, plus `read_child` reads for repair children). These read only the listed Tasks, not the whole store.
3. `_route_state` → `idle_route_reminder._full_scan(store, False)`. The docstrings of `_route_state` and `_refuse_pm_needed` say this reuses the scan from step 1 and does not scan again. Whether `rescan=False` really avoids every record read is UNKNOWN. Then `_holds_unreadable_run` reads each Task with an unreadable summary (RAW), and `_route_view` runs (UNKNOWN).
4. `_update`: the notes sidecar, under its own lock.

Repetition: one full scan per call according to the docstrings, with no loop. On 2026-12-19 a call ran for over 5 minutes and ended `IDLE_NOTE_PM_NEEDED_UNREADABLE`. From reading alone, that outcome only shows that step 1 raised or returned None. Whether the time went on the scan itself, on a wait, or on both is UNKNOWN. Waits visible in the read code are:

- the `TaskStatusIndex` rebuild lock, which waits up to `_REBUILD_LOCK_TIMEOUT_SECONDS` = 900 s, if `pm_needed` uses that index (UNKNOWN);
- `_read_raw_at` contention retries, which end in `TASK_STORE_BUSY`.

### 5.1 Options for call C

- **C1. Confirm the single scan first.** If `_full_scan(store, False)` reuses step 1's scan as the docstrings say, there is no repeat to remove. The cost is then one pass over the store, and only a cheaper per-record reader can lower it.
- **C2. A stat-keyed projection for the PM-needed question.** The existing `TaskStatusIndex` keys entries by file `stat` and re-reads only changed files, but it stores only `created_at`, `pm_session_id`, the inbox state and a TUI row. `pm_needed` needs the Developer route, state and next step, so the index as it stands does not give the same answer. Adding a projection for it, kept fail-closed like the inbox one (`_inbox_summary` returning None means a full read), would cut an unchanged store to one `stat` per record. That is new code.
- **C3. A RAW reader in place of a FULL one, only where the answer is the same.** If `pm_needed` reads records through `get()`, a record that parses but fails `_validate` is "unreadable", and so unattributed or in doubt. A RAW reader would see it as readable, which is not the same answer. So C3 applies only to fields read from records that a later `get()` re-validates, as `completion_d6_task_ids` requires of its callers.

## 6. Why the two readers named in #4414 do or do not help

- `continues_index` answers only the `continues` link, plus doubt. It already serves call B's continuation check. It does not answer call A's "who uses this worktree" or "has the last link ended", and the sweep's membership question is about every Task, not links. In call B it could serve `_earlier_tasks` only for the `continues` part, because the repair-claim parents still need every record.
- `completion_d6_task_ids` answers "whose `completion` names this D6" with a RAW pass. It is still a full pass, and it is narrower than `_users_of` (no developer, reviewer or debug names, no `task_id == name`), so it is not a same-answer replacement in call A.

## 7. Tests that pin present behaviour

Read for this note:

- [`test_store_scan_one_pass_3353.py`](../../tools/llmtool/tests/test_store_scan_one_pass_3353.py). It counts `TaskStore._read_raw_at` calls for each of `lineage_counts.store_records`, `task_end_worktrees.default_environment(...).task_records` and `active_pm_inbox._session_records`.
  - On the one-pass path every visible record is read once **per call**. On the listing-then-`get` path this project's records are read twice and another project's record once.
  - Both paths give equal answers. Another project's records are hidden.
  - With an unreadable record, `lineage` gives None, `task_records` raises and the inbox counts one unreadable record. A record that vanishes during the scan gives the same doubt on both paths.
  - `STORE_SCAN_MAX` holds at 2 and 3.
  - A stand-in store, or a replaced `TaskStore` name, falls back to listing then `get`.

  Option A1 or A2 leaves `task_records()` itself unchanged, so this test still holds. What it does not pin is the per-name fresh look in `end_task_worktrees`, which A1 changes.

Found by file name only; their contents were not read, so what each pins is UNKNOWN:

- Call A sweep: `test_gw_agent_sessions.py`, `test_gw_agent_session_home.py`, `test_gw_agent_session_resume_2602.py`.
- Call A cleanup: `test_task_end_worktrees_3364.py`, `test_task_end_hooks_3364.py`, `test_task_end_keep_reason_3364.py`, `test_task_end_already_gone_4077.py`, `test_task_end_merge_order_3989.py`, `test_task_end_squash_evidence_3989.py`, `test_task_end_replaced_task_4025.py`, `test_task_end_second_look_4025.py`, `test_project_debug_worktree_and_task_end_2793.py`.
- Call B: `test_task_advance_plan.py`, `test_repair_root_check_reads_4380.py`, `test_continuation_check_cost_3353.py`, `test_continues_lock_holder_3353.py`, `test_continues_lock_timing_3353.py`, `test_advance_continuation_check_parallel.py`, `test_advance_continued_task_4116.py`, `test_lineage_continues_read_doubt.py`, `test_empty_continuation_result_3490.py`.
- Call C: `test_idle_route_notes.py`, `test_idle_note_pm_needed_3195b.py`.

All are under `tools/llmtool/tests/`.

## 8. Still UNKNOWN from reading alone

- **Which scan dominates** in each call, and how store size, the number of session homes, the number of worktree names per Task, and `lsof`/Git time compare. Nothing was measured.
- The 2026-12-19 idle-note cause: a scan, a lock wait or an exception, and which exception, because `_refuse_pm_needed` discards it.
- The internals of `lineage_counts` (`continuation_links`, `store_records`, `lineage_counts`), `idle_route_reminder` (`pm_needed`, `_full_scan`, `_route_view`), `pm_caller.check_caller`, `merge_train_store` and `task_worktree_names`.
- `_advance_step` branches not read, and any store-wide read inside `TaskStore._update_record` made through another module.
- Whether #4414's "once per session home" was seen on an older head or on a store where most homes are expired orphans.
- How stale the continues summary usually is when a plan runs.
