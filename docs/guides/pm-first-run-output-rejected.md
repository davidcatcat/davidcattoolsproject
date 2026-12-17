# PM guide: a first run whose output was rejected

## What you see

The developer state is `DEVELOPER_OUTPUT_REJECTED` with an error code. For example, `DEVELOPER_OUTPUT_IGNORED_FILES` when the run created or changed files that Git ignores in the worktree, such as bytecode cache folders.

The Developer's work may still sit in the worktree, not committed. A dispatch marker line is not a result: read the developer state after every dispatch.

## What does not work

For a first Task with no pull request:

- `task advance` answers `DEVELOPER_ATTENTION` and changes nothing.
- `task retry-start` refuses, because a rejected output is not a start failure.
- A direct reassignment refuses a worktree that is not clean, and refuses a Codex source.
- A second delegate on the same Task refuses the worktree that is not clean and then refuses as a duplicate dispatch.

No command adopts work that was left in the worktree and not committed.

## What to do

Do not clean or commit the worktree by hand. Ask the Advisor, then abandon the Task with `task abandon` and dispatch the same work as a new Task in a new worktree.

Abandoning first saves the changes of tracked files and the new files that are not ignored to a private patch file in the Task store, up to one megabyte, and then removes the worktree. If the save fails the worktree is kept, and then stop and ask the Advisor.

The saved patch is a record only; no command reads it back. No repair count is used.

## A repair Task is different

For a repair Task on a pull request head, `task advance` names the retry of the repair by itself. This page is only for a first run.
