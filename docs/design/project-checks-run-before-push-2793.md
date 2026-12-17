# Run a project's local checks before push (#2793)

Design for `5c225717764777b8e0646bfe66e09d5f9cd35b79`. Only a complete set
of passing local results for the recorded commit and registered trust lets
project publish continue. This adds no push permission. The changes below
are proposed. File names refer to the llmtool package and its tests.

## 1. Export the recorded commit without starting Git in the project

Give each check a fresh copy. Take the registered common directory from
the bound project target and the full recorded commit from publish.
Never discover either by starting Git for the check in a checkout.

1. In `project_git_network.py`, reuse `_check_commit`, `_project_objects`
   and `_private_repository`. Validate the paths and use a trusted temporary
   parent outside all checkouts and Git directories for both the bare
   repository and the copy. Refuse uncertain placement. The bare repository
   has its own HEAD, refs and config. Borrow only the validated objects
   directory via `GIT_ALTERNATE_OBJECT_DIRECTORIES`, as in `push_commit`.
   Refuse paths that could add another entry to that list.
2. Make every export Git call with both cwd and `GIT_DIR` set to that
   private repository. Use `project_git_runner.py`'s `_base_env` with a
   private home and temporary directory, and `_execute` with its fixed Git
   program, switches, time and output limits. Keep replacements and lazy
   fetching off. Run the scoped config listing from `_prepared` and require
   `check_private_settings` with only `COMMAND_SETTINGS`. Never call
   `_prepared` itself. It checks the worktree and calls `_signed_in`.
3. Allow only that listing and three fixed reads built internally.
   Require `cat-file -t <id>` to return commit, read
   `ls-tree -r -z --full-tree <id>` and capture
   `archive --format=tar <id>` to a bounded private file. Use the same
   literal full id throughout. Refuse any error or limit breach.
   Keep `project_git_runner.py`'s `LOCAL_SUBCOMMANDS` unchanged. It lacks
   archive and `run_project_git` checks the worktree before execution.
4. In `selfdev_local_check.py`, separate parsing from `_tree_entries` and
   reuse `_unpack_archive` and `_verify_export`. Reject gitlinks for project
   checks instead of silently omitting them. Require matching paths,
   file types, executable bits and blob hashes, even if archive attributes
   omitted or changed files. Close the bare repository and remove the tar
   before starting the command. Refuse on cleanup failure.

Extract the locked private-directory and command execution parts of
`selfdev_local_check.py`'s `_run`. Supply the verified export through a
callback. Keep the existing self-development entry intact. Calling
`run_selfdev_local_check` directly would reach `_checked_repository`,
`_check_commit`, `_check_clean`, `_worktree_roots` and `_write_archive`
against the supplied repository. None belongs on the project check path.

## 2. Keep the existing caller boundary

Put the fixed export operation beside `push_commit` in
`project_git_network.py`. Expose it through a target-bound adapter beside
`project_publish_runner` in `project_publish.py`. A new
`project_check_step.py` receives that adapter and supplies explicit `run`
and `save` callbacks to `project_local_checks_run.py`'s
`run_project_local_checks`. Bind the project runner explicitly so the
default worktree runner cannot be selected by omission.

`test_project_git_network_2793.py`'s
`test_sensitive_path_and_no_caller_but_project_publish` scans package
Python text, including comments. Only `project_publish.py` may name the
network module outside that module itself. Leave the test unchanged.

## 3. Gate publish and retain the decision

In `task_advance.py`, carry `source.sha256` on `ProjectMode` from
`_load_project`, which already compares it with the selected trust digest.
Use only `_declared_checks` from those same bytes. Keep `_advance_step`'s
project restriction on steps other than publish, including remote tests.

In `_publish_task`, call the gate only in project mode, after the
`_record_d6_result` block and the `push_denial` stop, immediately before
`if remote_head != local_head`. This covers a resumed publish and an
already matching remote before PR creation. Require the D6 recorded head
to equal `local_head`. Today the recording call may return `None`. In that
case require confirmation from the project record or stop with
`PUBLISH_RESULT_RECORD_FAILED`. Never infer recording from a clean tree.

Keep the existing movement check. Bind the expected tested id to the
project push adapter as well. In `project_publish.py`,
`project_publish_runner`'s inner `remote` resolves HEAD again. Require
equality there or stop with `PUBLISH_HEAD_MOVED`, then pass the tested id
to `project_git_network.py`'s `push_commit`. Keep remote verification and
the PR permission check. Revalidate the registered digest before release
to push or PR and refuse a change.

Use a private durable record per project, Task, full commit and trust
SHA-256. Claim it atomically before execution. Save each local name in
declaration order with its outcome or fixed refusal, then the overall
decision. Keep commands, output, paths and exception text out. The current
`run_project_local_checks` calls `save(project, head, name, outcome)`
and returns refusals separately. Bind the extra keys in the callback and
record refusals in the step. Never reuse a result by name and head alone.

On re-entry return the stored decision. Require exactly one pass per
expected local name. A partial or interrupted attempt blocks a rerun.
Refuse corrupt or inaccessible evidence. A new commit or trust digest
requires fresh evidence. Open questions are the durable store's atomic
write interface and how to confirm a missing recording reply without
Git. Neither implementation is visible in the files examined.

## 4. Stop codes and retry policy

Use `task_advance.py`'s `_PublishRefusal` and `_publish_refusal_result`.
Return the head and affected check name when known. Proposed mapping
for stops before push and PR creation follows.

| Condition | Code |
| --- | --- |
| Completed check reports failure | `PROJECT_CHECK_FAILED` (new) |
| Timed out or interrupted before completion | `PROJECT_CHECK_NOT_FINISHED` (new) |
| Invalid declaration, remote mode, unsafe export, runner or storage refusal | `PROJECT_DECLARED_CHECKS_REFUSED` (existing, extended) |
| Empty declaration | `NOT_TESTED` (existing) |

`project_checks.py`'s `validate_project_checks` distinguishes an empty list
from invalid input. `task_advance.py`'s `_declared_checks` rejects any remote
entry. Skip GitHub entries locally as `project_local_checks_run.py`'s
`run_project_local_checks` does. GitHub-only policy is open. Until settled,
refuse it with `PROJECT_DECLARED_CHECKS_REFUSED` to avoid an empty pass.

Call the loop with one local entry at a time so even a saved failure or
timeout stops immediately. Check the returned commit before saving.
Follow `selfdev_local_check.py`'s `SelfdevLocalCheckResult.passed`.
Only `STATUS_EXITED` with exit code zero passes. A completed nonzero
exit fails. The exact timeout representation is open. Refuse unknown
outcomes. The loop saves both completed and
timed-out results without interpreting them. No automatic retry, repair
dispatch or fallback to llmtool's test step follows any stop.

## 5. Allow network access without credentials

The [Owner decision](project-checks-status-2793.md) allows the Mac and
network access. Run the trusted argument list directly in the verified
copy with the bounds from `project_local_checks_run.py`'s
`run_project_local_checks`. Give `selfdev_local_check.py`'s
`_check_environment` an empty mapping so only fixed PATH, private HOME
and private TMPDIR reach the child. Pass no Git environment, credential
helper, agent sockets, inherited handles or llmtool sign-in.
Keep `project_git_network.py`'s `_signed_in` and `network_switches`
exclusive to authenticated Git operations.

An empty environment cannot prevent same-user code reading files or
using system credential services. Require isolation of the command and
its descendants from credentials, real home, worktrees and llmtool state
while allowing network access. Refuse if unavailable. The host mechanism
and its coverage are open. The inspected functions do not establish it.

## 6. Implementation pieces and tests

1. **Private export.** Add the operation and adapter in
   `project_git_network.py` and `project_publish.py` beside `push_commit`
   and `project_publish_runner`. In new `test_project_export_2793.py`,
   trace every Git cwd, setting, environment and argument. Export an older
   commit despite different worktree contents. Check hostile project
   settings cannot start a marker, unexpected private settings refuse,
   and no sign-in occurs. Run `test_project_git_network_2793.py` unchanged.
2. **Isolated execution.** Split `_run` in `selfdev_local_check.py` and
   add the project runner in `project_check_step.py`. In new
   `test_project_check_run_2793.py`, check altered archives refuse, copies
   are fresh, cleanup runs, environment names are exact and own mode is
   unchanged. Verify allowed networking with a test listener and denied
   access to test-owned private files, including from a child process.
3. **Decisions and storage.** Wrap `run_project_local_checks` from
   `project_local_checks_run.py` in `project_check_step.py` with a new
   `project_check_store.py`. In new `test_project_check_step_2793.py`,
   inject outcomes for every stop, including timeout, and test order,
   mixed modes, save failure, interrupted records, reuse and invalidation
   on either key change. Use no elapsed-time assertions.
4. **Publish.** Wire `_load_project` and `_publish_task` in
   `task_advance.py` and bind the push in `project_publish.py`. In new
   `test_project_checks_publish_2793.py`, trace record, checks, push and
   PR in order. Cover resumed publish, moved head, changed trust, every
   stop with no push or PR, no automatic retry, permission denials and
   unchanged planning and own mode.
