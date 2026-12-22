# Working on two projects at once

llmtool keeps one shared Task store, and the selected project decides which
project a command works on. Two projects can be worked on at once, each in its
own process.

## Before you start

- A process selects a project with the environment variable
  `LLMTOOL_PROJECT`, set to the project's key.
- Without the variable, a command works on llmtool's own repository.
- `llmtool project list` shows the registered projects. It writes nothing.
- A project Task runs on the Owner's Mac only; a remote host refuses it.

To work on two projects at once, run two processes and give each its own
selection: each process sets `LLMTOOL_PROJECT` to the key of the project it
works on.

## Each command

Every command on a Task needs the selection of that Task's project. Run it in
the process whose `LLMTOOL_PROJECT` is that project's key.

The PM's inbox shows only the selected project's Tasks, so it is read once for
each project. The other project's events are not announced in it.

Equal Issue numbers and equal branch names in two projects do not collide. A
worktree name must differ from the worktree name of every live Task of any
project.

Quota and pause records hold for all projects, because the Workers, and their
accounts, are shared.

## What a refusal means

When the selection is wrong or missing, the command refuses with
`PROJECT_CONTEXT_MISMATCH` and nothing is changed. The remedy is to run the
command again with the right key. Never edit a record to fix this.

## What is not shown yet

Two real projects worked at once are not shown yet. So far, one project has
run to a merge.
