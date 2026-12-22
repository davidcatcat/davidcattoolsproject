# A13 version 1 install and first-run guide

**Status: DRAFT. Not published. Nothing in this note is released.**

This is a first draft only. It describes the version 1 pieces that are on main
(the npm package files under `tools/llmtool/npm`, setup with its plan, apply,
and guided form, and the fresh source check that admits a verified installed
tree) together with the proposed behaviour from the design notes below. No npm
package has been published and no install has been run on a clean machine; the
read design notes do not establish that every command in this guide exists
yet. The npm package name is shown only as `<PACKAGE_NAME>`; the real name is
an Owner release decision. `llmtool` below is the CLI command name used by the
proposed design, not the npm package name.

Sources read for this draft:

| Source | Used for |
|---|---|
| [A13 npm launcher design](../design/a13-npm-launcher-design.md) | Python discovery, launcher responsibilities, install record, pack layout, non-claims |
| [A13.1 registration and trust design](../design/a13-1-registration-trust-design.md) | Project registration, confirmation, trust and policy, refusal names in that design |
| [A13.0 test execution modes](../design/a13-test-execution-modes.md) | `NOT_TESTED`, validation checks, merge gates |
| [llmtool ROADMAP](../../tools/llmtool/ROADMAP.md) | A13.4 doctor diagnostics, platform target, publication boundary |

The design notes are proposed. Statements below cite the design section that
supports them; where the read set does not settle a value, this guide says
UNKNOWN instead of guessing.

## What version 1 does not include

- **No native Windows support.** Native Windows remains deferred
  (ROADMAP, A13.4 milestone row; npm launcher design §3 lists a Windows
  `py -3` question as open, not as shipped support).
- **No bundled Python runtime.** There is no embedded interpreter, vendored
  Python distribution, or runtime download during install or first run
  (npm launcher design §1, §3, §7).
- **No installer.** npm's own package install is the only install step. There
  is no separate setup program, runtime provisioning step, or generated Python
  environment; the launcher does not create state, policy, route files, or
  shell configuration (npm launcher design §1, §2, §3, §7).
- **No public publication implied.** Publishing, dist-tags, package-name
  availability, provenance, and release approval need separate Owner
  authorization and verification (npm launcher design §7; ROADMAP, A13.4
  milestone row).
- **No external-write authority from registration.** Registration, a trust
  file, or a policy value never authorizes a real write to an external
  repository or to GitHub; that needs separate Owner authorization
  (A13.1 design §1).

## Before you start

Planned design targets are macOS (Intel and ARM) and Linux x86_64 and ARM64;
Windows is deferred (ROADMAP, A13.4 milestone row). This guide makes no
support claim for an untested platform, and macOS filesystem and ACL
behaviour is unverified (A13.1 design O12).

You need:

- Python 3.9 or newer, available to the launcher (npm launcher design §3).
- npm, because npm install is the only install step (npm launcher design §1,
  §3, §5).
- A GitHub identity and repository you are authorized to register
  (A13.1 design §3.2, §4.2).

## Step 1: Confirm Python 3.9 or newer

```sh
python3 --version
```

**What you see:** a version line such as `Python 3.9.x` or newer. The launcher
qualifies a candidate only when a probe reports major version 3 and minor
version at least 9; the first qualifying candidate is used (npm launcher design
§3).

**Refusals:** these names come from the launcher, not from `python3 --version`
itself.

- `LLMTOOL_PYTHON_NOT_FOUND` — install Python 3.9 or newer and make `python3`
  available on `PATH`. The launcher refuses when no candidate qualifies and
  does not install or upgrade Python (npm launcher design §3).
- `LLMTOOL_PYTHON_INVALID` — `LLMTOOL_PYTHON` is set but is not an absolute
  path to a usable Python 3.9 or newer; fix it or unset it. The design calls
  for an explicit user override without naming the variable; this draft uses
  the name `LLMTOOL_PYTHON` from the Task's fixed refusal set, and the exact
  candidate order is open there (npm launcher design §3).

## Step 2: Install the npm package

```sh
npm install '<PACKAGE_NAME>'
```

**Before you run this:** this is a template, not a command to run unchanged.
Replace `<PACKAGE_NAME>` with the published package name; that name is UNKNOWN
until an Owner release decision, so the command cannot be used literally as
written now (npm launcher design §7; ROADMAP, A13.4 milestone row). The install
scope is also UNKNOWN: the design proposes npm's own package install as the only
install step and a launcher entry point under the package `bin`, but it does not
say whether that install is global or project-local (npm launcher design §2, §5,
§7). Because of that, the command that starts the CLI after install is UNKNOWN
too. This guide therefore writes the CLI invocation as the unresolved template
`<LLMTOOL_CLI>` in later steps; a bare `llmtool` command is not established by
the read design set (npm launcher design §2, §5).

**What you see:** npm's own install output; the design does not define its exact
text (UNKNOWN). The npm install is expected to write one per-user record that
identifies the installed artifact; the exact filename is UNKNOWN, and installed
mode is not selected by a missing `.git` directory or a path guess (npm
launcher design §4).

**Refusals** (from the proposed install record, npm launcher design §4):

- `ARTIFACT_RECORD_MISSING` — the per-user install record is missing.
- `ARTIFACT_RECORD_UNREADABLE` — the record cannot be read.
- `ARTIFACT_IDENTITY_MISMATCH` — the recorded identity does not match the
  running artifact.

A missing record, unreadable record, or mismatch fails closed and is never
treated as fresh, approved, or equivalent to a source checkout (npm launcher
design §4). How the observed identity is supplied for a running package is
UNKNOWN (npm launcher design §4).

## Step 3: Set `LLMTOOL_PYTHON` when needed

Use an absolute path to a Python 3.9 or newer interpreter:

```sh
export LLMTOOL_PYTHON=/absolute/path/to/python3
```

**What you see:** setting the variable produces no launcher output. The design
describes candidates from an explicit user override and the usual `PATH` names,
but leaves the exact candidate order and whether the override outranks every
`PATH` entry open (npm launcher design §3). The launcher prints no interpreter
path or environment dump, only a fixed refusal name (npm launcher design §2).

**Refusals:**

- `LLMTOOL_PYTHON_INVALID` — `LLMTOOL_PYTHON` is not an absolute path to a
  usable Python 3.9 or newer; fix or unset it.
- `LLMTOOL_PYTHON_NOT_FOUND` — install Python 3.9 or newer and make `python3`
  available on `PATH`.

## Step 4: Run `llmtool doctor`

**Command (unresolved template):**

```sh
<LLMTOOL_CLI> doctor
```

`<LLMTOOL_CLI>` stands for the CLI invocation left UNKNOWN in Step 2; the
design does not establish that a bare `llmtool` command is available on `PATH`
after install (npm launcher design §2, §5). Treat this step as a template until
the install scope and invocation are decided.

**What you see:** the command changes nothing. Without options it prints one
short text report: whether metadata is stored and its limits, the provider type
with its readiness, the line `overall` with the value `ready` or `not-ready`,
and the state of the diagnostics store; when a Developer route is set to run
on another host, one more line tells how that host answered. With the option
`--json` it prints one JSON report with `overall`, `degraded`, a list of
components, and a `summary`; each component has a name, a fixed code, a
status, whether it is required or optional, and a remedy where there is one.
The status is one of `PASS`, `FAIL`, `NOT_RUN`, and `SKIPPED`. The exit status
is `1`, among other cases, when the stored metadata is damaged or the store
cannot be read; with the option `--strict` it is also `1` when the readiness
is not ready. A ready report proves neither a sign-in nor that a model
answers. No package is published yet.

**Refusals:**

- `LLMTOOL_PYTHON_INVALID` — `LLMTOOL_PYTHON` is not an absolute path to a
  usable Python 3.9 or newer; fix or unset it.
- `LLMTOOL_PYTHON_NOT_FOUND` — install Python 3.9 or newer and make `python3`
  available on `PATH`.
- `LLMTOOL_CORE_MISSING` — the installed package is incomplete; reinstall.
  The launcher refuses when the packed Python core is missing rather than
  falling back to a different package copy (npm launcher design §2).
- `LLMTOOL_PYTHON_DEPENDENCY_MISSING` — the bundled dependency could not be
  loaded; reinstall. The design requires a missing required dependency to fail
  closed with a fixed refusal name and forbids working around it by bundling a
  different interpreter or environment (npm launcher design §5); the exact
  name and the dependency-provisioning mechanism are UNKNOWN in the read
  design set.

## Step 5: Run `llmtool setup`, or use the separate steps

**Commands (unresolved template):**

```sh
<LLMTOOL_CLI> setup --plan [--user-config <file>] [--project <key> --project-config <file>] [--json]
<LLMTOOL_CLI> setup --apply --plan-digest <digest> [--user-config <file>] [--project <key> --project-config <file>] [--json]
```

As in Step 4, `<LLMTOOL_CLI>` is the invocation left UNKNOWN in Step 2. Both
forms shown above are non-interactive (`setup_cli.py` `run_setup` and
`add_setup_parser`). If `setup` is unavailable, use the separate steps in this
guide instead (Step 6 onward).

**Guided form (neither `--plan` nor `--apply`):** `setup_guided.py`
`run_guided_setup` needs a terminal; when standard input or standard output is
not a terminal it writes nothing and refuses with `SETUP_GUIDED_TTY_REQUIRED`,
naming the `--plan` and `--apply` forms. At a terminal it asks, showing each
default, for the repository (`owner/name`, default `example/project`), one AI or
several (`one`/`several`, default `several`), and where exact-head tests run
(`hosted`/`remote`/`local`, default `hosted`); `remote` adds the SSH host for
exact-head tests (default `build.example`), and `local` adds confirmation that
running exact-head tests on this local machine carries risk (`yes`/`no`, default
`no`) (`setup_guided.py` `build_input_document`, `_ask_validated`, and
`_ask_tests_location`). Each answer is judged by the real plan code; on a plan
refusal it shows the refusal code and asks again, up to three attempts. It then
prints the plan in the `--plan` text form and asks `Apply this plan? Type yes to
apply` (default `no`); it applies through the same confirmed apply path as
`--apply` only on an explicit `yes`, and writes nothing on any other answer. It
asks for no sign-in, credential, or token.

**`--plan` (read-only):** builds the setup plan for the current home through
`setup_plan.py` `build_setup_plan` and writes nothing (no files, directories,
locks, or processes). It prints the ordered steps (`user_config`,
`project_register`), each with state `not_requested`, `planned` (with its step
digest), or `refused` (with its refusal code), followed by `doctor` readiness
(`overall`, `degraded`, `required_failures`), `appliable` (`yes` or `no`), and
the combined `plan_digest` (SHA-256 over the compact, key-sorted JSON of the
ordered step names and their digests or refusal codes, computed by
`setup_plan.py` `_combined_digest`). Passing `--json` prints version-1 JSON
instead of text. Exit status is `0` when `appliable` is true and `1` otherwise.

**`--apply --plan-digest <digest>`:** rebuilds the same plan via
`setup_plan.py` `build_setup_plan`. If the rebuilt plan is not appliable, it
refuses with `SETUP_CLI_PLAN_NOT_APPLIABLE` and writes nothing; if `--plan-digest`
differs from the rebuilt `plan_digest`, it refuses with
`SETUP_CLI_PLAN_DIGEST_MISMATCH` and writes nothing (`setup_cli.py`
`run_setup`). Otherwise, `setup_cli.py` `_apply_plan` applies each requested
step in order (`user_config` then `project_register`) using the rebuilt step
plan and digest, and stops at the first refusal (marking any remaining
requested steps `not_attempted`).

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
  reference patterns used to validate and build `worker-dispatch.json`.
- `policy` (required object) — `evidence_ref` (string) and `decided_at` (ISO
  date string). When `worker-dispatch.json` is absent, `user_config_plan.py`
  `_plan_policy` calls `policy_template.py` `build_all_paused_policy` to create
  a per-user policy with every Worker (`WORKERS | DEBUG_WORKERS`, including
  `gw-agent`) set to `PAUSED`. A new user starts with every Worker paused and
  enables one only by their own explicit policy change; an existing
  `worker-dispatch.json` is kept unchanged.
- `developer_routes` (required object) — plans `developer-routes.json`
  (`user_config_plan.py` `_plan_routes`, creating the minimal `agy` route when
  absent or updating declared fields when present without adding routes):
  - `agy` (required object): `default_model` (string), `default_effort`
    (string), and optional `limits` (object with optional integer keys
    `default_timeout`, `max_timeout`, `max_diff_bytes`, `max_task_paths`,
    `max_prompt_bytes`).
  - `gw-agent` (optional object): `profile` (object with `auth_env` [nullable
    string], `adapter` [string], `base_url` [string], `context_cap_tokens`
    [integer], `max_output_tokens` [integer], `allowed_data_classes` [string
    list], `model` [string], and optional `data_class_map` [object with
    `SYNTHETIC` and `PUBLIC_REPO` strings]). Planned only when
    `developer-routes.json` already has a `gw-agent` route; otherwise refuses
    with `USER_CONFIG_PLAN_ROUTE_ABSENT`.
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
  `user_config_places_plan.py` `plan_extra_files`.

**Example user-config input document (synthetic values only):**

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
      "default_model": "example-model",
      "default_effort": "medium"
    }
  },
  "single_ai_mode": false
}
```

**Refusals:**

- `LLMTOOL_CORE_MISSING` — the installed package is incomplete; reinstall.
- `LLMTOOL_PYTHON_DEPENDENCY_MISSING` — the bundled dependency could not be
  loaded; reinstall.
- `SETUP_CLI_INPUT_INVALID` — `--user-config` is missing, unreadable, or not a
  regular file (`setup_cli.py` `_read_user_config_file`).
- `SETUP_CLI_PLAN_NOT_APPLIABLE` — `--apply` was requested when a step refused
  or `doctor` readiness reported required failures (`setup_cli.py` `run_setup`).
- `SETUP_CLI_PLAN_DIGEST_MISMATCH` — `--plan-digest` does not match the rebuilt
  plan (`setup_cli.py` `run_setup`).
- Step-level plan or apply refusals (such as `USER_CONFIG_PLAN_INPUT_INVALID`,
  `USER_CONFIG_PLAN_ROUTE_ABSENT`, `USER_CONFIG_PLAN_SINGLE_AI_MODE_DIR_MISMATCH`,
  `USER_CONFIG_PLAN_PLACES_DEPLOYMENT_DIR_MISMATCH`, or
  `SETUP_PLAN_READER_NOT_SCOPED`) are reported on the failing step.

## Choose models and roles after setup

Per [A13.4 providers, models, and roles](../design/a13-4-providers-models-roles.md) (Option C), `setup` does not plan provider, model, or role choices beyond `agy` (and optionally updating an existing `gw-agent` profile). After a minimal setup, `<LLMTOOL_CLI> roles` exits `1` until the remaining Developer routes (`claude` and `gw-agent`) and the `roles` registry are configured.

### Where Developer routes and the roles registry live

`developer_routes/__init__.py` `load_route_config` (called with no explicit path) resolves `developer-routes.json` through `_default_route_config_path` and `config_override.resolve_config_resource`. A valid per-user `developer-routes.json` in the user configuration directory overrides the shipped default; if none exists, the shipped default is used, and resolver failures raise `ROUTE_CONFIG_UNAVAILABLE`. The exact path-resolution rules inside `config_override.resolve_config_resource` are UNKNOWN from the read code.

`load_route_config` parses strict JSON via `_unique_config_pairs` (duplicate keys, non-finite constants, or unreadable or invalid JSON fail with `ROUTE_CONFIG_INVALID`).

**Top-level `developer-routes.json` shape (`load_route_config`):**

- Required keys: `schema_version` (integer `1`) and `routes` (mapping).
- Optional keys: `roles` (mapping) and `remote_test_timeout` (integer `1` through `3600`). No other top-level keys are accepted.

**`routes` mapping (`load_route_config`):**

`routes` must contain `agy` and may contain only `agy`, `claude`, `gw-agent`, and `opencode`. Each route entry may also carry the optional `ROUTE_LIMIT_KEYS` (`default_timeout`, `max_timeout`, `max_diff_bytes`, `max_task_paths`, `max_prompt_bytes`); `default_timeout` and `max_timeout` must appear together (`_route_timeouts_ok`), and without them a route keeps the fixed 600-second default and maximum. The exact bounds checked by `max_diff_bytes_ok`, `max_task_paths_ok`, `max_prompt_bytes_ok`, and `HARD_TIMEOUT_CAP_SECONDS` in `developer_routes.base` are UNKNOWN from the read code.

- **`agy` (required):** `executable` (`"agy"`), `default_model` (passing `_agy_model_ok`, which is `_developer_model_ok`), `default_effort` (`"minimal"`, `"low"`, `"medium"`, or `"high"`), `denied_dirs` (`[".gemini"]`), `state_dirs` (`{"policy": "private-temp-only"}`), and optional `allowed_models` (1 to 16 unique strings passing `_agy_model_ok`).
- **`claude` (optional):** `executable` (`"claude"`), `default_model` (passing `_developer_model_ok`), `default_effort` (`"low"`, `"medium"`, `"high"`, `"xhigh"`, or `"max"`), `denied_dirs` (`[".claude"]`), `state_dirs` (`{"policy": "private-temp-only"}`), optional `allowed_models` (1 to 16 unique strings passing `_developer_model_ok`), and optional `claude_run_commands.SETTING_KEY` (validated by `claude_run_commands.setting_value_ok`; exact key name and accepted values are UNKNOWN from the read code).
- **`gw-agent` (optional):** `package_path` (string starting with `/` or `~/`), `default_model` (string matching `[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}`), `allowed_models` (exact one-item list `[default_model]`), `default_effort` (`"minimal"`, `"low"`, `"medium"`, or `"high"`), `profile_name` (non-empty string), `profile` (mapping containing `auth_env` equal to `null` or `"GW_AGENT_API_KEY"`, and `model` equal to `default_model`; any additional profile keys read at runtime are UNKNOWN here), `authorization_ref` (non-empty string after stripping), `allowed_data_classes` (non-empty list of unique non-empty strings), and `budgets` (passing `_gw_agent_budgets_ok` with direct token limits or profile-based multipliers).
- **`opencode` (optional):** `executable` (`"opencode"`), `default_model` (passing `_opencode_model_ok`: 1 to 128 characters in `provider/name` form with optional `#variant`, no `://`, `..`, `\n`, or `\r`), `default_effort` (`"low"`, `"medium"`, or `"high"`), and optional `allowed_models` (1 to 16 unique strings passing `_opencode_model_ok`).

For `agy` and `claude`, `_developer_model_ok` requires a lower-case generic model id (max 128 characters, no `://` or `..`) whose `model_family` is known (`claude`, `gemini`, `codex`, `qwen`, `deepseek`, `kimi`, `glm`, `llama`, `mistral`, or `grok`, with no conflicting vendor markers). `check_route_model` admits any model passing the route's format and family check (`_gw_agent_model_ok` also accepts `"gw"`); `allowed_models` is validated for shape when present, not used as a membership list (except `gw-agent`, where `load_route_config` requires `[default_model]`).

**`roles` registry (`_role_models`, `_ROLE_MODEL_CHECKS`, `check_registry_role_model`):**

- When present, `roles` must name **exact** entries for all five canonical roles: `codex-reviewer`, `claude-reviewer`, `agy-reviewer`, `codex-debug`, and `claude-debug`.
- Each entry may carry only `default_model`, `allowed_models`, and `timeout`, and must include at least one of `default_model` or `allowed_models` (`registry_default_model` selects `default_model` when present, else the first `allowed_models` item). `timeout` must be an integer from `1` through `HARD_TIMEOUT_CAP_SECONDS`.
- Accepted model families (lower-case, no provider prefix, no foreign family markers):
  - `codex-reviewer` and `codex-debug` (`_codex_role_model_ok`): Codex/GPT family (`(?:gpt|codex)-[a-z0-9][a-z0-9.-]{0,120}`, no `claude` or `anthropic`).
  - `claude-reviewer`, `agy-reviewer`, and `claude-debug` (`_claude_role_model_ok`): Claude family (`claude-[a-z0-9][a-z0-9.-]{0,120}`, no `gpt`, `codex`, or `openai`).
- `check_registry_role_model` admits any model of the role's family (`allowed_models` is not a membership list).

### Where per-user role and account settings live

`role_config.py` `resolve_role` loads per-user YAML through `_load_user`, which calls `config.user_config_path` and `config._read_yaml`. The exact file path and filename returned by `config.user_config_path` are UNKNOWN from the read code.

`role_config.py` `validate_role_config` accepts:

- `accounts` (mapping): each entry name matches `[A-Za-z0-9][A-Za-z0-9_-]{0,63}` and must have **exact** keys `kind` (`"claude"` or `"codex"`) and `config_dir`. During `resolve_role`, `_validate_account_dir` checks `config_dir` as metadata only (an absolute path to an existing, non-symlink directory owned by the current user and not group- or world-writable); its contents are never read.
- `roles` (mapping): each entry may carry only `provider` (`"claude"` or `"codex"`), `provider_profile` (name string), `account` (must exist in `accounts`), `model` (safe text, 1–256 characters), and `effort` (safe text, 1–256 characters). When both `account` and `provider` are set, `provider` must match the account's `kind`.
- `pm_runtime` (legacy mapping, optional): `claude_config_dir` used for `pm` when no `account` is set.

`resolve_role` resolves in order: CLI overrides > environment overrides (`_env_values`, reading `LLMTOOL_ROLE_<ROLE>_` for `PROVIDER`, `PROVIDER_PROFILE`, `ACCOUNT`, `MODEL`, `EFFORT`) > user config `roles` (or legacy alias `reviewer` mapped to `claude-reviewer`) > `developer-routes.json` route or registry default. `ROUTE_ROLES` binds `agy-developer` to `agy`, `claude-developer` to `claude`, and `gw-agent-developer` to `gw-agent`; `codex-developer`, `opencode-developer`, and `pm` are in `KNOWN_ROLES` with no route or registry entry in the read code (how `opencode-developer` is expected to resolve a route default is UNKNOWN).

### No credentials in configuration files

No credential value belongs in `developer-routes.json` or the `role_config.py` user file. In `developer-routes.json`, `gw-agent` `profile.auth_env` accepts only `null` or the environment-variable name `"GW_AGENT_API_KEY"`. In `role_config.py`, `accounts.<name>.config_dir` is only a directory path whose metadata is checked by `_validate_account_dir`.

### Synthetic example accepted by the loaders

The following `developer-routes.json` example uses synthetic model ids of the required families and passes `developer_routes/__init__.py` `load_route_config`:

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

Optional per-user role and account overrides accepted by `role_config.py` `validate_role_config` (with `config_dir` pointing to an existing private directory owned by the current user):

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

**Command (unresolved template):**

```sh
<LLMTOOL_CLI> roles
```

`roles_cli.py` `run_roles` (via `role_lines`) is read-only: it writes no configuration and never prints `config_dir` paths, credentials, or other account data. It resolves every role in `KNOWN_ROLES` plus any roles named in the user config and prints one tab-separated line per role (`role`, `provider`, `account`, `model`, `effort`, `source`, `model_source`, with `-` for unset fields), or `role`, `ERROR`, `<CODE>` when a role fails. It exits `0` when every role resolves and `1` when any role fails.

## Set up your GitHub logins and AI sign-in

Before registering a project in Step 6, configure your two GitHub logins in
`owner-anchors.json` and sign in the AI account in its own `gh` configuration
folder.

**Write `owner-anchors.json` by hand:** `setup` does not write this file
(`a13-4-github-identity.md`). Create `<home>/.config/llmtool/owner-anchors.json`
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

You run this sign-in alone; `llmtool` never asks for it (`a13-4-github-identity.md`).
During project registration, `llmtool` checks the signed-in login of
`<home>/.config/gh-ai` against the `ai` login in `owner-anchors.json`
(`ai_github_exec.py` `verified_ai_env`, `project_observers.py`), so
`github_identity` in the project's config file must be that same AI account.

**Where the home folder comes from:** the login check reads `owner-anchors.json`
from the home folder that the operating system records for your account
(`owner_anchors.py`), while `<home>/.config/gh-ai` and `doctor` follow the
variable `HOME` (`ai_github_exec.py`, `doctor.py`). For almost every user both
are the same; anyone who sets `HOME` to another folder needs
`owner-anchors.json` in both.

**Check with `doctor`:** `<LLMTOOL_CLI> doctor` (or `--json`) shows the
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

**Sign out:** run `gh auth logout` with the same variable:

```sh
GH_CONFIG_DIR="$HOME/.config/gh-ai" gh auth logout
```

This removes the sign-in from `<home>/.config/gh-ai` only and takes nothing
back at GitHub. Whether a user with one GitHub account is supported is open
(`a13-4-github-identity.md`).

## Step 6: Register a project

**Commands (unresolved template):**

```sh
<LLMTOOL_CLI> project register <key> --plan --config <file>
<LLMTOOL_CLI> project register <key> --apply --config <file> --plan-digest <digest>
```

As in Step 4, `<LLMTOOL_CLI>` is the invocation left UNKNOWN in Step 2. Neither form prompts or needs a terminal (`project_cli.py` `run_project_register`). Running `project register` without `--plan` or `--apply` (and without `--config` or `--plan-digest`) writes nothing and refuses with `PROJECT_INPUT_REQUIRED`; any other option combination exits with usage error `2`. `<LLMTOOL_CLI> setup` (Step 5) can also run this registration as its `project_register` step when given `--project <key>` and `--project-config <file>` (`setup_cli.py` `run_setup`).

**What must be there before:**

- The primary checkout (`canonical_root`) with its `origin` remote URL matching `repository.allowed_origins` (`project_observers.py`, `project_mutation_preflight.py`).
- The workspace folder (`workspace_root`) as an existing, non-symlink, owner-only (not group- or world-writable) directory that does not overlap `canonical_root`, your home directory, or `<home>/.config/llmtool` (`trust.py` `_validate_roots`).
- The tasks folder (`tasks_root`) inside `workspace_root` (a strict child of `workspace_root`) as an existing, non-symlink, owner-only directory (`trust.py` `_validate_roots`).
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
- `target_branch` — branch name accepted by `git check-ref-format --branch`.
- `github_identity` — object with `login` and integer `user_id` (>= 1).
- `permissions` — object with exact boolean keys `worktree_write`, `branch_push`, `pull_request_write`, `issue_write`, and `merge`.
- `ci_trust` — either `null` or a CI trust object (`mode`, `github_actions_app_id`, `workflows`, `not_run_checks`).
- `checks` — list of validation check objects (`name`, `mode`, `command` or `github_check`, optional `required: true`), or `[]` for `NOT_TESTED`.
- `tools` — object with exact keys `git`, `gh_path`, and `lsof` (each `null` or an absolute normalized path / colon-separated directory list for `gh_path`).

Optional declaration pair (both must appear together or both be omitted):

- `data_class` (`"PUBLIC"`, `"INTERNAL"`, `"RESTRICTED"`, or `"LOCAL_ONLY"`) and `allowed_providers` (non-empty list of unique names from `"claude"`, `"codex"`, `"opencode"`, `"agy"`, `"gw-agent"`). Supplying only one is refused with `PLAN_CONFIG_INVALID`.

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
    "login": "example-user",
    "user_id": 123456
  },
  "permissions": {
    "worktree_write": false,
    "branch_push": false,
    "pull_request_write": false,
    "issue_write": false,
    "merge": false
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
- `PROJECT_IDENTITY_UNVERIFIED` — GitHub could not be queried or returned an
  invalid repository or user response. Check the AI account's `gh` sign-in in
  `<home>/.config/gh-ai` (see "Set up your GitHub logins and AI sign-in" above),
  `tools.gh_path`, and repository access.
- `PROJECT_GITHUB_IDENTITY_MISMATCH` — the authenticated AI GitHub user in
  `<home>/.config/gh-ai` does not match `github_identity` in the config file.
  Sign in as the matching AI account (see "Set up your GitHub logins and AI
  sign-in" above) or update `github_identity`.
- `PROJECT_IDENTITY_COLLISION` — the repository (`repository_id` or `slug`) or a root directory (including by device/inode alias) is already registered to another project. Do not register the same repository or roots twice.
- `TRUST_CHANGED_DURING_RUN` — an input, the registry, or an observed value changed between `--plan` and `--apply`. Re-run `--plan` and `--apply` with the new `plan_digest`.

The four startup names in Step 4 still apply if the launcher cannot start the core.

## Step 7: Grant consent interactively

**Commands (unresolved template):**

```sh
<LLMTOOL_CLI> consent grant <key> --operation <operation> [--operation <operation> ...]
<LLMTOOL_CLI> consent show <key>
<LLMTOOL_CLI> consent revoke <key>
```

As in Step 4, `<LLMTOOL_CLI>` is the invocation left UNKNOWN in Step 2.

**Three actions (`consent_cli.py` `add_consent_parser`, `run_consent`):**

- **`grant`:** prompts to record external-write consent for `<key>` covering one or more `--operation` values.
- **`show`:** prints the recorded consent for `<key>` (`project`, `repository`, `operations`, and `state`: `in force` or `lapsed (the project trust file changed)`), or `No external-write consent is recorded for this project.`.
- **`revoke`:** displays the recorded consent on the terminal and prompts to remove it.

**Terminal required:** all three actions are interactive only. Both standard input and standard error must be terminals, and `/dev/tty` must be writable for the prompt; otherwise they write nothing to stdout and refuse with `INTERACTIVE_TERMINAL_REQUIRED` (`consent_cli.py`).

**What you are asked to type (`consent_prompt.py` `prompt_external_write_consent`):** for `grant` and `revoke`, `llmtool` prints the project key, repository slug, and requested operations to `/dev/tty` and asks you to type `yes <key>` exactly (with no extra characters). Any other answer, end of input, or interrupt declines without saving or revoking (`CONFIRMATION_DECLINED`, or exit `130` with `llmtool: interrupted`).

**Operations and project `permissions`:** `--operation` accepts `branch_push`, `pull_request_write`, `issue_write`, and `merge` (`external_write_authorization.py` `ALLOWED_OPERATIONS`). `permissions` in the project's trust settings (Step 6) sets the project-level boolean flags (which also include `worktree_write`), whereas `consent` records the human's per-project, per-operation confirmation bound to the current trust digest (`trust_sha256`). Registration or a `permissions` flag alone never authorizes an external write, and whether `consent grant` checks the project's `permissions` flags before prompting is not enforced in `consent_cli.py` (exact runtime enforcement beyond `check_external_write` is UNKNOWN from the read files).

**Settings changes make consent lapse:** every consent record is bound to the project's registered `trust_sha256`. When the project's settings change (for example via `project update`), that digest changes, so the consent lapses (`state: lapsed (the project trust file changed)` in `consent show`, `refuse_trust_mismatch` in `external_write_authorization.py`) and must be granted again with `consent grant`.

## Changing a registered project's settings

**Commands (unresolved template):**

```sh
<LLMTOOL_CLI> project update <key> --plan --config <file>
<LLMTOOL_CLI> project update <key> --apply --config <file> --plan-digest <digest>
```

As in Step 4, `<LLMTOOL_CLI>` is the invocation left UNKNOWN in Step 2. Neither form prompts or needs a terminal (`project_cli.py` `run_project_update`). Running `project update` without `--plan` or `--apply` writes nothing and refuses with `PROJECT_INPUT_REQUIRED`.

**What can change:** an update can change only three fields of a registered project's settings (`project_settings_update.py` `UPDATE_FIELDS`):

- `checks` — the list of configured validation checks (or `[]` for `NOT_TESTED`).
- `data_class` — the declared kind of data (`"PUBLIC"`, `"INTERNAL"`, `"RESTRICTED"`, or `"LOCAL_ONLY"`).
- `allowed_providers` — a non-empty list of unique allowed provider names (`"claude"`, `"codex"`, `"opencode"`, `"agy"`, or `"gw-agent"`).

Every other field of the registered trust file stays as it was registered. A config file that names any other field is refused with `PLAN_CONFIG_INVALID`; a config file whose values do not change any of the three fields compared to the registered settings is refused with `PROJECT_SETTINGS_UNCHANGED`.

**Config file and synthetic example:** put one or more of the three fields in a strict JSON regular file owned by you, outside the project's repository and workspace (`project_settings_update.py` `build_settings_update_plan`):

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
  "allowed_providers": ["claude", "codex"]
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

## Backing up and restoring your settings

The `llmtool lifecycle` command (`lifecycle_cli.py` `add_lifecycle_parser` and `run_lifecycle`) provides four actions for inspecting, backing up, verifying, and restoring per-user configuration files:

```sh
llmtool lifecycle inventory
llmtool lifecycle backup
llmtool lifecycle check <backup_dir>
llmtool lifecycle restore <backup_dir>
```

- **`llmtool lifecycle inventory`:** read-only. Prints one line for each per-user file with its name, path, state, and integer `schema_version` when versioned, followed by one line stating whether the two configuration directory resolvers agree (`config_dir_agreement: AGREE`, `DIFFER` with both resolved directories, or `XDG_INVALID`).
- **`llmtool lifecycle backup`:** calls `lifecycle_backup.py` `create_backup_set` to create a complete, verified backup set of present per-user files in a new uniquely named folder under `lifecycle-backups` in the per-user configuration directory, and prints that backup folder's path.
- **`llmtool lifecycle check <backup_dir>`:** read-only. Calls `lifecycle_backup.py` `check_backup_set` on `<backup_dir>`, prints `OK` (exit `0`) or a fixed failure code (`BACKUP_DIR_INVALID`, `MANIFEST_MISSING`, `MANIFEST_INVALID`, `FILE_MISSING`, `FILE_INVALID`, `FILE_SIZE_MISMATCH`, `FILE_DIGEST_MISMATCH`, or `EXTRA_FILE`, exit `1`).
- **`llmtool lifecycle restore <backup_dir>`:** calls `lifecycle_restore.py` `restore_backup_set` with an explicit backup folder under `lifecycle-backups`. It first backs up the current per-user files (creating a new pre-restore backup set), then puts the backed-up files back atomically, and prints the new pre-restore backup folder's path.

Nothing is deleted by these actions: earlier backup sets and per-user files outside the manifest are never removed. No file content is printed (only the integer `schema_version` in `inventory`). In an installed tree that is not verified, `backup` and `restore` are gated by `installed_write_gate.py` `require_fresh_install` and refuse before writing with an `LLMTOOL_ARTIFACT_*` code and a non-zero exit status; `inventory` and `check` remain available.

**Which files are in a backup:** a backup holds the per-user settings files that `lifecycle_inventory.py` `PER_USER_FILES` lists: `config.yaml`, `worker-dispatch.json`, `developer-routes.json`, `single-ai-mode.json`, `places.json`, `deployment.json`, `registry.json`, `owner-anchors.json`, `reviewers.json`, `formal-review.json`, `validated-read-cache.json`, and `gateway-profiles.json`. A backup that does not contain the last four (`reviewers.json`, `formal-review.json`, `validated-read-cache.json`, `gateway-profiles.json`) still checks and restores, and leaves those four files as they are.

**What a backup does not hold:** a backup does not hold the settings of each registered project in the `projects` folder, the Task records, or the other files of the state folder. Those files stay in their place and are not changed by a backup or a restore.

**The list of projects on restore:** when the user configuration directory is the home default, the present `registry.json` can be read, names at least one project, and differs from the one in the backup, `llmtool lifecycle restore` keeps the present `registry.json` unchanged, so a project registered after the backup stays registered. In that case the command prints one more line, `the list of projects was kept` (`lifecycle_restore.py` `_keeps_present_registry`; `lifecycle_cli.py` `PROJECTS_LIST_KEPT_LINE`).

## Updating and going back to an earlier version

There is no update or rollback command of `llmtool` itself. An update or a return to an earlier version uses npm and the lifecycle commands (`a13-6-gap-on-main-2793.md`, section 2; `a13-6-npm-lifecycle-effects.md`).

**To update:**

1. Make a backup with `llmtool lifecycle backup` and note the backup folder path it prints.
2. Install the wanted version with npm, for example:

   ```sh
   npm install '<PACKAGE_NAME>@<new-version>'
   ```

   npm changes only the package tree and its command link; it runs no package scripts and leaves per-user files untouched. The exact install scope is UNKNOWN, as in Step 2, and `<PACKAGE_NAME>` is still a placeholder.
3. Run `llmtool doctor` and `llmtool lifecycle inventory` to check the state.

**To go back to an earlier version:**

1. Install the earlier version with npm:

   ```sh
   npm install '<PACKAGE_NAME>@<earlier-version>'
   ```

   npm has no separate rollback command; installing the earlier version is the way back.
2. Check the backup with `llmtool lifecycle check <backup_dir>`.
3. Restore it with `llmtool lifecycle restore <backup_dir>`. Restore first makes another backup of the current per-user files (a pre-restore backup set) and prints its folder path; the list-of-projects rule above still applies.

**After an interrupted install:** the commands that write user files refuse with an `LLMTOOL_ARTIFACT_*` code until the package is installed again completely, while the reading commands still answer. Reinstall the complete package with npm, then check the state with `llmtool doctor` and `llmtool lifecycle inventory`. npm's own partial-tree state after an interruption is UNKNOWN.

**Not shown yet:** none of these steps has been shown on a clean machine yet, and no non-placeholder package exists to test an interrupted npm upgrade end to end (`a13-6-gap-on-main-2793.md`, section 2).

## Uninstalling

Before uninstalling, run `llmtool uninstall-report` (pull request 4584, on
main 1d57d0b1; `uninstall_report.py` `run_uninstall_report`). It is read-only
and changes nothing. It prints the `llmtool` version, the install state (a
source checkout, a verified installed artifact, or an `LLMTOOL_ARTIFACT_*`
code), each per-user data directory as present or absent with any refusal
code, where the install metadata is or was looked for, and a closing line
saying that `npm uninstall` removes only the package tree and its command link
and that every listed item is kept. On failure it prints
`LLMTOOL_UNINSTALL_REPORT_FAILED` and exits 1. Keep the report's output if you
want a record of what stays, and do not share it where home paths are private.

`npm uninstall '<PACKAGE_NAME>'` (the package-name placeholder, as in Step 2)
removes only the npm package tree and its command link. It runs no package
script. It keeps every per-user configuration and state file, including
`<home>/.config/llmtool` and its contents. This section adds the note from the
uninstall addendum of pull request 4577.

## First run when no checks are configured (NOT_TESTED)

This is an outcome, not a separate numbered command step. A project may be
configured with an empty `checks` list (A13.1 design §4.2, §4.3; A13.0
test-execution-modes note, "Execution modes" and "Manual acceptance, no-test
path, and merge gates"). The read designs record `NOT_TESTED` as the outcome of
a validation run for such a project; they do not define a separate command that
produces it, and the validation-run command name is not fixed by the read
design set (A13.1 design §4.2, §4.3; A13.0 test-execution-modes note, "No-test
path"). A validation run is still required to record that outcome; the read
designs do not define its command name or invocation, so that command is
UNKNOWN. There is no separate `llmtool` subcommand for this path in the read
design set, and this guide does not claim that no validation run is needed.

**What you see:** a `NOT_TESTED` record with scope and reason, never an
automated `PASS` (A13.0 test-execution-modes note, "No-test path"). Automatic
merge of a `NOT_TESTED` revision is prohibited; a manual merge through llmtool
needs separately recorded explicit authorized human acceptance for that exact
project and head, independent formal PASS, and all applicable mandatory checks
(A13.0 test-execution-modes note, "Merging `NOT_TESTED`"; A13.1 design §4.3).

This is a gate, not a refusal: empty checks do not mean the revision passed.

## If an upgrade was interrupted

If the install state of the installed tree is not verified — for example, an
upgrade that stopped partway through, or package files that changed — the
commands that write refuse before writing. They print an `LLMTOOL_ARTIFACT_*`
code (the install-state code reported by `uninstall_report.py`
`run_uninstall_report`) and exit non-zero (pull request 4602, on main
eaba8185).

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
the same `LLMTOOL_ARTIFACT_*` code before writing (pull request 4581). No
environment variable or flag overrides this refusal.

Read-only commands still run, so you can look at the state before acting:
`doctor`, `roles`, `uninstall-report`, `setup --plan`, `user-config --plan`,
`trust show`, `consent show`, `project list`, `config path`, and `help`.

The way forward is to reinstall the complete package (Step 2) and then run the
command again. Per-user data is kept by the reinstall.

## The four fixed refusal names

These are the four fixed names this draft must use. The read design notes
require fixed refusal names and define the refusal conditions, but they do not
print these four strings; the exact wording is therefore UNKNOWN in the read
design set and is recorded here from the Task's fixed set.

| Name | Meaning | Where it can appear |
|---|---|---|
| `LLMTOOL_PYTHON_INVALID` | `LLMTOOL_PYTHON` is not an absolute path to a usable Python 3.9 or newer; fix or unset it. | Steps 1, 3, 4 |
| `LLMTOOL_PYTHON_NOT_FOUND` | Install Python 3.9 or newer and make `python3` available on `PATH`. | Steps 1, 3, 4 |
| `LLMTOOL_CORE_MISSING` | The installed package is incomplete; reinstall. | Steps 4, 5 |
| `LLMTOOL_PYTHON_DEPENDENCY_MISSING` | The bundled dependency could not be loaded; reinstall. | Steps 4, 5 |

## UNKNOWN and open items

- `<PACKAGE_NAME>`: the npm package name is an Owner release decision
  (npm launcher design §7; ROADMAP, A13.4 milestone row).
- The exact `npm install` scope (global or project-local), the resulting CLI
  invocation, and the install record filename: UNKNOWN (npm launcher design
  §2, §4, §5); Steps 4–7 use `<LLMTOOL_CLI>` as an unresolved template for that
  invocation.
- The source of the observed artifact identity for a running package: UNKNOWN
  (npm launcher design §4).
- The exact `LLMTOOL_PYTHON` override precedence and candidate order: open
  (npm launcher design §3).
- The validation-run command that records `NOT_TESTED` for an empty `checks`
  list: UNKNOWN (A13.1 design §4.2, §4.3; A13.0 test-execution-modes note,
  "No-test path").
- How a clean user Python obtains the core's declared runtime dependencies,
  and the fixed dependency-refusal name: open (npm launcher design §5).
- Native Windows support, bundled Python, and an installer: not supported in
  version 1 (npm launcher design §1, §3, §7; ROADMAP, A13.4 milestone row).
