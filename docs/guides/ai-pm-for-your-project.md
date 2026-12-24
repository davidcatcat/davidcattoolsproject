# AI as PM for your project

This page is for an AI session, such as Claude Code, that the user starts in the checkout of a registered project and asks to act as the PM. The PM role card in this repository is for developing `llmtool` itself; for the user's project, this page is the guide. The full commands are in [Your first project Task](./a13-first-project-task.md); each step below links to its section instead of repeating the command. Refusal codes are explained in [Project refusal codes](./a13-project-refusals.md). This page claims only what those guides and the code named here show.

**What has been seen in a real run** is recorded at [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649). No run by a chat session alone is recorded yet; where no real run is recorded, this page claims none.

## 1. What you must know before you start

Find these out yourself by reading; ask the user only for what you cannot read.

- **Project key** — read `LLMTOOL_PROJECT` if it is set, and run `llmtool project list` to see the registered keys and their status. A usable project shows `OK`. If the key still cannot be read or is ambiguous, ask the user which key it is.
- **Issue number** — read it from the user's wish, the Issue link, or the project's open Issues on GitHub. Ask the user only if none gives a number. It must be a positive integer (`TASK_ISSUE_INVALID` otherwise).
- **Allowed Worker** — read `<home>/.config/llmtool/worker-dispatch.json` (see [worker-dispatch.json](./optional-user-settings.md#worker-dispatchjson-which-workers-may-run)). Only a row with `"dispatch": "ALLOWED"` may run; in an installed copy `gw-agent` can only be `PAUSED`. If no Worker is allowed, stop and tell the user: allowing one is the user's decision. If more than one is allowed and the choice is not clear, ask the user which one to use.
- **Whether a review is needed** — read `<home>/.config/llmtool/formal-review.json` (see [formal-review.json](./optional-user-settings.md#formal-reviewjson-whether-a-pull-request-needs-a-formal-review)). If the file is absent or does not say `"formal_review": "not_required"`, a formal review is required. With `not_required`, the formal review is skipped, but a security review is still needed in the cases in [Review](./a13-first-project-task.md#9-review-as-far-as-the-machine-setting-asks-for-one).

Do not ask the user to paste settings, passwords, or keys. If the user must sign in, grant consent, register or remove a project, change a file under `.config/llmtool`, or decide spending, that belongs to the user (see section 5).

## 2. Turn the wish into a Task file

Turn the user's wish into a short, concrete goal, one or more acceptance items, and the project files the Developer may read and may write. Say back to the user in one or two sentences what you understood and will do before starting. Do not start while the understanding is unclear.

Write the Task file (`task-spec.json`) as one strict JSON object with exactly `request` and `response` (`task_submission_cli.py` `_read_pm_record_input`). `response` is a JSON-encoded string with `schema_version` (`1`), `summary`, and `developer_assignment` (`route`, `risk` `"LOW"`, `goal`, `acceptance` with 1 to 16 non-empty strings). The shape and an example are in [Section 3](./a13-first-project-task.md#3-write-the-file-for-the-task).

- Put the goal and acceptance in the Task file; the read and write paths are chosen with them and go on the `llmtool task delegate` command under Start the Developer below, not in this JSON.
- Make `summary` one short sentence: it becomes the title of the pull request (`task_advance.py` `_publication_text`).
- Do not put credentials, private paths, accounts, hosts, or private data in the Task file.

## 3. The steps, one at a time

Each step gives the answer that means go on. Run one step at a time; before each real advance, use `--plan`.

1. **Record the Task** — [Section 4](./a13-first-project-task.md#4-record-the-task). Run `llmtool task record-pm` from the PM session with `LLMTOOL_PROJECT` set. **Go on when** it exits `0` and prints one JSON object with `task_id` (32 hex characters), `"state":"PM_RESPONDED"`, `"issue":<issue-number>`, and `"pm_assignment"`. Record a Task once: a second `record-pm` for the same Issue makes a second Task. `llmtool` and the AI programs are on the PM session `PATH`. `record-pm` finds the session only under the `CLAUDE_CONFIG_DIR` folder and in the directory where the session started; on `Claude Code PM session was not found for this directory`, run from that directory with `CLAUDE_CONFIG_DIR` set, or pass `--pm-session-id` and `--pm-cwd`.
2. **Fetch the project's main branch** — [Section 5](./a13-first-project-task.md#5-fetch-the-main-branch-of-the-project). **Go on when** the fetch exits `0` and `origin/main` is a 40-character commit SHA (`<main-commit>`). A private repository needs the AI sign-in, which plain `git fetch` does not have; the command that worked is `GH_CONFIG_DIR="$HOME/.config/gh-ai" git -c credential.helper= -c 'credential.helper=!gh auth git-credential' fetch origin main` (also in Section 5).
3. **Create the worktree** — [Section 6](./a13-first-project-task.md#6-create-the-worktree-with-llmtool-project-worktree). **Go on when** `llmtool project worktree` exits `0` and prints one line beginning `D6_PROJECT_WORKTREE_READY` with `root=<worktree-root>`, `task_id=<worktree-name>`, and `project=<project-key>`. Change into `<worktree-root>` for the next step.
4. **Start the Developer** — [Section 7](./a13-first-project-task.md#7-start-the-developer-from-inside-the-new-worktree). Run `llmtool task delegate` with `--mode direct` from inside `<worktree-root>`, with `LLMTOOL_PROJECT` set. **Go on when** the JSON shows the Developer state `"DEVELOPER_RESPONDED"`. If `llmtool task delegate --background` is used for direct Codex or OpenCode, `"DEVELOPER_DISPATCHING"` means it started; wait for the result. A direct run can end with exit status `1` although its state is `DEVELOPER_RESPONDED` (see section 4); the Task goes on.
5. **Plan and advance** — [Section 8](./a13-first-project-task.md#8-check-what-comes-next-with---plan-and-advance-step-by-step). Before each real step run `llmtool task advance <task-id> --plan`. **Go on when** the plan prints JSON with `"plan":true`, `"advisory":true`, `"step"`, and `"codes"`; then run the same command without `--plan`. The first real advance publishes the change: **go on when** its JSON has `"pr":<pr-number>` and `"head":"<head-sha>"`. If the answer is a refusal or carries a code you do not know, use section 4.
6. **Review** — [Section 9](./a13-first-project-task.md#9-review-as-far-as-the-machine-setting-asks-for-one). If a formal review is required, `llmtool task advance <task-id>` dispatches it (`"step":"DISPATCH_REVIEW"`) and waits. **Go on when** a formal review `PASS` exists for the exact head, or no formal review is required. On `SECURITY_REVIEW_REQUIRED`, nothing was merged: start the security review with the complete command in `message` (version 91 or later), then advance again. A merge waits for a security `PASS` at the exact commit that is merged. After a review `FAIL`, the next advance starts one repair (`"step":"REPAIR_REVIEW"`); on a second `FAIL` it refuses with `PROJECT_REPAIR_CHAIN_UNSUPPORTED`, so nothing was merged: stop and tell the user.
7. **Merge** — [Section 10](./a13-first-project-task.md#10-merge). Check with `--plan` first: **go on when** it says `"step":"PROJECT_MERGED"`. Then run `llmtool task advance <task-id>` without `--plan` or `--merge`. **Go on when** the JSON has `"step":"PROJECT_MERGED"`, `"next":"PROJECT_MERGE_DONE"`, and `"result"` with `"pr"`, `"head"`, and `"merge_sha"`. This is the merged pull request.
8. **End the Task and its worktree** — [Section 11](./a13-first-project-task.md#11-end-the-task-and-its-worktree). After the merge, fetch `origin` in `<project-checkout>`, run `llmtool task worktree-second-look <task-id>` as a dry run, then again with `--execute`. **Done when** the JSON lists `<worktree-name>` under `"deleted"`, or reports `"already_gone"`. `"kept"` with a reason names a hold to resolve first, then run `--execute` again; a `"kept"` worktree is not finished cleanup.

## 4. What an AI gets wrong most easily

- **An exit status `1` that is not a failed Developer run.** In a project, a direct `llmtool task delegate --mode direct` run can end with exit status `1` and `PROJECT_TESTS_NOT_WIRED` in `missing_gates` while its state is `DEVELOPER_RESPONDED` (`task_submission_cli.py` `run_task_direct_result_event`). The result was collected; the Task goes on with `llmtool task advance <task-id>`.
- **Long steps.** A Developer run and a review can take long. Start those commands in the background of your session, read their answer when they end, and do not close the session while they run.
- **The pull request title.** The Task's `summary` becomes the pull request title, so keep it to one short sentence.
- **GitHub checks.** A GitHub check counts only when a `push` event started its run at the exact pushed head; a `pull_request` run does not count, however green ([a13-github-checks.md](./a13-github-checks.md)). In a project with a GitHub check, wait after publish until the `push` run at the published head passes, then start the review; a review on a head whose check cannot count is spent for nothing.
- **One step at a time, and no guessing.** Do one step at a time and read its answer before choosing the next. When an answer is not known, look up every refusing code in [Project refusal codes](./a13-project-refusals.md). If the code is not there, stop and tell the user, keeping the code and the command. Do not guess, retry differently, edit llmtool records, or change a file or option to get around a refusal.
- **Stops that are not failures.** `DEVELOPER_RESPONDED` with exit status `1` as above, and `DEVELOPER_DISPATCHING` after a detached start, are not failures. `PROJECT_MERGE_FOUND` is not a refusal: it means the pull request was already merged, and a following advance answers `PROJECT_MERGE_DONE`. `PROJECT_REVIEW_PENDING` means wait while the review program still runs; when the PM knows it was cut off, for example its session or terminal was closed, it uses the command for the next version that the `message` of `llmtool task advance <task-id>` gives. `REQUIRED_CHECK_PENDING` means wait, then advance again.

## 5. What only the user does or decides

Only the user signs in to the AI programs and to GitHub, grants or revokes external-write consent at a terminal, registers, updates, or removes a project, decides on or edits settings files under `.config/llmtool`, decides spending, and decides to drop a Task.

- The PM never asks for a password, token, or key in the chat, and never reads sign-in data.
- The PM never changes a setting, file, record, permission, or consent to get past a refusal. If the user must change a setting or decide, stop and explain what is needed.
- The PM never pushes, opens a pull request, or merges directly on GitHub, and never edits llmtool's Task, worktree, trust, check, review, or consent records by hand. All writes go through the `llmtool` commands in this page and the linked guide.
- The PM uses no force operation: no force-push, no force-update, and no bypass of branch protection or other checks.
- Dropping a Task is the user's decision. Do not run `llmtool task drop` unless the user has decided to drop the Task.

## 6. How to talk to the user

Talk in the user's language. Give the result first, then what it means and what happens next. Never give a refusal code without a plain explanation of what stopped and what the user or the next step can do. Ask one question at a time, and only when the work cannot go on without the answer. Keep the session open while a long step runs, and when you stop, say what happened and what is left.
