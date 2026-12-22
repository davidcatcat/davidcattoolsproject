# A work package recorded as two Tasks for one worktree

For the PM. On 2026-12-22 four work packages were each recorded as two Tasks for
the same worktree. This page says which Task to keep, how to end the other one,
and when to stop and ask the Advisor.

## What you see

Two Tasks for the same work package:

- Both name the same request and the same assignment.
- They were made less than a minute apart.
- Their dispatch named the same worktree.
- Often neither has a Developer yet.

## How it came about

Two waiting dispatch jobs held the same packages and were released at the same
moment. The check that a worktree name is unused is made before a dispatch starts,
and it does not stop two jobs that pass it together.

## What to do

### Neither Task has a Developer

Keep the second Task, the one made later: dispatch it, and end the first one with
the llmtool command `task abandon`. The later record is the one to carry the work
forward; the earlier one is the spare.

The cleanup of `task abandon` looks only at worktrees that are named in the record
of the ended Task. A Task without a Developer names none, so the shared worktree
stays. If the answer of `task abandon` lists a worktree in that case, stop and ask
the Advisor.

### One Task already has a Developer

Do not dispatch the other Task on the same worktree before the Advisor has
answered.

A blocked start is not proof that the provider ran. The dispatch boundary in the
record says `PREPARED` when the provider was not started and `STARTING` when the
start was begun, so read it to see what the start actually did.

Ending a Task that names the worktree may delete the worktree, so look first
whether it holds changes or commits.

In the real case five spare Tasks were ended, one clean worktree was deleted with
its Task, three packages went on with their second Task, the fourth was dispatched
anew in a new worktree, and no work was lost.

## How it is avoided

Before a second job is set up for a package, look whether a waiting job already
holds it. The dispatch helper takes one lock for each worktree name before it
writes the specification.

See the [PM guides index](pm-guides-index.md).
