# A13.7 R3 Run Sheet: remote test back end, update, rollback and uninstall

**Procedure only. This sheet allows no run, install, pack or publication by itself.** R1 ([issue #2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985)), R2 ([issue #2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649)), and R3 ([issue #2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769)) ran on macOS on Intel. It follows R3 of the [A13.7 acceptance plan](../design/a13-7-acceptance-plan-draft.md#r3--remote-test-back-end-update-rollback-and-uninstall) and uses [the run evidence check guide](./a13-run-evidence-check.md). The R1 sheet is named as plain text here: `docs/guides/a13-r1-run-sheet.md` (not linked). Read pages decide only what they show; anything else is marked **UNKNOWN**. Steps that need a person answering a prompt are marked **Person at a terminal**.

## Prepared before the start

- A clean user account on a supported platform (macOS Intel/ARM or Linux `x86_64`/ARM64; R1 and R2 ran on macOS on an Intel machine, on Linux ARM64 run 5 and run 6 phase A showed install and setup but no Task, and Linux `x86_64` and macOS on ARM have no recorded real run yet), with home `<home>` and no original repository checkout there. Use a per-user install prefix `<home>/<prefix>` inside that home, with no administrator rights.
- Python 3.9 or newer, Node.js 20 or newer and npm on `PATH` (the package manifest requires Node.js `>=20`; clean-machine prerequisites are in [the clean-machine check guide](./a13-4-clean-machine-check.md#rules-before-you-start)).
- A source checkout of `llmtool` outside `<home>` at exact full commits `<old-commit>` and `<new-commit>`, and a PyYAML 6 source archive `<pyyaml-archive>` with the sha256 `<pyyaml-sha256>` published for that archive. No account, host or private path from the run enters the record.
- An authorized external repository `<repo>` and the GitHub sign-in it needs, **Person at a terminal**, prepared as [the install guide describes](./install-guide.md#set-up-your-github-logins-and-ai-sign-in). Prepare a strict JSON `<user-config-file>` with synthetic values as in [clean-machine Step 2a](./a13-4-clean-machine-check.md#2a-preview-the-plan---plan), a synthetic project key `<project-key>`, and a strict JSON `<project-config-file>` for that key as in [install guide Step 6](./install-guide.md#step-6-register-a-project). Use the home-default configuration directory `<home>/.config/llmtool` (do not set `XDG_CONFIG_HOME`) so the restore project-list rule below can apply.
- For the remote test path, the Advisor ruling requires a user-owned host reached over SSH ([remote mode options](../design/a13-2-remote-mode-options.md#5-advisor-ruling-2026-12-23)). The user names the host in two places:
  1. An `ssh` place in `<home>/.config/llmtool/places.json` (`place_catalogue.py` `read_place_catalogue`), which `llmtool setup` can write from the `places` section of `<user-config-file>` (`user_config_places_plan.py` `plan_extra_files`, `place_catalogue.py` `check_planned_catalogue`; an `ssh` place requires `id`, `kind: "ssh"`, `host`, `user`, `repo_path`, `python`, `capacity`, `routes`).
  2. An entry for `<project-key>` in `<home>/.config/llmtool/remote-checks.json`, which `llmtool setup` can write from the optional `remote_checks` section of `<user-config-file>` (`user_config_places_plan.py` `plan_extra_files`, `remote_check_setting.py` `check_planned_remote_checks`) or the user writes by hand as a regular non-symlink file owned by the user with mode `0600` (`remote_check_setting.py` `read_remote_check_setting`; `llmtool doctor` reports the optional `remote_checks` component through `remote_check_setting.py` `check_remote_check_setting_readonly`): a JSON object mapping `<project-key>` to `{"place_id": "<ssh-place-id>", "repo_path": "<host-repo-path>"}` (see [remote-checks.json](./optional-user-settings.md#remote-checksjson-which-ssh-host-runs-a-projects-remote-checks)).
- Before the run, the SSH host must have: SSH access for a non-root login user with `BatchMode=yes` (keys kept where the user's SSH keeps them), `python3` (supporting `-I -X utf8 -`), `git` with the project's repository at `<host-repo-path>` able to provide or fetch from `origin` the exact 40-character published commit, writable `/tmp` for the temporary directory `/tmp/llmtool-run-dir.<32 hex>`, and any executable needed by the declared `remote` check `command` on `/usr/bin:/bin:/usr/sbin:/sbin` or by absolute path (`remote_run_dir.py` `prepare`, `remote_check_runner.py` `run_remote_check`).
- In `<project-config-file>`, the project declares a check with mode `remote` in `checks` as an object with `"name": "<check-name>"`, `"mode": "remote"`, and `"command": ["<prog>", ...]` (a non-empty list of non-empty strings, with no `github_check`; `required` may be omitted or `true`; `project_checks.py` `validate_project_checks`). For the Task flow in Step 2, `permissions` must set `worktree_write`, `branch_push`, `pull_request_write`, and `merge` to `true`, `data_class` and `allowed_providers` must allow the chosen Developer route, and R1 showed that all of the following are needed before the first Task:
  - A sign-in of the AI (`claude auth login` and `claude auth status` with `CLAUDE_CONFIG_DIR` on a private `0700` folder) in the account of the run, and its entry in `<home>/.config/llmtool/config.yaml` (`accounts.<name>.kind: claude`, `config_dir`, and `roles.claude-developer.account`; `user_config_claude_plan.py` `check_section`, `planned_document`, `role_config.py` `resolve_role`). `llmtool setup` writes `config.yaml` from `claude_account` when `config.yaml` is absent; if `config.yaml` already exists and does not match, `setup` refuses with `USER_CONFIG_PLAN_CLAUDE_ENTRY_BY_HAND` and the entry is added by hand.
  - One Worker allowed (`claude-developer` set to `"ALLOWED"` with `"decided_by": "User"` and `"evidence": "local-setting"` in `<home>/.config/llmtool/worker-dispatch.json`).
  - A PM session started in `<project-checkout>` with `CLAUDE_CONFIG_DIR` set (or `--pm-session-id` / `CLAUDE_CODE_SESSION_ID` via `pm_caller.py` `resolve_caller_session`; [Your first project Task](./a13-first-project-task.md)). The shell in which `llmtool task record-pm` runs also needs `CLAUDE_CONFIG_DIR` set to the same folder as the session, also when `--pm-session-id` or `CLAUDE_CODE_SESSION_ID` is given.
  - Local check programs named by their full path (for example `"/bin/echo"`), because local checks run with an empty caller environment and a short fixed search path (`project_check_step.py` `run_project_local_check`). They also run contained (`project_check_containment.py` `ContainedCheckRunner`): a program in the home folder needs its folder in the field `tool_folders` of the check, and on Linux `/usr/bin/bwrap` (Bubblewrap) must be installed; without containment the check does not run and nothing is pushed. Packages of version 0.1.1 and older do not have this: there a local check runs with the full rights of the user account, and the two fields `tool_folders` and `internet` are refused. See [What local and remote checks run with](./install-guide.md#what-local-and-remote-checks-run-with).
  - `developer-routes.json`, and (if skipping formal review) `<home>/.config/llmtool/formal-review.json` set to `{"formal_review": "not_required"}` ([Your first project Task](./a13-first-project-task.md)).
- An unfinished Task record is needed to show that update, restore and uninstall keep an unfinished Task. Before taking the before-state of Step 3, the person records one more Task for a second open Issue (`<second-issue-number>`) of the project with `llmtool task record-pm` and starts no Developer for it, and notes its Task ID (`<unfinished-task-id>`) and record path (`<task-record>`).

**Prepared setup input (`user-config-r3.json`, synthetic values only):**

Accepted by `user_config_plan.py` (`INPUT_DECLARATION`, `build_user_config_plan`), `user_config_places_plan.py` (`plan_extra_files`), `place_catalogue.py` (`check_planned_catalogue`), `deployment_setting.py` (`check_planned_deployment`), `remote_check_setting.py` (`check_planned_remote_checks`), and `user_config_claude_plan.py` (`check_section`, `planned_document`). It configures a `local` place, one `ssh` place (`remote-build`), a `deployment` that names only `local` for `claude-developer` with no `commands` entry there (because the Developer is Claude on the user's own machine and `deployment_setting.py` `command_ability` refuses local Claude commands), and the `remote_checks` section. All names, hosts, paths, and accounts are made up. The `config_dir` folder must exist with mode `0700` and be signed in before `--plan`.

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
            "signin": "/path/to/private/claude-config",
            "confinement": "place"
          }
        }
      },
      {
        "id": "remote-build",
        "kind": "ssh",
        "host": "build.example.invalid",
        "user": "example-runner",
        "repo_path": "/srv/example-repo",
        "python": "/usr/bin/python3",
        "capacity": 1,
        "routes": {
          "claude": {
            "executable": "/usr/local/bin/claude",
            "signin": "/home/example-runner/.claude",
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
  "remote_checks": {
    "example-project": {
      "place_id": "remote-build",
      "repo_path": "/srv/example-repo"
    }
  },
  "claude_account": {
    "config_dir": "/path/to/private/claude-config",
    "roles": ["claude-developer", "claude-reviewer"]
  }
}
```

**Prepared project file (`project-config-r3.json`, synthetic values only):**

Accepted by `project_register_plan.py` (`build_register_plan`), `project_trust_schema.py` (`validate_project_trust`), and `project_checks.py` (`validate_project_checks`). It declares one `local` check that passes (using a full path because local checks have a short fixed search path) and one `remote` check. All names, paths, and accounts are made up; the three root folders must exist on disk with mode `0700` and `tasks_root` inside `workspace_root`.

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
      "name": "example-local-check",
      "mode": "local",
      "command": ["/bin/echo", "ok"]
    },
    {
      "name": "example-remote-check",
      "mode": "remote",
      "command": ["/bin/echo", "ok"]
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

### Two packages with different versions, without publication

Choose or prepare two commits of `llmtool` whose `tools/llmtool/npm/package.json` declare two different package versions. Each of the two package versions (`<old-version>` for the older package and `<new-version>` for the newer package) is chosen for this local run only and is never published. On `main` the checked-in manifest (`tools/llmtool/npm/package.json`) declares `@davidcatcat/llmtool` at `0.1.0` with `"license": "MIT"`, `"publishConfig": {"access": "public"}`, and no `"private"` entry; no two commits or versions for this run are named in the read files, so the exact pair and its versions are **UNKNOWN** until chosen. To let `llmtool uninstall-report` also tell the two apart, give them distinct matching versions in `pyproject.toml` (`llmtool version:` comes from the packed `pyproject.toml`); otherwise use the package's own `python/install-metadata.json` described below.

Build and pack the older package from `<old-commit>` into an empty `<old-tree>` outside the repository, using that commit's `tools/llmtool/npm` launcher files:

```sh
python3 tools/llmtool/npm/build_tree.py tools/llmtool <old-tree> --commit <old-commit>
python3 tools/llmtool/npm/vendor_yaml.py <pyyaml-archive> --sha256 <pyyaml-sha256> --vendor-dir <old-tree>/python/_vendor
cp <old-checkout>/tools/llmtool/npm/package.json <old-tree>/package.json
cp <old-checkout>/tools/llmtool/npm/python_bootstrap.py <old-tree>/python_bootstrap.py
cp -R <old-checkout>/tools/llmtool/npm/bin <old-tree>/bin
python3 tools/llmtool/npm/pack_manifest.py <old-tree>
npm pack <old-tree>
```

Build and pack the newer package the same way from `<new-commit>` into `<new-tree>`, copying `package.json`, `python_bootstrap.py` and `bin` from `<new-checkout>`:

```sh
python3 tools/llmtool/npm/build_tree.py tools/llmtool <new-tree> --commit <new-commit>
python3 tools/llmtool/npm/vendor_yaml.py <pyyaml-archive> --sha256 <pyyaml-sha256> --vendor-dir <new-tree>/python/_vendor
cp <new-checkout>/tools/llmtool/npm/package.json <new-tree>/package.json
cp <new-checkout>/tools/llmtool/npm/python_bootstrap.py <new-tree>/python_bootstrap.py
cp -R <new-checkout>/tools/llmtool/npm/bin <new-tree>/bin
python3 tools/llmtool/npm/pack_manifest.py <new-tree>
npm pack <new-tree>
```

**Expected answers and the two identities:**

- All commands exit `0`: `build_tree.py` prints the written paths (a commit problem exits `1` with `error:` and `BUILD_TREE_COMMIT_REFUSED`); `vendor_yaml.py` prints the written paths (a refused archive exits `1` with a fixed code); the copies print nothing; `pack_manifest.py` prints the 64-character lowercase hexadecimal artifact digest, `<old-digest>` or `<new-digest>`, the SHA-256 of `artifact-manifest.json`, and writes `artifact-manifest.json` and `python/install-metadata.json`; `npm pack` writes `<old-tarball>` and `<new-tarball>` respectively. The exact npm output text is **UNKNOWN**. The manifest on `main` declares no `scripts` and no dependencies; another commit's scripts and dependencies are **UNKNOWN**.
- Record for the older tarball `<old-tarball>`: commit `<old-commit>`, package version `<old-version>`, artifact digest `<old-digest>`. Record for the newer tarball `<new-tarball>`: commit `<new-commit>`, package version `<new-version>`, artifact digest `<new-digest>`.
- Nothing is published. Do not run `npm publish`. The [release build procedure](./a13-release-build-draft.md) and its read-only release preflight govern a release; a clean preflight is not permission to release. For the present manifest (`tools/llmtool/npm/package.json`), `release_preflight.py` (`_check_package_fields`) reports no `package.json` findings (none of `NPM_RELEASE_NAME_PLACEHOLDER`, `NPM_RELEASE_VERSION_PLACEHOLDER`, `NPM_RELEASE_PRIVATE_TRUE`, or `NPM_RELEASE_LICENSE_MISSING`), while `preflight` on a finished package folder still requires a top-level licence text file (`_has_top_level_license`, else `NPM_RELEASE_LICENSE_TEXT_MISSING`), the PyYAML licence, `artifact-manifest.json`, and `python/install-metadata.json`, and prints `NPM_RELEASE_NO_FINDINGS` when all of those are present. This local test does not claim a release or a clean preflight.

**Seeing which package is installed afterwards:** run `llmtool uninstall-report`. For a complete installation it prints `llmtool version: <version>` and `install state: installed artifact (verified)`. Compare `<version>` with `<old-version>` and `<new-version>`. Also read the installed package's own `<home>/<prefix>/lib/node_modules/<PACKAGE_NAME>/python/install-metadata.json` (package metadata, not user settings) and compare its `package_version` and `artifact_digest` with the recorded pairs. No command on `main` prints the installed digest; `llmtool uninstall-report` prints the metadata's location and presence, and `llmtool doctor` intentionally exposes only the artifact state, not the identity.

## Steps in order

### Step 1 — Pack, install and set up with the remote test back end

The pack is prepared above. `llmtool setup` can write `places.json` (including the `ssh` place) from the `places` section of `<user-config-file>` (`user_config_places_plan.py` `plan_extra_files`), and `remote-checks.json` from its optional `remote_checks` section (`remote_check_setting.py` `check_planned_remote_checks`), and `llmtool project register` registers `<project-key>` with its `remote` check in `<project-config-file>`. `llmtool doctor --json` reports the optional `remote_checks` component after `github_identity` (`remote_check_setting.py` `check_remote_check_setting_readonly`; `SKIPPED` with `REMOTE_CHECK_SETTING_NOT_SET` when the file is absent, `PASS` when the file and every entry pass against `places.json` with only project keys in its details, and `FAIL` with the setting's own code or `REMOTE_CHECKS_CHECK_FAILED`); the `remote_checks` section or writing `<home>/.config/llmtool/remote-checks.json` by hand with mode `0600` as described above names the host.

```sh
npm install --global --prefix <home>/<prefix> <old-tarball>
export PATH="<home>/<prefix>/bin:$PATH"
llmtool --help
llmtool setup --plan --user-config <user-config-file>
llmtool setup --apply --plan-digest <digest> --user-config <user-config-file>
llmtool project register <project-key> --plan --config <project-config-file>
llmtool project register <project-key> --apply --config <project-config-file> --plan-digest <digest>
llmtool doctor
llmtool project list
```

**Person at a terminal (interactive consent prompt):**

```sh
llmtool consent grant <project-key> --operation branch_push --operation pull_request_write --operation issue_write --operation merge
llmtool consent show <project-key>
```

**Expected answers:**

- `npm install --global --prefix` exits `0`, puts the package tree at `<home>/<prefix>/lib/node_modules/<PACKAGE_NAME>` (on `main`, `<PACKAGE_NAME>` is `@davidcatcat/llmtool`) and the command link at `<home>/<prefix>/bin/llmtool`, with no administrator rights. With the manifest on `main`, which declares no `scripts`, it runs no package script; another commit's scripts are **UNKNOWN**. Exact npm output text is **UNKNOWN**.
- `llmtool --help` exits `0` and prints CLI help with none of the launcher refusals `LLMTOOL_PYTHON_INVALID`, `LLMTOOL_PYTHON_NOT_FOUND`, `LLMTOOL_CORE_MISSING`, `LLMTOOL_LAUNCH_FAILED`.
- `setup --plan` exits `0` with `appliable=yes` and a `plan_digest`; `setup --apply` with that digest exits `0` with `step=user_config result=applied` (and any requested data-directory step applied), no `result=refused` or `not_attempted`; all Workers default to `PAUSED`. `setup` accepts a `places` section in `<user-config-file>` to write `places.json` (including an `ssh` place), and an optional `remote_checks` section to write `<home>/.config/llmtool/remote-checks.json` with mode `0600`; `llmtool doctor --json` reports the optional `remote_checks` component for that file without writing the place-id history.
- `project register --plan` exits `0` with `plan_digest`; `--apply` exits `0` and prints `project <project-key> registered`. It writes `<home>/.config/llmtool/projects/<project-key>/trust.json` and `registry.json`; `<home>/.config/llmtool/projects/<project-key>/trust.previous.json` is absent at first.
- `llmtool doctor` is read-only and reports readiness without printing private values; record its exit status and non-secret readiness lines. Before the first Task, no required component may fail (`doctor.py` `Readiness.required_failures`, `run_doctor`); `overall` can stay `not-ready` (as in R1, [issue #2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985)) when only the older provider setting is missing, and `overall` alone does not stop the run. `llmtool project list` shows `<project-key>`.
- The consent prompt asks the person to type `yes <project-key>` exactly. `consent grant` exits `0` and prints `Consent recorded for project <project-key>.`; `consent show` (also needs a terminal) prints `project`, `repository`, `operations` and `state: in force` (record `<repo>` in place of a private slug). It writes `<home>/.config/llmtool/consents/<project-key>.json`. A refusal exits `1` with `INTERACTIVE_TERMINAL_REQUIRED`, `CONFIRMATION_DECLINED`, or a fixed code and records no consent.

This finishes Step 1. `llmtool setup` can write `<home>/.config/llmtool/remote-checks.json` from the `remote_checks` section of `<user-config-file>`, or write it by hand with mode `0600`, and allow one Worker in `worker-dispatch.json` before Step 2.

### Step 2 — Run one real Issue to a merged PR with the remote test back end

**Run R3 (2026-12-24) is recorded in [issue #2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769).** What the [Advisor ruling](../design/a13-2-remote-mode-options.md#5-advisor-ruling-2026-12-23) settles:

- The first and only `remote` runner is a host the user owns and reaches over SSH. A user-hosted daemon and other CI systems are not part of the first release; a self-hosted GitHub Actions runner is mode `github`, never `remote`.
- The user's per-project setting names an `ssh` place in the user's `places.json`; the project's trust document names only `mode: "remote"` and `command`. No Owner host is a default and SSH keys stay where the user's SSH keeps them.
- Each declared check is one selection entry decided by the command's exit code, as for a local check. llmtool starts the run over the user's SSH connection, has the host prepare the exact 40-character commit, and takes the result only from that call; no signature is asked for.
- Each run gets its own fresh private directory on the host, removed afterwards, runs as the login user with no extra privilege, and is never shared between projects. A missing per-project setting or unreachable host refuses and never falls back to `local` or `github`.

What the code on `main` does now:

- `project_checks.py` `validate_project_checks`, `execution_mode.py` `parse_execution_mode`, `evidence_binding.py` `evidence_binding_status`, and `merge_gate_decision.py` `decide_merge_gate` accept `mode: "remote"` with `command` and the `remote` execution mode.
- `remote_check_setting.py` `read_remote_check_setting` reads `<home>/.config/llmtool/remote-checks.json` and `<home>/.config/llmtool/places.json` (`place_catalogue.py` `read_place_catalogue`). `llmtool doctor --json` and readiness report the optional `remote_checks` component after `github_identity` through `remote_check_setting.py` `check_remote_check_setting_readonly` and `check_planned_remote_checks`, reading `places.json` without recording place ids: without the file it is `SKIPPED` with `REMOTE_CHECK_SETTING_NOT_SET`, a good file is `PASS` with only project keys in its details, a mistake is `FAIL` with the setting's own code, and an unexpected error is `FAIL` with `REMOTE_CHECKS_CHECK_FAILED`.
- `remote_check_runner.py` `run_remote_check` runs one declared check at the exact 40-character commit on the user's SSH host through `remote_run_dir.py` (`prepare`, `remove`).
- `project_remote_checks.py` `run_project_remote_checks` runs all declared `remote` checks in declaration order and stores their outcomes and decision in `project_check_store.py` (`claim_project_remote_check_record`, `load_project_remote_check_record`, `save_project_remote_check_outcome`, `save_project_remote_check_refusal`, `save_project_remote_check_decision`).
- `task_advance.py` `_advance_project_merge` runs `project_remote_checks.run_project_remote_checks` during the merge step (after `project_publish.read_merged_pull_request` and `project_publish.require_open_pull_request`, and before formal review and `project_merge_decision.decide_project_task_merge`), and `project_merge_decision.decide_project_task_merge` reads both the local and remote check records before allowing the merge.
- Still open: exact end-to-end behaviour on a user's SSH host beyond automatic tests with stand-ins is **UNKNOWN** until a real run is recorded.

**Commands from the Issue to the merge:**

Allow one Worker in `<home>/.config/llmtool/worker-dispatch.json` (`"ALLOWED"`, `"decided_by": "User"`, `"evidence": "local-setting"`), verify with `llmtool doctor --json`, prepare `task-spec.json`, record the Task for `<issue-number>` (the shell in which `llmtool task record-pm` runs needs `CLAUDE_CONFIG_DIR` set to the same folder as the PM session, also when `--pm-session-id` or `CLAUDE_CODE_SESSION_ID` is given, `pm_caller.py` `resolve_caller_session`), create the worktree, start the Developer, and advance through publish, remote checks, review (if required), merge, and worktree cleanup:

```sh
llmtool doctor --json
LLMTOOL_PROJECT=<project-key> llmtool task record-pm --stdin-json --issue <issue-number> < task-spec.json
GH_CONFIG_DIR="<home>/.config/gh-ai" git -C <project-checkout> -c credential.helper= -c 'credential.helper=!gh auth git-credential' fetch origin main
git -C <project-checkout> rev-parse origin/main
llmtool project worktree <project-key> --name <worktree-name> --route <developer-route> --branch <branch-name> --base-sha <main-commit>
cd <worktree-root>
LLMTOOL_PROJECT=<project-key> llmtool task delegate <task-id> --provider <provider> --mode direct --selection-source PM --executor-task <worktree-name> --read-path <path> --write-path <path> --acceptance "<acceptance-item>" --egress-basis "<reason>"
LLMTOOL_PROJECT=<project-key> llmtool task advance <task-id> --plan
LLMTOOL_PROJECT=<project-key> llmtool task advance <task-id>
GH_CONFIG_DIR="<home>/.config/gh-ai" git -C <project-checkout> -c credential.helper= -c 'credential.helper=!gh auth git-credential' fetch origin
LLMTOOL_PROJECT=<project-key> llmtool task worktree-second-look <task-id>
LLMTOOL_PROJECT=<project-key> llmtool task worktree-second-look <task-id> --execute
```

Repeat `LLMTOOL_PROJECT=<project-key> llmtool task advance <task-id>` after each step until merge.

**Expected answers:**

- `llmtool doctor --json` exits `0` with `dispatch_policy` (`doctor.py` `_check_dispatch_policy`) showing `"status": "PASS"` (`"code": "DISPATCH_POLICY_OK"`) and no required component failed (`doctor.py` `Readiness.required_failures`, `run_doctor`; the required components are `runtime`, `platform`, `install_mode`, `git`, `agent_clis`, `developer_routes`, `dispatch_policy`, `config`, and `diagnostics_store`). As in R1 ([issue #2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985)), `overall` can stay `not-ready` when only the older provider setting is missing, and `overall` alone does not stop the run.
- `task record-pm` exits `0` and prints JSON with `"task_id"` (`<task-id>`), `"state":"PM_RESPONDED"`, and `"issue":<issue-number>`.
- `git rev-parse origin/main` prints `<main-commit>` (40 hex chars); `project worktree` exits `0` and prints `D6_PROJECT_WORKTREE_READY` with `root=<worktree-root>`.
- `task delegate` prints `"developer"` with `"state":"DEVELOPER_RESPONDED"` (in project mode, the direct result may exit `1` with `PROJECT_TESTS_NOT_WIRED`; the Task continues with `task advance`).
- `task advance --plan` prints JSON with `"plan":true` and `"step"` (for example `"PUBLISH"`, `"DISPATCH_REVIEW"`, `"PROJECT_MERGED"`); remote checks do not run under `--plan`.
- The first real `task advance` runs `PUBLISH`, runs any `local` checks before push, pushes the branch, opens a PR, and returns `"pr":<pr-number>` and `"head":"<head-sha>"`.
- The merge-step `task advance` verifies the open PR on GitHub, runs declared `remote` checks in declaration order on the SSH host at `<head-sha>`, dispatches/checks formal review if `formal-review.json` requires it, and merges, returning `"step":"PROJECT_MERGED"`, `"next":"PROJECT_MERGE_DONE"`, and `"result":{"pr":<pr-number>,"head":"<head-sha>","merge_sha":"<merge-sha>"}`. A finished Task of a project ends `task advance` with exit `0` (returning `"step":"PROJECT_MERGE_DONE"`).
- `task worktree-second-look --execute` prints JSON with `"deleted"` listing `<worktree-name>`.

**Refusals that can stop the step:**

Any refusal stops the step without merging and prints a fixed code (see [Remote checks in the project refusal guide](./a13-project-refusals.md#remote-checks)):

- Setting and catalogue refusals: `REMOTE_CHECK_SETTING_NOT_SET`, `REMOTE_CHECK_SETTING_PATH_INVALID`, `REMOTE_CHECK_SETTING_NOT_REGULAR`, `REMOTE_CHECK_SETTING_NOT_OWNED`, `REMOTE_CHECK_SETTING_MODE_INVALID`, `REMOTE_CHECK_SETTING_CHANGED`, `REMOTE_CHECK_SETTING_UNREADABLE`, `REMOTE_CHECK_SETTING_TOO_LARGE`, `REMOTE_CHECK_SETTING_JSON_INVALID`, `REMOTE_CHECK_SETTING_KEY_REPEATED`, `REMOTE_CHECK_SETTING_SHAPE_INVALID`, `REMOTE_CHECK_SETTING_PROJECT_KEY_INVALID`, `REMOTE_CHECK_SETTING_REPO_PATH_INVALID`, `REMOTE_CHECK_SETTING_CATALOGUE_MISSING`, `REMOTE_CHECK_SETTING_CATALOGUE_REFUSED`, `REMOTE_CHECK_SETTING_PLACE_UNKNOWN`, `REMOTE_CHECK_SETTING_PLACE_KIND_INVALID`, `PROJECT_REMOTE_CHECKS_SETTING_REFUSED`.
- Host, runner, store, and check refusals: `REMOTE_CHECK_INPUT_INVALID`, `REMOTE_CHECK_HOST_UNREACHABLE`, `REMOTE_CHECK_COMMIT_UNAVAILABLE`, `REMOTE_CHECK_PREPARE_FAILED`, `REMOTE_CHECK_START_FAILED`, `REMOTE_CHECK_RUN_FAILED`, `REMOTE_CHECK_ANSWER_INVALID`, `REMOTE_CHECK_ANSWER_TOO_LARGE`, `REMOTE_CHECK_CLEANUP_FAILED`, `REMOTE_CHECK_INTERNAL`, `PROJECT_REMOTE_CHECKS_RUN_FAILED`, `PROJECT_REMOTE_CHECKS_STORE_FAILED`, `PROJECT_CHECK_FAILED`, `PROJECT_CHECK_NOT_FINISHED`, `PROJECT_DECLARED_CHECKS_REFUSED`, `PROJECT_MERGE_RECORD_INVALID`.
- Pull request, publish, review, and merge refusals: `PROJECT_MERGE_PULL_REQUEST_REFUSED`, `PROJECT_TARGET_BRANCH_MISMATCH`, `PROJECT_MERGE_HEAD_MOVED`, `PROJECT_MERGE_UNCLEAR`, and the Task, publish, review, and merge codes in [the project refusal guide](./a13-project-refusals.md).

**What the record of the run holds:**

Record only placeholders (`<project-key>`, `<task-id>`, `<remote-host>`, `<account>`, `<home>`, `<private-repo>`), command names with private values redacted, exit statuses, named result/refusal codes, check names, PR number, and merge SHA; never record a real host name, SSH login, repository slug, or path. `project_remote_checks.py` `run_project_remote_checks` itself stores only the decision, check names, outcomes, and fixed codes in `remote-record.json`, with no host, user, path, or check output. `remote-record.json` lies under the configuration folder (`<home>/.config/llmtool/project-check-records/...`, as `project_check_store.py` `_resolve_config_dir` has it) and not under the state folder, and this record is read before the check is counted.

### Step 3 — Back up per-user files and update to the newer package version

Before taking the before-state, record one more Task for a second open Issue (`<second-issue-number>`) of `<project-key>` and start no Developer for it:

```sh
LLMTOOL_PROJECT=<project-key> llmtool task record-pm --stdin-json --issue <second-issue-number> < task-spec-2.json
```

This writes an unfinished Task record (`<task-record>`, in state `PM_RESPONDED` with no Developer started). Because `place-id-endpoints.json` and its lock file (`place_catalogue.py` `history_path_for`, `read_place_catalogue`) appear at the first command that reads `places.json`, take the before-state after such a command (for example `llmtool doctor`). Note the unfinished Task record's path and SHA-256 digest in the before-state, then take the before-state names, presence and SHA-256 digests of the remaining items for the record table (never file content), and run:

```sh
llmtool lifecycle inventory
llmtool lifecycle backup
llmtool lifecycle check <backup-dir>
llmtool uninstall-report
npm install --global --prefix <home>/<prefix> <new-tarball>
llmtool doctor
llmtool lifecycle inventory
llmtool uninstall-report
llmtool project list
```

**Expected answers:**

- `lifecycle inventory` exits `0` and lists one line per per-user file with name, path (redact in the record), state and integer `schema_version` when versioned, plus `config_dir_agreement: AGREE`; it prints no file content.
- `lifecycle backup` exits `0` and prints the new folder path `<backup-dir>` under `<home>/.config/llmtool/lifecycle-backups/<unique-name>`. The backup set has directories `0700`, files `0600`, and `manifest.json` plus the present files among the 13: `config.yaml`, `worker-dispatch.json`, `developer-routes.json`, `single-ai-mode.json`, `places.json`, `deployment.json`, `registry.json`, `owner-anchors.json`, `reviewers.json`, `formal-review.json`, `validated-read-cache.json`, `gateway-profiles.json`, `remote-checks.json`. It holds no project-folder trust, consent, acceptance, Task record or state file. An unreadable or refused source exits `1` with `BACKUP_SOURCE_INVALID` and writes nothing.
- `lifecycle check <backup-dir>` exits `0` and prints `OK`; any fixed code (`BACKUP_DIR_INVALID`, `MANIFEST_MISSING`, `MANIFEST_INVALID`, `FILE_MISSING`, `FILE_INVALID`, `FILE_SIZE_MISMATCH`, `FILE_DIGEST_MISMATCH`, `EXTRA_FILE`) exits `1`; stop and record that failure.
- The first `llmtool uninstall-report` exits `0`, shows the older package version (`<old-version>` when the packed project versions differ) and `install state: installed artifact (verified)`.
- The `npm install --global --prefix` command exits `0`, installs the newer complete package into the same per-user prefix, and changes only the package tree and its `bin` link; with the manifest on `main` (no `scripts`) it runs no package script and leaves every per-user file untouched. Another commit's scripts are **UNKNOWN**. Exact npm output text is **UNKNOWN**.
- `doctor` and the second `lifecycle inventory` succeed; the second `uninstall-report` shows the newer version (`<new-version>`), `install state: installed artifact (verified)` and the metadata location; compare its package metadata with `<new-version>` and `<new-digest>`. `project list` still shows `<project-key>`.
- Every per-user file, `<home>/.config/llmtool/projects/<project-key>/trust.json`, `<home>/.config/llmtool/consents/<project-key>.json`, any acceptance file, and `<task-record>` have the same name, presence and digest as before the backup. Compare and fill the record table.
- **What an update does to a Task (`main` behaviour and automatic tests, not required for the run to exercise):** a Task gets its package (`package_version` and `package_digest`) pinned when a Developer first starts (`skill_ledger.py` `pin_dispatch`, `task_submission_cli.py` `_developer_card_prefix`). Therefore, a Task that was only recorded (`llmtool task record-pm`, such as `<task-record>`) has no pin yet and starts normally after the update, pinning the newer package. By contrast, a second start on the same route of a Task that was already pinned to the earlier package is refused before launch with `CARD_PACKAGE_CHANGED` (`skill_ledger.py` `pin_dispatch`, `task_submission_cli.py` `_developer_card_prefix`, printed as `<PROVIDER>_SKILL_PIN_FAILED: CARD_PACKAGE_CHANGED`) until the earlier package is put back or a new Task is recorded to continue it.

### Step 4 — Try an interrupted upgrade and its write-gate refusals once

Make a deterministic incomplete package inside the run's own prefix, needing no administrator rights and touching only `<home>/<prefix>`: rename the newer package's manifest. A real interrupted npm update may leave a different partial tree; that state is **UNKNOWN** in the read files.

```sh
mv <home>/<prefix>/lib/node_modules/<PACKAGE_NAME>/artifact-manifest.json <home>/<prefix>/lib/node_modules/<PACKAGE_NAME>/artifact-manifest.json.interrupted
llmtool lifecycle backup
llmtool setup --apply --plan-digest <digest> --user-config <user-config-file>
llmtool project register <project-key> --apply --config <project-config-file> --plan-digest <digest>
llmtool doctor
llmtool roles
llmtool uninstall-report
llmtool lifecycle inventory
llmtool lifecycle check <backup-dir>
llmtool setup --plan --user-config <user-config-file>
mv <home>/<prefix>/lib/node_modules/<PACKAGE_NAME>/artifact-manifest.json.interrupted <home>/<prefix>/lib/node_modules/<PACKAGE_NAME>/artifact-manifest.json
```

**Expected answers:**

- With the manifest missing but valid install metadata present, the write commands that call `installed_write_gate.require_fresh_install` refuse before writing: `lifecycle backup`, `setup --apply` (any `setup` without `--plan`), `project register --apply`, and likewise `lifecycle restore`, `project update`, `project unregister`, `user-config --apply`, `consent grant`, `consent revoke`, `configure`, `config init`, `trust init`, and fresh-source `task` writes. They exit `1` and print `llmtool: LLMTOOL_ARTIFACT_IDENTITY_MISMATCH` for this incomplete state (other incomplete metadata or manifest states return their fixed `LLMTOOL_ARTIFACT_*` code, or `LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN` when the state is not a recognized code). No file is written and no environment override bypasses the refusal.
- Read-only commands still answer: `doctor`, `roles`, `uninstall-report`, `lifecycle inventory`, `lifecycle check <backup-dir>`, `setup --plan`, `project list`, `config path` and `help`. Note two exit `1` answers: `llmtool roles` ends with exit `1` also with a complete package when `gw-agent` is not set up, and `llmtool setup --plan --user-config <user-config-file>` answers but ends with exit `1` and `WORKER_POLICY_INVALID` while the package is incomplete, because `worker_dispatch.py` (`_installed_layout`, `_is_packed_tree_layout`) counts the user's own rows of the policy file only in a complete installed copy (with `artifact-manifest.json` present), so the policy file is not at fault and is not changed. `uninstall-report` exits `0` and shows `install state: LLMTOOL_ARTIFACT_IDENTITY_MISMATCH`; it changes nothing. Record the refusal lines and exit statuses.
- Moving the one file back restores the complete newer package. Verify with `llmtool uninstall-report` that it again shows `installed artifact (verified)` before Step 5. The install guide's way forward from an incomplete package is reinstalling the complete package; installing the complete earlier package in Step 5 also replaces the tree.

### Step 5 — Go back to the earlier package version and restore the backup

```sh
npm install --global --prefix <home>/<prefix> <old-tarball>
llmtool uninstall-report
llmtool lifecycle check <backup-dir>
llmtool lifecycle restore <backup-dir>
llmtool doctor
llmtool lifecycle inventory
llmtool project list
```

**Expected answers:**

- `npm install` exits `0`, replaces the package tree and command link with the earlier package, and leaves per-user files untouched. With the manifest on `main` (no `scripts`) it runs no package script; another commit's scripts are **UNKNOWN**. `uninstall-report` shows `<old-version>` and `install state: installed artifact (verified)`.
- `lifecycle check <backup-dir>` exits `0` and prints `OK`; on any fixed failure code (exit `1`) stop and do not restore.
- `lifecycle restore <backup-dir>` exits `0` and first prints the path of the new pre-restore backup set it creates (`<pre-restore-backup-dir>`); it then restores every per-user file listed in the backup manifest atomically with mode `0600`. If the manifest does not list any of the last five files (`reviewers.json`, `formal-review.json`, `validated-read-cache.json`, `gateway-profiles.json`, `remote-checks.json`), those five are left as they are.
- The list-of-projects line: when the config directory is the home default, the present `registry.json` is readable, names at least one project, and differs from the backup set's `registry.json`, restore keeps the present `registry.json` and prints one more line: `the list of projects was kept`. Otherwise it restores `registry.json` and prints no such line. Record whether the line appeared; to observe it, the present registry must differ from the backup (for example a project registered after the backup).
- What restore leaves: it never deletes or writes files outside the manifest, earlier backup sets, `<home>/.config/llmtool/projects/<project-key>/` trust files, `consents/`, `acceptances/`, Task records or `<home>/.local/state/llmtool` state. It never writes legacy `trust.json` when it is not in the manifest. An invalid source or a restore failure exits `1` with `RESTORE_SOURCE_INVALID` or the fixed `LLMTOOL_ARTIFACT_*` gate code and changes nothing.
- `doctor`, `lifecycle inventory` and `project list` succeed after restore. The 13 restored files match the backup digests (except a kept `registry.json`, which matches the state just before restore); project trust, consents, acceptances and any unfinished Task record have the same digests as before. Fill the record table.

### Step 6 — Run `uninstall-report`, uninstall the package and check what stays

```sh
llmtool uninstall-report
npm uninstall --global --prefix <home>/<prefix> '<PACKAGE_NAME>'
test ! -e <home>/<prefix>/lib/node_modules/<PACKAGE_NAME>
test ! -e <home>/<prefix>/bin/llmtool
```

Here `<PACKAGE_NAME>` is the name in the packed `package.json` (on `main`, `@davidcatcat/llmtool`, which is also the package name of the `0.1.0` release on npm).

**Before uninstall:** run `llmtool uninstall-report` and keep its non-secret output with paths replaced by placeholders. It exits `0` and prints `llmtool version: <version>`, `install state: installed artifact (verified)`, one line for each standard data directory (`config`, `project_registry`, `task_store`, `diagnostics`) with `present` or `absent`, one line for each of the 13 per-user files plus any legacy `trust.json` (name, path, state and schema version only), the metadata location line, and the closing line `npm uninstall removes only the llmtool package tree and its command link; every item listed above is kept. Nothing was changed.` It prints no file content and changes nothing.

**By hand before uninstall:** the report on `main` does not name the folders of projects, consents and acceptances. Inspect these by hand and record only names, presence and SHA-256 digests (never content): `<home>/.config/llmtool/projects/` (including `<project-key>/trust.json`), `<home>/.config/llmtool/consents/` (`<project-key>.json`), `<home>/.config/llmtool/acceptances/` (`<project-key>/<head>.json`, if present), and the unfinished Task record if present. Also note `config`, `project_registry`, `task_store` and `diagnostics` directories.

**Uninstall and after-check:** `npm uninstall` exits `0` and removes only the npm package tree and its command link `<home>/<prefix>/bin/llmtool`. With the manifest on `main` (no `scripts`) it runs no package script; another commit's scripts are **UNKNOWN**. Exact npm output text is **UNKNOWN**, and npm cache effects are **UNKNOWN**. The two `test ! -e` checks exit `0` (both paths gone). By hand compare every recorded per-user file, project trust file, consent, acceptance and unfinished Task record: all remain present or absent as before with the same SHA-256 digests; `<home>/.config/llmtool` and the state directory remain; `projects/`, `consents/` and `acceptances/` remain as they were. Nothing was purged; no administrator rights are needed.

## Record

Write only placeholders, command names with private values redacted, exit statuses, named refusal/result lines, package versions/digests, backup folder placeholders, and the table below. Never write file content, sign-in data, a real account, host, repository or private path. Use `present; sha256 <digest>` or `absent; -` in every state cell. Record the run facts above the table (run R3, platform, `main` commit at start, `<old-commit>`/`<old-version>`/`<old-digest>`, `<new-commit>`/`<new-version>`/`<new-digest>`, `<backup-dir>`, `<pre-restore-backup-dir>`, whether `the list of projects was kept` appeared, and each command's exit status and chosen non-secret lines). Run R3 (2026-12-24) is recorded in [issue #2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769); fill a copy of this table when running the sheet again.

| Item (name or path) | Before update (Step 3) | After update (Step 3) | After incomplete package and repair (Step 4) | After going back and restore (Step 5) | After uninstall (Step 6) |
| --- | --- | --- | --- | --- | --- |
| Installed package (version / artifact digest / state) | `<old-version> / <old-digest> / verified` | `<new-version> / <new-digest> / verified` | incomplete: `<new-version> / <new-digest> / LLMTOOL_ARTIFACT_IDENTITY_MISMATCH`; repaired: verified | `<old-version> / <old-digest> / verified` | `absent; -` |
| `registry.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` (kept if line printed) | `<present or absent; sha256 ...>` |
| `config.yaml` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `worker-dispatch.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `developer-routes.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `single-ai-mode.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `places.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `deployment.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `owner-anchors.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `reviewers.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `formal-review.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `validated-read-cache.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `gateway-profiles.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `remote-checks.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `projects/<project-key>/trust.json` (registered project) | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `projects/<project-key>/trust.previous.json` (if present) | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `consents/<project-key>.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `acceptances/<project-key>/<head>.json` (if present) | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| legacy `trust.json` (if present) | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| unfinished Task record `<task-record>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |

After filling the table, state explicitly whether the unfinished Task `<task-record>` kept its SHA-256 digest throughout and whether `the list of projects was kept` appeared. Treat any changed digest outside the expected update, restore or kept-registry rule as a failure, not as a pass.
