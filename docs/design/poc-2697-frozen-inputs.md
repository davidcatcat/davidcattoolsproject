# #2697 frozen inputs: Stage 0 accuracy probes and sample Tasks

Status: input note for the PM to freeze in one comment for #2697. Documentation
only. This note was written before any run. It contains no result, measurement
or opinion about the tool. No command was run: every expected answer below was
established by reading the named files and functions, together with the
PM-verified commit facts supplied with this Task.

Every probe is evaluated at main commit
`2bc3799b87bca3f79c4dea8649758b40b4dd4042`, the commit the Developer worktree
starts from.

The caller and importer sets below are counted within the repository files this
note reads:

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

The PM may widen this universe at freeze; these ground truths are complete for
the files listed.

## Stage 0 accuracy probes

### Caller probes

#### C1. Callers of `_valid_failure_excerpt`

- Kind: caller of a named function.
- Target: `_valid_failure_excerpt` in
  `tools/llmtool/llmtool/remote_test_part1.py`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: one caller, `_validate_remote_receipt` in
  `tools/llmtool/llmtool/remote_test_part2.py`.
- Basis: read the definition in `remote_test_part1.py`; read
  `_validate_remote_receipt` in `remote_test_part2.py`; manual check of the
  other files in the read set found no further call. No command was used.

#### C2. Callers of `_final_skipped`

- Kind: caller of a named function.
- Target: `_final_skipped` in `tools/llmtool/llmtool/remote_test_part2.py`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: two callers, `_module_result_ok` and
  `pass_receipt_covers`, both in `tools/llmtool/llmtool/remote_test_part2.py`.
- Basis: read the definition, `_module_result_ok` and `pass_receipt_covers`
  in `remote_test_part2.py`; manual check of the other files in the read set
  found no further call. No command was used.

#### C3. Callers of `max_diff_bytes_ok`

- Kind: caller of a named function.
- Target: `max_diff_bytes_ok` in
  `tools/llmtool/llmtool/developer_routes/base.py`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: one caller, `resolve_route_max_diff_bytes` in
  `tools/llmtool/llmtool/developer_routes/base.py`.
- Basis: read the definition and `resolve_route_max_diff_bytes` in `base.py`;
  manual check of the other files in the read set found no further call. No
  command was used.

#### C4. Callers of `max_prompt_bytes_ok`

- Kind: caller of a named function.
- Target: `max_prompt_bytes_ok` in
  `tools/llmtool/llmtool/developer_routes/base.py`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: one caller, `resolve_route_max_prompt_bytes` in
  `tools/llmtool/llmtool/developer_routes/base.py`, with two call sites in
  that function.
- Basis: read the definition and `resolve_route_max_prompt_bytes` in
  `base.py`; manual check of the other files in the read set found no further
  call. No command was used.

#### C5. Callers of `max_task_paths_ok`

- Kind: caller of a named function.
- Target: `max_task_paths_ok` in
  `tools/llmtool/llmtool/developer_routes/base.py`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: one caller, `resolve_route_max_task_paths` in
  `tools/llmtool/llmtool/developer_routes/base.py`.
- Basis: read the definition and `resolve_route_max_task_paths` in `base.py`;
  manual check of the other files in the read set found no further call. No
  command was used.

#### C6. Callers of `_screen_incident_receipt`

- Kind: caller of a named function.
- Target: `_screen_incident_receipt` in
  `tools/llmtool/llmtool/remote_test_part3.py`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: one caller, `run_incident_remote_test` in
  `tools/llmtool/llmtool/remote_test_part3.py`.
- Basis: read the definition and `run_incident_remote_test` in
  `remote_test_part3.py`; manual check of the other files in the read set
  found no further call. No command was used.

#### C7. Calls through the loop-held callable `fn` and the alias `real_assignment_paths`

- Kind: caller of named functions through dynamic callable access.
- Targets: the delegate entry points held in the `delegates` tuple of
  `test_route_delegates_refuse_9_paths_when_max_task_paths_is_8`, and
  `_assignment_paths` called through the local alias `real_assignment_paths`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: the call through `fn` reaches
  `cli.run_task_opencode_delegate`, `cli.run_task_agy_delegate`,
  `cli.run_task_claude_delegate` and `cli.run_task_gw_agent_delegate`, one per
  route; the call through `real_assignment_paths` reaches
  `cli._assignment_paths`. All are in
  `tools/llmtool/tests/test_developer_route_task_paths.py`.
- Basis: read `test_route_delegates_refuse_9_paths_when_max_task_paths_is_8`
  in `test_developer_route_task_paths.py`, including its nested
  `check_and_stop`. This is callable access through a tuple element and a
  local alias, not a bare imported name. No command was used.

#### C8. Calls of `ec2_busy_window_seconds` through the module object `mon`

- Kind: caller of a named function through dynamic attribute access.
- Target: `ec2_busy_window_seconds` in `scripts/llmtool_monitor.py`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: one test method,
  `test_reader_never_raises_skips_symlinks_and_is_bounded` in
  `scripts/test_llmtool_monitor_busy_window_2281.py`, calls
  `mon.ec2_busy_window_seconds(...)`.
- Basis: read the whole test module
  `scripts/test_llmtool_monitor_busy_window_2281.py` and checked every method
  for that attribute call; `test_stuck_alerts_default_1800_when_key_missing_or_invalid`,
  `test_stuck_alerts_uses_valid_configured_busy_window` and
  `test_stuck_alerts_never_follows_symlinked_policy_file` do not call it. The
  callee is resolved from the imported module object `mon`, not a bare name.
  No command was used.

#### C9. Calls of `stuck_alerts` through the module object `mon`

- Kind: caller of a named function through dynamic attribute access.
- Target: `stuck_alerts` in `scripts/llmtool_monitor.py`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: three test methods in
  `scripts/test_llmtool_monitor_busy_window_2281.py` call
  `mon.stuck_alerts(...)`: `test_stuck_alerts_default_1800_when_key_missing_or_invalid`,
  `test_stuck_alerts_uses_valid_configured_busy_window` and
  `test_stuck_alerts_never_follows_symlinked_policy_file`.
- Basis: read the whole test module and checked every method for that
  attribute call; `test_reader_never_raises_skips_symlinks_and_is_bounded` does
  not call it. The callee is resolved from the imported module object `mon`,
  not a bare name. No command was used.

#### C10. Calls of `_remote_test_timeouts` through the module object `remote_test`

- Kind: caller of a named function through dynamic attribute access.
- Target: `_remote_test_timeouts` in
  `tools/llmtool/llmtool/remote_test_part2.py`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: five test methods in
  `tools/llmtool/tests/test_remote_test_timeouts_2281.py` call
  `remote_test._remote_test_timeouts()`:
  `test_no_keys_keep_180_480_and_540`,
  `test_configured_values_reach_the_remote_argv`,
  `test_local_refuses_module_above_total_minus_reserve`,
  `test_local_refuses_total_too_short_for_the_reserve` and
  `test_local_refuses_total_not_below_the_ssh_timeout`.
- Basis: read the whole test module
  `test_remote_test_timeouts_2281.py` and checked every method for that
  attribute call. The callee is resolved from the imported module object
  `remote_test`, not a bare name. No command was used.

### Importer probes

#### I1. Importers of the module `llmtool.task_submission_cli`

- Kind: importer of a named module.
- Target module: `llmtool.task_submission_cli`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: four importers.
  - `tools/llmtool/llmtool/remote_test_part2.py`: function `run_remote_test`
    has a function-local import `from .task_submission_cli import
    result_head_admitted`.
  - `tools/llmtool/llmtool/developer_routes/base.py`: function
    `_exit_diagnostic` has a function-local import `from ..task_submission_cli
    import _redact_rejected_output`.
  - `tools/llmtool/tests/test_developer_route_task_paths.py`: module-scope
    import as `cli`.
  - `tools/llmtool/tests/test_task_delegate_repair_cap.py`: module-scope
    import.
- Basis: read the module-scope imports of every file in the read set and the
  bodies of `run_remote_test` in `remote_test_part2.py` and `_exit_diagnostic`
  in `developer_routes/base.py`; manual check found no other import of this
  module. No command was used.

#### I2. Importers of the module `llmtool.developer_routes.base`

- Kind: importer of a named module.
- Target module: `llmtool.developer_routes.base`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: two importers, both at module scope.
  - `tools/llmtool/llmtool/task_submission_cli.py`, importing names from
    `.developer_routes.base`.
  - `tools/llmtool/tests/test_developer_route_task_paths.py`, importing
    `base` from `llmtool.developer_routes`.
- Basis: read the module-scope imports of both files and checked the other
  files in the read set. No command was used.

#### I3. Importers of the module `llmtool.repair_policy`

- Kind: importer of a named module.
- Target module: `llmtool.repair_policy`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: six importers.
  - `tools/llmtool/llmtool/task_review_part1.py`, module scope, importing
    names from `.repair_policy`.
  - `tools/llmtool/llmtool/task_submission_cli.py`, module scope, importing
    the module.
  - `tools/llmtool/llmtool/remote_test_part2.py`, function
    `_remote_test_timeouts`, function-local import of the module.
  - `tools/llmtool/tests/test_review_packet_policy_2281.py`, module scope.
  - `tools/llmtool/tests/test_remote_test_timeouts_2281.py`, module scope.
  - `tools/llmtool/tests/test_task_delegate_repair_cap.py`, module scope.
- Basis: read the module-scope imports of every file in the read set and the
  body of `_remote_test_timeouts` in `remote_test_part2.py`. No command was
  used.

#### I4. Importers of the module `llmtool.remote_test`

- Kind: importer of a named module.
- Target module: `llmtool.remote_test`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: two importers, both at module scope.
  - `tools/llmtool/llmtool/task_submission_cli.py`.
  - `tools/llmtool/tests/test_remote_test_timeouts_2281.py`.
- Basis: read the module-scope imports of both files and checked the other
  files in the read set. No command was used.

#### I5. Importers of the module `llmtool.task_store`

- Kind: importer of a named module.
- Target module: `llmtool.task_store`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: four importers, all at module scope.
  - `tools/llmtool/llmtool/remote_test_part1.py`.
  - `tools/llmtool/llmtool/task_submission_cli.py`.
  - `tools/llmtool/tests/test_developer_route_task_paths.py`.
  - `tools/llmtool/tests/test_task_delegate_repair_cap.py`.
- Basis: read the module-scope imports of every file in the read set. No
  command was used.

#### I6. Function-local importers of `llmtool.main_incident_store` in `remote_test_part3`

- Kind: function-local importer of a named module.
- Target module: `llmtool.main_incident_store`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: three functions in
  `tools/llmtool/llmtool/remote_test_part3.py` import it with
  `from . import main_incident_store as incident_store`:
  `_screen_incident_receipt`, `_incident_denied` and
  `run_incident_remote_test`.
- Basis: read the three named functions in `remote_test_part3.py`; manual
  check of that module found no other function-local import of it. No command
  was used.

#### I7. Function-local importer of `llmtool.main_incident_store` in the timeout test

- Kind: function-local importer of a named module.
- Target module: `llmtool.main_incident_store`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: one function in
  `tools/llmtool/tests/test_remote_test_timeouts_2281.py`,
  `_incident_admission`, imports `main_incident_store` with
  `from llmtool import main_incident_store as incident_store`.
- Basis: read the whole test module and checked every method and helper for
  imports of that module. No command was used.

#### I8. Function-local importers of `llmtool.high_debug` in the repair-cap test

- Kind: function-local importer of a named module.
- Target module: `llmtool.high_debug`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: four functions in
  `tools/llmtool/tests/test_task_delegate_repair_cap.py` import from it
  locally:
  - `_entry` imports `_d6_name`.
  - `test_missing_report_section_refuses` imports `REPORT_SECTIONS`.
  - `test_entry_and_event_from_run_high_debug_pass` imports the module as
    `high_debug` with `from llmtool import high_debug`.
  - `test_d6_derived_from_another_head_refuses` imports `_d6_name`.
- Basis: read the whole test module and checked every function for local
  imports from that module, including each named function above. No command
  was used.

#### I9. Function-local importers of other llmtool modules in `remote_test_part2`

- Kind: function-local importer of a named module.
- Target modules: `llmtool.repair_policy` and `llmtool.task_submission_cli`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: two functions in
  `tools/llmtool/llmtool/remote_test_part2.py`:
  - `_remote_test_timeouts` imports `repair_policy` with
    `from . import repair_policy`.
  - `run_remote_test` imports `task_submission_cli` with
    `from .task_submission_cli import result_head_admitted`.
- Basis: read both named functions in `remote_test_part2.py`; manual check of
  that module found no other function-local import of another llmtool module.
  No command was used.

#### I10. Function-local importer of `developer_routes` in `remote_test_part1`

- Kind: function-local importer of a named module.
- Target module: `llmtool.developer_routes`.
- Commit: `2bc3799b87bca3f79c4dea8649758b40b4dd4042`.
- Expected answer set: one function in
  `tools/llmtool/llmtool/remote_test_part1.py`, `_ssh_timeout`, imports the
  module with `from . import developer_routes`.
- Basis: read `_ssh_timeout` and the surrounding module in
  `remote_test_part1.py`; manual check found no other function-local import of
  that module in the read set. No command was used.

## Sample Tasks for section 5

The three commit facts per sample PR (merge commit, base commit and merged file
set) are the PM-verified inputs supplied with this Task. "Base commit" is the
parent of the merge commit. The merged file set is the set of files the merged
change touched, which is the file set a Developer needed. The stored Task read
list is not present in the repository files read for this note; that part is
marked for the PM to complete at freeze.

### PR #2695

- Merge commit: `51fa416a98f87d798900cf743c9034e555c66513`.
- Base commit: `d31f7f7d572b2d8ed01ef8dd692172c0ed674866`.
- Merged file set:
  - `tools/llmtool/llmtool/developer_routes/base.py`
  - `tools/llmtool/llmtool/task_submission_cli.py`
  - `tools/llmtool/tests/test_developer_route_task_paths.py`
- Stored Task read list: not available in the repository files read for this
  note; the PM completes this part at freeze.

### PR #2692

- Merge commit: `8b603c35e435ea157f40768041e6f271488cfb74`.
- Base commit: `98f0381268bbf708d804bc381739b92c6b8339bf`.
- Merged file set:
  - `tools/llmtool/llmtool/task_submission_cli.py`
  - `tools/llmtool/tests/test_task_delegate_repair_cap.py`
- Stored Task: none. The PR description stands in for the goal, as section 5
  allows. The read list is not available in the repository files read for this
  note; the PM completes this part at freeze.

### PR #2693

- Merge commit: `e0ea466e684a5c6b7a313b60d6f036db9ac8da38`.
- Base commit: `8b603c35e435ea157f40768041e6f271488cfb74`.
- Merged file set:
  - `scripts/llmtool_monitor.py`
  - `scripts/test_llmtool_monitor_busy_window_2281.py`
- Stored Task read list: not available in the repository files read for this
  note; the PM completes this part at freeze.

### PR #2690

- Merge commit: `9a43d103e8cf8414ea9e086d3b36b7b023a24ac6`.
- Base commit: `cd891aed07a2dedc79777706a2b4c2fea92a0478`.
- Merged file set:
  - `tools/llmtool/llmtool/task_review_part1.py`
  - `tools/llmtool/tests/test_review_packet_policy_2281.py`
- Stored Task read list: not available in the repository files read for this
  note; the PM completes this part at freeze.

### PR #2694

- Merge commit: `d31f7f7d572b2d8ed01ef8dd692172c0ed674866`.
- Base commit: `546da3808bb5fec3a61da921cc0ec02347545a43`.
- Merged file set:
  - `tools/llmtool/llmtool/remote_test_part1.py`
  - `tools/llmtool/llmtool/remote_test_part2.py`
  - `tools/llmtool/llmtool/remote_test_part3.py`
  - `tools/llmtool/tests/test_ec2_changed_tests_2491.py`
  - `tools/llmtool/tests/test_remote_test.py`
  - `tools/llmtool/tests/test_remote_test_incident.py`
  - `tools/llmtool/tests/test_remote_test_timeouts_2281.py`
- Stored Task read list: not available in the repository files read for this
  note; the PM completes this part at freeze.
