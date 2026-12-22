# Running two projects at once (A13.3)

Plain-English guide for the PM to run and record two registered projects at the
same time, following [Working on two projects at once](pm-two-projects-at-once.md).

## What is needed

- **First project:** the named test repository from the runs of 2026-12-18
  (`llmtool-dryrun-game`).
- **Second project:** a new small private repository made only for this run,
  with a few files, one `main` branch, one local check, and no GitHub workflow.
- **Owner confirmation first:** before anything is created, the PM confirms
  the second repository's name, its place, and the rights to push and merge
  with the Owner.
- **GitHub account:** both projects use the same GitHub account.
- **Keys and folders:** each project is registered with its own key and its own
  folder, and the folders do not lie inside each other.

To register a project (`project_cli.py`):

```sh
llmtool project register <key> --plan --config <file>
llmtool project register <key> --apply --config <file> --plan-digest <hex>
```

## Before the run

- Both projects appear in the list of projects:

  ```sh
  llmtool project list
  ```

- The account check of A13.3 piece 5 is merged.
- Each repository has one open Issue with the same number.

## The run

Run each project in its own process with its own `LLMTOOL_PROJECT` environment
variable set to that project's key (from
[Working on two projects at once](pm-two-projects-at-once.md)):

```sh
LLMTOOL_PROJECT=<project-key> ...
```

Exact `task` subcommand arguments and flags are `UNKNOWN` here (they are not
defined in `pm-two-projects-at-once.md`, `project_cli.py`, or `cli.py`, though
`cli.py` lists `claim`, `delegate`, `show`, `status`, and `advance` in
`TASK_ACTIONS`).

1. **Start the first Task:** in a process with `LLMTOOL_PROJECT` set to the
   first project's key, start a Task for the open Issue (`UNKNOWN` exact
   command/flags).
2. **Start the second Task while the first is open:** in a second process with
   `LLMTOOL_PROJECT` set to the second project's key, start a Task with the
   same Issue number, the same branch name, and a different worktree name
   (`UNKNOWN` exact command/flags).
3. **Check the cross-project refusal while both are open:** run a command that
   only shows a plan on the first Task while `LLMTOOL_PROJECT` is set to the
   second project's key (`UNKNOWN` exact command/flags). Confirm that it
   refuses with `PROJECT_CONTEXT_MISMATCH` and leaves the record unchanged.
4. **Take each Task to its merge:** complete and merge each Task in its own
   process with its own `LLMTOOL_PROJECT` (`UNKNOWN` exact command/flags).

## What to record

Record all of the following for the run:

- `main` commit at the start of the run
- The two Task numbers
- Pull requests for both projects
- Merge commits for both projects
- Start and end times
- The `PROJECT_CONTEXT_MISMATCH` refusal
- Every step done by hand

Write down **no GitHub account name** and **no private path**.

## When it counts

The run counts as complete when all of the following hold:

- Both pull requests are merged.
- The second Task was started before the first Task was merged.
- Nothing of one project appears in the other.

The refusal of a wrong GitHub account is shown by tests, not in this run.
