# GitHub checks for a registered project

This page explains how a registered project names checks that run on GitHub
instead of running a command locally on your machine. It describes the two
parts of a project's registration settings that work together: `ci_trust` and
the entries in `checks` whose `mode` is `"github"`. Put both parts in the
project config file described in the [install guide](./install-guide.md)
(Step 6, "Register a project").

Three things on this page are there since version 0.1.1, and version 0.1.0 does
not have them: the newest `push` run deciding, check names with any printable character, and one workflow file
standing in more than one entry of `ci_trust.workflows`.

**Shown in run R2.** In [run R2](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649),
one registered project with one GitHub check was merged after a `push` workflow
run passed at the exact head commit.

## When GitHub checks fit, and when a local check is simpler

Use a GitHub check when the check already runs in GitHub Actions on a `push`
event for the branch's head commit and you want llmtool to judge the result
GitHub reports for that exact head commit. llmtool does not run the check
itself: it reads the result through `gh` when it decides the merge. A GitHub
check needs a workflow in your repository, a `ci_trust` entry that names that
workflow, and a `checks` entry whose `github_check` names a check that the
workflow covers.

Use a local check (`"mode": "local"` with a `"command"` list) when a short
command can run on your own machine with no GitHub Actions workflow. Local
checks need no `ci_trust` entry, run during the publish step, and are stored
in the project's check record. A GitHub check is only worth the extra setup
when the command already runs in CI on `push` or you specifically need GitHub's
check result for the pushed head commit.

Note that a local check runs AI-written code on your own machine. It runs
contained: your home folder, the temporary files of others and services behind
a socket file, such as Docker, are closed to it, and it can read a tool folder
only when you name it. Internet stays open unless the check has
`"internet": false`, and servers on `127.0.0.1` of your computer stay open
always on macOS and with internet on Linux. This narrows what a check can
reach and does not make unread code safe. Version 0.1.1 and older have neither
this containment nor the fields `tool_folders` and `internet`; there a local
check runs with the full rights of your user account. A remote check is judged
by the answer of your own SSH host. For code that should not reach what stays
open, or a check that needs something closed, use a GitHub check or a separate
host with nothing private, and leave `merge` permission off when a person
should look before each merge; see
[What local and remote checks run with](./install-guide.md#what-local-and-remote-checks-run-with)
in the install guide.

## What to look up on GitHub first

Before writing the settings, open the repository and a `push` Actions run on
GitHub and note:

1. **The workflow trigger (`push` needed, `pull_request` beside it is fine).**
   A GitHub check counts only when it comes from a workflow run that a `push`
   event started at the exact head commit (`github_run_binding.py`,
   `run_binding`), so the workflow needs a `push` trigger that covers the
   branches of Tasks (including branch names with `/`). A `pull_request`
   trigger beside it does no harm: when one workflow runs on both events, one
   head commit has two check runs of the same name, the newest `push` run
   decides, and the `pull_request` run is passed over, so nothing has to be
   changed in the workflow. A `pull_request` run alone never counts: a run
   that a `pull_request` event started tests a merge of the branch with its
   base, so when every check run was started by something other than a
   `push`, nothing counts and the automatic merge is refused with
   `REQUIRED_CHECK_UNKNOWN` (cause `GITHUB_RUN_BINDING_EVENT_NOT_PUSH`). Use:

   ```yaml
   on:
     push:
       branches:
         - "**"
     pull_request:
   ```

2. **The workflow file path.** It must be a file under
   `.github/workflows/` in the repository, for example
   `.github/workflows/ci.yml` (or `.yaml`). This is the `path` of a workflow
   entry in `ci_trust`.
3. **The exact check name GitHub displays.** On a `push` Actions run (or the
   pull request's Checks tab for that `push` check run), copy the check-run or
   job name exactly, for example `unit-tests`. A check name may hold any
   printable character, also `/` or `=`, as the names of matrix jobs do. The
   same string goes into a workflow's `code_check` or `docs_check` and into a
   check entry's `github_check`.
4. **The runner.** Decide whether the workflow runs on GitHub-hosted runners
   (for example `ubuntu-latest`) or self-hosted runners, and copy the runner
   labels or runner names the workflow uses. The runner fields you may write
   depend on `mode`.
5. **The app id.** GitHub Actions runs as app id `15368`. The validator only
   accepts that value for `github_actions_app_id`; check runs from another
   app are ignored.

## The `ci_trust` field

`ci_trust` is either `null` (no GitHub checks) or an object with exactly these
four fields:

- `mode` — `"github-hosted"` or `"self-hosted"`. It says which runner fields
  the workflow entries must use.
- `github_actions_app_id` — the integer `15368`. No other value is accepted.
- `workflows` — a list of 1 to 4 trusted workflow objects. Each object has
  exactly these six fields:
  - `path` — the workflow file path, `.github/workflows/<name>.yml` or
    `.yaml`. It must match
    `.github/workflows/[A-Za-z0-9._-]{1,100}.ya?ml`. The same path need not
    be unique: one workflow file may stand in more than one entry, each entry
    naming up to two checks of that file, so one file can cover three or more
    checks within the limit of four entries (at most eight checks in all).
  - `name` — a short label for the workflow, from 1 to 100 characters, with
    no control characters.
  - `runner_names` — for `"github-hosted"`, must be `null`. For
    `"self-hosted"`, a list of 1 to 16 unique runner names, each matching
    `[A-Za-z0-9._-]{1,64}`.
  - `runner_labels` — for `"github-hosted"`, either one list of 1 to 8 unique
    labels, or a list of 1 to 4 alternative lists each holding 1 to 8 unique
    labels. Each label matches `[A-Za-z0-9._-]{1,64}` and must not be
    `self-hosted`. For `"self-hosted"`, either `null` or a list of 1 to 8
    unique runner names using the same pattern.
  - `code_check` — either `null` or the exact name of one GitHub check this
    workflow covers. A check name may hold any printable character, also `/`
    or `=`, as the names of matrix jobs do.
  - `docs_check` — either `null` or the exact name of one GitHub check this
    workflow covers. A `code_check`/`docs_check` name is also a short text of
    1 to 100 characters with no control characters, and every check name
    still stands only once across all workflows' `code_check` and
    `docs_check` fields.
- `not_run_checks` — a list of 0 to 8 unique short check names (1 to 100
  characters, no control characters). Only its shape is checked; the
  GitHub check reader does not use it.

If `ci_trust` does not satisfy these rules, the coverage check treats it as
covering no GitHub check, so any `"mode": "github"` check is refused with
`PROJECT_CHECK_GITHUB_UNTRUSTED`.

## A check with `mode` `"github"`

Each entry in `checks` has:

- `name` — required. A unique, non-empty text name for this configured check,
  with no control characters. Use it exactly as written, with no leading or
  trailing spaces; the merge-time planner refuses a name with surrounding
  whitespace (`GITHUB_CHECK_PLAN_NAME_UNUSABLE`) and duplicate GitHub-mode
  names (`GITHUB_CHECK_PLAN_NAME_UNUSABLE`). It labels the check in llmtool;
  it does not have to equal the GitHub check-run name.
- `mode` — required. For a GitHub check, `"github"`.
- `github_check` — required for `"mode": "github"`. The exact GitHub check
  name you copied from GitHub. It must be covered by a workflow in `ci_trust`
  (see the next section). Do not also give `command`.
- `required` — optional, and only the literal `true` is accepted. Omit it or
  write `"required": true`; `"required": false` is refused.

No other fields are accepted on a GitHub check entry. In particular, a
`"mode": "github"` entry cannot have `"command"`, and `"mode": "local"` or
`"remote"` cannot have `"github_check"`. The fields `"tool_folders"` and
`"internet"` belong to `"mode": "local"` only; the
[install guide](./install-guide.md#step-6-register-a-project) describes them.

## How the two parts belong together

A GitHub check entry is covered when its `github_check` value equals one of
the `code_check` or `docs_check` values declared in a workflow under
`ci_trust.workflows`. That declaration ties the named check to the named
workflow file:

- The check entry's `github_check` must match the covered name exactly.
- The workflow's `path` is then the expected workflow path for that check.
- At merge time, llmtool reads the check run for that name at the exact head
  commit and verifies that the run behind a passing result belongs to that
  workflow path, that head commit, the repository and app id `15368`. A
  passing check run whose workflow binding is not confirmed is treated as
  `unknown`, never as passed.
- Every covered `code_check`/`docs_check` name must be unique across the
  `workflows` list, and every `github_check` must be covered. A name that is
  not covered is refused with `PROJECT_CHECK_GITHUB_UNTRUSTED`.

When only local or remote checks are configured, `ci_trust` may be `null` and
is not consulted.

## Complete made-up example

The following two fields are made up and pass
`project_checks.validate_project_checks`. Put them in the registration config
file next to the other required fields from the install guide; the folder
paths and other registration fields are not repeated here.

```json
{
  "ci_trust": {
    "mode": "github-hosted",
    "github_actions_app_id": 15368,
    "workflows": [
      {
        "path": ".github/workflows/ci.yml",
        "name": "Example CI",
        "runner_names": null,
        "runner_labels": ["ubuntu-latest"],
        "code_check": "unit-tests",
        "docs_check": "docs-link-check"
      },
      {
        "path": ".github/workflows/ci.yml",
        "name": "Example CI matrix",
        "runner_names": null,
        "runner_labels": ["ubuntu-latest"],
        "code_check": "matrix (linux, py=3.12)",
        "docs_check": null
      }
    ],
    "not_run_checks": []
  },
  "checks": [
    {
      "name": "unit",
      "mode": "github",
      "github_check": "unit-tests",
      "required": true
    },
    {
      "name": "docs",
      "mode": "github",
      "github_check": "docs-link-check"
    },
    {
      "name": "matrix",
      "mode": "github",
      "github_check": "matrix (linux, py=3.12)"
    }
  ]
}
```

Here `unit-tests`, `docs-link-check` and `matrix (linux, py=3.12)` are the
names GitHub displays. The one trusted workflow file
`.github/workflows/ci.yml` stands in two `workflows` entries: the first names
two of its checks and the second names the third, and each `checks` entry
points at one of them. The matrix-style name with a slash or an equals sign is
accepted like any other printable check name.

## Answers from the validator and what to do

The same `checks` and `ci_trust` validation runs during `project register` and
`project update`. Each refusal is one fixed code; fix the named field and plan
again.

| Answer | What went wrong | What to do |
|---|---|---|
| `PROJECT_CHECKS_INVALID` | `checks` is not a list. | Make `checks` a JSON array, or `[]` for `NOT_TESTED`. |
| `PROJECT_CHECK_INVALID` | A check entry is not an object, or it has a field other than `name`, `mode`, `command`, `github_check`, `required`, `tool_folders`, `internet`. | Use an object with only the allowed fields for the mode. |
| `PROJECT_CHECK_NAME_MISSING` | `name` is absent, `null`, empty or only whitespace. | Give the check a non-empty name. |
| `PROJECT_CHECK_NAME_INVALID` | `name` is not a string or contains a control character. | Use printable text for `name`. |
| `PROJECT_CHECK_NAME_DUPLICATE` | Two checks have the same `name`. | Give each check a unique `name`. |
| `PROJECT_CHECK_REQUIRED_ONLY` | `required` is present with a value other than `true`. | Omit `required` or set it to `true`. |
| `PROJECT_CHECK_TARGET_MISSING` | The entry has neither `command` nor `github_check`. | Add `github_check` for a GitHub check (or `command` for a local/remote check). |
| `PROJECT_CHECK_CONFLICTING_TARGET` | The entry has both `command` and `github_check`. | Keep only `github_check` for a GitHub check, or only `command` for a local/remote check. |
| `PROJECT_CHECK_FIELD_MODE_MISMATCH` | A `"github"` check has `command`, a local/remote check has `github_check`, or a GitHub or remote check has `tool_folders` or `internet`. | Match the target field to the mode: `github_check` with `"github"`, `command` with `"local"` or `"remote"`; keep `tool_folders` and `internet` only with `"local"`. |
| `PROJECT_CHECK_COMMAND_INVALID` | `command` is not a non-empty list of non-empty text strings. | For a local/remote check, give every argument as a non-empty string; for a GitHub check remove `command`. |
| `PROJECT_CHECK_TOOL_FOLDERS_INVALID` | `tool_folders` of a local check is not a list, or an entry is not text that begins with `/` (for example `~/tools`), or it contains a control character. | Give a list of full paths, for example `["/home/example/tools"]`, or leave the field out. |
| `PROJECT_CHECK_INTERNET_INVALID` | `internet` of a local check is not `true` or `false`, for example `"false"` in quotes. | Write `true` or `false` without quotes, or leave the field out (then the check has internet). |
| `PROJECT_CHECK_GITHUB_CHECK_INVALID` | `github_check` is not non-empty text (for example empty, whitespace, a non-string, or contains a control character). | Put the exact GitHub check name as a non-empty string. |
| `PROJECT_CHECK_GITHUB_UNTRUSTED` | `github_check` is not covered by any workflow in `ci_trust`, or `ci_trust` did not pass the coverage rules (for example wrong app id, wrong runner fields for the mode, or an invalid workflow). | Check the spelling against GitHub and the workflow's `code_check`/`docs_check`; make sure `github_actions_app_id` is `15368`, `mode` is `"github-hosted"` or `"self-hosted"`, and every workflow field and runner list follows the rules above. |
| `EXECUTION_MODE_MISSING` | `mode` is absent. | Add `"mode": "github"` (or the mode your check uses). |
| `EXECUTION_MODE_MULTIPLE` | More than one execution mode was supplied. | Give exactly one `mode`. |
| `EXECUTION_MODE_INVALID` | `mode` is not an accepted mode value. | Use `"github"`, `"local"` or `"remote"`. |

## When llmtool reads GitHub checks on the way to merge

Registration and `project update --plan` validate the settings only; they do
not read check results from GitHub. When you publish a Task's pull request,
the project's local checks run and their results are stored. A project whose
declared checks are all `"mode": "github"` runs nothing at publish, writes no
stored check record, and is published without one. At the merge decision
(`project_merge_decision.decide_project_task_merge`), a project with local or
remote checks must have a stored check record that is `PASSED` and covers
exactly its declared local or remote checks. A project with GitHub checks
alone needs no stored record, and a stored local or remote record for the same
project, Task, head and trust digest is refused because it does not belong to
the declared checks. In a project whose declared checks are all `"mode":
"github"`, `task_advance.py` (`_advance_project_review`, via
`project_merge_decision.decide_project_github_only_checks`) also reads those
GitHub checks before starting a formal review: the review starts only when
these checks have passed at the published head. If the project has any
`"mode": "github"` checks, llmtool
builds a read function through the AI account's verified `gh` sign-in and
asks the merge decision to judge the GitHub checks at the pull request's
exact head commit.

For each GitHub check, the planner resolves the trusted app id and the
workflow path from `ci_trust`; the reader (`github_check_reader.py`,
`read_check_result`) fetches the check-runs listing for the exact head and
check name, starts at the newest matching run for that name, head and app id
`15368`, and passes over each check run whose workflow run was not started by a
`push` event (binding answer `GITHUB_RUN_BINDING_EVENT_NOT_PUSH`). It reads
the workflow runs for the check run's check suite to bind the run to the
configured workflow path. The newest check run that remains decides, with its
own result: a `push` run that failed, has not finished or was cancelled stops
the merge, whatever a `pull_request` run or an older `push` run says. Any
other binding mismatch (for example another workflow file) is final at the run
where it is found. When every check run was started by something other than a
`push`, nothing counts and the answer is the newest one with cause
`GITHUB_RUN_BINDING_EVENT_NOT_PUSH`. The result is then mapped as follows:

- **Passed:** GitHub reports the run completed with conclusion `success`, and
  the workflow run is bound by `github_run_binding.py` (`run_binding`) to a
  `push` event at the exact head commit, the configured workflow path, the
  repository and app id. Only then is the check evidence `passed`.
- **Failed:** GitHub reports the run completed with conclusion `failure` or
  `timed_out`. The check evidence is `failed`, never passed.
- **Still running:** GitHub reports the run status as `queued`,
  `in_progress`, `waiting`, `requested` or `pending`. The check evidence is
  `pending`, never passed.
- **Missing or not run:** there is no matching check run for that name, head
  and app id, or the run completed with conclusion `skipped`, `neutral`,
  `cancelled`, `stale` or `action_required`. The check evidence is `missing`,
  never passed.
- **Unknown:** every check run for that name at the head was started by an
  event other than `push` (for example a `pull_request` run alone, which tests
  a merge of the branch with its base and so never counts: `github_run_binding.py`
  `run_binding` refuses it as `GITHUB_RUN_BINDING_EVENT_NOT_PUSH`, nothing
  counts, and the merge is refused with `REQUIRED_CHECK_UNKNOWN`), any other
  check run whose workflow binding is not confirmed, a malformed or
  incomplete listing, a read failure, a rate-limit or permission refusal, an
  oversized answer, or an unavailable `gh` sign-in all fail closed as
  `unknown`, never passed.

A check that is `failed`, `pending`, `missing` or `unknown` is not a passed
required check, so the automatic merge is not allowed. When a required GitHub
check has conclusion `failure` with a readable cause at the published commit of
the pull request (`project_check_failure.py` `read_check_failure`), `llmtool
task advance <task-id>` starts the Task's one automatic check repair
(`REPAIR_PROJECT_CHECK` / `WAITING_REPAIR`; `task_advance.py`
`_project_required_check_failed`, `review_repair.py` `repair_project_check`)
and pushes the repaired commit to the same pull request after any declared
local checks pass on it—unless the Task's one check repair is already used (for
a local or GitHub check), the review repair is already used, a review of that
commit is still running, or the Developer route is `company-gw`, `claude`
without `CLI_REPORTED_SESSION_ID`, or an unknown route. If it stops with
`REQUIRED_CHECK_FAILED`, read `message` first (see
[Section 8 of the first Task guide](./a13-first-project-task.md#8-check-what-comes-next-with---plan-and-advance-step-by-step)
and [Section 8 of the refusal guide](./a13-project-refusals.md#8-the-local-and-the-github-checks)).
A check that timed out (`timed_out`) or whose failure has no readable cause
(`PROJECT_CHECK_FAILURE_NO_CAUSE`, `PROJECT_CHECK_FAILURE_RUN_NOT_FINISHED`,
`PROJECT_CHECK_FAILURE_JOBS_MISMATCH`, `PROJECT_CHECK_FAILURE_JOBS_UNREADABLE`,
or `PROJECT_CHECK_FAILURE_INVALID`) starts no automatic repair: fix the code
and publish a new head. While a check is still running (`pending`), wait for it
to finish and run the advance again; for a `missing` or `cancelled` check
(neither starts a repair), confirm the workflow actually runs on that head and
that the configured `github_check` name, workflow path, runner and app id
match it. For an unknown result caused by `GITHUB_RUN_BINDING_EVENT_NOT_PUSH`
(`REQUIRED_CHECK_UNKNOWN`), two cases apply: if the workflow has no `push`
trigger that covers the branches of Tasks, change the workflow trigger on the
target branch to `push` (covering Task branches) and start a new Task from
there, because the commit of the old Task still holds the old workflow file
and no `push` run can come for it; if the workflow already has such a `push`
trigger but its `push` run has not appeared at the head yet, wait for it and
run `llmtool task advance <task-id>` again. For any other unknown result,
check the AI account's `gh` sign-in and access to the repository, then try the
advance again.

## When a check does not count: `check_causes`

When a check does not count, the answer of `llmtool task advance <task-id>`
refuses with `REQUIRED_CHECK_UNKNOWN` and carries a
field `check_causes`: a list with the configured name of each check that did
not count and a fixed cause code, or `null` for a cause outside the fixed
lists (`task_advance.py` `_with_check_causes`; the plan answer shows the same
field). A stored check record that cannot be read gives one entry without a
`check` name, with `STORED_CHECK_RECORD_UNREADABLE`
(`project_merge_decision.py`); the merge step keeps
`PROJECT_MERGE_RECORD_INVALID` for such a record and has no `check_causes`
field. A workflow run that no `push` event started
(`GITHUB_RUN_BINDING_EVENT_NOT_PUSH`) also gives a `message` in the answer.

Read `check_causes` first, then use this table for the cause code of each
entry. Codes in one row are handled the same way.

| Cause code | What it means | What to do |
|---|---|---|
| `GITHUB_RUN_BINDING_EVENT_NOT_PUSH` | Every check run for this name at the head was started by an event other than `push` (for example `pull_request`), so none proves that the workflow tested the exact head commit (`github_run_binding.py` `run_binding`); a `pull_request` run alone never counts. | Two cases. If the workflow has no `push` trigger that covers the branches of Tasks, change the workflow trigger on the target branch to `push` (covering Task branches) and start a new Task from there, as [What to look up on GitHub first](#what-to-look-up-on-github-first) says: the old Task's commit still holds the old workflow file, so no `push` run can come for it. If the workflow already has such a `push` trigger but its `push` run has not appeared at the head yet, wait for it and then run `llmtool task advance <task-id>` again. |
| `GITHUB_RUN_BINDING_CHECK_HEAD_MISMATCH`, `GITHUB_RUN_BINDING_RUN_HEAD_MISMATCH` | The check run, or the workflow run behind it, names a commit other than the exact published head. | Let the workflow run on a `push` at the exact published head, then run `llmtool task advance <task-id>` again; if the published head cannot get such a run, publish a new head through the Task flow and advance again. |
| `GITHUB_RUN_BINDING_WORKFLOW_MISMATCH` | The workflow run names a workflow file path other than the configured `ci_trust.workflows[].path`. | Make the workflow file path in the repository match the configured path (and the `github_check` name match the check) on the target branch, then start a new Task from there. `ci_trust` cannot be changed by `project update`; if the registration named the wrong path, end the Tasks of the project, take it off the list with `llmtool project unregister`, then register it again under a new key with the right `ci_trust` (all steps are in [section 5 of the refusal guide](./a13-project-refusals.md#5-taking-a-project-off-the-list)); while it is still on the list, the new registration is refused with `PROJECT_IDENTITY_COLLISION`. |
| `GITHUB_RUN_BINDING_REPOSITORY_MISMATCH`, `GITHUB_RUN_BINDING_HEAD_REPOSITORY_MISMATCH` | The workflow run's repository, or its head repository, is not the registered repository (for example the check comes from a fork). | Confirm that the workflow runs in the registered repository itself, not a fork; if the project registration named the wrong repository, end the Tasks of the project, take it off the list with `llmtool project unregister`, then register it again under a new key with the right repository (all steps are in [section 5 of the refusal guide](./a13-project-refusals.md#5-taking-a-project-off-the-list)); while it is still on the list, the new registration is refused with `PROJECT_IDENTITY_COLLISION`. Then start a new Task there. |
| `GITHUB_RUN_BINDING_APP_MISMATCH` | The check run comes from a GitHub app other than the trusted `github_actions_app_id`. | Confirm that the check is a GitHub Actions check and that `ci_trust.github_actions_app_id` is `15368`; if the registration has the wrong app id, end the Tasks of the project, take it off the list with `llmtool project unregister`, then register it again under a new key with the right `ci_trust` (all steps are in [section 5 of the refusal guide](./a13-project-refusals.md#5-taking-a-project-off-the-list)); while it is still on the list, the new registration is refused with `PROJECT_IDENTITY_COLLISION`. |
| `GITHUB_RUN_BINDING_NO_RUN` | The workflow-runs listing for the check run's check suite holds no workflow run (`github_run_binding.py` `run_binding`). | Confirm that the check comes from an Actions workflow run on `push` at the exact head and still appears under that run's check suite on GitHub; run the workflow again and then run `llmtool task advance <task-id>` again. If the check comes from another source, configure a check that a trusted workflow covers. |
| `GITHUB_RUN_BINDING_INCOMPLETE`, `GITHUB_RUN_BINDING_AMBIGUOUS`, `GITHUB_RUN_BINDING_SUITE_MISMATCH`, `GITHUB_RUN_BINDING_INVALID` | GitHub's answer for the check run or workflow run was incomplete, held more than one workflow run, named another check suite, or was malformed. | Inspect the check run and workflow run on GitHub, then run `llmtool task advance <task-id>` again. Keep the code and report it if it repeats. |
| `GITHUB_CHECK_READER_PERMISSION_DENIED` | GitHub refused the read for lack of permission or authentication (`github_check_reader.py` `read_check_result`). | Check the AI account's `gh` sign-in in `<home>/.config/gh-ai` and its access to the repository as described in the install guide, then run `llmtool task advance <task-id>` again. |
| `GITHUB_CHECK_READER_RATE_LIMITED` | GitHub answered the read with a rate-limit refusal. | Wait until GitHub allows reads again, then run `llmtool task advance <task-id>` again; if it repeats, check the AI account's `gh` sign-in and access. |
| `GITHUB_CHECK_READER_READ_FAILED` | A GitHub read failed with no usable answer, for example a network or `gh` failure, an HTTP error, or an unavailable `gh` sign-in. | Check the AI account's `gh` sign-in, the `gh` program, the network, and access to the repository as described in the install guide, then run `llmtool task advance <task-id>` again; keep the code and report it if it repeats. |
| `GITHUB_CHECK_READER_INVALID`, `GITHUB_CHECK_READER_NOT_OBJECT`, `GITHUB_CHECK_READER_TOO_LARGE`, `GITHUB_CHECK_READER_INCOMPLETE` | GitHub's check-runs or workflow-runs answer was malformed, not a JSON object, larger than the size bound, or could not be read completely. | Check the configured repository, head, check name, app id and workflow path, and GitHub's availability; then run `llmtool task advance <task-id>` again. Keep the code and report it if it repeats. |
| `STORED_CHECK_RECORD_UNREADABLE` | A stored local or remote check record could not be read (`project_merge_decision.py` `_record_cause`); the entry has no `check` name. In the review-start check judgment this gives `REQUIRED_CHECK_UNKNOWN` with this entry; at the merge step the same record gives `PROJECT_MERGE_RECORD_INVALID` without `check_causes`. | Run `llmtool task advance <task-id>` again to run and record the current checks; do not edit check records by hand. |
| `null` (no fixed code) | The unknown GitHub check's read answer gave a cause outside the fixed lists of `github_check_reader.py` and `github_run_binding.py`, so `cause` is `null`. | Check the AI account's `gh` sign-in and repository access, and the configured workflow and check name as described above, then run `llmtool task advance <task-id>` again; keep the code and report it if it repeats. |

## What cannot be changed later with `project update`

`llmtool project update` can change only `checks`, `data_class`,
`allowed_providers` and `security_files` (`project_settings_update.py` `UPDATE_FIELDS`). It cannot
change `ci_trust`: a config file that names `ci_trust` is refused with
`PLAN_CONFIG_INVALID`. If you see that refusal, remove `ci_trust` from the
update config and keep only `checks`, `data_class`, `allowed_providers` or `security_files`.
Therefore `ci_trust` (the mode, app id, trusted workflow paths, workflow covers
and runner settings) has to be right at registration; only the `checks` list
can be changed later by an update. A project registered with a workflow entry
naming fewer checks of one workflow file cannot add another entry for that
file later, so it must be registered again to name more of one file. To
register again with another `ci_trust`,
follow the steps in
[section 5 of the refusal guide](./a13-project-refusals.md#5-taking-a-project-off-the-list).
Any update also makes existing
external-write consent lapse, so consent must be granted again after it.
