# #3495 OpenCode pre-launch refusal inventory

**Scope and status:** Inventory only for [Issue #3495](https://github.com/davidcatcat/davidcattoolsproject/issues/3495) (Advisor decision 1, slice C). This document lists every refusal that the OpenCode direct developer adapter ([opencode_direct_developer.py](../../tools/llmtool/llmtool/opencode_direct_developer.py)) and the OpenCode delegate ([task_submission_cli.py](../../tools/llmtool/llmtool/task_submission_cli.py) `run_task_opencode_delegate` and its pre-launch callers and gates, including [direct_reassignment.py](../../tools/llmtool/llmtool/direct_reassignment.py) and [lineage_counts.py](../../tools/llmtool/llmtool/lineage_counts.py)) can raise before the OpenCode `run` process starts (`subprocess.Popen` in `opencode_direct_developer.py` `run`), together with what the Task's `developer` record holds afterwards and whether each code can also be raised after that process has started.

**No recommendation:** This document makes no recommendation about which refusals to admit as start failures. A later slice decides from this inventory (see [start-failure-retry-2188.md](start-failure-retry-2188.md) for the existing per-route definitions).

---

## 1. What the Task `developer` record holds after a pre-launch refusal

The `developer` record depends on whether the refusal happens **before** or **after** the compare-and-set (CAS) claim in `task_submission_cli.py` `run_task_opencode_delegate`:

1. **Pre-CAS refusals (no Task write):**
   - **Fresh dispatch (`developer` was `None`):** No Task write occurs. `developer` remains `None` (no `state`, no `error_code`, no `execution` facts).
   - **Reassignment (`--reassign-from`):** No Task write occurs, so the prior `developer` record is left unchanged. When the prior assignment was `DEVELOPER_OUTCOME_UNKNOWN` with `dispatch_boundary == 'STOPPED'` (explicitly admitted by `direct_reassignment.py` `inspect`), **the prior `developer` record keeps its existing `execution` facts** (`execution` is present, not `None`). When the prior assignment was `DEVELOPER_PENDING` or `DEVELOPER_DISPATCHING` at `dispatch_boundary == 'PREPARED'`, `execution` is `None`.
   - **ENV-2 bootstrap recovery (`_env_bootstrap_redispatch_record`):** No Task write occurs, so the prior `DEVELOPER_UNAVAILABLE` record (`dispatch_boundary == 'PREPARED'`, `execution: None`) is left unchanged.
   - **Exception — `DIRECT_CHILD_OUTCOME_UNKNOWN`:** When `_recover_direct_child_dispatch` observes `DEVELOPER_DISPATCHING` with `liveness == 'DEAD'`, it writes `state='DEVELOPER_OUTCOME_UNKNOWN'`, `error_code='DIRECT_CHILD_NOT_RUNNING'`, and `execution` facts (`status='UNKNOWN'`, `cleanup_status='UNKNOWN'`, `usage_source='UNKNOWN'`, all process and source fields `None`) before raising `DIRECT_CHILD_OUTCOME_UNKNOWN`.
   - **Exception — `direct_reassignment.py` `claim` after `reassign_direct_developer`:** If `store.reassign_direct_developer` succeeds and `_install_successor` or the post-claim `bind_executor_task` check then refuses (`DIRECT_REASSIGN_D6_LOCK`, `DIRECT_REASSIGN_D6_BINDING_MISMATCH`, `DIRECT_REASSIGN_PENDING_MISMATCH`), the Task's `developer` record has already moved to `state='DEVELOPER_PENDING'`, `error_code=None`, `execution=None` with the new `assignment_id` and `direct_handoffs` entry.

2. **Post-CAS, pre-`Popen` refusals (after `DEVELOPER_PENDING` / `DEVELOPER_DISPATCHING` is written):**
   - **`DirectOpenCodeError` with `attempted=False`:** `run_task_opencode_delegate` sets `state='DEVELOPER_UNAVAILABLE'` and `error_code=<exc.direct_opencode_code>`, and leaves **`execution=None`** (no execution facts).
   - **Unexpected `Exception` (`OPENCODE_ADAPTER_UNKNOWN`):** `run_task_opencode_delegate` sets `state='DEVELOPER_OUTCOME_UNKNOWN'`, `error_code='OPENCODE_ADAPTER_UNKNOWN'`, and **`execution` is present** (`status='UNKNOWN'`, `cleanup_status='UNKNOWN'`, `usage_source='UNKNOWN'`, all process and source fields `None`).
   - **Interrupt or host termination (`OPENCODE_INTERRUPTED`, `OPENCODE_HOST_TERMINATED`):** `_persist_opencode_interruption` sets `state='DEVELOPER_OUTCOME_UNKNOWN'`, `error_code='OPENCODE_INTERRUPTED'` or `'OPENCODE_HOST_TERMINATED'`, and **`execution` is present** (`_interrupted_execution`).

---

## 2. Pre-CAS refusals: delegate entry, scope, and card delivery

These refusals occur in `task_submission_cli.py` before the CAS claim in `run_task_opencode_delegate`. None of them can be raised after the OpenCode `run` process has started (`Pre-start only`). On a fresh dispatch, `developer` remains `None` (`execution` absent); on a refused reassignment, the prior `developer` record is unchanged (keeping `execution` facts if it was `DEVELOPER_OUTCOME_UNKNOWN` at `dispatch_boundary == 'STOPPED'`).

| Code | Raising site (file and function) | Task `developer` record afterwards (fresh / reassignment) | Post-start classification |
| --- | --- | --- | --- |
| `PMCallerRefused` (`exc.code`) | `task_submission_cli.py` `run_task_delegate_checked` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `<QUOTA_CODE>` (`_quota_gate`) | `task_submission_cli.py` `run_task_delegate_checked` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_COMPANION_READ_MISSING` | `task_submission_cli.py` `_delegate_with_scope_advice` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `WORKER_ID_RETIRED_ALIAS` | `task_submission_cli.py` `run_task_delegate` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DIRECT_REASSIGN_ROUTE_REFUSED` | `task_submission_cli.py` `run_task_delegate` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `TIMEOUT_INVALID` | `task_submission_cli.py` `_delegate_timeout` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `TIMEOUT_OVER_HARD_CAP` | `task_submission_cli.py` `_delegate_timeout` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `TIMEOUT_OVER_ROUTE_MAX` | `task_submission_cli.py` `_delegate_timeout` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `ROUTE_CONFIG_INVALID` | `task_submission_cli.py` `_delegate_timeout`, `_assignment_paths` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DIRECT_REASSIGN_NO_AUTHORIZED_ALTERNATE` | `task_submission_cli.py` `_auto_direct_replacement` | Prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DIRECT_REASSIGN_ALTERNATE_UNAVAILABLE` | `task_submission_cli.py` `_auto_direct_replacement`, `run_task_opencode_delegate` | Prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DEVELOPER_ACCEPTANCE_INVALID` | `task_submission_cli.py` `_validate_acceptance_scope` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `PM_RESPONSE_ACCEPTANCE_COUNT` | `task_submission_cli.py` `_validate_acceptance_scope` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_TEXT_INVALID` | `task_submission_cli.py` `_screen_prelaunch_text` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_TEXT_SENSITIVE` | `task_submission_cli.py` `_screen_text`, `_developer_card_prefix` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `TASK_LINEAGE_PENDING` | `task_submission_cli.py` `run_task_delegate` (`--background`) | `None` / prior record unchanged | Pre-start only |
| `DIRECT_REASSIGN_LEASE_UNAVAILABLE` | `task_submission_cli.py` `_serialize_direct_dispatch` | Prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DIRECT_CHILD_LIVENESS_UNKNOWN` | `task_submission_cli.py` `run_task_delegate` (`--background`), `_recover_direct_child_dispatch` | Prior `DEVELOPER_DISPATCHING` record unchanged | Pre-start only |
| `DIRECT_CHILD_D6_BINDING_UNVERIFIED` | `task_submission_cli.py` `_recover_direct_child_dispatch` | Prior `DEVELOPER_DISPATCHING` record unchanged | Pre-start only |
| `DIRECT_CHILD_STILL_RUNNING` | `task_submission_cli.py` `run_task_delegate` (`--background`), `_recover_direct_child_dispatch` | Prior `DEVELOPER_DISPATCHING` record unchanged | Pre-start only |
| `DIRECT_CHILD_SPAWN_NOT_AUTHORIZED` | `task_submission_cli.py` `_recover_direct_child_dispatch` | Prior `DEVELOPER_DISPATCHING` record unchanged | Pre-start only |
| `DIRECT_CHILD_SPAWN_OUTCOME_UNVERIFIED` | `task_submission_cli.py` `_recover_direct_child_dispatch` | Prior `DEVELOPER_DISPATCHING` record unchanged | Pre-start only |
| `DIRECT_CHILD_LAUNCH_EVIDENCE_MISSING` | `task_submission_cli.py` `_recover_direct_child_dispatch` | Prior `DEVELOPER_DISPATCHING` record unchanged | Pre-start only |
| `DIRECT_CHILD_OUTCOME_UNKNOWN` | `task_submission_cli.py` `_recover_direct_child_dispatch` | Writes `state='DEVELOPER_OUTCOME_UNKNOWN'`, `error_code='DIRECT_CHILD_NOT_RUNNING'`, `execution` present (`status='UNKNOWN'`) | Pre-start only |
| `D6_SOURCE_BINDING_MISMATCH` | `task_submission_cli.py` `_delegate_d6_binding`, `run_task_delegate` (`--background`) | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `D6_CLAUDE_RESERVED` | `task_submission_cli.py` `_reject_claude_reserved_d6` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `PATH_LIST_INVALID` | `task_submission_cli.py` `_assignment_paths` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `PATH_LIST_EMPTY` | `task_submission_cli.py` `_assignment_paths` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `PATH_LIMIT_EXCEEDED` | `task_submission_cli.py` `_assignment_paths` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `PATH_OUTSIDE_REPO` | `task_submission_cli.py` `_assignment_paths` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `PATH_INVALID` | `task_submission_cli.py` `_assignment_paths` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DUPLICATE_PATH` | `task_submission_cli.py` `_assignment_paths` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `WRITE_PATH_NOT_IN_READ_PATHS` | `task_submission_cli.py` `_assignment_paths` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `WORKFLOW_GRANT_REFUSED` | `task_submission_cli.py` `_validate_delegate_workflow_grants` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `REPAIR_PACKET_INVALID` | `task_submission_cli.py` `_validate_repair_packet` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `OPENCODE_MODEL_INVALID` | `task_submission_cli.py` `_opencode_developer_profile`, `_opencode_profile_invalid_error` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `OPENCODE_ROLE_ACCOUNT_UNSUPPORTED` | `task_submission_cli.py` `_opencode_developer_profile` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `WorkerDispatchDenied` (`decision.reason_code`) | `task_submission_cli.py` `run_task_delegate` (`--background`), `run_task_opencode_delegate` (reassignment) | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `OPENCODE_SKILL_PIN_FAILED` | `task_submission_cli.py` `_developer_card_prefix` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `OPENCODE_ROLE_CARD_MISSING` | `task_submission_cli.py` `_developer_card_prefix` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `OPENCODE_ROLE_CARD_PIN_MISMATCH` | `task_submission_cli.py` `_developer_card_prefix` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `OPENCODE_SKILL_TEXT_REFUSED` | `task_submission_cli.py` `_developer_card_prefix` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `SKILL_MANIFEST_*` | `task_submission_cli.py` `_developer_card_prefix` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `OPENCODE_SKILL_PROMPT_TOO_LARGE` | `task_submission_cli.py` `run_task_opencode_delegate` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| Uncoded `LLMToolError` (PM response missing, duplicate dispatch, `context_stdin`, PM assignment/acceptance mismatch, acceptance scope, prompt size, PyYAML/profile/options/steps/role config, `TaskStoreConflict`) | `task_submission_cli.py` `run_task_opencode_delegate`, `_opencode_developer_profile` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |

---

## 3. Reassignment and chain-gate refusals (one row per code)

Every refusal code raised by `direct_reassignment.py`, `lineage_counts.py`, and the repair-cap / chain-gate checks in `task_submission_cli.py` is listed individually below. All of these run before `subprocess.Popen` (`Pre-start only`).

| Code | Raising site (file and function) | Task `developer` record afterwards | Post-start classification |
| --- | --- | --- | --- |
| `DIRECT_REASSIGN_ASSIGNMENT_MISMATCH` | `direct_reassignment.py` `inspect` | Prior `developer` unchanged (keeps `execution` if `STOPPED`) | Pre-start only |
| `DIRECT_REASSIGN_SCOPE_MISMATCH` | `direct_reassignment.py` `_checked_scope` | Prior `developer` unchanged (keeps `execution` if `STOPPED`) | Pre-start only |
| `DIRECT_REASSIGN_D6_BINDING_MISMATCH` | `direct_reassignment.py` `inspect`, `_install_successor`, `claim`, `authoring_route`; `task_submission_cli.py` `run_task_opencode_delegate` | Prior `developer` unchanged if in `inspect` (keeps `execution` if `STOPPED`); `DEVELOPER_PENDING`, `error_code=None`, `execution=None` if raised in `claim` after `reassign_direct_developer` | Pre-start only |
| `DIRECT_REASSIGN_ALREADY_CLAIMED` | `direct_reassignment.py` `inspect` | Prior `developer` unchanged | Pre-start only |
| `DIRECT_REASSIGN_LAUNCH_UNVERIFIED` | `direct_reassignment.py` `inspect` | Prior `developer` unchanged | Pre-start only |
| `DIRECT_REASSIGN_STATE_REFUSED` | `direct_reassignment.py` `inspect` | Prior `developer` unchanged | Pre-start only |
| `DIRECT_REASSIGN_SESSION_UNVERIFIED` | `direct_reassignment.py` `_repair_packet` | Prior `developer` unchanged (keeps `execution` if `STOPPED`) | Pre-start only |
| `DIRECT_REASSIGN_REPAIR_CLAIM_UNVERIFIED` | `direct_reassignment.py` `_repair_packet` | Prior `developer` unchanged (keeps `execution` if `STOPPED`) | Pre-start only |
| `DIRECT_REASSIGN_REPAIR_PACKET_UNVERIFIED` | `direct_reassignment.py` `_repair_packet` | Prior `developer` unchanged (keeps `execution` if `STOPPED`) | Pre-start only |
| `DIRECT_REASSIGN_TEST_POLICY_UNVERIFIED` | `direct_reassignment.py` `test_policy` | Prior `developer` unchanged (keeps `execution` if `STOPPED`) | Pre-start only |
| `DIRECT_REASSIGN_D6_LOCK` | `direct_reassignment.py` `_install_successor` | `DEVELOPER_PENDING`, `error_code=None`, `execution=None` (written by `reassign_direct_developer` before `_install_successor`) | Pre-start only |
| `DIRECT_REASSIGN_PENDING_MISMATCH` | `direct_reassignment.py` `_install_successor`, `claim` | Prior `developer` unchanged if `plan.resumed` in `claim`; `DEVELOPER_PENDING`, `error_code=None`, `execution=None` if in `_install_successor` after `reassign_direct_developer` | Pre-start only |
| `DIRECT_REASSIGN_RESULT_UNVERIFIED` | `direct_reassignment.py` `verified_repair_result` | `None` / prior `developer` unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DIRECT_REASSIGN_RESULT_EVIDENCE_INVALID` | `direct_reassignment.py` `effective_writer_admission` | `None` / prior `developer` unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DIRECT_REASSIGN_ROOT_INVALID` | `direct_reassignment.py` `authoring_route` | `None` / prior `developer` unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `LINEAGE_LOCK_INVALID` | `lineage_counts.py` `acquire_chain_lock`, `acquire_chain_locks` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `LINEAGE_LOCK_BUSY` | `lineage_counts.py` `_local_lock` (converted to `DELEGATE_REPAIR_COUNT_UNAVAILABLE` by `_delegate_chain_gate`) | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `CONTINUATION_LINK_REQUIRED` | `lineage_counts.py` `check_continuation_link` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_REPAIR_COUNT_UNAVAILABLE` | `task_submission_cli.py` `_check_delegate_repair_cap`, `_repair_run_stamp`, `_check_repair_limits`, `_check_chain_repair_count`, `_delegate_chain_gate` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_SCREEN_RECORD_INVALID` | `task_submission_cli.py` `_check_developer_screen_disposition` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_SCREEN_DISPOSITION_REQUIRED` | `task_submission_cli.py` `_check_developer_screen_disposition` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_REPAIR_LIMIT_REACHED` | `task_submission_cli.py` `_check_repair_limits` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_HIGH_DEBUG_REF_INVALID` | `task_submission_cli.py` `_check_repair_rca` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_HIGH_DEBUG_TASK_REQUIRED` | `task_submission_cli.py` `_check_repair_rca` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_HIGH_DEBUG_TASK_INVALID` | `task_submission_cli.py` `_check_repair_rca`, `_check_repair_packet_rca` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_HIGH_DEBUG_LINEAGE_MISMATCH` | `task_submission_cli.py` `_check_repair_rca` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_HIGH_DEBUG_ISSUE_UNVERIFIED` | `task_submission_cli.py` `_check_repair_rca` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_HIGH_DEBUG_CAUSE_UNVERIFIED` | `task_submission_cli.py` `_check_repair_rca` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_HIGH_DEBUG_TIME_MISMATCH` | `task_submission_cli.py` `_check_repair_rca` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |
| `DELEGATE_HIGH_DEBUG_HEAD_MOVED` | `task_submission_cli.py` `_check_repair_rca` | `None` / prior record unchanged (may keep `execution` if `STOPPED`) | Pre-start only |

---

## 4. Post-CAS, pre-`Popen` refusals: bootstrap and OpenCode adapter

These refusals occur after the CAS in `task_submission_cli.py` `run_task_opencode_delegate` has written `DEVELOPER_PENDING` / `DEVELOPER_DISPATCHING`, and before `subprocess.Popen(argv, ...)` starts the OpenCode `run` process in `opencode_direct_developer.py` `run`.

| Code | Raising site (file and function) | Task `developer` record afterwards (`state`, `error_code`, `execution`) | Post-start classification |
| --- | --- | --- | --- |
| `OPENCODE_D6_BINDING_CHANGED` | `task_submission_cli.py` `run_task_opencode_delegate`, `_refresh_d6_binding_after_bootstrap`; `opencode_direct_developer.py` `run`, `_observed_run_id` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_D6_BINDING_CHANGED`, `execution=None` | Pre-start only |
| `ENV_BOOTSTRAP_TRUST_UNAVAILABLE` | `task_submission_cli.py` `_load_bootstrap_trust_sha256` | `DEVELOPER_UNAVAILABLE`, `ENV_BOOTSTRAP_TRUST_UNAVAILABLE`, `execution=None` | Pre-start only |
| `TRUST_*` (`TrustError.code`) | `task_submission_cli.py` `_dispatcher_trust_anchor` | `DEVELOPER_UNAVAILABLE`, `TRUST_*`, `execution=None` | Pre-start only |
| `ENV_BOOTSTRAP_DISPATCHER_IDENTITY` | `task_submission_cli.py` `_trusted_d6_helper_source` | `DEVELOPER_UNAVAILABLE`, `ENV_BOOTSTRAP_DISPATCHER_IDENTITY`, `execution=None` | Pre-start only |
| `ENV_BOOTSTRAP_SOURCE_UNTRUSTED` | `task_submission_cli.py` `_trusted_d6_helper_source`, `_bootstrap_registered_d6` | `DEVELOPER_UNAVAILABLE`, `ENV_BOOTSTRAP_SOURCE_UNTRUSTED`, `execution=None` | Pre-start only |
| `ENV_BOOTSTRAP_DISPATCHER_DIRTY` | `task_submission_cli.py` `_trusted_d6_helper_source` | `DEVELOPER_UNAVAILABLE`, `ENV_BOOTSTRAP_DISPATCHER_DIRTY`, `execution=None` | Pre-start only |
| `ENV_BOOTSTRAP_UNAVAILABLE` | `task_submission_cli.py` `_bootstrap_registered_d6` | `DEVELOPER_UNAVAILABLE`, `ENV_BOOTSTRAP_UNAVAILABLE`, `execution=None` | Pre-start only |
| `ENV_BOOTSTRAP_REJECTED` | `task_submission_cli.py` `_bootstrap_registered_d6` | `DEVELOPER_UNAVAILABLE`, `ENV_BOOTSTRAP_REJECTED`, `execution=None` | Pre-start only |
| `OPENCODE_ENV2_MARKER_INVALID` | `task_submission_cli.py` `_refresh_d6_binding_after_bootstrap` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_ENV2_MARKER_INVALID`, `execution=None` | Pre-start only |
| `OPENCODE_MODEL_INVALID` | `opencode_direct_developer.py` `validate_model` (via `run`, `configuration`) | `DEVELOPER_UNAVAILABLE`, `OPENCODE_MODEL_INVALID`, `execution=None` | Pre-start only |
| `OPENCODE_WORKTREE_INVALID` | `opencode_direct_developer.py` `run` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_WORKTREE_INVALID`, `execution=None` | Pre-start only |
| `OPENCODE_SCOPE_INVALID` | `opencode_direct_developer.py` `_valid_paths` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_SCOPE_INVALID`, `execution=None` | Pre-start only |
| `TIMEOUT_INVALID` | `opencode_direct_developer.py` `resolved_timeout` | `DEVELOPER_UNAVAILABLE`, `TIMEOUT_INVALID`, `execution=None` | Pre-start only |
| `TIMEOUT_OVER_HARD_CAP` | `opencode_direct_developer.py` `resolved_timeout` | `DEVELOPER_UNAVAILABLE`, `TIMEOUT_OVER_HARD_CAP`, `execution=None` | Pre-start only |
| `TIMEOUT_OVER_ROUTE_MAX` | `opencode_direct_developer.py` `resolved_timeout` | `DEVELOPER_UNAVAILABLE`, `TIMEOUT_OVER_ROUTE_MAX`, `execution=None` | Pre-start only |
| `ROUTE_CONFIG_INVALID` | `opencode_direct_developer.py` `resolved_timeout`, `resolved_max_prompt_bytes` | `DEVELOPER_UNAVAILABLE`, `ROUTE_CONFIG_INVALID`, `execution=None` | Pre-start only |
| `OPENCODE_BUDGET_INVALID` | `opencode_direct_developer.py` `resolved_timeout` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_BUDGET_INVALID`, `execution=None` | Pre-start only |
| `OPENCODE_PROMPT_INVALID` | `opencode_direct_developer.py` `_screen_prompt` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_PROMPT_INVALID`, `execution=None` | Pre-start only |
| `OPENCODE_PROMPT_SENSITIVE` | `opencode_direct_developer.py` `_screen_prompt` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_PROMPT_SENSITIVE`, `execution=None` | Pre-start only |
| `OPENCODE_PROMPT_TOO_LARGE` | `opencode_direct_developer.py` `_screen_prompt` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_PROMPT_TOO_LARGE`, `execution=None` | Pre-start only |
| `OPENCODE_SOURCE_INVALID` | `opencode_direct_developer.py` `_read_scoped_file` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_SOURCE_INVALID`, `execution=None` | Pre-start only |
| `OPENCODE_SOURCE_CHANGED` | `opencode_direct_developer.py` `_read_scoped_file`, `run` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_SOURCE_CHANGED`, `execution=None` | Pre-start only |
| `OPENCODE_SOURCE_UNAVAILABLE` | `opencode_direct_developer.py` `_screen_sources` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_SOURCE_UNAVAILABLE`, `execution=None` | Pre-start only |
| `OPENCODE_DELIVERY_CALLBACK_INVALID` | `opencode_direct_developer.py` `run` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_DELIVERY_CALLBACK_INVALID`, `execution=None` | Pre-start only |
| `WORKER_DISPATCH_CONTEXT_UNAVAILABLE` | `opencode_direct_developer.py` `run` | `DEVELOPER_UNAVAILABLE`, `WORKER_DISPATCH_CONTEXT_UNAVAILABLE`, `execution=None` | Pre-start only |
| `OPENCODE_VERSION_OUTPUT_TOO_LARGE` | `opencode_direct_developer.py` `_version` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_VERSION_OUTPUT_TOO_LARGE`, `execution=None` | Pre-start only |
| `OPENCODE_VERSION_UNSUPPORTED` | `opencode_direct_developer.py` `_version` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_VERSION_UNSUPPORTED`, `execution=None` | Pre-start only |
| `OPENCODE_CONFIG_UNAVAILABLE` | `opencode_direct_developer.py` `run` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_CONFIG_UNAVAILABLE`, `execution=None` | Pre-start only |
| `OPENCODE_HOME_UNAVAILABLE` | `opencode_direct_developer.py` `_safe_environment` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_HOME_UNAVAILABLE`, `execution=None` | Pre-start only |
| `WorkerDispatchDenied` (`exc.dispatch_code`) | `opencode_direct_developer.py` `run` | `DEVELOPER_UNAVAILABLE`, `exc.dispatch_code`, `execution=None` | Pre-start only |
| `OPENCODE_SPAWN_AUTHORIZATION_REFUSED` | `opencode_direct_developer.py` `run` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_SPAWN_AUTHORIZATION_REFUSED`, `execution=None` | Pre-start only |
| `OPENCODE_RUNTIME_UNAVAILABLE` | `opencode_direct_developer.py` `run`, `_version` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_RUNTIME_UNAVAILABLE`, `execution=None` (pre-`Popen`); `DEVELOPER_OUTCOME_UNKNOWN` with `execution` present if `lifecycle.own(process)` fails after `Popen` | **Also post-start** (see [Section 5](#5-refusals-that-can-also-be-raised-after-the-opencode-process-starts)) |
| `OPENCODE_TIMEOUT` | `opencode_direct_developer.py` `_version`, `_await_exit_without_reap`, `run` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_TIMEOUT`, `execution=None` (from `_version`); `DEVELOPER_OUTCOME_UNKNOWN` with `execution` present (from `run`) | **Also post-start** (see [Section 5](#5-refusals-that-can-also-be-raised-after-the-opencode-process-starts)) |
| `OPENCODE_CLEANUP_UNKNOWN` | `opencode_direct_developer.py` `_await_exit_without_reap`, `run` | `DEVELOPER_UNAVAILABLE`, `OPENCODE_CLEANUP_UNKNOWN`, `execution=None` (from `_version` -> `_await_exit_without_reap`); `DEVELOPER_OUTCOME_UNKNOWN` with `execution` present (from `run`) | **Also post-start** (see [Section 5](#5-refusals-that-can-also-be-raised-after-the-opencode-process-starts)) |
| `OPENCODE_STEPS_INVALID` | `opencode_direct_developer.py` `_validate_steps` (via `configuration`, `parse_json_events`) | `DEVELOPER_UNAVAILABLE`, `OPENCODE_STEPS_INVALID`, `execution=None` (from `configuration`); `DEVELOPER_OUTCOME_UNKNOWN` with `execution` present (from `parse_json_events`) | **Also post-start** (see [Section 5](#5-refusals-that-can-also-be-raised-after-the-opencode-process-starts)) |
| `OPENCODE_ADAPTER_UNKNOWN` | `task_submission_cli.py` `run_task_opencode_delegate` | `DEVELOPER_OUTCOME_UNKNOWN`, `OPENCODE_ADAPTER_UNKNOWN`, `execution` present (`status='UNKNOWN'`) | **Also post-start** (see [Section 5](#5-refusals-that-can-also-be-raised-after-the-opencode-process-starts)) |
| `OPENCODE_INTERRUPTED` | `task_submission_cli.py` `_persist_opencode_interruption` | `DEVELOPER_OUTCOME_UNKNOWN`, `OPENCODE_INTERRUPTED`, `execution` present (`status='UNKNOWN'`) | **Also post-start** (see [Section 5](#5-refusals-that-can-also-be-raised-after-the-opencode-process-starts)) |
| `OPENCODE_HOST_TERMINATED` | `task_submission_cli.py` `_persist_opencode_interruption` | `DEVELOPER_OUTCOME_UNKNOWN`, `OPENCODE_HOST_TERMINATED`, `execution` present (`status='UNKNOWN'`) | **Also post-start** (see [Section 5](#5-refusals-that-can-also-be-raised-after-the-opencode-process-starts)) |

**Removed read-size limit (#3643):** The per-file and total read-size limit (`OPENCODE_SOURCE_TOO_LARGE`, `max_source_file_bytes`, and `max_source_total_bytes`) was removed by Owner decision on [#3643](https://github.com/davidcatcat/davidcattoolsproject/issues/3643) so OpenCode has no read-size limit, matching the other AI Developer routes. The route configuration (`developer-routes.json`) and its loader (`developer_routes.load_route_config()`) no longer define or accept `max_source_file_bytes` or `max_source_total_bytes`; a configuration that still carries either retired key is refused with `ROUTE_CONFIG_INVALID`, the same way the loader treats any unknown or retired key.

---

## 5. Refusals that can also be raised after the OpenCode process starts

Each code below can be raised before `subprocess.Popen(argv, ...)` in `opencode_direct_developer.py` `run` **and** can also be raised after the OpenCode `run` process has started:

- **`OPENCODE_RUNTIME_UNAVAILABLE`:** Raised pre-start when `opencode` is missing from `PATH`, `executable` is not absolute, or `subprocess.Popen` fails; also raised after `subprocess.Popen(argv, ...)` succeeds if `lifecycle.own(process)` raises an `Exception` inside the launch `try` block, in which case `exc.attempted` is `True` and `run_task_opencode_delegate` stores `DEVELOPER_OUTCOME_UNKNOWN` with `execution` facts.
- **`OPENCODE_TIMEOUT`:** Raised pre-start by `_version` if `opencode --version` exceeds `VERSION_TIMEOUT_SECONDS`; also raised post-start by `run` (in the selector loop or `_await_exit_without_reap`) when the OpenCode `run` process exceeds `work_deadline`, in which case `exc.attempted` is `True` and `run_task_opencode_delegate` stores `DEVELOPER_OUTCOME_UNKNOWN` with `execution` facts.
- **`OPENCODE_CLEANUP_UNKNOWN`:** Raised pre-start if `_version` calls `_await_exit_without_reap` and `_observe_exit_without_reap` raises an `Exception`; also raised post-start by `run` (via `_await_exit_without_reap` or when `cleanup != 'CONFIRMED'` after `lifecycle` exits), in which case `exc.attempted` is `True` and `run_task_opencode_delegate` stores `DEVELOPER_OUTCOME_UNKNOWN` with `execution` facts.
- **`OPENCODE_STEPS_INVALID`:** Raised pre-start by `configuration` (calling `_validate_steps`) before `subprocess.Popen(argv, ...)`; also raised post-start by `parse_json_events` (calling `_validate_steps(step_limit)`) after the OpenCode `run` process has exited 0, in which case `exc.attempted` is `True` and `run_task_opencode_delegate` stores `DEVELOPER_OUTCOME_UNKNOWN` with `execution` facts.
- **`OPENCODE_ADAPTER_UNKNOWN`:** Raised pre-start if an unexpected `Exception` (not `DirectOpenCodeError`) occurs in `run_task_opencode_delegate` after the CAS and before `subprocess.Popen(argv, ...)` (for example in `store.prepare_direct_dispatch`, `Path(root).resolve(strict=True)`, or `tempfile.TemporaryDirectory`); also raised post-start if an unexpected `Exception` escapes `opencode_direct_developer.run` after `subprocess.Popen(argv, ...)` has started. In both cases `run_task_opencode_delegate` stores `DEVELOPER_OUTCOME_UNKNOWN` with `execution` facts (`status='UNKNOWN'`).
- **`OPENCODE_INTERRUPTED` and `OPENCODE_HOST_TERMINATED`:** Raised pre-start if `KeyboardInterrupt` or `CLIHostTermination` arrives after the CAS and before `subprocess.Popen(argv, ...)`; also raised post-start if the signal or host termination arrives while the OpenCode `run` process is running (or after `run()` returns). In both cases `_persist_opencode_interruption` stores `DEVELOPER_OUTCOME_UNKNOWN` with `execution` facts (`status='UNKNOWN'`).
