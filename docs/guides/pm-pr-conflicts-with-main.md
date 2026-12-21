# A pull request conflicts with main and the advance stops with MERGE_PR_CONFLICT

## When this applies

A Task's pull request conflicts with main in a file other than the
guidance digest file. GitHub shows the pull request as conflicting. The
advance in llmtool stops with the code `MERGE_PR_CONFLICT`. Its fixed
message says that a repair or a continuation on the same worktree
cannot resolve this conflict. It says the step is a reapply from
current main in a new worktree. It says to close the pull request as
superseded once the new pull request exists.

This page does not cover the other case. When the stop names an
advance command with the pull request number, the conflict is only in
the guidance digest file, and that command resolves it, as the
[PM quick reference](../../tools/llmtool/PM_QUICK_REFERENCE.md) says.

## What it means

The Developer has no Git. It works in the Task's worktree, which stays
on the old base. It has no copy of main's version of the conflicting
file. It cannot bring the branch onto main. A continuation sent
anyway ends at once with no file changed.

## What to do

Ask the Advisor for a reapply package cut on current main. It holds the
whole work, because nothing of the first attempt is in the new worktree,
plus any correction that a review of the first attempt asked for.
Dispatch it as a new Task from current main in a new worktree. Say in
the route reason which pull request it supersedes. When the new pull
request exists, close the old one as superseded. Then end the old Tasks
and the old worktree with the normal commands. A passed test or review
of the old head is of no use for the new one.

## What not to do

Do not send a repair or a spec correction to the old Task for the
conflict. Do not edit the branch or the worktree by hand. Do not use
the update of a branch from main, which works only without a conflict.

## The recorded case

On 2026-12-21, pull request 4756 conflicted with main after pull
request 4755 merged, in one test file that both changed. A continuation
on the same worktree was sent first. The Developer answered within a
minute that it could not do it and changed nothing. The work was then
dispatched again from main as a new Task and merged as pull request
4758 with no repair.

See the [PM guides index](pm-guides-index.md).
