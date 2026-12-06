# PoC #2697 frozen inputs: Stage 0 accuracy probes and five sample PRs

Status: written before any run of the code index. No command was run to
produce this note, and it records no result, measurement or opinion about the
tool.

All probes are evaluated at commit
`2bc3799b87bca3f79c4dea8649758b40b4dd4042` (main), the commit from which the
Developer worktree starts.

## Method and scope

The ground truth below is the state of the files in this Task's read list at
that commit. A caller probe lists the functions that call the named function
directly, or through the dynamic attribute access named in the probe. An
importer probe lists the files or functions that import the named module.
Where a probe concerns function-local imports, the whole named file was read,
so the list of functions is complete for that file. Module-level importer
probes use the import block at the head of each file in the read list. No
repository-wide search was run, and this note does not claim one; every answer
set is therefore scoped to the files read and says so.

The files read for the ground truth are listed below; each probe's basis says
whether the whole file or only the head import block was used:

- `scripts/llmtool_monitor.py`
- `scripts/test_llmtool_monitor_busy_window_2281.py`
- `tools/llmtool/llmtool/developer_routes/base.py`
- `tools/llmtool/llmtool/remote_test_part1.py`
- `tools/llmtool/llmtool/remote_test_part2.py`
- `tools/llmtool/llmtool/remote_test_part3.py`
- `tools/llmtool/llmtool/task_review_part1.py`
- `tools/llmtool/llmtool/task_submission_cli.py`
- `tools/llmtool/tests/test_developer_route_task_paths.py`
- `tools/llmtool/tests/test_remote_test_timeouts_2281.py`
- `tools/llmtool/tests/test_review_packet_policy_2281.py`
- `tools/llmtool/tests/test_task_delegate_repair_cap.py`

## Stage 0 accuracy probes

### C1. Callers of `_snapshot_value`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: callers of a named function, direct calls.

Ground truth: `_changed_files`, `_changed_symlink`, `_git_signature` and
`_git_state_difference`, all in
`tools/llmtool/llmtool/developer_routes/base.py`. Seven call sites: two in
`_changed_files`, two in `_changed_symlink`, one in `_git_signature`, two in
`_git_state_difference`.

Basis: read the whole file. The definition is the function `_snapshot_value`;
the call sites are visible in the four named function bodies. Manual check:
`_partial_work_facts` reaches the value only through `_changed_files`, so it is
not a caller.

### C2. Callers of `_snapshot_failure_facts`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: callers of a named function, direct calls.

Ground truth: `_snapshot_git`, `_git_status_paths` and `run_route`, all in
`tools/llmtool/llmtool/developer_routes/base.py`. Ten call sites: two in
`_snapshot_git`, two in `_git_status_paths`, six in `run_route`.

Basis: read the whole file. The definition is the function
`_snapshot_failure_facts`; the call sites are in the three named function
bodies.

### C3. Callers of `_git_status_paths`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: callers of a named function, direct calls.

Ground truth: `_partial_work_facts` and `run_route`, both in
`tools/llmtool/llmtool/developer_routes/base.py`. Three call sites: one in
`_partial_work_facts`, two in `run_route`.

Basis: read the whole file. The definition is the function
`_git_status_paths`; the call sites are in the two named function bodies.
Manual check: `run_route` passes the result into sets at both of its call
sites; `_partial_work_facts` calls it once.

### C4. Callers of `_route_timeout_limits`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: callers of a named function, direct calls.

Ground truth: `resolve_route_timeout`, in
`tools/llmtool/llmtool/developer_routes/base.py`, with one call site.

Basis: read the whole file. The definition is the function
`_route_timeout_limits`; its only call is in `resolve_route_timeout`.

### C5. Callers of `stuck_alerts`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: callers of a named function, called as `mon.stuck_alerts` on the module
handle loaded by the test.

Ground truth, restricted to
`scripts/test_llmtool_monitor_busy_window_2281.py`:
`test_stuck_alerts_default_1800_when_key_missing_or_invalid` (one call),
`test_stuck_alerts_uses_valid_configured_busy_window` (two calls) and
`test_stuck_alerts_never_follows_symlinked_policy_file` (one call). Three
functions, four call sites within that file.

Basis: read the whole test file. The definition is in
`scripts/llmtool_monitor.py` as the function `stuck_alerts`; the four call
sites are in the three named test methods. The answer set is deliberately the
callers inside this test file; no repository-wide caller search was run.

### C6. Callers of `_ssh_argv`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: callers of a named function, called as `remote_test._ssh_argv`.

Ground truth: six functions across the read list call `_ssh_argv`.

In `tools/llmtool/tests/test_remote_test_timeouts_2281.py`:
`test_ssh_argv_adds_only_two_numeric_words` (one call),
`test_configured_values_reach_the_remote_argv` (one call),
`test_incident_route_uses_the_configured_timeouts` (one call) and
`test_command_digest_covers_the_timeout_words` (three calls).

In `tools/llmtool/llmtool/remote_test_part2.py`, the function `run_remote_test`
calls it once. In `tools/llmtool/llmtool/remote_test_part3.py`, the function
`run_incident_remote_test` calls it once.

Six functions, eight call sites.

Basis: read the whole test file, `remote_test_part2.py` and
`remote_test_part3.py`. The definition is the function `_ssh_argv` in
`remote_test_part2.py`; the eight calls are in the six named functions.

### C7. Callers of `_remote_test_timeouts`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: callers of a named function, called as `remote_test._remote_test_timeouts`.

Ground truth: seven functions across the read list call
`_remote_test_timeouts`.

In `tools/llmtool/tests/test_remote_test_timeouts_2281.py`:
`test_no_keys_keep_180_480_and_540` (one call),
`test_configured_values_reach_the_remote_argv` (one call),
`test_local_refuses_module_above_total_minus_reserve` (one call),
`test_local_refuses_total_too_short_for_the_reserve` (one call) and
`test_local_refuses_total_not_below_the_ssh_timeout` (two calls).

In `tools/llmtool/llmtool/remote_test_part2.py`, the function `run_remote_test`
calls it once. In `tools/llmtool/llmtool/remote_test_part3.py`, the function
`run_incident_remote_test` calls it once.

Seven functions, eight call sites.

Basis: read the whole test file, `remote_test_part2.py` and
`remote_test_part3.py`. The definition is the function `_remote_test_timeouts`
in `remote_test_part2.py`; the eight calls are in the seven named functions.

### C8. Callers of `_d6_name`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: callers of a named function, reached through a function-local import.

Ground truth, in `tools/llmtool/tests/test_task_delegate_repair_cap.py`:
`_entry` (one call) and `test_d6_derived_from_another_head_refuses` (one call).
Both import `_d6_name` from `llmtool.high_debug` inside the function. Two
functions, two call sites.

Basis: read the whole test file. The definition is in `llmtool.high_debug`;
the two calls are in the two named functions.

### C9. Callers of the `provider_evidence` hook through dynamic attribute access

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: callers of a named function, where the callable is obtained with
`getattr`.

Ground truth: `_result_evidence` in
`tools/llmtool/llmtool/developer_routes/base.py`, with one dynamic call. It
reads `getattr(route, 'provider_evidence', None)` into a local callable and
then calls that callable with the parsed output.

Basis: read the whole file. The only `getattr` of the name `provider_evidence`
is in `_result_evidence`; `DeveloperRoute.provider_evidence` defines the hook
but does not call it through `getattr`, and `run_route` calls
`_result_evidence` directly.

### C10. Callers of the `outside_reads` hook through dynamic attribute access

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: callers of a named function, where the callable is obtained with
`getattr`.

Ground truth: `_result_outside_reads` in
`tools/llmtool/llmtool/developer_routes/base.py`, with one dynamic call. It
reads `getattr(route, 'outside_reads', None)` into a local callable and then
calls that callable with the parsed output.

Basis: read the whole file. The only `getattr` of the name `outside_reads` is
in `_result_outside_reads`; `DeveloperRoute.outside_reads` defines the hook but
does not call it through `getattr`, and `run_route` calls
`_result_outside_reads` directly.

### C11. Callers of the `provider_quota_reported` hook through dynamic attribute access

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: callers of a named function, where the callable is obtained with
`getattr`.

Ground truth: `_quota_evidence` in
`tools/llmtool/llmtool/developer_routes/base.py`, with one dynamic call. It
reads `getattr(route, 'provider_quota_reported', None)` into a local callable
and then calls that callable with the parsed output.

Basis: read the whole file. The only `getattr` of the name
`provider_quota_reported` is in `_quota_evidence`;
`DeveloperRoute.provider_quota_reported` defines the hook but does not call it
through `getattr`, and `run_route` calls `_quota_evidence` directly.

### I1. Importers of `llmtool.task_submission_cli`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: importers of a named module, including function-local imports.

Ground truth: four files in the read list.

- `tools/llmtool/llmtool/developer_routes/base.py` imports
  `_redact_rejected_output` from `..task_submission_cli` inside the function
  `_exit_diagnostic` (function-local).
- `tools/llmtool/llmtool/remote_test_part2.py` imports `result_head_admitted`
  from `.task_submission_cli` inside the function `run_remote_test`
  (function-local).
- `tools/llmtool/tests/test_developer_route_task_paths.py` imports the module
  at module level as `cli`.
- `tools/llmtool/tests/test_task_delegate_repair_cap.py` imports the module at
  module level.

Four import statements in four files, two of them function-local.

Basis: read `developer_routes/base.py`, `remote_test_part2.py`,
`test_developer_route_task_paths.py` and `test_task_delegate_repair_cap.py` in
full. Manual check: the two function-local imports sit inside function bodies,
not in the head import block; both are included here.

### I2. Functions with a function-local import from `llmtool.high_debug`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: importers of a named module, restricted to function-local imports in one
file.

Ground truth, in `tools/llmtool/tests/test_task_delegate_repair_cap.py`:
`_entry` (imports `_d6_name`), `test_missing_report_section_refuses` (imports
`REPORT_SECTIONS`), `test_entry_and_event_from_run_high_debug_pass` (imports
the `high_debug` module) and `test_d6_derived_from_another_head_refuses`
(imports `_d6_name`). Four functions, four function-local import statements.

Basis: read the whole test file. Manual check: the module-level import in this
file is `from test_high_debug import _review_fail_claim`, which imports a
different module and is excluded; the four function-local imports named above
are the complete set for `llmtool.high_debug`.

### I3. Functions with a function-local import of `main_incident_store`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: importers of a named module, restricted to function-local imports in one
file.

Ground truth, in `tools/llmtool/llmtool/remote_test_part3.py`:
`_screen_incident_receipt`, `_incident_denied` and
`run_incident_remote_test`. Three functions, three function-local import
statements of `from . import main_incident_store`.

Basis: read the whole file. Each of the three function bodies contains its own
import; no module-level import of `main_incident_store` appears in this file.

### I4. Functions with a function-local import of `load_route_config`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: importers of a named module, restricted to function-local imports of the
name `load_route_config` from the package module.

Ground truth, in `tools/llmtool/llmtool/developer_routes/base.py`:
`_route_timeout_limits`, `resolve_route_max_diff_bytes`,
`resolve_route_max_task_paths` and `resolve_route_max_prompt_bytes`. Four
functions, four function-local `from . import load_route_config` statements.

Basis: read the whole file. Manual check: the four resolvers each defer the
import until the function runs; no other function in this file imports
`load_route_config`.

### I5. Functions with a function-local import from `llmtool.task_store`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: importers of a named module, restricted to function-local imports in one
file.

Ground truth, in `tools/llmtool/tests/test_task_delegate_repair_cap.py`:
`test_entry_and_event_from_run_high_debug_pass`, which imports `TaskStore` and
`new_id`. One function, one function-local import statement.

Basis: read the whole test file. The file also has a module-level
`from llmtool import task_store as task_store_module`, which is not counted in
this function-local answer set.

### I6. Module-level importers of `llmtool.repair_policy`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: importers of a named module, module-level imports.

Ground truth: five files in the read list import `repair_policy` at module
level: `tools/llmtool/llmtool/task_review_part1.py`,
`tools/llmtool/llmtool/task_submission_cli.py`,
`tools/llmtool/tests/test_remote_test_timeouts_2281.py`,
`tools/llmtool/tests/test_task_delegate_repair_cap.py` and
`tools/llmtool/tests/test_review_packet_policy_2281.py`.

Basis: read the head import block of every file in the read list and the
whole of the test files that use the module. Manual check: `task_review_part1`
imports two named functions from `.repair_policy`; the two test files import
the module to patch or read policy values. `remote_test_part2.py` imports
`repair_policy` only inside the function `_remote_test_timeouts`, so it is not
a module-level importer and is excluded from this answer set.

### I7. Module-level importers of `llmtool.errors`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: importers of a named module, module-level imports.

Ground truth: eight files in the read list import `errors` or a name from it
at module level:

- `tools/llmtool/llmtool/developer_routes/base.py`
- `tools/llmtool/llmtool/task_review_part1.py`
- `tools/llmtool/llmtool/remote_test_part1.py`
- `tools/llmtool/llmtool/task_submission_cli.py`
- `tools/llmtool/tests/test_developer_route_task_paths.py`
- `tools/llmtool/tests/test_remote_test_timeouts_2281.py`
- `tools/llmtool/tests/test_review_packet_policy_2281.py`
- `tools/llmtool/tests/test_task_delegate_repair_cap.py`

Basis: read the head import block of every file in the read list and the whole
of the test files. Manual check: `remote_test_part3.py` uses `LLMToolError`
without importing `errors`, so it is not an importer of the module.

### I8. Module-level importers of `llmtool.task_store`

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: importers of a named module, module-level imports.

Ground truth: four files in the read list import `task_store` at module level:

- `tools/llmtool/llmtool/remote_test_part1.py`
- `tools/llmtool/llmtool/task_submission_cli.py`
- `tools/llmtool/tests/test_developer_route_task_paths.py`
- `tools/llmtool/tests/test_task_delegate_repair_cap.py`

Basis: read the head import block of every file in the read list and the whole
of the test files. Manual check: `test_task_delegate_repair_cap.py` also has
the function-local import in `test_entry_and_event_from_run_high_debug_pass`
listed as I5; that import is excluded from this module-level answer set.

### I9. Module-level importers of `llmtool.developer_routes` or its submodules

Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.

Kind: importers of named modules, module-level imports.

Ground truth: two files in the read list.

- `tools/llmtool/llmtool/task_submission_cli.py` imports from
  `.developer_routes` (the package exports), from `.developer_routes.base`,
  from `.developer_routes.gw_agent` and from `.developer_routes.agy`, for four
  module-level import statements.
- `tools/llmtool/tests/test_developer_route_task_paths.py` imports
  `developer_routes` and `developer_routes.base`, for two module-level import
  statements.

Two files, six module-level import statements.

Basis: read the head import block of both files and the whole test file.
Manual check: `developer_routes/base.py` is inside the package and imports its
siblings relatively, not through `llmtool.developer_routes`, so it is not an
importer of the package name. `remote_test_part1.py` imports the
`developer_routes` package only inside the function `_ssh_timeout`, so it is
not a module-level importer and is excluded from this answer set.

## Five sample PRs

Every base commit below is the parent of the merge commit, as supplied from the
repository history for this note. The file set is the set of files changed by
the merged PR: the file set a Developer needed. This note did not run Git.

### PR #2695

- Merge commit: `51fa416a98f87d798900cf743c9034e555c66513`
- Base commit: `d31f7f7d572b2d8ed01ef8dd692172c0ed674866`
- Changed files:
  - `tools/llmtool/llmtool/developer_routes/base.py`
  - `tools/llmtool/llmtool/task_submission_cli.py`
  - `tools/llmtool/tests/test_developer_route_task_paths.py`
- Stored Task spec read list: PM completes at freeze (not in this note's read
  set).

### PR #2692

- Merge commit: `8b603c35e435ea157f40768041e6f271488cfb74`
- Base commit: `98f0381268bbf708d804bc381739b92c6b8339bf`
- Changed files:
  - `tools/llmtool/llmtool/task_submission_cli.py`
  - `tools/llmtool/tests/test_task_delegate_repair_cap.py`
- Stored Task spec read list: no stored Task; its PR description stands in for
  the goal, as section 5 allows. PM completes the read list at freeze.

### PR #2693

- Merge commit: `e0ea466e684a5c6b7a313b60d6f036db9ac8da38`
- Base commit: `8b603c35e435ea157f40768041e6f271488cfb74`
- Changed files:
  - `scripts/llmtool_monitor.py`
  - `scripts/test_llmtool_monitor_busy_window_2281.py`
- Stored Task spec read list: PM completes at freeze (not in this note's read
  set).

### PR #2690

- Merge commit: `9a43d103e8cf8414ea9e086d3b36b7b023a24ac6`
- Base commit: `cd891aed07a2dedc79777706a2b4c2fea92a0478`
- Changed files:
  - `tools/llmtool/llmtool/task_review_part1.py`
  - `tools/llmtool/tests/test_review_packet_policy_2281.py`
- Stored Task spec read list: PM completes at freeze (not in this note's read
  set).

### PR #2694

- Merge commit: `d31f7f7d572b2d8ed01ef8dd692172c0ed674866`
- Base commit: `546da3808bb5fec3a61da921cc0ec02347545a43`
- Changed files:
  - `tools/llmtool/llmtool/remote_test_part1.py`
  - `tools/llmtool/llmtool/remote_test_part2.py`
  - `tools/llmtool/llmtool/remote_test_part3.py`
  - `tools/llmtool/tests/test_ec2_changed_tests_2491.py`
  - `tools/llmtool/tests/test_remote_test.py`
  - `tools/llmtool/tests/test_remote_test_incident.py`
  - `tools/llmtool/tests/test_remote_test_timeouts_2281.py`
- Stored Task spec read list: PM completes at freeze (not in this note's read
  set).

## Freeze handoff

The note supplies the twenty probes with commit, expected answer set and basis,
and the five sample PRs with merge commit, base commit and changed file set.
The only part left for the PM at freeze is the stored Task spec read list for
each sample where one exists; this note marks each such place and does not
guess it. No tool run has started, and this note contains no tool result,
measurement or opinion.
