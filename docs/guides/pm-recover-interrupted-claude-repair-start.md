# Recovering an interrupted Claude repair start

This page describes the state of main on 2026-12-16. If this page and the code differ, the code wins.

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

1. Abandon the stranded repair Task with `task abandon`, giving the reason. This comes first because a Task in that state still holds the D6, and a new dispatch into it is refused with `TASK_D6_ALREADY_BOUND` until the Task is abandoned.
2. Record and delegate a `PM_SPEC_CORRECTION` continuation that continues the original Task, never the repair Task, on the same route and in the same D6, with the same acceptance and a goal that states the failure the repair was for.
3. Advance the original Task, which answers `TASK_ADVANCE_CONTINUED` and names the new Task; then advance the new Task, which publishes to the same pull request and goes on to the remote test.

## What it costs

1. The stranded repair's claim stays counted, so one test repair of the allowed number is used without having run.

## What is still open

1. Issue #4378 asks for a direct recovery command and for an abandoned repair to be seen as ended by advance on the original Task.
2. Until then, advance on the original Task alone keeps answering that it waits.
