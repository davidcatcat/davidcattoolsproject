# #2188 Start-failure retry: design

**Status (2026-11-17):** Implemented. PR 1 (#2243, gate/store/predicate), PR 2 (#2253, retry-start command and repair-packet persistence) and PR 3 (#2272, advance DEVELOPER_START_FAILED step and empty-successor diagnostic) are merged. The rest of this note is the original design, kept as history.

**Update (2026-12-02, #3009 REPLAN deadlock; 2026-12-03, PR #3248 / `ca67d9a1`):** In `tools/llmtool/llmtool/start_failure.py`, `retry_checks` (called by `classify` for `task retry-start`) admits three run shapes: (1) a start failure (`record_checks` checks 1–5), (2) a Claude quota stop (`CLAUDE_QUOTA_EXHAUSTED`) whose stored #2367 progress proves it changed no file (`_quota_retry_checks` and `quota_stop_no_change`), and (3) a Claude status failure (`CLAUDE_STATUS_FAILED`, PR #3248 for #3232/#3242) whose stored record proves no work (`_status_failure_retry_checks`: `claude_failure_evidence` has `is_error is True` and `0 <= num_turns <= 1`, no result/usage/progress/diagnosis, `execution` is `BLOCKED` with `native_session_id` `None` and `cleanup_status == 'CONFIRMED'`, plus `_check_5`). `record_checks` is unchanged for `task advance` and the repair count. `_nothing_later_started` (check 5) no longer counts the #3012 Developer-ended terminal event (`DIRECT_D6_DEVELOPER` / `developer-ended:`), which `task inbox` records on every BLOCKED Developer and which made every start failure unretryable once the inbox was read.

**Update (#3495 Slice A, per-route start-failure definitions for AGY and `gw-agent` — not wired):** `tools/llmtool/llmtool/start_failure.py` adds pure per-route functions `agy_record_checks` / `agy_classify` (using `AGY_START_FAILURE_CODES`, check 1: `provider_profile == 'agy'`, `backend_session_semantics == 'CLI_REPORTED_SESSION_ID'`, `state == 'BLOCKED'`) and `gw_agent_record_checks` / `gw_agent_classify` (using `GW_AGENT_START_FAILURE_CODES`, check 1: `provider_profile == 'gw-agent'`, `backend_session_semantics == 'CLI_REPORTED_SESSION_ID'`, `state == 'DEVELOPER_UNAVAILABLE'`, since `task_submission_cli.py` `run_task_gw_agent_delegate` `persist_failure` stores pre-spawn `RouteError`s with `state='DEVELOPER_UNAVAILABLE'` and the `DEVELOPER_` prefix). Checks 3–6 keep the exact same meaning as for Claude. **This slice is not wired:** no caller uses the new functions yet, `record_checks` / `retry_checks` / `classify` keep their exact existing results for every record, and `llmtool task retry-start` still serves the Claude route only.

**Update (#3495 Slice B1, store and gate wired for AGY and `gw-agent` — no command yet):** `tools/llmtool/llmtool/worker_dispatch.py` (`task_store_attempts`, `_start_retry_valid`) and `tools/llmtool/llmtool/task_store.py` (`_validate_start_failures`, `_check_start_failures_write`) now admit `START_RETRY` writes for AGY (`provider_profile == 'agy'`, `state == 'BLOCKED'`, worker key `'agy'`, judged by `start_failure.agy_classify`) and `gw-agent` (`provider_profile == 'gw-agent'`, `state == 'DEVELOPER_UNAVAILABLE'`, worker key `'gw-agent'`, judged by `start_failure.gw_agent_classify`) when `'start_failures'` is in `changes` (preserving AGY `REASSIGN` and `gw-agent` `RECOVERY` when it is absent), while keeping the shared per-Task start-retry limit (`MAX_START_RETRIES_PER_TASK` / `MAX_START_FAILURES`) over all routes together and leaving every Claude case unchanged. No command produces such a write yet; slices B2 and B3 wire `llmtool task retry-start` and `task advance` later.

**Update (#3495 Slice B1b, the start-retry identity rule fits each route's record):** `tools/llmtool/llmtool/worker_dispatch.py` (`_start_retry_valid`, `_start_retry_same_identity`, `_start_retry_executor_bound`) now applies `_START_RETRY_SAME_FIELDS` per route. The Claude route keeps the design section 3 rule: every identity field must be present in both the failed and the new record with equal values. The AGY and gw-agent delegates do not write every field (at this base neither writes `executor_task_id`, and gw-agent does not write `owner_assignment_ref`), so for those routes an identity field may be absent from both records; a field present in only one record, or present in both with different values, is refused. The retry's executor Task is bound through `completion.executor_task_id`: the start-retry write already requires `expected['completion']` to equal the stored completion and admits only `developer` and `start_failures` in the changes, so a write that would change the completion's executor Task is refused; when an AGY or gw-agent record does name `executor_task_id`, it must name that same completion Task. Claude still requires `executor_task_id` in both records.

**Update (#3495 Slice B1b follow-up, the callback's executor Task):** On the AGY and gw-agent routes, `_start_retry_executor_bound` also requires any `direct_result_callback.executor_task_id`, and any `executor_task_id` in that callback's `evidence`, in the failed or the new record to equal the Task completion's `executor_task_id`, so a start retry can never move the direct-result callback to another D6. Claude keeps its design section 3 rule: every identity field, including `executor_task_id`, is required in both records with equal values.

**Update (#3629, the callback binding):** On every route the retry rebuilds `direct_result_callback`. `_start_retry_claim` now also requires, before the chain lock, that the rebuilt callback names the same executor Task and that every binding field of its `evidence` (`_START_RETRY_CALLBACK_FIELDS`: the Task, run and contract, the executor Task, identity and session, the D6 root, common directory and branch, the source SHA and `test_policy`) is present in the failed start's callback and in the rebuilt one with the same value. A difference, or a missing callback, refuses `START_RETRY_CONFLICT` with no Task or D6 write, so a retry never replaces the verification policy of the failed start. `result_head` and `verification_state` change while a run reports and are not compared.

**Update (#3495 Slice B2, AGY child — `task retry-start` wired for AGY):** In `tools/llmtool/llmtool/task_submission_cli.py`, `run_task_retry_start` now retries a failed AGY start: an AGY record is judged by `start_failure.agy_record_checks` (every other record keeps `retry_checks`, so only Claude and AGY pass check 1), the Owner policy and quota gate run with the AGY dispatch key (worker `agy`, keyed by the llmtool Task, as `run_task_agy_delegate` and `run_task_delegate_checked` do on a first dispatch), and the request is rebuilt from the failed developer and the Task and handed to `run_task_agy_delegate` with the new `expected_failed_developer` and `d6_unchanged` arguments. With them the AGY delegate runs every refusal it has on a first dispatch (the D6 reservation and hand-off refusals included), requires the PM assignment route to stay `agy`, requires the persisted `repair_packet` to be re-sent exactly (else `START_RETRY_REPAIR_PACKET_MISMATCH`), and claims through the shared `_start_retry_claim` under the chain locks, which re-reads the Task, runs `start_failure.agy_classify` (checks 1–6, the live D6 included) and the section 4 packet binding, and writes `developer` and one `start_failures` entry in the one CAS; the new developer has exactly the fields of an AGY first dispatch (no `executor_task_id`). The failed start's executor Task is read by `_start_retry_executor` from what the Task already records (the Claude developer's `executor_task_id`; for AGY the stored completion's `executor_task_id`), so no new field is written and an AGY start failure recorded before this change is retried like one recorded after it. `_recorded_start_failure` also skips an AGY start failure, so it is not counted as a repair. A home LLM (`gw-agent`) or OpenCode start failure is still refused at check 1 (`START_RETRY_NOT_START_FAILURE`) and `run_task_gw_agent_delegate` is unchanged; that retry is a later child, and slice B3 wires `task advance`. Every Claude case is unchanged.

**Update (#3495 Slice B2, home LLM child — `task retry-start` wired for `gw-agent`):** In `tools/llmtool/llmtool/task_submission_cli.py`, `run_task_retry_start` now also retries a failed home LLM start. A `gw-agent` record is judged by `_gw_agent_retry_checks`: `start_failure.gw_agent_record_checks` (state `DEVELOPER_UNAVAILABLE`, `GW_AGENT_START_FAILURE_CODES`), after two more check 1 conditions: the failed developer holds a `data_class` the delegate accepts (`SYNTHETIC` or `PUBLIC_REPO`, which the retry re-sends as `--data-class`) and none of the direct-child fields (`dispatch_boundary`, `direct_handoffs`) that the store allows only on the AGY and OpenCode routes. The command runs the `gw-agent` hold check (`worker_availability.gw_agent_refusal`), then the Owner policy and quota gate with the home LLM dispatch key (worker `gw-agent`, keyed by the llmtool Task, as `run_task_delegate_checked` does). It then hands the rebuilt request to `run_task_gw_agent_delegate` with the new `expected_failed_developer` and `d6_unchanged` arguments. The delegate runs every refusal it has on a first dispatch, and the PM assignment route must still be `gw-agent`. It claims through the shared `_start_retry_claim` under the chain locks, which re-reads the Task and runs `start_failure.gw_agent_classify` (checks 1–6, the live D6 included), the #3629 callback binding and the section 4 packet binding. That claim writes `developer` and one `start_failures` entry in one CAS. The new developer has exactly the fields of a first home LLM dispatch (no `executor_task_id`, no `owner_assignment_ref`). `_start_retry_executor` takes the executor Task from the stored completion, as for AGY, so a failed start recorded before this change is retried like one recorded after it. The home LLM delegate's first claim now also persists the validated `repair_packet` in the form the store keeps; a packet the store would refuse is not persisted, and that dispatch goes on as before. A retry must re-send exactly that packet (else `START_RETRY_REPAIR_PACKET_MISMATCH`), and the packet is now validated before the first claim, not after the dispatching write. `_recorded_start_failure` also skips a home LLM start failure, so it is not counted as a repair. An OpenCode start failure is still refused at check 1 (`START_RETRY_NOT_START_FAILURE`), every Claude and AGY case is unchanged, and slice B3 wires `task advance` later.

**Update (#3495 Slice B3, `task advance` and `task drive` wired for AGY and `gw-agent`):** In `tools/llmtool/llmtool/task_advance.py`, `derive_repair_state` now checks each route's own start-failure definition (`_START_FAILURE_ROUTE_CHECKS`: `claude` `BLOCKED` via `start_failure.record_checks`, `agy` `BLOCKED` via `start_failure.agy_record_checks`, and `gw-agent` `DEVELOPER_UNAVAILABLE` via `start_failure.gw_agent_record_checks`) after the `#3190` `_agy_blocked_run_ended` check, so an AGY `AGY_BLOCKED` run with confirmed cleanup stays `BLOCKED` (a no-change result, never a start failure). `derive_advance_repair_state` still checks `start_failure.retry_checks` first (preserving the `#3258` Claude quota-stop and status-failure readings) and otherwise delegates to `derive_repair_state`. `task advance`, `plan_advance` and `task drive` therefore stop at `DEVELOPER_START_FAILED` with `{'repair_task_id': ...}` and `next` naming `llmtool task retry-start <repair_task_id>` (`_start_failed_next`), and never retry or spend a repair on an AGY or `gw-agent` start failure, while records that fail their own route's classification, cross-route mismatches, Claude and OpenCode all keep their existing readings.

### Per-route check 2 codes (#3495 Slice A)

#### AGY (`AGY_START_FAILURE_CODES`)

| Code | Admitted | Raising site (file and function) / reason not admitted |
| --- | --- | --- |
| `AGY_PROFILE_INVALID` | Yes | `developer_routes/agy.py` `AgyRoute.validate_profile` (via `developer_routes/base.py` `DeveloperRoute.validate_request` in `run_route` before `execute`) |
| `AGY_ENV_INVALID` | Yes | `developer_routes/agy.py` `AgyRoute.build_env` (in `developer_routes/base.py` `run_route` before `execute`) |
| `AGY_REQUEST_INVALID` | Yes | `developer_routes/agy.py` `AgyRoute.validate_request`; `developer_routes/base.py` `DeveloperRoute.validate_request` and `run_route` (before `execute`) |
| `AGY_CONFIG_INVALID` | Yes | `developer_routes/agy.py` `AgyRoute.validate_request` (when `executable` config is not `str`, before `execute`) |
| `AGY_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT` | Yes | `developer_routes/base.py` `run_route` via `_git_state_refusal` on pre-spawn `snapshot` / `_git_status_paths` (before `execute`) |
| `AGY_D6_BINDING_INVALID` | No | Binding failure (`developer_routes/base.py` `run_route`) |
| `AGY_D6_BINDING_CHANGED` | No | Binding failure; also raised after the provider process has started (`task_submission_cli.py` `run_task_agy_delegate`) |
| `AGY_DISPATCH_DENIED` | No | Owner dispatch gate denial (`developer_routes/base.py` `run_route`, `task_submission_cli.py` `run_task_agy_delegate`) |
| `BLOCKED_WRITE_ISOLATION` | No | Write-boundary preparation/verification refusal, not route-prefixed (`developer_routes/base.py` `run_route`) |
| `WORKFLOW_GRANT_REFUSED` | No | Workflow grant authorization refusal (`developer_routes/base.py` `validate_workflow_grants`) |
| `ROUTE_CONFIG_INVALID`, `ROUTE_CONFIG_UNAVAILABLE` | No | Shared route-config refusals, not route-prefixed (`developer_routes/base.py`, `developer_routes/__init__.py`) |
| `AGY_TIMEOUT`, `AGY_RUNNER_FAILED`, `AGY_COLLECT_FAILED`, `AGY_RUNNER_RESULT_INVALID`, `AGY_MODEL_UNVERIFIED`, `AGY_MODEL_MISMATCH`, `AGY_INTERRUPTED`, `AGY_EXIT_NONZERO`, `AGY_DELIVERY_CALLBACK_FAILED`, `AGY_OUTPUT_INVALID`, `AGY_OUTPUT_TOO_LARGE`, `AGY_WRITE_SCOPE_VIOLATION`, `AGY_QUOTA_EXHAUSTED`, `AGY_GIT_STATE_CHANGED_SNAPSHOT`, `AGY_GIT_STATE_CHANGED_<label>`, `AGY_EMPTY_RESULT`, `AGY_BLOCKED`, `AGY_RESULT_UNKNOWN`, `AGY_RESULT_PERSISTENCE_REJECTED`, `ROUTE_OUTPUT_TOO_LARGE` | No | Raised after the provider process has started (`developer_routes/base.py` `run_route`, `developer_routes/agy.py` `AgyRoute.parse_output`, `task_submission_cli.py` `run_task_agy_delegate`) |

#### `gw-agent` (`GW_AGENT_START_FAILURE_CODES`, stored with `DEVELOPER_` prefix)

| Code | Admitted | Raising site (file and function) / reason not admitted |
| --- | --- | --- |
| `DEVELOPER_GW_AGENT_CONFIG_INVALID` | Yes | `developer_routes/gw_agent.py` `GwAgentRoute.__init__` and `GwAgentRoute._prepare_files`; `task_submission_cli.py` `run_task_gw_agent_delegate` (before `execute`) |
| `DEVELOPER_GW_AGENT_PROFILE_INVALID` | Yes | `developer_routes/gw_agent.py` `GwAgentRoute.validate_profile` (via `DeveloperRoute.validate_request` in `run_route` before `execute`) |
| `DEVELOPER_GW_AGENT_REQUEST_INVALID` | Yes | `developer_routes/base.py` `DeveloperRoute.validate_request` and `run_route`; `developer_routes/gw_agent.py` `GwAgentRoute._prepare_files` (before `execute`) |
| `DEVELOPER_GW_AGENT_CREDENTIAL_MISSING` | Yes | `developer_routes/gw_agent.py` `GwAgentRoute._load_credential` (via `_prepare_files` and `build_env` in `run_route` before `execute`) |
| `DEVELOPER_GW_AGENT_SESSION_UNAVAILABLE` | Yes | `developer_routes/gw_agent.py` `GwAgentRoute.validate_request`, `GwAgentRoute._prepare_files`, `GwAgentRoute.build_argv`, `read_session_binding` (before `execute`) |
| `DEVELOPER_GW_AGENT_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT` | Yes | `developer_routes/base.py` `run_route` via `_git_state_refusal` on pre-spawn `snapshot` / `_git_status_paths` (before `execute`) |
| `DEVELOPER_GW_AGENT_TASK_INVALID`, `DEVELOPER_GW_AGENT_TASK_UNKNOWN_FIELDS`, `DEVELOPER_GW_AGENT_TASK_<FIELD>_MISSING` (`SCHEMA_VERSION`, `TASK_ID`, `SOURCE_SHA`, `GOAL`, `ACCEPTANCE`, `READ_PATHS`, `WRITE_PATHS`, `EGRESS_BASIS`, `DATA_CLASS`, `BUDGETS`), `DEVELOPER_GW_AGENT_TASK_SCHEMA_VERSION_INVALID`, `DEVELOPER_GW_AGENT_TASK_TASK_ID_INVALID`, `DEVELOPER_GW_AGENT_TASK_SOURCE_SHA_INVALID`, `DEVELOPER_GW_AGENT_TASK_GOAL_INVALID`, `DEVELOPER_GW_AGENT_TASK_<FIELD>_INVALID` (`ACCEPTANCE`, `READ_PATHS`, `WRITE_PATHS`, `FINDINGS`), `DEVELOPER_GW_AGENT_TASK_PATHS_INVALID`, `DEVELOPER_GW_AGENT_TASK_EGRESS_BASIS_INVALID`, `DEVELOPER_GW_AGENT_TASK_DATA_CLASS_INVALID`, `DEVELOPER_GW_AGENT_TASK_BUDGETS_INVALID`, `DEVELOPER_GW_AGENT_TASK_BUDGET_<FIELD>_INVALID` (`MAX_TURNS`, `MAX_INPUT_TOKENS`, `MAX_OUTPUT_TOKENS`, `MAX_WALL_SECONDS`, `MAX_TOOL_RESULT_BYTES`, `MAX_SENT_BYTES`) | Yes | `developer_routes/gw_agent.py` `GwAgentRoute.validate_request` (and `GwAgentRoute._prepare_files` for `GW_AGENT_TASK_DATA_CLASS_INVALID`), all in `run_route` before `execute` |
| `DEVELOPER_GW_AGENT_D6_BINDING_INVALID` | No | Binding failure (`developer_routes/base.py` `run_route`) |
| `DEVELOPER_GW_AGENT_D6_BINDING_CHANGED` | No | Binding failure; also raised after the provider process has started (`task_submission_cli.py` `run_task_gw_agent_delegate`) |
| `DEVELOPER_GW_AGENT_DISPATCH_DENIED`, `DEVELOPER_DISPATCH_DENIED`, `DEVELOPER_DISPATCH_FAILED`, `DEVELOPER_DISPATCH_PERSISTENCE_REJECTED`, `DEVELOPER_OWNER_DISPATCH_DENIED` | No | Owner dispatch gate denial or dispatch-step refusal (`developer_routes/base.py` `run_route`, `task_submission_cli.py` `run_task_gw_agent_delegate`) |
| `DEVELOPER_BLOCKED_WRITE_ISOLATION` | No | Write-boundary preparation/verification refusal (`developer_routes/base.py` `run_route`) |
| `DEVELOPER_WORKFLOW_GRANT_REFUSED` | No | Workflow grant authorization refusal (`developer_routes/base.py` `validate_workflow_grants`) |
| `DEVELOPER_GW_AGENT_SESSION_HOME_UNSAFE`, `DEVELOPER_GW_AGENT_SESSION_LOCKED`, `DEVELOPER_GW_AGENT_SESSION_BINDING_FAILED` | No | Raised by `gw_agent_callsite` outside `run_route` (`developer_routes/gw_agent.py` `open_session_home`, `GwAgentSessionLock._acquire_impl`, `write_session_binding`; `write_session_binding` can also run after the provider process finishes) |
| `DEVELOPER_GW_AGENT_OUTPUT_INVALID`, `DEVELOPER_GW_AGENT_MODEL_UNVERIFIED`, `DEVELOPER_GW_AGENT_BLOCKED`, `DEVELOPER_GW_AGENT_MODEL_ERROR`, `DEVELOPER_GW_AGENT_POLICY_REFUSED`, `DEVELOPER_GW_AGENT_BUDGET_EXCEEDED`, `DEVELOPER_GW_AGENT_TASK_ID_MISMATCH*`, `DEVELOPER_GW_AGENT_AUDIT_INVALID`, `DEVELOPER_GW_AGENT_SESSION_PERSIST_FAILED`, `DEVELOPER_GW_AGENT_TIMEOUT`, `DEVELOPER_GW_AGENT_RUNNER_FAILED`, `DEVELOPER_GW_AGENT_COLLECT_FAILED`, `DEVELOPER_GW_AGENT_RUNNER_RESULT_INVALID`, `DEVELOPER_GW_AGENT_MODEL_MISMATCH`, `DEVELOPER_GW_AGENT_INTERRUPTED`, `DEVELOPER_GW_AGENT_EXIT_NONZERO`, `DEVELOPER_GW_AGENT_DELIVERY_CALLBACK_FAILED`, `DEVELOPER_GW_AGENT_WRITE_SCOPE_VIOLATION`, `DEVELOPER_GW_AGENT_QUOTA_EXHAUSTED`, `DEVELOPER_GW_AGENT_GIT_STATE_CHANGED_SNAPSHOT`, `DEVELOPER_GW_AGENT_GIT_STATE_CHANGED_<label>`, `DEVELOPER_GW_AGENT_OUTPUT_TOO_LARGE`, `DEVELOPER_GW_AGENT_D6_SESSION_REFUSED`, `DEVELOPER_RESULT_UNKNOWN`, `DEVELOPER_RESULT_PERSISTENCE_REJECTED` | No | Raised after the provider process has started (`developer_routes/base.py` `run_route`, `developer_routes/gw_agent.py` `GwAgentRoute.parse_output`/`validate_exit`/`validate_status`/`collect`, `task_submission_cli.py` `run_task_gw_agent_delegate`) |

Status: design only (#1502 WP-F unblock). v2 repairs codex-reviewer v1 FAIL (F1 dispatch gate, F2 repair packet,
F3 PR disposition). Source read: `90b03dde`. Read: `task_submission_cli.py`, `task_store.py`, `task_advance.py`,
`review_repair.py`, `lineage_counts.py`, `worker_dispatch.py`, `developer_routes/claude.py`. Not read:
`developer_routes/__init__.py` (`run_route`), `source_freshness.py`, the PM helper scripts, the sensitive-paths registry
and the open PRs. Facts from those are marked (not read). v3 (from `885aaeb5`) repairs codex-reviewer v2 F1 only: §4
packet encoding and bound, and its §7 tests.

## 1. Current behaviour

- **Duplicate-dispatch refusal.** The Claude delegate refuses a Task whose `developer` is not `None`
  (`task_submission_cli.py:5818`–`:5819`). Its first write is a CAS expecting `developer: None, completion: None`
  (`:5931`–`:5935`). TaskStore refuses to clear a `developer` (`WORKER_ASSIGNMENT_CLEAR_FORBIDDEN`, `task_store.py:5850`–`:5878`).
- **The dispatch gate refuses every replacement of a BLOCKED developer.** Each developer write runs
  `worker_dispatch.authorize_task_store_change` (`task_store.py:5879`–`:5886`). A new `assignment_id` changes an identity
  field (`worker_dispatch.py:493`–`:497`, `:551`–`:556`), so the write is `REASSIGN` (`:750`–`:753`). `REASSIGN` needs an
  old state of `DEVELOPER_PENDING` and refuses `WORKER_REASSIGN_PRECONDITION` (`:919`–`:925`). The same assignment
  moved back to PENDING is `RETRY` (`:755`–`:762`), and `RETRY` allows no old state (`WORKER_REPLAY_FORBIDDEN`, `:881`–`:889`).
  A refusal still writes its BLOCKED audit entry (`task_store.py:5880`–`:5886`).
- **What a pre-start failure stores (Claude).** A `RouteError` with no route result stores `state='BLOCKED'`, the route code,
  `provider_type`/`model`, no artifact, and `execution` only when the route gave execution facts (`:6026`–`:6047`, `:6061`).
  Route codes raised before process output: `CLAUDE_PROFILE_INVALID`, `CLAUDE_ENV_INVALID`, `CLAUDE_REQUEST_INVALID`,
  `CLAUDE_CONFIG_INVALID` (`developer_routes/claude.py:68`, `:90`, `:103`–`:109`). Whether `run_route` raises them
  before the spawn is UNKNOWN (not read).
- **Lineage.** `record-pm --continues P` refuses when P is `child` or `replan` (`lineage_counts.py:299`–`:301`) or already
  has a successor (`:304`–`:314`). One REPLAN per lineage (`task_submission_cli.py:1646`–`:1650`). So a REPLAN Task whose
  delegate failed to start can be neither continued nor replaced. The fork rule stays.
- **Repair Tasks.** The claim lives on the root Task, names the repair Task by `repair_task_id`, and binds
  `packet_sha256` (`review_repair.py:846`–`:856`). The digest covers the packet *before* repair 2's High Debug fields
  are added (`:749`–`:753`, then `:827`–`:830`). The packet itself is stored nowhere. When the delegate returns (a start
  failure returns 1, `task_submission_cli.py:6063`) the claim becomes `DISPATCHED` (`review_repair.py:919`). `REPAIR_RETRY`
  marks it `FAILED` and appends a claim, which spends a repair (`:857`–`:865`).
- **Repair cap.** `_repair_run_stamp` counts a Claude start failure with `execution: None` as a run
  (`task_submission_cli.py:7410`–`:7453`). `_check_delegate_repair_cap` skips the Task being delegated (`:7358`–`:7360`).
  Repair #2 needs a root cause. A packet with `high_debug_report_sha256` satisfies it through `_check_repair_packet_rca`
  (`:7484`–`:7486`, `:7292`–`:7325`).

## 2. Start failure: definition

A Task's stored `developer` D is a **start failure** only when every check passes. Unknown, malformed or failing means
"not a start failure" (fail closed). Checks 1–5 read the record only. Check 6 reads the live D6.

1. `D.provider_profile == 'claude'`, `D.backend_session_semantics == 'CLI_REPORTED_SESSION_ID'`, `D.state == 'BLOCKED'`.
2. `D.error_code` is in `START_FAILURE_CODES` (the four codes in §1). PR 1 confirms in `run_route` that each is raised
   before the spawn. A code that can follow a spawn is dropped (SPEC_MISMATCH if none remain).
3. `D.artifact`, `artifact_sha256` and `usage` are `None`. `progress`, `no_changes_diagnosis` and `blocked_reason` are
   absent, and `changed_files` is absent or `[]`.
4. `D.execution` is `None`, or it has `native_session_id`, `process_exit_code` and `stdout_sha256` all `None` and
   `cleanup_status == 'CONFIRMED'`.
5. `completion.state == 'WAITING_EXECUTOR'`, `completion.evidence.result_head is None`. No `completion_events`,
   `review_repair_claims`, `merge_attempt`, `abandonment` or `published_pr`.
6. `_d6_unchanged_probe(...)(D.source_sha, write_paths=D.write_paths)` (`:7383`–`:7407`) returns `True`.

**Never a start failure:** any `DEVELOPER_*` state. Also the codes `CLAUDE_RESULT_UNKNOWN`, `CLAUDE_NO_CHANGES`,
`CLAUDE_WRITE_SCOPE_VIOLATION`, `CLAUDE_OUTPUT_TOO_LARGE`, `CLAUDE_OUTPUT_INVALID`, `CLAUDE_STATUS_FAILED`,
`CLAUDE_QUOTA_EXHAUSTED` and `CLAUDE_D6_BINDING_CHANGED` (`:5993`, raised after a run too). An Owner denial
(`CLAUDE_DISPATCH_DENIED`, `OWNER_DISPATCH_DENIED`) and a non-Claude route are never one either.
`CLAUDE_QUOTA_EXHAUSTED` and `CLAUDE_STATUS_FAILED` remain in `NEVER_START_FAILURE_CODES` for `record_checks`
(`tools/llmtool/llmtool/start_failure.py`), so `task advance` and the repair count still never treat them as a start
failure.
A refusal before the CAS (`LLMTOOL_SOURCE_STALE`, D6, gate, chain) leaves `developer: None`, so the Task can simply be
delegated again. That case is not a start failure.

**Admitted by `retry_checks` (`task retry-start` only):** `tools/llmtool/llmtool/start_failure.py` `classify` runs
`retry_checks` for checks 1–5 and then the live D6 check 6 (`d6_unchanged`). `retry_checks` admits three run shapes
(each requiring check 1 from `record_checks`: `D.provider_profile == 'claude'`,
`D.backend_session_semantics == 'CLI_REPORTED_SESSION_ID'`, `D.state == 'BLOCKED'`):

1. **Start failure (`record_checks`):** checks 1–5 above pass, with `_nothing_later_started` ignoring `#3012`
   `DIRECT_D6_DEVELOPER` / `developer-ended:` terminal events in `completion_events` and also checking
   `completion_event_tombstones`.
2. **No-change quota stop (`_quota_retry_checks`, `quota_stop_no_change`):**
   - Check 2: `D.error_code == 'CLAUDE_QUOTA_EXHAUSTED'`; `D.progress` is a dict with exact keys
     `{'state', 'head_sha', 'changed_files', 'unfinished_checks', 'session_id'}` where `progress['state'] == 'QUOTA_EXHAUSTED'`,
     `D.source_sha` is 40 lowercase hex chars and `progress['head_sha'] == D.source_sha`, `progress['changed_files'] == []`,
     `progress['unfinished_checks']` is a list of strings, and `progress['session_id']` matches `[A-Za-z0-9_-]{8,128}`;
     `D.execution` is a dict with `status == 'BLOCKED'` and `native_session_id` either `None` or equal to
     `progress['session_id']`.
   - Check 3: `artifact`, `artifact_sha256` and `usage` are present and `None`; `no_changes_diagnosis` and
     `blocked_reason` are absent or `None`; `changed_files` is absent, `None`, or `[]`.
   - Check 4: `D.execution.get('cleanup_status') == 'CONFIRMED'`.
   - Check 5 (`_check_5`): `completion.state == 'WAITING_EXECUTOR'`, `completion.evidence.result_head is None`, and
     `_nothing_later_started` returns `True`.
3. **No-work status failure (`_status_failure_retry_checks`, PR #3248 / `ca67d9a1`):**
   - Check 2: `D.error_code == 'CLAUDE_STATUS_FAILED'`, and `D.claude_failure_evidence` is a dict with `is_error is True`
     and `num_turns` an `int` with `0 <= num_turns <= 1`.
   - Check 3: `artifact`, `artifact_sha256` and `usage` are present and `None`; `progress`, `no_changes_diagnosis` and
     `blocked_reason` are absent or `None`; `changed_files` is absent, `None`, or `[]`.
   - Check 4: `D.execution` is a dict with `status == 'BLOCKED'`, `'native_session_id' in execution` with
     `execution['native_session_id'] is None`, and `cleanup_status == 'CONFIRMED'`.
   - Check 5 (`_check_5`): `completion.state == 'WAITING_EXECUTOR'`, `completion.evidence.result_head is None`, and
     `_nothing_later_started` returns `True`.

## 3. Retry: entry, write and dispatch gate

- **Entry:** `llmtool task retry-start TASK --executor-task D6 --pm-session S` (caller check as at `:7980`–`:7993`). It
  takes no scope arguments. It rebuilds the request from D and the Task: route, `read_paths`, `write_paths`,
  `owner_assignment_ref` and `egress_basis` from D. `acceptance` comes from `pm_assignment` and must equal D's.
  For a repair Task, the packet is loaded as §4 says.
- **Order:** caller, Owner policy and quota checks, then every refusal of `run_task_claude_delegate` except `:5818`. Then,
  in `_delegate_chain_gate` (`:7614`–`:7659`, chain locks held), the Task is re-read and checks 1–6 run on that snapshot.
  For a repair Task, §4 also runs. The CAS runs last. `run_task_claude_delegate` gains an `expected_failed_developer`
  argument. With it, `:5818` accepts `previous == D` only, and the CAS (`:5931`–`:5935`) expects
  `{schema_version: 2, state: PM_RESPONDED, developer: D, completion: C}`, where C is the stored completion. The fresh
  completion built at `:5915` must equal C, else `START_RETRY_D6_CHANGED`. The CAS writes `developer` and
  `start_failures` and leaves `completion` unchanged. It stays `d6_bind_compare_and_update`. A BLOCKED developer holds
  no D6 (`task_store.py:3963`–`:3967`), so the PENDING one takes it again under the binding lock (`:5899`–`:5903`). That
  lock refuses a D6 that another live Task now holds, and `expected` reaches the gate (`:4166`–`:4170`).
- **New developer:** built as at `:5898`–`:5914` (`DEVELOPER_PENDING`, new `assignment_id` and `session_id`,
  `provider_type`/`model` `None`). `source_sha`, scope, `executor_task_id` and `owner_assignment_ref` equal D's.
- **`start_failures`** (new top-level field, append-only, at most 2): `{failed_developer: D, record_sha256, retry_assignment_id,
  d6_head, retried_at, pm_session_id}`.
- **Gate action `START_RETRY` (`worker_dispatch.py`, F1).**
  - Added to `AUDIT_ACTIONS` (`:50`–`:54`) and to the stored-audit action list (`task_store.py:2362`–`:2365`).
  - `task_store_attempts` classifies it after the role-timeout branch and before `REASSIGN` (`:743`–`:753`): old
    `provider_profile == 'claude'`, old `state == 'BLOCKED'`, new `state == 'DEVELOPER_PENDING'` gives
    `[('claude-developer', 'START_RETRY')]`. Today every such write is refused (§1), so the new branch removes no refusal.
  - `authorize_task_store_change` runs `evaluate` as usual (`:820`–`:825`), then `_start_retry_valid(current, changes,
    expected, old, new)`, modelled on `_role_timeout_retry_valid` (`:633`–`:663`). It requires all of these:
    - `expected['developer'] == old` and `expected['completion'] == current['completion']`.
    - `start_failure.record_checks(current)` passes checks 1–5.
    - `set(changes) == {'developer', 'start_failures'}`.
    - The new developer is PENDING with `provider_type`, `model`, `artifact`, `execution`, `usage` and `error_code` `None`.
    - Its `assignment_id` is 32 hex and differs from D's and every archived one. Its `session_id` differs from D's.
    - It equals D in `selection_source`, `provider_profile`, `backend_session_semantics`, `source_sha`,
      `source_sha_binding`, `owner_assignment_ref`, `executor_task_id`, `read_paths`, `write_paths`, `acceptance`
      and `egress_basis`.
    - `changes['start_failures']` is the stored list plus one entry with `failed_developer == old`,
      `retry_assignment_id == new.assignment_id` and `record_sha256 == current.record_sha256`.
    - `_assignment_audit_binding(current, new)` (`:355`–`:369`) is not `None`.
  - Any miss refuses `WORKER_START_RETRY_PRECONDITION`. A Task with `MAX_START_RETRIES_PER_TASK` (2) earlier ALLOWED
    `START_RETRY` entries refuses `WORKER_START_RETRY_LIMIT`. Both are audited like every denial (`task_store.py:5880`–`:5886`).
  - Live D6 check 6 stays in the CLI, as the role-timeout design keeps its fresh D6 check out of the gate (`:634`–`:636`).
- **After the CAS:** the existing PENDING→DISPATCHING write (`:5940`–`:5941`) is an initial provider binding
  (`worker_dispatch.py:508`–`:521`). It is audited `DISPATCH` (`:764`–`:772`) under the new assignment's binding. So the
  adapter's transition lookup (`:377`–`:386`, `:434`–`:448`) works as on a first delegate, and nothing else changes.
- **TaskStore rule (`task_store.py`).** `start_failures` and `repair_packet` (§4) join `FIELDS` (`:101`–`:108`). They are
  validated by the optional-field pattern (`:2029`–`:2051`). `start_failures` changes only by that one append, in a write
  whose stored `developer` equals the new entry's `failed_developer`. Otherwise the store refuses `START_RETRY_INVALID`.
  Clearing `developer` stays forbidden (`:5850`).
- **CLI refusals (no write):** `START_RETRY_NOT_START_FAILURE` (with the check number), `START_RETRY_D6_CHANGED`,
  `START_RETRY_LIMIT_REACHED` (a third failure goes to the PM), `START_RETRY_CONFLICT`, plus the §4 codes.
- **Applies to:** a first-delegate Task, a REPLAN Task (`lineage` untouched, so `admit_replan` still sees one REPLAN),
  and a repair Task (§4).

## 4. Repair Task retry (F2)

- **Persisted packet.** From PR 2, the delegate's first CAS (`:5931`–`:5935`) also writes `repair_packet`, the exact
  `_validate_repair_packet` output (`:5261`–`:5286`, `:5875`–`:5877`) sent to the provider, High Debug fields included.
  - The store accepts `repair_packet` only in the write that sets `developer` from `None`, and never changes or removes it
    (`REPAIR_PACKET_IMMUTABLE`).
  - Its text is reviewer or High Debug text the store already keeps (`task_store.py:2244`, `high_debug.report`).
- **Packet encoding and bound (v2 F1).**
  - `canonical(x)` = `json.dumps(x, ensure_ascii=True, sort_keys=True, separators=(',', ':'))`. This is the encoding
    of the prompt's `TASK_JSON` (`task_submission_cli.py:5886`–`:5887`) and of `packet_sha256` (`review_repair.py:751`–`:753`).
    Its output is pure ASCII.
  - `repair_packet` is stored as the string `canonical(P)`, not as a JSON object. It is byte-for-byte the
    `untrusted_repair_reference` value inside `TASK_JSON`, because nested serialization with the same options is identical.
    PR 2 computes it once from the validated P and checks that `TASK_JSON` contains it before the CAS.
    A string is needed because the record encoding (`_json_bytes`, `task_store.py:907`–`:909`) uses `ensure_ascii=False`
    and then strict UTF-8. A lone surrogate, which `_validate_repair_packet` accepts and `canonical` escapes, would
    fail that encoding if P were stored as an object. The ASCII string always encodes.
  - The store requires all of these, else `REPAIR_PACKET_INVALID`: `type` is `str`; `isascii()`;
    `1 ≤ len ≤ REPAIR_PACKET_MAX_BYTES`; `json.loads` gives a dict that passes the `:5261`–`:5286` rules; and
    `canonical` of that dict equals the string. That last check makes the stored text the only encoding of P.
  - `REPAIR_PACKET_MAX_BYTES = 65536` (`task_store.py`). It admits every packet a Claude delegate accepts today.
    `canonical(P)` is a strict substring of the prompt, so `:5890` (≤ `MAX_PROMPT_BYTES` 65536, `developer_routes/claude.py:17`)
    and `:5894` (≤ `_CLAUDE_PROMPT_MAX_BYTES` 65535, `:76`) already keep it under 65535 bytes. Retry is Claude-only
    (§2 check 1), so no other route's limit applies. The old 16384-byte bound rejected valid packets: under
    `ensure_ascii=True` each BMP non-ASCII character becomes `\uXXXX` (6 bytes). So a 6000-character CJK High Debug
    excerpt is 36000 bytes, and with a 2000-character CJK reviewer excerpt the packet is about 48400 bytes. A non-BMP
    character is 12 bytes (a surrogate pair), so 6000 of them (72000 bytes) are refused by `:5890` today and need no admission.
  - Bindings are unchanged. Every check in "Packet binding" below runs on P = `json.loads(repair_packet)`. Since
    `canonical(B)` is ASCII, its UTF-8 digest is the `packet_sha256` that `review_repair.py:751`–`:753` computes. The retry
    passes P to the delegate, which re-validates it and re-serializes the identical bytes into `TASK_JSON`.
  - Record size. `MAX_RECORD_BYTES` (1 MiB, `task_store.py:55`) and its refusal (`:3731`) are unchanged. In the record,
    `_json_bytes` escapes `"` and `\` again, so the field takes at most 2 × 65536 bytes, and about 7/6 of its length
    for CJK text. This is headroom taken from T's later artifact write, which keeps its 512 KiB cap (`:57`).
  - A repair Task recorded before PR 2 has no `repair_packet`. Its retry refuses `START_RETRY_REPAIR_PACKET_UNAVAILABLE`,
    and the PM uses `REPAIR_RETRY`.
- **Root claim lookup.** As in `review_repair.py:713`–`:734`, retry-start reads every Task in `store.task_ids()` and
  collects each `review_repair_claims` entry whose `repair_task_id` equals the retried Task T.
  - Exactly one root R with exactly one claim C is required. A read error, or zero or several matches, refuses
    `START_RETRY_REPAIR_ROOT_UNKNOWN`.
  - C must be `DISPATCHED` and the last claim of its family in R. Its `executor_task` must equal `D.executor_task_id`,
    and its `head_sha` must equal `D.source_sha`. Otherwise the retry refuses `START_RETRY_REPAIR_CLAIM_INVALID`.
  - `repair_packet` present while no claim names T also refuses `START_RETRY_REPAIR_CLAIM_INVALID`.
- **Packet binding** (`start_failure.repair_packet_matches(P, C, R)`, pure). Any miss refuses
  `START_RETRY_REPAIR_PACKET_MISMATCH`.
  - P's identity fields match C and R: `P.task == R.task_id`, `P.pr == C.pr`, `P.executor_task == C.executor_task` and
    `P.failed_head == C.head_sha`. A review claim has `comment_id` set: `P.version == C.version` and
    `P.verdict_comment_id == C.comment_id`. A test claim has `comment_id: None` (`:851`): both are 0.
  - **Base digest.** B is P without `high_debug_report_untrusted_data` and `high_debug_report_sha256`.
    - A CI packet is a test packet whose excerpt starts with `CI_CHECK_FAILURE ` (the test at `:251`–`:252`). Its
      header (`:454`–`:455`) must parse exactly, with a check name in `CI_REPAIR_CHECKS`. The identity digest rebuilt
      from it (`:469`–`:474`) must equal `C.packet_sha256`.
    - Every other packet (review, EC2 remote test): `sha256(canonical(B)) == C.packet_sha256` (`:751`–`:753`).
  - **High Debug binding (repair 2 and 3).**
    - If C has `high_debug_report_sha256`, then `P.high_debug_report_sha256` equals it. R must also hold an entry E with
      `family == C.family`, `no_pr` not `True`, `status == 'RCA_CONFIRMED'`, `examined_sha == C.head_sha` and
      `report_sha256 == C.high_debug_report_sha256`. This is the store's own binding (`task_store.py:2299`–`:2310`).
    - `P.high_debug_report_untrusted_data == E.report[:6000]` (`review_repair.py:828`–`:830`).
    - If C has no such field, P has neither High Debug field.
- **Dispatch.** The bound P is passed as `repair_packet`, so the delegate's `_check_repair_rca` takes the packet path
  (`:7484`–`:7486`) and re-checks R's High Debug entry (`:7292`–`:7325`).
- **No repair claim is added.** The retry writes T only. R, C (still `DISPATCHED`, same `repair_task_id`) and every count
  stay unchanged.

## 5. Counts and gates unchanged

- No claim, Task or `continues` link is created, so `lineage_counts`, `chain_review_repairs`, `_review_gate` and the auto
  limit read what they read before. `start_failures` is read by no counter.
- One `developer` slot per Task, so `_repair_run_stamp` counts T at most once. The retried run counts as a first run would,
  and the failed start already counted for other Tasks. T's own cap check skips T (`:7358`–`:7360`).
- `DELEGATE_REPAIR_LIMIT_REACHED`, repair #2's RCA requirement, `REPAIR_RETRY` and REPLAN admission stay unchanged.

## 6. Successor left by a refused delegate

- **Refused before the CAS:** S has `developer: None` and counts nothing (`:7417`). `CONTINUES_PREDECESSOR_HAS_SUCCESSOR`
  is correct, and the PM re-delegates S. PR 3 makes that refusal name S when S is empty (no `developer`, `completion`,
  claims or lineage).
- **Refused after the CAS with a start failure:** `task retry-start S`. Otherwise the ordinary flow applies; no fork.

## 7. Ordered PRs

Each PR changes llmtool gate code. The PM checks its files against the rule-file set of #2199 §3.6 and gets that
design's security review where it applies (registry not read). Tests follow Owner #763 A: no credential-shaped
strings. They inject the route, the probe and `_screen_text` outcomes, and never weaken a check.

1. **Gate, store and pure predicate (not wired).** Built from `main`.
   - Files: new `tools/llmtool/llmtool/start_failure.py` (`START_FAILURE_CODES`, `record_checks`, `classify(record,
     d6_unchanged)`, `repair_packet_matches`). `worker_dispatch.py` (`START_RETRY`, `_start_retry_valid`,
     `MAX_START_RETRIES_PER_TASK`). `task_store.py` (action list, `start_failures`, `repair_packet`, §3 and §4 rules).
   - Confirms `START_FAILURE_CODES` in `developer_routes/__init__.py`.
   - Tests:
     - `tests/test_start_failure.py`: each §2 check, each never-start code, a raising probe, and each packet-binding
       miss (base digest, CI identity, High Debug digest, report text, missing E).
     - `tests/test_worker_dispatch_start_retry.py` (gate refusals): a valid retry is ALLOWED and audited under the new
       binding. Each of these refuses `WORKER_START_RETRY_PRECONDITION`: unbound `expected`, a non-start code, a native
       session, a reused `assignment_id`, a changed scope field, `completion` in the changes, and a wrong archive entry.
       A third retry refuses `WORKER_START_RETRY_LIMIT`, and a PAUSED policy refuses with its own code. A non-Claude
       BLOCKED→PENDING still refuses `WORKER_REASSIGN_PRECONDITION`. The following PENDING→DISPATCHING write is
       `DISPATCH`, and `authorize_dispatch` finds it.
     - `tests/test_task_store_start_failures.py`: append-only, max 2, archive mismatch refused, clear still forbidden,
       a refused write keeps its BLOCKED audit entry, `repair_packet` write-once.
     - Packet bound and encoding (same file):
       - A boundary packet is accepted: a repair-2 packet with a 6000-character CJK High Debug excerpt and a 2000-character
         CJK reviewer excerpt, stored as `canonical(P)` (`ensure_ascii=True`, over 16384 bytes). It also works next to a
         512 KiB plain-diff artifact.
       - A packet with a lone-surrogate excerpt is accepted and round-trips exactly.
       - Each of these refuses `REPAIR_PACKET_INVALID`: a 65537-byte string, a non-ASCII string, a non-canonical string
         (other key order or spacing), a decoded shape outside `:5261`–`:5286`, and an object instead of a string.
       - `REPAIR_PACKET_MAX_BYTES >= developer_routes.claude.MAX_PROMPT_BYTES`, so a later prompt-limit raise cannot
         silently reject packets.
       - All text is plain or CJK prose, with no credential-shaped strings.
2. **Wiring.**
   - Files: `task_submission_cli.py` (`repair_packet` persisted at the first CAS, `run_task_retry_start` and parser,
     `expected_failed_developer`).
   - Tests: `tests/test_task_retry_start.py`: first delegate, REPLAN (lineage unchanged), dirty D6, native session,
     limit, concurrent write, a repair-1 retry, root-claim refusals (none, two, `UNKNOWN` or `FAILED` claim), and a
     pre-PR 2 repair Task (packet unavailable).
   - **Successful repair-2 retry:** root R holds attempt 2 `DISPATCHED` with `high_debug_report_sha256` H and an
     `RCA_CONFIRMED` entry with digest H at the failed head. T holds the persisted packet and a `CLAUDE_CONFIG_INVALID`
     start failure. With the probe and the route runner injected, the retry is ALLOWED and the injected route receives
     the packet with H. Its prompt's `TASK_JSON` contains the stored `repair_packet` string byte-for-byte, also for the
     maximal CJK boundary packet. R's claims are byte-identical afterwards, `lineage_counts` is unchanged, and T ends
     `DEVELOPER_RESPONDED`. A packet with the wrong H refuses `START_RETRY_REPAIR_PACKET_MISMATCH`.
3. **Advance and continuation diagnostics.** `task_advance.py` (`derive_repair_state` returns `START_FAILED` for checks
   1–5, and step `DEVELOPER_START_FAILED` stops for the PM with no automatic retry). `lineage_counts.py` (the refusal
   names an empty successor). Tests: the advance step and `check_continues` cases.

**Open PRs (PM disposition, final):**

- **#2215 and #2217:** closed unmerged. Replaced by PR 1, built fresh from `main`. None of their commits are reused, and
  their remaining scope is carried by PRs 2–3 of this plan.
- **#2197:** keep. This plan does not touch it. It follows #2199 §5 migration.
