# AI program sign-in

`llmtool` uses the sign-in that each AI program already has.

- **You sign in to each program yourself**, using that program directly, on each machine where it runs.
- **`llmtool` never asks for your sign-in, never copies it, and never moves it to another machine.**
- **A setting may name the place (folder) of a sign-in, never its content** (never a password, token, or key).

---

## How each AI program finds its sign-in

### `claude`

- **Where `llmtool` looks on your own machine when nothing is set:**
  For roles other than `claude-developer` when no `account` (and for `pm`, no legacy `pm_runtime.claude_config_dir`) is set, `llmtool` passes your `HOME` environment variable to `claude` and does not set `CLAUDE_CONFIG_DIR`, so `claude` uses its own default location under `HOME` (the exact folder inside `HOME` that `claude` reads is not described here).
  **Claude as Developer (`claude-developer`) does not use that default location:** `tools/llmtool/llmtool/task_submission_cli.py` `_claude_developer_profile` requires an absolute `config_dir` from `tools/llmtool/llmtool/role_config.py` `resolve_role`, and refuses the start with `claude-developer config_dir is unavailable or invalid` when `claude-developer` has no account folder.
- **Which setting names the account folder (required for `claude-developer`):**
  In `<home>/.config/llmtool/config.yaml` (or `$XDG_CONFIG_HOME/llmtool/config.yaml` when `XDG_CONFIG_HOME` is an absolute path), define an account under `accounts` with `kind: claude` and `config_dir` set to the absolute path of an existing, non-symlink directory owned by you and not writable by group or others (otherwise `tools/llmtool/llmtool/role_config.py` `_validate_account_dir` refuses with `ROLE_ACCOUNT_DIR_INVALID`), and bind it to a role under `roles`:

  ```yaml
  accounts:
    example-claude:
      kind: claude
      config_dir: /path/to/private/claude-config
  roles:
    claude-developer:
      account: example-claude
  ```

  You can also select an account for one run with the environment variable `LLMTOOL_ROLE_<ROLE>_ACCOUNT` (for example `LLMTOOL_ROLE_CLAUDE_DEVELOPER_ACCOUNT`) or on the command line. When a `config_dir` is resolved, `llmtool` sets `CLAUDE_CONFIG_DIR` to that folder. (For the `pm` role, the legacy `pm_runtime.claude_config_dir` setting also sets `CLAUDE_CONFIG_DIR` when no `account` is set.)
- **How to make the folder, sign in, and check it on your own machine:**
  1. Make the private folder with the rights `tools/llmtool/llmtool/role_config.py` `_validate_account_dir` asks for (owned by you, not a symlink, not writable by group or others):

     ```sh
     mkdir -p /path/to/private/claude-config
     chmod 700 /path/to/private/claude-config
     ```

  2. Sign in personally at a terminal with `CLAUDE_CONFIG_DIR` set to that folder; no sign-in data goes into any `llmtool` file or into a report:

     ```sh
     CLAUDE_CONFIG_DIR=/path/to/private/claude-config claude auth login
     ```

  3. Check the state of the sign-in for the same folder (it must exit `0` and report `loggedIn` `true`):

     ```sh
     CLAUDE_CONFIG_DIR=/path/to/private/claude-config claude auth status
     ```

  `llmtool doctor` does not look at the sign-in of `claude` on your own machine (`tools/llmtool/llmtool/doctor.py` `_check_agent_clis`, `_check_provider_probe`, and `remote_claude_line`).
- **Managed settings of the account's organization (from the Claude Code documentation):**
  When the account belongs to an organization, for example a team plan, the organization can give central settings, called managed settings, and Claude Code also uses them for the runs that `llmtool` starts. `llmtool` does not read them, does not change them and cannot get round them. How to look before the first `Task`: start `claude` at a terminal with `CLAUDE_CONFIG_DIR` set to the same folder and type `/status`; its line `Setting sources` names managed settings when there are any. On macOS a file of the computer's administrator is at `/Library/Application Support/ClaudeCode/managed-settings.json`. Settings that can stop a run are for example: only certain models are allowed, only the organization's own permission rules count, or the sign-in must belong to a certain organization. What to do: ask the administrator of the organization, or use another account; a run that stops for this reason is not a defect of `llmtool`. This point comes from the documentation of Claude Code, https://code.claude.com/docs/en/managed-settings, and no run of `llmtool` with managed settings is recorded.
- **Remote host in the present version and place catalogue (`places.json`):**
  `claude` can run on a remote `ssh` host configured in `places.json` and `deployment.json`. A `Task` of your own project does not run there in version 1: its start on a remote host is refused with `PROJECT_DEVELOPER_ROUTE_UNSUPPORTED`, so for your project use `claude` on your own machine. In `places.json`, under `places[].routes.claude`, the `signin` field names the folder on that host—either as a single directory path or as a map from account names to directory paths:

  ```json
  "claude": {
    "executable": "/usr/local/bin/claude",
    "signin": {
      "example-claude": "/srv/example/claude-config"
    },
    "confinement": "place"
  }
  ```

- **What `llmtool` shows when nobody is signed in:**
  When `claude` returns a structured API authentication or authorization error (`401` or `403`), `llmtool` stops the run with `CLAUDE_AUTH_REFUSED` and holds the worker until a recovery is recorded; the steps are under [What to do when a run stops for a missing sign-in](#what-to-do-when-a-run-stops-for-a-missing-sign-in). When the small start described next already ends with such an error, the command refuses with `CLAUDE_ACCOUNT_SIGNIN_FAILED` instead, and nothing is held.
- **The small start before each run on your own machine:**
  The Developer run of `claude` may write only the files of the `Task` and a private temporary folder. A part of the sign-in is short-lived; `claude` renews it by itself and has to store it, which it most likely cannot do inside that limit. So `llmtool` first starts the same `claude` once outside the limit (`tools/llmtool/llmtool/claude_signin_start.py` `signin_refused`), with the same model, account folder and environment, a fixed short text, no tools, no stored session and an empty temporary folder; nothing of your `Task` or project goes into it. It ends after 60 seconds at the latest and uses a very small part of your quota. `llmtool` does not read the sign-in and does not show or store the answer. Only an authentication error (`401` or `403`) that `llmtool` can read stops the command; after every other result the run starts as usual. A run on a remote host has no such start. A run that comes to your own machine only because every remote host was full has it too, but there its result stops nothing, because the `Task` is already written.

---

### `codex`

- **Where `llmtool` looks on your own machine when nothing is set:**
  `llmtool` passes `HOME` and, if already set in your environment as an absolute path, `CODEX_HOME`. When neither `CODEX_HOME` nor a role account is set, `codex` uses its own default location under `HOME` (the exact folder inside `HOME` that `codex` reads is not described here).
- **Which setting names another place:**
  In `config.yaml`, define an account under `accounts` with `kind: codex` and `config_dir` set to an existing, non-symlink private directory owned by you, and bind it to a Codex role (such as `codex-developer`, `codex-reviewer`, or `codex-debug`):

  ```yaml
  accounts:
    example-codex:
      kind: codex
      config_dir: /path/to/private/codex-config
  roles:
    codex-developer:
      account: example-codex
  ```

  You can also select a configured account with `LLMTOOL_ROLE_<ROLE>_ACCOUNT` or on the command line, or set `CODEX_HOME` in your environment.
- **Remote host in the present version and place catalogue (`places.json`):**
  In `places.json`, `codex` is an accepted route name under `places[].routes.codex` (with `executable`, `signin` as a directory path or account-to-directory map, and optional `confinement`). However, in the present version the remote Developer runner only accepts `claude`, `opencode`, and `agy` (and refuses other CLIs with `REMOTE_ARGUMENT_INVALID`), so remote execution for `codex` is not supported through that runner.
- **What `llmtool` shows when nobody is signed in:**
  llmtool has no separate code for a missing sign-in of `codex`. A non-zero exit from `codex` that is not a rate-limit exhaustion (`CODEX_QUOTA_EXHAUSTED`) or signal interruption (`CODEX_INTERRUPTED`) fails with `CODEX_EXIT_NONZERO`.

---

### `opencode`

- **Where `llmtool` looks on your own machine when nothing is set:**
  `llmtool` passes `HOME` and, if set in your environment as an absolute path, `XDG_DATA_HOME`. `opencode` reads its own sign-in from its normal data/auth location under `HOME` or `XDG_DATA_HOME` (specifically the `opencode` child folder of its data home; the temporary `OPENCODE_CONFIG` and `OPENCODE_CONFIG_DIR` created for a run hold only the run's task permissions).
- **Which setting names another place:**
  `accounts` in `config.yaml` only supports `claude` and `codex`, not `opencode`. On your own machine, setting `XDG_DATA_HOME` to an absolute path points `opencode` to that data/auth location. In `config.yaml`, `providers.opencode-developer` can give the runner its `model` and, under `provider_options`, its `steps` (3 to 1000), but no sign-in place; an `account` for the role `opencode-developer` is refused with `OPENCODE_ROLE_ACCOUNT_UNSUPPORTED` (`tools/llmtool/llmtool/task_submission_cli.py` `_opencode_developer_profile`).
- **Remote host in the present version and place catalogue (`places.json`):**
  `opencode` can run on a remote `ssh` host configured in `places.json` and `deployment.json`. A `Task` of your own project does not run there in version 1: its start on a remote host is refused with `PROJECT_DEVELOPER_ROUTE_UNSUPPORTED`, so for your project use `opencode` on your own machine. In `places.json`, under `places[].routes.opencode`, `signin` names the folder on that host (either a single directory path or a single-entry account-to-directory map). The folder name must end with `opencode` (the `opencode` child of its data home); otherwise the remote run refuses with `REMOTE_HOST_ENTRY_INVALID`.

  ```json
  "opencode": {
    "executable": "/usr/local/bin/opencode",
    "signin": "/srv/example/data/opencode",
    "confinement": "place"
  }
  ```

- **What `llmtool` shows when nobody is signed in:**
  When `opencode` reports a structured `provider.auth` error event, `llmtool` stops the run with `OPENCODE_AUTH_REQUIRED`.

---

### `agy`

- **Where `llmtool` looks on your own machine when nothing is set:**
  `llmtool` passes `HOME` and, if already set in your environment as an absolute path, `AGY_HOME`. When `AGY_HOME` is not set, `agy` uses its own default location under `HOME` (how `agy` authenticates or which exact folder inside `HOME` it reads is not described here).
- **Which setting names another place:**
  `accounts` in `config.yaml` only supports `claude` and `codex`, not `agy`. On your own machine, setting `AGY_HOME` in your environment to an absolute path passes that path to `agy` (an invalid or non-absolute `AGY_HOME` fails with `AGY_ENV_INVALID`).
- **Remote host in the present version and place catalogue (`places.json`):**
  In `places.json`, `agy` is an accepted route name under `places[].routes.agy` (with `executable`, `signin` as a directory path or account-to-directory map, and optional `confinement`), and the remote Developer runner supports `cli='agy'` when the host entry provides `writable_state_dir` (bound as `AGY_HOME`). The `agy` route itself does not use it in the present version: an `agy` run always goes to your own machine (`tools/llmtool/llmtool/developer_run_place.py` `LOCAL_PROFILES`).
- **What `llmtool` shows when nobody is signed in:**
  No separate code for a missing sign-in is found in the code for `agy`.

---

## What `setup` and `doctor` tell

- **`llmtool setup`** (both `--plan`/`--apply` and guided setup) never asks for, writes, or checks any AI program sign-in, credential, or token. Adding a route or role during setup only writes configuration; you still sign in to each program yourself.
- **`llmtool doctor`** runs offline checks on your machine. **Finding a program on `PATH` is not proof that it is signed in:**
  - The `agent_clis` component (`AGENT_CLIS_ALL_AVAILABLE`, `AGENT_CLIS_PARTIAL`, `AGENT_CLIS_NONE_AVAILABLE`) and the `executable=available` field only check whether `claude`, `codex`, `agy`, and `opencode` exist on `PATH` without running them.
  - The `provider_probe` component reports `PROVIDER_PROBE_NOT_RUN`, and the text report states `Offline checks only; authentication and inference unverified.`
  - The `claude_developer_account` component is optional and appears in `llmtool doctor --json` and in the readiness result after `remote_checks` (`tools/llmtool/llmtool/doctor.py` `_check_claude_developer_account`, `collect_doctor_components`); the text report keeps its lines. When the Worker policy does not allow `claude-developer` or cannot be read, it is `SKIPPED` with `CLAUDE_DEVELOPER_ACCOUNT_SKIPPED` (the policy itself is judged by `dispatch_policy`). When `claude-developer` is allowed and its role gives an account folder that passes `tools/llmtool/llmtool/role_config.py` `_validate_account_dir`, it is `PASS` with `CLAUDE_DEVELOPER_ACCOUNT_OK`. When the role has no account folder or the folder is missing or not private, it is `FAIL` with `CLAUDE_DEVELOPER_ACCOUNT_UNCONFIGURED` and a short remedy; another role settings mistake is `FAIL` with the fixed code from `role_config.py`, and an unexpected error is `FAIL` with `CLAUDE_DEVELOPER_ACCOUNT_CHECK_FAILED` without stopping the report. It reads only the role settings file metadata, never shows a folder, an account name or an address, does not look into the folder, starts no program, does not check whether anyone is signed in, and writes nothing. A `PASS` is no proof of a sign-in, and a failure of this component is not a required failure.
- **Which `doctor` lines do check a sign-in:**
  - **`gh` component (GitHub CLI):** before starting `gh`, doctor checks the AI GitHub folder `<home>/.config/gh-ai` with `github_identity_readiness.py` `github_identity_readiness`. When that folder is present as a real private directory owned by you, doctor runs `gh auth status` for that AI sign-in with `GH_CONFIG_DIR` set to the folder and the isolated environment from `github_identity.py` `ai_github_env` (details `sign_in` is `ai`), so a shell variable naming another folder cannot redirect it; when the folder is missing or refused, doctor runs `gh auth status` with the untouched environment and looks at your other `gh` sign-in as before (details `sign_in` is `other`). A supplied home for scoped readiness starts no program and reports `GH_AUTH_NOT_RUN`. Otherwise it reports `GH_AUTH_OK`, `GH_AUTH_UNAUTHENTICATED`, `GH_AUTH_TIMEOUT`, `GH_AUTH_ERROR`, or `GH_CLI_MISSING`; a `PASS` says only that `gh` is signed in for the sign-in looked at, and whether it is the right account is checked at project registration. Advice for `GH_AUTH_UNAUTHENTICATED` gives `GH_CONFIG_DIR="$HOME/.config/gh-ai" gh auth login` when `sign_in` is `ai`, and `gh auth login` when `sign_in` is `other`. Doctor never shows the output of `gh`, a login or a path. (The separate `github_identity` component only checks that `owner-anchors.json` and `<home>/.config/gh-ai` exist with private permissions; it does not prove that the AI GitHub account is signed in.)
  - **`remote_claude_cli=...` line:** shown in `llmtool doctor` text output only when `deployment.json` selects a remote host for `claude`. It runs a read-only check on that host using `claude auth status` with the configured `CLAUDE_CONFIG_DIR` and reports `signed_in=yes` (exit `0` and `loggedIn: true`), `signed_in=no` (exit `0` and `loggedIn: false`), or `signed_in=unknown` (non-zero exit or non-boolean answer), along with a status code such as `REMOTE_CLI_PRESENT`, `REMOTE_CLI_ABSENT`, or `REMOTE_ACCOUNT_MISSING`.
  - **`remote_opencode_cli=...` line:** shown in `llmtool doctor` text output when `deployment.json` selects a remote host for `opencode`. It checks executable presence and `--version` only, and reports `signed_in=not_checked`.
  - `doctor` does not check sign-in for `codex`, `agy`, local `claude`, or local `opencode`.

---

## What to do when a run stops for a missing sign-in

1. **Sign in yourself with that AI program on the machine where the run was**—on your own machine if the run was local, or on the remote host if the run was remote. If you configured a separate folder (such as `CLAUDE_CONFIG_DIR` or `CODEX_HOME`), sign in with that folder set.
2. **Start again as the message says**—for example, follow any recovery step named in the refusal message if a worker was held, then re-run your command.

**`CLAUDE_ACCOUNT_SIGNIN_FAILED`:** sign in again with `claude` for the account folder of `claude-developer`, then give the same command again. No `Task` was written and nothing is held, so no recovery is needed.

**`CLAUDE_AUTH_REFUSED`, and after it `WORKER_AUTH_UNAVAILABLE` (`claude-developer` is held).** The steps for your own project:

1. Sign in again with the account folder of `claude-developer`:

   ```sh
   CLAUDE_CONFIG_DIR=/path/to/private/claude-config claude auth login
   ```

2. Write a **new** comment on an Issue of your project's repository on GitHub. Write it after the refusal and do not edit it later; an older or edited comment is refused. It needs this marker as a line of its own, and the word `claude-developer`, for example:

   ```text
   <!-- activity: type=pm_progress actor=PM target=Owner status=ANSWERED -->
   The sign-in of claude-developer was renewed.
   ```

3. Record the recovery with the link of that comment (the link ends with `#issuecomment-` and a number), with your project selected:

   ```sh
   LLMTOOL_PROJECT=<key> llmtool worker-quota-recovered claude-developer --owner-relay "<comment link>"
   ```

4. Start the stopped `Task` again. `--executor-task` is the worktree's Task id that the first start was given:

   ```sh
   LLMTOOL_PROJECT=<key> llmtool task retry-start <task-id> --executor-task <executor-task-id>
   ```

   A `Task` that was refused with `WORKER_AUTH_UNAVAILABLE` before its first start has nothing to retry: give its `llmtool task delegate` command again instead.
