# PM: an OpenCode Developer run failed and did no work

## The situation

A first OpenCode Developer run of a Task ends with the Developer state
`DEVELOPER_OUTCOME_UNKNOWN` and the error code `OPENCODE_PROVIDER_FAILED`.
The record shows no session, no artifact, a confirmed cleanup, and the
Task's worktree is clean at its base, so no work was done. The plan option of
advance answers `DEVELOPER_ATTENTION`.

## What does not work

- Delegating the same Task again — refused as a duplicate dispatch.
- The command `task retry-start` — refuses an OpenCode record.
- Direct reassignment — does not apply, because the run was started and not
  stopped before its prompt.
- Abandoning the Task first — works, but removes the clean worktree, so a new
  one would be needed.

## What works

The PM records a new Task that continues the failed one with the same work
package, and delegates it to OpenCode on the same worktree. It is admitted as
a first dispatch.

It is not a repair and uses none of the allowed repairs: a Task that
continues another with the same package is an original run, and the failed
run is read as one that did no work.

## When the failed Task is abandoned

The failed Task is abandoned only after the new Task's run has finished,
because abandoning cleans the worktree unless another unfinished Task uses it.

## The retry rule

This error code counts as a failure of the route. Several such failures in a
row pause the route until it is resumed by its own command, while one run
that answers resets that count. So the PM retries once by this step; if it
fails the same way again, the PM stops and brings it to the Advisor before
another try.

## Known open defect

The record of such a failed run on a remote host does not say why the
provider failed; that is a known open defect, Issue #4410.
