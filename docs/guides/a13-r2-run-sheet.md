# A13.7 R2 Run Sheet: several AIs, remote Developer host, GitHub checks, second project

**Procedure only. This sheet allows no run, install, pack, external repository write or publication by itself, no run with this sheet is recorded yet, and R1 must be completed first.** It follows R2 of the [A13.7 acceptance plan](../design/a13-7-acceptance-plan-draft.md#r2--several-ais-remote-developer-host-github-checks-second-project) and uses [the run evidence check guide](./a13-run-evidence-check.md). Read files decide only what they show; anything else is marked **UNKNOWN**. Steps that need a person at a terminal are marked **Person at a terminal**. What is refused on this Task's source is marked **WAITING** and no run is claimed for it.

## Prepared before the start

- **R1 completed first:** R2 runs alongside R1's already registered project (`<first-project-key>`), using the same clean user home `<home>` and the same GitHub AI account.
- **Second project:** a new small private repository made only for R2, authorized for registering, publishing and merging by the Owner's 2026-12-23 answers after the PM confirms its name, place and push/merge rights with the Owner before creation. The real repository name is not written here; use `<second-repo>` in records.
- **Shared GitHub sign-in:** both projects use the same GitHub account (`<home>/.config/llmtool/owner-anchors.json` with mode `0600` and `<home>/.config/gh-ai` signed in via `GH_CONFIG_DIR="$HOME/.config/gh-ai" gh auth login`, **Person at a terminal**).
- **Several AIs and remote Developer hosts:** AI CLIs (`claude`, `opencode`, `agy`, `codex`) on `PATH` and signed in by the **Person at a terminal** on each machine where they run ([AI program sign-in](./ai-program-sign-in.md)); a remote Developer host with two places (`remote-a-1`, `remote-a-2`) and a second host (`remote-b`).
- **Remote-host status on this Task's source (checked in `tools/llmtool/llmtool/task_submission_cli.py`):**
  - `claude` and `opencode` refuse any project Task when a remote host is named in `places.json` / `deployment.json` with `PROJECT_DEVELOPER_ROUTE_UNSUPPORTED` (`_refuse_project_remote_claude_at_delegate`, `_refuse_project_remote_claude`, `_refuse_project_remote_opencode_at_delegate`).
  - `agy` (`run_task_agy_delegate`), `codex` (`run_task_codex_delegate`) and `gw-agent` (`run_task_gw_agent_delegate`) run locally only and have no remote Developer host runner in `task_submission_cli.py` (`gw-agent` also remains `PAUSED` in version 1).
  - Therefore, **no project Task may run on a remote Developer host on this Task's source**, and the remote-Developer-host execution parts below are marked **WAITING**.

### Prepared setup input (`user-config-r2.json`, synthetic values only)

Accepted by `user_config_plan.py` (`INPUT_DECLARATION`, `_check_document`), `user_config_places_plan.py` (`plan_extra_files`), `place_catalogue.py` (`check_planned_catalogue`), and `deployment_setting.py` (`check_planned_deployment`). This configures `agy`, `claude` and `opencode`, all five Reviewer and Debug roles, a `places.json` with a local place (`local-mac`), one remote host (`remote-a.example`) having **two places** (`remote-a-1`, `remote-a-2`), and a **second host** (`remote-b.example`, place `remote-b`), plus `deployment.json`:

```json
{
  "schema_version": 1,
  "repository": {
    "slug": "example-org/example-repo",
    "dispatch_issue": 1,
    "dispatch_evidence_pr": 2
  },
  "policy": {
    "evidence_ref": "https://github.com/example-org/example-repo/issues/1#issuecomment-1",
    "decided_at": "2026-12-19"
  },
  "developer_routes": {
    "agy": {
      "default_model": "gemini-2.5-pro",
      "default_effort": "low"
    },
    "claude": {
      "default_model": "claude-example",
      "default_effort": "medium"
    },
    "opencode": {
      "default_model": "example-provider/claude-example",
      "default_effort": "medium"
    }
  },
  "roles": {
    "codex-reviewer": {
      "default_model": "gpt-example"
    },
    "claude-reviewer": {
      "default_model": "claude-example"
    },
    "agy-reviewer": {
      "default_model": "claude-example"
    },
    "codex-debug": {
      "default_model": "gpt-example"
    },
    "claude-debug": {
      "default_model": "claude-example"
    }
  },
  "places": {
    "places": [
      {
        "id": "local-mac",
        "kind": "local",
        "capacity": 1,
        "routes": {
          "agy": {
            "executable": "/usr/local/bin/agy",
            "signin": "/path/to/private/agy-home",
            "confinement": "place"
          },
          "claude": {
            "executable": "/usr/local/bin/claude",
            "signin": "/path/to/private/claude-config",
            "confinement": "place"
          },
          "opencode": {
            "executable": "/usr/local/bin/opencode",
            "signin": "/path/to/private/data/opencode",
            "confinement": "place"
          },
          "codex": {
            "executable": "/usr/local/bin/codex",
            "signin": "/path/to/private/codex-config",
            "confinement": "place"
          }
        }
      },
      {
        "id": "remote-a-1",
        "kind": "ssh",
        "host": "remote-a.example",
        "user": "example-user",
        "repo_path": "/srv/example/repo-1",
        "python": "/usr/bin/python3",
        "capacity": 1,
        "routes": {
          "claude": {
            "executable": "/usr/local/bin/claude",
            "signin": "/srv/example/claude-config-1",
            "confinement": "place"
          },
          "opencode": {
            "executable": "/usr/local/bin/opencode",
            "signin": "/srv/example/slot-1/opencode",
            "confinement": "place"
          }
        }
      },
      {
        "id": "remote-a-2",
        "kind": "ssh",
        "host": "remote-a.example",
        "user": "example-user",
        "repo_path": "/srv/example/repo-2",
        "python": "/usr/bin/python3",
        "capacity": 1,
        "routes": {
          "claude": {
            "executable": "/usr/local/bin/claude",
            "signin": "/srv/example/claude-config-2",
            "confinement": "place"
          },
          "opencode": {
            "executable": "/srv/example/slot-2/opencode",
            "signin": "/srv/example/slot-2/opencode",
            "confinement": "place"
          }
        }
      },
      {
        "id": "remote-b",
        "kind": "ssh",
        "host": "remote-b.example",
        "user": "example-user",
        "repo_path": "/srv/example/repo-b",
        "python": "/usr/bin/python3",
        "capacity": 1,
        "routes": {
          "claude": {
            "executable": "/usr/local/bin/claude",
            "signin": "/srv/example/claude-config-b",
            "confinement": "place"
          },
          "opencode": {
            "executable": "/usr/local/bin/opencode",
            "signin": "/srv/example/slot-b/opencode",
            "confinement": "place"
          }
        }
      }
    ]
  },
  "deployment": {
    "roles": {
      "claude-developer": {
        "places": ["remote-a-1", "remote-a-2"],
        "overflow": "remote-b",
        "commands": {
          "remote-a-1": "on",
          "remote-a-2": "on",
          "remote-b": "on"
        },
        "command_network_accepted": ["remote-a-1", "remote-a-2", "remote-b"]
      },
      "opencode-developer": {
        "places": ["remote-a-1", "remote-a-2"],
        "overflow": "remote-b",
        "commands": {
          "remote-a-1": "on",
          "remote-a-2": "on",
          "remote-b": "on"
        },
        "command_network_accepted": ["remote-a-1", "remote-a-2", "remote-b"]
      },
      "agy-developer": {
        "places": ["local-mac"]
      },
      "codex-developer": {
        "places": ["local-mac"]
      }
    },
    "tests": {}
  }
}
```

### Prepared second-project config (`project-config-r2.json`, synthetic values only)

Accepted by `project_register_plan.py` (`CONFIG_FIELDS`, `build_register_plan`), `project_trust_schema.py` (`validate_project_trust`), and `project_checks.py` (`validate_project_checks`, `_covered_github_checks`). Put this file outside `canonical_root` and `workspace_root` with mode `0600`. The three root directories must already exist and be owned by you (`0700`, non-symlink), with `tasks_root` a strict child of `workspace_root` and disjoint from R1's project roots:

```json
{
  "canonical_root": "/path/to/second-repo",
  "workspace_root": "/path/to/second-workspace",
  "tasks_root": "/path/to/second-workspace/tasks",
  "repository": {
    "slug": "example-org/example-second-repo",
    "allowed_origins": [
      "git@github.com:example-org/example-second-repo.git",
      "https://github.com/example-org/example-second-repo.git"
    ]
  },
  "target_branch": "main",
  "github_identity": {
    "login": "example-ai",
    "user_id": 123456
  },
  "permissions": {
    "worktree_write": true,
    "branch_push": true,
    "pull_request_write": true,
    "issue_write": false,
    "merge": true
  },
  "ci_trust": {
    "mode": "github-hosted",
    "github_actions_app_id": 15368,
    "workflows": [
      {
        "path": ".github/workflows/ci.yml",
        "name": "CI",
        "runner_names": null,
        "runner_labels": ["ubuntu-latest"],
        "code_check": "example-github-check",
        "docs_check": null
      }
    ],
    "not_run_checks": []
  },
  "checks": [
    {
      "name": "example-github-check",
      "mode": "github",
      "github_check": "example-github-check",
      "required": true
    }
  ],
  "tools": {
    "git": null,
    "gh_path": null,
    "lsof": null
  },
  "data_class": "INTERNAL",
  "allowed_providers": ["claude", "opencode", "agy"]
}
```

**What the second repository needs for the GitHub check (`project_checks.py` `_covered_github_checks`):**

- A GitHub Actions workflow file at `.github/workflows/ci.yml` on `main` (matching `ci_trust.workflows[0].path`).
- The workflow runs via GitHub Actions (`github_actions_app_id: 15368`) on a GitHub-hosted runner matching `runner_labels` (`ubuntu-latest`), triggers on `pull_request` for the exact PR head, and reports a check run named `example-github-check` (matching `ci_trust.workflows[0].code_check` and `checks[0].github_check`).
- An open Issue `<issue-number>` with the same Issue number in both R1's repository and the second repository.

---

## Steps in order

### Step 1 — Configure several AIs, remote Developer hosts/places and GitHub test back end

**Person at a terminal:** sign in to each AI program on the machine/host where it runs ([AI program sign-in](./ai-program-sign-in.md)), and confirm `<home>/.config/gh-ai` is signed in.

```sh
llmtool setup --plan --user-config user-config-r2.json
llmtool setup --apply --plan-digest <digest> --user-config user-config-r2.json
llmtool doctor
llmtool roles
```

- **Expected answers:**
  - `setup --plan` exits `0` with `appliable=yes` and `plan_digest=<digest>` (validating `places.json` and `deployment.json` with no writes).
  - `setup --apply` exits `0` with `step=user_config result=applied` (and any requested `data_directories` step applied). All Workers in `worker-dispatch.json` remain `PAUSED` until the user explicitly enables own Workers in local settings.
  - `llmtool doctor` exits `0` with `overall=ready` (when prerequisites are met), `GITHUB_IDENTITY_OK`, `GH_AUTH_OK`, and `remote_claude_cli=...` / `remote_opencode_cli=...` host lines (read-only).
  - `llmtool roles` prints one tab-separated line per role; `agy-developer`, `claude-developer`, and all five Reviewer/Debug roles resolve (`gw-agent-developer` still prints `ERROR	ROUTE_CONFIG_INVALID` when no `gw-agent` route is configured, so `llmtool roles` exits `1` unless all roles resolve).
- **Record:** commands, exit statuses, non-secret `step=...`, `readiness=...`, `remote_*_cli=...`, and role lines (redact any private paths or account names).

### Step 2 — Register the second project and list both projects

```sh
llmtool project register <second-project-key> --plan --config project-config-r2.json
llmtool project register <second-project-key> --apply --config project-config-r2.json --plan-digest <digest>
```

**Person at a terminal (interactive consent prompt):**

```sh
llmtool consent grant <second-project-key> --operation branch_push --operation pull_request_write --operation merge
llmtool consent show <second-project-key>
```

Then list both projects:

```sh
llmtool project list
```

- **Expected answers:**
  - `project register --plan` exits `0` with `plan_digest=<digest>` without writing; `--apply` exits `0` and prints `project <second-project-key> registered`.
  - `consent grant` asks to type `yes <second-project-key>` exactly and prints `Consent recorded for project <second-project-key>.`; `consent show` prints `state: in force`.
  - `llmtool project list` exits `0` and shows both `<first-project-key> OK ...` and `<second-project-key> OK data_class=INTERNAL providers=claude,opencode,agy` in separate non-overlapping folders.
- **Record:** commands, exit statuses, non-secret registration/consent lines, and `llmtool project list` output.

### Step 3 — Start Tasks on both projects concurrently with equal Issue and branch numbers

Run each project in its own process with `LLMTOOL_PROJECT` set to that project's key. Start the second Task **before the first Task is merged**, using the **same `<issue-number>`** and **same `<branch-name>`**, and distinct worktree names `<worktree-1>` and `<worktree-2>`.

**First project (`<first-project-key>`):**

```sh
LLMTOOL_PROJECT=<first-project-key> llmtool task record-pm --stdin-json --issue <issue-number> --pm-session-id <pm-session-id> < <spec-file-1>
git -C <first-canonical-root> fetch origin main
LLMTOOL_PROJECT=<first-project-key> llmtool project worktree <first-project-key> --name <worktree-1> --route <developer-route-1> --branch <branch-name> --base-sha <first-main-sha>
```

From inside `<worktree-1>`:

```sh
LLMTOOL_PROJECT=<first-project-key> llmtool task delegate <first-task-id> --provider <developer-route-1> --mode direct --pm-session <pm-session-id> --selection-source PM --executor-task <worktree-1> --read-path <path-1> --write-path <path-1> --acceptance "<acceptance-1>" --egress-basis "<egress-basis-1>"
```

**Second project (`<second-project-key>`, started before `<first-task-id>` merges):**

```sh
LLMTOOL_PROJECT=<second-project-key> llmtool task record-pm --stdin-json --issue <issue-number> --pm-session-id <pm-session-id> < <spec-file-2>
git -C <second-canonical-root> fetch origin main
LLMTOOL_PROJECT=<second-project-key> llmtool project worktree <second-project-key> --name <worktree-2> --route <developer-route-2> --branch <branch-name> --base-sha <second-main-sha>
```

From inside `<worktree-2>`:

```sh
LLMTOOL_PROJECT=<second-project-key> llmtool task delegate <second-task-id> --provider <developer-route-2> --mode direct --pm-session <pm-session-id> --selection-source PM --executor-task <worktree-2> --read-path <path-2> --write-path <path-2> --acceptance "<acceptance-2>" --egress-basis "<egress-basis-2>"
```

- **Expected answers:**
  - `task record-pm` returns `<first-task-id>` and `<second-task-id>` respectively, each bound to its own `project_id` and `<issue-number>`.
  - `project worktree` prints `D6_PROJECT_WORKTREE_READY ...` for each project under its own `tasks_root` with no collision on `<branch-name>` or `<issue-number>`.
  - **WAITING (remote Developer host):** on this Task's source (`task_submission_cli.py`), `task delegate` for a project Task with a remote `claude` or `opencode` host in `places.json` / `deployment.json` refuses with `PROJECT_DEVELOPER_ROUTE_UNSUPPORTED`, and `agy` / `codex` / `gw-agent` have no remote Developer host runner. Mark remote-host Developer execution as **WAITING** and claim no remote run.
- **How to see that nothing of one project is in the other:**
  - `llmtool project list` shows distinct keys and non-overlapping `canonical_root`, `workspace_root`, and `tasks_root` folders.
  - `LLMTOOL_PROJECT=<first-project-key> llmtool task show <first-task-id>` and `LLMTOOL_PROJECT=<second-project-key> llmtool task show <second-task-id>` show distinct `project_id`, `executor_task_id`, `root`, and `common_dir`.
  - `git -C <worktree-1> status` / `git -C <worktree-1> diff <first-main-sha>` and `git -C <worktree-2> status` / `git -C <worktree-2> diff <second-main-sha>` contain only each project's own files and commits.
- **Record:** both Task IDs, equal `<issue-number>` and `<branch-name>`, worktree readiness lines, and the **WAITING** status for remote Developer execution.

### Step 4 — Try cross-project, full-host and missing-review refusals once

1. **Wrong project for a Task (cross-project refusal):**

   ```sh
   LLMTOOL_PROJECT=<second-project-key> llmtool task advance <first-task-id> --plan
   ```

   - **Expected answer:** refuses with `PROJECT_MODE_MISMATCH` (`task_advance.py` `_project_mode`; note that [the two-project guide](./a13-3-two-project-run.md) and [the acceptance plan](../design/a13-7-acceptance-plan-draft.md) named `PROJECT_CONTEXT_MISMATCH`, while this Task's source refuses `PROJECT_MODE_MISMATCH`) and writes nothing.
   - **What to look at after it:** `LLMTOOL_PROJECT=<first-project-key> llmtool task show <first-task-id>` confirms the Task state, `published_pr`, and `merge_attempt` did not change.

2. **Host that is full or cannot be reached (WAITING):**

   - **How a full host is brought about on purpose without harm to other work on that host:** configure the test place in `places.json` with `"capacity": 1` and occupy its single slot with one active test run (or place a host hold) while `deployment.json` has no `overflow` to `local` (so no silent fallback occurs); for an unreachable host, configure an `ssh` place with an unreachable host name (for example `unreachable.invalid`).
   - **Expected answer:** **WAITING** — on this Task's source, `task delegate` refuses a project Task on any remote `claude` or `opencode` host beforehand with `PROJECT_DEVELOPER_ROUTE_UNSUPPORTED` (`task_submission_cli.py`), and the exact remote full/unreachable refusal code is **UNKNOWN** in the read files. No run is claimed.
   - **What to look at after it:** confirm no fallback run started on `local-mac` and the Task's `developer` state remains unchanged.

3. **Missing formal review (when enabled):**

   With formal review enabled (`formal-review.json` not set to `{"formal_review": "not_required"}`), advance a published PR before a formal review PASS is recorded and verified on the PR:

   ```sh
   LLMTOOL_PROJECT=<second-project-key> llmtool task advance <second-task-id>
   ```

   - **Expected answer:** refuses automatic merge with `FORMAL_PASS_MISSING` (or `PROJECT_REVIEW_POST_UNVERIFIED` if a local PASS exists whose posted verdict comment on the PR could not be verified) and merges nothing.
   - **What to look at after it:** `LLMTOOL_PROJECT=<second-project-key> llmtool task show <second-task-id>` shows no `merge_attempt` with `state: MERGED`, and the PR remains open until the formal review PASS is completed and verified.

- **Record:** each command, exit status, observed refusal code (`PROJECT_MODE_MISMATCH`, `FORMAL_PASS_MISSING` / `PROJECT_REVIEW_POST_UNVERIFIED`), post-refusal `task show` check, and **WAITING** for the remote full/unreachable host refusal.

### Step 5 — Complete both PRs to merge with GitHub checks

In each project's own process, advance each Task through publish, formal review (when enabled), GitHub check verification, and merge:

```sh
LLMTOOL_PROJECT=<first-project-key> llmtool task advance <first-task-id>
LLMTOOL_PROJECT=<second-project-key> llmtool task advance <second-task-id>
```

*(Repeat `task advance` for each Task after each step completes.)*

- **Expected answers:**
  - Exact-head GitHub checks (`example-github-check`) are read at merge and pass.
  - Each Task advances to `step=PROJECT_MERGED` and `next=PROJECT_MERGE_DONE`.
  - Inspecting both PRs and merged commits confirms nothing of `<first-project-key>` appears in `<second-project-key>` or vice versa.
- **Record:** both PR numbers, both merge commit SHAs, GitHub check pass outcome, cross-project isolation check, and start/end times.

### Step 6 — Take the second project off the list (`project unregister`), including unfinished-Task refusal

1. **Try taking the project off the list while a Task of it is unfinished (tried once before Step 5 finishes `<second-task-id>`):**

   ```sh
   llmtool project unregister <second-project-key> --plan
   ```

   - **Expected answer:** exits `1`, prints `llmtool: PROJECT_TASKS_UNFINISHED unfinished_tasks=<N>`, and writes nothing (`project_cli.py` `run_project_unregister`).
   - **What to look at after it:** `llmtool project list` still shows `<second-project-key>`. Finish/merge all Tasks of `<second-project-key>` before repeating.

2. **Take the second project off the list (last step, after all Tasks of `<second-project-key>` are finished):**

   ```sh
   llmtool project unregister <second-project-key> --plan
   llmtool project unregister <second-project-key> --apply --plan-digest <digest>
   llmtool project list
   ```

   - **Expected answers:**
     - `--plan` exits `0`, prints the removal plan and `plan_digest=<digest>`, and writes nothing.
     - `--apply --plan-digest <digest>` exits `0` and prints `project <second-project-key> unregistered`.
     - `llmtool project list` no longer lists `<second-project-key>` (and still lists `<first-project-key>`).
   - **What to look at after it:** `<home>/.config/llmtool/projects/<second-project-key>/`, Task records, worktrees, and repository remain on disk; only `<second-project-key>`'s entry in `registry.json` was removed.

- **Record:** commands, exit statuses, `PROJECT_TASKS_UNFINISHED` output, `project <second-project-key> unregistered` output, and `llmtool project list` after removal.

---

## Record

Write only placeholders, command names with private values redacted, exit statuses, named refusal/result lines, Task IDs, PR numbers, and merge commit SHAs. Never write sign-in data, a real account, host, repository or private path. **No run with this sheet is recorded yet**; fill this table only after a person actually runs the steps.

| Item / Step | Expected / Target | Recorded result |
| --- | --- | --- |
| Run metadata (`main` commit, platform, start/end times, `<first-project-key>`, `<second-project-key>`) | R1 completed first; same GitHub AI account; second repo confirmed with Owner | `NOT_RUN` |
| Step 1 — `setup --plan/--apply`, `doctor`, `roles`, sign-ins (Person at a terminal) | `setup` `result=applied`; `doctor` ready; `roles` resolved | `NOT_RUN` |
| Step 2 — `project register`, `consent grant/show` (Person at a terminal), `project list` | Both projects listed in separate non-overlapping folders | `NOT_RUN` |
| Step 3 — Concurrent Tasks (`<first-task-id>`, `<second-task-id>`) with equal `<issue-number>` & `<branch-name>` | Second Task started before first merged; no cross-project mixing | `NOT_RUN` |
| Step 3 — Remote Developer host execution (`claude` / `opencode` / `agy` / `codex`) | **WAITING** (`PROJECT_DEVELOPER_ROUTE_UNSUPPORTED` for project Tasks on remote `claude`/`opencode`; no remote runner for `agy`/`codex`/`gw-agent`) | `WAITING` |
| Step 4a — Cross-project refusal (`LLMTOOL_PROJECT=<second-project-key> task advance <first-task-id> --plan`) | `PROJECT_MODE_MISMATCH`; Task unchanged in `task show` | `NOT_RUN` |
| Step 4b — Full or unreachable host refusal (with `capacity: 1` / unreachable host, no local overflow) | **WAITING** (project Tasks on remote hosts refused beforehand; exact remote full/unreachable code **UNKNOWN**) | `WAITING` |
| Step 4c — Missing formal review refusal (when enabled) | `FORMAL_PASS_MISSING` / `PROJECT_REVIEW_POST_UNVERIFIED`; no merge | `NOT_RUN` |
| Step 5 — Complete both PRs to merge with GitHub checks | Exact-head GitHub checks pass; both PRs `PROJECT_MERGED` / `PROJECT_MERGE_DONE`; isolation verified | `NOT_RUN` |
| Step 6a — Unfinished-Task unregister refusal | `PROJECT_TASKS_UNFINISHED unfinished_tasks=<N>`; `<second-project-key>` still listed | `NOT_RUN` |
| Step 6b — Remove second project (`project unregister --plan/--apply`) | `project <second-project-key> unregistered`; absent from `project list`; files kept on disk | `NOT_RUN` |
