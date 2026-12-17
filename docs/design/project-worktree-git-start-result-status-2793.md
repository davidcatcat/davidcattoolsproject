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

1. **Skip and refuse.** In work. For a project Task the dispatch advice
   starts no Git, the main pin step does not fetch, and the test step
   refuses with a fixed code before any process starts, because a result
   with no test entry would read as having no failure.
2. Refuses a project Task at Developer start unless the selected project
   is the Task's project.
3. Moves the reads that a result needs onto the protected runner.
4. Hardens the macOS probe. Its first part is merged, in pull request
   4485: every Python probe of the macOS write boundary now starts
   isolated, so a file in the worktree root is never loaded by a probe.
   This applies to every run, of llmtool's own repository too, because
   the boundary does not know what kind of Task it serves. Its second
   part, taking the common directory from the registration in project
   mode, is not started.
5. Makes the fetch that piece 1 skips go through the network leg.
6. The project's own checks, which follow the page
   [a13-project-tests-wiring-plan-2793.md](a13-project-tests-wiring-plan-2793.md)
   in this folder.

Pieces 2, 3, 5 and 6 are not started.

## Until then

No Task of a registered project is dispatched until the pieces 1 to 4
are merged; this is a working caution of the PM and the Advisor, not a
stop built into the code. llmtool's own repository behaves as before
in every piece, with one exception: the isolated probes of piece 4
apply to every run.
