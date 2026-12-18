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

## Settled for piece 3

- Commit identity: the protected runner never takes an identity from
  settings; the caller must give one, and which one publish uses is
  decided when publish is wired.
- Project mode: advance has no project branch on main; it will decide
  from three facts that must agree, the selected project, the project
  recorded on the Task and the project recorded on the worktree
  registration, and refuse when they disagree.
- Main pin: the recorded pin is bound to the selected project's
  repository but always to the branch named main, so publish in
  project mode is refused for a project whose target branch is another
  branch, until a later piece.
- GitHub command line tool: publish ends after the push is confirmed
  and before any call of that tool; opening a pull request stays
  piece 4.
- Remote-tracking refs: a push by the network leg leaves the
  worktree's refs untouched, so the Task-end cleanup keeps such a
  worktree unless a merge record matches, which is the safe direction.

## Order of the pieces

Each one is a pull request:

1. The settings rule and the local runner. This piece is merged, in
   pull request 4389. The rule judges the Git settings in effect in a
   project's worktree by a list of what is known harmless, and the
   protected runner covers a closed list of local Git commands. They
   are on main in a module of their own, and nothing calls them yet.
2. The network leg. This piece was merged, in pull request 4411: it
   reads one branch head, fetches one exact commit and pushes one
   exact commit to the registered address, given to Git explicitly over
   HTTPS from a private repository. It has no caller either. Two
   Advisor rulings bind it. The private repository gets its own exact
   check of its settings, because the check of piece 1 is made for a
   worktree. The helper that supplies llmtool's own sign-in must find
   the GitHub command line tool without widening the narrow search
   path that piece 1 gives Git and without taking anything from the
   project.
3a. A new module that lets the publish path's own Git calls run
    through the protected runner and the network leg. This piece is
    merged, in pull request 4431.
3b. Wiring advance and publish to it in project mode. This piece is
    merged, in pull request 4445. Project mode is decided from three
    facts that must agree, the selected project, the project recorded
    on the Task and the project recorded on the worktree registration;
    any other combination is refused before any Git command runs in
    the worktree. In project mode the worktree's status is read only
    after its settings are judged, the fetch of the repair chain check
    does not run, and the lookup of an already published pull request
    is left out. Publish refuses a project whose target branch is not
    main, a head that is behind, and a Task whose paths would trigger
    the guidance refresh; it makes the commit with a fixed llmtool
    identity, never one from settings, records the result, and then
    stops with a fixed code before any push. The product code holds no
    call that pushes to a project's repository. One exception to the
    rule of the protected runner is settled by the design note's table
    of steps: the result is recorded by the lifecycle script's project
    mode with that script's own protected Git. llmtool's own repository
    behaves as before.
4. The push and the GitHub command line tool in project mode. The
   Owner has allowed this piece to be built (the answer to decision
   sheet 2, relayed by the PM on the Issue 2793). It is cut in two
   parts. The push is merged, in pull request 4487: with the
   registered permission for pushing a branch, publish in project
   mode pushes the exact recorded commit to the Task's own branch at
   the registered address, never forced, checks the pushed head, and
   then stops with a fixed code before any GitHub command line call.
   Without that permission, or for a Task on the project's target
   branch, it refuses before any network call. The pull request part
   is merged, in pull request 4493: with the registered permission
   for writing pull requests, publish finds or opens the pull request
   of the Task's branch in the project's repository, with the
   project's target branch as its base, and records it; every
   GitHub call names the project's repository and runs in a private
   empty directory, and it is made from the publish module, the
   only module that may use the network leg. Without that permission
   it refuses before any GitHub call. Nothing else is written to the
   project's repository: no merge, no label, no close and no
   comment; an older open pull request of the same branch at another
   head is left as it is and refused. After the recorded pull
   request, every later step of advance for a project Task stops
   with a fixed code. Its limits: only a registered project, only
   the Task's own branch and never the default branch, no force, no
   merge, and the project's declared permissions are checked first.
5. The guidance refusal in project mode is done inside piece 3b for
   the publish step.

Both parts of piece 4 are merged. On main, publish in project mode
ends at the recorded pull request, and publish has run once on a real
project: the test repository the Owner named for acceptance, where a
Task's pull request 1 was opened at its published head after the
declared check passed. With the formal review setting off, advance in
project mode now merges the recorded pull request at its published head,
and it has done so for the first two Tasks of the test repository.

## The authorization boundary

Building and testing every piece, piece 4 included, is allowed.
Building piece 4 runs nothing against a real repository: its tests use
throwaway repositories. The Owner's word naming the test repository for
the first real use of publish was given (relayed on issue 2793), and
that first use has happened. The Owner allowed registering and merging
in that test repository only (relayed on issue 2793); merging or
registering in any other repository, and any credential or account,
still need the Owner's word. The work recorded on issue 4478 is merged,
in pull request 4520 (main 711d64a6), so Tasks of a registered project
may be dispatched. The Owner decided that project work runs on the
Owner's Mac only, relayed on issue 4478, so the remote Claude route
keeps refusing a project Task. The design note
[project-remote-claude-developer-4478.md](project-remote-claude-developer-4478.md)
in this folder, merged in pull request 4539, records what lifting that
refusal would take and is not being built.
