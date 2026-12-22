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

Starting a Task takes four steps, the same for both projects. The real runs
used `agy` and `gw-agent`, because a project Task runs on the Owner's Mac only.

1. **Record the Task** in a process with `LLMTOOL_PROJECT` set to the
   project's key:

   ```sh
   LLMTOOL_PROJECT=<project-key> llmtool task record-pm --stdin-json --issue <issue-number> --pm-session-id <pm-session-id> < <spec-file>
   ```

   Its answer gives the Task number. The `--issue` option keeps the Issue
   number on the Task; the earlier runs did not use it, and this run needs it
   to show equal numbers.

2. **Fetch the project's main branch**, because the next step does not fetch
   and answers `D6_BASE_UNAVAILABLE` when the commit is missing:

   ```sh
   git -C <project-checkout> fetch origin main
   ```

3. **Create the worktree**, from the checkout of llmtool:

   ```sh
   python3 tools/llmtool/scripts/d6_worktree_lifecycle.py --project <project-key> --task-id <worktree-name> --agent-id <developer-route> --session-ref <worktree-name> --lease-ref <worktree-name> --branch <branch-name> --base-sha <main-commit-of-the-project>
   ```

   The answer to wait for is `D6_PROJECT_WORKTREE_READY`.

4. **Start the Developer** from inside the new project worktree, not from the
   checkout of llmtool:

   ```sh
   LLMTOOL_PROJECT=<project-key> llmtool task delegate <task-number> --provider <developer-route> --mode direct --pm-session <pm-session-id> --selection-source PM --executor-task <worktree-name> --read-path <path> --write-path <path> --acceptance <text> --egress-basis <text>
   ```

   The options for paths and acceptance are repeated as needed, and the home
   LLM also needs `--data-class=PUBLIC_REPO`. The answer to wait for is
   `DEVELOPER_RESPONDED`.

1. **Start the first Task:** in a process with `LLMTOOL_PROJECT` set to the
   first project's key, run the four steps for the open Issue; the answer to
   record-pm gives the first Task number.
2. **Start the second Task while the first is open:** in a second process with
   `LLMTOOL_PROJECT` set to the second project's key, run the same four steps
   with the same Issue number, the same branch name, and a different worktree
   name.
3. **Check the cross-project refusal while both are open:** run a command that
   only shows a plan on the first Task while `LLMTOOL_PROJECT` is set to the
   second project's key. Confirm that it refuses with
   `PROJECT_CONTEXT_MISMATCH` and leaves the record unchanged:

   ```sh
   LLMTOOL_PROJECT=<second-project-key> llmtool task advance <first-task-number> --plan
   ```

4. **Take each Task to its merge:** in a process with `LLMTOOL_PROJECT` set to
   the project's key, call the advance command again after each step:

   ```sh
   LLMTOOL_PROJECT=<project-key> llmtool task advance <task-number>
   ```

   In the real runs one call opened the pull request. Then the same command
   with `--plan` showed the step `PROJECT_MERGED` and changed nothing. The
   next call without `--plan` merged, and its answer has the step
   `PROJECT_MERGED` and, as what comes next, `PROJECT_MERGE_DONE`.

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
