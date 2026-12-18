# Status: programs started in a project worktree (issues 2793 and 4478)

This page records the state of the work planned in the design note
[project-worktree-git-start-result-2793.md](project-worktree-git-start-result-2793.md) in this folder.

## The finding

For a Task of a registered project, on the steps between Developer start
and task complete, llmtool starts Git and can start Python with the
project's worktree as the root, outside the protected runner that the
publish step uses. A project's worktree settings are written by whoever
writes in the worktree, so such a start can run a program the project
names. This was found by reading the code; no real project Task has run.

## The design

The design note is the page
[project-worktree-git-start-result-2793.md](project-worktree-git-start-result-2793.md)
in this folder, merged in pull request 4479. It lists every such place
and gives each one a treatment, and cuts the work into six pieces.

## The pieces

1. **Skip and refuse.** Merged, in pull request 4483. For a project Task the dispatch advice
   starts no Git, the main pin step does not fetch, and the test step
   refuses with a fixed code before any process starts, because a result
   with no test entry would read as having no failure. When the worktree
   registration cannot be read, these steps stop before their first Git
   call or program start, and never treat the Task as one of llmtool's
   own.
2. Refuses a project Task at Developer start unless the selected project
   is the Task's project. Merged, in pull request 4507.
3. Moves the reads that a result needs onto the protected runner.
   Merged, in pull request 4520: in project mode every step that takes
   a Developer result checks the worktree's settings before its first
   Git read and after the Developer process ends, and a refusal stops
   every further Git in that worktree; the Codex route checks after
   its run, and the remote Claude route refuses a project Task before
   any Git until it gets the same check.
4. Hardens the macOS probe. Its first part is merged, in pull request
   4485: every Python probe of the macOS write boundary now starts
   isolated, so a file in the worktree root is never loaded by a probe.
   This applies to every run, of llmtool's own repository too, because
   the boundary does not know what kind of Task it serves. Its second
   part, taking the common directory from the registration in project
   mode, is merged, in two parts: pull request 4500 lets the
   boundary take the common directory without starting Git, and
   pull request 4510 makes the AGY, Claude and home LLM runs of a
   project Task give it the registered one.
5. Makes the fetch that piece 1 skips go through the network leg. Deferred:
   publish does not need that fetch, and taking a result needs the commit only
   when the project head holds merge commits; such a result stops with a fixed
   code, and the piece is cut when one is met.
6. The project's own checks, which follow the page
   [a13-project-tests-wiring-plan-2793.md](a13-project-tests-wiring-plan-2793.md)
   in this folder. Its code pieces (a private export of the commit,
   the run of one check, and the store of results) are merged, in
   pull requests 4517, 4518, 4519 and 4529, and publish runs the
   declared local checks before the push.

Pieces 1 to 4 and 6 are merged; piece 5 is deferred, and piece 6
runs the project's own checks on the Owner's Mac with network
allowed, as the Owner decided (relayed on issue 2793).

## Until then

The pieces 1 to 4 are merged, so a Task of a registered project may
be dispatched, starting with the test repository the Owner named; the
remote Claude route is the one exception. llmtool's own repository
behaves as before in every piece, with one exception: the isolated
probes of piece 4 apply to every run.
