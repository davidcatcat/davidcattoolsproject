# Design note: session-shaped runs in the one-run mechanism (#4203)

Status: design note only. It changes no code, no rule file and no dispatch authority, decides nothing for the Owner and turns no setting on. [worker-dispatch.json](../../tools/llmtool/worker-dispatch.json) stays the sole source of dispatch authority.

Source commit: `94b9b47cb17da351a9e4a7cad96cc006e06386f7` (checked against the files read below; the task's factual summary also cites `a1493991`).

## How this note separates code facts from reasoning

Statements marked **[Read]** come directly from files in `read_paths` read in this session. Statements marked **[Reasoning]** are the writer's design analysis or proposals. Anything not in `read_paths`—including `review_transcript.py`, `review_session_stop.py`, `dispute_arbiter.py`, `task_advance.py`, `remote_developer_run.py`, `place_run_history.py`, `d6_worktree_lifecycle.py`, and unread lines of `task_submission_cli.py`—is **UNKNOWN** and marked as such where relevant.

Files read for this note:
- [place-ability-test-place-4139.md](place-ability-test-place-4139.md)
- [remote-reviewer-4028.md](remote-reviewer-4028.md)
- [place_run.py](../../tools/llmtool/llmtool/place_run.py)
- [deployment_setting.py](../../tools/llmtool/llmtool/deployment_setting.py)
- [high_debug.py](../../tools/llmtool/llmtool/high_debug.py)
- [review_dispatch.py](../../tools/llmtool/llmtool/review_dispatch.py)
- [review_result.py](../../tools/llmtool/llmtool/review_result.py)
- [pm_runtime.py](../../tools/llmtool/llmtool/pm_runtime.py)
- [pm_runtime_codex.py](../../tools/llmtool/llmtool/pm_runtime_codex.py)
- [claude_bg_dispatch.py](../../tools/llmtool/scripts/claude_bg_dispatch.py)
- [test_place_catalogue.py](../../tools/llmtool/tests/test_place_catalogue.py)
- [test_place_run.py](../../tools/llmtool/tests/test_place_run.py)
- [test_place_run_readonly_roles_4203.py](../../tools/llmtool/tests/test_place_run_readonly_roles_4203.py)

## 1. The problem

- **[Read]** `place_run.run` in [place_run.py](../../tools/llmtool/llmtool/place_run.py) executes `start`, `collect` and `clean` in a single synchronous call. `bound` requires all six `BOUND_KEYS` (`wall_seconds`, `prompt_bytes`, `stdout_bytes`, `stderr_bytes`, `changed_entries`, `changed_bytes`) to be whole numbers `>= 1`, and `RunRequest` carries `write_paths`.
- **[Read]** After PR 4300, the five synchronous read-only launchers (`codex-debug` in `high_debug._run_codex`, `claude-debug` in `high_debug._run_claude`, `codex-reviewer` in `review_dispatch._dispatch_codex`, `agy-reviewer` in `review_dispatch._dispatch_agy`, and `claude-reviewer` security in `review_dispatch._dispatch_claude_security`) call `high_debug.run_readonly_process` (via `review_dispatch._review_process` for the reviewers), which uses `place_run.DirectLocalExecutor` with `write_paths=()`.
- **[Read]** Two kinds of run remain outside `place_run.py` on `main`:
  1. **Background-dispatched Claude sessions**: `claude-reviewer` formal review (`review_dispatch.dispatch_review`) and Claude dispute arbiter (`review_dispatch.dispatch_arbiter`), which start a background session via [claude_bg_dispatch.py](../../tools/llmtool/scripts/claude_bg_dispatch.py) and finish asynchronously.
  2. **PM runtime sessions**: `PMRuntime` in [pm_runtime.py](../../tools/llmtool/llmtool/pm_runtime.py) (Claude Code) and `CodexRuntime` in [pm_runtime_codex.py](../../tools/llmtool/llmtool/pm_runtime_codex.py) (Codex), which manage multi-turn sessions under an exclusive lock without `wall_seconds`, `head_sha` or `write_paths`.
- **[Reasoning]** [place-ability-test-place-4139.md](place-ability-test-place-4139.md) (§3.5, step 8b in §4, and `#4203` in §6) calls for Reviewer, Debug and PM to run through `place_run` on `local` (with non-`local` refused until O-7). This note answers how each of the two remaining kinds is represented in `place_run.py` or why it stays outside it.

## 2. Fact-check against `main`

- **Fact 1 (one-run mechanism and PR 4300)**: **[Read]** Confirmed for `place_run.py`, `high_debug.py`, `review_dispatch.py` and `test_place_run_readonly_roles_4203.py`. Note two implementation details: `DirectLocalExecutor` in `place_run.py` accepts `head_sha=None` and `ref=None` when `history='none'` and leaves diff/status checks to the caller; `high_debug.run_readonly_process` fills unused `BOUND_KEYS` with `sys.maxsize` to pass `place_run.bound` and deletes them before calling `process`, then attaches `record['role'] = request.role`. (Whether all five Developer routes in `task_submission_cli.py` use `place_run` locally was not re-read in `task_submission_cli.py` and is **UNKNOWN** from this session's reads, though `place_run.py`'s docstring states Claude and OpenCode use it locally and on hosts.)
- **Fact 2 (Claude formal Reviewer and arbiter)**: **[Read]** Confirmed in `review_dispatch.py` (`_dispatch`, `dispatch_review`, `dispatch_arbiter`), `claude_bg_dispatch.py` (`dispatch`), and `review_result.py` (`record_review_result`, `_complete_claude_claim`). Note that `review_result._complete_claude_claim` handles `KIND_FORMAL` only; how a `DISPATCHED` Claude arbiter claim completes is in unread arbiter/advance code (**UNKNOWN**).
- **Fact 3 (PM runtime)**: **[Read]** Confirmed in `pm_runtime.py` (`PMRuntime`) and `pm_runtime_codex.py` (`CodexRuntime`). `PMRuntime` holds one long-lived `claude -p --input-format stream-json --output-format stream-json ... --permission-mode auto --disallowedTools Skill` process with `_pump_stdout` and `_capture_stderr` daemon threads, an `fcntl.flock` lock (`<key>.lock`), and no `wall_seconds`, `head_sha` or `write_paths`. `CodexRuntime` shares `PMRuntime`'s lock, history and `cwd` validation, and spawns one `codex --cd <cwd> --sandbox workspace-write ... exec [resume <thread_id>]` process per Owner turn with no `background_turn`, `wall_seconds`, `head_sha` or `write_paths`.
- **Fact 4 (#4139 design note)**: **[Read]** Confirmed in [place-ability-test-place-4139.md](place-ability-test-place-4139.md): §3.5 states the PM's `collect` is its session stream with no changed set; §4 step 8b puts Reviewer, Debug and PM through `place_run` on `local`; §6 `#4203` admits PM to `local` only and keeps non-`local` refused until O-7.
- **Fact 5 (PR 4300 judgement)**: **[Reasoning]** Confirmed by inspection: wrapping `claude_bg_dispatch.py` alone in `place_run.run` would bound and clean only the 660s launch helper, not the background Claude session itself; and `PMRuntime` owns session locks, repeated turns and `close()` cleanup that single-shot `place_run.run` cannot express.

## 3. Kind 1: Background-dispatched Claude formal Reviewer and Claude arbiter

### Option 1A: Split-phase session lifecycle in `place_run.py` (Recommended)

- **[Reasoning]** Add explicit session-lifecycle entrypoints in [place_run.py](../../tools/llmtool/llmtool/place_run.py) (`start_session`, `collect_session`, `clean_session`) backed by a `LocalSessionExecutor` (or session methods on `LocalExecutor`), alongside synchronous `run`.
- **What changes (files and functions)**:
  - [place_run.py](../../tools/llmtool/llmtool/place_run.py): add `SessionRequest` / `LocalSessionExecutor` and `start_session`, `collect_session`, `clean_session`; validate `BOUND_KEYS` (where `wall_seconds` covers the dispatch helper and the session-completion window, and `write_paths=()`).
  - [review_dispatch.py](../../tools/llmtool/llmtool/review_dispatch.py): update `_dispatch`, `dispatch_review` and `dispatch_arbiter` to launch via `place_run.start_session`.
  - [review_result.py](../../tools/llmtool/llmtool/review_result.py): update `record_review_result` (and the arbiter completion path, **UNKNOWN** exact function) to call `place_run.collect_session` before completing the claim and `place_run.clean_session` around `review_session_stop.stop_reviewer_session`.
  - [claude_bg_dispatch.py](../../tools/llmtool/scripts/claude_bg_dispatch.py): unchanged launch semantics; optionally accept/report explicit bounds passed by `start_session`.
- **What record each writes and when**:
  - At dispatch (`start_session`): writes a `place_run` session record (`launch_state`, `bounds`, `write_paths=()`, `session_id` once returned) alongside the existing `CLAIMED` -> `DISPATCHED` claim in `TaskStore`.
  - At completion (`collect_session`): records `ok=True, code=PLACE_RUN_ACCEPTED` (or `PLACE_RUN_READ_ONLY_CHANGED` if the Reviewer D6 is dirty) when the verdict is collected.
  - At stop (`clean_session`): records `cleanup_confirmed` from `stop_reviewer_session`'s result.
- **What each refuses**:
  - Refuses missing/invalid `BOUND_KEYS` or non-empty `write_paths` before `claude_bg_dispatch.py` runs (`NOT_LAUNCHED`).
  - Refuses non-`local` place until Owner decision O-7.
  - Refuses `collect_session` if the Reviewer D6 has uncommitted changes or if the session transcript/comment checks in `review_result._complete_claude_claim` fail.
- **What stays as `main`**:
  - `review_dispatch._preflight`, `CLAIMED` -> `DISPATCHED` / `UNKNOWN` claim transitions, `claude_bg_dispatch.py` polling for a post-launch tool call, `_bind_d6`, `review_result.record_review_result` + `_complete_claude_claim` (comment + `review_transcript.turn_complete` + `select_verdict`), and `stop_reviewer_session`.

### Option 1B: Move Claude formal Reviewer and arbiter to synchronous `claude -p` through `DirectLocalExecutor`

- **[Reasoning]** Retire `claude --bg` for new formal reviews and arbiters, running them synchronously like `review_dispatch._dispatch_claude_security` via `high_debug.run_readonly_process`.
- **What changes (files and functions)**:
  - [review_dispatch.py](../../tools/llmtool/llmtool/review_dispatch.py): replace the `else` branch in `dispatch_review` and `dispatch_arbiter` with a synchronous `_dispatch_claude_foreground` calling `_review_process` (i.e. `high_debug.run_readonly_process` -> `place_run.run` with `DirectLocalExecutor`), parsing JSON output and returning a `structured_result` so the claim goes `CLAIMED` -> `COMPLETED` directly and uses `_reserve_caller_post` / `_ensure_verdict_posted`.
- **What record each writes and when**:
  - `place_run.run` writes one synchronous record (`launch_state`, `bounds`, `cleanup_confirmed`) during `dispatch_review` / `dispatch_arbiter`; `TaskStore` writes `CLAIMED` -> `COMPLETED` with `review_result` and `usage` in one call.
- **What each refuses**:
  - Refuses oversized prompt/stdout/stderr via `place_run.bound`, refuses any D6 write, and classifies non-zero/quota/login exits via `_nonzero_exit_claim_reason` / `_limit_only_answer`.
- **What stays as `main`**:
  - `CLAIMED` -> `COMPLETED` / `UNKNOWN` claim states (already used by `codex-reviewer`, `agy-reviewer` and `claude-reviewer` security), `_bind_d6`, `_checked_verdict`, `_reserve_caller_post`, `_ensure_verdict_posted`. Existing `DISPATCHED` claims in `review_result.record_review_result` stay readable for in-flight claims only.

### Option 1C: Wrap only `claude_bg_dispatch.py` in `place_run.run` (Rejected in PR 4300)

- **[Reasoning]** Wrapping `subprocess.run(args, ...)` inside `review_dispatch._dispatch` with `high_debug.run_readonly_process` changes only `_dispatch`, writes a `place_run` record for the 660s launch helper, and leaves the actual `claude --bg` session unbounded and uncleaned when `dispatch` exits (`cleanup_confirmed` would falsely report `CONFIRMED` while the review session is still running). Not recommended.

### Recommendation for Kind 1

- **[Reasoning]** **Recommend Option 1A** if the Owner wants to keep the existing `claude --bg` asynchronous review flow and `DISPATCHED` claim state intact (as required by the package-preservation rules in §5). If the Owner prefers to align all Claude reviews with `_dispatch_claude_security` and retire `--bg` for formal/arbiter runs, **Option 1B** is simpler and avoids split-phase state in `place_run.py`, at the cost of changing the `DISPATCHED` workflow for new runs (see Owner ask in §7).

## 4. Kind 2: PM runtime (`PMRuntime` and `CodexRuntime`)

### Option 2A: Keep `PMRuntime` and `CodexRuntime` outside `place_run.py`, with `deployment_setting` place-admission only (Recommended)

- **[Reasoning]** `PMRuntime` (`pm_runtime.py`) and `CodexRuntime` (`pm_runtime_codex.py`) stay outside `place_run.run`, and `open()` checks `deployment_setting.read_deployment_setting` to admit `pm` only on `local`.
- **What changes (files and functions)**:
  - [pm_runtime.py](../../tools/llmtool/llmtool/pm_runtime.py): in `PMRuntime.open`, read `deployment_setting.read_deployment_setting()` (when `deployment.json` is present) and resolve `setting.assignment('pm')`; refuse if any non-`local` place is assigned.
  - [pm_runtime_codex.py](../../tools/llmtool/llmtool/pm_runtime_codex.py): in `CodexRuntime.open`, apply the same `deployment_setting` `local`-place admission check.
  - [deployment_setting.py](../../tools/llmtool/llmtool/deployment_setting.py): already supports `'pm'` in `_ROLES` (`Deployment.assignment('pm')` defaults to `local_ids` when omitted).
- **What record each writes and when**:
  - No `place_run` record is written. `PMRuntime` and `CodexRuntime` continue writing `<key>.lock`, `<key>.history.json` (`ACTIVE` -> `COMPLETED`/`INTERRUPTED`/`ERROR`/`UNKNOWN`), `<key>.runtime.json` (`clean_closed_at`, `codex_thread_id`, `codex_usage_total`) and `<native_session_id>.binding.json` (`session_started`).
- **What each refuses**:
  - Refuses any non-`local` place for `pm` until Owner decision O-7; keeps all existing `PMRuntime` / `CodexRuntime` refusals (`PM_SESSION_BUSY`, `PM_SESSION_LIVE_ELSEWHERE`, `PM_SESSION_FORKED`, `PM_TURN_ACTIVE`, `PM_MESSAGE_INVALID`, `PM_STREAM_INVALID`).
- **What stays as `main`**:
  - The entire `PMRuntime` and `CodexRuntime` lifecycle: `fcntl.flock`, fencing, `_pump_stdout` / `_capture_stderr` background readers, `_owner_transition` reducer, `background_turn`, per-turn `CodexRuntime._launch`, `interrupt()` and `close()`.

### Option 2B: Add a multi-turn session interface to `place_run.py`

- **[Reasoning]** Add `open_session`, `run_turn` and `close_session` (plus a `SessionExecutor`) to [place_run.py](../../tools/llmtool/llmtool/place_run.py) that do not require `wall_seconds` or `write_paths=()`, and route `PMRuntime.open`/`send`/`close` and `CodexRuntime._launch`/`_events`/`close` through it.
- **What changes (files and functions)**:
  - [place_run.py](../../tools/llmtool/llmtool/place_run.py): add `SessionExecutor`, `open_session`, `run_turn`, `close_session` with relaxed bounds (no `wall_seconds` for `pm`, per-turn `prompt_bytes = MAX_MESSAGE_BYTES` and `stdout_bytes` / `stderr_bytes` bounds).
  - [pm_runtime.py](../../tools/llmtool/llmtool/pm_runtime.py): `PMRuntime.open`, `_write_message` / `_pump_stdout`, `close` delegate child process spawn, stream bounds and termination to `place_run`.
  - [pm_runtime_codex.py](../../tools/llmtool/llmtool/pm_runtime_codex.py): `CodexRuntime._launch`, `_events`, `close` delegate per-turn `codex exec` spawn and cleanup to `place_run`.
- **What record each writes and when**:
  - `place_run` records session `launch_state` on `open_session`, per-turn stream/output status on `run_turn`, and `cleanup_confirmed` on `close_session`; `pm_runtime.py` still writes `<key>.history.json` and `<key>.runtime.json`.
- **What each refuses**:
  - Refuses single-shot `place_run.run` for `role='pm'`; refuses non-`local` place until O-7; refuses oversized messages/lines.
- **What stays as `main`**:
  - `PMRuntime`'s lock, fencing, `_owner_transition` reducer, `background_turn`, and `CodexRuntime`'s `codex_thread_id` / `codex_usage_total` persistence.

### Option 2C: Route only `CodexRuntime` per-turn `exec` through `place_run.run`

- **[Reasoning]** Because `CodexRuntime.send` already spawns one `codex exec` process per Owner turn, `CodexRuntime._launch` / `_events` could call `place_run.run` with `DirectLocalExecutor` per turn while leaving `PMRuntime` (Claude) outside. However, `CodexRuntime` has no `wall_seconds`, allows workspace writes (`--sandbox workspace-write`), and is coupled to `PMRuntime`'s lock and `runtime.json`, so splitting Codex PM from Claude PM creates asymmetry without solving `PMRuntime`.

### Recommendation for Kind 2

- **[Reasoning]** **Recommend Option 2A**: keep `PMRuntime` and `CodexRuntime` outside `place_run.py`, enforcing `local`-only admission via `deployment_setting` in `open()`. `place_run.py` is designed for single-run `start -> collect -> clean` with whole-number `wall_seconds` and `write_paths`; forcing a multi-turn, lock-owning, background-reader session into `place_run.py` (Option 2B) duplicates `PMRuntime`'s state machine without simplifying it.

## 5. Behaviour a package must keep

- **[Read]** **Review claim states** (`review_dispatch.py`, `review_result.py`): `CLAIMED` written before any D6 or session exists; `DISPATCHED` for async Claude formal/arbiter runs; `COMPLETED` with bound `review_result` (and `CLAUDE_TRANSCRIPT_SOURCE` for Claude formal); `UNKNOWN` with closed-list `unknown_reason`, `failure_reason` or `bind_failure_reason`. Replay of `CLAIMED` turns `UNKNOWN` and never re-runs.
- **[Read]** **Session binding**: `_bind_d6` binds `native_session_id` to `reviewer_task` in the D6 registry; `review_result._complete_claude_claim` requires `_reviewer_session_bound`, `review_transcript.turn_complete` and `select_verdict` before completing a `DISPATCHED` Claude formal claim; `PMRuntime` and `CodexRuntime` enforce `current_binding` (`dedicated: True`, `cwd`, `account`, `session_started`) and `PM_SESSION_FORKED`.
- **[Read]** **PM lock and turn order**: `fcntl.flock(LOCK_EX | LOCK_NB)` on `<key>.lock` (`PM_SESSION_BUSY`), `refuse_fenced_session`, `_session_live_elsewhere` / `_live_elsewhere`, `PM_TURN_ACTIVE` serialization between `send()` and `background_turn()`, `_owner_transition` (`W -> Q -> O/A -> RO/RA -> C/B/N/X`), `idempotency_key` (`TURN_REPLAY`), and `close()` cleanup (`SIGTERM` -> `SIGKILL`, `clean_closed_at`, lock release).

## 6. Test files that pin the behaviour and would be touched

- **[Read]** [test_place_run.py](../../tools/llmtool/tests/test_place_run.py): pins `place_run.run`, `bound`, `LocalExecutor`, `DirectLocalExecutor` and `PreparedExecutor` (would be touched by Option 1A or Option 2B).
- **[Read]** [test_place_run_readonly_roles_4203.py](../../tools/llmtool/tests/test_place_run_readonly_roles_4203.py): pins the five foreground read-only launchers through `place_run.run` (would be extended if Kind 1 moves through `place_run`).
- **[Read]** [test_place_catalogue.py](../../tools/llmtool/tests/test_place_catalogue.py): pins `place_catalogue.py` (untouched unless place/route fields change).
- **[Read]** Named in [place-ability-test-place-4139.md](place-ability-test-place-4139.md) §6 (not read in this session): `tools/llmtool/tests/test_deployment_setting.py`, `tools/llmtool/tests/test_settings_migration.py`, `tools/llmtool/tests/test_remote_route_setting_3718.py`.
- **UNKNOWN**: The exact test filenames for `review_dispatch.py`, `review_result.py`, `claude_bg_dispatch.py`, `pm_runtime.py` and `pm_runtime_codex.py` were not in `read_paths` and were not read.

## 7. What is asked of the Owner, and before which step

- **[Read]** **O-7** ([place-ability-test-place-4139.md](place-ability-test-place-4139.md) §5, [remote-reviewer-4028.md](remote-reviewer-4028.md) §7 Q1/Q2/Q6/Q8): Any Reviewer, Debug or PM run on a place other than `local`. Asked **before** any package admits a non-`local` place for these roles.
- **[Read]** **O-10** ([place-ability-test-place-4139.md](place-ability-test-place-4139.md) §5): Retiring legacy setting files (`claude-route.json`, `opencode-route.json`, `remote-test.json`, `selfdev-test-backend.json`) and old names. Asked **before** the retirement package (after `#4201` and `#4202`).
- **[Reasoning]** **Kind 1 choice (Option 1A vs. Option 1B)**: Whether Claude formal Reviewer and Claude arbiter should stay asynchronous `--bg` sessions (Option 1A, keeping `DISPATCHED`) or switch to synchronous `claude -p` (Option 1B, matching `_dispatch_claude_security`). Asked **before** cutting the Kind 1 package.
- **[Reasoning]** **Kind 2 choice (Option 2A vs. Option 2B)**: Confirming that `PMRuntime` and `CodexRuntime` stay outside `place_run.py` on `local` with `deployment_setting` admission only (Option 2A). Asked **before** cutting the Kind 2 package.

## 8. Proposed package split

**[Reasoning]** Under the recommended options (Option 1A + Option 2A), product files are disjoint across packages:

| Package | Scope | Product files | Test files | Depends on |
|---|---|---|---|---|
| **P-PM** (Kind 2, Option 2A) | `local`-only `deployment_setting` admission in `PMRuntime.open` and `CodexRuntime.open` | `tools/llmtool/llmtool/pm_runtime.py`, `tools/llmtool/llmtool/pm_runtime_codex.py` | PM runtime tests (**UNKNOWN** exact names) + new admission tests | Owner confirmation of Option 2A; `#4196` (`deployment_setting.py` already on `main`) |
| **P-Sess-1** (Kind 1, Option 1A step 1) | Split-phase `start_session` / `collect_session` / `clean_session` in `place_run.py` | `tools/llmtool/llmtool/place_run.py` | `tools/llmtool/tests/test_place_run.py` | Owner choice of Option 1A |
| **P-Sess-2** (Kind 1, Option 1A step 2) | Wire Claude formal Reviewer & arbiter through `place_run` session primitives | `tools/llmtool/llmtool/review_dispatch.py`, `tools/llmtool/llmtool/review_result.py`, `tools/llmtool/scripts/claude_bg_dispatch.py` | `tools/llmtool/tests/test_place_run_readonly_roles_4203.py`, review dispatch/result tests (**UNKNOWN** exact names) | **P-Sess-1** (note: if Option 1B is chosen instead, **P-Sess-1** is skipped and **P-Sess-2** touches only `review_dispatch.py`) |
| **P-Retire** (Step 8b retirement) | Retire legacy setting files and old names listed in `#4203` | `remote_route_setting.py`, `selfdev_test_backend.py`, `task_store.py`, `settings_migration.py`, `developer-routes.json`, `execution-resources.json`, `remote_run_process.py` | Settings & migration tests | `#4201`, `#4202`, **P-PM**, **P-Sess-2**, and Owner decision **O-10** |
