# An idle note or an inbox reminder takes minutes: old worktrees slow the scan

For the PM. Why the PM-needed scan can take minutes, and which Tasks the PM ends to
make it fast again.

## The situation

The idle note or the inbox reminder takes minutes instead of moments. Both commands
scan the Task store for the Tasks that need the PM, and for every unfinished Task
they work out its next step. That scan is the slow part.

## What makes the scan slow

For an unfinished Task whose worktree still exists and holds a result head, working
out its next step includes a search for the test modules that pin what the change
touched. That search reads the test sources of the repository, and it took 5 to
12 s each time.

The age of a Task does not add cost by itself:

- A Task with no worktree left costs almost nothing in the scan, however old it is.
  126 such Tasks from October were in the store during both measurements.
- A Task that is abandoned, merged, or marked as merged into another Task is
  finished for the scan and costs nothing.

The cost is on the unfinished Tasks whose worktree still exists and holds a result
head, and the scan pays it once for every one of them.

## The measurements

The Advisor measured both commands on the Owner's Mac on 2026-12-21, with about
8,400 records in the store:

- The first scan took 146 to 165 s, and 111 s of that was 13 such searches, nearly
  all of them for old worktrees from one to three weeks before, whose pull requests
  were closed as replaced while their Tasks were never ended.
- After the PM ended those Tasks, the scan took 45 s, of which 21 s was three
  searches, two of them for work in flight.

## What the PM does

List its own unfinished Tasks whose worktree still exists and whose pull request is
closed or was never opened. For each one:

- Check on its Issue or in the closing note of its pull request that the same work
  merged through another Task or pull request.
- End the Task with the llmtool command `task abandon`, which first saves any edits
  of the worktree to the task-end folder and then removes the worktree.

A Task whose work is still wanted and not merged is not ended; it is taken to the
Advisor.

A refusal with the code `TASK_PM_SESSION_DENIED` on a Task of an earlier PM session
that is already ended needs no further step.

## What the PM does not do

- It does not abandon a Task that is itself merged: its record holds the merge, and
  nothing is needed.
- It does not abandon a Task while an Owner answer about its worktree is pending.

See the [PM guides index](pm-guides-index.md).
