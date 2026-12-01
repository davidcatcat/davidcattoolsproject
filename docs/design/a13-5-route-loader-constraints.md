# A13.5 Route Loader Constraints

Status: factual note for the A13.5 ruling on a neutral route default for independent users. Docs only. No code change or new file format is proposed.
Source inspection basis: Task source SHA `962092003c5e95f646a05ee4e35cc541d17cf781`; tracking #2793.
Read-only sources inspected: `docs/design/a13-5-provider-inventory.md`, `tools/llmtool/developer-routes.json`, `tools/llmtool/llmtool/developer_routes/__init__.py`, `tools/llmtool/llmtool/developer_routes/base.py`, `tools/llmtool/llmtool/developer_routes/write_boundary.py`, and `tools/llmtool/llmtool/role_config.py`.
Scope rule: facts come only from these files; anything they do not establish is marked `UNKNOWN`. Code references name file and function (or module-level name), without line anchors. Nothing was run; every statement comes from reading the source.

Short file names used below:

- **DR** = `tools/llmtool/llmtool/developer_routes/__init__.py`
- **BASE** = `tools/llmtool/llmtool/developer_routes/base.py`
- **WB** = `tools/llmtool/llmtool/developer_routes/write_boundary.py`
- **RC** = `tools/llmtool/llmtool/role_config.py`

## 1. Limit fields defined in `base.py`

**DR** imports these names from **BASE** and applies them in `load_route_config()`. Their definitions:

| Name in **BASE** | Definition |
|---|---|
| `TIMEOUT_KEYS` (imported by **DR** as `_TIMEOUT_KEYS`) | `{default_timeout, max_timeout}` |
| `ROUTE_LIMIT_KEYS` | `TIMEOUT_KEYS` plus `max_diff_bytes`, `max_task_paths`, `max_prompt_bytes`, `max_source_file_bytes`, `max_source_total_bytes` |
| `HARD_TIMEOUT_CAP_SECONDS` | `18000` |
| `timeout_limits_ok()` | True only when both values are integers (`type(...) is int`, so booleans and floats are refused) with `1 <= default <= maximum <= HARD_TIMEOUT_CAP_SECONDS` |
| `max_diff_bytes_ok()` | Integer (not boolean) from `1024` (`MIN_MAX_DIFF_BYTES`) to `5242880` (`HARD_MAX_BYTE_BOUND`) |
| `max_prompt_bytes_ok()` | Integer (not boolean) from `1` to `5242880` |
| `max_source_file_bytes_ok()` | Integer (not boolean) from `1` to `5242880` |
| `max_source_total_bytes_ok()` | Integer (not boolean) from `1` to `5242880` |
| `max_task_paths_ok()` | Integer (not boolean) from `1` to `1024` (`HARD_MAX_TASK_PATHS`) |
| `RouteError` | Exception carrying `code`. A `code` that is not a string fully matching `[A-Z0-9_]{1,64}` becomes `ROUTE_ERROR`. |

Consequence for the per-route key checks in **DR** · `load_route_config()`: each of the seven keys in `ROUTE_LIMIT_KEYS` is accepted on every route (`agy`, `claude`, `gw-agent`, `opencode`) and is never required by the key-set comparison. Section 3.1 gives the value each key takes when absent.

## 2. File-level rules

All refusals in this section are `ROUTE_CONFIG_INVALID`.

| Item | Rule | File and function |
|---|---|---|
| File path | Default is `developer-routes.json` two directories above the package directory (`tools/llmtool/developer-routes.json` in this tree). A `path` argument replaces it. | **DR** · `load_route_config()` |
| Encoding and syntax | Readable UTF-8 JSON. Read, decode, parse, type, and recursion errors are refused. | **DR** · `load_route_config()` |
| Duplicate keys | Refused in any JSON object. | **DR** · `_unique_config_pairs()` |
| `NaN`, `Infinity`, `-Infinity` | Refused. | **DR** · `load_route_config()` (`parse_constant`) |
| Top-level value | A JSON object. | **DR** · `load_route_config()` |
| `schema_version` | Required. Integer (not boolean) equal to `1`. | **DR** · `load_route_config()` |
| `routes` | Required. An object. | **DR** · `load_route_config()` |
| `roles` | Optional. Validated when present (section 5). | **DR** · `load_route_config()`, `_role_models()` |
| `remote_test_timeout` | Optional. Integer from `1` to `3600` (`_REMOTE_TEST_TIMEOUT_CAP_SECONDS`). When absent, `remote_test_timeout()` returns `1800`. | **DR** · `load_route_config()`, `_timeout_value_ok()`, `remote_test_timeout()` |
| Any other top-level key | Refused. | **DR** · `load_route_config()` |

## 3. Routes

| Route key | Required or optional | File and function |
|---|---|---|
| `agy` | Required | **DR** · `load_route_config()` |
| `claude` | Optional | **DR** · `load_route_config()` |
| `gw-agent` | Optional | **DR** · `load_route_config()` |
| `opencode` | Optional | **DR** · `load_route_config()` |
| Any other route key | Refused | **DR** · `load_route_config()` |

Every route present must be an object, else `ROUTE_CONFIG_INVALID` (**DR** · `load_route_config()`).

The smallest content the loader accepts is `schema_version: 1` and `routes` holding only `agy`, with its five required fields `executable`, `default_model`, `default_effort`, `denied_dirs`, and `state_dirs` (section 4.1). Every limit field in section 3.1 and `allowed_models` may be omitted.

### 3.1 Limit fields on any route

These checks run over every route present, `gw-agent` included. Each loader refusal is `ROUTE_CONFIG_INVALID`. Values in the last column are what **BASE** resolvers return when the key is absent.

| Field | Required or optional | Loader rule | Value when absent | File and function |
|---|---|---|---|---|
| `default_timeout`, `max_timeout` | Optional, as a pair | Both absent is accepted; one without the other is refused. When both are present: `timeout_limits_ok()` (section 1). | `600` s default and `600` s maximum | **DR** · `_route_timeouts_ok()`; **BASE** · `timeout_limits_ok()`, `_route_timeout_limits()` |
| `max_diff_bytes` | Optional | `max_diff_bytes_ok()` | `65536` (`DEFAULT_MAX_DIFF_BYTES`) | **DR** · `load_route_config()`; **BASE** · `resolve_route_max_diff_bytes()` |
| `max_task_paths` | Optional | `max_task_paths_ok()` | `1024` (`DEFAULT_MAX_TASK_PATHS`) | **DR** · `load_route_config()`; **BASE** · `resolve_route_max_task_paths()` |
| `max_prompt_bytes` | Optional | `max_prompt_bytes_ok()` | `5242880` | **DR** · `load_route_config()`; **BASE** · `resolve_route_max_prompt_bytes()` |
| `max_source_file_bytes` | Optional | `max_source_file_bytes_ok()` | `5242880` | **DR** · `load_route_config()`; **BASE** · `resolve_route_max_source_file_bytes()` |
| `max_source_total_bytes` | Optional | `max_source_total_bytes_ok()` | `5242880` | **DR** · `load_route_config()`; **BASE** · `resolve_route_max_source_total_bytes()` |

The `BASE` resolvers refuse with `ROUTE_CONFIG_INVALID` when a route name given as a string is not in the loaded `routes` (so an omitted optional route is refused there), when the entry or config is not a mapping, or when a present value fails its check. `resolve_route_timeout()` additionally refuses a requested value (section 8).

## 4. Route fields

All rules in this section are in **DR** · `load_route_config()` unless another function is named. All refusals are `ROUTE_CONFIG_INVALID`. In each route, any key outside the listed fields and `ROUTE_LIMIT_KEYS` is refused.

### 4.1 `agy`

| Field | Required or optional | Rule |
|---|---|---|
| `executable` | Required | Exactly `"agy"`. |
| `default_model` | Required | Passes `_agy_model_ok()` (the same function as `_developer_model_ok()`; section 6). |
| `default_effort` | Required | `minimal`, `low`, `medium`, or `high`. |
| `denied_dirs` | Required | Exactly the list `[".gemini"]`. |
| `state_dirs` | Required | Exactly `{"policy": "private-temp-only"}`. |
| `allowed_models` | Optional | When present, passes `_optional_listed_models_ok()` / `_listed_models_ok()`: a list of 1 to 16 unique strings, each passing `_agy_model_ok()`. It need not contain `default_model`. |

### 4.2 `claude`

| Field | Required or optional | Rule |
|---|---|---|
| `executable` | Required | Exactly `"claude"`. |
| `default_model` | Required | Passes `_developer_model_ok()`. Any known model family is admitted, not only Claude. |
| `default_effort` | Required | String: `low`, `medium`, `high`, `xhigh`, or `max`. |
| `denied_dirs` | Required | Exactly the list `[".claude"]`. |
| `state_dirs` | Required | Exactly `{"policy": "private-temp-only"}`. |
| `allowed_models` | Optional | As for `agy`, each item passing `_developer_model_ok()`. |

### 4.3 `opencode`

| Field | Required or optional | Rule |
|---|---|---|
| `executable` | Required | Exactly `"opencode"`. |
| `default_model` | Required | Passes `_opencode_model_ok()` (section 6). No model family check. |
| `default_effort` | Required | String: `low`, `medium`, or `high`. |
| `allowed_models` | Optional | As for `agy`, each item passing `_opencode_model_ok()`. |

`denied_dirs` and `state_dirs` are not in the `opencode` expected key set.

### 4.4 `gw-agent` (home LLM agent route)

All nine fields below are required when the route is present, including `allowed_models`.

| Field | Rule |
|---|---|
| `package_path` | String starting with `/` or `~/`. The loader does not check that the path exists. |
| `default_model` | String fully matching `[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}`. The loader applies no family check to it (see section 4.4.4). |
| `allowed_models` | `_allowed_models_ok()` with `_generic_model_ok()`: exactly the one-item list `[default_model]`, with no `://` in the item. The loader also requires `profile.model` to be in this list. |
| `default_effort` | `minimal`, `low`, `medium`, or `high`. |
| `profile_name` | Non-empty string. |
| `profile` | Object (section 4.4.2). |
| `authorization_ref` | String that is not empty after stripping whitespace (section 4.4.1). |
| `allowed_data_classes` | Non-empty list of unique, non-empty strings. The loader has no fixed list of class names and does not compare it with `profile.allowed_data_classes`. |
| `budgets` | Passes `_gw_agent_budgets_ok()` (section 4.4.3). |

#### 4.4.1 Authentication environment, package path, and authorization reference

- **Authentication environment** (`profile.auth_env`): the key must be present; its value must be `null` or exactly `"GW_AGENT_API_KEY"` (**DR** · `load_route_config()`). The loader does not read the environment variable.
- **Package path** (`package_path`): must begin with `/` or `~/`. No other format, existence, ownership, or content rule is in **DR** · `load_route_config()`. Checks made by `developer_routes/gw_agent.py` are `UNKNOWN`.
- **Authorization reference** (`authorization_ref`): any non-blank string. **DR** · `load_route_config()` requires no URL form, host, repository, or issue number. Checks made elsewhere are `UNKNOWN`.

#### 4.4.2 `profile`

| `profile` key | Loader rule | File and function |
|---|---|---|
| `auth_env` | Required key; `null` or `"GW_AGENT_API_KEY"`. | **DR** · `load_route_config()` |
| `model` | Required in effect: must equal `default_model` and be in `allowed_models`. | **DR** · `load_route_config()` |
| `context_cap_tokens` | Checked only when `budgets` uses `max_input_tokens_multiplier`: then an integer of at least `1`. | **DR** · `_gw_agent_budgets_ok()` |
| `max_output_tokens` | Checked only when `budgets` uses `max_output_tokens_multiplier`: then an integer of at least `1`. | **DR** · `_gw_agent_budgets_ok()` |
| Any other key (for example `adapter`, `timeout_seconds`, `allowed_data_classes`, `data_class_map`) | No rule; the loader does not restrict the `profile` key set. Checks made by consumers are `UNKNOWN`. | **DR** · `load_route_config()` |

The provider inventory names `load_route_config()` among the validators for `profile.timeout_seconds`. **DR** at this source SHA contains no rule for that key.

#### 4.4.3 `budgets`

The key set must equal one of two exact sets (**DR** · `_gw_agent_budgets_ok()`):

- Direct: `max_turns`, `max_input_tokens`, `max_output_tokens`, `max_wall_seconds`, `max_tool_result_bytes`, `max_sent_bytes`.
- Multiplier: `max_turns`, `max_input_tokens_multiplier`, `max_output_tokens_multiplier`, `max_wall_seconds`, `max_tool_result_bytes`, `max_sent_bytes`.

A mix of one direct and one multiplier token key is refused. Every value must be an integer (not boolean).

| Key | Accepted range |
|---|---|
| `max_turns` | `1` to `1000` |
| `max_wall_seconds` | `1` to `86400` |
| `max_tool_result_bytes` | `256` to `1048576` |
| `max_sent_bytes` | `1024` to `536870912` |
| `max_input_tokens` | `1` to `50000000` |
| `max_input_tokens_multiplier` | At least `1`; multiplier times `profile.context_cap_tokens` within `1` to `50000000` |
| `max_output_tokens` | `1` to `5000000` |
| `max_output_tokens_multiplier` | At least `1`; multiplier times `profile.max_output_tokens` within `1` to `5000000` |

The `_gw_agent_budgets_ok()` docstring describes `max_wall_seconds` as no shorter than `10800` s and bounded by `18000` s. The code of that function accepts `1` to `86400`.

#### 4.4.4 Model checks after loading

**DR** · `check_route_model()` applies `_gw_agent_model_ok()` to a `gw-agent` model: the routing alias `gw` (`_GW_AGENT_ROUTING_ALIASES`) or a value passing `_developer_model_ok()`. A `default_model` that passes the loader but fails this check is refused with `ROLE_MODEL_NOT_ALLOWED` when **RC** · `resolve_role()` resolves `gw-agent-developer` to that default. How a model override relates to `profile.model` at run time is `UNKNOWN`.

## 5. Roles registry (`roles`)

When `roles` is present, its key set must be exactly the five roles below (**DR** · `_role_models()`, `_ROLE_MODEL_CHECKS`). A missing or extra role is `ROUTE_CONFIG_INVALID`.

| Role | Required when `roles` is present | Model check (**DR**) |
|---|---|---|
| `codex-reviewer` | Yes | `_codex_role_model_ok()` |
| `claude-reviewer` | Yes | `_claude_role_model_ok()` |
| `agy-reviewer` | Yes | `_claude_role_model_ok()` |
| `codex-debug` | Yes | `_codex_role_model_ok()` |
| `claude-debug` | Yes | `_claude_role_model_ok()` |

Fields of each role entry (**DR** · `_role_models()`; refusals are `ROUTE_CONFIG_INVALID`):

| Field | Required or optional | Rule |
|---|---|---|
| `default_model` | At least one of `default_model` and `allowed_models` | Passes the role's model check. |
| `allowed_models` | At least one of `default_model` and `allowed_models` | `_listed_models_ok()`: 1 to 16 unique strings, each passing the role's model check. It need not contain `default_model`. |
| `timeout` | Optional | `_timeout_value_ok()`: integer (not boolean) from `1` to `HARD_TIMEOUT_CAP_SECONDS` (`18000`). When absent, `role_timeout()` returns `10800`. |
| Any other key | Refused | Entry keys are limited to `_ROLE_ENTRY_KEYS`. |

Effect of omitting `roles`:

- **DR** · `load_route_config()` accepts the file.
- **DR** · `role_timeout()` returns `10800` for a registry role.
- **DR** · `check_registry_role_model()` refuses with `ROLE_MODEL_NOT_ALLOWED`.
- **RC** · `resolve_role()`, through `_registry_default()`, refuses a review or debug role with `ROLE_MODEL_NOT_ALLOWED`, even when a model is set by user config, environment, or CLI.

## 6. Allowed model formats

All functions are in **DR**.

- `_generic_model_ok()`: string, no `://`, full match of `[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}`.
- `_developer_model_ok()` (`agy`, `claude`, and `gw-agent` apart from its alias): passes `_generic_model_ok()`, no `..`, at most 128 characters, equal to its lower-case form, and `model_family()` is not `UNKNOWN`.
- `_gw_agent_model_ok()`: `gw`, or passes `_developer_model_ok()`.
- `_opencode_model_ok()`: string of 1 to 128 characters; no `://`, `..`, or line break; full match of `[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._-]{0,94}(?:#[a-z]{1,16})?`.
- `_codex_role_model_ok()`: full match of `(?:gpt|codex)-[a-z0-9][a-z0-9.-]{0,120}`; the case-folded value contains neither `claude` nor `anthropic`.
- `_claude_role_model_ok()`: full match of `claude-[a-z0-9][a-z0-9.-]{0,120}`; the case-folded value contains none of `gpt`, `codex`, `openai`.
- `model_family()`: case-folds the id, drops a `#variant` suffix, and examines the parts split on `/` and `:` from last to first. The first part that starts with a known prefix sets the family: `claude`; `gemini`; `gpt` or `codex` (family `codex`); `qwen`; `deepseek`; `kimi`; `glm`; `llama`; `mistral`; `grok`. A part matching `o` followed by a digit at its start is family `codex`. The result is `UNKNOWN` if no part names a family, or if the id contains a marker of another family (`claude`/`anthropic`, `gpt`/`codex`/`openai`, `gemini`).

## 7. Role configuration validator (user config)

**RC** · `validate_role_config()` validates the user config (`accounts`, `roles`, `pm_runtime`). It does not validate `developer-routes.json`.

### 7.1 Allowed provider kinds

| Item | Allowed values | File and function |
|---|---|---|
| `accounts.<name>.kind` | `claude`, `codex` | **RC** · `validate_role_config()` |
| `roles.<name>.provider` | `claude`, `codex` | **RC** · `validate_role_config()` |
| One-shot `provider` override (environment or CLI) | `claude`, `codex` | **RC** · `_override_value()` |
| Provider bound to a role id, used for legacy aliases | `claude` for `claude-debug`, `claude-developer`, `claude-reviewer`; `codex` for `codex-debug`, `codex-developer`, `codex-reviewer` | **RC** · `ROLE_PROVIDERS`, `_check_alias_provider()` |

### 7.2 Field rules

| Item | Rule | Refusal code | File and function |
|---|---|---|---|
| `accounts`, `roles` | Optional; objects when present | `ROLE_CONFIG_INVALID` | **RC** · `validate_role_config()` |
| Account and role names | Match `[A-Za-z0-9][A-Za-z0-9_-]{0,63}` | `ROLE_CONFIG_INVALID` | **RC** · `validate_role_config()`, `_name()` |
| Account entry | Exactly `kind` and `config_dir` | `ROLE_CONFIG_INVALID` | **RC** · `validate_role_config()` |
| Role entry | Only `provider`, `provider_profile`, `account`, `model`, `effort` (all optional) | `ROLE_CONFIG_INVALID` | **RC** · `validate_role_config()` |
| `provider_profile` | Valid name | `ROLE_CONFIG_INVALID` | **RC** · `validate_role_config()` |
| `account` | Valid name that exists in `accounts` | `ROLE_CONFIG_INVALID` | **RC** · `validate_role_config()` |
| `model`, `effort` | String of 1 to 256 characters without control characters | `ROLE_CONFIG_INVALID` | **RC** · `validate_role_config()`, `_safe_text()` |
| `account` with `provider` | Account `kind` equals `provider` | `ROLE_CONFIG_INVALID` | **RC** · `validate_role_config()` |
| `pm_runtime` | Optional; object when present | `ROLE_CONFIG_INVALID` | **RC** · `validate_role_config()` |
| `pm_runtime.claude_config_dir` with `roles.pm` | `roles.pm.provider` absent or `claude`; a `roles.pm.account` directory equal to the legacy one | `ROLE_CONFIG_ALIAS_CONFLICT` | **RC** · `validate_role_config()` |
| Selected account `config_dir` | Absolute path without control characters; an existing directory (leaf symlink not followed), owned by the current user, not group- or world-writable. Checked at resolution, not by `validate_role_config()`. | `ROLE_ACCOUNT_DIR_INVALID` | **RC** · `resolve_role()`, `_validate_account_dir()` |

### 7.3 Developer role to route binding

**RC** · `ROUTE_ROLES` binds `agy-developer` to `agy`, `claude-developer` to `claude`, and `gw-agent-developer` to `gw-agent`. `opencode-developer` has no binding there.

**RC** · `_route_entry()` requires the bound entry to be an object with string `default_model`, string `default_effort`, and, when present, a list `allowed_models`; otherwise `ROUTE_CONFIG_INVALID`. An optional route omitted from the file therefore loads, but resolving its bound Developer role through the loaded file is refused with `ROUTE_CONFIG_INVALID`.

## 8. Refusal codes

### 8.1 Codes raised or assigned in **DR** and **RC**

| Code | File and function | When |
|---|---|---|
| `ROUTE_CONFIG_INVALID` | **DR** · `load_route_config()` | Any file, top-level, route, or route-field rule fails. |
| `ROUTE_CONFIG_INVALID` | **DR** · `_role_models()` | Any roles registry rule fails. |
| `ROUTE_CONFIG_INVALID` | **DR** · `role_timeout()` | Role is not a registry role; load failures also pass through. |
| `ROUTE_CONFIG_INVALID` | **DR** · `remote_test_timeout()` | Load failure passes through from `load_route_config()`. |
| `ROUTE_CONFIG_INVALID` | **RC** · `_route_entry()` | Route file fails to load, or the bound entry is missing or misshapen. |
| `ROLE_MODEL_NOT_ALLOWED` | **DR** · `check_route_model()` | Config or route entry absent or not an object, model not a string, route without a check, or model fails the route check. |
| `ROLE_MODEL_NOT_ALLOWED` | **DR** · `check_route_model_family()` | Model fails the check of a known route. |
| `ROLE_MODEL_NOT_ALLOWED` | **DR** · `check_registry_role_model()` | Roles registry absent or invalid, role not canonical, or model not of the role's family. |
| `ROUTE_CONFIG_UNAVAILABLE` | **DR** · `check_registry_role_model()` | No config supplied and the file fails to load. |
| `ROUTE_CONFIG_UNAVAILABLE` | **RC** · `check_registry_model()`, `_registry_default()` | No registry supplied and the file fails to load. |
| `ROLE_MODEL_NOT_ALLOWED` | **RC** · `check_role_model()` via `_fail_model()` | Developer model fails the route check. |
| `ROLE_MODEL_NOT_ALLOWED` | **RC** · `check_registry_model()` via `_fail_registry_model()` | Shared registry check refuses for any other reason. |
| `ROLE_MODEL_NOT_ALLOWED` | **RC** · `_registry_default()` via `_fail_registry_model()` | Role entry or default model absent. |
| `ROLE_MODEL_NOT_ALLOWED` | **RC** · `resolve_role()` via `_fail_registry_model()` | An `owner_override` is passed for a review or debug role. |
| `ROLE_CONFIG_INVALID` | **RC** · `validate_role_config()` via `_fail()` (default code) | User config shape or value rule fails. |
| `ROLE_CONFIG_ALIAS_CONFLICT` | **RC** · `validate_role_config()` | Legacy PM account setting conflicts with `roles.pm`. |
| `ROLE_ALIAS_PROVIDER_MISMATCH` | **RC** · `_check_alias_provider()` | Legacy role alias binds another provider or account kind. |
| `ROLE_ACCOUNT_DIR_INVALID` | **RC** · `_validate_account_dir()` | Account directory rule fails. |
| `ROLE_CONFIG_OVERRIDE_INVALID` | **RC** · `_override_value()` | Invalid one-shot value. |
| `ROLE_CONFIG_OVERRIDE_INVALID` | **RC** · `_env_values()` | The two environment spellings of a role disagree. |
| `ROLE_CONFIG_OVERRIDE_INVALID` | **RC** · `resolve_role()` | Unknown account, or provider conflicts with account kind or directory. |
| `ROLE_CONFIG_ROLE_INVALID` | **RC** · `resolve_role()` | Invalid role name. |
| `OWNER_OVERRIDE_INVALID` | **RC** · `_default_repository()` | Repository configuration lookup fails. No caller of this function is in **RC**; other callers are `UNKNOWN`. |

### 8.2 Codes raised in **BASE** for route limits and the route configuration

| Code | File and function | When |
|---|---|---|
| `ROUTE_CONFIG_INVALID` | **BASE** · `_route_timeout_limits()` (used by `resolve_route_timeout()`) | Route is neither a string nor a `DeveloperRoute`; a route name given as a string is not in `routes`; config or entry is not a mapping; the timeout keys are not a valid pair. |
| `ROUTE_CONFIG_INVALID` | **BASE** · `resolve_route_max_diff_bytes()`, `resolve_route_max_task_paths()`, `resolve_route_max_prompt_bytes()`, `resolve_route_max_source_file_bytes()`, `resolve_route_max_source_total_bytes()` | Same route and config conditions as above; or a present value fails its check. For prompt and source limits, a value in the adapter's own `config` is also checked when no config is passed. |
| `TIMEOUT_INVALID` | **BASE** · `resolve_route_timeout()` | Requested timeout is not an integer (boolean and float included) or is below `1`. |
| `TIMEOUT_OVER_HARD_CAP` | **BASE** · `resolve_route_timeout()` | Requested timeout is above `18000`. |
| `TIMEOUT_OVER_ROUTE_MAX` | **BASE** · `resolve_route_timeout()` | Requested timeout is above the route's `max_timeout` (`600` when the route has no pair). |
| `<NAME>_REQUEST_INVALID` (`<NAME>` is the route `name` upper-cased) | **BASE** · `DeveloperRoute.validate_request()`, `run_route()` | Request is not a mapping or lacks `root`, `model`, `effort`, `expected_branch`, `expected_head`, `write_paths`, or `executable`; `root` is not an existing directory; `executable` is not an absolute path; a write path is empty, absolute, contains `\`, or has an empty, `.`, or `..` part; branch or head (40 lowercase hex) is invalid; `timeout` is `None` when given (its `facts` carry the `resolve_route_timeout()` code on a timeout refusal); invalid callbacks; invalid `state_dirs`; or an exception while preparing files, environment, or argv. |

### 8.3 Other codes raised in **BASE** · `run_route()` and helpers

These apply when a route runs, not when the file loads. `<NAME>` is the route `name` upper-cased (`_route_code()`).

| Code | File and function | When |
|---|---|---|
| `WORKFLOW_GRANT_REFUSED` | **BASE** · `validate_workflow_grants()`, `_request_grant_field()` | A `.github/workflows` read or write path is not granted, or the request carries conflicting grant identities. |
| `<NAME>_DISPATCH_DENIED` | **BASE** · `run_route()` | `gate` is not callable, raises, or does not allow. The last case also sets `blocked_reason` `OWNER_DISPATCH_DENIED`. |
| `<NAME>_D6_BINDING_INVALID` | **BASE** · `run_route()` | Git snapshot fails, or branch, head, or cleanliness differs from the request. |
| `<NAME>_GIT_STATE_CHANGED_<label>` | **BASE** · `_git_state_refusal()` | Label is one of `SNAPSHOT`, `IDENTITY`, `HEAD`, `BRANCH`, `BRANCH_REF`, `GIT_DIR`, `INDEX`, `STASH`, `POINTER`, `CONFIG_WORKTREE`, `CONFIG_COMMON`, `REFS`. |
| `BLOCKED_WRITE_ISOLATION` | **BASE** · `run_route()` | Boundary is unsupported or fails to prepare or verify; `blocked_reason` is `UNSUPPORTED_BOUNDARY`, `BOUNDARY_PREPARATION_FAILED`, or `BOUNDARY_UNVERIFIED`. |
| `ROUTE_GIT_INSPECTION_FAILED` | **BASE** · `capture_snapshot()` | A Git read fails. |
| `ROUTE_GIT_STATUS_INVALID` | **BASE** · `_git_status_paths()` | A porcelain record is malformed. |
| `ROUTE_SNAPSHOT_INVALID` | **BASE** · `_snapshot_value()` | Snapshot is neither a mapping nor has `__dict__`. |
| `ROUTE_OUTPUT_TOO_LARGE` | **BASE** · `_default_runner()` | Stdout exceeds `5242880` bytes or stderr exceeds `65536` bytes. |
| `<NAME>_TIMEOUT` | **BASE** · `run_route()` | Runner raises `TimeoutError` or `subprocess.TimeoutExpired`. |
| `<NAME>_RUNNER_FAILED` | **BASE** · `run_route()` | Runner raises another exception. |
| `<NAME>_COLLECT_FAILED` | **BASE** · `run_route()` | Route `collect()` raises a non-`RouteError` exception. |
| `<NAME>_RUNNER_RESULT_INVALID` | **BASE** · `run_route()` | Runner result has wrong types or sizes. |
| `<NAME>_WRITE_SCOPE_VIOLATION` | **BASE** · `run_route()` | A changed path or new status path is outside `write_paths`, or a symlink changed. |
| `<NAME>_OUTPUT_INVALID` | **BASE** · `run_route()` | Output parse, exit, status, quota-classifier, or result-building step fails or returns the wrong type. |
| `<NAME>_QUOTA_EXHAUSTED` | **BASE** · `run_route()` | The route's `quota_exhausted()` returns true and no scope violation was found first. |
| `<NAME>_MODEL_UNVERIFIED` | **BASE** · `run_route()` | Log over `5242880` bytes, `verified_model()` raises, or it returns `None`. |
| `<NAME>_MODEL_MISMATCH` | **BASE** · `run_route()` | Verified model differs from the requested model. |
| `<NAME>_INTERRUPTED` | **BASE** · `run_route()` | Process exit code is negative. |
| `<NAME>_EXIT_NONZERO` | **BASE** · `run_route()` | Process exit code is non-zero. |
| `<NAME>_DELIVERY_CALLBACK_FAILED` | **BASE** · `_fire_delivered()` | `on_delivered` raises a non-`RouteError` exception. |
| `ROUTE_ERROR` | **BASE** · `RouteError.__init__()` | Substitute for a code that does not match `[A-Z0-9_]{1,64}`. |

Codes raised by the adapter modules (`agy.py`, `claude.py`, `gw_agent.py`), `config.py`, and `owner_override.py` are `UNKNOWN`. **WB** raises only `ValueError` and `OSError` (section 10); it defines no refusal codes.

## 9. Owner-specific fields: accepted without the Owner value?

Question answered per field: can **DR** · `load_route_config()` accept the file without the Owner's value, with no code change? "Can" means by omitting the field or by using another value, as stated. Each "cannot" names the refusing rule. Acceptance by the loader says nothing about adapter, dispatch, or run-time behaviour, which is `UNKNOWN` unless a section above states it. Owner values are those listed in `docs/design/a13-5-provider-inventory.md`.

For the optional routes `claude`, `gw-agent`, and `opencode`, omitting the whole route also loads and removes all of that route's values (for the effect on bound roles, see section 7.3). The answers in 9.2 to 9.4 assume the route is kept. `agy` cannot be omitted: **DR** · `load_route_config()` requires `'agy' in routes`.

In the tables, "pair rule" means `timeout_limits_ok()` (section 1): both integers, `1 <= default_timeout <= max_timeout <= 18000`.

### 9.1 `routes.agy`

| Field (Owner value) | Answer | Omit | Other value | Refusing rule (**DR** · `load_route_config()` unless named) |
|---|---|---|---|---|
| `executable` (`agy`) | **Cannot** | Refused | Refused | Exact key set; `executable` must equal `"agy"`. |
| `default_model` (`gemini-4-hydrogen-medium`) | **Can**, by another value | Refused | Any value passing `_agy_model_ok()` | Omission: exact key set. |
| `allowed_models` | **Can** | Accepted | Valid list | None. |
| `default_effort` (`medium`) | **Can**, by another value | Refused | `minimal`, `low`, `high` | Omission: exact key set. |
| `default_timeout` (`10800`) | **Can** | Accepted only with `max_timeout` also omitted (then `600` s applies) | Pair rule | Omitting one alone: **DR** · `_route_timeouts_ok()`. |
| `max_timeout` (`18000`) | **Can** | Accepted only with `default_timeout` also omitted (then `600` s applies) | Pair rule | Omitting one alone: **DR** · `_route_timeouts_ok()`. |
| `max_diff_bytes` (`5242880`) | **Can** | Accepted (`65536` applies) | Integer `1024` to `5242880` | Other values: **BASE** · `max_diff_bytes_ok()`. |
| `max_prompt_bytes` (`5242880`) | **Can** | Accepted (`5242880` applies) | Integer `1` to `5242880` | Other values: **BASE** · `max_prompt_bytes_ok()`. |

### 9.2 `routes.claude`

| Field (Owner value) | Answer | Omit | Other value | Refusing rule (**DR** · `load_route_config()` unless named) |
|---|---|---|---|---|
| `executable` (`claude`) | **Cannot** (while the route is kept) | Refused | Refused | Exact key set; `executable` must equal `"claude"`. |
| `default_model` (`claude-opus-5-5`) | **Can**, by another value | Refused | Any value passing `_developer_model_ok()` | Omission: exact key set. |
| `allowed_models` | **Can** | Accepted | Valid list | None. |
| `default_effort` (`high`) | **Can**, by another value | Refused | `low`, `medium`, `xhigh`, `max` | Omission: exact key set. |
| `default_timeout` (`10800`) | **Can** | Only as a pair (then `600` s applies) | Pair rule | **DR** · `_route_timeouts_ok()`. |
| `max_timeout` (`18000`) | **Can** | Only as a pair (then `600` s applies) | Pair rule | **DR** · `_route_timeouts_ok()`. |
| `max_diff_bytes` (`5242880`) | **Can** | Accepted (`65536` applies) | Integer `1024` to `5242880` | Other values: **BASE** · `max_diff_bytes_ok()`. |
| `max_prompt_bytes` (`5242880`) | **Can** | Accepted (`5242880` applies) | Integer `1` to `5242880` | Other values: **BASE** · `max_prompt_bytes_ok()`. |

### 9.3 `routes.gw-agent`

| Field (Owner value) | Answer | Omit | Other value | Refusing rule (**DR** · `load_route_config()` unless named) |
|---|---|---|---|---|
| `package_path` (`~/.local/lib/api-agent-gateway`) | **Can**, by another value | Refused | Any string starting `/` or `~/` | Omission: exact key set. |
| `default_model` (`gw`) | **Can**, by another value | Refused | Generic format, matched by `allowed_models` and `profile.model`; see section 4.4.4 | Omission: exact key set. |
| `allowed_models` (`["gw"]`) | **Can**, by another value | Refused | Only `[default_model]` | Omission: exact key set; `_allowed_models_ok()`. |
| `default_effort` (`low`) | **Can**, by another value | Refused | `minimal`, `medium`, `high` | Omission: exact key set. |
| `profile_name` (`llmtool-direct`) | **Can**, by another value | Refused | Any non-empty string | Omission: exact key set. |
| `profile.adapter` (`openai-chat-tools`) | **Can** | Accepted | No loader rule | None. |
| `profile.auth_env` (`GW_AGENT_API_KEY`) | **Can**, only by `null`; another variable name **cannot** | Refused | `null` only | Key must be present; value must be in `(None, 'GW_AGENT_API_KEY')`. |
| `profile.model` (`gw`) | **Can**, by another value | Refused | Must equal `default_model` | `profile.model == default_model` and in `allowed_models`. |
| `profile.context_cap_tokens` (`32768`) | **Can** | Accepted with direct budgets; refused with the multiplier set | No rule with direct budgets | With multipliers: `_gw_agent_budgets_ok()`. |
| `profile.max_output_tokens` (`16384`) | **Can** | Accepted with direct budgets; refused with the multiplier set | No rule with direct budgets | With multipliers: `_gw_agent_budgets_ok()`. |
| `profile.timeout_seconds` (`10800`) | **Can** | Accepted | No loader rule | None. |
| `profile.allowed_data_classes` | **Can** | Accepted | No loader rule | None. |
| `profile.data_class_map` | **Can** | Accepted | No loader rule | None. |
| `allowed_data_classes` (route level) | **Can**, by another value | Refused | Any non-empty list of unique non-empty strings | Omission: exact key set. |
| `authorization_ref` (Owner issue comment URL) | **Can**, by another value | Refused | Any non-blank string | Omission: exact key set. |
| `budgets.max_turns` (`512`) | **Can**, by another value | Refused | `1` to `1000` | Omission: `_gw_agent_budgets_ok()` key set. |
| `budgets.max_input_tokens` (`262144`) | **Can**, by another value | Refused alone; replaceable by the multiplier set (both token keys) | `1` to `50000000` | `_gw_agent_budgets_ok()`. |
| `budgets.max_output_tokens` (`65536`) | **Can**, by another value | Refused alone; replaceable by the multiplier set (both token keys) | `1` to `5000000` | `_gw_agent_budgets_ok()`. |
| `budgets.max_wall_seconds` (`10800`) | **Can**, by another value | Refused | `1` to `86400` | Omission: `_gw_agent_budgets_ok()` key set. |
| `budgets.max_tool_result_bytes` (`262144`) | **Can**, by another value | Refused | `256` to `1048576` | Omission: `_gw_agent_budgets_ok()` key set. |
| `budgets.max_sent_bytes` (`16777216`) | **Can**, by another value | Refused | `1024` to `536870912` | Omission: `_gw_agent_budgets_ok()` key set. |
| `default_timeout` (`10800`) | **Can** | Only as a pair (then `600` s applies) | Pair rule | **DR** · `_route_timeouts_ok()`. |
| `max_timeout` (`18000`) | **Can** | Only as a pair (then `600` s applies) | Pair rule | **DR** · `_route_timeouts_ok()`. |
| `_GW_AGENT_PAUSED_REF`, `_GW_AGENT_OWNER_REF` | Loader: **Can** (not fields of this file). Dispatch policy: `UNKNOWN` | Not applicable | Not applicable | No loader rule. The inventory reports them as hardcoded in `worker_dispatch.py` · `_parse_policy()`; that file was not read for this note. |

### 9.4 `routes.opencode`

| Field (Owner value) | Answer | Omit | Other value | Refusing rule (**DR** · `load_route_config()` unless named) |
|---|---|---|---|---|
| `executable` (`opencode`) | **Cannot** (while the route is kept) | Refused | Refused | Exact key set; `executable` must equal `"opencode"`. |
| `default_model` (`opencode/deepseek-v4.1-flash-free`) | **Can**, by another value | Refused | Any value passing `_opencode_model_ok()` | Omission: exact key set. |
| `allowed_models` | **Can** | Accepted | Valid list | None. |
| `default_effort` (`high`) | **Can**, by another value | Refused | `low`, `medium` | Omission: exact key set. |
| `default_timeout` (`10800`) | **Can** | Only as a pair (then `600` s applies) | Pair rule | **DR** · `_route_timeouts_ok()`. |
| `max_timeout` (`18000`) | **Can** | Only as a pair (then `600` s applies) | Pair rule | **DR** · `_route_timeouts_ok()`. |
| `max_diff_bytes` (`5242880`) | **Can** | Accepted (`65536` applies) | Integer `1024` to `5242880` | Other values: **BASE** · `max_diff_bytes_ok()`. |
| `max_prompt_bytes` (`5242880`) | **Can** | Accepted (`5242880` applies) | Integer `1` to `5242880` | Other values: **BASE** · `max_prompt_bytes_ok()`. |
| `max_source_file_bytes` (`5242880`) | **Can** | Accepted (`5242880` applies) | Integer `1` to `5242880` | Other values: **BASE** · `max_source_file_bytes_ok()`. |
| `max_source_total_bytes` (`5242880`) | **Can** | Accepted (`5242880` applies) | Integer `1` to `5242880` | Other values: **BASE** · `max_source_total_bytes_ok()`. |

### 9.5 Reviewer and Debug roles

For every row: the whole `roles` object can be omitted for loading (effects in section 5). While `roles` is kept, one role entry cannot be omitted (**DR** · `_role_models()` exact role set). `allowed_models` can be replaced by `default_model`; omitting both is refused by **DR** · `_role_models()`.

| Field (Owner value) | Answer | Other value accepted | Refusing rule for other values |
|---|---|---|---|
| `roles.codex-reviewer.allowed_models` (`["gpt-6.1-sol"]`) | **Can**, by another Codex-family value; a non-Codex value **cannot** | `_codex_role_model_ok()` | **DR** · `_role_models()` |
| `roles.claude-reviewer.allowed_models` (`["claude-sonnet-5-5"]`) | **Can**, by another Claude-family value; a non-Claude value **cannot** | `_claude_role_model_ok()` | **DR** · `_role_models()` |
| `roles.agy-reviewer.allowed_models` (`["claude-sonnet-5-5-medium"]`) | **Can**, by another Claude-family value; a non-Claude value **cannot** | `_claude_role_model_ok()` | **DR** · `_role_models()` |
| `roles.codex-debug.allowed_models` (`["gpt-6.1-sol"]`) | **Can**, by another Codex-family value; a non-Codex value **cannot** | `_codex_role_model_ok()` | **DR** · `_role_models()` |
| `roles.claude-debug.allowed_models` (`["claude-opus-5-5"]`) | **Can**, by another Claude-family value; a non-Claude value **cannot** | `_claude_role_model_ok()` | **DR** · `_role_models()` |
| `roles.<role>.timeout` (absent in the Owner file) | **Can** be absent or present | Integer `1` to `18000` | **DR** · `_role_models()` |

### 9.6 Inventory entries that are not fields of the routes file

| Inventory entry | Loader answer | Note |
|---|---|---|
| `codex-developer`: no value in `developer-routes.json` | **Can** (no such field) | A route key outside the four in section 3 is refused by **DR** · `load_route_config()`. |
| `company-gw`: profile values in `config.yaml` (`UNKNOWN`) | **Can** (not read by this loader) | A `company-gw` route key is refused. `config.py` rules were not read for this note. |
| Owner's local account `config_dir` (`UNKNOWN`) | **Can** (not read by this loader) | User-config rules are in section 7. |
| Live `worker-dispatch.json` state (`UNKNOWN`) | **Can** (not read by this loader) | Dispatch rules are `UNKNOWN` here. |

## 10. Write boundary (`write_boundary.py`)

**WB** holds no rule about the contents of `developer-routes.json`. Facts that touch route entries:

- **WB** · `SandboxExecBoundary.__init__()` takes `denied_dirs` as a constructor argument. **WB** · `SandboxExecBoundary._policy()` accepts each item only as a relative path under the user's home directory, without `..`, `.`, empty parts, `\`, or control characters; otherwise it raises `ValueError('invalid denied directory')`. **BASE** · `run_route()` turns a boundary `prepare()` or `verify()` exception into `BLOCKED_WRITE_ISOLATION` with `blocked_reason` `BOUNDARY_PREPARATION_FAILED`. Which module passes the route's `denied_dirs` value (`.gemini`, `.claude`) to the constructor is `UNKNOWN` (adapter modules not read).
- **WB** · `for_platform()` returns `SandboxExecBoundary` when the platform is `darwin`, else `UnsupportedBoundary`. `UnsupportedBoundary.prepare()` returns an empty prefix and a `None` digest; **BASE** · `run_route()` refuses a non-string digest with `BLOCKED_WRITE_ISOLATION` (`BOUNDARY_PREPARATION_FAILED`). Whether the adapters obtain their boundary through `for_platform()` is `UNKNOWN`.
- **WB** · `SandboxExecBoundary.prepare()` requires `/usr/bin/sandbox-exec` (the default `executable`) to exist and be executable, else `OSError`, reported as `BLOCKED_WRITE_ISOLATION` as above. The module docstring states that Apple deprecates `sandbox-exec` and that a real Mac acceptance run remains required.
- **WB** · `SandboxExecBoundary._policy()` refuses, with `ValueError`, a write path that is a symlink, intersects the Git directory, the Git common directory, or a denied directory, or equals the root; a missing Git pointer; an unreadable common Git directory; and a state path outside the temporary directory, non-private, or intersecting a denied path.
