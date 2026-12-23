# Refusal codes when llmtool is used on your own project

Read a refusal like this: when llmtool refuses with a fixed code, the command stopped and nothing was done after it. The code is stable, but the words printed beside it may change. Once the cause is gone, the same command can be given again, except where a table below says otherwise.

These three sentences stand only as far as the code read supports them; where a table records a partial effect, such as an open pull request or an incomplete update, the table wins. This guide describes `main` of 22 December 2026. It was written from the code on that date and from the [install guide](./a13-install-guide-draft.md), the [GitHub checks guide](./a13-github-checks.md), and the [optional user settings guide](./optional-user-settings.md).

**A code that is not in this guide.** Codes that only occur while developing llmtool itself from a source checkout, and codes that report a defect inside llmtool, are not explained one by one. If you meet a code that is not in this guide, keep the code and the command that printed it, do not edit the records of llmtool by hand, and report both to the maintainer. Do not change files or options to get around a refusal.

Placeholders in commands are written with angle brackets, such as `<key>` or `<file>`; replace them with your own values. Every llmtool command named in this guide exists in the version described here.

## Starting llmtool from the npm package

An installed `llmtool` starts through `tools/llmtool/npm/bin/llmtool.js`, which finds a usable Python and then runs `python_bootstrap.py` inside the packed core. `python_bootstrap.py` defines no refusal code of its own. The launcher prints these four fixed codes on standard error with exit status 1 before the core command starts. For `llmtool`, the launcher uses the first usable interpreter and never installs or upgrades Python.

| Code | What it means | What to do next |
|---|---|---|
| `LLMTOOL_PYTHON_INVALID` | `LLMTOOL_PYTHON` is set, but its value is not an absolute path or it does not qualify as Python 3.9 or newer. No other interpreter on `PATH` is tried. | Set `LLMTOOL_PYTHON` to the absolute path of Python 3.9 or newer, or unset it, then run the command again. |
| `LLMTOOL_PYTHON_NOT_FOUND` | `LLMTOOL_PYTHON` is unset, and neither `python3` nor `python` on an absolute `PATH` entry is an executable that qualifies as Python 3.9 or newer. Relative and empty `PATH` entries are ignored. | Install Python 3.9 or newer or set `LLMTOOL_PYTHON` to its absolute path; make `python3` or `python` available on an absolute `PATH` entry, then run the command again. |
| `LLMTOOL_CORE_MISSING` | The packed core is incomplete: the `python` folder, `python_bootstrap.py`, `python/llmtool/__init__.py`, or `python/llmtool/entrypoint.py` is missing beside the launcher. The launcher does not fall back to another copy of llmtool. | Reinstall the complete llmtool package, then run the command again. |
| `LLMTOOL_LAUNCH_FAILED` | The launcher could not start the Python core process, or an unexpected error occurred in the launcher itself. | No further step is shown in `llmtool.js` or `python_bootstrap.py`; keep the code and the command and report it. |

## 1. Setup

The setup forms are:

```sh
llmtool setup --plan [--user-config <file>] [--project <key> --project-config <file>] [--json]
llmtool setup --apply --plan-digest <digest> [--user-config <file>] [--project <key> --project-config <file>] [--json]
llmtool setup
```

| Code | What it means | What to do next |
|---|---|---|
| `SETUP_CLI_INPUT_INVALID` | The file given to `--user-config` is missing, unreadable, not a regular file, or could not be read. | Put a readable regular JSON file at that path and run `llmtool setup --plan --user-config <file>` again. |
| `SETUP_CLI_PLAN_NOT_APPLIABLE` | `--apply` refused before any step ran because the plan is not appliable: a requested step refused, or a required doctor check failed. | Run `llmtool setup --plan` with the same options, fix the refused step or failed check shown in the plan, then plan and apply again with the new digest. |
| `SETUP_CLI_PLAN_DIGEST_MISMATCH` | The `--plan-digest` given to `--apply` is not the digest of the plan rebuilt now. Nothing was written. | Run `llmtool setup --plan` again and pass the new `plan_digest` to `llmtool setup --apply --plan-digest <digest>`. |
| `SETUP_GUIDED_TTY_REQUIRED` | The guided form needs both standard input and standard output to be a terminal. Nothing was written. | Run `llmtool setup` at a terminal, or use the non-interactive forms `llmtool setup --plan ...` and `llmtool setup --apply --plan-digest <digest> ...`. |
| `SETUP_GUIDED_ATTEMPTS_EXHAUSTED` | Three answers to a guided question were refused by the real plan code. Nothing was applied. | Fix the answer using the refusal code printed after each attempt, or build a valid input file and use `llmtool setup --plan --user-config <file>`. |
| `SETUP_GUIDED_INPUT_CLOSED` | Input ended before the guided form received an answer. Nothing was applied. | Run `llmtool setup` again at a terminal and finish the answers, or use the `--plan` and `--apply` forms. |

If a setup step is refused, the code on the refused step is that step's own code: for example a `project_register` step shows the registration codes in section 3. The plan's roles report is information only; a code in that report is handled as a code not listed here.

The `data_directories` step looks at every existing folder below your home folder on the way to each folder that llmtool keeps its files in. `llmtool setup --plan` shows the refused one of those as `entry=<name>`; the cause can be that folder or a folder above it.

| Code | What it means | What to do next |
|---|---|---|
| `DATA_DIR_WRITABLE` | A folder that llmtool keeps its files in, or a folder between it and your home folder, may be written to by your group or by others. On many Linux systems a new folder, such as `~/.config`, gets that right by itself. llmtool changes no rights by itself. | One more line on standard error names the folder and the command that takes the right away, for example `chmod go-w ~/.config`. Give that command, then plan again; if another folder has the same cause, the next plan names it. `--plan --json` does not show the line, and it is left out when the folder is outside your home folder or its name has special characters: then look at the folders with `ls -ld <folder>`. |

### Planning and applying the user settings

When `llmtool setup --plan --user-config <file>` or `llmtool setup --apply --user-config <file>` plans or applies the user settings, `user_config_plan.py` builds the plan without writing anything and `user_config_apply.py` writes only when the plan rebuilt under the per-user lock still has the confirmed digest. The refusal appears on the refused setup step, as described above.

| Code | What it means | What to do next |
|---|---|---|
| `USER_CONFIG_PLAN_INPUT_INVALID` | The input document does not match the required declaration: wrong type, missing required field, unknown field, a bad optional `single_ai_mode` or `reviewers` shape, or `roles` that does not name all five roles when `developer-routes.json` has no `roles` section yet. Nothing was written. | Correct the input JSON (the install guide describes the fields) and run `llmtool setup --plan --user-config <file>` again. |
| `USER_CONFIG_PLAN_INPUT_NOT_JSON` | The input is not strict UTF-8 JSON: invalid UTF-8 or JSON syntax, a UTF-8 byte-order mark, duplicate keys, or a non-finite number. Nothing was written. | Save the input as strict UTF-8 JSON without a byte-order mark, duplicate keys, or non-finite numbers, then run the plan again. |
| `USER_CONFIG_PLAN_INPUT_TOO_DEEP` | The input nests deeper than the allowed depth of 5. A `places` or `deployment` section may nest up to 64, but the rest of the input must still stay within 5. Nothing was written. | Reduce the nesting of the input document and run the plan again. |
| `USER_CONFIG_PLAN_INPUT_TOO_LARGE` | The input file is larger than 16 KiB (`MAX_INPUT_BYTES`). Nothing was written. | Shorten the input file to at most 16 KiB and run the plan again. |
| `USER_CONFIG_PLAN_DIR_INVALID` | The resolved per-user configuration directory cannot be used as a path: it contains a NUL character or is not absolute. Nothing was written. | Correct `XDG_CONFIG_HOME` or `HOME` so the configuration directory resolves to an absolute usable path, then run the plan again. |
| `USER_CONFIG_PLAN_ROUTE_ABSENT` | The input updates `developer_routes.gw-agent`, but the present `developer-routes.json` has no `gw-agent` route with a profile. A new `gw-agent` route is never added by the plan. Nothing was written. | Remove `gw-agent` from the input, or add the full `gw-agent` route to `developer-routes.json` by hand first, then run the plan again. |
| `USER_CONFIG_PLAN_SINGLE_AI_MODE_DIR_MISMATCH` | The input has `single_ai_mode`, but the resolved configuration directory is not the home default `<home>/.config/llmtool`. Nothing was written. | Remove `single_ai_mode` from the input, or use the home default configuration directory, then run the plan again. |
| `USER_CONFIG_PLAN_REVIEWERS_DIR_MISMATCH` | The input has `reviewers`, but the resolved configuration directory is not the home default `<home>/.config/llmtool`. Nothing was written. | Remove `reviewers` from the input, or use the home default configuration directory, then run the plan again. |
| `USER_CONFIG_PLAN_PLACES_DEPLOYMENT_DIR_MISMATCH` | The input has `places` or `deployment`, but the resolved configuration directory is not the home default `<home>/.config/llmtool`. The names `USER_CONFIG_PLAN_PLACES_DIR_MISMATCH`, `USER_CONFIG_PLAN_DEPLOYMENT_DIR_MISMATCH`, `USER_CONFIG_PLAN_EXTRA_DIR_MISMATCH`, and `USER_CONFIG_PLAN_LOCAL_SETTINGS_DIR_MISMATCH` are aliases with this same code string. Nothing was written. | Remove the `places` or `deployment` section from the input, or use the home default configuration directory, then run the plan again. |
| `USER_CONFIG_PLAN_FAILED` | An unexpected error stopped the plan and was not in the closed set of pass-through codes, so the plan module reported this one fallback code. Nothing was written. | No user action is shown in `user_config_plan.py`; keep the code and report it. |
| `USER_OVERRIDE_INVALID` | An existing per-user override file or its directory was refused by the override rules (for example a symlink, not a private regular file, too large, or changed during reading), or the planned bytes would exceed the resource size limit. Nothing was written. | Fix the file type and permissions or shorten the file as described in the install guide, then run the plan again. |
| `CONFIG_ENV_INVALID` | The per-user directory resolver refused an environment setting used to locate the configuration directory. Nothing was written. | Correct the configuration path environment (`XDG_CONFIG_HOME` and `HOME`) and run the plan again. |
| `xdg-config-home-not-absolute` | `XDG_CONFIG_HOME` is set to a value that is not an absolute path. Nothing was written. | Unset `XDG_CONFIG_HOME` or set it to an absolute path, then run the plan again. |

When the input has a `places` or `deployment` section, `user_config_places_plan.py` checks the planned bytes. It lists the following codes in `REFUSAL_CODES`: `PLACE_CATALOGUE_ABSENT` (the place catalogue module's constant, checked before planning a deployment) and the deployment check codes below. The checks themselves live in the place catalogue and deployment setting modules, which are not among the files this guide was written from, so the exact trigger of those codes is not shown here. The place catalogue module's other refusal codes are passed through in the same set but are not defined in `user_config_places_plan.py`.

| Code | What it means | What to do next |
|---|---|---|
| `PLACE_CATALOGUE_ABSENT` | While planning a deployment, the place catalogue check of `places.json` reported the catalogue absent. The code is referenced in `user_config_places_plan.py` through the place catalogue module's constant and listed in `REFUSAL_CODES`. | No next step is shown in the read files beyond supplying a usable `places` catalogue (in the input or a present `places.json`); keep the code and report it if it repeats. |
| `DEPLOYMENT_ABSENT` | The deployment check refused the planned `deployment.json`; the code is listed in `user_config_places_plan.py` `REFUSAL_CODES`, and its name says a deployment or a required part of it is absent. The exact trigger is not shown in the read files. | No next step is shown in the read files; keep the code and report it. |
| `DEPLOYMENT_JSON_INVALID` | The deployment check refused the planned `deployment.json` JSON; the code is listed in `user_config_places_plan.py` `REFUSAL_CODES`. The exact JSON rule is not shown in the read files. | No next step is shown in the read files; keep the code and report it. |
| `DEPLOYMENT_SHAPE_INVALID` | The deployment check refused the shape of the planned `deployment.json`; the code is listed in `user_config_places_plan.py` `REFUSAL_CODES`. The exact shape rule is not shown in the read files. | No next step is shown in the read files; keep the code and report it. |
| `DEPLOYMENT_UNKNOWN_ROLE` | The deployment check refused the planned `deployment.json` because it names an unknown role; the code is listed in `user_config_places_plan.py` `REFUSAL_CODES`. The accepted roles are not shown in the read files. | No next step is shown in the read files; keep the code and report it. |
| `DEPLOYMENT_UNKNOWN_PLACE` | The deployment check refused the planned `deployment.json` because it names a place not in the places catalogue; the code is listed in `user_config_places_plan.py` `REFUSAL_CODES`. | Check the place names against the planned or present `places` catalogue and run the plan again; no further next step is shown in the read files. |
| `DEPLOYMENT_DUPLICATE_PLACE` | The deployment check refused the planned `deployment.json` because a place is named more than once; the code is listed in `user_config_places_plan.py` `REFUSAL_CODES`. | Remove the duplicate place from the deployment document and run the plan again; no further next step is shown in the read files. |
| `DEPLOYMENT_READ_ONLY_COMMANDS` | The deployment check refused the planned `deployment.json` with this code about read-only commands; the code is listed in `user_config_places_plan.py` `REFUSAL_CODES`. The exact rule is not shown in the read files. | No next step is shown in the read files; keep the code and report it. |
| `DEPLOYMENT_LOCAL_ACK_REQUIRED` | The deployment check refused the planned `deployment.json` with this code about an acknowledgement for a local place; the code is listed in `user_config_places_plan.py` `REFUSAL_CODES`. The exact field is not shown in the read files. | No next step is shown in the read files; keep the code and report it. |
| `DEPLOYMENT_TOO_LARGE` | The deployment check refused the planned `deployment.json` as too large; the code is listed in `user_config_places_plan.py` `REFUSAL_CODES`. The size limit is not shown in the read files. | Reduce the size of the deployment document and run the plan again; no further next step is shown in the read files. |

The plan codes above can also be reported by `llmtool setup --apply --user-config <file>` because apply rebuilds the plan and passes a plan refusal through unchanged. `WORKER_POLICY_INVALID`, `WORKER_POLICY_CHANGED`, and `ROUTE_CONFIG_INVALID` also pass through from the plan and are explained in sections 2 and 6. The apply module itself adds two codes:

| Code | What it means | What to do next |
|---|---|---|
| `USER_CONFIG_APPLY_DIGEST_MISMATCH` | The `--apply` confirmation digest is not the digest of the plan rebuilt from the current state, either before any directory or lock is created or under the per-user lock. No planned file was written. | Run `llmtool setup --plan --user-config <file>` again and pass the new plan digest to `--apply`. |
| `USER_CONFIG_APPLY_FAILED` | Any other apply failure: a plan refusal whose code is not in the pass-through set, a configuration directory or ancestor that cannot be prepared (a symlink, a non-directory, creation failure, or lock refusal), a target that is a symlink or not a regular file, or a write failure. A plan refusal leaves files changed by no apply step unchanged. | No specific user action is shown in `user_config_apply.py`; check that the configuration directory and target files are real, user-owned regular files or directories, then plan and apply again. Keep the code and report it if it repeats. |

## 2. Doctor

`llmtool doctor` changes nothing. It prints one offline report; `llmtool doctor --json` prints the same report as JSON. A component has a fixed code and a status of `PASS`, `FAIL`, `NOT_RUN`, or `SKIPPED`. `overall` is `ready` only when readiness is good; `--strict` exits `1` when it is not ready. A ready report proves neither a sign-in nor that any model answers.

| Code | What it means | What to do next |
|---|---|---|
| `RUNTIME_PYTHON_UNSUPPORTED` | The Python running llmtool is older than 3.9. | Use Python 3.9 or newer as described in the install guide, then run `llmtool doctor` again. |
| `RUNTIME_PYYAML_MISSING` | PyYAML is not available to the active Python environment. | Use the installed package with its bundled PyYAML, or install PyYAML in the active Python environment as the report says, then run `llmtool doctor`. |
| `PLATFORM_UNSUPPORTED` | llmtool is running on an operating system other than macOS or Linux. | Run llmtool on macOS or Linux; native Windows is not supported. |
| `LLMTOOL_ARTIFACT_METADATA_MISSING` | The installation record beside an installed package is missing. | Reinstall the complete package as in the install guide, then run `llmtool doctor`. |
| `LLMTOOL_ARTIFACT_METADATA_INVALID` | The installation record is unreadable or not valid JSON or schema. | Reinstall the complete package as in the install guide, then run `llmtool doctor`. |
| `LLMTOOL_ARTIFACT_METADATA_CONFLICT` | An installation record conflicts with the checkout or installation layout. | Reinstall the package cleanly as in the install guide; for a source checkout, follow the install guide's note on the conflicting record. |
| `LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN` | Doctor could not determine whether the installed tree matches its installation record. | Reinstall the complete package as in the install guide, then run `llmtool doctor`. |
| `GIT_MISSING` | `git` was not found on `PATH`. | Install git and make it available on `PATH`, then run `llmtool doctor`. |
| `GH_CLI_MISSING` | The GitHub CLI (`gh`) was not found, so its check was skipped. | Install the GitHub CLI on `PATH` if you need GitHub operations, then run `llmtool doctor`. |
| `GH_AUTH_UNAUTHENTICATED` | `gh auth status` reported that the GitHub CLI is not signed in. | Sign in to the GitHub CLI as described in the install guide, then run `llmtool doctor`. |
| `GH_AUTH_NOT_RUN` | Sign-in was not checked because doctor was asked about a supplied home (as in a setup plan). | Run `llmtool doctor` in your own shell to check the sign-in there. |
| `GH_AUTH_TIMEOUT` | `gh auth status` did not finish in time. | Check that `gh` responds and sign in again if needed as in the install guide, then run `llmtool doctor`. |
| `GH_AUTH_ERROR` | `gh auth status` could not be started. | Check the GitHub CLI installation and permissions on `PATH`, then run `llmtool doctor`. |
| `AGENT_CLIS_NONE_AVAILABLE` | None of `claude`, `codex`, `agy`, or `opencode` is on `PATH`. This is a required check, so setup cannot be applied. | Install at least one supported agent CLI on `PATH`, then run `llmtool doctor` and `llmtool setup --plan` again. |
| `ROUTE_CONFIG_INVALID` | `developer-routes.json` failed route or model validation. | Correct `developer-routes.json` as described in the install guide, then run `llmtool roles` and `llmtool doctor`. |
| `DEVELOPER_ROUTES_INVALID` | The developer routes configuration could not be loaded or validated for a reason other than `ROUTE_CONFIG_INVALID`. | Correct `developer-routes.json` as described in the install guide, then run `llmtool roles` and `llmtool doctor`. |
| `WORKER_POLICY_MISSING` | `worker-dispatch.json` is missing, so every Worker is refused. | Restore it from a backup with `llmtool lifecycle restore <backup_dir>`, or create it with the setup apply form from a valid user-config file; do not leave it missing. Then run `llmtool doctor`. |
| `WORKER_POLICY_INVALID` | `worker-dispatch.json` is not a valid private file, or a row or value in it is invalid. Every Worker is refused. | Correct the file as described in the optional user settings guide, then run `llmtool doctor`. |
| `WORKER_POLICY_ENTRY_MISSING` | `worker-dispatch.json` does not contain a row for one or more Workers. | Add the missing rows as described in the optional user settings guide, or create the file again through the setup apply form, then run `llmtool doctor`. |
| `WORKER_POLICY_AMBIGUOUS` | Policy copies in different locations disagree, so no policy can be chosen. | Keep one intended policy and make the copies agree, then run `llmtool doctor`. |
| `WORKER_POLICY_CHANGED` | The policy file changed while it was being read. | Leave the file unchanged and run `llmtool doctor` again. |
| `WORKER_REPOSITORY_CONFIG_INVALID` | The repository configuration needed to judge dispatch policy is invalid. | Correct the repository values in your setup input as described in the install guide, plan setup again, and run `llmtool doctor`. |
| `PROVIDER_PROBE_NOT_RUN` | Provider connectivity and inference were not tested; doctor is offline. | No action is needed for doctor. Verify the provider yourself when you need it. |
| `PROJECT_REGISTRY_ABSENT` | No project is registered yet; this optional check was skipped. | Register a project with `llmtool project register <key> --plan --config <file>` if you need project-scoped operations. |
| `PROJECT_REGISTRY_MISSING` | The projects folder has entries, but `registry.json` is missing. | Restore a backup with `llmtool lifecycle restore <backup_dir>`; if you have no suitable backup, keep the code and report it rather than rebuilding the registry by hand. |
| `PROJECT_REGISTRY_PROJECTS_INVALID` | One or more registered projects have an invalid settings or trust file. | Run `llmtool project list` to see which key is refused, correct that project as described in section 3, or restore a backup with `llmtool lifecycle restore <backup_dir>`. |
| `OWNER_ANCHORS_MISSING` | The private `owner-anchors.json` file is missing. | Create `<home>/.config/llmtool/owner-anchors.json` with the two logins as described in the install guide, then run `llmtool doctor`. |
| `OWNER_ANCHORS_DIRECTORY_NOT_PRIVATE` | The folder holding `owner-anchors.json` is not a private folder owned by you. | Make `<home>/.config/llmtool` a real directory owned by you with permissions `0700`, then run `llmtool doctor`. |
| `OWNER_ANCHORS_UNSUPPORTED_PLATFORM` | Owner anchors require a supported POSIX platform. | Run llmtool on macOS or Linux. |
| `OWNER_ANCHORS_ANCESTOR_INVALID` | A directory leading to `owner-anchors.json` has invalid ownership or permissions. | Correct ownership and permissions on the directories leading to the file as the report says, then run `llmtool doctor`. |
| `OWNER_ANCHORS_INSIDE_WORKTREE` | The owner anchors folder is inside a Git worktree. | Keep `<home>/.config/llmtool` outside any Git worktree, then run `llmtool doctor`. |
| `OWNER_ANCHORS_FILE_NOT_PRIVATE` | `owner-anchors.json` is a symlink, has extra links, is not owned by you, or is not mode `0600`. | Replace it with a regular non-symlink file owned by you with permissions `0600`, then run `llmtool doctor`. |
| `OWNER_ANCHORS_TOO_LARGE` | `owner-anchors.json` is larger than the allowed size. | Replace it with a small valid document containing the required fields as described in the install guide, then run `llmtool doctor`. |
| `OWNER_ANCHORS_CHANGED_DURING_READ` | `owner-anchors.json` changed while doctor was reading it. | Leave the file unchanged and run `llmtool doctor` again. |
| `OWNER_ANCHORS_SCHEMA_INVALID` | `owner-anchors.json` does not have the required schema or fields. | Correct its fields as described in the install guide, then run `llmtool doctor`. |
| `OWNER_ANCHORS_SCHEMA_VERSION_UNSUPPORTED` | `schema_version` in `owner-anchors.json` is not a supported value. | Set `schema_version` to `1` as described in the install guide, then run `llmtool doctor`. |
| `OWNER_ANCHORS_IDENTITY_INVALID` | The check was not run as the owning user, for example through privilege escalation. | Run `llmtool doctor` as your own user without `sudo` or `su`. |
| `OWNER_ANCHORS_HOME_INVALID` | The home directory used for owner anchors is not a canonical absolute path. | Use a canonical absolute home directory and run `llmtool doctor` again. |
| `OWNER_ANCHORS_MALFORMED` | `owner-anchors.json` is not valid UTF-8 JSON. | Fix its JSON syntax and encoding as described in the install guide, then run `llmtool doctor`. |
| `GITHUB_IDENTITY_INVALID` | The owner and AI GitHub logins are missing, invalid, or not distinct. | Set two distinct valid GitHub logins in `owner-anchors.json`, then run `llmtool doctor`. |
| `AI_GH_CONFIG_MISSING` | `<home>/.config/gh-ai` does not exist. | Create that private folder and sign in the AI account there as described in the install guide, then run `llmtool doctor`. |
| `AI_GH_CONFIG_SYMLINK` | `<home>/.config/gh-ai` is a symlink. | Replace it with a real private directory owned by you, then run `llmtool doctor`. |
| `AI_GH_CONFIG_NOT_DIRECTORY` | `<home>/.config/gh-ai` exists but is not a directory. | Replace that path with a real private directory owned by you, then run `llmtool doctor`. |
| `AI_GH_CONFIG_NOT_OWNED` | `<home>/.config/gh-ai` is not owned by you. | Make the directory owned by you, then run `llmtool doctor`. |
| `AI_GH_CONFIG_UNREADABLE` | Doctor could not inspect `<home>/.config/gh-ai`. | Fix its permissions so you can inspect it, then run `llmtool doctor`. |
| `CONFIG_INVALID` | The optional `config.yaml` could not be loaded or has invalid fields. | Fix `config.yaml` as described in the install guide, then run `llmtool doctor`. |
| `STORE_UNSAFE` | The diagnostics store directory has unsafe permissions or ownership. | Fix the diagnostics store directory's ownership or permissions as the report says, then run `llmtool doctor`. |
| `STORE_UNAVAILABLE` | The diagnostics store is not accessible or not valid. | Make the diagnostics store directory accessible and valid as the report says, then run `llmtool doctor`. |

## 3. Registering and updating a project

The registration commands are:

```sh
llmtool project register <key> --plan --config <file>
llmtool project register <key> --apply --config <file> --plan-digest <digest>
```

The update commands are:

```sh
llmtool project update <key> --plan --config <file>
llmtool project update <key> --apply --config <file> --plan-digest <digest>
```

You can inspect registered keys with `llmtool project list`. Registration and update take no lock and write nothing in the `--plan` form. Each has a commit point in `registry.json`; a refusal before that point leaves at most an unreferenced `projects/<key>/` folder or a temporary file. An update can change only `checks`, `data_class`, and `allowed_providers`; any update makes existing external-write consent lapse.

### Config file and check validation

| Code | What it means | What to do next |
|---|---|---|
| `PLAN_CONFIG_INVALID` | The config file is missing, unreadable, not a private regular file, not strict JSON, lies inside `canonical_root` or `workspace_root`, has an unknown or observed-only field, gives only one of `data_class` and `allowed_providers`, or, for an update, names a field other than `checks`, `data_class`, and `allowed_providers`. Nothing was written. | Fix the file path, permissions, location, or fields, then run the same `--plan` command again. |
| `PROJECT_CHECKS_INVALID` | `checks` is not a list. | Make `checks` a JSON array, or `[]` for a project with no checks. |
| `PROJECT_CHECK_INVALID` | A check entry is not an object, or has a field other than `name`, `mode`, `command`, `github_check`, or `required`. | Use an object with only the allowed fields for its mode. |
| `PROJECT_CHECK_NAME_MISSING` | A check has no usable `name`. | Give the check a non-empty printable name. |
| `PROJECT_CHECK_NAME_INVALID` | A check `name` is not text or contains a control character. | Use printable text for `name`. |
| `PROJECT_CHECK_NAME_DUPLICATE` | Two checks have the same `name`. | Give each check a unique `name`. |
| `PROJECT_CHECK_REQUIRED_ONLY` | `required` is present with a value other than `true`. | Omit `required` or set it to `true`. |
| `PROJECT_CHECK_TARGET_MISSING` | A check has neither `command` nor `github_check`. | Add `github_check` for a GitHub check, or `command` for a local or remote check. |
| `PROJECT_CHECK_CONFLICTING_TARGET` | A check has both `command` and `github_check`. | Keep only the target that matches the mode. |
| `PROJECT_CHECK_FIELD_MODE_MISMATCH` | A GitHub-mode check has `command`, or a local or remote check has `github_check`. | Use `github_check` with `"github"`, and `command` with `"local"` or `"remote"`. |
| `PROJECT_CHECK_COMMAND_INVALID` | `command` is not a non-empty list of non-empty text strings. | Give every argument as a non-empty string, or remove `command` from a GitHub check. |
| `PROJECT_CHECK_GITHUB_CHECK_INVALID` | `github_check` is not a non-empty printable text name. | Put the exact GitHub check name as a non-empty string. |
| `PROJECT_CHECK_GITHUB_UNTRUSTED` | `github_check` is not covered by a trusted workflow in `ci_trust`, or `ci_trust` did not pass its rules. | Check the spelling against GitHub and the workflow's `code_check` or `docs_check`, and follow the [GitHub checks guide](./a13-github-checks.md) for `ci_trust` and runner fields. |
| `EXECUTION_MODE_MISSING` | A check entry has no `mode`. | Add the check's `mode`. |
| `EXECUTION_MODE_MULTIPLE` | A check entry supplied more than one execution mode. | Give exactly one `mode`. |
| `EXECUTION_MODE_INVALID` | The check `mode` is not an accepted value. | Use `"github"`, `"local"`, or `"remote"`. |
| `TRUST_SCHEMA_INVALID` | A value in the assembled settings, or the `target_branch` in Git's branch-name check, failed schema validation. | Fix the named field (for example `target_branch`) and run the same `--plan` command again. |
| `TRUST_ANCESTOR_INVALID` | A directory leading to or inside the user configuration folder is not a safe owner-only directory, or the projects folder could not be listed safely. A frequent cause on Linux is a `~/.config` folder that your group or others may write to. | If that is the cause, `llmtool project register`, `llmtool setup --plan` (text form) and `llmtool setup --apply` print one more line that names the folder and the command that takes the right away: `chmod go-w ~/.config`. llmtool changes no rights by itself. Give that command, then run the same command again. Without that line, fix ownership and permissions of the configuration folder as described in the install guide, then run the same command again. |
| `TRUST_TOO_LARGE` | The trust document or registry document would exceed the allowed file size. | Reduce the settings (for example the number or size of check entries) and run the same `--plan` command again. |

### Registration plan and apply

| Code | What it means | What to do next |
|---|---|---|
| `PROJECT_SELECTION_REQUIRED` | No project key was given. | Run `llmtool project register <key> --plan --config <file>` with a key. |
| `PROJECT_KEY_INVALID` | `<key>` is not a valid project key. | Use 1 to 64 lowercase letters, digits, or hyphens, with no leading or trailing hyphen, then run the same command again. |
| `PROJECT_KEY_COLLISION` | `<key>` matches an already registered key or an existing entry under `projects/` (including an orphan folder), ignoring ASCII case. | Choose a different key and run the plan again; do not delete another project's folder to reuse a key. |
| `PROJECT_REGISTRY_MISSING` | The projects folder has entries but `registry.json` is missing. | Restore a backup with `llmtool lifecycle restore <backup_dir>`; if you have none, keep the code and report it. |
| `PROJECT_REGISTRY_INVALID` | `registry.json` is invalid or unreadable. | Restore a valid backup with `llmtool lifecycle restore <backup_dir>`; if you have none, keep the code and report it rather than rebuilding the registry by hand. |
| `PROJECT_INPUT_REQUIRED` | The command was given neither `--plan` nor `--apply`, or `--apply` was given a missing, malformed, or non-matching `--plan-digest`. Nothing was written. | Run `llmtool project register <key> --plan --config <file>` and pass the printed `plan_digest` to `--apply --plan-digest <digest>`. |
| `PROJECT_IDENTITY_UNVERIFIED` | GitHub could not be queried or returned an invalid repository or user response. | Check the AI account's `gh` sign-in in `<home>/.config/gh-ai`, `tools.gh_path`, and access to the repository as described in the install guide, then run the plan again. |
| `PROJECT_GITHUB_IDENTITY_MISMATCH` | The signed-in AI GitHub user does not match `github_identity` in the config file. | Sign in as the matching AI account as described in the install guide, or correct `github_identity`, then run the plan again. |
| `PROJECT_UNIQUENESS_UNVERIFIED` | llmtool could not verify that the repository and roots are unique, for example because a registered project's trust file is missing or invalid, or a root or legacy identity could not be read. | Check the registered projects with `llmtool project list` and `llmtool doctor`, fix the unreadable or invalid project or path, then run the plan again. |
| `PROJECT_IDENTITY_COLLISION` | The repository (`repository_id` or slug) or a root directory, including a device/inode alias, is already registered to another project. | Do not register the same repository or roots twice. Use another repository or roots, or inspect the existing keys with `llmtool project list`. |
| `PROJECT_LEGACY_MIGRATION_REQUIRED` | The proposed roots overlap an unmigrated legacy trust file. | Keep the new roots separate from the legacy project; legacy migration itself is not provided by these commands, so report this code if you need that migration. |
| `TRUST_CHANGED_DURING_RUN` | An input, the registry, or an observed value changed between `--plan` and `--apply` (or while the lock was held). Nothing was committed. | Run `--plan` again and pass the new `plan_digest` to `--apply`. |
| `PROJECT_REGISTRY_LOCKED` | The exclusive registry lock could not be acquired in time. Nothing was written. | Wait for any other llmtool command to finish, check permissions on `<home>/.config/llmtool`, then run the command again (plan again if the digest no longer matches). |
| `PROJECT_DIRECTORY_NOT_PRIVATE` | A directory that must be private for the write is not private or not owned by you. | Fix the ownership and `0700` permissions of `<home>/.config/llmtool` and its projects folder as described in the install guide, then plan again. |
| `PROJECT_WRITE_FAILED` | A file or directory write failed before the registry commit point. | Check permissions and free space on `<home>/.config/llmtool`, then plan and apply again. |
| `TRUST_HOME_INVALID` | The home directory used for the write is not an absolute normalized path. | Use a normal absolute home directory (check `HOME`) and run the command again. |

### Update plan and apply

| Code | What it means | What to do next |
|---|---|---|
| `PROJECT_NOT_REGISTERED` | `<key>` is not in the registry. | Check the keys with `llmtool project list`; register the project first if it is new. |
| `TRUST_MISSING` | The registered project's present trust file could not be found. | Do not recreate or edit the trust file by hand; restore a backup with `llmtool lifecycle restore <backup_dir>`. If you no longer need the project on the list, you may take it off as in section 5. |
| `PROJECT_TRUST_DIGEST_MISMATCH` | Neither the present trust file nor the kept `trust.previous.json` matches the digest recorded in `registry.json`; a settings file edited by hand is never adopted. | Do not edit the trust file to match. Restore a matching backup with `llmtool lifecycle restore <backup_dir>`; if you have none, keep the code and report it rather than editing the trust file. |
| `PROJECT_SETTINGS_UNCHANGED` | The config file does not change any of `checks`, `data_class`, and `allowed_providers` compared with the registered settings. | Change at least one of those fields in the config file, or do not run the update. |
| `PROJECT_SETTINGS_UPDATE_INCOMPLETE` | An earlier update stopped between replacing `trust.json` and updating `registry.json`; every command refuses this project until the same update is completed. | Run `llmtool project update <key> --plan --config <file>` and `llmtool project update <key> --apply --config <file> --plan-digest <digest>` for the same update again; the plan will name `trust.previous.json` as its base. Do not edit either trust file by hand. |
| `PROJECT_INPUT_REQUIRED` | `--plan` or `--apply` was omitted, or `--apply` got a missing, malformed, or non-matching `--plan-digest`. Nothing was written. | Run `llmtool project update <key> --plan --config <file>` and pass its `plan_digest` to `--apply`. |
| `TRUST_CHANGED_DURING_RUN` | The plan built again under the lock, or the registry or an input, changed since the plan was made. Nothing was committed. | Run `--plan` again and pass the new `plan_digest` to `--apply`. |
| `PROJECT_REGISTRY_LOCKED` | The exclusive registry lock could not be acquired in time. Nothing was written. | Wait for other llmtool commands to finish, check permissions on `<home>/.config/llmtool`, then run the command again. |
| `PROJECT_WRITE_FAILED` | The settings and registry were not changed because a write failed before the commit point. | Check permissions and free space on `<home>/.config/llmtool`, then plan and apply again. |
| `TRUST_HOME_INVALID` | The home directory used for the write is not an absolute normalized path. | Use a normal absolute home directory (check `HOME`) and run the command again. |

### Creating a worktree of a registered project

```sh
llmtool project worktree <key> --name <name> --route <route> --branch <branch> --base-sha <commit>
```

The project key may also be given with `--project <key>`. The command runs the D6 lifecycle script (`scripts/d6_worktree_lifecycle.py`) for that registered project with no shell and passes its fixed refusal code through. When the script loads the selected project's registration and trust file, the project selection and trust codes from sections 2 and 3 can also be printed unchanged. The command itself has these two codes:

| Code | What it means | What to do next |
|---|---|---|
| `PROJECT_WORKTREE_FAILED` | The command could not locate or run the D6 lifecycle script, the script exited non-zero without a fixed D6 refusal (for example with a traceback), or its output had no valid ready line for this project key and worktree name. | No next step is shown in `project_cli.py`; keep the code and the command and report it. |
| `PROJECT_WORKTREE_TIMEOUT` | The D6 lifecycle script did not finish within 180 seconds (`PROJECT_WORKTREE_TIMEOUT_SECONDS`). | No next step is shown in `project_cli.py` beyond the timeout; check whether the project's Git or filesystem is stalled, then run the command again or report the code. |

The lifecycle script adds these codes for a project worktree. Every refusal comes before the worktree is made, except where a row says otherwise.

| Code | What it means | What to do next |
|---|---|---|
| `D6_PROJECT_CONTEXT_INVALID` | The project key or the loaded project context is not valid for a project worktree, or the context modules needed to check it could not be loaded. | Check the registration with `llmtool project list` and `llmtool doctor`; no other next step is shown in the script. Keep the code and report it. |
| `TRUST_UNSUPPORTED_PLATFORM` | The command was not run on a supported POSIX platform. | Run llmtool on macOS or Linux. |
| `TRUST_IDENTITY_INVALID` | The command was not run as your own non-root user (for example through `sudo`, `su`, or as root). | Run `llmtool project worktree` as your own user without `sudo` or `su`. |
| `TRUST_HOME_INVALID` | Your user's home directory is missing, is not absolute, or is not a normalized real path. | Use a canonical absolute home directory and run the command again. |
| `TRUST_CHANGED_DURING_RUN` | The project's trust file changed between the first read and the re-read under the lifecycle lock. Nothing was created. | Leave the trust file unchanged and run the command again. |
| `D6_REPOSITORY_INVALID` | The project's canonical root is missing, is not the registered repository root, or does not have the expected `.git` folder at that root. | Check that the registered project root and repository exist as registered with `llmtool project list`; do not edit the trust file by hand. If the registration names the wrong root, register the correct project under a new key. |
| `D6_COMMON_DIR_INVALID` | The repository's Git common directory is not an absolute real `.git` directory at the project root. | No next step is shown in the script; keep the code and report it. |
| `D6_ORIGIN_INVALID` | The project repository's origin fetch or push URL does not match the registered project's allowed origins, or the origin binding could not be verified. | Make the `origin` fetch and push URLs match the registered repository, then run the command again. |
| `D6_PROJECT_GIT_PROGRAM_CONFIGURED` | The project repository's Git settings name a program (for example a clean or process filter, a diff text converter or command, a merge driver, an include, a submodule, an alias, a pager, or a credential helper), or those settings could not be read. The script refuses to run Git on such a repository. | Remove the configured program from the project repository's Git settings, then run the command again. Do not try to bypass this check. |
| `D6_TASK_INPUT_INVALID` | The worktree name, route, branch, or base commit is not in the accepted form: the name (also used as session and lease reference) must be lowercase letters, digits, or hyphens up to 96 characters and must start with a letter or digit; the route must match the script's route pattern; the branch must be non-empty, must not start with `-` or contain `@{`, and must pass `git check-ref-format refs/heads/<branch>`; the base must be 40 lowercase hexadecimal characters. | Supply a valid worktree name, route, branch, and full 40-character lowercase commit SHA, then run the command again. |
| `D6_BASE_UNAVAILABLE` | The base commit is not a commit in the project's repository, for example because the branch or commit has not been fetched. | Fetch the project's branch so the commit exists in the project repository (the command prints that the main branch of the project has to be fetched first), then run the command again with the fetched commit. |
| `D6_BRANCH_EXISTS` | A local branch named `<branch>` already exists in the project's repository. | Choose a branch name that does not already exist in the repository and run the command again. |
| `D6_TASK_ALREADY_EXISTS` | The worktree folder `<tasks_root>/<name>` or its lifecycle record already exists, so a folder or record is in the way. | Choose a different worktree name; do not delete or edit lifecycle records by hand. |
| `D6_PATH_UNAVAILABLE` | A required folder could not be created or inspected, for example the lifecycle registry folder could not be made or the project's tasks root is missing. | Check that the project's tasks root and its `.git/llmtool-worktrees` folder exist and are readable and writable by you, then run the command again. |
| `D6_PATH_INVALID` | A required folder (the project's tasks root or its lifecycle registry) exists but is a symlink or is not a real directory owned by you with mode `0700`. | Correct ownership and mode on that folder to your user and `0700` as the script requires; do not make it open to everyone. Then run the command again. |
| `D6_REGISTRY_LOCK_UNAVAILABLE` | The lifecycle lock file in `<git-common-dir>/llmtool-worktrees/.lifecycle.lock` could not be created, opened, or locked. | Check permissions on the registry folder and the lock file, then run the command again; no other next step is shown in the script. |
| `D6_GIT_UNAVAILABLE` | Git could not be started, or a read-only Git command timed out. The script runs `/usr/bin/git` with short timeouts for read-only commands. | Check that Git is available at `/usr/bin/git` and that the project repository responds, then run the command again. |
| `D6_GIT_REJECTED` | A required Git command in the project's repository failed. | Check the project repository's state, then run the command again; if it repeats, keep the code and report it. |
| `D6_TREEGUARD_CREATE_UNAVAILABLE` | TreeGuard's create command could not be started, or llmtool's own TreeGuard package needed for a project worktree is missing or incomplete. | No next step is shown in the script; keep the code and report it. |
| `D6_TREEGUARD_CREATE_REFUSED` | TreeGuard refused the create request: its command builder refused the arguments, or TreeGuard answered `REFUSED` (for example for a conflicting worktree folder, branch, or base). `llmtool project worktree` prints this fixed code and does not pass on the separate TreeGuard detail line. | Check the worktree folder, branch, and base commit for a conflict, then run the command again; keep the code and report it if it repeats. |
| `D6_TREEGUARD_CREATE_UNTRUSTED` | TreeGuard's answer to create was missing, malformed, or could not be trusted. The answer was not accepted. | Inspect the worktree folder and lifecycle record before retrying; keep the code and report it. |
| `D6_TREEGUARD_CREATE_TIMEOUT` | TreeGuard's create command did not finish within the timeout (600 seconds). | Inspect whether the worktree folder was created before retrying; no other next step is shown in the script. Keep the code and report it if it repeats. |

## 4. Consent

```sh
llmtool consent grant <key> --operation <operation> [--operation <operation> ...]
llmtool consent show <key>
llmtool consent revoke <key>
```

All three actions are interactive. `grant` and `revoke` ask you to type an exact confirmation; any other answer declines without saving or revoking. `show` and `revoke` read the recorded consent for the selected project.

| Code | What it means | What to do next |
|---|---|---|
| `INTERACTIVE_TERMINAL_REQUIRED` | Standard input and standard error are not both terminals, or the prompt device `/dev/tty` could not be opened. Nothing was written to stdout and no consent was recorded or removed. | Run the same consent command (`llmtool consent grant`, `llmtool consent show`, or `llmtool consent revoke`) in an interactive terminal. |
| `CONFIRMATION_DECLINED` | You did not type the exact required confirmation, or input ended. Nothing was saved or revoked. | Run the same command again and type the exact confirmation shown on the terminal, or leave consent as it is. |
| `CONSENT_STORE_INVALID` | The stored consent record could not be judged against the project's registered trust digest. Nothing was saved or revoked. | No user action is seen in the code for this refusal; do not edit the stored consent record by hand, and report the code. |
| `CONSENT_REFUSED` | A refusal occurred whose own code was not a plain upper-case code (for example an invalid configuration path setting). Nothing was saved or revoked. | Check your configuration path settings (for example that `XDG_CONFIG_HOME` is unset or absolute), then run the same command again; report the code if it repeats. |

A missing or invalid project key, an unregistered key, or a project whose settings no longer match the registry is refused with the project-selection code from section 3, not a consent-specific code. After any project settings update, earlier consent lapses and must be granted again.

## 5. Taking a project off the list

```sh
llmtool project unregister <key> --plan
llmtool project unregister <key> --apply --plan-digest <digest>
```

Only the project's entry in `registry.json` is removed. Nothing on disk is deleted: the project folder, Task records, worktrees, and repository stay in place.

| Code | What it means | What to do next |
|---|---|---|
| `PROJECT_INPUT_REQUIRED` | Neither `--plan` nor `--apply` was given, or `--apply` got a missing, malformed, or non-matching `--plan-digest`. Nothing was written. | Run `llmtool project unregister <key> --plan` and pass its `plan_digest` to `--apply --plan-digest <digest>`. |
| `PROJECT_NOT_REGISTERED` | `<key>` is not on the registry. | Check the keys with `llmtool project list`; if the key is already absent, nothing more is needed. |
| `PROJECT_KEY_INVALID` | `<key>` is not a valid project key. | Use a valid key from `llmtool project list`. |
| `PROJECT_TASKS_UNFINISHED` | The project still has unfinished Tasks, or Task records that could not be read or judged as ended (their number is printed as `unfinished_tasks=<N>`). Nothing was written. | Finish or end those Tasks first, then run `llmtool project unregister <key> --plan` again. |
| `PROJECT_TASKS_UNREADABLE` | The Task records could not be listed at all, so no count could be given. Nothing was written. | Check that the project's tasks folder exists and is readable by you, then run `--plan` again. |
| `PROJECT_LEGACY_MIGRATED` | The project is named by the migration marker in `registry.json`. | Nothing in these commands takes such a project off the list; rollback is a separate operation not provided here. Leave the project registered. |
| `TRUST_CHANGED_DURING_RUN` | `registry.json` or the project's Task records changed between plan and apply, or while the lock was held. Nothing was written. | Run `--plan` again and pass the new `plan_digest` to `--apply`. |
| `PROJECT_REGISTRY_LOCKED` | The exclusive registry lock could not be acquired in time. Nothing was written. | Wait for other llmtool commands to finish, check permissions on `<home>/.config/llmtool`, then run the command again. |
| `PROJECT_WRITE_FAILED` | `registry.json` could not be replaced before the commit point. | Check permissions and free space on `<home>/.config/llmtool`, then plan and apply again. |

## 6. Starting a Developer for the project

A Developer for a registered project is started through the `llmtool task` actions (`llmtool task delegate`, or `llmtool task advance <task-id>` on an existing Task). The dispatch policy in `worker-dispatch.json` is read again on every dispatch. A new user's policy has every Worker `PAUSED`. The project selection must agree with the project recorded on the Task and on the worktree.

| Code | What it means | What to do next |
|---|---|---|
| `OWNER_PAUSED` | The Worker's policy row is `PAUSED` (the default for a new user, or a pause you set). No Worker was started. | In an installed copy, set that Worker's row to `ALLOWED` as described in the [optional user settings guide](./optional-user-settings.md), then run `llmtool doctor` and start the Task again. |
| `OWNER_ASSIGNMENT_REQUIRED` | The Worker's row allows it only for a named Owner assignment, and this Task and assignment reference did not match an entry. No Worker was started. | Use the exact Owner-assigned Task and reference, or in an installed copy set the local setting row described in the optional user settings guide. Otherwise report the code. |
| `WORKER_POLICY_MISSING` | `worker-dispatch.json` is missing, so every Worker is refused. | Restore it with `llmtool lifecycle restore <backup_dir>` or create it through the setup apply form; do not leave it missing. Then run `llmtool doctor`. |
| `WORKER_POLICY_INVALID` | `worker-dispatch.json` is not valid or one of its rows is invalid, so every Worker is refused. | Correct the policy as described in the optional user settings guide, then run `llmtool doctor`. |
| `WORKER_POLICY_ENTRY_MISSING` | The policy has no row for the Worker being dispatched. | Add the missing Worker rows as described in the optional user settings guide, or create the policy again through setup, then run `llmtool doctor`. |
| `WORKER_POLICY_AMBIGUOUS` | Policy copies in different locations disagree, so no policy can be chosen. | Keep one intended policy and make the copies agree, then run `llmtool doctor`. |
| `WORKER_POLICY_CHANGED` | The policy file changed while it was being read. | Leave the file unchanged and start the Task again. |
| `WORKER_REPOSITORY_CONFIG_INVALID` | The repository configuration needed to judge dispatch policy is invalid. | Correct the repository values in your setup input as described in the install guide, plan setup again, and run `llmtool doctor`. |
| `PROJECT_MODE_MISMATCH` | The selected project, the Task's recorded project, and the worktree's recorded project do not all agree, or the worktree does not belong to the selected project's canonical repository. Nothing was done. | Use the Task's own worktree from the project's canonical repository, and make sure the same project key is selected everywhere; check keys with `llmtool project list`. |
| `PROJECT_SELECTION_UNAVAILABLE` | The selected project's registered trust file could not be read or no longer matches the selected settings. Nothing was done. | Check `llmtool project list` and `llmtool doctor`; if the project was unregistered or its settings changed, register or update it and start the Task again. |
| `PROJECT_STEP_UNSUPPORTED` | `llmtool task advance` reached a step or option that is not supported for a registered project (project mode supports publish and the project merge path, not the own-mode merge or PR options). Nothing was done by that step. | Run the supported project path with `llmtool task advance <task-id>` without the unsupported option; if a normal step is refused this way, keep the code and report it. |
| `PROJECT_GITHUB_CLI_UNSUPPORTED` | A GitHub CLI call outside the project publish path was refused before it ran. | No user action is seen in the code for this refusal; nothing was changed. Keep the code and report it. |
| `D6_BINDING_UNAVAILABLE` | The Task's worktree registration or binding could not be read or is not in a usable state. Nothing was done. | Inspect the Task with `llmtool task show <task-id>`; do not recreate or edit Task records by hand. If the worktree is missing or damaged, keep the code and report it. |

## 7. Publishing

Publishing is part of `llmtool task advance <task-id>`. In project mode it runs through the project's protected Git and GitHub path. It checks the registered permissions and target branch, stages only paths in the Task's write scope, screens the added content, runs the project's local checks, records the result, pushes the Task branch, and opens or reuses one pull request. A refusal can happen before or after some of those effects; where a row notes an effect, that effect stays.

| Code | What it means | What to do next |
|---|---|---|
| `PROJECT_PERMISSION_DENIED` | The registered project's `permissions` does not allow the operation being attempted (`worktree_write`, `branch_push`, `pull_request_write`, or `merge`). Nothing was done for that operation. | `llmtool project update` cannot change permissions. Either do that step on GitHub yourself, or register a new project under a new key with the needed permission set to `true`; do not edit `trust.json` by hand. |
| `PUBLISH_BINDING_UNAVAILABLE` | The Task's worktree binding, write paths, or base for publishing is missing or unusable. Nothing was committed or pushed. | Inspect the Task with `llmtool task show <task-id>`; do not edit Task records by hand. If the binding is missing, report the code. |
| `PUBLISH_D6_MISMATCH` | The worktree path or branch does not match the Task's registered worktree, or a bound pull request conflicts with local edits. Nothing was committed or pushed. | Use the Task's own registered worktree and branch; resolve the conflicting local edits through the normal Task flow (a retry on a bound conflict never publishes local edits). Report the code if it repeats. |
| `PUBLISH_PROTECTED_BRANCH` | The Task branch is a protected branch such as `main`, `master`, `default`, or the project's registered target branch. Nothing was committed or pushed. | Start the work on a normal Task branch from the registered target branch; do not publish directly to the protected branch. |
| `PUBLISH_IGNORED_STRAY` | Ignored Python cache files (`__pycache__` or `.pyc`) were found in the worktree. Nothing was committed or pushed. | Remove those stray cache files from the worktree, then run `llmtool task advance <task-id>` again. |
| `PUBLISH_OUT_OF_SCOPE` | One or more changed paths are outside the Task's `write_paths`. Nothing was committed or pushed. | Remove the out-of-scope changes, or start a new Task whose write scope includes them; do not edit the Task record by hand. Then run `llmtool task advance <task-id>` again. |
| `PUBLISH_NO_NEW_COMMIT` | The Developer result adds no commit over its base (the branch may equal `main`). Nothing was pushed or opened. | Ask the Developer for a changed commit, then run `llmtool task advance <task-id>` again. |
| `PUBLISH_NON_FAST_FORWARD` | The remote branch holds commits the local Task head does not. Project mode never adopts a remote merge automatically. Nothing was pushed. | Bring the remote commits into the Task branch through the normal branch-update flow (for example `llmtool task update-branch`), then run `llmtool task advance <task-id>` again. Never force-push. |
| `PUBLISH_REMOTE_UNAVAILABLE` | The remote branch or main answer from `origin` was malformed. Nothing was pushed. | Check the `origin` remote, network, and AI GitHub sign-in as described in the install guide, then run `llmtool task advance <task-id>` again. |
| `PUBLISH_COMMAND_FAILED` | A required Git command in the worktree failed or returned unreadable output. Nothing after that command was done. | Check the worktree and the Git operation, then run `llmtool task advance <task-id>` again. If it repeats, keep the code and report it. |
| `DEVELOPER_OUTPUT_SENSITIVE` | The sensitive-content screen found credential-like or other sensitive content in the added change. Nothing was recorded or pushed by this publish. The matched text is never printed. | Do not reword or reshape the content to pass the screen. Remove the sensitive material if it was added by mistake, keep the code and command, and report the refusal to the maintainer. |
| `PUBLISH_SOURCE_UNAVAILABLE` | The screen could not read the pre-image of a changed file from Git history, so the sensitive screen could not run. Nothing was recorded or pushed. | Check that the worktree history is intact, then run `llmtool task advance <task-id>` again; report the code if it repeats. |
| `PUBLISH_RESULT_RECORD_FAILED` | The Developer result could not be recorded on the worktree lifecycle record. Nothing was pushed. | Check worktree permissions and state, then run `llmtool task advance <task-id>` again; do not edit records by hand. Report the code if it repeats. |
| `PUBLISH_HEAD_MOVED` | The local or remote head changed, or did not match the expected pushed head, during publish. If a newly created pull request had moved, it may have been closed and left pushed; in that case the operation record says so. | Run `llmtool task advance <task-id>` again to publish the current head. If a moved pull request was closed, publish again and a later publish may open a new pull request. Do not force-push. |
| `PUBLISH_PUSH_FAILED` | The push to `origin` failed. The fixed cause word beside the code says which kind of failure it was (for example a non-fast-forward, a rejected update, authentication, network, or the runner); the message states the next step for that cause. | Follow the cause word in the message: fix authentication or network, update the branch for a non-fast-forward, or check branch rules and hooks. Then run `llmtool task advance <task-id>` again. Never force-push or get around branch protection. |
| `PUBLISH_GITHUB_FAILED` | A GitHub pull request list, create, or view call failed or returned an unexpected answer. Nothing further was done. | Check the AI GitHub sign-in and repository access, and inspect GitHub for an existing pull request before retrying. Then run `llmtool task advance <task-id>` again. |
| `PUBLISH_MOVED_PR_OPEN` | A newly created pull request was found with a different head or could not be verified against this publish, and it was left open and unchanged (a record comment may have been attempted or posted). This call did not close it. | Inspect the pull request on GitHub; a later publish treats it as existing. Reconcile the branch and pull request, then run `llmtool task advance <task-id>` again. Do not force-push. |
| `PUBLISH_BOUND_PR_UNAVAILABLE` | A repair publish could not find the bound pull request that was open. Nothing was published for this attempt. | Check the pull request on GitHub and the Task with `llmtool task show <task-id>`; do not edit records by hand. Report the code if it persists. |
| `PUBLISH_BOUND_PR_MISMATCH` | The open pull request found is not the pull request bound to this Task. Nothing was pushed or changed. | Inspect the Task and pull request, then report the code; do not edit Task records by hand. |
| `PUBLISH_FAILED` | An unexpected error stopped the project repair publish. The pull request was not recorded. | Check the Task and worktree state, then run `llmtool task advance <task-id>` again; if it repeats, keep the code and report it. |
| `PUBLISH_PR_RECORD_FAILED` | The pull request exists on GitHub, but recording it on the Task failed. | Inspect the Task with `llmtool task show <task-id>` and the pull request on GitHub; do not edit Task records by hand. Keep the code and report it. |
| `PUBLISH_OPERATION_RECORD_FAILED` | The publish operation could not be stored after a refusal that carries a pull request operation record. | Check permissions and space for the Task store, keep the code and report it. |

## 8. The local and the GitHub checks

Local checks run during publish on a clean export of the exact head. A local check that exits non-zero is stored as a failed result; a timeout is stored as not finished. GitHub checks are read at merge time through the AI account's verified `gh` sign-in and must match the configured trusted workflow and exact head. A check that is failed, pending, missing, or unknown never counts as passed.

| Code | What it means | What to do next |
|---|---|---|
| `PROJECT_CHECK_FAILED` | A configured local check exited non-zero on the exact head. The failure is stored and nothing was pushed or merged by this publish. | Fix the code, make a new commit in the Task, and run `llmtool task advance <task-id>` again. |
| `PROJECT_CHECK_NOT_FINISHED` | A configured local check timed out and did not finish. The result is stored as not finished, and nothing was pushed or merged. | Fix the hanging or too-slow check, make a new commit in the Task, and run `llmtool task advance <task-id>` again. |
| `PROJECT_DECLARED_CHECKS_REFUSED` | The project's declared checks were refused as a whole: for example a `remote`-mode check is configured, the checks list is invalid, the project trust changed during the step, or the check run or record could not be completed. Nothing was pushed or merged. | Run `llmtool project update <key> --plan --config <file>` to set supported `local` or `github` checks, then grant consent again with `llmtool consent grant <key> --operation <operation>` because an update lapses consent. Then run `llmtool task advance <task-id>` again. |
| `PROJECT_LOCAL_CHECKS_INVALID` | The local check runner rejected its inputs (project key, head, check definitions, or runner inputs). No passing result was recorded. | Check the `checks` list through `llmtool project update <key> --plan --config <file>`; if the definitions are valid, keep the code and report it. |
| `PROJECT_LOCAL_CHECKS_RUN_FAILED` | The local check runner could not produce a usable result for a check. No passing result was recorded. | Check the check command and the machine, then run `llmtool task advance <task-id>` again; if it repeats, keep the code and report it. |
| `PROJECT_LOCAL_CHECKS_SAVE_FAILED` | A local check ran, but its result could not be saved to the check record. No passing result was recorded. | Check permissions and space in the user configuration store, then run `llmtool task advance <task-id>` again; do not edit check records by hand. |
| `PROJECT_MERGE_RECORD_INVALID` | The merge decision found no valid stored check record that is `PASSED` for exactly this project, Task, head, and trust digest, or its stored check names do not match the configured local checks. Nothing was merged. | Run `llmtool task advance <task-id>` to run and record the current checks again; fix any failing local check first. Do not edit check records by hand. |
| `REQUIRED_CHECK_FAILED` | GitHub reported a required check as failed (or as error or skipped, which do not pass). Automatic merge is refused. | Fix the code, let GitHub run the check on a new head, then run `llmtool task advance <task-id>` again. |
| `REQUIRED_CHECK_PENDING` | GitHub reported a required check as still queued or running. It does not count as passed. | Wait for the check to finish, then run `llmtool task advance <task-id>` again. |
| `REQUIRED_CHECK_UNAVAILABLE` | A required GitHub check result could not be read (for example a rate limit, permission refusal, unavailable `gh`, or read failure). It does not count as passed. | Check the AI account's `gh` sign-in and access to the repository as described in the install guide, then run `llmtool task advance <task-id>` again. |
| `REQUIRED_CHECK_STALE` | The recorded check evidence is stale for this head and cannot count as passed. Automatic merge is refused. | Have the check run again for the current head, then run `llmtool task advance <task-id>` again. |
| `REQUIRED_CHECK_MISMATCHED` | The check evidence does not match the configured check name, project, exact head, mode, or configured check selection. Automatic merge is refused. | Check the configured `checks` and `ci_trust` against the [GitHub checks guide](./a13-github-checks.md); change `checks` with `llmtool project update <key> --plan --config <file>` if it is wrong (and grant consent again afterwards), then publish or advance on the exact head. |
| `REQUIRED_CHECK_MISSING` | No passing result exists for a required check (it never ran, was skipped, or has a different name or workflow binding). Automatic merge is refused. | For a GitHub check, confirm the workflow runs on that head and that `github_check`, workflow path, runner, and app id match as described in the GitHub checks guide; fix the settings with `llmtool project update` if needed and grant consent again, then run `llmtool task advance <task-id>` again. For a local check, publish the current head again so the check is recorded. |
| `REQUIRED_CHECK_UNKNOWN` | A GitHub check result failed closed as unknown (for example an unconfirmed workflow binding, malformed answer, read failure, permission or rate-limit refusal, or unavailable sign-in). It never counts as passed and automatic merge is refused. | Check the AI account's `gh` sign-in and repository access and the configured workflow and check name as described in the GitHub checks guide, then run `llmtool task advance <task-id>` again. |

## 9. The merge

`llmtool task advance <task-id>` decides the project merge from the exact published head, the stored local check record, GitHub check results, the formal review requirement, and the registered permissions. `llmtool task advance <task-id> --merge` is not supported for a registered project.

| Code | What it means | What to do next |
|---|---|---|
| `NOT_TESTED_AUTO_MERGE_FORBIDDEN` | The project is registered with an empty `checks` list, so automatic merge is refused and nothing was merged. | Either merge the pull request yourself on GitHub, or add at least one check with `llmtool project update <key> --plan --config <file>` and grant consent again with `llmtool consent grant <key> --operation <operation>`, then run `llmtool task advance <task-id>` again. |
| `FORMAL_PASS_MISSING` | A formal review PASS is required for this exact head and none is recorded yet. Nothing was merged. | Run `llmtool task advance <task-id>` to request or check the formal review for this head. |
| `FORMAL_PASS_INVALID` | The recorded formal review PASS is malformed. Nothing was merged. | Run `llmtool task advance <task-id>` again; if it repeats, keep the code and report it without editing review records by hand. |
| `FORMAL_PASS_NOT_PASSED` | The formal review for this head is not a PASS. Nothing was merged. | Complete the formal review successfully for this head, or address its findings and publish a new head, then run `llmtool task advance <task-id>` again. |
| `FORMAL_PASS_HEAD_MISMATCH` | The recorded formal review PASS is for a different head from the published head. Nothing was merged. | Request or complete a formal review for the current published head by running `llmtool task advance <task-id>` again. |
| `PROJECT_FORMAL_REVIEW_FAILED` | The formal review of the published head failed, or its result was not a usable PASS. Nothing was merged. | Address the review findings, publish the new head through the Task flow, then run `llmtool task advance <task-id>` again. |
| `PROJECT_REVIEW_PENDING` | The formal review for the published head has not completed. Nothing was merged. | Wait for the review to finish, then run `llmtool task advance <task-id>` again. |
| `PROJECT_REVIEW_INVALID` | The stored review claim or result is unusable. Nothing was merged. | No user action is seen in the code for this refusal; do not edit review records by hand, and report the code. |
| `PROJECT_REVIEW_POST_UNVERIFIED` | A formal review PASS exists, but its posted verdict on the pull request could not be verified. Nothing was merged. | Check the AI account's `gh` sign-in and access to the pull request, then run `llmtool task advance <task-id>` again; if it repeats, keep the code and report it. |
| `PROJECT_REVIEW_GITHUB_FAILED` | The GitHub call for the project review failed. Nothing was merged. | Check the AI account's `gh` sign-in, repository access, and network, then run `llmtool task advance <task-id>` again. |
| `PROJECT_REVIEW_DISPATCH_FAILED` | The formal review could not be dispatched. Nothing was merged. | Check worker policy and provider readiness with `llmtool doctor`, fix what is refused, then run `llmtool task advance <task-id>` again. |
| `PROJECT_REVIEW_PR_MISMATCH` | The review access does not match the Task's published pull request or repository. Nothing was merged. | Inspect the Task with `llmtool task show <task-id>`; do not edit records by hand. Keep the code and report it. |
| `PROJECT_REPAIR_CHAIN_UNSUPPORTED` | The automatic project repair chain for this Task is unavailable, already used, or not in a state that allows another repair. Nothing further was published or merged by this step. | Make the change without the repair chain and publish a new head through the normal Task flow, or keep the code and report it. |
| `REVIEW_VERSION_RANGE_EXHAUSTED` | No further review version can be requested for this Task. Nothing was merged. | No user action is seen in the code for this refusal; keep the code and report it. |
| `PROJECT_TARGET_BRANCH_MISMATCH` | The pull request's base or the registered target branch does not match the target branch the merge expects. Nothing was merged. | Check the project's registered target branch and the pull request's base on GitHub. If the pull request targets the wrong branch, correct it on GitHub, then run `llmtool task advance <task-id>` again. `project update` cannot change `target_branch`; if the registration named the wrong branch, register a new project under a new key with the right branch. |
| `PROJECT_MERGE_PULL_REQUEST_REFUSED` | The pull request is not the Task's own open pull request for the published branch, repository, and head (for example it is closed or already merged). Nothing was merged. | Check the pull request on GitHub and the Task with `llmtool task show <task-id>`; if the pull request is closed, publish again through `llmtool task advance <task-id>` and report the code if it repeats. |
| `PROJECT_MERGE_TRUST_CHANGED` | The project's trust digest changed after the merge decision was made. Nothing was merged. | Run `llmtool task advance <task-id>` again so the decision is made with the current settings. If settings changed, earlier consent has lapsed and must be granted again before an external write. |
| `PROJECT_MERGE_HEAD_MOVED` | The pull request head on GitHub is no longer the exact head the merge decision was made for. Nothing was merged. | Run `llmtool task advance <task-id>` again to decide on the current head; publish again if the new head needs it. |
| `PROJECT_MERGE_REFUSED` | GitHub refused the merge request. Nothing was retried and nothing was merged. | Check the pull request on GitHub (for example branch protection, mergeability, or a conflict), fix the cause there or through the Task flow, then run `llmtool task advance <task-id>` again. Do not use force or an admin override. |
| `PROJECT_MERGE_UNCLEAR` | The GitHub pull request read or merge answer was missing, malformed, or could not be started, so the merge result is unclear. Nothing was retried. | Inspect the pull request on GitHub before retrying so you do not merge twice; check the AI account's `gh` sign-in and access, then run `llmtool task advance <task-id>` again. |
| `MERGE_CONFLICTING_PR` | A stored merge claim for this Task names a different pull request or head. Nothing was merged. | No user action is seen in the code for this refusal; do not edit the Task record by hand, inspect `llmtool task show <task-id>`, and report the code. |
| `MERGE_ALREADY_CLAIMED` | A merge for this pull request and head was already claimed, and the earlier claim was not in the retryable unknown state. Nothing was merged by this call. | Check the pull request on GitHub and do not merge it twice; if it is already merged, keep the code and report it so the record can be resolved without hand editing. |
| `PROJECT_MERGE_CLAIM_FAILED` | The merge claim could not be stored on the Task before calling GitHub. Nothing was sent to GitHub for the merge. | Inspect the Task with `llmtool task show <task-id>` and check permissions and space for the Task store; then run `llmtool task advance <task-id>` again or report the code. |
| `PROJECT_MERGE_RECORD_FAILED` | GitHub reported the merge done (the merge commit is in the result), but storing the result on the Task failed. | Do not merge the pull request again. Check it on GitHub, keep the code and report it. |
| `PROJECT_PERMISSION_DENIED` | The registered project's `permissions` does not allow `merge` (or the review needs `pull_request_write`, which is not allowed). Nothing was merged. | `llmtool project update` cannot change permissions. Merge the pull request yourself on GitHub, or register a new project under a new key with the needed permission set to `true`; do not edit `trust.json` by hand. |

## 10. A changed or incomplete installation

An installed package carries an installation record and an artifact manifest. If package files changed, or an upgrade stopped partway, the installed tree does not verify. Commands that write user files or Task data then refuse before writing with a fixed `LLMTOOL_ARTIFACT_*` code, or `LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN` when the state cannot be determined. No environment variable or flag overrides this refusal. Read-only commands still run, so you can inspect the state: `llmtool doctor`, `llmtool roles`, `llmtool uninstall-report`, `llmtool setup --plan`, `llmtool project list`, `llmtool consent show <key>`, and `llmtool config path`.

| Code | What it means | What to do next |
|---|---|---|
| `LLMTOOL_ARTIFACT_METADATA_MISSING` | The installation record beside the installed package is missing. | Reinstall the complete package as in Step 2 of the install guide, then run `llmtool doctor`. Per-user data is kept. |
| `LLMTOOL_ARTIFACT_METADATA_INVALID` | The installation record is unreadable or does not have the expected JSON and schema. | Reinstall the complete package as in the install guide, then run `llmtool doctor`. Per-user data is kept. |
| `LLMTOOL_ARTIFACT_METADATA_CONFLICT` | The installation record conflicts with the checkout or installation layout. | Reinstall the package cleanly as in the install guide, then run `llmtool doctor`. |
| `LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN` | The freshness or identity of the installed tree could not be determined. | Reinstall the complete package as in the install guide, then run `llmtool doctor` and `llmtool uninstall-report`. |
| Any other fixed code starting with `LLMTOOL_ARTIFACT_` | The installed tree does not match its installation record or artifact manifest, or its identity check failed. | Reinstall the complete package as in Step 2 of the install guide, then run `llmtool doctor` and `llmtool uninstall-report`. `llmtool uninstall-report` prints the install state or the `LLMTOOL_ARTIFACT_*` code without changing anything. |

## 11. Backup, check and restore

```sh
llmtool lifecycle inventory
llmtool lifecycle backup
llmtool lifecycle check <backup_dir>
llmtool lifecycle restore <backup_dir>
```

`llmtool lifecycle backup` creates a complete backup set of the present per-user files in a new folder under `<config_dir>/lifecycle-backups` and prints that folder's path. `llmtool lifecycle check <backup_dir>` verifies one backup set read-only. `llmtool lifecycle restore <backup_dir>` requires a backup folder that is a direct child of `<config_dir>/lifecycle-backups` and passes the check; it first makes a pre-restore backup set of the current per-user files, then restores the listed files and prints the pre-restore backup folder's path. Nothing in a backup or restore deletes earlier backup sets or per-user files not listed in the manifest. If the configuration directory resolver refuses, its code (for example `CONFIG_ENV_INVALID` or `xdg-config-home-not-absolute`, explained in section 1) is printed unchanged.

| Code | What it means | What to do next |
|---|---|---|
| `LLMTOOL_LIFECYCLE_FAILED` | A lifecycle action stopped with an error that did not carry one of the fixed codes below. | No user action is shown in `lifecycle_cli.py`; keep the code and report it. |
| `BACKUP_SOURCE_INVALID` | `llmtool lifecycle backup` refused without writing a backup: the configuration directory or `lifecycle-backups` folder is not a real directory owned by you, a per-user file has a state other than absent, versioned, or unversioned, a present per-user file could not be read as a regular user-owned file within the size limit, or creating or publishing the backup failed. The pre-restore backup inside `llmtool lifecycle restore` can report this code too, and then nothing is restored. | No per-code next step is shown in `lifecycle_backup.py`; inspect the per-user files with `llmtool lifecycle inventory`, fix any unreadable or refused file or folder ownership, then run the command again. Keep the code and report it if it repeats. |
| `OK` | `llmtool lifecycle check` verified the folder: `manifest.json` is valid, every listed file is present, regular, user-owned, and matches its recorded size and SHA-256 digest, and no extra entry is present. The check exits 0. | No action is needed for this check. A backup set directly under `<config_dir>/lifecycle-backups` that checks `OK` can be given to `llmtool lifecycle restore <backup_dir>`. |
| `BACKUP_DIR_INVALID` | `llmtool lifecycle check` found that `<backup_dir>` is not an existing real directory owned by you, or its entries could not be listed. | Pass a real, user-owned backup folder directly under `<config_dir>/lifecycle-backups`; no other next step is shown in `lifecycle_backup.py`. |
| `MANIFEST_MISSING` | `manifest.json` is missing from the backup folder. | Use a complete backup set, or make a new one with `llmtool lifecycle backup` and check it; no other next step is shown in `lifecycle_backup.py`. |
| `MANIFEST_INVALID` | `manifest.json` is unreadable, not a regular user-owned file, too large, or not valid JSON or manifest schema (schema version 1, allowed file names, sizes, and SHA-256 digests). | Use an untouched backup set that checks `OK`, or make a new backup with `llmtool lifecycle backup`; no other next step is shown in `lifecycle_backup.py`. |
| `FILE_MISSING` | A file listed in `manifest.json` is missing from the backup folder. | Use a complete backup set, or make a new backup with `llmtool lifecycle backup`; do not edit the manifest or copy files into the set by hand. |
| `FILE_INVALID` | A file listed in `manifest.json` is a symlink, not a regular file, not owned by you, or cannot be read. | Use a backup set with regular user-owned files, or make a new backup with `llmtool lifecycle backup`. |
| `FILE_SIZE_MISMATCH` | A file listed in `manifest.json` has a different size from the size recorded in the manifest. | Use an untouched backup set, or make a new backup with `llmtool lifecycle backup` and check it. |
| `FILE_DIGEST_MISMATCH` | A file listed in `manifest.json` has a different SHA-256 digest from the digest recorded in the manifest. | Use an untouched backup set, or make a new backup with `llmtool lifecycle backup` and check it. |
| `EXTRA_FILE` | The backup folder contains an entry other than `manifest.json` and the files listed in the manifest. | Use a backup set with no extra entries, or make a new backup with `llmtool lifecycle backup` and check it. |
| `RESTORE_SOURCE_INVALID` | `llmtool lifecycle restore <backup_dir>` refused without writing restored files: `<backup_dir>` is not a direct child folder of `<config_dir>/lifecycle-backups`, the configuration or backups folder is not a usable real directory owned by you, the backup set does not check `OK`, the manifest is invalid or lists a name outside the allowed per-user files or the same name twice, a listed file's size or digest does not match, a present target is a symlink, not a regular file, or not owned by you, or a file write failed. | Use a backup folder directly under `<config_dir>/lifecycle-backups` that passes `llmtool lifecycle check <backup_dir>` and contains only allowed per-user files; check that present target files are regular user-owned files. No other next step is shown in `lifecycle_restore.py`. |

**When the present list of projects is kept.** After a restore, `llmtool lifecycle restore` prints the path of the pre-restore backup set. It prints one more line, `the list of projects was kept`, when the user configuration directory is the home default `<home>/.config/llmtool`, the present `registry.json` can be read, it names at least one project, and its bytes differ from the `registry.json` in the backup set. In that case the present `registry.json` is kept unchanged, so projects registered after the backup stay registered; the other files listed in the backup set are still restored.
