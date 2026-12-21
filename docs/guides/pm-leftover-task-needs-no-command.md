# A leftover Task that looks unfinished needs no command

For the PM. When tidying up old Tasks, a record can look unfinished because of its
stored completion value while the record itself is already ended.

## How the scan reads a Task

The scan behind the idle note and the inbox reminder reads a Task as finished when
its record holds an abandonment, a recorded merge of its own pull request, or a
valid mark that it was merged into another Task. That reading, not the stored
completion value, decides whether the Task is open.

## The cases

- A Task whose own pull request merged keeps the stored completion value it had
  before the merge; that value may still read `PM_EVIDENCE_READY`. This is not an
  open Task: its record holds the merge, the scan reads it as finished, and no
  command is needed. It must not be abandoned.
- When a Task merges, the earlier Tasks it continues and its review repair Tasks
  get the merged-into mark by themselves. Their stored completion value may still
  read `WAITING_EXECUTOR`; with the mark they are finished and need no command.
- A separate earlier attempt at the same work on the same worktree, one that the
  merged Task does not continue, is not reached by that marking and stays
  unfinished for good. Once the PM has checked that the work merged through the
  other Task, it ends this one with the llmtool command `task abandon`. One such
  Task was the only unfinished Task left on a worktree and was the reason the
  scan still searched that worktree.
- A Task that an earlier PM session owned and that already holds an abandonment
  answers a new abandon with the code `TASK_PM_SESSION_DENIED`. Nothing is
  stuck: it is already ended.
- The abandon command may keep a worktree directory as evidence and say so in its
  answer. When every Task on that worktree is ended, the scan no longer searches
  it, and the kept directory needs no step from the PM.

## Telling the cases apart

Before any command, read the Task's own record for an abandonment, a merge or the
merged-into mark, and do not judge by the stored completion value alone: a value
that reads open does not make a Task open when its record holds one of those
three.

If that one unfinished Task is why the scan still searches an old worktree, see the page [An idle note or an inbox reminder takes minutes: old worktrees slow the scan](pm-slow-idle-note-old-worktrees.md).

See the [PM guides index](pm-guides-index.md).
