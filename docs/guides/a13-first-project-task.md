# Your first project Task

This guide takes one registered project from an open GitHub Issue to a merged pull request and the end of the Task, using an installed copy of `llmtool` with no source checkout of `llmtool` itself.

For fixed refusal codes, see [Project refusal codes](./a13-project-refusals.md).

## What is shown and what is not in an installed copy

- **No step of this page is known to be refused in an installed copy for a missing checkout of `llmtool`.**
- **What has run so far,** each time on a Mac:
  - [Run R1](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985) (2026-12-23, macOS on Intel) came with an installed copy to a merge by `llmtool`, with Claude as Developer and local checks. A formal review, a check on GitHub, a private repository, a remote host, and another AI as Developer were not part of it.
  - [Run R2](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649) (2026-12-24, macOS on Intel, not a clean run) had OpenCode alongside Claude as Developer, Codex and Claude as formal Reviewer, a private repository, a GitHub check by a `push` run, and two projects at once.
  - [Run R3](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769) (2026-12-24, macOS on Intel, not one uninterrupted run) took one real Issue to a merge by `llmtool`, with Claude as Developer, Codex as formal Reviewer, and one declared remote check that passed on one SSH host.
  - The [chat-only run](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8031729355) had Claude Code as the PM: the user only wrote in the chat, and one Issue, one Task and one pull request came to the merge, on one Mac.
- **Not shown by a real run yet:** Linux for a Task, macOS on ARM, AGY, Codex, or the home LLM as Developer, AGY, OpenCode, or the home LLM as Reviewer, and a loop from an Issue to a merge with Codex as the only AI.
- **Platform limit:** Claude as Developer on your own machine needs macOS (`write_boundary.py` `for_platform`).

---

## 1. What must be there before

Before starting a Task, finish installation, setup, sign-in, project registration, and consent:

1. **Install and set up `llmtool`** — see [Step 4: Run `llmtool doctor`](./install-guide.md#step-4-run-llmtool-doctor) and [Step 5: Run `llmtool setup`, or use the separate steps](./install-guide.md#step-5-run-llmtool-setup-or-use-the-separate-steps), and [Choose models and roles after setup](./install-guide.md#choose-models-and-roles-after-setup) so `developer-routes.json` is present. `llmtool setup` can write `worker-dispatch.json` (when absent, all paused), `developer-routes.json`, and optionally `single-ai-mode.json`, `reviewers.json`, `places.json`, `deployment.json`, `config.yaml` (only when absent, with the Codex Developer profile from `codex_developer` and the `claude` account and named roles from `claude_account` when present in the input; `user_config_plan.py` `build_user_config_plan`, `user_config_codex_plan.py` `plan_config_file`, `user_config_claude_plan.py` `planned_document`), and `formal-review.json`. For `claude_account`, make the folder and sign in to `claude` with it yourself first; a `config.yaml` that is already there is changed by hand. For `claude-developer` on your own machine, macOS is required (`write_boundary.py` `for_platform`), and `config.yaml` must define a `claude` account, its `config_dir`, and `roles.claude-developer`.
2. **Sign in to the AI programs you will use** — see [AI program sign-in](./ai-program-sign-in.md).
3. **Set up GitHub logins and AI `gh` sign-in** — two different GitHub accounts are needed, one of your own and one for the AI, and `owner-anchors.json` names both. With the same login for both, or with a file that is not right, `llmtool doctor --json` reports the part `github_identity` as failed; while the file or the AI sign-in folder is still missing, it reports that part as skipped. See [Set up your GitHub logins and AI sign-in](./install-guide.md#set-up-your-github-logins-and-ai-sign-in) (`<home>/.config/llmtool/owner-anchors.json` and `GH_CONFIG_DIR="$HOME/.config/gh-ai" gh auth login`).
4. **Register your project** — see [Step 6: Register a project](./install-guide.md#step-6-register-a-project). Confirm with `llmtool project list` that `<project-key>` shows `OK`. If `llmtool` will push, open a pull request, and merge, the project's registration must set `worktree_write`, `branch_push`, `pull_request_write`, and `merge` to `true` in `permissions` (and have at least one check in `checks` for automatic merge). To run a Task at all it must also declare `data_class` and `allowed_providers`, with the providers of the Developer and of the Reviewer; without them every start is refused with `PROJECT_PROVIDER_UNDECLARED`.
5. **Grant external-write consent** — see [Step 7: Grant consent interactively](./install-guide.md#step-7-grant-consent-interactively). Grant consent for the external operations `llmtool` will run (for example `branch_push`, `pull_request_write`, and `merge`).
6. **An open GitHub Issue** in your registered project's repository (`<issue-number>`).
7. **Set `LLMTOOL_PROJECT=<project-key>`** in the shell where you run project Task commands (`cli.py` / `task_advance.py`).
8. **Start a Claude Code session to act as the PM** for the Task commands from `llmtool task record-pm` on. An AI session that takes the user's wish to a merged pull request follows [AI as PM for your project](./ai-pm-for-your-project.md). Setup, project registration, and `llmtool consent` stay with the person at a terminal, because consent asks for a typed answer. Start the session in the project's checkout (`<project-checkout>`), with `CLAUDE_CONFIG_DIR` set to the private account folder, so that one sign-in is enough:

   ```sh
   CLAUDE_CONFIG_DIR=/path/to/private/claude-config claude
   ```

   Inside that session, Claude Code gives its commands the environment variable `CLAUDE_CODE_SESSION_ID`, and `pm_caller.py` (`resolve_caller_session`) reads it. `llmtool task record-pm` gets `--pm-session-id` with that value, and `--pm-cwd` with the folder in which the session was started when the command runs in another folder; it refuses when no record of that session lies there (`active_pm_inbox.py` `observe_claude_session`). The shell in which `llmtool task record-pm` runs needs `CLAUDE_CONFIG_DIR` set to the same folder as the session, also when the session id is given with `--pm-session-id`. The later Task commands need no option for it inside the same session; outside of it they need `--pm-session` with the same value. Codex as the PM has its own environment variable `CODEX_THREAD_ID` (`pm_caller.py` `ENVIRONMENT_KEYS`) and was not tried. The [chat-only run](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8031729355) had Claude Code as the PM, on one Mac.

## 2. Allow one Worker (starts paused)

`llmtool setup` creates `<home>/.config/llmtool/worker-dispatch.json` with every Worker set to `PAUSED`. Edit `<home>/.config/llmtool/worker-dispatch.json` by hand to set one Worker (for example `claude-developer`, `opencode-developer`, or `agy`) to `ALLOWED` as a local user setting, as described in [worker-dispatch.json](./optional-user-settings.md#worker-dispatchjson-which-workers-may-run). In an installed copy, `gw-agent` can only be `PAUSED`.

**Allow a Reviewer too, before the first Task.** A formal review is needed unless you chose otherwise, and the Reviewers are paused as well; without an allowed one the Task stops at the review with `REVIEWER_NOT_ALLOWED`.

- **With two AI families:** set one Reviewer of another AI family than the Developer to `ALLOWED` in the same way: `codex-reviewer` for a Developer with a Claude model, `claude-reviewer` for a Developer with a Codex model.
- **With one AI only:** turn on [single-ai-mode.json](./optional-user-settings.md#single-ai-modejson-a-reviewer-of-the-same-ai-family-as-the-author) and allow the Reviewer of your AI, or set `formal_review` to `not_required` in [formal-review.json](./optional-user-settings.md#formal-reviewjson-whether-a-pull-request-needs-a-formal-review). A security review that a pull request needs (step 9) still needs an allowed Reviewer.

The project's `allowed_providers` must name the provider of the Reviewer too. See [Section 9 of the refusal guide](./a13-project-refusals.md#9-the-merge).

Check that the policy file and setup are valid with `llmtool doctor --json` (the text form `llmtool doctor` does not read `worker-dispatch.json`):

```sh
llmtool doctor --json
```

**Answer to wait for:** in the JSON output, the component `dispatch_policy` (`doctor.py` `_check_dispatch_policy`) has `"status": "PASS"` (`"code": "DISPATCH_POLICY_OK"`), and no required component failed (`doctor.py` `Readiness.required_failures`, `run_doctor`). When `dispatch_policy` fails (`"status": "FAIL"`), its `code` and `remediation` say what is wrong. `overall` comes from the older provider setting in `doctor.py` `doctor_output` (and `readiness`), so it can stay `not-ready` when only that older provider setting is missing, as in R1.

**On refusal:** when a start (`llmtool task delegate --mode direct`) is denied by the dispatch policy, it prints `worker dispatch denied; details omitted (<CODE>)` with the fixed refusal code in parentheses (`worker_dispatch.py` `WorkerDispatchDenied`):

- `OWNER_PAUSED` — the Worker's row is still `PAUSED` in `worker-dispatch.json`. Edit that Worker's row to `ALLOWED` with `"decided_by": "User"` and `"evidence": "local-setting"`.
- `WORKER_POLICY_MISSING`, `WORKER_POLICY_INVALID`, `WORKER_POLICY_ENTRY_MISSING`, or `WORKER_REPOSITORY_CONFIG_INVALID` — see [Section 2](./a13-project-refusals.md#2-doctor) and [Section 6](./a13-project-refusals.md#6-starting-a-developer-for-the-project) of the refusal guide.

## 3. Write the file for the Task

`llmtool task record-pm --stdin-json` reads one strict JSON object from standard input with exact top-level keys `request` and `response` (`task_submission_cli.py` `_read_pm_record_input`). `response` is a JSON-encoded string containing `schema_version` (`1`), `summary`, and `developer_assignment` (`route` from `agy`, `claude`, `opencode`, `codex`, `gw-agent`; `risk`: `"LOW"`; `goal`; and `acceptance` with 1 to 16 non-empty strings).

Small complete example with made-up content (`task-spec.json`):

```json
{
  "request": "Add a short usage note to example.md for issue 1.",
  "response": "{\"schema_version\":1,\"summary\":\"Add usage note to example.md\",\"developer_assignment\":{\"route\":\"claude\",\"risk\":\"LOW\",\"goal\":\"Add a short usage note to example.md.\",\"acceptance\":[\"example.md contains the new usage note.\"]}}"
}
```

Do not put real credentials, accounts, hosts, repositories, or private paths in the Task file.

## 4. Record the Task

Run `record-pm` from the Claude Code PM session with `LLMTOOL_PROJECT` set to `<project-key>`:

```sh
LLMTOOL_PROJECT=<project-key> llmtool task record-pm --stdin-json --issue <issue-number> --pm-session-id "$CLAUDE_CODE_SESSION_ID" < task-spec.json
```

When running in another folder than where the session was started, also pass `--pm-cwd <project-checkout>` (`active_pm_inbox.py` `observe_claude_session`); for Codex as the PM (`CODEX_THREAD_ID`, not tried), pass `--pm-session-id "$CODEX_THREAD_ID"` and `--pm-runtime codex`.

Record a Task once and from one session: a second `llmtool task record-pm` for the same Issue makes a second Task, and the worktree step then refuses the same branch with `D6_BRANCH_EXISTS`.

**Answer to wait for:** exit `0` and one JSON object on stdout containing `"task_id"` (a 32-character hex ID, referred to below as `<task-id>`), `"state":"PM_RESPONDED"`, `"issue":<issue-number>`, and `"pm_assignment"`.

**On refusal:**

- Invalid JSON, missing/extra keys, unsupported `route`, or `risk` other than `"LOW"` — `task_submission_cli.py` prints `llmtool: ...` to stderr and exits `1`. Fix `task-spec.json` to match the shape in step 3.
- `TASK_ISSUE_INVALID` — pass a positive integer `--issue <issue-number>`.
- `DELEGATE_TEXT_SENSITIVE` — remove any credential-shaped text from the input; do not reword real secrets.
- `PROJECT_SELECTION_UNAVAILABLE` (or another code on the selected project) — confirm `<project-key>` with `llmtool project list`. See [Section 6](./a13-project-refusals.md#6-starting-a-developer-for-the-project).

## 5. Fetch the main branch of the project

Creating the worktree does not fetch from `origin`, so fetch the target branch of the project in your registered project checkout (`<project-checkout>`, the `canonical_root` from registration) and note the commit SHA. In the commands, `<target-branch>` is the `target_branch` from registration; `main` is the usual one, and the only one that this version publishes for (`PROJECT_TARGET_BRANCH_UNSUPPORTED`, see [Section 7](./a13-project-refusals.md#7-publishing) of the refusal guide).

Fetching from a private repository needs the AI sign-in, which a plain `git fetch` does not have. The command that worked in the run is:

```sh
cd <project-checkout>
GH_CONFIG_DIR="$HOME/.config/gh-ai" git -c credential.helper= -c 'credential.helper=!gh auth git-credential' fetch origin <target-branch>
git rev-parse origin/<target-branch>
```

**Answer to wait for:** exit `0` and a 40-character commit SHA (`<main-commit>`).

**On refusal:** if `git fetch` fails, check the `origin` remote URL, network, and AI `gh` sign-in (`GH_CONFIG_DIR="$HOME/.config/gh-ai" gh auth status`).

## 6. Create the worktree with `llmtool project worktree`

Create the worktree using `llmtool project worktree`, which needs no checkout of `llmtool` (`project_cli.py` `run_project_worktree`):

```sh
llmtool project worktree <project-key> --name <worktree-name> --route <developer-route> --branch <branch-name> --base-sha <main-commit>
```

Replace `<developer-route>` with the Worker ID for the route (for example `claude-developer`, `opencode-developer`, or `agy`).

**Answer to wait for:** exit `0` and one line starting with `D6_PROJECT_WORKTREE_READY` containing `root=<worktree-root>`, `task_id=<worktree-name>`, and `project=<project-key>`.

**On refusal:**

- `D6_BASE_UNAVAILABLE` (with hint `the main branch of the project has to be fetched first`) — run step 5 again and pass the fetched `<main-commit>`.
- `D6_CLAUDE_AGENT_REQUIRED` — `--route claude` was passed instead of `--route claude-developer` (`project_cli.py` `run_project_worktree`).
- `PROJECT_WORKTREE_TIMEOUT` or `PROJECT_WORKTREE_FAILED` — check `llmtool doctor` and `llmtool project list`.
- `LLMTOOL_ARTIFACT_*` — the installed `llmtool` package failed verification; reinstall the package (see [Section 10](./a13-project-refusals.md#10-a-changed-or-incomplete-installation)).
- `TRUST_MISSING` — see [Update plan and apply](./a13-project-refusals.md#update-plan-and-apply) in the refusal guide.

## 7. Start the Developer from inside the new worktree

Change directory into `<worktree-root>` (printed by `llmtool project worktree`), then run `llmtool task delegate` with `--mode direct`:

```sh
cd <worktree-root>
LLMTOOL_PROJECT=<project-key> llmtool task delegate <task-id> --provider <provider> --mode direct --selection-source PM --executor-task <worktree-name> --read-path <path> --write-path <path> --acceptance "<acceptance-item>" --egress-basis "<reason>"
```

For a project, `<provider>` is `claude`, `codex`, `opencode`, or `agy`. These are not the Worker names of `worker-dispatch.json` and of `--route` above, such as `claude-developer`; only `agy` is the same in both.

Repeat `--read-path`, `--write-path`, and `--acceptance` as needed. Every `--acceptance` string must match the `acceptance` list recorded in step 4. Inside the same Claude Code session, `pm_caller.py` reads `CLAUDE_CODE_SESSION_ID` without an extra option; outside of it, pass `--pm-session <pm-session-id>` with the same value.

**Answer to wait for:** JSON printed to stdout with `"developer"` showing `"state":"DEVELOPER_RESPONDED"` (or `"state":"DEVELOPER_DISPATCHING"` when `--background` is used for `codex` or `opencode`). In a project, the direct answer after the Developer's run (`task_submission_cli.py` `run_task_direct_result_event`) can end with exit code `1` and `PROJECT_TESTS_NOT_WIRED` in `missing_gates`; the Task goes on with `llmtool task advance <task-id>` (step 8).

**On refusal:**

- `BLOCKED_WRITE_ISOLATION` — `claude-developer` on the user's own machine needs macOS (`write_boundary.py` `for_platform`); on Linux it is refused.
- `CLAUDE_DEVELOPER_ACCOUNT_UNCONFIGURED` (`claude-developer config_dir is unavailable or invalid`) — `config.yaml` is missing the `claude` account, its `config_dir`, or `roles.claude-developer` naming that account (`task_submission_cli.py` `_claude_account_unconfigured`, `role_config.py` `resolve_role`, `_validate_account_dir`).
- `OWNER_PAUSED`, `OWNER_ASSIGNMENT_REQUIRED`, `WORKER_POLICY_*` — check `worker-dispatch.json` (step 2) and [Section 6](./a13-project-refusals.md#6-starting-a-developer-for-the-project).
- `PROJECT_MODE_MISMATCH` or `D6_PROJECT_TASK_MISMATCH` — ensure `LLMTOOL_PROJECT=<project-key>` matches both the Task and the worktree, and run from inside `<worktree-root>`.
- `PROJECT_DEVELOPER_ROUTE_UNSUPPORTED` — a project Task cannot run on a remote Claude or OpenCode host; configure the route locally.
- `TRUST_MISSING` or `TRUST_CANONICAL_ROOT_INVALID` — see [Section 3](./a13-project-refusals.md#3-registering-and-updating-a-project) of the refusal guide; for a code that has no row there, do what its beginning says about a code that is not in the guide.
- `<PROVIDER>_SKILL_PIN_FAILED` — see the row `CARD_PACKAGE_CHANGED` in [Section 6](./a13-project-refusals.md#6-starting-a-developer-for-the-project) of the refusal guide.

## 8. Check what comes next with `--plan` and advance step by step

Before each step, inspect what `llmtool task advance` will do without making changes (`task_advance.py` `plan_advance`):

```sh
LLMTOOL_PROJECT=<project-key> llmtool task advance <task-id> --plan
```

Then run the same command without `--plan`, and call it again after each step until the Task reaches merge:

```sh
LLMTOOL_PROJECT=<project-key> llmtool task advance <task-id>
```

**Answer to wait for:**

- With `--plan`: JSON with `"plan":true`, `"advisory":true`, `"step"` (for example `"PUBLISH"`, `"DISPATCH_REVIEW"`, `"PROJECT_MERGED"`), and `"codes"`.
- First real `task advance`: runs `PUBLISH`, stages and commits `write_paths`, runs any configured `local` checks, pushes the branch, opens one pull request, and returns JSON with `"pr":<pr-number>` and `"head":"<head-sha>"`.
- On the first failed declared `local` check at the first publish, nothing is pushed yet: `llmtool task advance` gives the failed check back once to the same Developer (`task_advance.py` `_project_check_failed`, `review_repair.py` `repair_project_check`) and answers `"step":"REPAIR_PROJECT_CHECK"`, which means the repair has started. On the first failed required `github` check at the published commit of the pull request (`task_advance.py` `_project_required_check_failed`, `review_repair.py` `repair_project_check`), `llmtool task advance` starts the same automatic check repair and answers `"step":"REPAIR_PROJECT_CHECK"` after the pull request exists (unless a review of that commit is running, the review repair is already used, or the Task's one check repair is already used). While either repair runs (or another call is starting it), it answers `"step":"WAITING_REPAIR"`: wait and run `llmtool task advance <task-id>` again. Once the Developer finishes with a usable change, the next `task advance` commits the repair over the failed commit, runs the declared `local` checks on the repaired commit, and pushes it (before publish to a new pull request; when the pull request already exists, to that **same pull request** after the declared local checks passed on it; `task_advance.py` `_project_check_repair_step`, `_publish_task`). A Task has **one check repair in total**, whether a `local` check or a `github` check used it. The one repair after a review `FAIL` (Section 9) is counted apart and stays available after the check repair, but once the review repair is used, no check repair starts (`task_advance.py` `_project_required_check_failed`, `review_repair.py` `repair_project_check`). No check repair starts for `company-gw`, for `claude` without `CLI_REPORTED_SESSION_ID`, or for an unknown route (`REPAIR_DEVELOPER_ROUTE_UNSUPPORTED`; `review_repair.py` `_project_check_developer`). A check that is still running, missing, cancelled or timed out, one whose cause cannot be read, and a failed `remote` check start no such repair.

**On refusal:**

- `PROJECT_PERMISSION_DENIED` — the project's registered `permissions` does not allow `worktree_write`, `branch_push`, or `pull_request_write`. See [Section 7](./a13-project-refusals.md#7-publishing).
- `PUBLISH_BINDING_UNAVAILABLE` — llmtool has no published commit to compare the Task's work with. When the project's `main` moved on GitHub during the Task, the first publish fetches that one commit itself and goes on (`task_advance.py` `_publish_base_commits`), so normally you do nothing. The code appears when that fetch fails; nothing was committed or pushed. Then fetch the target branch by hand with the AI sign-in, as in [Section 5](#5-fetch-the-main-branch-of-the-project) (`GH_CONFIG_DIR="$HOME/.config/gh-ai" git -C <project-checkout> -c credential.helper= -c 'credential.helper=!gh auth git-credential' fetch origin <target-branch>`), and run `llmtool task advance <task-id>` again.
- `PUBLISH_OUT_OF_SCOPE`, `PUBLISH_NO_NEW_COMMIT`, `PUBLISH_NON_FAST_FORWARD`, `DEVELOPER_OUTPUT_SENSITIVE`, `PUBLISH_PUSH_FAILED`, `PUBLISH_GITHUB_FAILED` — see [Section 7](./a13-project-refusals.md#7-publishing).
- `PROJECT_CHECK_FAILED` — for a `local` check at the first publish, nothing was pushed or merged. Read `message` first to tell the four stop cases apart:
  1. **The repair could not start and is not used up** (`message` says it did not start and names the refusal code) — fix what stopped it (for example allow the Worker, wait for quota, or follow the resume step in `message`) and run `llmtool task advance <task-id>` again so the one automatic repair can start.
  2. **The repair was stopped before it did any work** (`DEVELOPER_START_FAILED`; `message` names `llmtool task retry-start <repair-task-id> --executor-task <worktree-name>`) — wait for the quota or sign in again as `message` says, run that `llmtool task retry-start` command, then run `llmtool task advance <task-id>` again, with no new Task needed.
  3. **The repair ended without a usable change** (`message` says it ended without a usable change and that the repair is used) — start a new Task from the present target branch whose goal takes in what the check found.
  4. **The check failed again** (`message` says it failed again and that the one automatic repair is used) — start a new Task from the present target branch whose goal takes in what the check found (changing a wrong or too-slow check, or dropping the old Task, stays your decision).

  Once this automatic repair has started, any further commit in the same worktree (more than the first result plus this one repair) is refused with `PROJECT_REPAIR_CHAIN_UNSUPPORTED`, so a commit by hand is no way on. With an AI as PM, the PM never changes the worktree by hand or proposes to drop or loosen the check only to go on, and proposes a new Task only when you agree. See [Section 8](./a13-project-refusals.md#8-the-local-and-the-github-checks).

  For a `remote` check, it runs in the merge step (`task_advance.py` `_advance_project_merge`, after `project_publish.py` `require_open_pull_request` and through `project_remote_checks.py` `run_project_remote_checks`) on the commit that is already published in the open pull request. A failed `remote` check starts no automatic repair: the commit is pushed, and nothing was merged. See [Remote checks](./a13-project-refusals.md#remote-checks).
- `REQUIRED_CHECK_FAILED` — for a required GitHub check that failed at the published commit of the pull request, `llmtool task advance <task-id>` starts the Task's one automatic check repair (`REPAIR_PROJECT_CHECK` / `WAITING_REPAIR`) when it is eligible. When `llmtool task advance` stops with `REQUIRED_CHECK_FAILED`, the pull request stays open and nothing is merged. Read `message` first to tell the four cases apart:
  1. **The repair could not start and is not used up** (`message` says it did not start and names the refusal code, such as `OWNER_PAUSED`, `QUOTA_OR_USAGE_LIMIT`, `REPAIR_HEAD_MOVED`, or `MERGE_HEAD_MOVED`) — fix what stopped it (allow the Worker, wait for quota, follow the resume step in `message`, or reconcile the head) and run `llmtool task advance <task-id>` again so the repair can start.
  2. **The repair was stopped before it did any work** (`DEVELOPER_START_FAILED`; `message` names `llmtool task retry-start <repair-task-id> --executor-task <worktree-name>`) — wait for the quota or sign in again as `message` says, run that `llmtool task retry-start` command, then run `llmtool task advance <task-id>` again, with no new Task needed.
  3. **The repair is used** (`message` says it ended without a usable change and that the repair is used, or that the one automatic repair of this Task is used, because a local or GitHub check repair already ran or a required GitHub check failed again) — do not commit by hand in the same worktree (refused with `PROJECT_REPAIR_CHAIN_UNSUPPORTED`); start a new Task from the present target branch whose goal takes in what the check found (changing a wrong check, or dropping the old Task, stays your decision).
  4. **No repair starts at all** (for example while a review of this commit is not finished, when the one repair after a review `FAIL` is already used, when the check timed out or has no readable failure cause, or when a merge was already attempted) — wait for an unfinished review to finish and advance again; otherwise fix the code in a new Task from the present target branch (or, if working by hand when no check repair was started, publish a new head and advance again).

  With an AI as PM, the PM never changes the worktree by hand or proposes to drop or loosen a check only to go on, and proposes a new Task only when you agree. See [Section 8](./a13-project-refusals.md#8-the-local-and-the-github-checks).
- `PROJECT_CHECK_NOT_FINISHED` — neither a timed-out `local` check nor a timed-out `remote` check starts an automatic repair. For a `local` check that timed out at the first publish, nothing was pushed or merged. For a `remote` check, which runs in the merge step (`task_advance.py` `_advance_project_merge`, after `project_publish.py` `require_open_pull_request` and through `project_remote_checks.py` `run_project_remote_checks`) on the commit already published in the open pull request, the commit is pushed and nothing was merged. With an AI as PM, the PM tells you which check timed out, does not change the worktree by hand or propose to drop or loosen the check only to go on, and proposes a new Task from the present target branch only when you agree (changing a too-slow check, or dropping the old Task, stays your decision). A user working by hand can fix the hanging or too-slow check, make a new commit in the Task's worktree, and run `llmtool task advance <task-id>` again. See [Section 8](./a13-project-refusals.md#8-the-local-and-the-github-checks) and [Remote checks](./a13-project-refusals.md#remote-checks).
- `PROJECT_DECLARED_CHECKS_REFUSED` — set supported `local`, `remote`, or `github` checks with `llmtool project update` (and re-grant consent), then run `llmtool task advance <task-id>` again. See [Section 8](./a13-project-refusals.md#8-the-local-and-the-github-checks).
- `PROJECT_STEP_UNSUPPORTED` — do not pass `--merge`, `--pr`, `--integration-pr`, or `--executor-task` to `task advance` in project mode.

## 9. Review (as far as the machine setting asks for one)

Whether a formal review runs depends on `<home>/.config/llmtool/formal-review.json` (see [formal-review.json](./optional-user-settings.md#formal-reviewjson-whether-a-pull-request-needs-a-formal-review)):

- **When `formal-review.json` is absent or set to `"required"`:** `llmtool task advance <task-id>` dispatches the formal review (`"step":"DISPATCH_REVIEW"`), waits for completion, and on `FAIL` dispatches a repair (`"step":"REPAIR_REVIEW"`). You can also choose the Reviewer order in [reviewers.json](./optional-user-settings.md#reviewersjson-which-ai-reviews) and same-family review in [single-ai-mode.json](./optional-user-settings.md#single-ai-modejson-a-reviewer-of-the-same-ai-family-as-the-author).
- **When `formal-review.json` is `{"formal_review":"not_required"}`:** `llmtool task advance <task-id>` skips the formal review. Before the merge, also with `--plan`, it asks whether the pull request needs a security review (`task_advance.py` `_advance_project_merge`). In your own project one is needed when the pull request changes, removes or renames a rule file (`AGENTS.md`, `CLAUDE.md` or a file under `.claude/skills/`), a file named in the project's registered `security_files` setting (a named file, or a file under a named folder ending with `/`), or when a security review was already started for this pull request (`review_result.py` `security_required`). The rule files and a security review started earlier stay cases whatever `security_files` holds. The list is read from the registered settings on this computer, never from the pull request (`review_result.py` `_project_security_files`). A pull request that needs one is merged only with a security `PASS` at exactly the commit that is merged; any other pull request is merged without one.

**After a security `FAIL`:** with both values of `formal-review.json`, the next `llmtool task advance <task-id>` records the result and starts one repair with the findings of that review (`"step":"REPAIR_REVIEW"`; `task_advance.py` `_advance_project_repair`). `llmtool task repair <task-id> --executor-task <worktree-name> --pr <pr-number>` starts the same repair. When the Developer is done, the next `task advance` runs the project's checks and publishes the repaired commit to the same pull request (`"step":"PUBLISH"`). The one after that answers `SECURITY_REVIEW_REQUIRED`: the new commit needs its own security review, and `message` holds the command with the next free version. The merge follows only after a security `PASS` at exactly that commit.

There is one repair for each pull request, whether its `FAIL` was formal or security; the one automatic check repair of the Task (for a declared `local` check before publish or a required `github` check on the pull request, Section 8) does not use up this review repair, though once this review repair is used, no check repair starts. After a second `FAIL`, `task advance` answers `PROJECT_REPAIR_CHAIN_UNSUPPORTED` and nothing is merged: any further commit in the same worktree (including a worktree holding more than the first result plus the one check repair) is refused with the same code. Read `message` first: when it says the one repair was stopped before it did any work, it names the complete `llmtool task retry-start <repair-task-id> --executor-task <worktree-name>` command; wait for the quota or sign in again as `message` says, run that command, then run `llmtool task advance <task-id>` again, with no new Task needed. In every other case, continue the work in a new Task from the present target branch (start again at [Section 3](#3-write-the-file-for-the-task)) whose goal takes in the findings of the last review; after that you can close the old pull request (see [Section 9](./a13-project-refusals.md#9-the-merge)).

**On refusal of the review or the security question:**

- `SECURITY_REVIEW_REQUIRED` — a security review is needed and has no `PASS` at this commit; nothing was merged. Start it with a version from 91 on, then run `llmtool task advance <task-id>` again. `message` in the answer holds the complete command:

  ```sh
  LLMTOOL_PROJECT=<project-key> llmtool task review-dispatch <task-id> --executor-task <worktree-name> --pr <pr-number> --version 91
  ```

- `SECURITY_REVIEW_REQUIRED_UNKNOWN` — llmtool could not find out whether a security review is needed, for example because the project's registered settings on this computer could not be read or are not the registered ones (such as a missing or mismatched `trust.json`; `review_result.py` `_project_security_files`, `security_required`), or because GitHub's list of changed files could not be read; nothing was merged. Check the project registration with `llmtool project list` (if `trust.json` is missing or does not match `registry.json`, restore a backup with `llmtool lifecycle restore <backup_dir>` without editing `trust.json` by hand) and check the AI account's `gh` sign-in and repository access, then run `llmtool task advance <task-id>` again.

- `REVIEWER_NOT_ALLOWED` — no Reviewer that may do the review is allowed; nothing was reviewed or merged. Allow one or choose a review setting as in [Section 2](#2-allow-one-worker-starts-paused), then run `llmtool task advance <task-id>` again. See [Section 9](./a13-project-refusals.md#9-the-merge) of the refusal guide.

**On another refusal:** `PROJECT_REVIEW_PENDING`, `PROJECT_FORMAL_REVIEW_FAILED`, `PROJECT_PERMISSION_DENIED`, `PROJECT_REVIEW_DISPATCH_FAILED` (see [Section 9](./a13-project-refusals.md#9-the-merge)), or `REVIEW_RULES_MAIN_UNREADABLE` in an installed copy without checkout. For a code that is not in the refusal guide, keep the code and the command and report them on the [Issues page](https://github.com/davidcatcat/llmtool/issues).

## 10. Merge

Check with `--plan` first:

```sh
LLMTOOL_PROJECT=<project-key> llmtool task advance <task-id> --plan
```

**Answer to wait for:** `"step":"PROJECT_MERGED"`.

Then run `task advance` without `--plan` (do **not** pass `--merge` in project mode):

```sh
LLMTOOL_PROJECT=<project-key> llmtool task advance <task-id>
```

**Answer to wait for:** JSON with `"step":"PROJECT_MERGED"`, `"next":"PROJECT_MERGE_DONE"`, and `"result":{"pr":<pr-number>,"head":"<head-sha>","merge_sha":"<merge-sha>"}`. Calling `llmtool task advance <task-id>` again after merge returns `"step":"PROJECT_MERGE_DONE"`.

**On refusal:**

- `NOT_TESTED_AUTO_MERGE_FORBIDDEN` — the project was registered with `"checks": []`. Either merge the pull request yourself on GitHub (then run `llmtool task advance <task-id>` again: `task_advance.py` `_record_found_project_merge` notices the merge, returns `step` `PROJECT_MERGE_FOUND` and `next` `PROJECT_MERGE_DONE`, and finishes the Task), or add at least one check with `llmtool project update` and grant consent again with `llmtool consent grant`. See [Section 9](./a13-project-refusals.md#9-the-merge).
- `REQUIRED_CHECK_*` — a required GitHub check is pending, failed, missing, or unknown. For `REQUIRED_CHECK_FAILED`, see [Section 8](#8-check-what-comes-next-with---plan-and-advance-step-by-step); `REQUIRED_CHECK_PENDING`, `REQUIRED_CHECK_MISSING`, and `REQUIRED_CHECK_UNKNOWN` start no automatic repair (see [Section 8](./a13-project-refusals.md#8-the-local-and-the-github-checks)).
- `PROJECT_PULL_REQUEST_CONFLICT` — the pull request conflicts with the project's target branch, for example because another person merged something in the meantime. llmtool does not resolve a conflict, and it started no check, review or merge. Make a new Task from the present target branch (start again at [Section 3](#3-write-the-file-for-the-task)); after that you can close this pull request. See [Section 9](./a13-project-refusals.md#9-the-merge).
- `PROJECT_MERGE_PULL_REQUEST_REFUSED`, `PROJECT_TARGET_BRANCH_MISMATCH`, `PROJECT_MERGE_REFUSED`, `PROJECT_MERGE_UNCLEAR`, `PROJECT_PERMISSION_DENIED`, `PROJECT_STEP_UNSUPPORTED` — see [Section 9](./a13-project-refusals.md#9-the-merge).

## 11. End the Task and its worktree

In project mode, `llmtool task advance` returns at `PROJECT_MERGED` (or `PROJECT_MERGE_FOUND` when merged by hand on GitHub) before automatic worktree cleanup runs (`task_advance.py` `advance()`). Once the Task has ended, fetch the project's `origin` once with the AI sign-in, which a private repository needs (first command below) — without it, the worktree is kept with `UNIQUE_COMMITS` — then inspect and remove the Task's worktree with `llmtool task worktree-second-look` (`task_submission_cli.py`, `task_end_worktrees.py`):

```sh
GH_CONFIG_DIR="$HOME/.config/gh-ai" git -C <project-checkout> -c credential.helper= -c 'credential.helper=!gh auth git-credential' fetch origin
LLMTOOL_PROJECT=<project-key> llmtool task worktree-second-look <task-id>
LLMTOOL_PROJECT=<project-key> llmtool task worktree-second-look <task-id> --execute
```

The first command is a dry run (`would_delete`); `--execute` runs the removal through `d6_worktree_lifecycle.py --project <project-key>`.

**Answer to wait for:** JSON with `"deleted"` listing `<worktree-name>` (a worktree that was already gone is listed there too), or `"kept"` with `"reason"` for a worktree that stays (`task_submission_cli.py` `_worktree_summary`).

**On refusal or kept worktree:**

- If `"kept"` reports a reason such as `TASK_NOT_ENDED`, `PROJECT_MISMATCH`, `TASK_UNFINISHED`, `PROCESS_IN_USE`, `EVIDENCE`, `UNIQUE_COMMITS`, or `REMOVE_REJECTED`, resolve the named hold (for example close any shell/process in `<worktree-root>` or confirm `LLMTOOL_PROJECT=<project-key>`) and run `llmtool task worktree-second-look <task-id> --execute` again.
