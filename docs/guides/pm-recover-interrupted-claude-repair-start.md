# Recovering an interrupted Claude repair start

This page describes main after PRs 4473 and 4490 (issue #4378), extending PR 4390. If this page and the code differ, the code wins.

## Telling the three cases apart

When a Claude Developer start command was stopped from outside (for example, the shell that ran it was ended by the operating system) after llmtool wrote `DEVELOPER_DISPATCHING` with no `execution`, check `dispatch_boundary` in the Task's `developer` record:

1. **`dispatch_boundary` is `PREPARED`:** The command stopped before the launch step. Use `task retry-start` (works for a first Task or a repair Task).
2. **`dispatch_boundary` is `STARTING`:** The command reached the launch step, so a launch may have been made. Never replay it; for a repair Task, use the abandon way below.
3. **No `dispatch_boundary`:** The record was written before PR 4473, so it cannot prove no launch was made. For a repair Task, use the abandon way below.

## Direct recovery when the boundary is at prepared

Since PR 4490, `task retry-start` recovers a Claude record in `DEVELOPER_DISPATCHING` when `dispatch_boundary` is `PREPARED`, `execution` is empty, and the D6 worktree is unchanged (no uncommitted change and still at the assignment's source commit).

1. Run `task retry-start` on the Task. It replaces the dispatching record with a new pending assignment and starts it.
2. This works for both a first Task and a repair Task.

### What it costs

1. It counts as one ordinary start retry toward the Task's limit of start retries.
2. It creates no new repair claim and does not spend a repair.

## Why the direct commands do not help for starting or no boundary

1. `task retry-start` recovers a record at `PREPARED`, but refuses with `START_RETRY_NOT_START_FAILURE` when `dispatch_boundary` is `STARTING` or missing.
2. A new delegate of the same Task refuses, because the outcome is ambiguous and a replay is not allowed.
3. `task repair` with the recover-claim option refuses with `REPAIR_RECOVERY_EVIDENCE_INVALID`, because the process status of such a record reads unknown.
4. Direct reassignment refuses with `DIRECT_REASSIGN_LAUNCH_UNVERIFIED`.

## Abandon recovery (boundary at starting or no boundary)

This path applies when there is a repair Task on the Claude route, `dispatch_boundary` is `STARTING` or missing, no process for the repair Task is running, the record has no execution, and advancing the original Task answers `WAITING_REPAIR` every time.

### What to check first (read only)

All of these must hold before anything else:

1. The run was placed on the local machine, not on a remote host.
2. The D6 worktree has no uncommitted change, and its commit is the assignment's source commit.
3. No process for the Task is running.
4. The record shows no execution.

If the run was placed on a remote host, or the tree is not clean, this guide does not apply and the PM asks the Advisor.

### The recovery, in this order

The path follows from the code of PR 4390: an abandoned repair Task with no outcome of its own is read as a repair that ended without a result, and advance on the original Task takes its ordinary retry step, which opens the next attempt as a new claim and marks the old claim failed. At the time of writing, it has not yet been used on a real stranded repair.

1. Abandon the stranded repair Task with `task abandon`, giving the reason. This comes first because a Task in that state still holds the D6, and a new dispatch into it is refused with `TASK_D6_ALREADY_BOUND` until the Task is abandoned.
2. Advance the original Task, which is expected to answer with the retry step and to start the next attempt of the repair.
3. If the advance refuses the retry or still answers that it waits, the PM stops and asks the Advisor. The earlier way, a continuation of the original Task recorded as a `PM_SPEC_CORRECTION` on the same route and in the same worktree, remains the fallback.

### What it costs

1. The stranded claim still counts as one test repair of the allowed number on main at the time of writing, used without having run.
2. Issue #4377 asks that a repair that provably did no work is not counted.

## What is still open

1. A record whose boundary is at `STARTING` (where a launch may have been made) or that has no `dispatch_boundary` (written before PR 4473) has no direct recovery and still uses the abandon way above.
