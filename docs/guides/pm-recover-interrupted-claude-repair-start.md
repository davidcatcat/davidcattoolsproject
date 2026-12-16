# Recovering an interrupted Claude repair start

This page describes main after PR 4390. If this page and the code differ, the code wins.

## When this guide applies

1. There is a repair Task on the Claude route.
2. Its start command was stopped from outside (for example, the shell that ran it was ended by the operating system) after llmtool had written the Developer state `DEVELOPER_DISPATCHING`.
3. No process for the repair Task is running.
4. The record for the repair Task has no execution.
5. Advancing the original Task answers `WAITING_REPAIR` every time.

## Why the direct commands do not help

1. `task retry-start` refuses with `START_RETRY_NOT_START_FAILURE`, because it admits only a failed start.
2. A new delegate of the same Task refuses, because the outcome is ambiguous and a replay is not allowed.
3. `task repair` with the recover-claim option refuses with `REPAIR_RECOVERY_EVIDENCE_INVALID`, because the process status of such a record reads unknown.
4. Direct reassignment refuses with `DIRECT_REASSIGN_LAUNCH_UNVERIFIED`.

## What to check first (read only)

All of these must hold before anything else:

1. The run was placed on the local machine, not on a remote host.
2. The D6 worktree has no uncommitted change, and its commit is the assignment's source commit.
3. No process for the Task is running.
4. The record shows no execution.

If the run was placed on a remote host, or the tree is not clean, this guide does not apply and the PM asks the Advisor.

## The recovery, in this order

The new path follows from the code of PR 4390: an abandoned repair Task with no outcome of its own is read as a repair that ended without a result, and advance on the original Task takes its ordinary retry step, which opens the next attempt as a new claim and marks the old claim failed. At the time of writing, it has not yet been used on a real stranded repair.

1. Abandon the stranded repair Task with `task abandon`, giving the reason. This comes first because a Task in that state still holds the D6, and a new dispatch into it is refused with `TASK_D6_ALREADY_BOUND` until the Task is abandoned.
2. Advance the original Task, which is expected to answer with the retry step and to start the next attempt of the repair.
3. If the advance refuses the retry or still answers that it waits, the PM stops and asks the Advisor. The earlier way, a continuation of the original Task recorded as a `PM_SPEC_CORRECTION` on the same route and in the same worktree, remains the fallback.

## What it costs

1. The stranded claim still counts as one test repair of the allowed number on main at the time of writing, used without having run.
2. Issue #4377 asks that a repair that provably did no work is not counted.

## What is still open

1. Issue #4378 asks for a direct recovery command.
