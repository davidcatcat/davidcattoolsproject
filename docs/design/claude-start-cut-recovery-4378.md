# Claude Developer Start-Cut Recovery (#4378)

Status: design note only. Nothing here is implemented. No code, test, or rule file is changed by this document.

Source: `main` at Task source commit `19ac9f6e` (Issue #4378).

## 0. Scope and evidence rules

Read for this note (the Task `read_paths`):

- `docs/design/recovery-deadlock-2415.md`
- `docs/design/start-failure-retry-2188.md`
- `docs/guides/pm-recover-interrupted-claude-repair-start.md`
- `tools/llmtool/llmtool/developer_run_place.py`
- `tools/llmtool/llmtool/direct_reassignment.py`
- `tools/llmtool/llmtool/remote_developer_run.py`
- `tools/llmtool/llmtool/review_repair.py`
- `tools/llmtool/llmtool/start_failure.py`
- `tools/llmtool/llmtool/task_advance.py`
- `tools/llmtool/llmtool/task_drive.py`
- `tools/llmtool/llmtool/task_submission_cli.py`

Not read (outside `read_paths`; any claim depending on their internals is marked accordingly):

- `tools/llmtool/llmtool/review_repair_recovery.py`
- `tools/llmtool/llmtool/place_run.py`
- `tools/llmtool/llmtool/developer_routes/base.py` and `developer_routes/claude.py`
- `tools/llmtool/llmtool/worker_dispatch.py`, `task_store.py`, `lineage_counts.py`, `developer_place_selection.py`

Throughout this note, every statement is tagged as either **Fact (code)** (observed directly in the read files), **Fact (doc)** (observed in the read guide/design docs), or **Reasoning** (analysis, risk assessment, or design proposal).

---

## 1. The case and verification against `main` (`19ac9f6e`)

**The incident (from Task statement / Reasoning):** The command that starts a Claude Developer run (`run_task_claude_delegate`) writes the Task's `developer` record with `state: 'DEVELOPER_DISPATCHING'` and then starts the run. When that command is killed between the two (seen once when the OS stopped a background command for low memory), the Task record remains in `DEVELOPER_DISPATCHING` with `execution: None` and no running process.

Checking the five facts from `97b702fd` against `main` at `19ac9f6e`:

1. **Start-failure retry admission (`97b702fd`: "admits only a start failure that is recorded as blocked"):**
   - **Fact (code) — nuance/correction:** `run_task_retry_start` (`task_submission_cli.py:15836-15841`) calls `start_failure.retry_checks(task)` for Claude. `start_failure.retry_checks` (`start_failure.py:1014-1040`) first calls `record_checks(record)` (which requires `state == 'BLOCKED'` and `error_code in START_FAILURE_CODES`), and also admits:
     - two remote pre-launch shapes stored as `state == 'DEVELOPER_UNAVAILABLE'`: `is_remote_no_free_place_start` (`REMOTE_HOST_BUSY`, `REMOTE_HOST_HELD`, `start_failure.py:56-69, 311-329`) and `is_remote_prepare_start` (`REMOTE_PREPARE_CODES` with `error_cause == 'REMOTE_D6_UNCHANGED'`, `start_failure.py:94-110, 332-352`);
     - `BLOCKED` no-change quota stops (`_quota_retry_checks`), empty status/auth failures (`_status_failure_retry_checks`), and (with `--add-read-path`) `CLAUDE_NO_CHANGES` on `child`/`replan` (`scope_stop_retry_checks`).
   - **Fact (code):** For a record in `state == 'DEVELOPER_DISPATCHING'`, `record_checks` fails at check 1 (`developer.get('state') == 'BLOCKED'`, `start_failure.py:260-264`), and `retry_checks` also fails at check 1 (`is_remote_no_free_place_start` and `is_remote_prepare_start` require `DEVELOPER_UNAVAILABLE`). `run_task_retry_start` therefore refuses with `START_RETRY_NOT_START_FAILURE` (`task_submission_cli.py:15629-15632, 15840-15841`).

2. **Claude delegate refusal (`97b702fd`: "refuses a record that is still dispatching"):**
   - **Fact (code) — confirmed:** `run_task_claude_delegate` (`task_submission_cli.py:11118-11120`) checks `previous.get('provider_profile') == 'claude' and previous.get('state') == 'DEVELOPER_DISPATCHING'` and raises `LLMToolError('Claude outcome is ambiguous; replay refused')`.

3. **Repair claim recovery (`97b702fd`: "refuses because the process status reads unknown"):**
   - **Fact (code) / Fact (doc) — confirmed (with scope note):** `task_submission_cli.py:4403-4415` dispatches `task repair --recover-claim` to `review_repair_recovery.recover_unknown_claim` (`review_repair_recovery.py` is outside `read_paths`). `docs/guides/pm-recover-interrupted-claude-repair-start.md:17` states that `--recover-claim` refuses with `REPAIR_RECOVERY_EVIDENCE_INVALID` because the process status reads unknown. Separately, `task_advance.unknown_repair_reason` (`task_advance.py:8009-8034`) requires `developer.get('state') == 'DEVELOPER_OUTCOME_UNKNOWN'` and `execution.get('cleanup_status') == 'CONFIRMED'`, returning `'REPAIR_NOT_LAUNCHED_OR_STATE_CHANGED'` for `DEVELOPER_DISPATCHING`.

4. **Direct reassignment (`97b702fd`: "refuses because the Claude route writes no prepared boundary"):**
   - **Fact (code) — confirmed:** `direct_reassignment.replacement_candidate` (`direct_reassignment.py:64-72`) returns `False` for Claude because `'claude'` is not in `AGENTS` (`{'opencode': 'opencode-developer', 'agy': 'agy-developer'}`, `:13`). Inside `direct_reassignment.inspect` (`direct_reassignment.py:185-187, 220-222`), `profile` must be in `AGENTS`, and for `state == 'DEVELOPER_DISPATCHING'`, `previous.get('dispatch_boundary') != 'PREPARED'` refuses `DIRECT_REASSIGN_LAUNCH_UNVERIFIED`. Claude's `developer` dict (`task_submission_cli.py:11264-11281, 11329-11331`) writes no `dispatch_boundary` field.

5. **PR 4390 abandon workaround (`97b702fd`: "abandoned repair Task with no outcome... reads as unavailable; cost: stranded claim stays counted; no such way for a first Task"):**
   - **Fact (code) — confirmed:** `task_advance.derive_repair_state` (`task_advance.py:7911-7956`) checks `abandoned = repair_record.get('abandonment') is not None` and returns `'UNAVAILABLE'` when `state == 'DEVELOPER_DISPATCHING'` (line `7953-7954`, instead of `'RUNNING'`). In `task_advance.decide` (`:8716-8721`), `repair_state == 'UNAVAILABLE'` routes to `'REPAIR_RETRY'` (unless an open dispute or withdrawn findings take precedence), which opens a new counted claim and marks the old `DISPATCHED` claim `'FAILED'` (`review_repair.py:2646-2652`).
   - **Fact (code):** `review_repair.repair_review` counts all attempts in the family (`attempts = stored`, `:2344-2354`, `:2607-2611`), so the `FAILED` claim stays counted against `repair_max` / `test_fail_max`.
   - **Fact (code):** For a non-repair Task (first Task, `REPLAN`, or `child`), `task_advance.decide` (`:8653-8658`) returns `'DEVELOPER_ATTENTION'` when `developer.state != 'DEVELOPER_RESPONDED'`. Abandoning a first Task ends it rather than retrying it.

---

## 2. Where `DEVELOPER_DISPATCHING` is written, where the run starts, and what evidence exists afterwards

### 2.1 Exact sequence in `run_task_claude_delegate`

- **Fact (code):** In `tools/llmtool/llmtool/task_submission_cli.py`:
  1. **First CAS (`DEVELOPER_PENDING`):** `_delegate_chain_gate` runs `store.d6_bind_compare_and_update` (`:11303-11309`, or `_start_retry_claim` on a retry at `:11297-11300`), writing `developer` with `state='DEVELOPER_PENDING'`, `execution=None`, `artifact=None`, `error_code=None`, and `completion` with `state='WAITING_EXECUTOR'`.
  2. **Place-selection sidecar (non-deferred):** If `not defer_first`, `developer_place_selection.record(store, task, developer, selection.first)` runs (`:11316-11317`). If `setting_refusal is not None`, it returns early via `_record_claude_remote_outcome` (`:11320-11324`).
  3. **Dispatching write (`DEVELOPER_DISPATCHING`):** At `:11329-11331`:
     ```python
     developer.update(state='DEVELOPER_DISPATCHING', provider_type='claude-cli', model=model,
                      model_provenance=_model_provenance(claude_profile, model))
     store.update(task['task_id'], developer=developer)
     ```
     No `run_place` field is written here (`:11196-11198`: `place_record` is written only with the outcome).
  4. **Pre-run binding check:** `validate_binding()` runs (`:11332-11343`).
  5. **Run start — Remote branch (`claude_route == CLAUDE_ROUTE_REMOTE`, `:11376-11449`):**
     - Loops over `remote_entries`; checks `route_gate()`; sets `place_record = developer_run_place.host(...)` in memory (`:11420`); calls `run_remote_claude(...)` (`:11421`), which calls `remote_developer_run.run_remote_developer`.
     - In `remote_developer_run.run_remote_developer` (`remote_developer_run.py:1348-1450`), it acquires local host/place `flock`s (`_admit_host_place`), creates `remote_dir` (`remote_run_dir.prepare`, `:1393`), and only inside `tracked_process_transport` (`:1430-1449`) does it persist the local host hold file (`_persist_host_hold` with `host`, `user`, `remote_dir`, `base`, `launch_record_path` at `:1436-1446`) and invoke SSH to run the host script (which writes `launch_record_path` on the remote host).
  6. **Run start — Local Mac branch (`remote_run is None`, `:11450-11515`):**
     - Either direct `CLAUDE_ROUTE_MAC` or `full_to_mac` fallback (`:11448-11464`).
     - Calls `place_run.run(..., executor)` (`:11500-11510`), where `LocalExecutor` runs `run_route` with `on_child: mark_mac_started` (`:11479-11488`). `mark_mac_started` sets `place_record = developer_run_place.mac()` in memory only once `Popen` returns (`:11480-11485`).
  7. **Outcome write:** Only after `run_remote_claude` or `place_run.run` returns or raises does `run_task_claude_delegate` update `developer` again (`:11555`, `:11605`, `:11641`, `:11674`, `:11678`).

### 2.2 What evidence exists afterwards

- **In the Task record alone:**
  - **Fact (code):** While a Claude run is legitimately running (locally or remotely), the Task record holds `developer.state == 'DEVELOPER_DISPATCHING'`, `developer.execution is None`, `developer.artifact is None`, `developer.error_code is None`, and no `developer.run_place`.
  - **Reasoning:** Therefore, the Task record alone is **indistinguishable** between (a) killed between `:11331` and run start, (b) still running, and (c) killed *after* starting the child/remote process.

- **For a local Mac run:**
  - **Fact (code):** `d6_unchanged` (`task_submission_cli.py:14338-14362`) can check whether the D6 worktree is clean and `HEAD == developer.source_sha`.
  - **Reasoning:** A clean D6 does **not** prove no run started: a live `claude` process that has not yet edited files, or a process killed after starting, also leaves a clean D6. Today on `main`, local Claude runs write **no** write-ahead launch record, PID/lock file, or cancel-claim fence before `Popen` (`place_run.py` and `developer_routes/base.py` were not read, so any internal launcher state there is not established, but `task_submission_cli.py` records nothing to the Task or D6).

- **For a run at a remote place:**
  - **Fact (code):** If the delegate reached `tracked_process_transport` (`remote_developer_run.py:1436-1449`), a local host hold file exists under `_lock_dir()` (`_host_hold_path`, containing `launch_record_path` and `remote_dir`), and the remote host's `launch_record_path` may hold `{"decision": "launch", "boot_id": ...}`, `{"decision": "cancel"}`, or be absent.
  - **Fact (code):** `_attempt_cancel_claim` (`remote_developer_run.py:802-830`, running `_HOST_CANCEL_CLAIM_SCRIPT` `:186-277`) atomically creates `{"decision": "cancel"}` via `os.link` on `launch_record_path`:
    - If it returns `('CANCELLED', None)`, no launch decision was ever written on the host and any late SSH launch for that `remote_dir` is fenced out.
    - If it returns `('LAUNCHED', boot_id)`, a launch occurred; `_HOST_HOLD_CHECK_SCRIPT` (`:92-184`) proves termination only if `<launch_record_path>.terminated` exists for `boot_id` or the host `REBOOTED`.
  - **Reasoning:** There are two gaps even for remote runs:
    1. If the delegate was killed between `:11331` (`DEVELOPER_DISPATCHING`) and `:1436` (`_persist_host_hold`), no host hold file exists and `launch_record_path` is not recorded on the Task.
    2. If `defer_first` was True (`task_submission_cli.py:11179-11180, 11316`), `developer_place_selection.record` was also deferred until after `run_remote_claude` returned (`:11433`), so the Task sidecar does not even record whether the run targeted a remote host or the Mac.

---

## 3. Options for direct recovery

All options are evaluated against the three design constraints:
1. **No time limit** decides that a run is dead.
2. **Replay is allowed only on evidence that no run exists or ever started**, never on a declaration.
3. **Nothing is forced and no counted repair is given back without a record.**

### Option 1: Add nothing; keep the PR 4390 `task abandon` + `task advance` path

- **What it changes:** Nothing in code. Repair Tasks use `docs/guides/pm-recover-interrupted-claude-repair-start.md` (`task abandon` on the stranded repair Task, then `task advance` on the original Task). Non-repair Tasks have no direct recovery (a root Task would need a new Task; a `child` or `REPLAN` Task cannot be continued via `record-pm --continues` per `start-failure-retry-2188.md:84-86`).
- **What must be proved before replay:**
  - **Fact (doc):** The guide asks the PM to check manually (read-only) that the run was local, the D6 is clean at `source_sha`, no process is running, and the record shows no execution.
  - **Reasoning:** None of those checks are machine-enforced or fenced by llmtool; `task abandon` itself only records abandonment, and `derive_repair_state` (`task_advance.py:7953-7954`) turns `DEVELOPER_DISPATCHING` into `UNAVAILABLE` unconditionally when `abandonment is not None`.
- **How it could go wrong:**
  - **Replay over a live run / double execution:** Because `abandon` does not fence the in-flight delegate or `Popen`, abandoning a `DEVELOPER_DISPATCHING` repair Task while its process is still alive (or suspended) causes `task advance` to launch a second repair on the same D6.
  - **Stranded claim stays counted:** The abandoned attempt's claim becomes `FAILED` and still counts against `repair_max` / `test_fail_max`.
  - **No recovery for non-repair Tasks or remote runs:** First Tasks, `REPLAN`s, and `child` Tasks have no retry path, and the guide explicitly excludes remote runs.

### Option 2: Write-ahead launch boundary + atomic cancel-claim fence (local and remote) + `task retry-start` admission

- **What it changes:**
  1. **Write-ahead boundary on `developer` (`task_submission_cli.py`, `task_store.py`):**
     - When `run_task_claude_delegate` writes `DEVELOPER_DISPATCHING`, it also writes a pre-launch boundary (e.g., `dispatch_boundary: 'PREPARED'`—mirroring `direct_reassignment.py:71`—plus a unique `launch_fence_id` / local lock path, and for remote runs the chosen `place_record` / `launch_record_path` once known, or keeps `PREPARED` until immediately before `Popen` / `tracked_process_transport`).
     - Immediately at the spawn boundary (inside `LocalExecutor` / `run_route` before `Popen`, or before `tracked_process_transport` on remote), llmtool atomically claims the fence (e.g. CAS `dispatch_boundary` from `'PREPARED'` to `'LAUNCHING'` on the Task record, or exclusive-create of a local launch-record file analogous to `remote_developer_run.py` `_HOST_CANCEL_CLAIM_SCRIPT`). If the fence was already `CANCELLED`, the launcher refuses to spawn and exits cleanly.
  2. **Recovery / cancel-claim (`start_failure.py`, `worker_dispatch.py`, `task_submission_cli.py`):**
     - A new recovery path (either `task retry-start` extended to `DEVELOPER_DISPATCHING`, or `task recover-start` that transitions a proven never-started `DEVELOPER_DISPATCHING` record to `BLOCKED` with a new start-failure code such as `CLAUDE_START_INTERRUPTED_NOT_LAUNCHED`, which `task retry-start` then retries via existing `START_RETRY`).
     - Before allowing the transition/retry, llmtool atomically writes the `CANCELLED` fence:
       - If `dispatch_boundary == 'PREPARED'` (never reached the spawn/transport boundary): CAS `PREPARED -> CANCELLED` under the chain lock, verifying `execution is None` and `d6_unchanged`.
       - If remote `tracked_process_transport` was reached (`launch_record_path` recorded): call `remote_developer_run._attempt_cancel_claim` and accept **only** `('CANCELLED', None)` (plus `d6_unchanged` and `execution is None`). Unreachable host or `LAUNCHED` refuses.
  3. **Advance visibility (`task_advance.py`):**
     - `derive_repair_state` / `derive_advance_repair_state` can surface a recoverable `DEVELOPER_DISPATCHING` (with `dispatch_boundary == 'PREPARED'` and no launch) as `START_FAILED` (or keep `RUNNING` until the PM runs the recovery command, avoiding any silent auto-retry).
- **What must be proved before replay is allowed:**
  - **Reasoning:** (1) `developer.state == 'DEVELOPER_DISPATCHING'`, `execution is None`, `artifact is None`, `usage is None`, `_nothing_later_started(record)`; (2) atomic fence proof that no spawn/transport ever crossed the boundary (`PREPARED -> CANCELLED` CAS or remote `_attempt_cancel_claim == 'CANCELLED'`); (3) live `d6_unchanged` is `True`. No time limit is ever used.
- **How it could go wrong:**
  - **Window between fence claim and `Popen`:** If the fence transitions `PREPARED -> LAUNCHING` *before* `Popen` and the process is killed *between* those two lines, the record is `LAUNCHING` with no `CANCELLED` proof. Under fail-closed rules, that narrower window stays unrecoverable without an Owner/Advisor exception—**Reasoning:** this is safe (never runs twice) and shrinks the unrecoverable window from seconds/minutes (profile/boundary/remote-prep) down to a single syscall, or to zero if the fence file is passed into the child/wrapper.
  - **Remote host unreachable:** `_attempt_cancel_claim` returns `('UNKNOWN', None)` if SSH fails; the recovery must fail closed and refuse replay until the host answers `CANCELLED`.
  - **Legacy records:** Records written before this change have no `dispatch_boundary` and no `launch_record_path`, so they cannot prove "never started" and must remain ineligible (keeping Option 1 as fallback for legacy repair Tasks).

### Option 3: Process-liveness + D6-clean recovery (PID/process-table check without a launch fence)

- **What it changes:** Record the delegate's PID (and/or child PID) in `developer.execution` when writing `DEVELOPER_DISPATCHING`, and allow `task retry-start` when the recorded PID is no longer alive in the OS process table and `d6_unchanged` is True.
- **What must be proved before replay:** Recorded PID is not running, `execution` has no result, `d6_unchanged` is True.
- **How it could go wrong:**
  - **Violates the core constraint:** A dead PID only proves the delegate process is gone *now*; it does **not** prove no run ever started. The delegate could have spawned `claude` (which detached or became a background/remote process) or started a remote SSH run whose remote `claude` process is still running on the remote host.
  - **PID reuse:** OS PIDs wrap and can be reused by an unrelated process (false alive) or recycled after a child exits (false dead).
  - **No fence against a suspended process:** If the delegate was `SIGSTOP`ped rather than `SIGKILL`ed, or slow, a liveness check without an atomic fence risks double execution.

---

## 4. Recommendation

**Reasoning:** Recommend **Option 2** (write-ahead `dispatch_boundary` + atomic `CANCELLED` fence, surfaced through `task retry-start` / `START_RETRY`), keeping **Option 1** (`task abandon` + `task advance`) only as the documented fallback for **legacy** `DEVELOPER_DISPATCHING` repair Tasks that lack the boundary.

Why Option 2 fits all constraints:
1. **No time limit:** Recovery depends solely on the atomic `PREPARED -> CANCELLED` CAS (or remote `_attempt_cancel_claim == 'CANCELLED'`), `execution is None`, and `d6_unchanged`.
2. **Evidence-only replay:** A replay is admitted only when the fence proves no process was launched and prevents any late/suspended process from launching afterward. Legacy records without a boundary are refused (`fail closed`).
3. **No forced mutation / no unrecorded repair refund:** Repair Tasks are retried in-place via `START_RETRY` (already uncounted because no second repair claim is created, `start-failure-retry-2188.md` §5), and first/REPLAN/child Tasks get the exact same direct recovery without needing `task abandon`.

---

## 5. Cut into small pieces

1. **Piece 1 — Write-ahead boundary & local/remote fence metadata (no recovery command yet)**
   - **Files:** `tools/llmtool/llmtool/task_store.py`, `tools/llmtool/llmtool/task_submission_cli.py`, `tools/llmtool/llmtool/remote_developer_run.py` (if exposing/persisting `launch_record_path` before `tracked_process_transport`).
   - **Change:** Add optional `dispatch_boundary` (`'PREPARED'`, `'LAUNCHING'`, `'CANCELLED'`) on Claude `developer` records. Write `'PREPARED'` at `DEVELOPER_DISPATCHING`, transition `'PREPARED' -> 'LAUNCHING'` at the exact pre-`Popen` / pre-`tracked_process_transport` boundary, and refuse to launch if already `'CANCELLED'`.
   - **Tests:** `tools/llmtool/tests/test_claude_launch_boundary.py` — test `PREPARED -> LAUNCHING` transition, launch refusal when `CANCELLED` is already recorded, and unchanged behaviour for normal/failed runs (injected `route_runner` / transports, no credential-shaped strings).

2. **Piece 2 — Pure predicate & dispatch-gate admission (`START_RETRY` / `START_CANCELLED`)**
   - **Files:** `tools/llmtool/llmtool/start_failure.py`, `tools/llmtool/llmtool/worker_dispatch.py`, `tools/llmtool/llmtool/task_store.py`.
   - **Change:** Define `CLAUDE_START_INTERRUPTED_NOT_LAUNCHED` (or admit `DEVELOPER_DISPATCHING` with `dispatch_boundary == 'CANCELLED'` and `execution is None` in `start_failure.record_checks` / `retry_checks` and `worker_dispatch._start_retry_valid`). Ensure legacy `DEVELOPER_DISPATCHING` without `dispatch_boundary == 'CANCELLED'` is still refused.
   - **Tests:** `tools/llmtool/tests/test_start_failure.py`, `tools/llmtool/tests/test_worker_dispatch_start_retry.py` — pin that `PREPARED`/`LAUNCHING`/absent boundary are refused, `CANCELLED` + `execution: None` + clean D6 passes, and any non-null `execution`/`artifact`/`usage` is refused.

3. **Piece 3 — Recovery / fence-cancellation CLI wiring & remote cancel-claim**
   - **Files:** `tools/llmtool/llmtool/task_submission_cli.py` (`run_task_retry_start` or `run_task_recover_start`, plus `run_task_claude_delegate` `expected_failed_developer` handling).
   - **Change:** Under the chain/D6 locks, verify `DEVELOPER_DISPATCHING`, `execution is None`, `d6_unchanged`, and atomically perform `PREPARED -> CANCELLED` (or remote `_attempt_cancel_claim` == `'CANCELLED'`), then hand off to `START_RETRY` (for first, `REPLAN`, `child`, and repair Tasks alike).
   - **Tests:** `tools/llmtool/tests/test_task_retry_start.py` — test interrupted local `PREPARED` recovery (first Task, `REPLAN`, repair Task), interrupted remote `CANCELLED` recovery, refusal on `LAUNCHING`, refusal on unreachable remote host, refusal on dirty D6, and refusal on legacy record without `dispatch_boundary`.

4. **Piece 4 — Advance & guide updates**
   - **Files:** `tools/llmtool/llmtool/task_advance.py`, `docs/guides/pm-recover-interrupted-claude-repair-start.md`.
   - **Change:** Update `derive_advance_repair_state` / `derive_repair_state` (if surfacing recoverable `DEVELOPER_DISPATCHING` with `PREPARED`/`CANCELLED` as `DEVELOPER_START_FAILED` with `next: task retry-start ...`) and update the PM guide to prefer the direct recovery for new Tasks while keeping `task abandon` for legacy records.
   - **Tests:** `tools/llmtool/tests/test_task_advance_start_failure.py` (or existing advance start-failure test module) — pin `DEVELOPER_START_FAILED` vs `WAITING_REPAIR` for `PREPARED` vs `LAUNCHING` / legacy `DEVELOPER_DISPATCHING`.

---

## 6. Open questions for the Advisor or the Owner

1. **Advisor (technical):** Should `task retry-start` perform the `PREPARED -> CANCELLED` fence transition directly, or should a separate `task recover-start` (or `task cancel-start`) step move `DEVELOPER_DISPATCHING` (`PREPARED`) to `BLOCKED` (`CLAUDE_START_INTERRUPTED_NOT_LAUNCHED`) so `task retry-start` keeps its existing `BLOCKED`-only precondition?
2. **Advisor (technical):** For a local Mac run, is a TaskStore CAS `PREPARED -> LAUNCHING` immediately before `Popen` sufficient, or should `LocalExecutor` / `run_route` also use an exclusive local launch-record file (mirroring `remote_developer_run.py`'s `launch_record_path` + `os.link`) so the fence sits even closer to `Popen`?
3. **Advisor / Owner (policy & scope):** For `task advance` on a repair Task stuck in `DEVELOPER_DISPATCHING` with `dispatch_boundary == 'PREPARED'`, should `task advance` stop with `DEVELOPER_START_FAILED` (requiring PM `task retry-start`), or keep returning `WAITING_REPAIR` until the PM inspects it (since a live delegate in `PREPARED` before `LAUNCHING` might still be running)?
4. **Owner (policy — #4377 / #4378):** For **legacy** `DEVELOPER_DISPATCHING` repair Tasks (recorded before `dispatch_boundary` exists) that had to use the PR 4390 `task abandon` path, should the stranded `FAILED` claim remain counted (as Option 1/2 keep it), or does #4377 require a separate Owner-authorized gate-fault/reclassification record?
