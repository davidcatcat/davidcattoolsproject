# Version 1 install and first-run guide

This guide is for a person who installs the npm package `@davidcatcat/llmtool`.
For the fixed refusal codes a user meets while setting up and using an own project, see [Project refusal codes](./a13-project-refusals.md).

The npm package name is `@davidcatcat/llmtool`. `llmtool` below is the CLI
command name declared by `tools/llmtool/npm/package.json`, not the npm package
name.

This guide is in English. The chat screen and some short status texts of
llmtool are partly in Traditional Chinese, and this version has no language
setting.

**Where to report a problem:** on the Issues page of the source repository,
https://github.com/davidcatcat/llmtool/issues. Give the refusal code and the
command that printed it, and leave out tokens, private paths and private data.

With a locally packed package, recorded runs cover Linux ARM64 (with Python
3.9: install, setup, `doctor`, `llmtool roles`, and `llmtool uninstall-report`)
and macOS on Intel (run R1 on macOS 15.8 on Intel in a clean separate account on
a public practice repository with Claude as Developer without a command tool
and formal review set to not required,
[issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985),
and run R2 on macOS on Intel, not a clean run, with OpenCode and Claude as
Developer, Codex and Claude as formal Reviewer, a private repository, a GitHub
check, two projects at once, and project removal,
[issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649),
and run R3 on macOS on Intel: one real Issue to a
merge with Claude as Developer and Codex as formal Reviewer, one declared
remote check passed on an SSH host, a backup and update, an incomplete package
with its refusals, going back with a restore, and uninstall with npm,
[issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769)).
In the chat-only run, on one Mac, the user only wrote in the chat, and one
Issue, one Task and one pull request came to the merge
([issue 2793, comment 8031729355](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8031729355)).
An installation of the public version `0.1.0` from the public npm registry
once, with an empty home folder on a Mac, showed `llmtool --version`
(`0.1.0`) and the guide list, and no Task was run with this installation
([issue 2793, comment 8073462031](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8073462031)).
A trial of an interrupted npm update of `0.1.0` on 2026-12-25 on one Mac on
Intel, with npm ended by a kill signal at eight different moments in separate
empty home folders, had four real interruptions (two early, where the old
package was untouched and worked, and two during the folder exchange, where the
`llmtool` command was missing and the old package lay under a hidden name
beside the new folder) and four tries where npm had already finished; settings
files were unchanged in all eight tries, and running the same install command
again gave a complete package each time
([issue 2793, comment 8074714734](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8074714734),
with the limits that the old and new versions were the same, one npm version was
used, no Task was running, there was no loss of power, and an interrupted
uninstall was not tried).
No real run has shown an interrupted npm update between two different versions,
an interrupted uninstall, AGY or Codex or the home LLM as
Developer, AGY or OpenCode or the home LLM as Reviewer, a loop from an Issue to
a merge with Codex as the only AI, a remote Developer host (not part of version 1),
macOS on ARM, or Linux `x86_64`. Native Windows is not supported in version 1.

## What version 1 does not include

- **No native Windows support.** Native Windows is not supported in version 1.
- **No bundled Python runtime.** There is no embedded interpreter, vendored
  Python distribution, or runtime download during install or first run.
- **No installer.** npm's own package install is the only install step. There
  is no separate setup program, runtime provisioning step, or generated Python
  environment; the launcher does not create state, policy, route files, or
  shell configuration.
- **No external-write authority from registration.** Registration, a trust
  file, or a policy value never authorizes a real write to an external
  repository or to GitHub; that needs your own consent, which you give in
  [Step 7](#step-7-grant-consent-interactively).

## Before you start

Target systems are macOS (Intel and ARM) and Linux (`x86_64` and ARM64);
native Windows is not supported in version 1. Recorded runs with a locally
packed package cover Linux ARM64 with Python 3.9 and macOS on Intel (run R1,
[issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985),
run R2, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649),
and run R3, [issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769)).
The chat-only run was on one Mac
([issue 2793, comment 8031729355](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8031729355)).
macOS on ARM and Linux `x86_64` are not yet verified.

You need:

- Python 3.9 or newer, available to the launcher (`python3` or `python` on
  `PATH`, or `LLMTOOL_PYTHON` set to an absolute path; `tools/llmtool/npm/bin/llmtool.js`).
- npm, because npm install is the only install step.
- `git`, which llmtool starts as `/usr/bin/git` for your project
  (`project_git_runner.py`), and the GitHub CLI `gh` on `PATH`.
- Two different GitHub accounts: one of your own and one for the AI. The file
  `owner-anchors.json` names both (see
  [Set up your GitHub logins and AI sign-in](#set-up-your-github-logins-and-ai-sign-in)).
  With the same login for both, or with a file that is not right,
  `llmtool doctor --json` reports the part `github_identity` as failed; while
  the file or the AI account's sign-in folder is still missing, it reports that
  part as skipped.
- A GitHub repository you are authorized to register. The GitHub account of the
  AI needs write access to it: invite that account as a collaborator, and accept
  the invitation while signed in as that account.

## Step 1: Confirm Python 3.9 or newer

```sh
python3 --version
```

**What you see:** a version line such as `Python 3.9.x` or newer. In
`tools/llmtool/npm/bin/llmtool.js` (`choosePython`, `findOnPath`, `qualifies`),
when `LLMTOOL_PYTHON` is set it is used if it is an absolute path to Python 3.9
or newer, or refused with `LLMTOOL_PYTHON_INVALID` and nothing else is tried.
When `LLMTOOL_PYTHON` is not set, the launcher searches `PATH` for `python3` and
then `python`, skipping empty and relative `PATH` entries, and uses the first
candidate that reports Python 3.9 or newer.

**Refusals:** these names come from the launcher (`tools/llmtool/npm/bin/llmtool.js`),
not from `python3 --version` itself.

- `LLMTOOL_PYTHON_NOT_FOUND` — `Install Python 3.9 or newer.` Make `python3` or
  `python` available on an absolute `PATH` entry, or set `LLMTOOL_PYTHON`. The
  launcher refuses when no candidate qualifies and does not install or upgrade
  Python.
- `LLMTOOL_PYTHON_INVALID` — `Set LLMTOOL_PYTHON to the absolute path of Python 3.9 or newer, or unset it.`

## Step 2: Install the npm package

Install for one user into a folder in your own home directory, with no
administrator rights, and add its `bin` folder to `PATH`:

```sh
npm install --global --prefix <home>/<prefix> '@davidcatcat/llmtool'
export PATH="<home>/<prefix>/bin:$PATH"
```

**If npm does not find the package:** when npm answers that it does not find
`@davidcatcat/llmtool`, check the name, which begins with `@davidcatcat/`, and
that npm uses the public registry (`npm config get registry`).

**Before you run this:** replace `<home>/<prefix>` with a directory inside your
home directory. Once installed with `<home>/<prefix>/bin` on `PATH`,
`tools/llmtool/npm/package.json` provides the `llmtool` command
(`"bin": { "llmtool": "bin/llmtool.js" }`). Pure-Python PyYAML is vendored inside the package (`python/_vendor`, added to `sys.path` by
`tools/llmtool/npm/python_bootstrap.py`), so you do not need to install any
Python library for the commands in this guide.

**What you see:** npm's own install output. The record that identifies the
installed package (`python/install-metadata.json` and `artifact-manifest.json`,
written by `tools/llmtool/npm/pack_manifest.py` `write_manifest`) is part of
the package itself, not a separate per-user file. Installed mode is selected
only from `install-metadata.json` (`install_mode.py` `decide_install_mode`),
never by a missing `.git` directory or a path guess.

**Refusals:** when the installed package's metadata or manifest is missing,
unreadable, or does not match the unpacked files on disk, `source_freshness.py`
(`_artifact_status`, `require_fresh_source`) fails closed with an
`LLMTOOL_ARTIFACT_*` code (listed in [If an upgrade was interrupted](#if-an-upgrade-was-interrupted)
and reported by `llmtool uninstall-report`). A refusal is never treated as
fresh, approved, or equivalent to a source checkout.

## Step 3: Set `LLMTOOL_PYTHON` when needed

Use an absolute path to a Python 3.9 or newer interpreter:

```sh
export LLMTOOL_PYTHON=/absolute/path/to/python3
```

**What you see:** setting the variable produces no launcher output. When
`LLMTOOL_PYTHON` is set, `tools/llmtool/npm/bin/llmtool.js` (`choosePython`)
uses it if it is an absolute path to a Python 3.9 or newer interpreter, or
refuses immediately with `LLMTOOL_PYTHON_INVALID` without trying `PATH`. When
`LLMTOOL_PYTHON` is not set, it searches `PATH` for `python3` and then `python`
(skipping empty and relative entries). The launcher prints no interpreter path
or environment dump, only a fixed refusal name.

**Refusals:**

- `LLMTOOL_PYTHON_INVALID` — `Set LLMTOOL_PYTHON to the absolute path of Python 3.9 or newer, or unset it.`
- `LLMTOOL_PYTHON_NOT_FOUND` — `Install Python 3.9 or newer.` (when
  `LLMTOOL_PYTHON` is unset and neither `python3` nor `python` on `PATH`
  qualifies).

## Step 4: Run `llmtool doctor`

```sh
llmtool doctor
```

**What you see:** the command changes nothing. Without options it prints one
short text report: whether metadata is stored and its limits, the provider type
with its readiness, the line `overall` with the value `ready` or `not-ready`,
and the state of the diagnostics store; when a Developer route is set to run
on another host, one more line tells how that host answered. With the option
`--json` it prints one JSON report with `overall`, `degraded`, a list of
components, and a `summary`; each component has a name, a fixed code, a
status, whether it is required or optional, and a remedy where there is one.
The status is one of `PASS`, `FAIL`, `NOT_RUN`, and `SKIPPED`. The JSON report
and readiness result also carry the optional component `remote_checks` after
`github_identity`: it is `SKIPPED` with `REMOTE_CHECK_SETTING_NOT_SET` when
`remote-checks.json` is absent, `PASS` when the file and every entry pass the
setting's own checks against `places.json` (its details list only the keys of
the projects that have an entry), and `FAIL` with the setting's own refusal
code or `REMOTE_CHECKS_CHECK_FAILED` for an unexpected error (`doctor.py`
`_check_remote_checks`, `remote_check_setting.py`
`check_remote_check_setting_readonly`, `check_planned_remote_checks`). It never
shows a host, user, place id or path, starts no program, contacts no host and
writes nothing, including no record of place ids. After it comes the optional
component `claude_developer_account` (`doctor.py`
`_check_claude_developer_account`): it is `SKIPPED` with
`CLAUDE_DEVELOPER_ACCOUNT_SKIPPED` when `worker-dispatch.json` does not allow
`claude-developer` or its policy cannot be read, `PASS` with
`CLAUDE_DEVELOPER_ACCOUNT_OK` when the role names an account whose `config_dir`
is a private folder of yours, and `FAIL` with
`CLAUDE_DEVELOPER_ACCOUNT_UNCONFIGURED` when the role names no account or its
folder is missing or not private, with the role settings' own code (for
example `ROLE_CONFIG_INVALID`) for another mistake in the role settings, or with
`CLAUDE_DEVELOPER_ACCOUNT_CHECK_FAILED` for an unexpected error. Doctor looks
only at the settings and at the folder's place and rights, not into the
folder: it checks no sign-in, and a `PASS` is no proof of one. The exit status
is `1`, among other cases, when the stored metadata is damaged or the store
cannot be read; with the option `--strict` it is also `1` when the readiness
is not ready. A ready report proves neither a sign-in nor that a model
answers.

**Refusals** (`tools/llmtool/npm/bin/llmtool.js` `REFUSALS`):

- `LLMTOOL_PYTHON_INVALID` — `Set LLMTOOL_PYTHON to the absolute path of Python 3.9 or newer, or unset it.`
- `LLMTOOL_PYTHON_NOT_FOUND` — `Install Python 3.9 or newer.`
- `LLMTOOL_CORE_MISSING` — `Reinstall the llmtool package.` The launcher
  refuses when `python/`, `python_bootstrap.py`, `python/llmtool/__init__.py`,
  or `python/llmtool/entrypoint.py` is missing, rather than falling back to a
  different package copy.
- `LLMTOOL_LAUNCH_FAILED` — `The llmtool core could not be started.`

## Step 5: Run `llmtool setup`, or use the separate steps

```sh
llmtool setup --plan [--user-config <file>] [--project <key> --project-config <file>] [--json]
llmtool setup --apply --plan-digest <digest> [--user-config <file>] [--project <key> --project-config <file>] [--json]
```

Both forms shown above are non-interactive (`setup_cli.py` `run_setup` and
`add_setup_parser`). If `setup` is unavailable, use the separate steps in this
guide instead (Step 6 onward).

**Guided form (neither `--plan` nor `--apply`):** `setup_guided.py`
`run_guided_setup` needs a terminal; when standard input or standard output is
not a terminal it writes nothing and refuses with `SETUP_GUIDED_TTY_REQUIRED`,
naming the `--plan` and `--apply` forms. At a terminal it asks, in order and
showing each default, `Repository the user works on (owner/name)` (default
`example/project`) and `One AI or several? (one/several)` (default `several`);
it then prints the line `A route or a role starts no AI, and every Worker of a
new user stays paused.`, and asks `Choose the AI routes and models now?
(yes/no)` (default `no`). Answering `no` asks no route or role questions and
builds the plan with the `agy` route from the user's `developer-routes.json`
when that file exists, leaving its route and role values as they are, and with
the form's default `agy` route (`default_model` `gemini-3-pro`, `default_effort`
`high`) and no `roles` when there is no file; a `developer-routes.json` that
the reader refuses is never replaced. Answering `yes` asks `Default model of
the agy route` and `Default effort of the agy route
(minimal/low/medium/high)`, asks `Use the claude
route? (yes/no)` and `Use the opencode route? (yes/no)` (default `yes` when the
route is in the file, `no` otherwise) and for each chosen route `Default model
of the <route> route` and `Default effort of the <route> route` (with that
route's allowed efforts in the prompt), then asks `Default model of the <role>
role` for each of the five Reviewer and Debug roles (`codex-reviewer`,
`claude-reviewer`, `agy-reviewer`, `codex-debug`, `claude-debug`); answering
`no` for a route that is in the file leaves that route there and prints that it
stays as it is. For a route or role value, a value from the user's file is the
shown default, and a question without one shows no default. When the `claude`
route is chosen in this run, the form then prints a short note (the folder must
exist, belong to the user, be private, and be signed in to `claude` already;
`setup` neither creates it nor signs in nor looks inside, and Enter alone
leaves it out) and asks `Absolute path of the Claude account folder` (no
default): Enter alone leaves `claude_account` out and skips planning
`config.yaml`, while a path sets `claude_account` with that folder and the
three Claude roles (`claude-developer`, `claude-reviewer`, `claude-debug`),
keeps a matching present `config.yaml` unchanged, and refuses with
`USER_CONFIG_PLAN_CLAUDE_ENTRY_BY_HAND` if `config.yaml` is already there with
something else (repeating neither the path nor any value). The form then asks
`Where exact-head tests run? (hosted/remote/local; local needs explicit risk
confirmation)` (default `hosted`); `remote` adds `SSH host for exact-head
tests` (default `build.example`), and `local` adds `Confirm running exact-head
tests on this local machine carries risk (yes/no)` (default `no`). It then
prints `A formal review is an AI Reviewer checking a pull request before it is
merged. The automatic checks, and a security review where one is needed, are
not changed by your answer.` and asks `Does a pull request need a formal
review? (yes/no)` (default `yes`; answering `no` sets `formal_review` to
`not_required` so `setup` writes `formal-review.json`; `setup_guided.py`
`_ask_formal_review`). Each answer is judged by the real plan code; on a plan
refusal it shows the refusal code
and asks again, up to three attempts (`setup_guided.py` `build_input_document`,
`_ask_validated`, `_ask_routes_and_roles`, `_ask_claude_account`, and
`_ask_tests_location`). It then
prints the plan in the `--plan` text form, then the route and role values that
the plan sets or changes by field name (under `Route and role values that this
plan sets or changes:`, as `routes.<name>.<field> = <value>` or
`roles.<role>.default_model = <value>`, or `Route and role values: no
change.`), and asks `Apply this plan? Type yes to apply` (default `no`); it
applies through the same confirmed apply path as `--apply` only on an explicit
`yes`, and writes nothing on any other answer. It asks for no sign-in,
credential, or token.

**`--plan` (read-only):** builds the setup plan for the current home through
`setup_plan.py` `build_setup_plan` and writes nothing (no files, directories,
locks, or processes). It prints the ordered steps (`data_directories`,
`user_config`, `project_register`), each with state `not_requested`, `planned`
(with its step digest), or `refused` (with its refusal code), followed by
`roles_report` (an information-only report from `roles_cli.role_lines`, not a
step and not part of `plan_digest`; it never makes a plan not appliable),
`doctor` readiness (`overall`, `degraded`, `required_failures`), `appliable`
(`yes` or `no`), and the combined `plan_digest` (SHA-256 over the compact,
key-sorted JSON of the ordered step names and their digests or refusal codes,
computed by `setup_plan.py` `_combined_digest`). The `data_directories` step
plans the four standard per-user directories (`config`, `project_registry`,
`task_store`, and `diagnostics`, creating missing ones with mode `0o700`), and
refuses with `DATA_DIR_WRITABLE` if any of those folders or a folder below your
home folder on the way to one may be written to by your group or by others (in
text form, `--plan` also prints a line on standard error naming the folder and
the `chmod go-w` command). Under `setup_plan.py` `SetupPlan.appliable`, a refused
step always blocks the apply, while required `doctor` failures block the apply
except that `developer_routes` and `dispatch_policy` do not block when
`user_config` is `planned` and `diagnostics_store` does not block when
`data_directories` is `planned` with `diagnostics` marked `create`. Passing
`--json` prints version-1 JSON instead of text. Exit status is `0` when
`appliable` is true and `1` otherwise.

**`--apply --plan-digest <digest>`:** rebuilds the same plan via
`setup_plan.py` `build_setup_plan`. If the rebuilt plan is not appliable, it
refuses with `SETUP_CLI_PLAN_NOT_APPLIABLE` and writes nothing; if `--plan-digest`
differs from the rebuilt `plan_digest`, it refuses with
`SETUP_CLI_PLAN_DIGEST_MISMATCH` and writes nothing (`setup_cli.py`
`run_setup`). Otherwise, `setup_cli.py` `_apply_plan` applies each requested
step in order (`data_directories`, then `user_config`, then
`project_register`) using the rebuilt step plan and digest, and stops at the
first refusal (marking any remaining requested steps `not_attempted`).

**Input options (`setup_cli.py` `add_setup_parser` and `run_setup`):**

- `--user-config <file>` — explicit regular JSON input document for per-user
  configuration (up to 16 KiB).
- `--project <key>` and `--project-config <file>` — project key and explicit
  config file for project registration; both must be given together or both
  omitted (otherwise `run_setup` exits with usage error `2`).
- `--json` — print version-1 JSON output instead of text.

**User-config input document fields (`user_config_plan.py` `INPUT_DECLARATION`, `_check_document`, and `user_config_places_plan.py` `plan_extra_files`):**

- `schema_version` (required integer) — must be `1`.
- `repository` (required object) — `slug` (string), `dispatch_issue` (integer
  >= 1), and `dispatch_evidence_pr` (integer >= 1); sets the repository
  reference patterns used to validate and build `worker-dispatch.json`. A new
  user enters what the guided form uses (`setup_guided.py`
  `build_input_document`): `1` for `dispatch_issue`, `1` for
  `dispatch_evidence_pr`, and the link of Issue 1 of your repository,
  `https://github.com/<owner>/<name>/issues/1`, for `evidence_ref` below;
  nothing is looked up there.
- `policy` (required object) — `evidence_ref` (string) and `decided_at` (ISO
  date string). When `worker-dispatch.json` is absent, `user_config_plan.py`
  `_plan_policy` calls `policy_template.py` `build_all_paused_policy` to create
  a per-user policy with every Worker (`WORKERS | DEBUG_WORKERS`, including
  `gw-agent`) set to `PAUSED`. A new user starts with every Worker paused and
  enables one only by their own explicit policy change (see
  [worker-dispatch.json](./optional-user-settings.md#worker-dispatchjson-which-workers-may-run));
  an existing `worker-dispatch.json` is kept unchanged.
- `developer_routes` (required object) — plans `developer-routes.json`
  (`user_config_plan.py` `_plan_routes` and `_apply_routes`). When
  `developer-routes.json` is absent, it creates the file with the required
  `agy` route plus any optional `claude` or `opencode` route named in the
  input; when `developer-routes.json` is present, it updates declared fields
  and adds `claude` or `opencode` if absent, while keeping every other route
  and untouched key:
  - `agy` (required object): `default_model` (string), `default_effort`
    (string), and optional `limits` (object with optional integer keys
    `default_timeout`, `max_timeout`, `max_diff_bytes`, `max_task_paths`,
    `max_prompt_bytes`).
  - `claude` (optional object): `default_model` (string), `default_effort`
    (string), and optional `limits` (same optional integer keys as `agy`).
    When `claude` is not yet in `developer-routes.json`, `setup` adds it with
    `executable: "claude"`, `denied_dirs: [".claude"]`, and
    `state_dirs: {"policy": "private-temp-only"}` (`user_config_plan.py`
    `_new_route_entry`).
  - `opencode` (optional object): `default_model` (string), `default_effort`
    (string), and optional `limits` (same optional integer keys as `agy`).
    When `opencode` is not yet in `developer-routes.json`, `setup` adds it
    with `executable: "opencode"` (`user_config_plan.py` `_new_route_entry`).
  - `gw-agent` (optional object): `profile` (object with `auth_env` [nullable
    string], `adapter` [string], `base_url` [string], `context_cap_tokens`
    [integer], `max_output_tokens` [integer], `allowed_data_classes` [string
    list], `model` [string], and optional `data_class_map` [object with
    `SYNTHETIC` and `PUBLIC_REPO` strings]). Planned only when
    `developer-routes.json` already has a `gw-agent` route; otherwise refuses
    with `USER_CONFIG_PLAN_ROUTE_ABSENT`.
- `roles` (optional object) — plans the `roles` registry in
  `developer-routes.json` for the five Reviewer and Debug roles
  (`codex-reviewer`, `claude-reviewer`, `agy-reviewer`, `codex-debug`,
  `claude-debug`) (`user_config_plan.py` `ROLE_MODELS_DECLARATION` and
  `_apply_routes`). Each named role object has required `default_model`
  (string) and optional `timeout` (integer). When `developer-routes.json` is
  absent or has no `roles` section yet, the input `roles` object must name
  all five roles together (otherwise `setup` refuses with
  `USER_CONFIG_PLAN_INPUT_INVALID`). When `developer-routes.json` already has
  a `roles` section, naming even a single role is enough: only the named
  roles' `default_model` (and `timeout`, if given) change, and the other roles
  and keys stay as they are.
- `single_ai_mode` (optional boolean) — when present, requires the resolved
  configuration directory to be `<home>/.config/llmtool` (otherwise refuses with
  `USER_CONFIG_PLAN_SINGLE_AI_MODE_DIR_MISMATCH`) and plans
  `single-ai-mode.json` holding `{"single_ai_mode": <boolean>}`.
- `places` (optional object) — whole JSON document for `places.json`; requires
  `<home>/.config/llmtool` (otherwise refuses with
  `USER_CONFIG_PLAN_PLACES_DEPLOYMENT_DIR_MISMATCH`) and is validated by the
  place catalogue checker in `user_config_places_plan.py` `plan_extra_files`.
- `deployment` (optional object) — whole JSON document for `deployment.json`;
  requires `<home>/.config/llmtool`, is checked against the planned or present
  `places.json` catalogue, and plans `deployment.json` in
  `user_config_places_plan.py` `plan_extra_files`. A Claude Developer on your
  own machine (`local` place) has no command tool—`plan_extra_files` refuses
  `commands` there with `DEPLOYMENT_LOCAL_COMMANDS_UNAVAILABLE`, and
  `setup_guided.py` `build_input_document` omits `commands` for `local`—so
  Claude still edits files there while `llmtool` runs the project's checks
  itself.
- `remote_checks` (optional object) — whole JSON document for
  `remote-checks.json`; requires `<home>/.config/llmtool` (otherwise refuses
  with `USER_CONFIG_PLAN_PLACES_DEPLOYMENT_DIR_MISMATCH`), is checked by the
  setting's own checks in `remote_check_setting.py`
  `check_planned_remote_checks` against the planned `places.json` or the
  present one read without writing, and plans `remote-checks.json` after
  `places.json` through `user_config_places_plan.py` `plan_extra_files`. Each
  `place_id` must name an `ssh` place in that catalogue; the named project
  need not be registered yet. Without the section the file is never touched
  and the plan is unchanged.
- `reviewers` (optional object) — plans `reviewers.json` (`user_config_plan.py`
  `_plan_reviewers`); requires `<home>/.config/llmtool` (otherwise refuses with
  `USER_CONFIG_PLAN_REVIEWERS_DIR_MISMATCH`).
- `codex_developer` (optional object) — `model` and `effort` for the
  `codex-developer` profile in `config.yaml` (`user_config_codex_plan.py`
  `plan_codex_file`); creates `config.yaml` only when it is absent, with that
  profile alone (or together with a `claude_account` section in the same
  planned file), and never changes a present `config.yaml`.
- `claude_account` (optional object) — `config_dir` (absolute path of an
  existing private folder you made and signed in to `claude` first) and
  `roles` (non-empty list without doubles of `claude-developer`,
  `claude-reviewer`, and `claude-debug`). When `config.yaml` is absent,
  `setup` creates it with one `claude` account of the kind `claude` using that
  folder and each named role pointing to it; with `codex_developer` both
  sections go into the one planned `config.yaml`. A present `config.yaml` is
  never changed: it is kept when every named role already names an account of
  the kind `claude` with this folder (and the Codex Developer is as asked when
  that section is there too), and otherwise the plan refuses with
  `USER_CONFIG_PLAN_CLAUDE_ENTRY_BY_HAND` (or
  `USER_CONFIG_PLAN_CODEX_ENTRY_BY_HAND` for the Codex entry) so the entry is
  made by hand as this guide shows. The folder is checked by the real account
  reader (`role_config.py` `_validate_account_dir`): a missing folder, a link,
  a folder owned by someone else, or one that is group- or world-writable is
  refused with `USER_CONFIG_PLAN_INPUT_INVALID`. `setup` does not make or look
  inside the folder, does not sign in, and accepts no sign-in or key in the
  section; no output shows the folder path or a value of your file. Workers
  stay paused as before.
- `formal_review` (optional string) — `"required"` or `"not_required"`;
  requires `<home>/.config/llmtool` (otherwise refuses with
  `USER_CONFIG_PLAN_FORMAL_REVIEW_DIR_MISMATCH`) and plans `formal-review.json`
  holding `{"formal_review": "<value>"}` (`user_config_plan.py`
  `_plan_formal_review`). Without `formal-review.json`, a formal review is
  required (`formal_review_setting.py` `required`).

Naming a route in `developer_routes` or a role in `roles` starts no AI and
allows no Worker: for a new user, `user_config_plan.py` `_plan_policy` creates
`worker-dispatch.json` with every Worker paused until the user explicitly
allows it (see
[worker-dispatch.json](./optional-user-settings.md#worker-dispatchjson-which-workers-may-run)),
and an existing `worker-dispatch.json` is kept unchanged.

**Smallest user-config input document (synthetic values only):**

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
    "decided_at": "2026-01-01"
  },
  "developer_routes": {
    "agy": {
      "default_model": "gemini-example",
      "default_effort": "medium"
    }
  },
  "single_ai_mode": false
}
```

**Complete user-config input document with `agy`, `claude`, `opencode`, and all five roles (synthetic values only):**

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
    "decided_at": "2026-01-01"
  },
  "developer_routes": {
    "agy": {
      "default_model": "gemini-example",
      "default_effort": "medium"
    },
    "claude": {
      "default_model": "claude-example",
      "default_effort": "high"
    },
    "opencode": {
      "default_model": "example-provider/claude-example",
      "default_effort": "medium"
    }
  },
  "roles": {
    "codex-reviewer": {
      "default_model": "gpt-example",
      "timeout": 10800
    },
    "claude-reviewer": {
      "default_model": "claude-example",
      "timeout": 10800
    },
    "agy-reviewer": {
      "default_model": "claude-example",
      "timeout": 10800
    },
    "codex-debug": {
      "default_model": "gpt-example",
      "timeout": 10800
    },
    "claude-debug": {
      "default_model": "claude-example",
      "timeout": 10800
    }
  },
  "single_ai_mode": false
}
```

**Refusals:**

- `LLMTOOL_CORE_MISSING` — `Reinstall the llmtool package.`
- `LLMTOOL_LAUNCH_FAILED` — `The llmtool core could not be started.`
- `SETUP_CLI_INPUT_INVALID` — `--user-config` is missing, unreadable, or not a
  regular file (`setup_cli.py` `_read_user_config_file`).
- `SETUP_CLI_PLAN_NOT_APPLIABLE` — `--apply` was requested when a step refused
  or when `doctor` readiness reported required failures not covered by a planned
  `user_config` step (`developer_routes`, `dispatch_policy`) or a planned
  `data_directories` step creating `diagnostics` (`diagnostics_store`)
  (`setup_cli.py` `run_setup`, `setup_plan.py` `SetupPlan.appliable`).
- `SETUP_CLI_PLAN_DIGEST_MISMATCH` — `--plan-digest` does not match the rebuilt
  plan (`setup_cli.py` `run_setup`).
- Step-level plan or apply refusals are reported on the failing step. For
  wrong values in the `developer_routes` or `roles` input fields, `setup`
  answers with:
  - `USER_CONFIG_PLAN_INPUT_INVALID` (`user_config_plan.py` `_check_value`,
    `_apply_routes`) — wrong type, missing required key, unknown key, unknown
    role name, or fewer than all five roles when `developer-routes.json` has
    no `roles` section yet. When a declared field is at fault, `llmtool setup
    --plan` also names that field in its text and JSON output. Fix the input
    JSON structure or include all five roles, then re-run `llmtool setup
    --plan`.
  - `ROUTE_CONFIG_INVALID` (`developer_routes/__init__.py` `load_route_config`,
    called from `user_config_plan.py` `_route_loader_check`) — a model ID,
    `default_effort`, `limits`, or `timeout` value is not accepted for that
    route or role family (or an existing `developer-routes.json` has invalid
    structure). Fix the model ID, effort, limits, or timeout to match the
    route or role family rules below, then re-run `llmtool setup --plan`.
  - `USER_CONFIG_PLAN_ROUTE_ABSENT` (`user_config_plan.py` `_apply_routes`) —
    `developer_routes.gw-agent` was given when `developer-routes.json` does not
    already have a `gw-agent` route. Remove `gw-agent` from the input or add
    the full `gw-agent` route by hand first.
  - `USER_OVERRIDE_INVALID` (`user_config_plan.py` `_check_routes_size`,
    `_read_routes`) — adding routes or roles makes `developer-routes.json`
    exceed `resource_locator.MAX_RESOURCE_BYTES`, or the existing file is not a
    private regular file. Shorten `developer-routes.json` or fix its file type
    and permissions, then re-run `llmtool setup --plan`.
  - Other step-level refusals include
    `USER_CONFIG_PLAN_SINGLE_AI_MODE_DIR_MISMATCH`,
    `USER_CONFIG_PLAN_PLACES_DEPLOYMENT_DIR_MISMATCH`, and
    `SETUP_PLAN_READER_NOT_SCOPED`.

## Choose models and roles after setup

### What setup writes and what stays by hand

Through `--user-config` in `llmtool setup` (Step 5), you can configure `agy`, `claude`, and `opencode` in `developer-routes.json` and set `default_model` and `timeout` for the five Reviewer and Debug roles (`codex-reviewer`, `claude-reviewer`, `agy-reviewer`, `codex-debug`, `claude-debug`), as well as update the `profile` of a `gw-agent` route that is already in `developer-routes.json` (`user_config_plan.py` `_apply_routes`). Through `--user-config`, `setup` can also write `worker-dispatch.json` (when absent, all paused), `single-ai-mode.json`, `reviewers.json`, `places.json`, `deployment.json`, `remote-checks.json` (`user_config_places_plan.py` `plan_extra_files`, `remote_check_setting.py` `check_planned_remote_checks`), `config.yaml` (only when absent, with the Codex Developer profile when `codex_developer` is in the input and the Claude account and named roles when `claude_account` is in the input, together in one planned file; `user_config_codex_plan.py` `plan_config_file`, `user_config_claude_plan.py`), and `formal-review.json` (`user_config_plan.py` `_plan_formal_review`). The guided form of `llmtool setup` (Step 5) can also set the `agy`, `claude`, and `opencode` routes and `default_model` for those five roles (`setup_guided.py` `_ask_routes_and_roles`), `config.yaml` for `claude_account` when the `claude` route is chosen (`setup_guided.py` `_ask_claude_account`; Enter alone leaves it out), as well as `single-ai-mode.json`, `places.json`, `deployment.json`, and `formal-review.json` (`setup_guided.py` `_ask_formal_review`); it does not ask for `timeout`, `reviewers`, `codex_developer`, `remote_checks`, or a `gw-agent` profile update. The `--user-config` input can also give the optional `remote_checks` section (`user_config_plan.py` `_check_document`), the whole document of `remote-checks.json`; its entries are checked against the planned or present `places.json` catalogue and the named project need not be registered yet.

When `developer-routes.json` already exists, `setup` updates only the fields declared in your input file; any existing routes (such as `gw-agent`), unmentioned roles, and untouched keys (such as `remote_test_timeout`, `allowed_models`, or unknown keys) keep their values (`user_config_plan.py` `_apply_routes`).

Naming a route or a role in `developer-routes.json` starts no AI and allows no Worker: every Worker of a new user stays `PAUSED` in `worker-dispatch.json` (`user_config_plan.py` `_plan_policy`, `policy_template.py` `build_all_paused_policy`) until the user explicitly allows it (see [worker-dispatch.json](./optional-user-settings.md#worker-dispatchjson-which-workers-may-run)), and an existing `worker-dispatch.json` is kept unchanged.

What `setup` **cannot** write—and what stays by hand—is:

- Adding a new `gw-agent` route when `developer-routes.json` does not already have one (`user_config_plan.py` `_apply_routes` refuses with `USER_CONFIG_PLAN_ROUTE_ABSENT`).
- Setting `allowed_models` on any route or role, or setting `remote_test_timeout` in `developer-routes.json`.
- Changing a `config.yaml` that is already there, and creating one for anything other than the Codex Developer's model and effort or a `claude_account` section's Claude account with its named roles: other `accounts` and per-role `roles.<role>` overrides (such as `provider`, `provider_profile`, `model`, or `effort`) stay by hand. See [Choose the model of the Codex Developer](#choose-the-model-of-the-codex-developer).

Run `llmtool roles` to see what is already resolved and what is still open:

```sh
llmtool roles
```

After a minimal setup with only `agy` in `developer-routes.json`, `llmtool roles` exits `1` and prints `ERROR` lines (`ROUTE_NOT_CONFIGURED` or `ROLE_MODEL_NOT_ALLOWED`) for the roles whose route or registry entry is not configured yet (such as `claude-developer`, `gw-agent-developer`, the Reviewer roles, and the Debug roles). Even after a setup whose `--user-config` input also includes `claude`, `opencode`, and all five `roles`, any route that is not configured and not used (such as `gw-agent`) keeps its `ERROR` line (`ROUTE_NOT_CONFIGURED`) and the exit status `1`, which is no fault when you do not use that route.

### The two configuration files and where they live

Both files live in your user configuration folder:

- When `XDG_CONFIG_HOME` is not set: `<home>/.config/llmtool`
- When `XDG_CONFIG_HOME` is set to an absolute path: `$XDG_CONFIG_HOME/llmtool` (if `XDG_CONFIG_HOME` is empty or relative, `llmtool` refuses with `xdg-config-home-not-absolute`)

The two files are:

1. **`developer-routes.json`** — defines Developer routes (`agy`, `claude`, `gw-agent`, `opencode`) and the `roles` registry for Reviewer and Debug roles. `llmtool setup` can create and update `agy`, `claude`, `opencode`, `roles`, and an existing `gw-agent` profile; you edit this file by hand for a new `gw-agent` route, `allowed_models`, or `remote_test_timeout`. A valid `developer-routes.json` in your user configuration folder overrides any shipped default, and an invalid file refuses fail-closed without falling back.
2. **`config.yaml`** — required for a user of Claude as Developer (with a `claude` account, its own `config_dir`, and `roles.claude-developer` naming that account; without them, starting Claude as Developer refuses with `claude-developer config_dir is unavailable or invalid`, `role_config.py` `resolve_role`) and optional otherwise; per-user YAML file (at most 64 KiB, strict YAML with no aliases or duplicate keys) for `accounts` and per-role overrides under `roles`. Make the Claude account folder and sign in to `claude` with it yourself first (`chmod 700`); `setup` does not create or sign in to it. `llmtool setup` creates `config.yaml` only when it is absent and the input file has the `codex_developer` and/or `claude_account` section (or the guided form answers `Absolute path of the Claude account folder` when choosing the `claude` route; Enter alone leaves it out), with the Codex Developer profile and/or one `claude` account and the named roles (`claude-developer`, `claude-reviewer`, `claude-debug`) pointing to it, both sections together in one planned file; it never changes a present `config.yaml` (keeping a matching one unchanged and refusing with `USER_CONFIG_PLAN_CLAUDE_ENTRY_BY_HAND` otherwise). When `config.yaml` is already there with a different entry (or an entry that cannot be kept), the entry is still made by hand as shown below.

Both files must be regular files (not symlinks) inside a real, non-symlink user configuration directory owned by you.

**In an installed package without a user `developer-routes.json`:** the npm package build does not pack a `developer-routes.json` file. If you have not created `developer-routes.json` (either through `llmtool setup` or by hand), there is no shipped default to fall back to, and `llmtool` refuses route and role resolution with `ROUTE_CONFIG_UNAVAILABLE`.

### Add a Developer route

You can add `agy`, `claude`, and `opencode` through `llmtool setup` (Step 5), either with the `--user-config` input file or through the guided form (answer `yes` to `Choose the AI routes and models now?`), and update an existing `gw-agent` profile through `--user-config`; or edit `developer-routes.json` by hand for a new `gw-agent` route, `allowed_models`, or `remote_test_timeout`. In `developer-routes.json`, the top-level object requires `schema_version` (`1`) and `routes`, and optionally accepts `roles` and `remote_test_timeout` (integer `1` to `3600`, default `1800`). `routes` must contain `agy` and may also contain `claude`, `gw-agent`, and `opencode`:

| Route | Required fields | Allowed values | Program required |
|---|---|---|---|
| `agy` | `executable`, `default_model`, `default_effort`, `denied_dirs`, `state_dirs` | `executable`: `"agy"`; `default_model`: lower-case model ID of a known family (`claude`, `gemini`, `codex`, `qwen`, `deepseek`, `kimi`, `glm`, `llama`, `mistral`, `grok`, max 128 chars, no `://` or `..`); `default_effort`: `"minimal"`, `"low"`, `"medium"`, or `"high"`; `denied_dirs`: `[".gemini"]`; `state_dirs`: `{"policy": "private-temp-only"}` | `agy` on `PATH` |
| `claude` | `executable`, `default_model`, `default_effort`, `denied_dirs`, `state_dirs` | `executable`: `"claude"`; `default_model`: same lower-case known-family ID rules as `agy`; `default_effort`: `"low"`, `"medium"`, `"high"`, `"xhigh"`, or `"max"`; `denied_dirs`: `[".claude"]`; `state_dirs`: `{"policy": "private-temp-only"}` | `claude` on `PATH` |
| `gw-agent` | `package_path`, `default_model`, `allowed_models`, `default_effort`, `profile_name`, `profile`, `authorization_ref`, `allowed_data_classes`, `budgets` | `package_path`: path starting with `/` or `~/`; `default_model`: `[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}` (or `"gw"`); `allowed_models`: exact one-item list `[default_model]`; `default_effort`: `"minimal"`, `"low"`, `"medium"`, or `"high"`; `profile_name`: non-empty string; `profile`: mapping with `auth_env` (`null` or `"GW_AGENT_API_KEY"`) and `model` equal to `default_model` (plus `adapter`, `base_url`, `context_cap_tokens`, `max_output_tokens`, `allowed_data_classes`, and optional `data_class_map` when updated by `setup`); `authorization_ref`: non-empty string; `allowed_data_classes`: non-empty list of unique non-empty strings; `budgets`: direct limits (`max_turns` `1`–`1000`, `max_input_tokens` `1`–`50000000`, `max_output_tokens` `1`–`5000000`, `max_wall_seconds` `1`–`86400`, `max_tool_result_bytes` `256`–`1048576`, `max_sent_bytes` `1024`–`536870912`) or `_multiplier` equivalents for input/output tokens | `gw-agent` package at `package_path` |
| `opencode` | `executable`, `default_model`, `default_effort` | `executable`: `"opencode"`; `default_model`: `provider/name` with optional `#variant` (`1`–`128` chars, no `://`, `..`, or newlines); `default_effort`: `"low"`, `"medium"`, or `"high"` | `opencode` on `PATH` |

Any route may also include optional `allowed_models` (1 to 16 unique valid model IDs for that route; shape-checked only, not enforced as a membership list except on `gw-agent`) and optional route limits:

- `default_timeout` and `max_timeout`: must be given together as a pair (`1` <= `default_timeout` <= `max_timeout` <= `18000` seconds; without them, both default to `600`).
- `max_diff_bytes`: `1024` to `5242880` (default `65536`).
- `max_task_paths`: `1` to `1024` (default `1024`).
- `max_prompt_bytes`: `1` to `5242880` (default `5242880`).

Do not add `remote_commands` to the `claude` route; that key is retired and refused like any unknown key (remote command permissions come from `deployment.json` and `places.json`). Also note that `opencode-developer` appears in `llmtool roles`, but has no route or registry mapping in the current role resolver; it takes its model from `roles.opencode-developer` or `providers.opencode-developer` in `config.yaml`, and without one there from the model built into llmtool, not from `developer-routes.json` (`task_submission_cli.py` `_opencode_developer_profile`).

### Choose the model of the Codex Developer

The Codex Developer takes its model and effort from the `codex-developer` profile in `config.yaml`, not from `developer-routes.json`. The `--user-config` input file of `llmtool setup` (Step 5) may hold one more optional top-level section for it; the guided form does not ask for it:

```json
"codex_developer": {
  "model": "gpt-example",
  "effort": "medium"
}
```

- Both keys are required strings and no other key is accepted, so no account, sign-in, or key can be given here. `model` must be an ID of the Codex/GPT family and `effort` one of `"low"`, `"medium"`, `"high"`, or `"xhigh"`; anything else refuses with `USER_CONFIG_PLAN_INPUT_INVALID`.
- **No `config.yaml` yet:** the plan shows `config.yaml` as a file to create, and the apply creates it with only this profile.
- **`config.yaml` is there and its Codex Developer already gives this model and effort:** the file is kept as it is.
- **`config.yaml` is there with anything else** (another model or effort, no `codex-developer` profile, or a file `llmtool` cannot read): the plan refuses with `USER_CONFIG_PLAN_CODEX_ENTRY_BY_HAND` and changes nothing. Make the entry by hand as below, or remove the section from the input file, then plan again.

By hand, add this profile under `providers` in `config.yaml` (made-up model ID):

```yaml
providers:
  codex-developer:
    type: codex-cli
    model: gpt-example
    provider_options:
      reasoning_effort: medium
```

The profile is always needed. A `model` or `effort` under `roles.codex-developer` takes the place of the one in the profile, but does not replace the profile itself. An account for the Codex Developer is also added by hand (see [Give a role its own account folder](#give-a-role-its-own-account-folder)). The section starts no AI and allows no Worker: the Codex Developer of a new user stays `PAUSED` in `worker-dispatch.json`.

### Choose models for the five Reviewer and Debug roles

You can set `default_model` and `timeout` for the Reviewer and Debug roles through `llmtool setup --user-config` (Step 5); the guided form of `llmtool setup` (Step 5) can also set `default_model` for the five roles but does not ask for `timeout`. You can also add and edit the top-level `roles` object in `developer-routes.json` by hand (including `allowed_models`). When `roles` is present in `developer-routes.json`, it must include **all five** canonical roles:

- **`codex-reviewer`** and **`codex-debug`**: Codex/GPT family (`gpt-...` or `codex-...`, lower-case, no provider prefix, and no `claude` or `anthropic` marker).
- **`claude-reviewer`**, **`agy-reviewer`**, and **`claude-debug`**: Claude family (`claude-...`, lower-case, no provider prefix, and no `gpt`, `codex`, or `openai` marker).

Each entry accepts `default_model`, `allowed_models` (1 to 16 unique models of that role's family; shape-checked only, not a membership list), and `timeout` (`1` to `18000` seconds, default `10800`), and must include at least `default_model` or `allowed_models`. You can also override a role's `model`, `effort`, or `provider` in `config.yaml` under `roles.<role>` (or via environment variables `LLMTOOL_ROLE_<ROLE>_MODEL`, `_EFFORT`, `_PROVIDER`, `_PROVIDER_PROFILE`, `_ACCOUNT`), as long as the model matches the role's family.

### Give a role its own account folder

To isolate a role's CLI state in its own account folder, define an `accounts` entry in `config.yaml` and reference it from `roles.<role>`:

1. Under `accounts.<name>`, set both required keys:
   - `kind`: `"claude"` or `"codex"`
   - `config_dir`: absolute path to an existing, non-symlink directory owned by you and not group- or world-writable (for example `chmod 700`). `llmtool` checks only the directory's metadata and never reads its contents.
2. Under `roles.<role>`, set `account: <name>` (and optionally `provider`, `provider_profile`, `model`, `effort`). If you set both `account` and `provider`, `provider` must match the account's `kind`.

### No credentials in configuration files

Never put API keys, tokens, or passwords in `developer-routes.json` or `config.yaml`. In `developer-routes.json`, `gw-agent` `profile.auth_env` accepts only `null` or the environment-variable name `"GW_AGENT_API_KEY"`. In `config.yaml`, `accounts.<name>.config_dir` is only a directory path.

### Synthetic examples accepted by the loaders

This `developer-routes.json` uses made-up model IDs of the required families and passes strict route validation:

```json
{
  "schema_version": 1,
  "routes": {
    "agy": {
      "executable": "agy",
      "default_model": "gemini-example",
      "default_effort": "medium",
      "denied_dirs": [".gemini"],
      "state_dirs": { "policy": "private-temp-only" }
    },
    "claude": {
      "executable": "claude",
      "default_model": "claude-example",
      "default_effort": "medium",
      "denied_dirs": [".claude"],
      "state_dirs": { "policy": "private-temp-only" }
    },
    "gw-agent": {
      "package_path": "/opt/example/gw-agent",
      "default_model": "gemini-example",
      "allowed_models": ["gemini-example"],
      "default_effort": "medium",
      "profile_name": "example-profile",
      "profile": {
        "auth_env": null,
        "model": "gemini-example"
      },
      "authorization_ref": "example-auth-ref",
      "allowed_data_classes": ["SYNTHETIC"],
      "budgets": {
        "max_turns": 10,
        "max_input_tokens": 100000,
        "max_output_tokens": 4096,
        "max_wall_seconds": 3600,
        "max_tool_result_bytes": 65536,
        "max_sent_bytes": 1048576
      }
    },
    "opencode": {
      "executable": "opencode",
      "default_model": "example-provider/claude-example",
      "default_effort": "medium"
    }
  },
  "roles": {
    "codex-reviewer": { "default_model": "gpt-example" },
    "claude-reviewer": { "default_model": "claude-example" },
    "agy-reviewer": { "default_model": "claude-example" },
    "codex-debug": { "default_model": "gpt-example" },
    "claude-debug": { "default_model": "claude-example" }
  }
}
```

This optional `config.yaml` uses made-up names (with `config_dir` pointing to an existing private directory owned by you):

```yaml
accounts:
  example-claude:
    kind: claude
    config_dir: /path/to/private/claude-config
roles:
  claude-developer:
    account: example-claude
  codex-developer:
    provider: codex
    model: gpt-example
    effort: medium
```

### Check the result with `llmtool roles`

```sh
llmtool roles
```

`llmtool roles` is read-only: it writes nothing and never prints `config_dir` paths or credentials. It prints one tab-separated line per role (`role`, `provider`, `account`, `model`, `effort`, `source`, `model_source`, with `-` for unset fields) and exits `0` when every role resolves.

When a role cannot be resolved, it prints `role	ERROR	<CODE>` and exits `1`. The most frequent codes are:

- `ROUTE_CONFIG_UNAVAILABLE` — `developer-routes.json` could not be found or resolved (for example, in an installed package before you create `developer-routes.json`, or when `XDG_CONFIG_HOME` is invalid). Create `developer-routes.json` in your user configuration folder or fix `XDG_CONFIG_HOME`.
- `ROUTE_NOT_CONFIGURED` — `developer-routes.json` is valid, but has no entry for that route (`role_config.py` `_route_entry`). This is no fault when you do not use that route (for example `gw-agent`).
- `ROUTE_CONFIG_INVALID` — `developer-routes.json` has invalid JSON, duplicate keys, missing required fields (such as `agy`), or an invalid route or limit value. Fix the syntax or fields in `developer-routes.json`.
- `ROLE_MODEL_NOT_ALLOWED` — a role's model is missing, malformed, or from the wrong model family (for example, the `roles` section is missing from `developer-routes.json`, or a Reviewer/Debug role uses a model from another family). Add `roles` in `developer-routes.json` or fix the model ID.
- `ROLE_CONFIG_INVALID` — `config.yaml` has invalid YAML, unsupported fields, an unknown `account` name, or a `provider` that does not match the account's `kind`. Fix `config.yaml`.
- `ROLE_ACCOUNT_DIR_INVALID` — an `accounts.<name>.config_dir` directory is missing, relative, a symlink, not owned by you, or group-/world-writable. Create a private directory (`chmod 700`) and use its absolute path.

## Set up your GitHub logins and AI sign-in

For how each AI program (`claude`, `codex`, `opencode`, `agy`) uses its own sign-in, see [AI program sign-in](./ai-program-sign-in.md).

Before registering a project in Step 6, configure your two GitHub logins in
`owner-anchors.json` and sign in the AI account in its own `gh` configuration
folder.

**Write `owner-anchors.json` by hand:** `setup` does not write this file.
Create `<home>/.config/llmtool/owner-anchors.json`
yourself with two required fields:

- `schema_version` — integer `1`.
- `github_logins` — object with `owner` (your GitHub login) and `ai` (the AI
  account's GitHub login). Both must be valid GitHub logins, and the two logins
  must differ (`owner_anchors.py`).

The optional fields `gw_agent_policy` and `retain_release_issues` are not
needed.

Complete example with made-up logins:

```json
{
  "schema_version": 1,
  "github_logins": {
    "owner": "example-owner",
    "ai": "example-ai"
  }
}
```

The folder `<home>/.config/llmtool` must be a real directory (not a symlink),
owned by you, with permissions `0700`, and no ancestor directory may contain
`.git` or be group- or world-writable (`owner_anchors.py`). The file
`owner-anchors.json` must be a regular file (not a symlink and with link count
`1`), owned by you, with permissions `0600` (`owner_anchors.py`).

**Sign in the AI account with `gh`:** sign in the AI account into its own
configuration folder `<home>/.config/gh-ai` so that your other `gh` sign-in on
the machine stays as it is (`github_identity.py`):

```sh
GH_CONFIG_DIR="$HOME/.config/gh-ai" gh auth login
```

You run this sign-in alone; `llmtool` never asks for it.
During project registration, `llmtool` checks the signed-in login of
`<home>/.config/gh-ai` against the `ai` login in `owner-anchors.json`
(`ai_github_exec.py` `verified_ai_env`, `project_observers.py`), so
`github_identity` in the project's config file must be that same AI account.

**Find the `user_id` of the AI account:** the project's config file in Step 6
asks for the login and the number of the AI account. This command prints both:

```sh
GH_CONFIG_DIR="$HOME/.config/gh-ai" gh api user --jq '.login, .id'
```

**Where the home folder comes from:** the login check reads `owner-anchors.json`
from the home folder that the operating system records for your account
(`owner_anchors.py`), while `<home>/.config/gh-ai` and `doctor` follow the
variable `HOME` (`ai_github_exec.py`, `doctor.py`). For almost every user both
are the same; anyone who sets `HOME` to another folder needs
`owner-anchors.json` in both.

**Check with `doctor`:** `llmtool doctor --json` shows the
optional component `github_identity` with fixed codes and never a login
(`doctor.py`, `github_identity_readiness.py`):

- `GITHUB_IDENTITY_OK` — `owner-anchors.json` and `<home>/.config/gh-ai` both
  pass local checks.
- `OWNER_ANCHORS_MISSING` — create `<home>/.config/llmtool/owner-anchors.json`
  (`0700` folder, `0600` file).
- `OWNER_ANCHORS_DIRECTORY_NOT_PRIVATE` — make `<home>/.config/llmtool` a real
  directory owned by you with permissions `0700`.
- `OWNER_ANCHORS_FILE_NOT_PRIVATE` — make `owner-anchors.json` a regular file
  (no symlink or extra hard link) owned by you with permissions `0600`.
- `OWNER_ANCHORS_MALFORMED`, `OWNER_ANCHORS_SCHEMA_INVALID`, or
  `OWNER_ANCHORS_SCHEMA_VERSION_UNSUPPORTED` — fix the UTF-8 JSON syntax,
  `schema_version` (`1`), or required fields in `owner-anchors.json`.
- `GITHUB_IDENTITY_INVALID` — set two distinct, valid GitHub logins for `owner`
  and `ai` in `owner-anchors.json`.
- `AI_GH_CONFIG_MISSING` — create `<home>/.config/gh-ai` and sign in there with
  `GH_CONFIG_DIR="$HOME/.config/gh-ai" gh auth login`.
- `AI_GH_CONFIG_SYMLINK`, `AI_GH_CONFIG_NOT_DIRECTORY`,
  `AI_GH_CONFIG_NOT_OWNED`, or `AI_GH_CONFIG_UNREADABLE` — replace
  `<home>/.config/gh-ai` with a real, non-symlink directory owned by you and
  readable by you.

The `github_identity` component does not prove that the sign-in works
(`github_identity_readiness.py`); running project registration (Step 6) does.

**Check the remote-checks setting with `doctor`:** `llmtool doctor --json` and
its readiness result also report the optional component `remote_checks` after
`github_identity` (`doctor.py` `_check_remote_checks`,
`remote_check_setting.py` `check_remote_check_setting_readonly`). Without
`<home>/.config/llmtool/remote-checks.json` it is `SKIPPED` with
`REMOTE_CHECK_SETTING_NOT_SET`. When the file and every entry pass the
setting's own checks against `places.json` it is `PASS`, and its details list
only the keys of the projects that have an entry. Any mistake is `FAIL` with
the setting's own refusal code and a short remedy, and an unexpected error is
`FAIL` with `REMOTE_CHECKS_CHECK_FAILED`. It never shows a host, user, place id
or path, starts no program, contacts no host and writes nothing, also not the
record of place ids; its failure is not a required failure.

**Check the Claude Developer's account folder with `doctor`:**
`llmtool doctor --json` and its readiness result also report the optional
component `claude_developer_account` after `remote_checks` (`doctor.py`
`_check_claude_developer_account`, `role_config.py` `_validate_account_dir`):

- `SKIPPED` with `CLAUDE_DEVELOPER_ACCOUNT_SKIPPED` — `worker-dispatch.json`
  does not allow `claude-developer`, or its policy cannot be read. If you want
  to use `claude-developer`, allow it there and make sure that the policy can
  be read.
- `PASS` with `CLAUDE_DEVELOPER_ACCOUNT_OK` — `claude-developer` is allowed, and
  its role names an account in `config.yaml` whose `config_dir` is an absolute
  path to an existing, non-symlink directory owned by you and not group- or
  world-writable.
- `FAIL` with `CLAUDE_DEVELOPER_ACCOUNT_UNCONFIGURED` — the role names no
  account, or the account's folder does not meet those conditions. Add a private
  Claude account folder for `claude-developer` in `config.yaml`, name it for the
  role, and sign in to Claude once for that folder.
- `FAIL` with the role settings' own code, for example `ROLE_CONFIG_INVALID` —
  there is another mistake in the role settings. Check the `claude-developer`
  role and account settings in `config.yaml`.
- `FAIL` with `CLAUDE_DEVELOPER_ACCOUNT_CHECK_FAILED` — an unexpected error
  stopped the check. Check the same settings, then run `doctor` again.

Doctor looks only at the settings and at the folder's place and rights, not into
the folder: it checks no sign-in, and a `PASS` is no proof of one. The component
never shows the folder or the account's name, and its failure is not a required
failure.

**Sign out:** run `gh auth logout` with the same variable:

```sh
GH_CONFIG_DIR="$HOME/.config/gh-ai" gh auth logout
```

This removes the sign-in from `<home>/.config/gh-ai` only and takes nothing
back at GitHub. One GitHub account for both logins is refused with
`GITHUB_IDENTITY_INVALID` (`owner_anchors.py`); two different accounts are
needed.

## Step 6: Register a project

```sh
llmtool project register <key> --plan --config <file>
llmtool project register <key> --apply --config <file> --plan-digest <digest>
```

Neither form prompts or needs a terminal (`project_cli.py` `run_project_register`). Running `project register` without `--plan` or `--apply` (and without `--config` or `--plan-digest`) writes nothing and refuses with `PROJECT_INPUT_REQUIRED`; any other option combination exits with usage error `2`. `llmtool setup` (Step 5) can also run this registration as its `project_register` step when given `--project <key>` and `--project-config <file>` (`setup_cli.py` `run_setup`).

**What must be there before:**

- The primary checkout (`canonical_root`) with its `origin` remote URL matching `repository.allowed_origins` (`project_observers.py`, `project_mutation_preflight.py`).
- The workspace folder (`workspace_root`) as an existing, non-symlink, owner-only (not group- or world-writable) directory that does not overlap `canonical_root`, your home directory, or `<home>/.config/llmtool` (`trust.py` `_validate_roots`).
- The tasks folder (`tasks_root`) inside `workspace_root` (a strict child of `workspace_root`) as an existing, non-symlink, owner-only directory (`trust.py` `_validate_roots`).
- Both folders with the mode `0700`. The registration accepts more, but the first worktree is refused with `D6_PATH_INVALID` when the tasks folder has another mode (`d6_worktree_lifecycle.py` `_safe_dir`). Make them like this, with your own paths:

  ```sh
  mkdir -p /path/to/example-workspace/tasks
  chmod 700 /path/to/example-workspace /path/to/example-workspace/tasks
  ```

- The AI account's GitHub sign-in in `<home>/.config/gh-ai` (`gh` authenticated
  as the `ai` login in `owner-anchors.json`, matching `github_identity` in the
  project's config file; see "Set up your GitHub logins and AI sign-in" above,
  `project_observers.py`). For `--apply`, `<home>/.config/llmtool` must also
  exist as an owner-only (`0700`) directory so the registry lock can be acquired
  (`project_register_commit.py`).

**Config file fields and location (`project_register_plan.py`, `project_trust_schema.py`):**

Put the registration settings in a strict JSON regular file (no BOM, no duplicate keys, no non-finite constants, size `1` to `16 KiB`), owned by you and not group- or world-writable, not a symlink. The config file must **not** lie inside `canonical_root` or `workspace_root` (`_config_outside_roots`).

Required fields (10 base fields):

- `canonical_root`, `workspace_root`, `tasks_root` — absolute normalized ASCII directory paths.
- `repository` — object with `slug` (`"owner/repo"`), `allowed_origins` (1 or 2 URLs from `git@github.com:<slug>.git` and `https://github.com/<slug>.git`), and optional `approval_refs`.
- `target_branch` — branch name accepted by `git check-ref-format --branch`. Use `main`: this version refuses to publish for another target branch with `PROJECT_TARGET_BRANCH_UNSUPPORTED` (`task_advance.py` `_publish_task`).
- `github_identity` — object with `login` and integer `user_id` (>= 1) of the AI account; [Set up your GitHub logins and AI sign-in](#set-up-your-github-logins-and-ai-sign-in) shows the command that prints both.
- `permissions` — object with exact boolean keys `worktree_write`, `branch_push`, `pull_request_write`, `issue_write`, and `merge`. For llmtool to publish and merge, `worktree_write`, `branch_push`, `pull_request_write`, and `merge` must be `true`, as in the example. `llmtool project update` cannot change them later, and your consent in [Step 7](#step-7-grant-consent-interactively) is still needed.
- `ci_trust` — either `null` or a CI trust object (`mode`, `github_actions_app_id`, `workflows`, `not_run_checks`).
- `checks` — list of validation check objects (`name`, `mode`, `command` or `github_check`, optional `required: true`, and only with `mode` `"local"` the optional `tool_folders` and `internet`, described under "Local checks" below), or `[]` for `NOT_TESTED`.
- `tools` — object with exact keys `git`, `gh_path`, and `lsof` (`git` and `lsof` are each `null` or an absolute normalized file path; `gh_path` is `null` or a colon-separated list of 1 to 6 folders in which `gh` lies, not the path of `gh` itself).

**Local checks (`mode: "local"`):** `llmtool` runs the check in a fresh exported copy of the commit that holds only the commit's files, with no installed `node_modules` folder and no virtual environment from the checkout (`selfdev_local_check.py` `run_exported_local_check`, `project_check_step.py` `run_project_local_check`). No shell reads the `command` list (`local_check_runner.py` `run_local_check`), so a pattern such as `*.js`, a variable or `&&` is not worked out by a shell; name each file in the list or let the program do it itself. Programs are found on a `PATH` holding only `/usr/bin`, `/bin`, `/usr/sbin` and `/sbin`, and `HOME` and `TMPDIR` are empty private folders. A program in `/usr/local/bin`, `/opt/homebrew/bin` or a version manager's folder is therefore not found by its name; give its full path, which `command -v` shows. (`npm` does not work even with its full path, because it looks for `node` on `PATH`.)

For a Node project without dependencies, a check's `command` list is `["/usr/local/bin/node", "--test", "test/example.test.js"]` (made-up example). To try a check the same way before registration, in a fresh checkout of the commit put `env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME=<empty-folder> TMPDIR=<empty-folder>` in front of the command:

```sh
env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME=<empty-folder> TMPDIR=<empty-folder> /usr/local/bin/node --test test/example.test.js
```

Such a trial by hand is not contained: it can reach more than the declared check will, so a tool in your home folder works in the trial and is still closed to the check until you name its folder.

**What a local check needs on your machine:** every declared local check runs contained (`project_check_containment.py` `ContainedCheckRunner`). On macOS llmtool uses `sandbox-exec`, which is part of the system. On Linux it uses `/usr/bin/bwrap` (Bubblewrap), which you install yourself, usually as the package `bubblewrap` of your system; it also needs a Python of the system, such as `/usr/bin/python3`, and a system that lets a normal user make a contained place. llmtool changes no setting of the system. When it cannot be shown that the containment holds, the check does not run and nothing is pushed; there is no run without containment. The answer then names the reason, see [When a local check was not run](./a13-project-refusals.md#when-a-local-check-was-not-run-check_refusal).

**Tool folders and internet:** a local check may have two more fields (`project_checks.py` `validate_project_checks`). Without them it has internet and no tool folder.

- `tool_folders` — a list of full paths of folders that the check may read, but not write. Each path begins with `/`; `~` is not worked out.
- `internet` — `true` or `false`.

A made-up example with both fields, for a Node of a version manager in the home folder (on macOS the path begins with `/Users/` instead of `/home/`):

```json
{
  "name": "unit-tests",
  "mode": "local",
  "command": ["/home/example/.nvm/versions/node/v22.1.0/bin/node", "--test", "test/example.test.js"],
  "tool_folders": ["/home/example/.nvm/versions/node/v22.1.0"],
  "internet": false
}
```

Which folders to name:

- **A program in your home folder:** the folder that holds the whole tool, as in the example, and not only its `bin` folder. Name the smallest folder that is enough, because the check can read all of it.
- **A virtual environment:** its own folder and the folder of the Python it was made from. The line `home` in its file `pyvenv.cfg` shows the `bin` folder of that Python; name the folder above that `bin`. A Python in a system folder such as `/usr` needs no naming.
- **A program that is reached through a link:** the folder that holds the link and also the folder that the link leads to.
- **On Linux, a program outside the system folders,** for example in `/opt`: its folder too. The system folders (`/usr`, `/bin`, `/sbin`, `/lib`, `/lib32`, `/lib64` and `/etc`) can be read without being named, and naming one of them is refused.

Give the real folder, not a link to it. The home folder itself, a shared folder for temporary files such as `/tmp`, and every folder above one of them are refused. On Linux a tool folder that holds a socket, a pipe or a device is refused too. Registration looks only at the form of the two fields; whether a folder can be used is judged when the check runs (`local_check_boundary.py` and `local_check_boundary_linux.py`, `_checked_folder`).

You set both fields at registration, or later with `llmtool project update` ([Changing a registered project's settings](#changing-a-registered-projects-settings)), after which consent must be granted again. A project that is already registered needs no new registration: its local checks run contained too, and one whose program lies in your home folder does not run until you name the folder.

### What local and remote checks run with

- **Local checks (`mode: "local"`):** a declared local check runs your project's own `command` on code that an AI has just written, on your own machine, and it runs contained. Containment narrows what a check can reach; it does not make unread code safe. Version 0.1.1 and older have no containment and do not know the fields `tool_folders` and `internet`: there a local check runs with the full rights of your user account.
  - **What it can use:** it can read and write its copy of the commit, its private home folder and its private temporary folder. It can read the tool folders that you name, and the folders of the system.
  - **What is closed:** the rest of your home folder, the temporary files of others, and services that are reached through a socket file, such as Docker. It cannot write outside its own folders.
  - **What stays open on macOS and Linux:** internet, and with it other computers in your own network, unless the check has `"internet": false`. A check that has internet can send out everything it can read, the project copy and the tool folders included.
  - **What stays open on macOS:** servers that listen on `127.0.0.1` of your computer, also with `"internet": false`, so a local database or `llmtool board` can be reached. Files outside the home folders and the temporary folders can be read as far as your user can read them, for example on another disk, and of a file in a closed folder the check can still see that it is there, its size and its times, when it knows the path.
  - **What stays open on Linux:** when the check has internet, servers that listen on `127.0.0.1` of your computer, and local sockets that have a name without a path. With `"internet": false` both are closed. A socket or pipe that a program outside makes in a tool folder after llmtool has looked through the folder is not noticed.
  - **What goes to an AI provider:** when a declared local check fails at the first publish, the end of the failed check's output goes to the AI provider of the Developer for the one automatic repair (`project_check_store.py` `save_project_check_output`, `review_repair.py` `_project_check_packet`). Output that the check on emitted output (`test_output_excerpts.py`) refuses as possibly holding sensitive content is withheld and not stored or sent (`project_check_store.py` `save_project_check_output`, `review_repair.py` `_project_check_text`), but this screening does not find everything, so a check should print nothing private. In the same way, when a required GitHub check fails at the published commit of the pull request, the end of the failed GitHub check's log goes to the AI provider of the Developer for the one automatic repair (`project_check_failure.py` `read_check_failure`, `review_repair.py` `_github_check_packet`); text that the screening refuses (including a log holding a private-key block anywhere) is withheld (`project_check_failure.py` `TEXT_WITHHELD`, `task_submission_cli.py` `_screen_text`), and this screening does not find everything, so a workflow should print nothing private.
- **Remote checks (`mode: "remote"`):** a declared remote check is judged by the answer returned by your own SSH host (`remote_check_runner.py` `run_remote_check`). Whoever controls that host can make a check look passed, and when `merge` permission and consent are given, `llmtool` then merges automatically when nothing else stands in the way (`project_merge_decision.py` `decide_project_task_merge`).

What you can do with the options `llmtool` provides:

- Declare as a `"mode": "local"` check only a command you would run yourself on code you have not read yet.
- For code that should not reach what stays open to a local check, or that needs something closed to it, use a `"mode": "github"` check (see [GitHub checks for a registered project](./a13-github-checks.md)) or a `"mode": "remote"` check on a separate SSH host that holds nothing private (configured in `remote-checks.json` and `places.json`).
- Name as a remote host only a machine you control.
- Leave the `merge` permission off when a person should look before each merge—either by setting `"merge": false` in `permissions` here (`project update` cannot change `permissions` later) or by omitting `merge` from `llmtool consent grant` in [Step 7](#step-7-grant-consent-interactively). `llmtool` then refuses automatic merge (with `PROJECT_PERMISSION_DENIED` when `permissions.merge` is `false`, or for missing `merge` consent) and merges nothing: you inspect and merge the pull request yourself on GitHub, and a later `llmtool task advance` sees the merge (`PROJECT_MERGE_FOUND`, `task_advance.py` `_record_found_project_merge`) and finishes the Task.

Declaration pair, needed to run a Task (the registration accepts a file without both, but not with only one):

- `data_class` (`"PUBLIC"`, `"INTERNAL"`, `"RESTRICTED"`, or `"LOCAL_ONLY"`) and `allowed_providers` (non-empty list of unique names from `"claude"`, `"codex"`, `"opencode"`, `"agy"`, `"gw-agent"`). Supplying only one is refused with `PLAN_CONFIG_INVALID`. Without the two, every start of a Developer and of a Reviewer is refused with `PROJECT_PROVIDER_UNDECLARED`; with them, a provider that is not in the list is refused with `PROJECT_PROVIDER_NOT_ALLOWED` (`project_provider_allowance.py`). Name the provider of the Developer and of the Reviewer: `claude` for `claude-reviewer`, `codex` for `codex-reviewer`, and `agy` for `agy-reviewer`.

Observed by `llmtool` and refused in the file: `llmtool` supplies `project_id` from `<key>` and `schema_version` (`1`), observes `repository_identity` from GitHub (`repos/<slug>`) and `root_identity` from the filesystem (`canonical_root` and `.git` device/inode), and refuses any of these fields—or any unknown field—in the config file with `PLAN_CONFIG_INVALID`.

**Complete synthetic example:**

Apart from the three folders (`canonical_root`, `workspace_root`, `tasks_root`), which must exist on disk, the assembled document from this config is accepted by `project_trust_schema.py` `validate_project_trust`:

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
    "issue_write": false,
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
  "allowed_providers": ["claude", "codex"]
}
```

**Two-step flow:**

1. **Plan (read-only):** `--plan --config <file>` validates the key, config, paths, uniqueness, legacy separation, and mutation preflight. It takes no lock, writes nothing, and makes only read-only Git queries and read-only GitHub `GET` requests (`repos/<slug>` and `user`; no permission probe or write). It prints `project_id=<key>`, `registry=create` or `registry=update`, the files to be written (`projects/<key>/trust.json` and `registry.json`), `trust_file=...`, and `plan_digest=<digest>`.
2. **Apply:** `--apply --config <file> --plan-digest <digest>` acquires the exclusive registry lock, rebuilds the plan from the current inputs, confirms `--plan-digest` matches `plan_digest`, and writes:
   - `projects/<key>/trust.json` — the project's trust file;
   - `registry.json` — updated (or created) with the project's `trust_sha256` (the commit point).

   On success it prints `project <key> registered` (or `project <key> registered; durability could not be confirmed` if directory sync could not be confirmed).

**Most likely refusals:**

- `PROJECT_KEY_INVALID` — `<key>` fails `[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?` (1–64 lowercase ASCII letters, digits, or hyphens, no leading/trailing hyphen). Use a valid project key.
- `PROJECT_KEY_COLLISION` — `<key>` collides (after ASCII case folding) with a registered key or an existing entry (including an orphan directory) under `projects/`. Choose a different key.
- `PLAN_CONFIG_INVALID` — `--config <file>` is missing, unreadable, not a private regular file, not strict JSON, inside `canonical_root` or `workspace_root`, has unknown or observed-only fields, or gives only one of `data_class` and `allowed_providers`. Fix the file path, permissions, location, or fields.
- `TRUST_PATH_INVALID` — one of `canonical_root`, `workspace_root`, or `tasks_root` is missing, a symlink, not a directory, not owned by you, or group-/world-writable. Create or fix the directory and its permissions.
- `TRUST_PATHS_OVERLAP` — `canonical_root` and `workspace_root` overlap, `tasks_root` is not a strict child of `workspace_root`, or a root equals home or overlaps `<home>/.config/llmtool`. Separate the directories and place `tasks_root` inside `workspace_root`.
- `PROJECT_IDENTITY_UNVERIFIED` — the folder in `canonical_root` is not the
  main folder of a Git checkout because it holds no `.git` folder of its own
  (this also fits a linked worktree or a folder inside a checkout), or GitHub
  could not be queried or returned an invalid repository or user response. For
  the folder cause, one more line on standard error says in plain words that
  the folder in `canonical_root` is not the main folder of a Git checkout
  because it holds no `.git` folder of its own, and no line about `gh` is
  shown; give the main folder of the checkout. Otherwise check the AI account's
  `gh` sign-in in `<home>/.config/gh-ai` (see "Set up your GitHub logins and AI
  sign-in" above), `tools.gh_path`, and repository access.
- `PROJECT_GITHUB_IDENTITY_MISMATCH` — the authenticated AI GitHub user in
  `<home>/.config/gh-ai` does not match `github_identity` in the config file.
  Sign in as the matching AI account (see "Set up your GitHub logins and AI
  sign-in" above) or update `github_identity`.
- `PROJECT_IDENTITY_COLLISION` — the repository (`repository_id` or `slug`) or a root directory (including by device/inode alias) is already registered to another project. Do not register the same repository or roots twice.
- `TRUST_CHANGED_DURING_RUN` — an input, the registry, or an observed value changed between `--plan` and `--apply`. Re-run `--plan` and `--apply` with the new `plan_digest`.

The four startup names in Step 4 still apply if the launcher cannot start the core.

## Step 7: Grant consent interactively

```sh
llmtool consent grant <key> --operation <operation> [--operation <operation> ...]
llmtool consent show <key>
llmtool consent revoke <key>
```

**Three actions (`consent_cli.py` `add_consent_parser`, `run_consent`):**

- **`grant`:** prompts to record external-write consent for `<key>` covering one or more `--operation` values.
- **`show`:** prints the recorded consent for `<key>` (`project`, `repository`, `operations`, and `state`: `in force` or `lapsed (the project trust file changed)`), or `No external-write consent is recorded for this project.`.
- **`revoke`:** displays the recorded consent on the terminal and prompts to remove it.

**Terminal required:** all three actions are interactive only. Both standard input and standard error must be terminals, and `/dev/tty` must be writable for the prompt; otherwise they write nothing to stdout and refuse with `INTERACTIVE_TERMINAL_REQUIRED` (`consent_cli.py`).

**What you are asked to type (`consent_prompt.py` `prompt_external_write_consent`):** for `grant` and `revoke`, `llmtool` prints the project key, repository slug, and requested operations to `/dev/tty` and asks you to type `yes <key>` exactly (with no extra characters). Any other answer, end of input, or interrupt declines without saving or revoking (`CONFIRMATION_DECLINED`, or exit `130` with `llmtool: interrupted`).

**Operations and project `permissions`:** `--operation` accepts `branch_push`, `pull_request_write`, `issue_write`, and `merge` (`external_write_authorization.py` `ALLOWED_OPERATIONS`). `permissions` in the project's trust settings (Step 6) sets the project-level boolean flags (which also include `worktree_write`), whereas `consent` records the human's per-project, per-operation confirmation bound to the current trust digest (`trust_sha256`). Registration or a `permissions` flag alone never authorizes an external write, and `consent grant` does not check the project's `permissions` flags before it asks (`consent_cli.py` `_grant`). Which later steps check the recorded consent is not described in this guide.

Before granting `merge` consent—or if you want a person to look before each merge—read [What local and remote checks run with](#what-local-and-remote-checks-run-with) in Step 6: leaving `merge` out of `llmtool consent grant` (or setting `"merge": false` in Step 6) stops automatic merge so you merge on GitHub yourself and `llmtool task advance` records `PROJECT_MERGE_FOUND`.

**Settings changes make consent lapse:** every consent record is bound to the project's registered `trust_sha256`. When the project's settings change (for example via `project update`), that digest changes, so the consent lapses (`state: lapsed (the project trust file changed)` in `consent show`, `refuse_trust_mismatch` in `external_write_authorization.py`) and must be granted again with `consent grant`.

After registering a project and granting consent, see [Your first project Task](./a13-first-project-task.md) to take one Task from an Issue to a merge.

## Changing a registered project's settings

```sh
llmtool project update <key> --plan --config <file>
llmtool project update <key> --apply --config <file> --plan-digest <digest>
```

Neither form prompts or needs a terminal (`project_cli.py` `run_project_update`). Running `project update` without `--plan` or `--apply` writes nothing and refuses with `PROJECT_INPUT_REQUIRED`.

**What can change:** an update can change only four fields of a registered project's settings (`project_settings_update.py` `UPDATE_FIELDS`):

- `checks` — the list of configured validation checks (or `[]` for `NOT_TESTED`).
- `data_class` — the declared kind of data (`"PUBLIC"`, `"INTERNAL"`, `"RESTRICTED"`, or `"LOCAL_ONLY"`).
- `allowed_providers` — a non-empty list of unique allowed provider names (`"claude"`, `"codex"`, `"opencode"`, `"agy"`, or `"gw-agent"`).
- `security_files` — an optional list of files and folders of the project whose change needs a security review before the merge (`project_trust_schema.py` `SECURITY_FILES`; version `0.1.1` and older do not know this setting).

Every other field of the registered trust file stays as it was registered. A config file that names any other field is refused with `PLAN_CONFIG_INVALID`; a config file whose values do not change any of the four fields compared to the registered settings is refused with `PROJECT_SETTINGS_UNCHANGED`.

**Setting, changing, and turning off `security_files`:**

- **Given only with `project update`:** `llmtool project register` does not take `security_files` (`project_register_plan.py` `CONFIG_FIELDS`). Set it with `llmtool project update` after registration; if a project is registered again (for example under a new key), `security_files` must be set again with `llmtool project update`. Like every update, setting, changing, or turning off `security_files` makes existing external-write consent lapse, so consent must be granted again with `llmtool consent grant`.
- **Set or change:** put `"security_files"` with the list of paths in the update config file (for example `{"security_files": ["src/sign_in.py", ".github/workflows/"]}`).
- **Turn off:** set `"security_files"` to an empty list (`{"security_files": []}`).
- **Form of each entry (`project_trust_schema.py` `_validate_security_files`):** each entry must be a unique path from the top of the repository (relative to the repository root), written with forward slashes `/`. A folder ends with a single slash (`/`), such as `.github/workflows/`. Matching uses exact spelling (exact file path, or prefix for a folder ending with `/`), with no pattern or wildcard. An entry that is not a string, is empty, starts with `/`, has a `.` or `..` part, has an empty part (such as `//`), has a backslash `\`, or repeats another entry is refused with `TRUST_SCHEMA_INVALID` before anything is written.
- **No existence check:** `llmtool` does not check whether a named path exists in the repository, so a mistyped entry protects nothing.
- **Rule files stay protected:** `AGENTS.md`, `CLAUDE.md`, files under `.claude/skills/`, and any pull request where a security review was already started still need a security review whatever `security_files` holds (`review_result.py` `security_required`).

**Config file and synthetic example:** put one or more of the four fields in a strict JSON regular file owned by you, outside the project's repository and workspace (`project_settings_update.py` `build_settings_update_plan`):

```json
{
  "checks": [
    {
      "name": "example-check",
      "mode": "local",
      "command": ["echo", "ok"]
    }
  ],
  "data_class": "INTERNAL",
  "allowed_providers": ["claude", "codex"],
  "security_files": ["src/sign_in.py", "deploy/"]
}
```

**Two-step flow:**

1. **Plan (read-only):** `--plan --config <file>` reads the registered settings, checks the proposed document against `validate_project_trust`, and writes nothing and takes no lock. It prints each changed field's `before` and `after` values, the files to be written, a notice that existing external-write consent lapses, and `plan_digest=<digest>`.
2. **Apply:** `--apply --config <file> --plan-digest <digest>` acquires the exclusive registry lock, rebuilds the plan from the current inputs, and refuses if anything changed (`TRUST_CHANGED_DURING_RUN`) or if `--plan-digest` does not match `plan_digest` (`PROJECT_INPUT_REQUIRED`). It then writes:
   - `projects/<key>/trust.previous.json` — one earlier version of the settings kept beside the present one;
   - `projects/<key>/trust.json` — the new settings;
   - `registry.json` — updated with the new `trust_sha256` (the commit point).

   On success it prints `project <key> updated` (or `project <key> updated; durability could not be confirmed` if directory sync could not be confirmed).

**Consent lapses:** any existing consent for external writes of this project is bound to the old trust digest, lapses with the update, and must be given again (`project_settings_update.py`).

**Hand-edited settings files are refused:** `project update` requires `projects/<key>/trust.json` (or, during recovery of an incomplete update, `projects/<key>/trust.previous.json`) to match the digest recorded in `registry.json`. If neither file has the registered digest, the update is refused with `PROJECT_TRUST_DIGEST_MISMATCH`; a settings file edited by hand is never adopted.

**If the command answers `PROJECT_SETTINGS_UPDATE_INCOMPLETE`:** an update interrupted between replacing `trust.json` and updating `registry.json` leaves `trust.json` without the registered digest, so every command refuses the project until the update is finished. `project update` prints `PROJECT_SETTINGS_UPDATE_INCOMPLETE` and `llmtool: plan and confirm the same update again; every command refuses this project until then` (`project_cli.py` `run_project_update`). To recover:

1. Run `--plan --config <file>` and `--apply --config <file> --plan-digest <digest>` for the same update again.
2. Because `trust.previous.json` still holds the registered digest, the new plan starts from that kept registered copy and says so in its text (`base=projects/<key>/trust.previous.json (an earlier update was not completed; the present trust.json is replaced)`).
3. `trust.previous.json` is not overwritten during recovery, and `trust.json` is replaced—so any edit made by hand to `trust.json` in the meantime is overwritten.

## Taking a project off the list

```sh
llmtool project unregister <key> --plan
llmtool project unregister <key> --apply --plan-digest <digest>
```

Neither form prompts or needs a terminal, and neither takes `--config` (`project_cli.py` `run_project_unregister`). Running `project unregister` without `--plan` or `--apply` (and without `--plan-digest`) writes nothing and refuses with `PROJECT_INPUT_REQUIRED`; any other option combination exits with usage error `2`.

**Two-step flow (`project_unregister.py`):**

1. **Plan (read-only):** `--plan` takes no lock and writes nothing. It checks the key, reads `registry.json` and the project's Task records, and prints the plan (`project_id=<key>`, `registry=remove this project's entry`, `projects_left=<count>`, `ended_tasks=<count>`, `write=registry.json`, what stays on disk, and `plan_digest=<digest>`). Note the `plan_digest` value—the `--apply` command needs it.
2. **Apply:** `--apply --plan-digest <digest>` acquires the exclusive registry lock, builds the plan again from the current registry and Task records, confirms that `--plan-digest` matches `plan_digest`, and replaces `registry.json` with the project's entry removed.

**What goes and what stays:** only the project's entry in `registry.json` goes. Every other project entry and the migration marker stay as they are, and a registry with no projects left is kept as a valid `registry.json` file. Nothing is deleted: the project's folder (`projects/<key>/`) with its settings, the Task records, the worktrees, and the repository all stay on disk. Because the settings file is not read, a project whose settings are missing or were edited by hand can still be taken off the list. The same `<key>` cannot be registered again while `projects/<key>/` is still there, so a new registration takes another key.

**Answers after success (exit `0`):**

- `project <key> unregistered` — the entry was removed from `registry.json` and directory sync was confirmed.
- `project <key> unregistered; durability could not be confirmed` — the entry was removed from `registry.json`, but directory sync could not be confirmed (nothing is replayed or rolled back).

**Refusals (`project_unregister.py`, `project_cli.py`):** nothing is written when `project unregister` refuses (exit `1`).

- `PROJECT_NOT_REGISTERED` — `<key>` is not on the list (`registry.json` is missing or does not name it). Run `llmtool project list` to check the registered keys; if the key is already absent, nothing more is needed.
- `PROJECT_TASKS_UNFINISHED` — the project still has unfinished Tasks (or Task records that could not be read or judged as ended, which count as unfinished); the answer includes `unfinished_tasks=<N>`. Finish or end those Tasks first, then run `--plan` again.
- `PROJECT_TASKS_UNREADABLE` — the Task records could not be listed at all, so no count can be given. Check that the Task folder exists and is readable by you, then run `--plan` again.
- `PROJECT_LEGACY_MIGRATED` — the project came from the move of the old settings (it is named by the migration marker in `registry.json`). Rollback is a separate operation not provided here; leave this project registered.
- `TRUST_CHANGED_DURING_RUN` — `registry.json` or the project's Task records changed between `--plan` and `--apply`. Run `--plan` again and pass the new `plan_digest` to `--apply`.
- `PROJECT_INPUT_REQUIRED` — `--apply` was given an invalid or non-matching `--plan-digest` (or neither `--plan` nor `--apply` was given). Run `--plan` to get the current `plan_digest` and pass it to `--apply --plan-digest <digest>`.
- `PROJECT_KEY_INVALID` — `<key>` is not a valid project key. Use a valid key from `llmtool project list`.
- `PROJECT_REGISTRY_LOCKED` or `PROJECT_WRITE_FAILED` — the registry lock could not be acquired in time or `registry.json` could not be replaced before the commit point. Wait for any other `llmtool` command to finish, check permissions on `<home>/.config/llmtool`, and retry.

## Backing up and restoring your settings

The `llmtool lifecycle` command (`lifecycle_cli.py` `add_lifecycle_parser` and `run_lifecycle`) provides four actions for inspecting, backing up, verifying, and restoring per-user configuration files:

```sh
llmtool lifecycle inventory
llmtool lifecycle backup
llmtool lifecycle check <backup_dir>
llmtool lifecycle restore <backup_dir>
```

- **`llmtool lifecycle inventory`:** read-only. Prints one line for each per-user file with its name, path, state, and integer `schema_version` when versioned, followed by one line stating whether the two configuration directory resolvers agree (`config_dir_agreement: AGREE`, or `DIFFER` with both resolved directories). If `XDG_CONFIG_HOME` is empty or relative, `lifecycle_inventory.inventory_per_user_files` refuses before printing any inventory or agreement line, prints `llmtool: xdg-config-home-not-absolute` to standard error, and exits `1` (matching [section 11 of the refusal codes guide](./a13-project-refusals.md#11-backup-check-and-restore)).
- **`llmtool lifecycle backup`:** calls `lifecycle_backup.py` `create_backup_set` to create a complete, verified backup set of present per-user files in a new uniquely named folder under `lifecycle-backups` in the per-user configuration directory, and prints that backup folder's path.
- **`llmtool lifecycle check <backup_dir>`:** read-only. Calls `lifecycle_backup.py` `check_backup_set` on `<backup_dir>`, prints `OK` (exit `0`) or a fixed failure code (`BACKUP_DIR_INVALID`, `MANIFEST_MISSING`, `MANIFEST_INVALID`, `FILE_MISSING`, `FILE_INVALID`, `FILE_SIZE_MISMATCH`, `FILE_DIGEST_MISMATCH`, or `EXTRA_FILE`, exit `1`).
- **`llmtool lifecycle restore <backup_dir>`:** calls `lifecycle_restore.py` `restore_backup_set` with an explicit backup folder under `lifecycle-backups`. It first backs up the current per-user files (creating a new pre-restore backup set), then puts the backed-up files back atomically, and prints the new pre-restore backup folder's path.

Nothing is deleted by these actions: earlier backup sets and per-user files outside the manifest are never removed. No file content is printed (only the integer `schema_version` in `inventory`). In an installed tree that is not verified, `backup` and `restore` are gated by `installed_write_gate.py` `require_fresh_install` and refuse before writing with an `LLMTOOL_ARTIFACT_*` code and a non-zero exit status; `inventory` and `check` remain available.

**Which files are in a backup:** a backup holds the per-user settings files that `lifecycle_inventory.py` `PER_USER_FILES` lists: `config.yaml`, `worker-dispatch.json`, `developer-routes.json`, `single-ai-mode.json`, `places.json`, `deployment.json`, `registry.json`, `owner-anchors.json`, `reviewers.json`, `formal-review.json`, `validated-read-cache.json`, `gateway-profiles.json`, and `remote-checks.json`. An older backup that does not contain the last five (`reviewers.json`, `formal-review.json`, `validated-read-cache.json`, `gateway-profiles.json`, `remote-checks.json`) still passes `lifecycle_backup.py` `check_backup_set` (`OK`), and `lifecycle_restore.py` `restore_backup_set_with_report` still restores the listed files and leaves those five unlisted files as they are.

**What a backup does not hold:** a backup does not hold the settings of each registered project in the `projects` folder, the Task records, or the other files of the state folder. Those files stay in their place and are not changed by a backup or a restore.

**The list of projects on restore:** when the user configuration directory is the home default, the present `registry.json` can be read, names at least one project, and differs from the one in the backup, `llmtool lifecycle restore` keeps the present `registry.json` unchanged, so a project registered after the backup stays registered. In that case the command prints one more line, `the list of projects was kept` (`lifecycle_restore.py` `_keeps_present_registry`; `lifecycle_cli.py` `PROJECTS_LIST_KEPT_LINE`).

## Updating and going back to an earlier version

There is no update or rollback command of `llmtool` itself. An update or a return to an earlier version uses npm and the lifecycle commands.

**To update:**

1. Make a backup with `llmtool lifecycle backup` and note the backup folder path it prints.
2. Install the wanted version with npm, using the same folder option as Step 2:

   ```sh
   npm install --global --prefix <home>/<prefix> '@davidcatcat/llmtool@<new-version>'
   ```

   npm changes only the package tree and its command link; it runs no package scripts and leaves per-user files untouched.
3. Run `llmtool doctor` and `llmtool lifecycle inventory` to check the state.

**To go back to an earlier version:**

1. Install the earlier version with npm, using the same folder option as Step 2:

   ```sh
   npm install --global --prefix <home>/<prefix> '@davidcatcat/llmtool@<earlier-version>'
   ```

   The same folder as for install is needed: without `--global` and `--prefix`
   npm works on another place and the installed package stays. npm has no
   separate rollback command; installing the earlier version is the way back.
2. Check the backup with `llmtool lifecycle check <backup_dir>`.
3. Restore it with `llmtool lifecycle restore <backup_dir>`. Restore first makes another backup of the current per-user files (a pre-restore backup set) and prints its folder path; the list-of-projects rule above still applies.

**After an interrupted install:** if the `llmtool` command is missing after an interrupted install or update, run the same install command again (`npm install --global --prefix <home>/<prefix>` with the same prefix folder as Step 2) to repair it. If the command can still be started on an incomplete tree, the commands that write user files refuse with an `LLMTOOL_ARTIFACT_*` code until the package is installed again completely, while the reading commands still answer. In both cases, check the state afterwards with `llmtool doctor` and `llmtool lifecycle inventory`. While the package is incomplete, `llmtool doctor` and `llmtool setup --plan --user-config <file>` can give `WORKER_POLICY_INVALID` for a policy file that is right, so install the package again completely first and look at the policy file only when the code is still there. npm itself documents nothing about what an interrupted install or update leaves on disk.

**Shown by run R3 and still open:** run R3 ([issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769)) showed on 2026-12-24, on macOS on Intel in a separate user account that earlier runs had used with locally packed `0.0.1` and `0.0.2`, a backup and update, an incomplete package with its refusals, going back with a restore, and uninstall with npm; settings, consents, check records and one unfinished Task were unchanged at each of the four later points. Its limits: four starts of the run script and not one uninterrupted run, not a clean account, one Mac on Intel, one remote host, one small check, and the incomplete package was made by renaming one file, not by an npm run that was really interrupted. The public version `0.1.0` was installed from the public npm registry once, with an empty home folder on a Mac, where `llmtool --version` gave `0.1.0` and the guide list opened, and no Task was run with this installation ([issue 2793, comment 8073462031](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8073462031)). A trial of an interrupted npm update of `0.1.0` on 2026-12-25 on one Mac on Intel, ending npm with a kill signal at eight different moments in separate empty home folders, had four real interruptions out of the eight tries (two early, where the old package was untouched and worked, and two during the folder exchange, where the `llmtool` command was missing and the old package lay under a hidden name beside the new folder) and four tries where npm had already finished; settings files were unchanged in all eight tries, and running the same install command again gave a complete package each time ([issue 2793, comment 8074714734](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8074714734)). Its limits: the old and new versions were the same (`0.1.0`), one npm version was used, no Task was running, there was no loss of power, and an interrupted uninstall was not tried. Still open: a run of these steps on a clean machine, a Task with an installation from the public npm registry, an interrupted npm update between two different versions, and an interrupted uninstall.

## Uninstalling

Before uninstalling, run `llmtool uninstall-report`
(`uninstall_report.py` `run_uninstall_report`). It is read-only
and changes nothing. It prints the `llmtool` version, the install state (a
source checkout, a verified installed artifact, or an `LLMTOOL_ARTIFACT_*`
code), each per-user data directory as present or absent with any refusal
code, where the install metadata is or was looked for, and a closing line
saying that `npm uninstall` removes only the package tree and its command link
and that every listed item is kept. On failure it prints
`LLMTOOL_UNINSTALL_REPORT_FAILED` and exits 1. Keep the report's output if you
want a record of what stays, and do not share it where home paths are private.

```sh
npm uninstall --global --prefix <home>/<prefix> '@davidcatcat/llmtool'
```

Use the same folder as for the install in Step 2: without `--global` and
`--prefix`, npm works on another place and the
installed package stays. `npm uninstall` removes only the npm package tree and
its command link. It runs no package script. It keeps every per-user
configuration and state file, including `<home>/.config/llmtool` and its
contents.

## First run when no checks are configured (NOT_TESTED)

This is an outcome, not a separate numbered command step. A project may be
configured with an empty `checks` list (`"checks": []`).

**What `llmtool task advance` does:** when a project has no configured checks,
`llmtool task advance` publishes the pull request without running a check, and
no check record is written. Where the machine requires a formal review, the
review is asked for first, and the refusal follows its `PASS`.

**Why it does not merge:** automatic merge is refused with
`NOT_TESTED_AUTO_MERGE_FORBIDDEN`, and the answer says that the project has no
checks and that you can merge the pull request on GitHub. No check does not
mean that the change passed.

**Two ways forward:**

1. **Merge on GitHub yourself:** you can merge the pull request by hand on
   GitHub. Running `llmtool task advance` again notices the merge
   (`task_advance.py` `_record_found_project_merge`), returns `step`
   `PROJECT_MERGE_FOUND` and `next` `PROJECT_MERGE_DONE`, and finishes the Task.
2. **Let `llmtool` merge instead:** add at least one check to the project with
   `llmtool project update` (see
   [Changing a registered project's settings](#changing-a-registered-projects-settings)),
   and grant external-write consent again with `llmtool consent grant` (see
   [Step 7: Grant consent interactively](#step-7-grant-consent-interactively)),
   because updating the project's settings makes earlier consent lapse.

This is a gate, not a bug: empty checks do not mean the revision passed.

## See your Tasks on the board

The board is a small page in your browser that shows your own Tasks and where
each one stands. It only shows: it changes no Task, no setting and no file.

**Start it** in a terminal:

```sh
llmtool board
```

**What you see:** two lines. The first gives the address of the board, which
begins with `http://127.0.0.1:`, and the second says that Ctrl+C ends it. The
board takes a free port by itself. To choose the port, add `--port <number>`
with a whole number from 0 to 65535; 0 means a free port.

**Open it:** copy the whole address into a browser on the same machine.
`llmtool` does not open the browser for you. The long part of the address is an
access value: whoever has it and can reach this machine's own ports can read the
board, so do not give the address to others. Each start gives a new address, and
an old one no longer works. In version 1 the board cannot be opened from a phone
or from another machine.

**Keep the terminal open** while you use the board. The page asks for the newest
state every few seconds. **End it** with Ctrl+C in that terminal; the page then
says that it can no longer read the board.

**What the columns show:**

| Column | Where its Tasks stand |
|---|---|
| Queued | they wait for a Developer |
| Developing | a Developer is working |
| Testing | the result is being published or tested |
| Review | a review is due or running, or its result is being recorded |
| Repair | a repair is due or running |
| Merge | they are being completed or are ready to be merged |
| Attention | they need someone to look; the card shows the step code that says why |
| Done | they are finished |

Select a card to see its details, with a short note on the step. A dash (`-`)
stands for a value that is not recorded. The board shows the Tasks of all
registered projects that changed in the last seven days, at most 200 of them,
the newest first; a Task that is not there may only be older. Without such a
Task the page says `There is no Task yet.`

**Refusals:** the command prints a code, ends with exit code 2 and shows no
board.

- `BOARD_PORT_UNAVAILABLE` — the port cannot be used, mostly because another
  program, or another board, uses it. Start the board without `--port`, or
  choose another number; numbers below 1024 are often reserved.
- `BOARD_PAGE_UNREADABLE` — a file of the page is missing or cannot be read in
  a source checkout. Restore the folder `tools/llmtool/llmtool/board_web` from
  Git and start the board again. An installed package gives an `LLMTOOL_*` code
  instead; then install the complete package again (Step 2).

## If an upgrade was interrupted

If the `llmtool` command is missing after an interrupted install or update
(for example, when npm was ended while exchanging folders), run the same
install command again (`npm install --global --prefix <home>/<prefix>` with the
same prefix folder as Step 2) to repair it, then check the state with
`llmtool doctor` and `llmtool lifecycle inventory`. Per-user data is kept by
the reinstall.

If the install state of the installed tree is not verified — for example, an
upgrade that stopped partway through, or package files that changed — the
commands that write refuse before writing. They print an `LLMTOOL_ARTIFACT_*`
code (the install-state code reported by `uninstall_report.py`
`run_uninstall_report`) and exit non-zero.

Refused before writing:

- `trust init`
- `project register`
- `project update`
- `user-config --apply`
- `setup` without `--plan` — both the `--apply` form and the guided form
- `consent grant`
- `consent revoke`
- `configure`
- `config init`

`llmtool task` commands that need a fresh source refuse the same way, printing
the same `LLMTOOL_ARTIFACT_*` code before writing. No
environment variable or flag overrides this refusal.

Read-only commands still run, so you can look at the state before acting:
`doctor`, `roles`, `uninstall-report`, `setup --plan`, `user-config --plan`,
`trust show`, `consent show`, `project list`, and `config path`, and `--help`
works too. `llmtool guide` and `board` are refused then with the
`LLMTOOL_ARTIFACT_*` code as well (`board` takes its page from the verified
package and shows no board).

The way forward is to reinstall the complete package (Step 2) and then run the
command again; `tools/llmtool/npm/README.md` also has the repair steps.
Per-user data is kept by the reinstall.

While the package is incomplete, `llmtool doctor` and
`llmtool setup --plan --user-config <file>` can give `WORKER_POLICY_INVALID`
for a policy file that is right, so install the package again completely first
and look at the policy file only when the code is still there.

## The four fixed refusal names

These are the four fixed refusal names printed by
`tools/llmtool/npm/bin/llmtool.js` (`REFUSALS`):

| Name | Meaning | Where it can appear |
|---|---|---|
| `LLMTOOL_PYTHON_INVALID` | `Set LLMTOOL_PYTHON to the absolute path of Python 3.9 or newer, or unset it.` | Steps 1, 3, 4 |
| `LLMTOOL_PYTHON_NOT_FOUND` | `Install Python 3.9 or newer.` | Steps 1, 3, 4 |
| `LLMTOOL_CORE_MISSING` | `Reinstall the llmtool package.` | Steps 4, 5 |
| `LLMTOOL_LAUNCH_FAILED` | `The llmtool core could not be started.` | Steps 4, 5 |

## What no run has shown yet

- Installation from the public npm registry: the public version `0.1.0` was
  installed from the registry once, with an empty home folder on a Mac, where
  `llmtool --version` gave `0.1.0` and the guide list opened; no Task was run
  with this installation
  ([issue 2793, comment 8073462031](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8073462031)).
- Clean-machine verification on macOS on ARM and Linux `x86_64`: not yet
  verified (macOS on Intel has recorded runs R1,
  [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985),
  R2, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649),
  and R3, [issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769)).
- Native Windows support, bundled Python, and an installer: not supported in
  version 1.
