# A13.5 User-Owned Providers Inventory

Status: factual inventory note for A13.5 (user-owned providers). Docs only. No code change or new file format is proposed.
Source inspection basis: Task source SHA `89a0518e8f42bcd51bd6315c03e8d8376b6510e7`; tracking #2793.
Read-only sources inspected: `docs/design/a13-4-packaging-resources-design.md`, `tools/llmtool/ROADMAP.md`, `tools/llmtool/developer-routes.json`, `tools/llmtool/llmtool/config.py`, `tools/llmtool/llmtool/developer_routes/__init__.py`, `tools/llmtool/llmtool/role_config.py`, and `tools/llmtool/llmtool/worker_dispatch.py`.
Scope rule: facts come only from the read files above; anything not established there is marked `UNKNOWN`. Code references name file and function only, without line anchors.

## 1. Shared configuration and dispatch mechanisms

Across the read files, route configuration, role resolution, provider profiles, and dispatch authorization come from four places:

- **Route and role registry (`tools/llmtool/developer-routes.json`, `tools/llmtool/llmtool/developer_routes/__init__.py`)**:
  - `load_route_config()` reads `developer-routes.json` and validates `routes` (`agy` required; `claude`, `gw-agent`, `opencode` optional) and optional `roles` (`codex-reviewer`, `claude-reviewer`, `agy-reviewer`, `codex-debug`, `claude-debug`).
  - `check_route_model()` and `check_route_model_family()` validate Developer route models via `_ROUTE_MODEL_CHECKS` (`_agy_model_ok()`, `_developer_model_ok()`, `_gw_agent_model_ok()`, `_opencode_model_ok()`) and `model_family()`. For `agy`, `claude`, and `opencode`, `allowed_models` is optional and is not consulted as a membership list (`_optional_listed_models_ok()`). For `gw-agent`, `_allowed_models_ok()` requires `allowed_models` to be `[default_model]`.
  - `check_registry_role_model()` validates Reviewer and Debug models via `_ROLE_MODEL_CHECKS` (`_codex_role_model_ok()`, `_claude_role_model_ok()`). `registry_default_model()` returns `default_model`, else the first item in `allowed_models`.
  - `role_timeout()` returns `roles[role]['timeout']` if present, else `DEFAULT_ROLE_TIMEOUT_SECONDS` (`10800` s). `HARD_TIMEOUT_CAP_SECONDS` (`18000` s per comment) and `resolve_route_timeout()` are imported from `developer_routes/base.py` (whose implementation is `UNKNOWN` in the read files).
- **User-only role and account config (`tools/llmtool/llmtool/role_config.py`)**:
  - `resolve_role()` loads `~/.config/llmtool/config.yaml` via `_load_user()` (`config.py` · `user_config_path()`, `_read_yaml()`, `_apply_user()`).
  - Precedence is `CLI > env (LLMTOOL_ROLE_<ROLE>_* via _env_values()) > user config (roles[role] or LEGACY_ROLE_ALIASES) > repo default (developer-routes.json)`.
  - `validate_role_config()` validates `accounts` (`kind` must be `"claude"` or `"codex"`, `config_dir` validated by `_validate_account_dir()` as an existing private directory owned by the current user) and `roles` (`provider`, `provider_profile`, `account`, `model`, `effort`).
  - `ROUTE_ROLES` maps only `agy-developer`, `claude-developer`, and `gw-agent-developer` to `developer-routes.json` routes. `REGISTRY_ROLES` (checked via `registry_role()`) covers `codex-reviewer`, `claude-reviewer`, `agy-reviewer`, `codex-debug`, and `claude-debug`.
- **Layered YAML config (`tools/llmtool/llmtool/config.py`)**:
  - `resolve_config()`, `resolve_profile_config()`, `_config_view()`, and `api_key()` resolve `providers.<profile>` (`type`, `base_url`, `model`, `timeout_seconds`, `api_key`, `api_key_env`, `provider_options`) and `generation` (`temperature`, `max_tokens`). Project `.llmtool.yaml` (`_apply_project()`) may only override `model` and `timeout_seconds` on an already-defined provider, plus `generation`.
  - `codex_direct_timeout()` reads `codex_direct.timeout_seconds` (`10800` s default, `18000` s max via `validate_codex_direct_timeout()`).
  - `repository_config()` reads `slug`, `dispatch_issue`, and `dispatch_evidence_pr` from `trust.py` · `load_trust()`.
- **Worker dispatch gate (`tools/llmtool/llmtool/worker_dispatch.py`)**:
  - `evaluate()`, `authorize_dispatch()`, and `authorize_task_store_change()` read `worker-dispatch.json` (`_policy_path()`, `_read_policy_file()`, `_parse_policy()`) for every worker key in `WORKERS | DEBUG_WORKERS`.
  - `authorize_task_store_change()` also enforces per-assignment and per-task attempt limits (`MAX_REPAIR_PER_ASSIGNMENT = 1`, `MAX_RECOVERY_PER_ASSIGNMENT = 1`, `MAX_START_RETRIES_PER_TASK = 2`, `MAX_AUDIT_ENTRIES = 64`, `timeout_continuation_max()` defaulting to `1`, and `repair_policy.committed_result_carries_max()` defaulting to `1`).

*(Note: `role_config.py` · `KNOWN_ROLES` also includes `pm`, whose account directory can come from `config.py` · `pm_claude_config_dir()` or `roles.pm`, and `developer_routes/__init__.py` · `remote_test_timeout()` covers EC2 remote tests at `1800` s default / `3600` s cap; neither is a Developer, Reviewer, or Debug route.)*

## 2. Developer routes

### `agy` (`agy-developer`)

- **Identifiers**: route `agy` (`developer-routes.json`), role `agy-developer` (`role_config.py` · `ROUTE_ROLES`, `KNOWN_ROLES`), worker key `agy` (`worker_dispatch.py` · `WORKERS`, `worker_key_for()`).
- **Model**: `role_config.py` · `resolve_role()` (CLI > `LLMTOOL_ROLE_AGY_DEVELOPER_MODEL` env > `config.yaml` `roles.agy-developer.model` > `developer-routes.json` `routes.agy.default_model` via `developer_routes/__init__.py` · `load_route_config()` and `role_config.py` · `_route_entry()`), validated by `developer_routes/__init__.py` · `check_route_model()` (`_agy_model_ok()`, `model_family()`).
- **Account**: `role_config.py` · `validate_role_config()` only allows `accounts.<name>.kind` in `("claude", "codex")` and `roles.<name>.provider` in `("claude", "codex")`. `developer-routes.json` sets `denied_dirs: [".gemini"]` and `state_dirs: {"policy": "private-temp-only"}`, validated by `developer_routes/__init__.py` · `load_route_config()`. How the `agy` adapter authenticates or isolates accounts is `UNKNOWN` in the read files.
- **Timeout**: `developer-routes.json` `routes.agy.default_timeout` and `max_timeout`, validated by `developer_routes/__init__.py` · `load_route_config()` (`_route_timeouts_ok()`), resolved by `resolve_route_timeout()` (implementation in `developer_routes/base.py` is `UNKNOWN` in the read files).
- **Budget**: `developer-routes.json` `routes.agy.max_diff_bytes` and `max_prompt_bytes`, validated by `developer_routes/__init__.py` · `load_route_config()`; attempt caps in `worker_dispatch.py` · `authorize_task_store_change()` (`MAX_REPAIR_PER_ASSIGNMENT`, `MAX_RECOVERY_PER_ASSIGNMENT`, `MAX_AUDIT_ENTRIES`, `timeout_continuation_max()`). Token, turn, or cost budgets: `UNKNOWN` in the read files.
- **Owner-specific values**: `developer-routes.json` sets `executable: "agy"`, `default_model: "gemini-4-hydrogen-medium"`, `allowed_models: ["gemini-4-hydrogen-medium"]`, `default_effort: "medium"`, `default_timeout: 10800`, `max_timeout: 18000`, `max_diff_bytes: 5242880`, `max_prompt_bytes: 5242880`. Live `worker-dispatch.json` state: `UNKNOWN`.
- **New-user inputs**: `agy` executable on `PATH`, provider authentication for `agy` (mechanism `UNKNOWN`), optional model/effort override in `config.yaml` / env / CLI, and a `worker-dispatch.json` entry for `agy`.

### `claude` (`claude-developer`)

- **Identifiers**: route `claude` (`developer-routes.json`), role `claude-developer` (`role_config.py` · `ROUTE_ROLES`, `KNOWN_ROLES`, `ROLE_PROVIDERS`), worker key `claude-developer` (`worker_dispatch.py` · `WORKERS`, `worker_key_for()`).
- **Model**: `role_config.py` · `resolve_role()` (CLI > `LLMTOOL_ROLE_CLAUDE_DEVELOPER_MODEL` env > `config.yaml` `roles.claude-developer.model` > `developer-routes.json` `routes.claude.default_model` via `load_route_config()` and `_route_entry()`), validated by `developer_routes/__init__.py` · `check_route_model()` (`_developer_model_ok()`, `model_family()`).
- **Account**: `role_config.py` · `resolve_role()` resolves `account` (`config.yaml` `accounts.<name>` with `kind: "claude"` and `config_dir`, validated by `validate_role_config()` and `_validate_account_dir()`), overridable by `LLMTOOL_ROLE_CLAUDE_DEVELOPER_ACCOUNT` env or CLI. `developer-routes.json` sets `denied_dirs: [".claude"]` and `state_dirs: {"policy": "private-temp-only"}`, validated by `load_route_config()`.
- **Timeout**: `developer-routes.json` `routes.claude.default_timeout` and `max_timeout`, validated by `developer_routes/__init__.py` · `load_route_config()` (`_route_timeouts_ok()`), resolved by `resolve_route_timeout()` (implementation in `developer_routes/base.py` is `UNKNOWN`).
- **Budget**: `developer-routes.json` `routes.claude.max_diff_bytes` and `max_prompt_bytes`, validated by `load_route_config()`; attempt caps in `worker_dispatch.py` · `authorize_task_store_change()` (`MAX_REPAIR_PER_ASSIGNMENT`, `MAX_RECOVERY_PER_ASSIGNMENT`, `MAX_START_RETRIES_PER_TASK`, `MAX_AUDIT_ENTRIES`, `timeout_continuation_max()`, `repair_policy.committed_result_carries_max()`). Token, turn, or cost budgets: `UNKNOWN` in the read files.
- **Owner-specific values**: `developer-routes.json` sets `executable: "claude"`, `default_model: "claude-opus-5-5"`, `allowed_models: ["claude-opus-5-5"]`, `default_effort: "high"`, `default_timeout: 10800`, `max_timeout: 18000`, `max_diff_bytes: 5242880`, `max_prompt_bytes: 5242880`. Owner's local `config_dir` and `worker-dispatch.json` state: `UNKNOWN`.
- **New-user inputs**: `claude` executable on `PATH`, a `claude` account in `~/.config/llmtool/config.yaml` (`accounts.<name>` with `kind: "claude"` and private `config_dir`) bound to `roles.claude-developer` (or env/CLI), optional model/effort, and a `worker-dispatch.json` entry for `claude-developer`.

### `gw-agent` (`gw-agent-developer`)

- **Identifiers**: route `gw-agent` (`developer-routes.json`), role `gw-agent-developer` (`role_config.py` · `ROUTE_ROLES`, `KNOWN_ROLES`), worker key `gw-agent` (`worker_dispatch.py` · `WORKERS`, `worker_key_for()`; retired alias `company-gw-agent` in `RETIRED_WORKER_ALIASES`).
- **Model**: `role_config.py` · `resolve_role()` (CLI > `LLMTOOL_ROLE_GW_AGENT_DEVELOPER_MODEL` env > `config.yaml` `roles.gw-agent-developer.model` > `developer-routes.json` `routes.gw-agent.default_model` via `load_route_config()` and `_route_entry()`), validated by `developer_routes/__init__.py` · `check_route_model()` (`_gw_agent_model_ok()`, admitting `_GW_AGENT_ROUTING_ALIASES` `{"gw"}` or known-family IDs). `load_route_config()` also enforces `profile.model == default_model` and `allowed_models == [default_model]` (`_allowed_models_ok()`). `worker_dispatch.py` · `_gw_agent_served_model_binding()` records the served model on completion.
- **Account**: `developer-routes.json` `routes.gw-agent.profile.auth_env` (`"GW_AGENT_API_KEY"` or `None`), validated by `developer_routes/__init__.py` · `load_route_config()`. `role_config.py` `accounts` does not support a `gw-agent` kind. How `package_path` (`~/.local/lib/api-agent-gateway`) resolves endpoint URLs or credentials is `UNKNOWN` in the read files.
- **Timeout**: `developer-routes.json` `routes.gw-agent.default_timeout`, `max_timeout`, `profile.timeout_seconds`, and `budgets.max_wall_seconds`, validated by `developer_routes/__init__.py` · `load_route_config()` (`_route_timeouts_ok()`, `_gw_agent_budgets_ok()`).
- **Budget**: `developer-routes.json` `routes.gw-agent.budgets` (`max_turns`, `max_input_tokens` or `max_input_tokens_multiplier`, `max_output_tokens` or `max_output_tokens_multiplier`, `max_wall_seconds`, `max_tool_result_bytes`, `max_sent_bytes`) and `profile` (`context_cap_tokens`, `max_output_tokens`), validated by `developer_routes/__init__.py` · `_gw_agent_budgets_ok()`; attempt caps in `worker_dispatch.py` · `authorize_task_store_change()`.
- **Owner-specific values**: `developer-routes.json` sets `package_path: "~/.local/lib/api-agent-gateway"`, `default_model: "gw"`, `allowed_models: ["gw"]`, `default_effort: "low"`, `profile_name: "llmtool-direct"`, `profile` (`adapter: "openai-chat-tools"`, `auth_env: "GW_AGENT_API_KEY"`, `model: "gw"`, `context_cap_tokens: 32768`, `max_output_tokens: 16384`, `timeout_seconds: 10800`, `allowed_data_classes: ["synthetic", "public_repo"]`, `data_class_map`), `authorization_ref: "https://github.com/davidcatcat/davidcattoolsproject/issues/120#issuecomment-6760670167"`, `budgets` (`max_turns: 512`, `max_input_tokens: 262144`, `max_output_tokens: 65536`, `max_wall_seconds: 10800`, `max_tool_result_bytes: 262144`, `max_sent_bytes: 16777216`), `default_timeout: 10800`, `max_timeout: 18000`. `worker_dispatch.py` · `_parse_policy()` also hardcodes `_GW_AGENT_PAUSED_REF` and `_GW_AGENT_OWNER_REF` to `davidcatcat/davidcattoolsproject/issues/120`.
- **New-user inputs**: gateway package at `package_path` (or `PAUSED` in `worker-dispatch.json`), `GW_AGENT_API_KEY` env var when `auth_env` is set, user-owned `profile`/`budgets`/`allowed_data_classes`/`authorization_ref` in `developer-routes.json`, and a `worker-dispatch.json` entry (currently constrained by `_parse_policy()`).

### `opencode` (`opencode-developer`)

- **Identifiers**: route `opencode` (`developer-routes.json`), role `opencode-developer` (`role_config.py` · `KNOWN_ROLES`; profile name `"opencode-developer"` in `config.py` · `_validate_provider()`), worker key `opencode-developer` (`worker_dispatch.py` · `WORKERS`, `worker_key_for()`). Not in `role_config.py` · `ROUTE_ROLES`.
- **Model**: `developer-routes.json` `routes.opencode.default_model` via `developer_routes/__init__.py` · `load_route_config()`, validated by `check_route_model()` (`_opencode_model_ok()`, requiring `provider/model[#variant]`). `config.py` · `resolve_profile_config()` / `resolve_config()` can also resolve `providers.opencode-developer.model` in `config.yaml`; how the OpenCode runner combines `config.py` and `developer-routes.json` is `UNKNOWN` in the read files.
- **Account**: `config.py` · `resolve_profile_config()` / `api_key()` supports `api_key` or `api_key_env` on a `config.yaml` provider profile (such as `opencode-developer`). `role_config.py` `accounts` does not support an `opencode` kind. Whether the `opencode` CLI uses additional local credentials is `UNKNOWN` in the read files.
- **Timeout**: `developer-routes.json` `routes.opencode.default_timeout` and `max_timeout`, validated by `developer_routes/__init__.py` · `load_route_config()` (`_route_timeouts_ok()`), and `config.py` · `_validate_provider()` (`timeout_seconds`, default `120` s, max `MAX_TIMEOUT_SECONDS = 18000.0`). Which takes precedence at runtime is `UNKNOWN` in the read files.
- **Budget**: `developer-routes.json` `routes.opencode` sets `max_diff_bytes`, `max_prompt_bytes`, `max_source_file_bytes`, and `max_source_total_bytes`, validated by `load_route_config()`. `config.py` · `_validate_provider()` notes `provider_options.steps` on profile `"opencode-developer"` is consumed by the OpenCode direct Developer route, and `generation.max_tokens` (default `2000`) is validated by `_validate()`. Attempt caps come from `worker_dispatch.py` · `authorize_task_store_change()`.
- **Owner-specific values**: `developer-routes.json` sets `executable: "opencode"`, `default_model: "opencode/deepseek-v4.1-flash-free"`, `allowed_models: ["opencode/deepseek-v4.1-flash-free"]`, `default_effort: "high"`, `default_timeout: 10800`, `max_timeout: 18000`, `max_diff_bytes: 5242880`, `max_prompt_bytes: 5242880`, `max_source_file_bytes: 5242880`, `max_source_total_bytes: 5242880`.
- **New-user inputs**: `opencode` executable on `PATH`, OpenCode provider credentials/profile (such as `providers.opencode-developer` in `config.yaml` or OpenCode CLI auth), `provider/model` selection, optional `steps`/timeout, and a `worker-dispatch.json` entry for `opencode-developer`.

### `codex-developer`

- **Identifiers**: worker key `codex-developer` (`worker_dispatch.py` · `WORKERS`, `worker_key_for()` for `provider_profile == 'codex'`), role `codex-developer` (`role_config.py` · `KNOWN_ROLES`, `ROLE_PROVIDERS`). Not in `developer-routes.json` `routes` and not in `role_config.py` · `ROUTE_ROLES`.
- **Model**: `role_config.py` · `resolve_role()` reads CLI > `LLMTOOL_ROLE_CODEX_DEVELOPER_MODEL` env > `config.yaml` `roles.codex-developer.model` (no `developer-routes.json` default or `check_role_model()` check).
- **Account**: `role_config.py` · `resolve_role()` resolves `account` (`config.yaml` `accounts.<name>` with `kind: "codex"` and `config_dir`, validated by `validate_role_config()` and `_validate_account_dir()`), overridable by env/CLI.
- **Timeout**: `config.py` · `codex_direct_timeout()` reads `config.yaml` `codex_direct.timeout_seconds` (`CODEX_DIRECT_DEFAULT_TIMEOUT_SECONDS = 10800` default, `CODEX_DIRECT_MAX_TIMEOUT_SECONDS = 18000` max via `validate_codex_direct_timeout()`).
- **Budget**: `worker_dispatch.py` · `authorize_task_store_change()` enforces `MAX_REPAIR_PER_ASSIGNMENT`, `MAX_RECOVERY_PER_ASSIGNMENT`, `MAX_AUDIT_ENTRIES`, and `timeout_continuation_max()` (default `1`). Token, turn, or cost budgets: `UNKNOWN` in the read files.
- **Owner-specific values**: none in `developer-routes.json` (no entry); `worker-dispatch.json` state and local `config.yaml` values are `UNKNOWN` in the read files.
- **New-user inputs**: Codex CLI, a `codex` account (`accounts.<name>` with `kind: "codex"` and private `config_dir`) in `config.yaml`, `roles.codex-developer.model` (or env/CLI), optional `codex_direct.timeout_seconds`, and a `worker-dispatch.json` entry (or `PAUSED` if retired).

### `company-gw`

- **Identifiers**: worker key `company-gw` (`worker_dispatch.py` · `WORKERS`, `worker_key_for()` for `provider_profile == 'company-gw'`; `_PROVIDER_TYPES['company-gw'] == 'openai-compatible'`). Not in `developer-routes.json` or `role_config.py` · `KNOWN_ROLES`.
- **Model**: `config.py` · `resolve_config()` / `resolve_profile_config()` (`providers.<name>.model`, `LLMTOOL_MODEL` env, CLI `model`). Whether any additional module constrains `company-gw` models is `UNKNOWN` in the read files.
- **Account**: `config.py` · `resolve_config()` / `resolve_profile_config()` / `api_key()` (`providers.<name>.base_url`, `api_key` or `api_key_env`).
- **Timeout**: `config.py` · `_validate_provider()` (`providers.<name>.timeout_seconds`, default `120` s, max `MAX_TIMEOUT_SECONDS = 18000.0`, `LLMTOOL_TIMEOUT` env, CLI `timeout`).
- **Budget**: `config.py` · `_validate()` (`generation.max_tokens`, default `2000`, `LLMTOOL_MAX_TOKENS` env, CLI `max_tokens`); attempt caps in `worker_dispatch.py` · `authorize_task_store_change()`.
- **Owner-specific values**: `ROADMAP.md` notes company LLM is Owner infrastructure not required for A13.5; exact profile values in `config.yaml` and `worker-dispatch.json` state are `UNKNOWN` in the read files.
- **New-user inputs**: if used as an `openai-compatible` provider profile in `config.yaml`, `base_url`, `model`, `api_key` or `api_key_env`, optional `timeout_seconds` / `max_tokens`, and a `worker-dispatch.json` entry (or `PAUSED` if unused).

## 3. Reviewer routes

### `codex-reviewer`

- **Identifiers**: role `codex-reviewer` (`developer-routes.json` `roles`, `developer_routes/__init__.py` · `REGISTRY_ROLES`, `role_config.py` · `KNOWN_ROLES`, `ROLE_PROVIDERS`), worker key `codex-reviewer` (`worker_dispatch.py` · `WORKERS`).
- **Model**: `role_config.py` · `resolve_role()` (CLI > `LLMTOOL_ROLE_CODEX_REVIEWER_MODEL` env > `config.yaml` `roles.codex-reviewer.model` > `developer-routes.json` `roles.codex-reviewer` via `_registry_default()` and `developer_routes/__init__.py` · `registry_default_model()`), validated by `role_config.py` · `check_registry_model()` -> `developer_routes/__init__.py` · `check_registry_role_model()` (`_codex_role_model_ok()`).
- **Account**: `role_config.py` · `resolve_role()` resolves `account` (`config.yaml` `accounts.<name>` with `kind: "codex"` and `config_dir`, validated by `validate_role_config()` and `_validate_account_dir()`), overridable by env/CLI.
- **Timeout**: `developer_routes/__init__.py` · `role_timeout()` returns `roles['codex-reviewer']['timeout']` from `developer-routes.json` if set, else `DEFAULT_ROLE_TIMEOUT_SECONDS` (`10800` s; max `HARD_TIMEOUT_CAP_SECONDS`, `18000` s).
- **Budget**: `worker_dispatch.py` · `authorize_dispatch()` / `authorize_task_store_change()` (`MAX_AUDIT_ENTRIES`, `timeout_continuation_max()`). Token, turn, or cost budgets: `UNKNOWN` in the read files.
- **Owner-specific values**: `developer-routes.json` sets `roles.codex-reviewer.allowed_models: ["gpt-6.1-sol"]` (no `timeout` key, so `10800` s default applies). `worker-dispatch.json` state: `UNKNOWN`.
- **New-user inputs**: Codex CLI, a `codex` account (`accounts.<name>` with `kind: "codex"` and private `config_dir`) in `config.yaml`, optional Codex-family model override, and a `worker-dispatch.json` entry for `codex-reviewer`.

### `claude-reviewer`

- **Identifiers**: role `claude-reviewer` (`developer-routes.json` `roles`, `developer_routes/__init__.py` · `REGISTRY_ROLES`, `role_config.py` · `KNOWN_ROLES`, `ROLE_PROVIDERS`; legacy alias `reviewer` in `LEGACY_ROLE_ALIASES`), worker key `claude-reviewer` (`worker_dispatch.py` · `WORKERS`, `worker_key_for()`).
- **Model**: `role_config.py` · `resolve_role()` (CLI > env > `config.yaml` `roles.claude-reviewer.model` or `roles.reviewer.model` > `developer-routes.json` `roles.claude-reviewer` via `_registry_default()` and `registry_default_model()`), validated by `check_registry_model()` -> `check_registry_role_model()` (`_claude_role_model_ok()`).
- **Account**: `role_config.py` · `resolve_role()` resolves `account` (`config.yaml` `accounts.<name>` with `kind: "claude"` and `config_dir`, validated by `validate_role_config()`, `_check_alias_provider()`, and `_validate_account_dir()`), overridable by env/CLI.
- **Timeout**: `developer_routes/__init__.py` · `role_timeout()` returns `roles['claude-reviewer']['timeout']` from `developer-routes.json` if set, else `DEFAULT_ROLE_TIMEOUT_SECONDS` (`10800` s).
- **Budget**: `worker_dispatch.py` · `authorize_dispatch()` / `authorize_task_store_change()` (`MAX_AUDIT_ENTRIES`, `timeout_continuation_max()`, `REVIEWER_HANDOFF`/`REVIEWER_RETRY` audit). Token, turn, or cost budgets: `UNKNOWN` in the read files.
- **Owner-specific values**: `developer-routes.json` sets `roles.claude-reviewer.allowed_models: ["claude-sonnet-5-5"]` (no `timeout` key, so `10800` s default applies). `worker-dispatch.json` state: `UNKNOWN`.
- **New-user inputs**: `claude` CLI, a `claude` account (`accounts.<name>` with `kind: "claude"` and private `config_dir`) in `config.yaml`, optional Claude-family model override, and a `worker-dispatch.json` entry for `claude-reviewer`.

### `agy-reviewer`

- **Identifiers**: role `agy-reviewer` (`developer-routes.json` `roles`, `developer_routes/__init__.py` · `REGISTRY_ROLES`, `role_config.py` · `KNOWN_ROLES`), worker key `agy-reviewer` (`worker_dispatch.py` · `WORKERS`). Not in `role_config.py` · `ROLE_PROVIDERS`.
- **Model**: `role_config.py` · `resolve_role()` (CLI > env > `config.yaml` `roles.agy-reviewer.model` > `developer-routes.json` `roles.agy-reviewer` via `_registry_default()` and `registry_default_model()`), validated by `check_registry_model()` -> `check_registry_role_model()` (`_claude_role_model_ok()` — requires a Claude-family model).
- **Account**: `role_config.py` · `validate_role_config()` only allows `accounts.<name>.kind` in `("claude", "codex")`. How `agy-reviewer` authenticates or isolates accounts is `UNKNOWN` in the read files.
- **Timeout**: `developer_routes/__init__.py` · `role_timeout()` returns `roles['agy-reviewer']['timeout']` from `developer-routes.json` if set, else `DEFAULT_ROLE_TIMEOUT_SECONDS` (`10800` s).
- **Budget**: `worker_dispatch.py` · `authorize_dispatch()` / `authorize_task_store_change()` (`MAX_AUDIT_ENTRIES`, `timeout_continuation_max()`). Token, turn, or cost budgets: `UNKNOWN` in the read files.
- **Owner-specific values**: `developer-routes.json` sets `roles.agy-reviewer.allowed_models: ["claude-sonnet-5-5-medium"]` (no `timeout` key, so `10800` s default applies). `worker-dispatch.json` state: `UNKNOWN`.
- **New-user inputs**: `agy` CLI and provider auth (mechanism `UNKNOWN`), optional Claude-family model override, and a `worker-dispatch.json` entry for `agy-reviewer`.

## 4. Debug routes

### `codex-debug`

- **Identifiers**: role `codex-debug` (`developer-routes.json` `roles`, `developer_routes/__init__.py` · `REGISTRY_ROLES`, `role_config.py` · `KNOWN_ROLES`, `ROLE_PROVIDERS`), worker key `codex-debug` (`worker_dispatch.py` · `DEBUG_WORKERS`).
- **Model**: `role_config.py` · `resolve_role()` (CLI > env > `config.yaml` `roles.codex-debug.model` > `developer-routes.json` `roles.codex-debug` via `_registry_default()` and `registry_default_model()`), validated by `check_registry_model()` -> `check_registry_role_model()` (`_codex_role_model_ok()`).
- **Account**: `role_config.py` · `resolve_role()` resolves `account` (`config.yaml` `accounts.<name>` with `kind: "codex"` and `config_dir`, validated by `validate_role_config()` and `_validate_account_dir()`), overridable by env/CLI.
- **Timeout**: `developer_routes/__init__.py` · `role_timeout()` returns `roles['codex-debug']['timeout']` from `developer-routes.json` if set, else `DEFAULT_ROLE_TIMEOUT_SECONDS` (`10800` s).
- **Budget**: `worker_dispatch.py` · `authorize_dispatch()` / `authorize_task_store_change()` (`MAX_AUDIT_ENTRIES`, `timeout_continuation_max()`). Debug-specific turn, token, or per-task caps (such as in `high_debug.py`): `UNKNOWN` in the read files.
- **Owner-specific values**: `developer-routes.json` sets `roles.codex-debug.allowed_models: ["gpt-6.1-sol"]` (no `timeout` key, so `10800` s default applies). `worker-dispatch.json` state: `UNKNOWN`.
- **New-user inputs**: Codex CLI, a `codex` account (`accounts.<name>` with `kind: "codex"` and private `config_dir`) in `config.yaml`, optional Codex-family model override, and a `worker-dispatch.json` entry for `codex-debug`.

### `claude-debug`

- **Identifiers**: role `claude-debug` (`developer-routes.json` `roles`, `developer_routes/__init__.py` · `REGISTRY_ROLES`, `role_config.py` · `KNOWN_ROLES`, `ROLE_PROVIDERS`), worker key `claude-debug` (`worker_dispatch.py` · `DEBUG_WORKERS`).
- **Model**: `role_config.py` · `resolve_role()` (CLI > env > `config.yaml` `roles.claude-debug.model` > `developer-routes.json` `roles.claude-debug` via `_registry_default()` and `registry_default_model()`), validated by `check_registry_model()` -> `check_registry_role_model()` (`_claude_role_model_ok()`).
- **Account**: `role_config.py` · `resolve_role()` resolves `account` (`config.yaml` `accounts.<name>` with `kind: "claude"` and `config_dir`, validated by `validate_role_config()` and `_validate_account_dir()`), overridable by env/CLI.
- **Timeout**: `developer_routes/__init__.py` · `role_timeout()` returns `roles['claude-debug']['timeout']` from `developer-routes.json` if set, else `DEFAULT_ROLE_TIMEOUT_SECONDS` (`10800` s).
- **Budget**: `worker_dispatch.py` · `authorize_dispatch()` / `authorize_task_store_change()` (`MAX_AUDIT_ENTRIES`, `timeout_continuation_max()`). Debug-specific turn, token, or per-task caps: `UNKNOWN` in the read files.
- **Owner-specific values**: `developer-routes.json` sets `roles.claude-debug.allowed_models: ["claude-opus-5-5"]` (no `timeout` key, so `10800` s default applies). `worker-dispatch.json` state: `UNKNOWN`.
- **New-user inputs**: `claude` CLI, a `claude` account (`accounts.<name>` with `kind: "claude"` and private `config_dir`) in `config.yaml`, optional Claude-family model override, and a `worker-dispatch.json` entry for `claude-debug`.

## 5. Open questions for user-owned providers

- Open: how should `developer-routes.json` be split or overridden for independent users so that Owner-specific values (such as `gw-agent` `package_path`, `authorization_ref`, `profile_name`, `allowed_data_classes`, and default models in `routes` and `roles`) are not baked into the distributed defaults? (Related to the `a13-4-packaging-resources-design.md` open question on `developer-routes.json`.)
- Open: `worker_dispatch.py` · `_parse_policy()` hardcodes `_GW_AGENT_PAUSED_REF` and `_GW_AGENT_OWNER_REF` to `davidcatcat/davidcattoolsproject/issues/120`, and `developer_routes/__init__.py` · `load_route_config()` requires `gw-agent` `auth_env` to be `None` or `'GW_AGENT_API_KEY'` with non-empty `package_path` and `authorization_ref`. How should a new user configure or pause `gw-agent` (or another gateway-backed Developer route) in their own repository?
- Open: `worker_dispatch.py` · `_parse_policy()` requires `decided_by == 'Owner'` and `evidence` matching `repository_config()` (`issues/<dispatch_issue>` or `pull/<dispatch_evidence_pr>`). How should an independent user's local dispatch policy decisions and evidence references be initialized and validated?
- Open: `role_config.py` · `validate_role_config()` restricts `accounts.<name>.kind` and `roles.<name>.provider` to `"claude"` and `"codex"`. How should a new user configure and isolate accounts/credentials for `agy`, `agy-reviewer`, and `opencode-developer`?
- Open: `opencode` appears in `developer-routes.json` (`routes.opencode`), `worker_dispatch.py` (`opencode-developer`), and `config.py` · `_validate_provider()` (`opencode-developer` profile with `provider_options.steps`), while `opencode-developer` is not in `role_config.py` · `ROUTE_ROLES`. Which source is authoritative for a new user's OpenCode model, credentials, timeout, and step budget?
- Open: `developer-routes.json` `roles` defines `codex-reviewer`, `claude-reviewer`, and `agy-reviewer` (which requires a Claude-family model). If a new user only configures one provider family or uses a non-Claude/non-Codex provider, how should independent cross-family formal review be configured?
- Open: adapter-level timeout, account, and budget behaviour in modules outside the read set (`developer_routes/base.py`, `agy.py`, `claude.py`, `opencode_direct_developer.py`, `review_dispatch.py`, `high_debug.py`) is `UNKNOWN` here; should a follow-up inventory inspect those files before A13.5 implementation?
