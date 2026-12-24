# A13.4 Clean-Machine Check Guide

**Procedure only — nothing in this guide has been run.** This guide describes how to collect clean-machine exit evidence for the A13.4 status page ([A13.4 setup status](../design/a13-4-setup-status.md)) on a clean user account of a supported platform. The guide itself executes nothing, packs nothing, installs nothing, and records no run result.

Sources read:
- [A13.4 setup status](../design/a13-4-setup-status.md)
- [A13.4 data directories](../design/a13-4-data-directories.md)
- [A13 version 1 install and first-run guide](./a13-install-guide-draft.md)
- [A13.4 installed freshness design note](../design/a13-4-installed-freshness.md) (the design note merged in pull request 4578)
- `tools/llmtool/npm/package.json`
- `tools/llmtool/npm/LICENSE`
- `tools/llmtool/npm/README.md`
- `tools/llmtool/npm/bin/llmtool.js`
- `tools/llmtool/npm/build_tree.py`
- `tools/llmtool/npm/pack_manifest.py`
- `tools/llmtool/npm/python_bootstrap.py`
- `tools/llmtool/npm/release_preflight.py`
- `tools/llmtool/npm/vendor_yaml.py`
- `tools/llmtool/llmtool/developer_routes/__init__.py`
- `tools/llmtool/llmtool/developer_routes/base.py`
- `tools/llmtool/llmtool/doctor.py`
- `tools/llmtool/llmtool/role_config.py`
- `tools/llmtool/llmtool/roles_cli.py`
- `tools/llmtool/llmtool/setup_cli.py`
- `tools/llmtool/llmtool/setup_guided.py`
- `tools/llmtool/llmtool/setup_plan.py`
- `tools/llmtool/llmtool/source_freshness.py`
- `tools/llmtool/llmtool/uninstall_report.py`
- `tools/llmtool/llmtool/user_config_plan.py`

Facts come only from those read files; anything not settled there is marked `UNKNOWN`. Code references name file and function only, with no line anchors.

**Fresh-source expectation for `llmtool task` commands in the installed tree.** Both code pieces named in the design note [A13.4 installed freshness](../design/a13-4-installed-freshness.md) (the design note merged in pull request 4578) are now merged on main: pull request 4579 (the npm manifest step also writes `install-metadata.json` beside the packed package with the installed mode, name, version, and manifest digest) and pull request 4581 (`tools/llmtool/llmtool/source_freshness.py` `require_fresh_source` admits an installed tree only when its install metadata, artifact manifest, and recorded identity verify). So in a tree installed from a freshly packed artifact (the copy installed by npm in Step 1, not a source checkout), a `llmtool task` command is expected to pass the fresh-source check. A stop with an `LLMTOOL_ARTIFACT_*` refusal code means the installed tree does not match its artifact; record that step as a failure. Do not use the emergency override (`LLMTOOL_ALLOW_STALE_SOURCE`) to get past such a stop. `setup`, `doctor`, `roles`, and project registration remain unaffected; this guide has no step that runs a `llmtool task` command in the installed tree, so no step below changes.

## Rules before you start

1. **Clean user account and supported platform:** Run the clean-machine steps on a clean user account on macOS (Intel or ARM) or Linux (`x86_64` or `ARM64`), with no original repository checkout, no Owner-specific path, and no internal file edits ([A13.4 setup status](../design/a13-4-setup-status.md); [A13 install guide draft](./a13-install-guide-draft.md)). Native Windows remains deferred.
2. **Prerequisites:** Python 3.9 or newer (`python3` or `python` on `PATH`, or `LLMTOOL_PYTHON` set to an absolute path, checked by `tools/llmtool/npm/bin/llmtool.js` `choosePython` and `qualifies`), plus Node.js and `npm`; the clean user may install Node.js and `npm` in their own home from the official archive after checking its published checksum.
3. **Privacy and redaction:** Record **no** token, credential, sign-in content, real account name, real host name, or home path. Replace any local path or user-specific value with a placeholder such as `<home>` before saving evidence.
4. **Signing in stays the user's own step:** Neither `setup` nor this guide performs sign-in; `tools/llmtool/llmtool/setup_guided.py` (`run_guided_setup`) asks for no sign-in, credential, or token.
5. **What to record at every step:** Record (a) the exact command run (with any private path redacted), (b) the exit status, and (c) the non-secret output lines.

---

## Step 1: Pack the npm package locally and install from that file

### 1a. Pack the npm artifact

Run from a source checkout (outside the clean user's home). Choose an empty or absent output directory outside the repository as `<tree>` and the exact full commit id as `<commit>`. Run these five steps in order:

1. **Build the Python core tree:**
   ```sh
   python3 tools/llmtool/npm/build_tree.py tools/llmtool <tree> --commit <commit>
   ```
   Needs the checkout's `tools/llmtool` directory, an empty or absent output directory outside the repository, and `--commit` with the exact full commit id. It writes only `<tree>/python` and prints the written relative paths (`tools/llmtool/npm/build_tree.py` `build_tree`, `main`).

2. **Copy the launcher files, the licence text and the README into the tree root:**
   ```sh
   cp tools/llmtool/npm/package.json tools/llmtool/npm/LICENSE tools/llmtool/npm/README.md tools/llmtool/npm/python_bootstrap.py <tree>/
   cp -R tools/llmtool/npm/bin <tree>/bin
   ```
   Needs `package.json`, `LICENSE`, `README.md`, `python_bootstrap.py`, and the `bin` directory from `tools/llmtool/npm`; it prints nothing when both copies succeed. `LICENSE` and `README.md` go in here, before the manifest is written in item 4, because the manifest lists them.

3. **Vendor PyYAML:**
   ```sh
   python3 tools/llmtool/npm/vendor_yaml.py <pyyaml-archive> --sha256 <digest> --vendor-dir <tree>/python/_vendor
   ```
   Needs a PyYAML 6 source archive, `--sha256` with the digest PyPI publishes for that file, and `--vendor-dir` set to the vendor folder inside the tree's `python` directory (the folder name `tools/llmtool/npm/vendor_yaml.py` documents, `_vendor`). It checks the digest before writing anything and prints the written paths relative to `--vendor-dir` (`tools/llmtool/npm/vendor_yaml.py` `vendor_yaml`, `main`).

4. **Write the manifest:**
   ```sh
   python3 tools/llmtool/npm/pack_manifest.py <tree>
   ```
   Needs the tree and runs last of the file steps because it lists every file. It prints the artifact digest, which is recorded (`tools/llmtool/npm/pack_manifest.py` `write_manifest`, `main`). The npm scripts need the checkout's `tools/llmtool/llmtool` package next to them.

5. **Pack the tree:**
   ```sh
   npm pack <tree>
   ```
   Needs the completed `<tree>` and prints the `npm pack` output lines (including the tarball filename).

- **Release check before packing:** [step 5 of the release build procedure](./a13-release-build-draft.md#5-run-the-read-only-release-check-before-packing) runs `tools/llmtool/npm/release_preflight.py` (`preflight`, `main`) on `<tree>` between items 4 and 5. The only finding left is `NPM_RELEASE_PRIVATE_TRUE` (so it exits `1`), because `"private": true` is taken out only after the Owner's release GO. Any other finding is a failure.
- **Stop on refusal:** Stop at any printed refusal code and record that step as a failure; do not continue to the next step.
- **Success answer:** All five steps exit `0`, and `npm pack` writes the local tarball `davidcatcat-llmtool-0.1.0.tgz`. `tools/llmtool/npm/package.json` declares `"name": "@davidcatcat/llmtool"`, `"version": "0.1.0"`, `"license": "MIT"`, a `"repository"` entry with the address `git+https://github.com/davidcatcat/llmtool.git`, `"private": true`, `"publishConfig": { "access": "public" }`, `"bin": { "llmtool": "bin/llmtool.js" }`, and `"files": ["bin", "python_bootstrap.py", "python", "artifact-manifest.json"]`; npm packs `package.json`, `LICENSE` and `README.md` without an entry there.
- **What to record:** Commands (with any private path redacted), exit statuses, the non-secret output lines including the recorded artifact digest, and the non-secret `npm pack` output lines (redacting any local directory path).

### 1b. Install from the packed file on the clean user account

Copy only the `.tgz` file to the clean user account and install it into a per-user prefix inside that account's home, with no administrator rights and without any original repository checkout. Choose `<home>` for that account's home directory and `<prefix>` for a directory inside it:

```sh
npm install --global --prefix <home>/<prefix> ./davidcatcat-llmtool-0.1.0.tgz
export PATH="<home>/<prefix>/bin:$PATH"
llmtool --help
```

- **Success answer:** `npm install --global` with `--prefix` installs into the per-user prefix inside the clean account's home without administrator rights and exits `0` (exact `npm` output text is `UNKNOWN` in the read files; per [Step 2 of the install guide](./a13-install-guide-draft.md#step-2-install-the-npm-package), `python/install-metadata.json` and `artifact-manifest.json` are part of the package itself rather than a separate per-user record file). The prefix's `bin` directory is on `PATH`, and `llmtool --help` exits `0` and prints CLI help without any launcher refusal from `tools/llmtool/npm/bin/llmtool.js` (`main`, `choosePython`, `run`): `LLMTOOL_CORE_MISSING`, `LLMTOOL_PYTHON_NOT_FOUND`, `LLMTOOL_PYTHON_INVALID`, or `LLMTOOL_LAUNCH_FAILED`.
- **What to record:** All commands, their exit statuses, and the non-secret output lines (with any home or install path redacted).

---

## Step 2: Run non-interactive `setup --plan` and `setup --apply`

Prepare a synthetic, non-secret `user-config.json` file (up to 16 KiB) following the schema in `tools/llmtool/llmtool/user_config_plan.py` (documented in [A13 install guide draft](./a13-install-guide-draft.md)), using synthetic values only (such as `example-org/example-repo`).

**Check folder modes before Step 2a:** `tools/llmtool/llmtool/setup_data_dirs.py` (`plan_data_directories`, `_inspect_directory`, `_check_stat`) checks every existing folder between `<home>` and each data directory and refuses any group- or other-writable folder with `DATA_DIR_WRITABLE`. See a folder's mode with `ls -ld <folder>` (for example, `ls -ld <home>/.local`). On Amazon Linux the default umask is `0002`, so the Step 1b install step can create folders under `<home>` group-writable (for example, `drwxrwxr-x`). Before running setup, remove group and other write permission from each such folder, for example `chmod go-w <folder>`.

**Install at least one supported agent CLI before Step 2a:** `tools/llmtool/llmtool/doctor.py` (`_check_agent_clis`, `readiness`) marks `agent_clis` as required, so a setup plan with no agent CLI cannot be applied. Before running `setup --plan` or `setup --apply`, install at least one supported agent CLI (`claude`, `codex`, `agy`, or `opencode`) on `PATH` (it may be installed in a per-user prefix without administrator rights). Presence on `PATH` is all that `setup` and `doctor` check — `_check_agent_clis` never invokes the CLI and reads no sign-in, so no sign-in is needed for this check; without one, `doctor` reports `AGENT_CLIS_NONE_AVAILABLE`.

### 2a. Preview the plan (`--plan`)

Use this complete synthetic `user-config.json` example; `gemini-2.5-pro` is placed in the `gemini` family by `tools/llmtool/llmtool/developer_routes/__init__.py` (`model_family`) and `low` is a `default_effort` accepted by `load_route_config`, so the planned policy and routes override pass their real loaders:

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
    }
  }
}
```

```sh
llmtool setup --plan --user-config user-config.json
```

*(Optional: add `--json` to print version-1 JSON from `tools/llmtool/llmtool/setup_cli.py` `_plan_json`.)*

- **Success answer:** From `tools/llmtool/llmtool/setup_cli.py` (`run_setup`, `_format_text`): exits `0` when `appliable=yes` (or `1` when `appliable=no`), writes nothing, and prints `step=data_directories state=...`, `step=user_config state=planned digest=<step_digest>`, `step=project_register state=not_requested`, `readiness=<overall> degraded=<yes|no> required_failures=none`, `appliable=yes`, and `plan_digest=<digest>`. Note: [A13.4 data directories](../design/a13-4-data-directories.md) and [A13.4 setup status](../design/a13-4-setup-status.md) note that general data-directory coverage beyond the per-user configuration directory is `UNKNOWN` in the status read set.
- **What to record:** Command, exit status, and the non-secret `step=...`, `readiness=...`, `appliable=...`, and `plan_digest=...` lines.

### 2b. Apply with the shown digest (`--apply --plan-digest`)

Replace `<digest>` with the exact `plan_digest` printed in Step 2a:

```sh
llmtool setup --apply --plan-digest <digest> --user-config user-config.json
```

- **Success answer:** From `tools/llmtool/llmtool/setup_cli.py` (`run_setup`, `_apply_confirmed_plan`, `_apply_plan`, `_apply_step`, `_format_apply_text`): exits `0` and prints `step=... result=applied` for each requested step (`user_config`, and `data_directories` if requested), with no `result=refused` or `not_attempted`. When `worker-dispatch.json` was absent, `user_config_plan.py` (`_plan_policy`) via `policy_template.py` (`build_all_paused_policy`) creates a per-user policy with all Workers set to `PAUSED`.
- **What to record:** Command (with synthetic filename), exit status, and the non-secret `step=... result=...` lines.

### 2c. Add `claude`, `opencode`, and the five Reviewer and Debug roles (`--plan` then `--apply`)

**Part 2c has not been run on a clean machine yet.** Run this part after Step 2b using the same `user-config.json` file with the `claude` and `opencode` routes and all five Reviewer and Debug roles added (synthetic model IDs only; no real account, address, host, or key, and no model recommendation). `tools/llmtool/llmtool/user_config_plan.py` (`INPUT_DECLARATION`, `_apply_routes`, `_route_loader_check`) and `tools/llmtool/llmtool/developer_routes/__init__.py` (`load_route_config`, `_developer_model_ok`, `_opencode_model_ok`, `_role_models`) accept this input:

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
  }
}
```

First preview the update plan (`--plan`), then apply it with the printed `plan_digest` (`--apply --plan-digest <digest>`):

```sh
llmtool setup --plan --user-config user-config.json
llmtool setup --apply --plan-digest <digest> --user-config user-config.json
```

- **Success answer:**
  - `--plan` (`tools/llmtool/llmtool/setup_cli.py` `run_setup`, `_format_text`, `_roles_report`; `tools/llmtool/llmtool/user_config_plan.py` `_plan_policy`, `_plan_routes`, `_apply_routes`): exits `0`, writes nothing, and prints `step=data_directories state=...`, `step=user_config state=planned digest=<step_digest>`, `step=project_register state=not_requested`, `roles_report=failed` with the pre-apply `role=...` lines, `readiness=<overall> degraded=<yes|no> required_failures=none`, `appliable=yes`, and `plan_digest=<digest>`.
  - `--apply --plan-digest <digest>` (`tools/llmtool/llmtool/setup_cli.py` `run_setup`, `_apply_confirmed_plan`, `_apply_plan`, `_apply_step`, `_format_apply_text`): exits `0` and prints `step=user_config result=applied` (and `step=data_directories result=applied` if requested), with no `result=refused` or `not_attempted`.
- **What must stay as it was:**
  - `worker-dispatch.json` stays unchanged (`user_config_plan.py` `_plan_policy` plans `state=present action=keep`), so every Worker remains `PAUSED`.
  - Existing fields in `developer-routes.json` (including `routes.agy` and any untouched keys) keep their values (`user_config_plan.py` `_apply_routes`).
  - No AI is started, no sign-in or credential is requested, and `config.yaml` is not created or modified.
- **What to record:** Both commands (with synthetic filename), exit statuses, and the non-secret `step=...`, `readiness=...`, `appliable=...`, `plan_digest=...`, and `step=... result=...` lines.

---

## Step 3: Run the guided human `setup` form once

On a clean user account (or a separate clean home) at an interactive terminal:

```sh
llmtool setup
```

*(Or `llmtool setup run`, handled by `tools/llmtool/llmtool/setup_cli.py` `run_setup` and `tools/llmtool/llmtool/setup_guided.py` `run_guided_setup`.)*

Answer the prompts with synthetic/test values (for example, `example/project`, `several`, `hosted`), and answer the new question `Choose the AI routes and models now? (yes/no) [no]:` once with `no`. Inspect the printed `--plan` text and the route and role change lines, then type `yes` at `Apply this plan? Type yes to apply [no]:`.

- **Success answer (first run, no `developer-routes.json`):** From `tools/llmtool/llmtool/setup_guided.py` (`run_guided_setup`, `_ask_validated`, `_ask_yes_no`, `_ask_tests_location`, `_change_lines`, `build_input_document`): asks for repository (default `example/project`), AI mode (`one`/`several`, default `several`), prints `A route or a role starts no AI, and every Worker of a new user stays paused.`, asks `Choose the AI routes and models now? (yes/no)` (default `no`), and asks exact-head test location (`hosted`/`remote`/`local`, default `hosted`); with `no`, it asks no route or role questions. It asks for no sign-in, credential, or token; prints the plan in `--plan` text form, then shows the values the plan sets or changes by field name — with no file, `Route and role values that this plan sets or changes:` with `routes.agy.default_model = gemini-3-pro` and `routes.agy.default_effort = high`; and after `yes`, applies through `setup_cli.py` (`_apply_confirmed_plan`), prints `step=... result=applied` lines (`_format_apply_text`), and exits `0`.
- **Second run with an own `developer-routes.json`:** Using made-up values only, use a home with a valid `developer-routes.json` of its own (for example, one whose `agy` route has `default_model` `gemini-example` and `default_effort` `low`, from an earlier `setup --user-config` or written by hand). Answer the new question `no`: no route or role questions are asked, the plan keeps the file's own `agy` model, and the shown lines read `Route and role values: no change.` (`setup_guided.py` `_change_lines`; `user_config_plan.py` `_plan_routes`).
- **What to record:** Commands, exit statuses, and the non-secret prompt, note, plan, change-line, and `step=... result=applied` lines (redacting any real repository, host, or home path).

---

## Step 4: Register a test project

Prepare a synthetic `project-config.json` file and choose a synthetic project key (e.g., `test-project`, matching `[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?` per [Step 6: Register a project](./a13-install-guide-draft.md#step-6-register-a-project) in the install guide). Per that section, `project-config.json` is a strict JSON regular file (`1` to `16 KiB`, owned by you, not group- or world-writable, not a symlink, and outside `canonical_root` and `workspace_root`) with 10 required fields (`canonical_root`, `workspace_root`, `tasks_root`, `repository`, `target_branch`, `github_identity`, `permissions`, `ci_trust`, `checks`, `tools`), optional `data_class` and `allowed_providers` (given together or both omitted), and no `project_id`, `schema_version`, `repository_identity`, `root_identity`, or unknown fields.

```sh
llmtool setup --plan --project test-project --project-config project-config.json
llmtool setup --apply --plan-digest <digest> --project test-project --project-config project-config.json
```

*(Replace `<digest>` with the `plan_digest` printed by `--plan`.)*

- **Success answer:** From `tools/llmtool/llmtool/setup_cli.py` (`run_setup`, `_apply_step`, `_format_text`, `_format_apply_text`): `--plan` exits `0` with `step=project_register state=planned digest=<step_digest>` and `appliable=yes`; `--apply` exits `0` with `step=project_register result=applied`.
- **What to record:** Both commands, their exit statuses, and the non-secret `step=project_register ...` lines (with no home path, real account, or real host).

---

## Step 5: Run `doctor` and `llmtool roles`

### 5a. Run `doctor`

```sh
llmtool doctor
```

- **Success answer:** From `tools/llmtool/llmtool/doctor.py` (`run_doctor`, `doctor_output`, `_doctor_json_report`) and [Step 4: Run `llmtool doctor`](./a13-install-guide-draft.md#step-4-run-llmtool-doctor) in the install guide: `llmtool doctor` changes nothing and prints the offline header (`Offline checks only; authentication and inference unverified.`), `persistence_supported=...`, `persist_metadata=...`, metadata limits (`max_runs`, `max_total_bytes`, `max_age_days`, `max_run_bytes`), `provider_type=... readiness=... executable=... credential=...`, `overall=<ready|not-ready>`, `store=...`, `staging_count=... capacity=<ok|blocked>`, `metadata=<ok|degraded> damaged_count=...`, a metadata validation summary line, and (when a remote Claude or OpenCode route is configured) `remote_claude_cli=...` or `remote_opencode_cli=...`. With `--json`, it prints version-1 JSON containing `schema_version`, `offline_only`, `overall`, `degraded`, `components`, `summary`, and `roles_report`. It exits `0` when diagnostics metadata is not degraded and no store error occurs (or, with `--strict`, only when `overall` is `ready` and no component failed in `--json`), and exits `1` otherwise.
- **What to record:** Command, exit status, and non-secret diagnostic lines (redacting any home path).

### 5b. Run `llmtool roles`

```sh
llmtool roles
```

- **Success answer:** From `tools/llmtool/llmtool/roles_cli.py` (`role_lines`, `run_roles`) and `tools/llmtool/llmtool/role_config.py` (`resolve_role`, `KNOWN_ROLES`, `ROUTE_ROLES`, `registry_role`):
  - **After Step 2b alone** (`developer-routes.json` has only `routes.agy` and no `roles` section): `llmtool roles` exits `1`; `agy-developer` resolves (`agy`, `repo_default`); `codex-developer`, `opencode-developer`, and `pm` print `-` for provider, account, model, effort, and model_source with `source=builtin`; `claude-developer` and `gw-agent-developer` print `ERROR	ROUTE_CONFIG_INVALID`; and the five Reviewer and Debug roles (`agy-reviewer`, `claude-debug`, `claude-reviewer`, `codex-debug`, `codex-reviewer`) print `ERROR	ROLE_MODEL_NOT_ALLOWED`.
  - **After Part 2c** (`developer-routes.json` has `routes.agy`, `routes.claude`, `routes.opencode`, and all five `roles`): `agy-developer` and `claude-developer` resolve with `repo_default`; all five Reviewer and Debug roles resolve with their configured `default_model` (`provider=-`, `account=-`, `effort=-`, `source=builtin`, `model_source=repo_default`); `codex-developer`, `opencode-developer` (not in `role_config.py` `ROUTE_ROLES`), and `pm` print `-` fields with `source=builtin`; and `gw-agent-developer` still prints `ERROR	ROUTE_CONFIG_INVALID` (since `setup` does not add a `gw-agent` route), so `llmtool roles` still exits `1` (it exits `0` only when all roles resolve without error).
  - In both cases, every role prints one tab-separated line (`role`, `provider`, `account`, `model`, `effort`, `source`, `model_source`, using `-` for empty fields, or `<role>	ERROR	<CODE>`) and no line shows a `config_dir` path, credential, or account secret.
- **What to record:** Command, exit status, and the non-secret tab-separated role lines (omit or redact any real account name if present).

---

## Step 6: Check paused dispatch, blocked readiness, and interruption behavior

### 6a. Check that dispatch stays paused and readiness is blocked when authorization or prerequisites are missing

1. **Paused default policy:** Inspect the non-secret status of `worker-dispatch.json` created by `setup` (or re-check via `setup --plan`): `policy_template.py` (`build_all_paused_policy`) sets every Worker to `PAUSED` until explicitly changed by the user ([A13.4 setup status](../design/a13-4-setup-status.md); [A13 install guide draft](./a13-install-guide-draft.md)).
2. **Blocked non-appliable plan / missing prerequisites:**
   ```sh
   llmtool setup --plan --user-config missing-file.json
   llmtool setup --apply --plan-digest <digest> --user-config user-config.json
   ```
   *(Run `--apply` either against a non-appliable plan where `appliable=no`, or with a deliberately mismatched `<digest>`.)*
3. **Non-TTY guided refusal:**
   ```sh
   llmtool setup run < /dev/null
   ```

- **Success answer:**
  - Missing/unreadable `--user-config`: `setup_cli.py` (`_read_user_config_file`, `run_setup`) exits `1` and prints `llmtool: SETUP_CLI_INPUT_INVALID`.
  - Non-appliable plan (`appliable=no`, e.g., refused step or `doctor.readiness` required failures): `--plan` exits `1`; `--apply` (`setup_cli.py` `_apply_confirmed_plan`) exits `1`, prints `llmtool: SETUP_CLI_PLAN_NOT_APPLIABLE`, and writes nothing.
  - Digest mismatch: `--apply` (`setup_cli.py` `_apply_confirmed_plan`) exits `1`, prints `llmtool: SETUP_CLI_PLAN_DIGEST_MISMATCH`, and writes nothing.
  - Guided mode without a terminal: `llmtool setup run < /dev/null` reaches `setup_guided.py` (`run_guided_setup`), exits `1`, writes nothing, and prints `llmtool: SETUP_GUIDED_TTY_REQUIRED; use --plan or --apply when not at a terminal`. (Note: a bare `llmtool setup` without a terminal is handled by `setup_cli.py` `run_setup`, which enters the guided form only when standard input and output are a terminal and otherwise gives the usage error `llmtool: invalid command or options; use --help` with exit `2`.)
- **What to record:** Commands, exit statuses, and the non-secret refusal code lines.

### 6b. Check interruption behavior

Run `setup --apply` when a step in a multi-step plan refuses during apply, then re-run `setup --plan` to inspect state.

- **Success answer:** From `tools/llmtool/llmtool/setup_cli.py` (`_apply_plan`): stops at the first step refusal, prints `step=<name> result=refused refusal=<CODE>`, and marks later requested steps `result=not_attempted`, exiting `1`. Full resumable interruption recovery across interrupted runs is `UNKNOWN` in the read files ([A13.4 setup status](../design/a13-4-setup-status.md)).
- **What to record:** Command, exit status, and the non-secret `step=... result=...` lines.

---

## Step 7: Run the read-only `uninstall-report` in the installed tree

On the clean user account, with the installed tree from Step 1:

```sh
llmtool uninstall-report
```

- **Success answer:** From `tools/llmtool/llmtool/uninstall_report.py` (`run_uninstall_report`, `build_report`, merged in pull request 4584): exits `0` and prints one line for the `llmtool` version, the install state — `source checkout` for a source tree, `installed artifact (verified)` for a verified installed tree, or an `LLMTOOL_ARTIFACT_*` code (`_install_state_line`), one line per per-user data directory with its path and presence (`present` or `absent`, plus a refusal code where a directory could not be inspected; `_directory_lines`), one line for where the `install-metadata.json` install metadata is present or was looked for (`_metadata_line`), and a closing line saying that `npm uninstall` removes only the package tree and its command link and that every listed item is kept and nothing was changed (`CLOSING_LINE`).
- **What it changes:** nothing — `run_uninstall_report` writes, moves, and deletes nothing; running `npm uninstall` afterwards is optional and not part of this check.
- **Failure:** Any unexpected failure prints `LLMTOOL_UNINSTALL_REPORT_FAILED` and exits `1`; record that as a failure of this step.
- **What to record:** Command, exit status, and the non-secret report lines (redacting any local path or user-specific value with a placeholder such as `<home>`, per the privacy and redaction rule above).

---

## Mapping of A13.4 status page exit evidence items to steps

| Exit evidence item ([A13.4 setup status](../design/a13-4-setup-status.md)) | Status on status page | Steps in this guide | Command(s) | Success answer (or `UNKNOWN`) | What to record |
| --- | --- | --- | --- | --- | --- |
| Install from a locally packed npm artifact on a clean supported machine | `missing` | Step 1a, Step 1b | `python3 tools/llmtool/npm/build_tree.py ...`; `python3 tools/llmtool/npm/vendor_yaml.py ...`; `python3 tools/llmtool/npm/pack_manifest.py <tree>`; `npm pack <tree>`; `npm install --global --prefix <home>/<prefix> ./davidcatcat-llmtool-0.1.0.tgz`; `llmtool --help` | All Step 1a steps exit `0`; `pack_manifest.py` prints the artifact digest (recorded); `npm pack` exits `0`; `npm install --global --prefix` exits `0` into a per-user prefix without administrator rights (exact `npm` output text `UNKNOWN`; `install-metadata.json` and `artifact-manifest.json` are inside the package per [Step 2 of the install guide](./a13-install-guide-draft.md#step-2-install-the-npm-package)); `llmtool --help` exits `0` with no launcher refusal (`choosePython`, `main` in `tools/llmtool/npm/bin/llmtool.js`) | Commands, exit statuses, non-secret output lines including artifact digest (no home/install path) |
| Setup, preview/apply, registration, and doctor work with no original repo, no Owner-specific path, and no internal file edits | `in work` | Step 2a, Step 2b, Step 2c, Step 4, Step 5a, Step 5b | `llmtool setup --plan ...`; `llmtool setup --apply --plan-digest <digest> ...`; `llmtool doctor`; `llmtool roles` | `setup --plan` exits `0` (`appliable=yes`, `setup_cli.py` `run_setup`); `setup --apply` exits `0` (`result=applied`; in Part 2c `worker-dispatch.json` stays `PAUSED` and existing keys stay unchanged, not yet run on a clean machine); `llmtool doctor` prints the offline readiness report and exits `0` unless metadata is degraded, a store error occurs, or `--strict` sees `not-ready` (`doctor.py` `run_doctor`, `doctor_output`); `llmtool roles` exits `1` after Step 2b (`ROUTE_CONFIG_INVALID` on `claude-developer`/`gw-agent-developer`, `ROLE_MODEL_NOT_ALLOWED` on reviewer/debug) and after Part 2c (`gw-agent-developer` still `ROUTE_CONFIG_INVALID`, while `claude-developer` and the five reviewer/debug roles resolve), printing one line per role with no path, credential, or account secret (`roles_cli.py` `role_lines`, `run_roles`; `role_config.py` `resolve_role`) | Commands, exit statuses, non-secret plan/apply/diagnostic/role lines (no home path or real account) |
| Interruption recovery | `missing` | Step 6b | `llmtool setup --apply --plan-digest <digest> ...` (mid-plan refusal), then `llmtool setup --plan ...` | `setup_cli.py` (`_apply_plan`) halts at first refusal and marks later steps `not_attempted`; full cross-run interruption recovery `UNKNOWN` | Commands, exit statuses, non-secret `step=... result=...` lines |
| Human and noninteractive paths each shown once | `in work` | Step 2a, Step 2b, Step 3 | `llmtool setup --plan --user-config user-config.json`; `llmtool setup --apply --plan-digest <digest> --user-config user-config.json`; `llmtool setup` | Both paths exit `0` and print `step=... result=applied` (`setup_cli.py` `run_setup`; `setup_guided.py` `run_guided_setup`) | Commands, exit statuses, non-secret prompt/plan/result lines |
| Paused/blocked readiness where authorization or prerequisites are missing | `in work` | Step 6a | `llmtool setup --plan --user-config missing-file.json`; `llmtool setup --apply --plan-digest <digest> ...`; `llmtool setup run < /dev/null` | All Workers default to `PAUSED`; refusals exit `1` with `SETUP_CLI_INPUT_INVALID`, `SETUP_CLI_PLAN_NOT_APPLIABLE`, `SETUP_CLI_PLAN_DIGEST_MISMATCH`, or `SETUP_GUIDED_TTY_REQUIRED` (bare `llmtool setup` without a terminal exits `2` with the usage error, `setup_cli.py` `run_setup`) and write nothing | Commands, exit statuses, non-secret refusal code lines |
| Public npm publication and package-name availability separately verified/authorized | `missing` | Out of scope of clean-machine checks (Owner release decision) | None (no public publish command is authorized or run here) | `UNKNOWN` (the Owner chose the name `@davidcatcat/llmtool`; its availability check and the publication remain pending the Owner's release GO and separate verification per the [release build procedure](./a13-release-build-draft.md)) | Separate Owner release decision and verification record when authorized (not a clean-machine command run) |
