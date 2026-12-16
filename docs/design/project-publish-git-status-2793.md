# Project publish over git: status note (2793)

This page records the status of the work planned in the design note
[project-publish-git-2793.md](project-publish-git-2793.md) in this folder.

## Why the work was restarted

The first attempt (pull request 4368, not merged, kept open and parked)
refused dangerous Git settings by a list of names. The security review
failed it three times, each time for one more way a project worktree's
settings could start a program. On 2026-12-16 the Advisor ruled that the
approach changes and that a design comes first.

## The accepted plan

The Advisor accepted the design note as the plan:

- Only settings known harmless are accepted, and everything else refuses.
- The registered address is given to Git explicitly over HTTPS only.
- One protected runner.
- Every command of the publish and guidance refresh paths is listed with
  its treatment.
- Tests with marker programs.

## The Advisor's rulings on the note's open questions

- The accepted list is exactly the note's table, with no additions for
  now, so a project that uses Git LFS is refused, and additions are
  decided later one at a time.
- A project registered with the SSH form only is reached through the
  HTTPS form of the same repository.
- Guidance refresh in project mode is refused.
- llmtool's own repository keeps its present behaviour, and a move to the
  same runner is a separate later decision.
- The lifecycle script is not touched now, so the note's piece that would
  make all readers share one check is deferred, and the two older lists
  stay until the change-over, a known duplication.
- A writer acting between the settings read and the command is accepted
  as a stated limit that rests on one writer per worktree.

## One difference from the note

The runner lives in a new module of its own, listed as a sensitive path,
because the completion module and its parts have no room under their
pinned sizes.

## Not settled yet

Each point is to be decided from a read of the code before the piece that
needs it:

- Which identity a commit in a project repository carries.
- How advance learns that a Task is in project mode.
- How the recorded main pin is bound for a project Task.
- Whether the GitHub command line tool can open a pull request from
  outside any repository.
- What the missing remote-tracking refs mean for the Task-end cleanup.

## Order of the pieces

Each one is a pull request:

1. The settings rule and the local runner. This piece is in flight and
   not merged.
2. The network leg.
3. Publish in project mode.
4. The GitHub command line tool in project mode.
5. The guidance refusal in project mode.

## The authorization boundary

Building and testing these pieces needs no new authorization. Writing to
a project's repository has no authorization, as the design note's first
lines recall. Running publish for a real project waits for the Owner's
decision.
