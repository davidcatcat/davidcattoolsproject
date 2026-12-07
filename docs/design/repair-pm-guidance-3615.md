# #3615 PM guidance on review repair

## Problem

`llmtool task repair` previously accepted no PM note, and the repair packet carried only the reviewer text excerpt (plus any confirmed High Debug report). Because a `PM_SPEC_CORRECTION` continuation cannot continue a split child or a `REPLAN` Task, a PM had no way to pass repair guidance to the Developer without spending one of the lineage's three AI Debugs.

## Design

### CLI option and validation

`llmtool task repair` accepts an optional `--guidance TEXT` argument (`run_task_repair` passes `pm_guidance` to `review_repair.repair_review`).

- Cannot be combined with `--from-hosted-linux` or `--recover-claim`, and is refused on test-failure repairs (`REPAIR_GUIDANCE_INVALID`).
- Validated before any Task, claim, or D6 write:
  - Non-string, invalid UTF-8, or disallowed control/format characters: `REPAIR_GUIDANCE_INVALID`.
  - Empty or whitespace-only text: `REPAIR_GUIDANCE_EMPTY`.
  - Length exceeding `PM_GUIDANCE_MAX_CHARS` (`2000` characters): `REPAIR_GUIDANCE_TOO_LARGE`.
  - Sensitive content screen hit: `DELEGATE_TEXT_SENSITIVE`.

### Repair packet field and bound

- Packet field: `pm_guidance` (optional string in `repair_packet`, bounded to `PM_GUIDANCE_MAX_CHARS = 2000` characters in `review_repair.py` and `start_failure.py`, and enforced identically by `start_failure.repair_packet_shape_ok` and `task_submission_cli._validate_repair_packet`).
- `packet_sha256` on the repair claim continues to hash the base packet without `high_debug_*` or `pm_guidance`.
- Older stored repair packets and claims without `pm_guidance` remain valid and behave unchanged.

### Audit record and replay / retry-start binding

- When `pm_guidance` is provided, `review_repair.repair_review` records `claim['pm_guidance']` on the `review_repair_claims` entry:
  - `pm_session_id`: the Task's `pm_session_id` (who gave it)
  - `recorded_at`: UTC `%Y-%m-%dT%H:%M:%SZ` timestamp (when)
  - `sha256`: SHA-256 hex digest of the UTF-8 guidance text
- Replaying an existing claim with mismatched or missing guidance (when not yet persisted on `repair_task['repair_packet']`) refuses `REPAIR_GUIDANCE_MISMATCH`.
- `start_failure.repair_packet_matches` verifies `pm_guidance` presence and SHA-256 against `claim['pm_guidance']`, so `task retry-start` and direct reassignment carry the exact same guidance text.

### Route delivery

Every Developer route that receives a repair packet receives `pm_guidance` clearly labelled as PM guidance and kept apart from reviewer findings:
- **Claude (`run_task_claude_delegate`)**, **AGY (`run_task_agy_delegate`)**, **OpenCode (`_opencode_developer_prompt`)** (and `_codex_direct_prompt`): `untrusted_repair_reference.pm_guidance` in `TASK_JSON` / `TASK_PACKET_JSON`, with instructions labelling `untrusted_repair_reference.pm_guidance` as PM guidance separate from reviewer findings.
- **`gw-agent` (`run_task_gw_agent_delegate`)**: appended as a separate `PM guidance:\n<text>` entry in `task.findings` after the reviewer findings entry.

### Invariants

- Guidance never changes the review verdict, repair/test-repair/Debug counts, gates (`_review_gate`, `_read_scope_gate`, dispute gate), read scope, or write scope.
- Works identically for a root Task, a split child, a `REPLAN` Task, and a continuation.
