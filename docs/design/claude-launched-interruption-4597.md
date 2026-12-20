# Recovering an Interrupted Claude Developer Run After Launch (4597, item 2)

Source: [#4597](https://github.com/davidcatcat/davidcattoolsproject/issues/4597) item 2 (host interruption), following the corrected Advisor ruling. Written only from reading `main` at `a4a8db42`. Nothing was run or measured. This note proposes no code. Code is referenced by file and function only.

## The gap

The AGY and OpenCode routes already recover a launched run that was interrupted: the next dispatch finds the record and settles it. The Claude route does not.

- Since issue 4378 (pull requests 4473 and 4490), `run_task_claude_delegate` writes the same dispatch boundary as the other two routes. `task retry-start` recovers a Claude record that is still at `PREPARED` and has no execution (`start_failure.is_claude_prepared_dispatching`).
- A Claude run interrupted once its boundary is at `STARTING` stays `DEVELOPER_DISPATCHING`. Every replay is refused at the top of `run_task_claude_delegate` with `'Claude outcome is ambiguous; replay refused'`.
- The status note [claude-start-cut-recovery-status-4378.md](claude-start-cut-recovery-status-4378.md) says that work "does not recover a run that was launched". The table in [developer-unfinished-endings-4597.md](developer-unfinished-endings-4597.md) (Claude, host process interruption) records the same thing.

## 1. How AGY and OpenCode recover (the model to follow)

### 1.1 Recording the launched child

In `task_submission_cli.run_task_agy_delegate`:

1. `store.prepare_direct_dispatch` writes `DEVELOPER_DISPATCHING` with `dispatch_boundary='PREPARED'`.
2. `authorize_agy_spawn`, passed as `on_launch`, calls `store.authorize_direct_spawn`, which moves the boundary to `STARTING`.
3. `record_agy_child`, passed as `on_child` to `_run_local_developer_route`, calls `TaskStore.record_agy_launch`. It sends the process id, `codex_direct_developer.process_start_time(pid)` and `os.getpgid(pid)`.

In `developer_routes/base.py`, `run_route` runs `on_launch` just before the process starts. Its `_default_runner` runs `on_child(process.pid)` once `subprocess.Popen` has returned, and starts the child with `start_new_session=True`.

In `run_task_opencode_delegate`, `authorize_opencode_spawn` and `record_opencode_launch` do the same through `TaskStore.record_opencode_launch`. The callback goes through `run_place.wrap_launch` to `opencode_direct_developer.run` as `launch_callback`. When `_background_launch_notifier` is set, the delegate records its own process (`os.getpid()`) in place of the CLI child.

### 1.2 The Task store step

In `task_store.py`, `TaskStore.record_codex_launch`, `record_opencode_launch` and `record_agy_launch` all call `TaskStore._record_direct_launch`, each with a fixed `provider_profile` and its own trusted flag (`trusted_codex_launch`, `trusted_opencode_launch`, `trusted_agy_launch`). The step:

- requires the stored developer to have the same assignment and profile, be in `DEVELOPER_DISPATCHING`, and have `execution is None`;
- writes an `execution` with `status='RUNNING'` and `child_pid`, `child_start_time` and `child_pgid`.

The checks in `TaskStore._update` lock these facts to those three routes:

- `trusted_launch_profile` can only be `'codex'`, `'opencode'` or `'agy'`. Any write whose execution holds `child_pid` without one of those flags fails with `CODEX_LAUNCH_IDENTITY_FORBIDDEN`.
- A launch write while the boundary is still `PREPARED` fails with `DIRECT_DISPATCH_SPAWN_NOT_AUTHORIZED`. For AGY, the write must also come from `STARTING`.
- The developer-record validator in `task_store.py` accepts the execution shape `_DIRECT_EXECUTION_LAUNCH_FIELDS` only when `provider_profile` is `codex`, `opencode` or `agy`.

**Answer:** on `main`, the step that records a launched child (`_record_direct_launch`, through `record_agy_launch`) does **not** accept the Claude route. There is no Claude entry point, no Claude trusted flag, and the shape validator rejects launch facts on a `claude` record. Claude already counts for the dispatch boundary: `_DISPATCH_BOUNDARY_PROFILES` is `{'opencode', 'agy', 'claude'}`, and the comment beside it says "Claude records launch authority but is not a direct reassignment target".

### 1.3 The recovery entry point

Both `run_task_agy_delegate` and `run_task_opencode_delegate` check, before anything else, for a non-reassigning call on a record of their own profile that is in `DEVELOPER_DISPATCHING`. They pass such a record to `task_submission_cli._recover_direct_child_dispatch` with `expected_agent='agy-developer'` or `'opencode-developer'`. That helper:

1. takes `identity = direct_reassignment.AGENTS.get(developer['provider_profile'])` and refuses `DIRECT_CHILD_LIVENESS_UNKNOWN` unless that identity matches `expected_agent`;
2. re-reads the record, and returns the result event if a matching `DEVELOPER_RESPONDED` is already stored (`_same_direct_response`);
3. re-binds the D6 through `_direct_recovery_binding`, which calls `_delegate_d6_binding`. It also requires `registration.trusted_agent_id == identity` and `snapshot.head == developer['source_sha']`, and runs the project check;
4. checks the child through `_direct_child_liveness`, using `os.kill(pid, 0)`, the start time and the process group. `ALIVE` gives `DIRECT_CHILD_STILL_RUNNING`. A result that is not `DEAD` gives `DIRECT_CHILD_SPAWN_NOT_AUTHORIZED` at `PREPARED`, `DIRECT_CHILD_SPAWN_OUTCOME_UNVERIFIED` at `STARTING`, and `DIRECT_CHILD_LAUNCH_EVIDENCE_MISSING` otherwise;
5. once the child is `DEAD`, re-reads the record and re-checks the binding and liveness. It then makes one compare and set to `DEVELOPER_OUTCOME_UNKNOWN` with `error_code='DIRECT_CHILD_NOT_RUNNING'` and an `execution` whose fields are all unknown, and raises `DIRECT_CHILD_OUTCOME_UNKNOWN`.

### 1.4 The route identity map

`direct_reassignment.AGENTS = {'opencode': 'opencode-developer', 'agy': 'agy-developer'}`. The same file also defines `SOURCE_AGENTS = {**AGENTS, 'claude': 'claude-developer', 'gw-agent': 'gw-agent'}`.

`AGENTS` is more than the recovery map. It also lists the routes a reassignment may hand work to:

- `direct_reassignment.same_route_allowed` and `replacement_candidate`;
- the successor identity, `AGENTS[profile]`, set in the reassignment plan;
- the handoff D6 checks in `run_task_agy_delegate` and `run_task_opencode_delegate` (`AGENTS['agy']`, `AGENTS['opencode']`);
- the automatic reassignment in `task_submission_cli`, which picks `next(profile for profile in direct_reassignment.AGENTS if profile != provider)` and refuses a `selected_route not in direct_reassignment.AGENTS`.

In `task_store.py`, the reassignment check `_DIRECT_DISPATCH_PROFILES` is a separate set, also `{'opencode', 'agy'}`. Adding `claude` to `AGENTS` would therefore make Claude a possible reassignment target in the CLI. That goes against the 4378 ruling ("The Claude route does not become a route that a direct reassignment may hand work to") and would mismatch the store's own set.

## 2. Where the Claude route launches, and what it could record

In `run_task_claude_delegate`:

- `store.prepare_direct_dispatch` writes `PREPARED`. `authorize_claude_spawn` (the `on_launch` callback) calls `store.authorize_direct_spawn` once, writing `STARTING`. If that write fails, it stores the refusal `DIRECT_DISPATCH_SPAWN_NOT_AUTHORIZED` and raises `RouteError('CLAUDE_DISPATCH_DENIED')`.
- **Local (Mac) run:** the delegate builds `place_run.LocalExecutor` with `on_launch=authorize_claude_spawn` and, when `_route_runner_takes_keyword(execute, 'on_child')`, with `on_child=mark_mac_started`. `LocalExecutor.start` passes `on_child` on to `run_route`, so `_default_runner` calls it with the real process id once `Popen` has returned. Today `mark_mac_started` only sets `place_record = developer_run_place.mac()` and writes nothing to the Task store. When a test injects a route runner that takes no `on_child`, `mark_mac_started(None)` is called directly.
- **Remote run:** `developer_routes/claude.py` `run_remote_claude` sends `on_launch` (never `on_child`) through `place_run.PreparedExecutor` to `run_route` with its own `runner=mapped_runner`. `run_route` refuses an `on_child` given together with a `runner`. Its docstring says "No local launch observation is made". The CLI child runs on the remote host, so a local process id, start time and process group cannot be recorded, and `_direct_child_liveness` (a local `os.kill`) cannot test it.

**Answer:** for a local Claude run, the same launch facts AGY records can be observed at the same point (`on_child` after `Popen`, with the child as leader of a new session). Storing them needs a new store step, or a widened one, because of section 1.2. For a remote Claude run, the existing recovery model does not apply. How remote OpenCode fills `record_opencode_launch` is `UNKNOWN` here, because `opencode_direct_developer.py` and `_OpenCodeRunPlace.wrap_launch` were not read in full.

## 3. Tests that pin the present behaviour

- **Claude ambiguity refusal:** in `tools/llmtool/tests/test_claude_route_wiring.py`, `test_ambiguous_claude_dispatch_refuses_before_store_write` sets a Claude developer in `DEVELOPER_DISPATCHING` with no boundary and asserts that the message `'Claude outcome is ambiguous; replay refused'` comes before any store write. The fake `Store` in the same file has `prepare_direct_dispatch` and `authorize_direct_spawn` but no launch-record method.
- **Claude `PREPARED` retry recovery (4378):** the tests added by pull request 4490 are `UNKNOWN`; their file is not in the read scope.
- **AGY and OpenCode recovery** through `_recover_direct_child_dispatch`, and the store tests of `record_agy_launch`, `record_opencode_launch`, `CODEX_LAUNCH_IDENTITY_FORBIDDEN` and `DIRECT_DISPATCH_SPAWN_NOT_AUTHORIZED`: `UNKNOWN`. No test file holding them is in the read scope.
- **Reassignment tests** that depend on `direct_reassignment.AGENTS` holding exactly two routes: `UNKNOWN`, for the same reason.

## 4. Options

### Option 1: local Claude launch record, and recovery keyed by a separate identity map (keeps `AGENTS`)

- **Store:** add a Claude entry point beside `record_agy_launch` that calls `_record_direct_launch` with `provider_profile='claude'` and a new trusted flag. Extend `trusted_launch_profile` and the launch-shape validator to accept `claude`. Keep the rule that the launch comes only from `STARTING`.
- **Delegate:** in the local branch of `run_task_claude_delegate`, have `mark_mac_started` also record the child. All later compare-and-set writes must then use the developer record as it stands after that write. Remote runs record nothing and keep the refusal.
- **Entry:** replace the ambiguity refusal, only for a Claude record at `STARTING` that has launch facts, with a call to `_recover_direct_child_dispatch(..., expected_agent='claude-developer')`. Records at `PREPARED` keep the 4378 retry path. Records with no boundary, and remote records, keep the refusal.
- **Identity:** the helper takes its identity from `direct_reassignment.SOURCE_AGENTS`, or from a map of its own, rather than from `AGENTS`, so reassignment targets do not change.
- **Cost:** medium. It touches `task_store.py` (`TaskStore`, `_update`, the validator), `task_submission_cli.py` (`run_task_claude_delegate`, `_recover_direct_child_dispatch`), and probably `start_failure.py` if the boundary rule is shared.
- **Tests it would change:** `test_ambiguous_claude_dispatch_refuses_before_store_write` (it must keep the no-boundary refusal and gain a `STARTING` case). The fake `Store` in `test_claude_route_wiring.py` gains the new method. New tests are needed for a dead child, a live child, liveness `UNKNOWN`, and a remote record that is still refused. Store tests for the new flag also change; their names are `UNKNOWN`. The existing AGY and OpenCode recovery tests should be unchanged, but this is `UNKNOWN` without reading them.
- **Open points (`UNKNOWN`):**
  - whether a Claude D6 registration's `trusted_agent_id` is `'claude-developer'`, which `_direct_recovery_binding` requires;
  - whether the store's checks admit `DEVELOPER_OUTCOME_UNKNOWN` with `DIRECT_CHILD_NOT_RUNNING` on a `claude` record;
  - what the PM can do with that record afterwards (`task_advance.py` was not read).

### Option 2: add `claude` to `direct_reassignment.AGENTS`

- Same store and delegate work as option 1, but the helper keeps reading `AGENTS`.
- **Cost:** the store and delegate work of option 1, plus a policy change. Claude would become a possible target of `same_route_allowed`, `replacement_candidate`, the reassignment plan and the automatic reassignment selection (`next(... in AGENTS if profile != provider)`, whose pick would depend on the order of the map). The CLI would also disagree with the store's `_DIRECT_DISPATCH_PROFILES` unless that set changes too. This goes against the 4378 ruling and needs a new Advisor ruling.
- **Tests it would change:** everything in option 1, plus the reassignment and automatic-reassignment tests that assume two routes (names `UNKNOWN`) and any test of the handoff D6 checks.

### Option 3: no recovery; keep the refusal and give it a fixed code

- Leave the store and recovery unchanged. Only make the refusal of a Claude record at `STARTING` carry a fixed code, so the PM guide's abandon path can be chosen by code rather than by message. As today, the stranded claim stays counted.
- **Cost:** small (one refusal in `run_task_claude_delegate`). It does not close the gap.
- **Tests it would change:** `test_ambiguous_claude_dispatch_refuses_before_store_write`, if its message or code changes.

One variant is not recommended as a stand-alone option: recording the delegate's own process id, as the OpenCode background path does. The Claude child starts in its own session (`start_new_session=True`), so the delegate's death does not prove the child is dead, and a remote child is not covered either.

## 5. Still `UNKNOWN` from the read files

1. The tests for AGY and OpenCode recovery, the store's launch-record checks, the 4378 `PREPARED` retry, and reassignment (their test files are outside the read scope).
2. How remote OpenCode records its launch (`opencode_direct_developer.py` was not read).
3. The `trusted_agent_id` of a Claude D6 registration, and whether the store accepts `DIRECT_CHILD_NOT_RUNNING` on a Claude record.
4. How `task_advance` and the PM guide treat a Claude record at `DEVELOPER_OUTCOME_UNKNOWN` / `DIRECT_CHILD_NOT_RUNNING`.
