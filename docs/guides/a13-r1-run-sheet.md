# A13.7 R1 Run Sheet: Claude only, own machine, local checks, clean install

**Procedure only — this page allows no run by itself; run R1 was recorded on
2026-12-23 in [issue 2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985).** The run needs the clean supported machine, the authorized
repository and the logins that the [acceptance plan](../design/a13-7-acceptance-plan-draft.md)
(R1) names: a clean user account on macOS with Python 3.9+, Node.js/npm
and the `claude` CLI on `PATH`, an authorized external repository with the
GitHub sign-ins of the user and the AI account, and the Owner 2026-12-23
answers listed in the plan. Claude as Developer on the user's own machine
needs macOS because `write_boundary.py` `for_platform` has a write boundary
(`SandboxExecBoundary`) for that system only; on Linux it returns
`UnsupportedBoundary` and the start is refused with `BLOCKED_WRITE_ISOLATION`.
It follows [the clean-machine check guide](a13-4-clean-machine-check.md),
[the install guide draft](a13-install-guide-draft.md), [Running two projects at once](a13-3-two-project-run.md)
and [the run evidence check guide](a13-run-evidence-check.md). What the read
files do not show is marked **UNKNOWN**.

## 1. Prepared before the start

The five files below are complete synthetic examples with made-up names. Every
value is a placeholder for the run and no sign-in data is included. Each file
fits the function named beside it.

### 1a. Setup input file: `user-config.json`

One user, Claude only, own machine (`local` place) and local exact-head tests.
The input declaration always requires the `agy` route key, so it stays in the
file; `single_ai_mode: true`, the local place and the deployment select the
Claude route for this run, and `"formal_review": "not_required"` tells
`setup` to write `formal-review.json` so no formal review is required
(without `formal-review.json`, a formal review is required).

```json
{
  "schema_version": 1,
  "repository": {
    "slug": "example-org/example-repo",
    "dispatch_issue": 1,
    "dispatch_evidence_pr": 1
  },
  "policy": {
    "evidence_ref": "https://github.com/example-org/example-repo/issues/1",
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
    }
  },
  "single_ai_mode": true,
  "formal_review": "not_required",
  "places": {
    "places": [
      {
        "id": "local",
        "kind": "local",
        "capacity": 1,
        "routes": {
          "claude": {
            "executable": "/usr/local/bin/claude",
            "signin": "/srv/claude/account",
            "confinement": "place"
          }
        }
      }
    ]
  },
  "deployment": {
    "roles": {
      "claude-developer": {
        "places": ["local"]
      }
    },
    "tests": {
      "exact_head": ["local"],
      "local_risk_acknowledged": true
    }
  },
  "claude_account": {
    "config_dir": "/path/to/private/claude-config",
    "roles": ["claude-developer", "claude-reviewer"]
  }
}
```

Read by `tools/llmtool/llmtool/setup_cli.py` `_read_user_config_file` and
judged and planned by `tools/llmtool/llmtool/user_config_plan.py`
`build_user_config_plan`; the `places` and `deployment` sections are checked
by `tools/llmtool/llmtool/user_config_places_plan.py` `plan_extra_files`, and
the optional `claude_account` section is checked by
`tools/llmtool/llmtool/user_config_claude_plan.py` `check_section` (exists
since pull request 4989, merge `de7f43f6`). In `deployment.roles.claude-developer`,
there is no `commands` entry because on the user's own machine (`local`)
`llmtool` refuses a Claude Developer with commands turned on
(`deployment_setting.py` `command_ability` returns `PLACE_CANNOT_CONFINE_COMMANDS`);
without the entry Claude edits files, and `llmtool` itself runs the
project's checks. The `"executable"` path of `claude`
(`/usr/local/bin/claude`) is an example; `command -v claude` gives the real
one. The `config_dir` folder must
exist, be private (`chmod 700`), and be signed in before the plan, because the
plan refuses a missing or non-private folder with
`USER_CONFIG_PLAN_INPUT_INVALID`.

### 1b. Project file without a check: `project-no-check.json`

`checks: []` registers the project as `NOT_TESTED`.

```json
{
  "canonical_root": "/path/to/example-repo",
  "workspace_root": "/path/to/example-workspace",
  "tasks_root": "/path/to/example-workspace/tasks",
  "repository": {
    "slug": "example-org/example-repo",
    "allowed_origins": [
      "git@github.com:example-org/example-repo.git",
      "https://github.com/example-org/example-repo.git"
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
    "issue_write": true,
    "merge": true
  },
  "ci_trust": null,
  "checks": [],
  "tools": {
    "git": null,
    "gh_path": null,
    "lsof": null
  },
  "data_class": "INTERNAL",
  "allowed_providers": ["claude"]
}
```

Read by `tools/llmtool/llmtool/project_register_plan.py` `build_register_plan`
(`_read_config_bytes`, `_parse_config`), with `validate_project_trust` and
`validate_project_checks` below; `validate_project_checks` returns
`NOT_TESTED`.

### 1c. Project file with one local check that passes: `project-pass-check.json`

The local check runs `echo ok` and exits `0`.

```json
{
  "canonical_root": "/path/to/example-repo",
  "workspace_root": "/path/to/example-workspace",
  "tasks_root": "/path/to/example-workspace/tasks",
  "repository": {
    "slug": "example-org/example-repo",
    "allowed_origins": [
      "git@github.com:example-org/example-repo.git",
      "https://github.com/example-org/example-repo.git"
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
    "issue_write": true,
    "merge": true
  },
  "ci_trust": null,
  "checks": [
    {
      "name": "example-check",
      "mode": "local",
      "command": ["echo", "ok"]
    }
  ],
  "tools": {
    "git": null,
    "gh_path": null,
    "lsof": null
  },
  "data_class": "INTERNAL",
  "allowed_providers": ["claude"]
}
```

Read by `tools/llmtool/llmtool/project_register_plan.py` `build_register_plan`
(`_read_config_bytes`, `_parse_config`), with `validate_project_trust` and
`validate_project_checks`; `validate_project_checks` returns `CONFIGURED`.

### 1d. Project file with one local check that fails on purpose: `project-fail-check.json`

The local check runs `sh -c 'exit 1'` and exits non-zero on purpose.

```json
{
  "canonical_root": "/path/to/example-repo",
  "workspace_root": "/path/to/example-workspace",
  "tasks_root": "/path/to/example-workspace/tasks",
  "repository": {
    "slug": "example-org/example-repo",
    "allowed_origins": [
      "git@github.com:example-org/example-repo.git",
      "https://github.com/example-org/example-repo.git"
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
    "issue_write": true,
    "merge": true
  },
  "ci_trust": null,
  "checks": [
    {
      "name": "example-check",
      "mode": "local",
      "command": ["sh", "-c", "exit 1"]
    }
  ],
  "tools": {
    "git": null,
    "gh_path": null,
    "lsof": null
  },
  "data_class": "INTERNAL",
  "allowed_providers": ["claude"]
}
```

Read by `tools/llmtool/llmtool/project_register_plan.py` `build_register_plan`
(`_read_config_bytes`, `_parse_config`), with `validate_project_trust` and
`validate_project_checks`; `validate_project_checks` returns `CONFIGURED`.

All three project files 1b, 1c and 1d are validated by
`tools/llmtool/llmtool/project_trust_schema.py` `validate_project_trust` and
`tools/llmtool/llmtool/project_checks.py` `validate_project_checks`. The three
folders named in `canonical_root`, `workspace_root` and `tasks_root` must exist
on disk as the install guide describes. For `project update` in Step 6, use a
separate file that names only `checks` (and optionally `data_class`,
`allowed_providers` and `security_files`), copying those fields from the chosen example; any other
field is refused with `PLAN_CONFIG_INVALID`. In `tools`, `gh_path` stays `null`:
`llmtool` then looks for `gh` in its fixed list (`project_observers.py`
`make_github_user_reader`), and a folder that another account owns or that a
group may write to is refused with `TRUST_TOOL_INVALID` (`trust.py`
`_validate_tools`, `_safe_tool_directory`).

### 1e. Per-user config file: `config.yaml`

Claude as Developer needs `<home>/.config/llmtool/config.yaml` with an account
of the kind `claude`, an own private folder (`chmod 700`) named as an absolute
path in `config_dir`, and the role `claude-developer` naming that account;
without them, starting Claude as Developer is refused with
`claude-developer config_dir is unavailable or invalid`
(`task_submission_cli.py` `_claude_developer_profile`, `role_config.py`
`resolve_role`), and an invalid or non-private folder is refused with
`ROLE_ACCOUNT_DIR_INVALID` (`role_config.py` `_validate_account_dir`).

Run the four commands below before Step 2 to make the folder and sign in,
using the commands described in [AI program sign-in](ai-program-sign-in.md)
and [pm-remote-claude-account.md](pm-remote-claude-account.md). You sign in
personally; no sign-in data goes into a file of `llmtool` or into a report, and
`llmtool doctor` does not look at the sign-in of `claude` on your own machine
(`doctor.py` `_check_agent_clis`, `_check_provider_probe`,
`remote_claude_line`):

```sh
mkdir -p /path/to/private/claude-config
chmod 700 /path/to/private/claude-config
CLAUDE_CONFIG_DIR=/path/to/private/claude-config claude auth login
CLAUDE_CONFIG_DIR=/path/to/private/claude-config claude auth status
```

`claude auth status` must exit `0` and report `loggedIn` `true`.

`llmtool setup` writes `config.yaml` from `claude_account`
(`user_config_claude_plan.py` `planned_document`, `user_config_codex_plan.py`
`plan_config_file`) when `config.yaml` is absent. `setup` does not make the
folder, does not sign in, and does not look inside
(`user_config_claude_plan.py` `check_section`). A `config.yaml` that is
already there is never changed: it is kept when it fits
(`user_config_claude_plan.py` `matches`), and otherwise the plan refuses with
`USER_CONFIG_PLAN_CLAUDE_ENTRY_BY_HAND` and the entry is made by hand as the
example below shows (naming the same folder as an absolute path):

```yaml
accounts:
  example-claude:
    kind: claude
    config_dir: /path/to/private/claude-config
roles:
  claude-developer:
    account: example-claude
```

Read by `tools/llmtool/llmtool/config.py` `_read_yaml` and
`tools/llmtool/llmtool/role_config.py` `validate_role_config` and
`resolve_role`.

## 2. The seven steps in order

### Before Step 1: a walk with stand-ins in the clean account

From a checkout of `llmtool`, in the account of the run and before anything of
`llmtool` is installed or set up there, run:

```sh
python3 tools/llmtool/scripts/installed_copy_walk.py --route claude --until-push --pyyaml-archive <pyyaml-archive> --pyyaml-sha256 <digest>
```

Use the same archive as Step 1. The script refuses an account that has
`llmtool` files (`WALK_ACCOUNT_HAS_LLMTOOL_FILES`, `installed_copy_walk.py`
`check_account`), uses stand-ins for the AI and for GitHub, needs no sign-in,
and takes away what it made (`installed_copy_walk.py` `Place.clean_up`). Exit
code `0` means only that the walk came to its end; the lines of the steps are
what is noted. Wanted there: `developer-start` `done` and `advance-until-push`
`done` with `PROJECT_PERMISSION_DENIED`, while `delivery-record` `refused` with
`PROJECT_TESTS_NOT_WIRED` is expected. A walk with this command ran on
2026-12-23 on macOS on an Intel Mac with these answers. The walk does not
push, opens no pull request, and does not replace the run.

Record: time (UTC) ________ | exit status ____ | developer-start line ________

### Step 1: Pack the npm artifact and install it in a clean user home

Guide: [clean-machine check guide](a13-4-clean-machine-check.md), "Step 1:
Pack the npm package locally and install from that file" (1a and 1b).

```sh
python3 tools/llmtool/npm/build_tree.py tools/llmtool <tree> --commit <commit>
cp tools/llmtool/npm/package.json tools/llmtool/npm/python_bootstrap.py <tree>/
cp -R tools/llmtool/npm/bin <tree>/bin
python3 tools/llmtool/npm/vendor_yaml.py <pyyaml-archive> --sha256 <digest> --vendor-dir <tree>/python/_vendor
python3 tools/llmtool/npm/pack_manifest.py <tree>
npm pack <tree>
npm install --global --prefix <home>/<prefix> ./davidcatcat-llmtool-<version>.tgz
export PATH="<home>/<prefix>/bin:$PATH"
llmtool --help
```

Must be seen: `pack_manifest.py` prints the artifact digest; every pack step
exits `0` and `npm pack` writes a local `.tgz`; `npm install --global
--prefix` installs without administrator rights; `llmtool --help` exits `0`
with no launcher refusal.

Record: time (UTC) ________ | exit status ____ | digest and answer ____________

### Step 2: Run first-run setup and check readiness and roles

Guide: [clean-machine check guide](a13-4-clean-machine-check.md), Steps 2, 3
and 5; [install guide draft](a13-install-guide-draft.md), "Step 4: Run
`llmtool doctor`", "Step 5: Run `llmtool setup`" and "Choose models and roles
after setup".

**Folder rights first.** On many Linux systems a new folder may be written
to by the user's group. llmtool refuses each existing folder between the home
and its own folders that the group or others may write to: `setup --plan`
shows the code `DATA_DIR_WRITABLE`, `setup --apply` shows only
`SETUP_CLI_PLAN_NOT_APPLIABLE`, and the registration of a project shows
`TRUST_ANCESTOR_INVALID`. Check the folders with:

```sh
ls -ld ~ ~/.config ~/.local ~/.local/state
```

A folder that does not exist yet is no problem. A folder whose rights show a
`w` for the group or for others is put right with `chmod go-w` and the name
of the folder, for example:

```sh
chmod go-w ~/.config
```

No other rights are changed, and a check of llmtool is never switched off.
The same facts stand in Step 2 of the [clean-machine check
guide](a13-4-clean-machine-check.md).

Record: time (UTC) ________ | folders changed, or none ____________

```sh
llmtool setup --plan --user-config user-config.json
llmtool setup --apply --plan-digest <digest> --user-config user-config.json
llmtool setup
llmtool doctor
llmtool roles
```

**Person at a terminal:** the guided `llmtool setup` form (Step 3 of the
clean-machine guide) needs standard input and output to be a terminal.
Without `formal-review.json` a formal review is required (`formal_review_setting.py`
`required`); for this run choose `not_required` in setup — either via
`"formal_review": "not_required"` in `user-config.json` (`user_config_plan.py`
`_plan_formal_review`) or by answering `no` to `Does a pull request need a
formal review? (yes/no)` in the guided form (`setup_guided.py`
`_ask_formal_review`) — so `setup` writes `formal-review.json`. Make the
private `config_dir` folder and sign in to Claude once before Step 2 (Section
1e); when `config.yaml` is absent, `setup` writes it from `claude_account`
without making the folder, signing in, or looking inside, and a `config.yaml`
that is already there is never changed (it is kept when it fits, and otherwise
the plan refuses with `USER_CONFIG_PLAN_CLAUDE_ENTRY_BY_HAND` and the entry is
made by hand as Section 1e shows).

Must be seen: `--plan` exits `0` with `appliable=yes` and a `plan_digest`;
`--apply` exits `0` and prints `step=user_config result=applied`; guided
`llmtool setup` at a terminal exits `0` and prints `step=... result=applied`;
all Workers start `PAUSED`; `llmtool doctor` and `llmtool roles` print their
expected readiness and role lines with no secrets or `config_dir` paths. Per
clean-machine guide Step 5b, `llmtool roles` can exit `1` for unconfigured
roles; record its exit status and lines.

Record: time (UTC) ________ | exit status ____ | plan digest and answer ____

### Step 3: Try setup and paused-dispatch refusals once

Guide: [clean-machine check guide](a13-4-clean-machine-check.md), "Step 6:
Check paused dispatch, blocked readiness, and interruption behavior" (6a and
6b).

```sh
llmtool setup --plan --user-config missing-file.json
llmtool setup --apply --plan-digest <digest> --user-config user-config.json
llmtool setup run < /dev/null
```

Must be seen: Workers default to `PAUSED`; the missing input refuses with
`SETUP_CLI_INPUT_INVALID`; a non-appliable plan refuses with
`SETUP_CLI_PLAN_NOT_APPLIABLE` and a mismatched digest refuses with
`SETUP_CLI_PLAN_DIGEST_MISMATCH`; the non-TTY guided run refuses with
`SETUP_GUIDED_TTY_REQUIRED`. Each refusal exits `1` and writes nothing. A bare
`llmtool setup` without a terminal exits `2` with the usage error, so use
`llmtool setup run` for the guided refusal.

Record: time (UTC) ________ | exit status ____ | refusal codes ____________

### Step 4: Configure GitHub logins, register the project and grant consent

Guide: [install guide draft](a13-install-guide-draft.md), "Set up your GitHub
logins and AI sign-in", "Step 6: Register a project" and "Step 7: Grant
consent interactively".

**Person at a terminal:** write `<home>/.config/llmtool/owner-anchors.json` by
hand and run `GH_CONFIG_DIR="$HOME/.config/gh-ai" gh auth login` as the
install guide describes; the sign-in is the user's own step. Do not record any
sign-in data. `llmtool consent grant <key> --operation branch_push --operation
pull_request_write --operation merge` is interactive too; type `yes <key>` at
the prompt.

```sh
llmtool doctor
llmtool project register <key> --plan --config project-no-check.json
llmtool project register <key> --apply --config project-no-check.json --plan-digest <digest>
llmtool consent grant <key> --operation branch_push --operation pull_request_write --operation merge
```

Must be seen: `llmtool doctor` reports `GITHUB_IDENTITY_OK`; `project register
--plan/--apply` exits `0`; `consent grant` records consent after typing
`yes <key>`.

Before Step 5, allow the Claude Worker (`claude-developer`) in
`<home>/.config/llmtool/worker-dispatch.json` (`ALLOWED` with `"decided_by":
"User"` and `"evidence": "local-setting"`, as [the refusal guide](a13-project-refusals.md)
section 6 describes), check `llmtool doctor`, and start the Claude Code PM
session in `<project-checkout>` with `CLAUDE_CONFIG_DIR` set ([Your first
project Task](a13-first-project-task.md)), because Step 5 needs both already.

Record: time (UTC) ________ | exit status ____ | answer and code ___________

### Step 5: Try a project without checks (`NOT_TESTED`) once

Guide: [install guide draft](a13-install-guide-draft.md), "First run when no
checks are configured (NOT_TESTED)"; [A13.2 gap](../design/a13-2-gap-on-main-2793.md),
"The four named rejections" and "Runs made and rulings, 2026-12-22".

Local checks run only in the publish (`project_check_step.py` `publish_checks`),
before the push, and their record belongs to that commit and to the project's
settings at that time (`project_merge_decision.py` `decide_project_task_merge`),
so a pull request that was published without checks cannot be carried on after
a change of the settings. Step 5 therefore uses a first Task (`<task-1>`) and
an Issue of its own (`<issue-1>`), and finishes before Step 6 changes the
settings.

With the Worker allowed and the Claude Code PM session already started, run
this first Task for `<key>` (registered from `project-no-check.json`) using
the Step 7 Task commands (`task record-pm`, `fetch`, `project worktree`,
`task delegate`, `task advance --plan`, and `task advance`):

```sh
LLMTOOL_PROJECT=<project-key> llmtool task advance <task-1>
```

Must be seen: the pull request publishes; `NOT_TESTED` is recorded with scope
and reason and is never `PASS`; automatic merge is refused with
`NOT_TESTED_AUTO_MERGE_FORBIDDEN` and nothing is merged. Where the machine
requires a formal review, the review comes first and the refusal follows its
`PASS`. No separate validation command exists or is needed.

When the pull request without checks is merged by hand on GitHub, run one
more `task advance` before the settings are changed in Step 6:

```sh
LLMTOOL_PROJECT=<project-key> llmtool task advance <task-1>
```

`task advance` notices the merged pull request (`task_advance.py`
`_advance_project_merge`, `_record_found_project_merge`) and finishes the Task:
it returns `step` `PROJECT_MERGE_FOUND`, `next` `PROJECT_MERGE_DONE`, `result`
with `pr`, `head`, `merge_sha`, and `"merge_found_on_github": true`, and the
message that the pull request is already merged on GitHub and `llmtool` found
the merge and did not make it (confirming no check and no review). Running
`llmtool task advance <task-1>` again returns `step` `PROJECT_MERGE_DONE`
(`task_advance.py` `_advance_step`).

Record: time (UTC) ________ | exit status ____ | refusal code and answer ____

### Step 6: Try a change of project settings and consent lapse once

Guide: [install guide draft](a13-install-guide-draft.md), "Changing a
registered project's settings" and "Step 7: Grant consent interactively".

Make `<update-file>` hold only the `checks` field copied from
`project-fail-check.json` (the check that fails on purpose; plus `data_class`,
`allowed_providers` or `security_files` if those are changed); `project update` refuses any
other field with `PLAN_CONFIG_INVALID`.

```sh
llmtool project update <key> --plan --config <update-file>
llmtool project update <key> --apply --config <update-file> --plan-digest <digest>
llmtool consent show <key>
llmtool consent grant <key> --operation branch_push --operation pull_request_write --operation merge
```

**Person at a terminal:** all three consent actions (`grant`, `show`,
`revoke`) are interactive and need a terminal; type `yes <key>` for the
re-grant.

Must be seen: `project update --plan/--apply` exits `0`, updates `checks`
(and `data_class`, `allowed_providers` or `security_files` if changed) and writes
`trust.previous.json`; `consent show` prints
`state: lapsed (the project trust file changed)`; `consent grant` re-grants
consent after typing `yes <key>`.

Record: time (UTC) ________ | exit status ____ | lapsed and answer ________

### Step 7: Run one real Issue to merged PR with local checks and one failed-check refusal

Guide: [Running two projects at once](a13-3-two-project-run.md), "The run"
(Task record, fetch, worktree, delegate, advance); [A13.2 gap](../design/a13-2-gap-on-main-2793.md),
section 2.

Step 7 uses a second Task (`<task-2>`) and another Issue (`<issue-2>`). The
Claude Worker is already `ALLOWED`; run the Task commands below from the
Claude Code session as [Your first project Task](a13-first-project-task.md)
says (`pm_caller.py` `resolve_caller_session` reads `CLAUDE_CODE_SESSION_ID`;
outside that session, pass `--pm-session <pm-session-id>`). The sign-ins are
made in a desktop login of that account, because the sign-in uses a browser and
the keychain.

```sh
LLMTOOL_PROJECT=<project-key> llmtool task record-pm --stdin-json --issue <issue-2> --pm-session-id <pm-session-id> < <spec-file>
git -C <project-checkout> fetch origin main
llmtool project worktree <project-key> --name <worktree-2> --route claude-developer --branch <branch-2> --base-sha <main-commit-of-the-project>
LLMTOOL_PROJECT=<project-key> llmtool task delegate <task-2> --provider claude --mode direct --pm-session <pm-session-id> --selection-source PM --executor-task <worktree-2> --read-path <path> --write-path <path> --acceptance "<text>" --egress-basis "<text>"
LLMTOOL_PROJECT=<project-key> llmtool task advance <task-2> --plan
LLMTOOL_PROJECT=<project-key> llmtool task advance <task-2>
```

First, with the failing check from `project-fail-check.json` (applied in Step
6), `llmtool task advance <task-2>` refuses in publish with
`PROJECT_CHECK_FAILED` (`DECISION_FAILED`), with nothing pushed. Next, update
`checks` to the passing check from `project-pass-check.json` with
`llmtool project update`, grant consent again with `llmtool consent grant`,
and run `llmtool task advance <task-2>` on the same second Task without a
repair, then finish the worktree:

```sh
LLMTOOL_PROJECT=<project-key> llmtool task advance <task-2>
git -C <project-checkout> fetch origin
LLMTOOL_PROJECT=<project-key> llmtool task worktree-second-look <task-2>
LLMTOOL_PROJECT=<project-key> llmtool task worktree-second-look <task-2> --execute
```

Must be seen: `task record-pm` answers with the Task number; fetch exits `0`;
the worktree answer is `D6_PROJECT_WORKTREE_READY` (passing the short name
`--route claude` instead of `--route claude-developer` is refused at the start
with `D6_CLAUDE_AGENT_REQUIRED`; `project_cli.py` `run_project_worktree`);
`task delegate` runs on macOS (on Linux it is refused with
`BLOCKED_WRITE_ISOLATION`, `write_boundary.py` `for_platform`, and without
the `claude` account and `claude-developer` role in `config.yaml` it is
refused with `claude-developer config_dir is unavailable or invalid`,
`role_config.py` `resolve_role`); the delegate answer is `DEVELOPER_RESPONDED`
(in a project, the direct answer after the Developer's run can end with exit
code `1` and `PROJECT_TESTS_NOT_WIRED`, `task_submission_cli.py`
`run_task_direct_result_event`; the Task goes on with `task advance`); when
the project's `main` moved on GitHub during the Task, the first publish fetches
that one commit itself and goes on (`task_advance.py` `_publish_base_commits`);
only when that fetch fails does it refuse with `PUBLISH_BINDING_UNAVAILABLE` —
then run `git -C <project-checkout> fetch origin main` and advance again; with
the deliberately failing local check (`project-fail-check.json`, applied by
Step 6's update), `task advance` refuses with `PROJECT_CHECK_FAILED` and the
stored decision is `DECISION_FAILED` with nothing pushed; after changing to
the passing check (`project-pass-check.json`) and granting consent again,
`llmtool task advance <task-2>` on the same second Task without a repair
advances through the pull request to step `PROJECT_MERGED` and next
`PROJECT_MERGE_DONE` using only local checks, with same-AI review marked as
such where required (Owner 2026-12-23 answer 1).
Before `llmtool task worktree-second-look` at the end, run
`git -C <project-checkout> fetch origin` once; without it the worktree is kept
with `UNIQUE_COMMITS` (`task_end_worktrees.py`).

Record: time (UTC) ________ | exit status ____ | step and answer __________

## 3. Record for R1

Fill in this table as the run goes; record no sign-in data and no real
account, host, repository or private path. Use placeholders such as
`<home>`, `<project-key>` and `<private-repo>`.

| Item | Value to fill in |
| --- | --- |
| Platform (OS and CPU architecture, e.g. `macOS arm64`) | |
| `main` commit at start (`<commit>`) | |
| Package version | |
| Package digest (artifact digest) | |
| Task number | |
| Pull request number (`#`) | |
| Merge commit | |
| Refusal 1: `NOT_TESTED_AUTO_MERGE_FORBIDDEN` (Step 5) | time ____, exit status ____, observed once |
| Refusal 2: consent lapse after `project update` (`state: lapsed (the project trust file changed)`, Step 6) | time ____, exit status ____, observed once |
| Refusal 3: `PROJECT_CHECK_FAILED` / `DECISION_FAILED` (Step 7) | time ____, exit status ____, observed once |

Write and check the record with [the run evidence check guide](a13-run-evidence-check.md)
before it is published; that guide gives the placeholders and the pre-publish
read and search.
