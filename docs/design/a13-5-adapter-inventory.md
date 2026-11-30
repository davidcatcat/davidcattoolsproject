# A13.5 Adapter-Level Inventory

Status: factual inventory note for A13.5 (user-owned providers), complementing [a13-5-provider-inventory.md](a13-5-provider-inventory.md). Docs only. No proposal or code change is made.
Source inspection basis: Task source SHA `b1f3f1585fb9505f481f867c6e21adfbcf918ce6`; tracking #2793.
Read-only sources inspected: `docs/design/a13-5-provider-inventory.md`, `tools/llmtool/llmtool/developer_routes/agy.py`, `tools/llmtool/llmtool/developer_routes/base.py`, `tools/llmtool/llmtool/developer_routes/claude.py`, `tools/llmtool/llmtool/developer_routes/gw_agent.py`, `tools/llmtool/llmtool/gw_agent_callsite.py`, `tools/llmtool/llmtool/high_debug.py`, `tools/llmtool/llmtool/opencode_direct_developer.py`, `tools/llmtool/llmtool/review_dispatch.py`, and `tools/llmtool/llmtool/role_config.py`.
Scope rule: facts come only from the read files above; anything not established there is marked `UNKNOWN`. For `review_dispatch.py` and `high_debug.py`, only route, timeout, account, and budget handling is in scope. Code references name file and function only, without line anchors.

## 1. Shared Adapter Contract and Role Resolution

### `developer_routes/base.py` (`DeveloperRoute`, `run_route()`)

Shared by `AgyRoute`, `ClaudeRoute`, and `GwAgentRoute` (not used by `opencode_direct_developer.py`):

- **Timeout**: `DeveloperRoute.validate_request()` calls `resolve_route_timeout()`, which calls `_route_timeout_limits()` to read `routes.<route>.default_timeout` and `max_timeout` from `developer-routes.json` (`load_route_config()`). If a registered route entry omits both timeout keys (or an unregistered `DeveloperRoute` is used), it falls back to `DEFAULT_TIMEOUT_SECONDS` (`600` s) and `MAX_TIMEOUT_SECONDS` (`600` s). Hard ceiling is `HARD_TIMEOUT_CAP_SECONDS` (`18000` s). `_default_runner()` enforces the timeout with `CLIProcessLifecycle('direct-developer-route', deadline=deadline + 5)`.
  - Refusal codes: `TIMEOUT_INVALID` (non-int or `< 1`), `TIMEOUT_OVER_HARD_CAP` (`> 18000`), `TIMEOUT_OVER_ROUTE_MAX` (`> max_timeout`), `ROUTE_CONFIG_INVALID` (bad/missing route entry or limits); `validate_request()` wraps these into `<ROUTE>_REQUEST_INVALID` with `facts={'timeout_refusal': exc.code}`. Runtime expiration in `run_route()` raises `<ROUTE>_TIMEOUT`.
- **Dispatch gate**: `run_route()` calls `gate()`. A non-callable `gate`, exception, or non-allowed decision raises `<ROUTE>_DISPATCH_DENIED` (`blocked_reason='OWNER_DISPATCH_DENIED'`).
- **Budget and byte bounds**:
  - `MAX_STDOUT_BYTES = 5 * 1024 * 1024`, `MAX_STDERR_BYTES = 64 * 1024` enforced in `_default_runner()` (`ROUTE_OUTPUT_TOO_LARGE`) and `run_route()` (`<ROUTE>_RUNNER_RESULT_INVALID`).
  - `HARD_MAX_BYTE_BOUND = 5 * 1024 * 1024` enforced on `log_path` in `run_route()` (`<ROUTE>_MODEL_UNVERIFIED`).
  - `resolve_route_max_diff_bytes()` reads `routes.<route>.max_diff_bytes` (default `DEFAULT_MAX_DIFF_BYTES = 65536`, min `MIN_MAX_DIFF_BYTES = 1024`, ceiling `HARD_MAX_BYTE_BOUND`).
  - `resolve_route_max_task_paths()` reads `routes.<route>.max_task_paths` (default/ceiling `DEFAULT_MAX_TASK_PATHS = HARD_MAX_TASK_PATHS = 1024`).
  - `resolve_route_max_prompt_bytes()` reads `routes.<route>.max_prompt_bytes` (or `route.config['max_prompt_bytes']`), defaulting to `DEFAULT_ROUTE_MAX_PROMPT_BYTES` (`5 * 1024 * 1024` for `claude`, `agy`, `opencode`).
  - `resolve_route_max_source_file_bytes()` and `resolve_route_max_source_total_bytes()` read `routes.<route>.max_source_file_bytes` / `max_source_total_bytes`, defaulting to `5 * 1024 * 1024` for `opencode`.
  - Invalid/unknown route config in any of those resolvers raises `RouteError('ROUTE_CONFIG_INVALID')`.
- **Request, D6, boundary, and verification refusals**: `<ROUTE>_REQUEST_INVALID`, `WORKFLOW_GRANT_REFUSED`, `<ROUTE>_D6_BINDING_INVALID`, `<ROUTE>_GIT_STATE_CHANGED_<LABEL>`, `BLOCKED_WRITE_ISOLATION`, `<ROUTE>_RUNNER_FAILED`, `<ROUTE>_COLLECT_FAILED`, `<ROUTE>_OUTPUT_INVALID`, `<ROUTE>_WRITE_SCOPE_VIOLATION`, `<ROUTE>_QUOTA_EXHAUSTED`, `<ROUTE>_MODEL_UNVERIFIED`, `<ROUTE>_MODEL_MISMATCH`, `<ROUTE>_INTERRUPTED`, `<ROUTE>_EXIT_NONZERO`, `<ROUTE>_DELIVERY_CALLBACK_FAILED`.

### `role_config.py` (`resolve_role()`)

- **Precedence**: `CLI > env (LLMTOOL_ROLE_<ROLE>_* via _env_values()) > user config (~/.config/llmtool/config.yaml roles[role] or LEGACY_ROLE_ALIASES {'reviewer': 'claude-reviewer'}) > repo default (developer-routes.json)`.
- **Developer routes (`ROUTE_ROLES`)**: maps only `agy-developer -> agy`, `claude-developer -> claude`, and `gw-agent-developer -> gw-agent`. Reads `default_model` and `default_effort` via `_route_entry()` and validates via `check_role_model()`.
- **Reviewer and Debug roles (`REGISTRY_ROLES`)**: `registry_role()` covers `codex-reviewer`, `claude-reviewer`, `agy-reviewer`, `codex-debug`, `claude-debug`. Reads default model via `_registry_default()` and validates via `check_registry_model()`.
- **Accounts**: `validate_role_config()` only accepts `accounts.<name>.kind` in `("claude", "codex")` with `config_dir`, and `roles.<name>.provider` in `("claude", "codex")`. `_validate_account_dir()` requires `config_dir` to be an existing private directory owned by the current user without group/world write bits.
- **Refusal codes**: `ROLE_CONFIG_INVALID`, `ROLE_CONFIG_ROLE_INVALID`, `ROLE_ACCOUNT_DIR_INVALID`, `ROLE_CONFIG_ALIAS_CONFLICT`, `ROLE_ALIAS_PROVIDER_MISMATCH`, `ROLE_CONFIG_OVERRIDE_INVALID`, `ROUTE_CONFIG_INVALID`, `ROUTE_CONFIG_UNAVAILABLE`, `ROLE_MODEL_NOT_ALLOWED`.

## 2. Developer Adapters

### `agy` (`developer_routes/agy.py` · `AgyRoute`)

- **Route / worker**: `name = 'agy'`, `worker_key = 'agy'`, `family = 'agy'`.
- **Dispatch gate**: `owner_assignment_gate()` calls `worker_dispatch.evaluate('agy', owner_ref, task_id)` (`worker-dispatch.json`), accepting `OWNER_POLICY_ALLOWED` or `OWNER_ASSIGNMENT_MATCHED`; `base.py · run_route()` refuses with `AGY_DISPATCH_DENIED`.
- **Timeout**: `base.py · DeveloperRoute.validate_request()` -> `resolve_route_timeout(self, requested)` reads `developer-routes.json` `routes.agy.default_timeout` / `max_timeout` (fallback `600` s, hard cap `18000` s). `AgyRoute.build_argv()` passes `--print-timeout 0` to `agy` so `_default_runner()` owns the timeout.
  - Refusal codes: `AGY_REQUEST_INVALID` (with `timeout_refusal`), `AGY_TIMEOUT`.
- **Account / credential**: `AgyRoute.build_env()` forwards `PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `AGY_HOME`, `SSL_CERT_FILE`, `SSL_CERT_DIR` from `os.environ`, sets `TMPDIR` to `tmpdir`, and applies `github_identity.ai_github_env(env, home)`. It does not read `role_config.py` `accounts` or `CLAUDE_CONFIG_DIR`. How the `agy` CLI authenticates internally (under `AGY_HOME` or `HOME`) is `UNKNOWN` in the read files.
  - Refusal codes: `AGY_ENV_INVALID` if `HOME`, `AGY_HOME`, `SSL_CERT_FILE`, or `SSL_CERT_DIR` is non-absolute or contains control characters.
- **Model & effort**: `AgyRoute.validate_profile()` accepts `model` matching `_MODEL` and `effort` matching `_EFFORT` (`minimal|low|medium|high`), supplied in `request` (resolved per `a13-5-provider-inventory.md` via `role_config.py · resolve_role()`). `AgyRoute.verified_model()` extracts `model_resolver...Resolving model <name>` from `log_text` (`--log-file`).
  - Refusal codes: `AGY_PROFILE_INVALID`, `AGY_MODEL_UNVERIFIED` (missing log/match or log `> 5 MiB`), `AGY_MODEL_MISMATCH`.
- **Budget & step limits**:
  - Prompt bytes: `AgyRoute.validate_request()` -> `base.py · resolve_route_max_prompt_bytes(self)` (default `MAX_PROMPT_BYTES = 5 * 1024 * 1024`, or `routes.agy.max_prompt_bytes`).
  - Reply/stdout/stderr/diff/paths: `base.py` `MAX_STDOUT_BYTES` (`5 MiB`), `MAX_STDERR_BYTES` (`64 KiB`), `resolve_route_max_diff_bytes()`, `resolve_route_max_task_paths()` (`1024`); `AgyRoute.parse_output()` truncates `summary` to `64 * 1024` chars.
  - Token, turn, or step limits: none enforced by `AgyRoute` (`UNKNOWN` in the read files; `parse_output()` only forwards `usage` ints if present).
  - Quota: `quota_exhausted()` checks `status`, `error`, and `stderr` for `quota|RESOURCE_EXHAUSTED|rate\s*limit` (`AGY_QUOTA_EXHAUSTED` in `run_route()`).
  - Config/request refusals: `AGY_CONFIG_INVALID` (missing `config['executable']`), `AGY_REQUEST_INVALID` (missing/bad `prompt`, `log_path`, or `executable`), `AGY_OUTPUT_INVALID`.
- **Owner-specific values**: per `a13-5-provider-inventory.md`, `developer-routes.json` sets `executable: "agy"`, `default_model: "gemini-4-hydrogen-medium"`, `allowed_models: ["gemini-4-hydrogen-medium"]`, `default_effort: "medium"`, `default_timeout: 10800`, `max_timeout: 18000`, `max_diff_bytes: 5242880`, `max_prompt_bytes: 5242880`. `agy.py` contains no Owner-specific constants.

### `claude` (`developer_routes/claude.py` · `ClaudeRoute`)

- **Route / worker**: `name = 'claude'`, `worker_key = 'claude-developer'`, `family = 'claude'`.
- **Dispatch gate**: enforced via `gate` passed to `base.py · run_route()` (`CLAUDE_DISPATCH_DENIED` on refusal; `worker-dispatch.json` key `claude-developer` per `a13-5-provider-inventory.md`).
- **Timeout**: `base.py · DeveloperRoute.validate_request()` -> `resolve_route_timeout(self, requested)` reads `developer-routes.json` `routes.claude.default_timeout` / `max_timeout` (fallback `600` s, hard cap `18000` s).
  - Refusal codes: `CLAUDE_REQUEST_INVALID` (with `timeout_refusal`), `CLAUDE_TIMEOUT`.
- **Account / credential**: `ClaudeRoute.validate_request()` checks optional `self.config['config_dir']` is an absolute `str`. `ClaudeRoute.build_env()` sets `CLAUDE_CONFIG_DIR = self.config['config_dir']` when present, forwards `PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `NODE_EXTRA_CA_CERTS` from `os.environ`, sets `TMPDIR`, and applies `github_identity.ai_github_env(env, home)`. At role resolution (`role_config.py · resolve_role()`), `config_dir` comes from `config.yaml` `accounts.<name>.config_dir` (`kind: "claude"`). If `config_dir` is omitted from `self.config`, `CLAUDE_CONFIG_DIR` is unset (CLI falls back to `HOME`).
  - Refusal codes: `CLAUDE_CONFIG_INVALID`, `CLAUDE_ENV_INVALID`, `ROLE_ACCOUNT_DIR_INVALID`.
- **Model & effort**: `ClaudeRoute.validate_profile()` validates `model` against `_MODEL` (rejecting `://` and `..`) and `effort` against `_EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')`. `ClaudeRoute.verified_model()` reads `modelUsage` (`outputTokens > 0`) from parsed JSON stdout.
  - Refusal codes: `CLAUDE_PROFILE_INVALID`, `CLAUDE_MODEL_UNVERIFIED`, `CLAUDE_MODEL_MISMATCH`.
- **Budget & step limits**:
  - Prompt bytes: `ClaudeRoute.validate_request()` -> `resolve_route_max_prompt_bytes(self)` (default `MAX_PROMPT_BYTES = 5 * 1024 * 1024`).
  - Turns / budget / duration: `ClaudeRoute.build_argv()` does not pass `--max-turns` or `--max-budget-usd` flags. `cli_run_fields()` bounds parsed `num_turns <= CLI_MAX_TURNS` (`1_000_000`) and `duration_ms <= CLI_MAX_DURATION_MS` (`86_400_000`) and maps `error_max_turns` / `error_max_budget_usd` in `CLI_SUBTYPES`. `parse_output()` truncates `summary` to `4000` chars.
  - Quota & status: `validate_status()` raises `CLAUDE_QUOTA_EXHAUSTED` on `_quota_fallback()` or `CLAUDE_STATUS_FAILED`; `quota_exhausted()` checks `api_error_status == 429` or `_QUOTA` regex in `result` or `stderr` (`CLAUDE_QUOTA_EXHAUSTED`).
  - Output/config refusals: `CLAUDE_CONFIG_INVALID` (missing `config['executable']` or non-abs `config_dir`), `CLAUDE_OUTPUT_INVALID`.
- **Owner-specific values**: per `a13-5-provider-inventory.md`, `developer-routes.json` sets `executable: "claude"`, `default_model: "claude-opus-5-5"`, `allowed_models: ["claude-opus-5-5"]`, `default_effort: "high"`, `default_timeout: 10800`, `max_timeout: 18000`, `max_diff_bytes: 5242880`, `max_prompt_bytes: 5242880`. `claude.py` contains no Owner-specific constants.

### `gw-agent` (`developer_routes/gw_agent.py` · `GwAgentRoute`, `gw_agent_callsite.py` · `SessionCallSite`)

- **Route / worker**: `name = 'gw_agent'`, `worker_key = 'gw'` (note: `worker-dispatch.json` key is `gw-agent` per `a13-5-provider-inventory.md`), `family = 'api-agent-gateway'`.
- **Dispatch gate**: enforced via `gate` passed to `base.py · run_route()` (`GW_AGENT_DISPATCH_DENIED`).
- **Timeout**: `base.py · DeveloperRoute.validate_request()` -> `resolve_route_timeout(self, requested)` reads `developer-routes.json` `routes.gw-agent.default_timeout` / `max_timeout` (fallback `600` s, hard cap `18000` s). In addition, `GwAgentRoute.validate_request()` requires `task['budgets']['max_wall_seconds']` in `(1, 86_400)` (`_GATEWAY_BUDGETS`), which is written into `task.json` for the gateway process. `profile.timeout_seconds` is also carried in `self.profile` (not separately validated in `GwAgentRoute.__init__()`).
  - Refusal codes: `GW_AGENT_REQUEST_INVALID` (with `timeout_refusal`), `GW_AGENT_TIMEOUT`, `GW_AGENT_TASK_BUDGET_MAX_WALL_SECONDS_INVALID`.
- **Account / credential & gateway package**:
  - `GwAgentRoute.__init__()` reads `package_path`, `profile_name`, `authorization_ref`, `profile` (`adapter == 'openai-chat-tools'`, `auth_env in (None, 'GW_AGENT_API_KEY')`, `base_url` http/https without userinfo/query/fragment), and `allowed_data_classes` from `self.config` (supplied from `developer-routes.json`). `installed_gateway_stale()` compares `package_path/api_agent_gateway` to `GATEWAY_SOURCE_DIR` (`GATEWAY_STALE_CODE = 'DEVELOPER_GW_AGENT_GATEWAY_STALE'`).
  - `GwAgentRoute._load_credential()` calls `_gateway_credential_config()` -> `gateway_profiles.load_gateway_profile()` and `llm_config.api_key(config_value)` (whether `gateway_profiles.load_gateway_profile()` consults `profile.auth_env` is `UNKNOWN` in the read files; `GwAgentRoute.__init__()` only validates `profile['auth_env']`, and `_prepare_files()` overwrites `profile['auth_env']` in `profiles.json` based on whether a credential was loaded). `GwAgentRoute.build_env()` injects `GW_AGENT_API_KEY` (when non-None) and `PYTHONPATH = self.package_path` alongside `PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TMPDIR`, and `github_identity.ai_github_env(env, home)`.
  - Session state: `developer_routes/gw_agent.py` (`open_session_home()`, `GwAgentSessionLock`, `read_session_binding()`, `write_session_binding()`) defines session storage under `<store_root>.parent/gw-agent-sessions/<executor_task_id>`. `gw_agent_callsite.py · SessionCallSite` delegates `open_locked_home()`, `plan_run()`, `check_resumed_session()`, and `record_first_run()` to `gw_agent_wiring.py` (outside the read set, so whether `SessionCallSite` uses that exact path via `gw_agent_wiring.py` is `UNKNOWN`).
  - Refusal codes: `GW_AGENT_CONFIG_INVALID`, `GW_AGENT_CREDENTIAL_MISSING`, `GW_AGENT_SESSION_UNAVAILABLE`, `GW_AGENT_SESSION_HOME_UNSAFE`, `GW_AGENT_SESSION_LOCKED`, `GW_AGENT_SESSION_BINDING_FAILED`, `GW_AGENT_SESSION_PERSIST_FAILED`.
- **Model & effort**: `GwAgentRoute.__init__()` requires `default_model` and `profile['model']` (and optional `expected_served_model`, matching `profile['model']`). `validate_profile()` checks `model` against `_MODEL` (and `expected_served_model` if set) and `effort` in `('minimal', 'low', 'medium', 'high')`; `default_effort` defaults to `config.get('default_effort', 'low')`. `_ROUTING_ALIASES = {'gw'}` is rejected as a served model on `DONE`: `parse_output()` requires a real `served_model` (`!= 'UNKNOWN'` and not in `_ROUTING_ALIASES`).
  - Refusal codes: `GW_AGENT_CONFIG_INVALID`, `GW_AGENT_PROFILE_INVALID`, `GW_AGENT_MODEL_UNVERIFIED`.
- **Budget & step limits**:
  - Profile caps (`GwAgentRoute.__init__()`): `profile['context_cap_tokens'] >= 256` and `1 <= profile['max_output_tokens'] < context_cap_tokens`.
  - Task budgets (`GwAgentRoute.validate_request()`): `task['budgets']` must contain exact keys of `_GATEWAY_BUDGETS`: `max_turns` `(1, 1000)`, `max_input_tokens` `(1, 50_000_000)`, `max_output_tokens` `(1, 5_000_000)`, `max_wall_seconds` `(1, 86_400)`, `max_tool_result_bytes` `(256, 1_048_576)`, `max_sent_bytes` `(1024, 512 * 1024 * 1024)`.
  - Task field & data-class caps: `goal <= 20000`, `acceptance` `(50, 4000)`, `read_paths` `(500, 1024)`, `write_paths` `(500, 1024)`, `findings` `(50, 8000)`, `egress_basis <= 2000`; `data_class` mapped via `_GATEWAY_DATA_CLASS` (`{'SYNTHETIC': 'synthetic', 'PUBLIC_REPO': 'public_repo'}`) must be in both `allowed_data_classes` and `profile['allowed_data_classes']`.
  - Output/usage: `collect()` caps `result.json` at `1 MiB` and `audit.jsonl` at `4 MiB`; `_MAX_USAGE_TOKENS = 50_000_000`.
  - Refusal codes: `GW_AGENT_TASK_INVALID`, `GW_AGENT_TASK_UNKNOWN_FIELDS`, `GW_AGENT_TASK_<FIELD>_MISSING`, `GW_AGENT_TASK_<FIELD>_INVALID`, `GW_AGENT_TASK_BUDGETS_INVALID`, `GW_AGENT_TASK_BUDGET_<FIELD>_INVALID`, `GW_AGENT_TASK_DATA_CLASS_INVALID`, `GW_AGENT_OUTPUT_INVALID`, `GW_AGENT_AUDIT_INVALID`, `GW_AGENT_TASK_ID_MISMATCH`, `GW_AGENT_<STATUS>` (`BLOCKED`, `MODEL_ERROR`, `POLICY_REFUSED`, `BUDGET_EXCEEDED`), `GW_AGENT_QUOTA_EXHAUSTED` (when `code == 'HTTP_429'`).
- **Owner-specific values**: per `a13-5-provider-inventory.md`, `developer-routes.json` sets `package_path: "~/.local/lib/api-agent-gateway"`, `default_model: "gw"`, `allowed_models: ["gw"]`, `default_effort: "low"`, `profile_name: "llmtool-direct"`, `profile` (`adapter: "openai-chat-tools"`, `auth_env: "GW_AGENT_API_KEY"`, `model: "gw"`, `context_cap_tokens: 32768`, `max_output_tokens: 16384`, `timeout_seconds: 10800`, `allowed_data_classes: ["synthetic", "public_repo"]`), `authorization_ref` (GitHub issue #120), `budgets` (`max_turns: 512`, `max_input_tokens: 262144`, `max_output_tokens: 65536`, `max_wall_seconds: 10800`, `max_tool_result_bytes: 262144`, `max_sent_bytes: 16777216`), `default_timeout: 10800`, `max_timeout: 18000`. In `gw_agent.py`, `_ROUTING_ALIASES = {'gw'}` and `_GATEWAY_DATA_CLASS` are code constants.

### `opencode` (`opencode_direct_developer.py` · `run()`)

This adapter does not use `developer_routes/base.py`.

- **Dispatch gate**: `run()` requires `dispatch_store` and `dispatch_task_id` (`WORKER_DISPATCH_CONTEXT_UNAVAILABLE`) and calls `worker_dispatch.authorize_dispatch(dispatch_store, dispatch_task_id, 'opencode-developer', 'DISPATCH')`, raising `DirectOpenCodeError(exc.dispatch_code)` on `WorkerDispatchDenied`.
- **Timeout**: `resolved_timeout()` calls `developer_routes.resolve_route_timeout('opencode', requested)` (reading `developer-routes.json` `routes.opencode.default_timeout` / `max_timeout`, capped at `HARD_TIMEOUT_CAP_SECONDS = 18000`). `_version()` uses a fixed `VERSION_TIMEOUT_SECONDS = 5`. `opencode_direct_developer.py` does not read `config.py` `providers.opencode-developer.timeout_seconds` directly (`UNKNOWN` whether any caller forwards it).
  - Refusal codes: `TIMEOUT_INVALID`, `TIMEOUT_OVER_HARD_CAP`, `TIMEOUT_OVER_ROUTE_MAX`, `ROUTE_CONFIG_INVALID`, `OPENCODE_BUDGET_INVALID`, `OPENCODE_TIMEOUT`.
- **Account / credential**: `_safe_environment()` builds a minimal env with `PATH = '/usr/bin:/bin:/usr/sbin:/sbin'`, `HOME = os.path.realpath(os.path.expanduser('~'))`, `OPENCODE_CONFIG`, `OPENCODE_CONFIG_DIR` (private temp dir), `OPENCODE_CONFIG_PROJECT_DISABLE = '1'`, `OPENCODE_DISABLE_CLAUDE_CODE = '1'`, and `XDG_DATA_HOME` from `os.environ` (if absolute and NUL-free). It does not read `role_config.py` `accounts` or `config.py` `api_key`. Exact credential storage inside `HOME` / `XDG_DATA_HOME` is `UNKNOWN` in the read files.
  - Refusal codes: `OPENCODE_HOME_UNAVAILABLE`, `OPENCODE_AUTH_REQUIRED` (from `provider.auth` JSON event).
- **Model**: `run()` defaults `model = MODEL` (`'opencode/deepseek-v4.1-flash-free#high'`, code constant) unless the caller passes `model`. `validate_model()` checks `_OPENCODE_MODEL` (`provider/model[#variant]`, max 128 chars, no `://` or `..`). `configuration()` writes the task-local `opencode.json` allowing `opencode` and the model's `provider` in `policies`. How callers combine `developer-routes.json` `routes.opencode.default_model` or `config.py` `providers.opencode-developer.model` with `run(..., model=...)` is `UNKNOWN` in the read files.
  - Refusal codes: `OPENCODE_MODEL_INVALID`.
- **Budget & step limits**:
  - Steps: `run()` defaults `steps = DEFAULT_AGENT_STEPS` (`1000`), validated by `_validate_steps()` (`MIN_AGENT_STEPS = 3 <= steps <= MAX_AGENT_STEPS = 1000`) and written into `opencode.json` `agents[AGENT].steps`. `parse_json_events()` counts `step_finish` events and refuses if `observed_step_finishes >= step_limit`. (How `config.py` `provider_options.steps` reaches `run(..., steps=...)` is `UNKNOWN` in the read files.)
  - Output tokens: code constant `MAX_OUTPUT_TOKENS = 32768` in `configuration()`.
  - Byte & path bounds: `resolved_max_prompt_bytes()` (default `DEFAULT_MAX_PROMPT_BYTES = 5 MiB`), `resolved_max_source_file_bytes()` (`5 MiB`), `resolved_max_source_total_bytes()` (`5 MiB`), `MAX_TASK_PATHS = 1024`, `MAX_OUTPUT_BYTES = 16 MiB`, `MAX_STDERR_BYTES = 64 KiB`, `MAX_VERSION_OUTPUT_BYTES = 4096`.
  - Refusal codes: `OPENCODE_STEPS_INVALID`, `OPENCODE_STEPS_EXHAUSTED`, `OPENCODE_PROMPT_INVALID`, `OPENCODE_PROMPT_SENSITIVE`, `OPENCODE_PROMPT_TOO_LARGE`, `OPENCODE_SOURCE_TOO_LARGE`, `OPENCODE_SOURCE_INVALID`, `OPENCODE_SOURCE_CHANGED`, `OPENCODE_SOURCE_UNAVAILABLE`, `OPENCODE_SCOPE_INVALID`, `OPENCODE_OUTPUT_TOO_LARGE`, `OPENCODE_STDERR_TOO_LARGE`, `OPENCODE_VERSION_OUTPUT_TOO_LARGE`, `OPENCODE_FREE_LIMIT`, `OPENCODE_RATE_LIMITED`, `OPENCODE_OUTPUT_TRUNCATED`, `OPENCODE_PROVIDER_FAILED`, `TOOL_DENIED`, `OPENCODE_RUNTIME_UNAVAILABLE`, `OPENCODE_VERSION_UNSUPPORTED`, `OPENCODE_CONFIG_UNAVAILABLE`, `OPENCODE_WORKTREE_INVALID`, `OPENCODE_D6_BINDING_CHANGED`, `OPENCODE_OUTPUT_INVALID`, `OPENCODE_OUTPUT_INCOMPLETE`, `OPENCODE_CLEANUP_UNKNOWN`, `OPENCODE_EXIT_UNKNOWN`.
- **Owner-specific values**: `MODEL = 'opencode/deepseek-v4.1-flash-free#high'` in `opencode_direct_developer.py`; per `a13-5-provider-inventory.md`, `developer-routes.json` sets `executable: "opencode"`, `default_model: "opencode/deepseek-v4.1-flash-free"`, `allowed_models: ["opencode/deepseek-v4.1-flash-free"]`, `default_effort: "high"`, `default_timeout: 10800`, `max_timeout: 18000`, `max_diff_bytes: 5242880`, `max_prompt_bytes: 5242880`, `max_source_file_bytes: 5242880`, `max_source_total_bytes: 5242880`.

### `codex-developer` and `company-gw`

- Listed in `a13-5-provider-inventory.md` (via `worker_dispatch.py` and `config.py`). Their adapter modules (such as `codex_direct_developer.py`) are not in the read set, so adapter-level runtime handling is `UNKNOWN` here.

## 3. Reviewer Adapters (`review_dispatch.py`, scoped to route, timeout, account, and budget)

`_select_reviewer()` picks a cross-family route from `_FORMAL_REVIEWERS = ('claude-reviewer', 'codex-reviewer', 'agy-reviewer')` (`_REVIEWER_FAMILIES`: `claude-reviewer -> claude`, `codex-reviewer -> codex`, `agy-reviewer -> claude`), consulting `repair_policy.formal_reviewer_order()` when present, else defaulting to `codex-reviewer` for `claude` authors and `claude-reviewer` otherwise (`agy-reviewer` is only selected by explicit request). Refusals: `REVIEWER_FAMILY_UNSUPPORTED`, `REVIEWER_INVALID`, `REVIEWER_SAME_FAMILY`, `REVIEWER_NOT_ALLOWED`.

Shared pre-launch checks in `dispatch_review()`:
- `_policy()` evaluates `worker-dispatch.json` for `reviewer_key` (`REVIEWER_NOT_ALLOWED` or `gate.reason_code`).
- `_resolve_reviewer_role()` calls `role_config.resolve_role()` (`ROUTE_CONFIG_UNAVAILABLE`, `ROLE_MODEL_NOT_ALLOWED`); `_review_model()` / `_admit_review_model()` validates against `developer-routes.json` `roles`.
- `_create_d6()` has a `180` s timeout (`REVIEWER_D6_CREATE_TIMEOUT`, `REVIEWER_D6_CREATE_FAILED`); `_bind_d6()` has a `120` s timeout with one retry (`REVIEWER_SESSION_BIND_TIMEOUT`, `REVIEWER_SESSION_BIND_FAILED`).

### `codex-reviewer` (`review_dispatch.py` · `dispatch_review()`, `_dispatch_codex()`, `dispatch_arbiter()`)

- **Timeout**: `_dispatch_codex()` calls `developer_routes.role_timeout('codex-reviewer')` (from `developer-routes.json` `roles.codex-reviewer.timeout`, else `DEFAULT_ROLE_TIMEOUT_SECONDS = 10800`; `_CODEX_REVIEW_TIMEOUT` aliases the same default).
  - Refusal codes: `ROUTE_CONFIG_UNAVAILABLE`, `REVIEWER_TIMEOUT`.
- **Account / credential**: `dispatch_review()` checks `reviewer_role.get('provider') in (None, 'codex')` (`REVIEWER_CONFIG_INVALID`). `_dispatch_codex()` sets `CODEX_HOME` in `env` if `config_dir` is provided by `resolve_role()` (otherwise `codex` uses default `~/.codex` under `HOME`), sets `HOME` and minimal `PATH`, and applies `github_identity.ai_github_env(env, home)`.
- **Model & effort**: `reviewer_role.get('model') or _review_default_model('codex-reviewer')`, admitted via `_admit_review_model()` and `codex_direct_developer.validate_profile()` (`REVIEWER_CONFIG_INVALID`). Default effort `_CODEX_REVIEW_EFFORT = 'high'`.
- **Budget**: `_CODEX_REVIEW_MAX_OUTPUT = 1024 * 1024` (final message), `_CODEX_REVIEW_STREAM_CEILING = 16 * 1024 * 1024` (JSONL stream), `review` text `<= 65536` bytes. Token/turn/cost budgets: none enforced (`UNKNOWN`; `_codex_stream_usage()` only records usage). Nonzero exit quota/rate-limit is classified by `_nonzero_exit_claim_reason()` as `QUOTA_OR_USAGE_LIMIT` or `CAUSE_NOT_ESTABLISHED`.
- **Owner-specific values**: per `a13-5-provider-inventory.md`, `developer-routes.json` sets `roles.codex-reviewer.allowed_models: ["gpt-6.1-sol"]` and omits `timeout` (`10800` s default).

### `claude-reviewer` (`review_dispatch.py` · `dispatch_review()`, `_dispatch()`, `dispatch_arbiter()`)

- **Timeout**: `_dispatch()` runs `scripts/claude_bg_dispatch.py` with `timeout=660` s for session delivery; total session runtime timeout for `claude-reviewer` is `UNKNOWN` in `review_dispatch.py`.
- **Account / credential**: `dispatch_review()` checks `reviewer_role.get('provider') in (None, 'claude')` (`REVIEWER_PROVIDER_MISMATCH`) and refuses `reviewer_role['source'] == 'builtin' or config_dir is None` with `REVIEWER_ACCOUNT_UNCONFIGURED`. Sets `env['CLAUDE_CONFIG_DIR'] = config_dir` and applies `github_identity.ai_github_env(env, home)`. `_resolve_github_login()` verifies `gh api user` under `github_identity.ai_gh_config_dir(home)` matches `github_identity.ai_login()` (`REVIEWER_GITHUB_LOGIN_UNAVAILABLE`, `REVIEWER_GITHUB_LOGIN_MISMATCH`).
- **Model**: `_review_model('claude-reviewer', reviewer_role.get('model'))` passed to `claude_bg_dispatch.py --model`.
- **Budget**: token/turn/cost/output budgets for `claude-reviewer` are `UNKNOWN` in `review_dispatch.py` (`_dispatch()` checks `DELIVERED` / `REJECTED` / `NOT_DELIVERED` receipts; refusals include `OWNER_ASSIGNMENT_REQUIRED`, `OWNER_PAUSED`, `SESSION_NOT_STARTED`, `PROMPT_NOT_DELIVERED`, `REVIEWER_DISPATCH_REJECTED`, `REVIEWER_DISPATCH_UNKNOWN`).
- **Owner-specific values**: per `a13-5-provider-inventory.md`, `developer-routes.json` sets `roles.claude-reviewer.allowed_models: ["claude-sonnet-5-5"]`.

### `agy-reviewer` (`review_dispatch.py` · `dispatch_review()`, `_dispatch_agy()`)

- **Timeout**: `_dispatch_agy()` calls `developer_routes.role_timeout('agy-reviewer')` (from `developer-routes.json` `roles.agy-reviewer.timeout`, else `DEFAULT_ROLE_TIMEOUT_SECONDS = 10800`).
  - Refusal codes: `ROUTE_CONFIG_UNAVAILABLE`, `REVIEWER_TIMEOUT`.
- **Account / credential**: `dispatch_review()` checks `reviewer_role.get('provider') in (None, 'agy')` (`REVIEWER_CONFIG_INVALID`). `_dispatch_agy()` passes a stripped `env` (`PATH`, `HOME`, `LC_ALL='C'`, `NO_COLOR='1'`, `TMPDIR=workdir`) with no `gh` credential helper and no `CLAUDE_CONFIG_DIR` / `AGY_HOME`. Auth mechanism inside `agy` CLI under `HOME` is `UNKNOWN` in `review_dispatch.py`.
- **Model & effort**: `_review_model('agy-reviewer', reviewer_role.get('model'))` (Claude-family per `a13-5-provider-inventory.md`), effort `reviewer_role.get('effort') or _AGY_REVIEW_EFFORT` (`'medium'`), verified post-run via `AgyRoute.verified_model()` (`REVIEWER_MODEL_UNVERIFIED`, `REVIEWER_MODEL_MISMATCH`).
- **Budget**: `_AGY_REVIEW_MAX_PROMPT = 128 * 1024` (`REVIEWER_PROMPT_TOO_LARGE`), `_AGY_REVIEW_MAX_OUTPUT = 1024 * 1024`, `_AGY_REVIEW_MAX_LOG = 1024 * 1024`, `review <= 65536` bytes. Token/turn/cost budgets: none enforced (`UNKNOWN`; `_agy_envelope_usage()` only records usage).
- **Owner-specific values**: per `a13-5-provider-inventory.md`, `developer-routes.json` sets `roles.agy-reviewer.allowed_models: ["claude-sonnet-5-5-medium"]` and omits `timeout` (`10800` s default).

## 4. Debug Adapters (`high_debug.py`, scoped to route, timeout, account, and budget)

`run_high_debug_with_fallback()` defaults to `route='codex'`. Direct `route='claude'` is refused (`HIGH_DEBUG_CLAUDE_ROUTE_REFUSED`) unless `run_high_debug_with_fallback()` issues a one-use `_ClaudeFallbackGrant` when `codex-debug` is `OWNER_PAUSED` in `worker-dispatch.json` (`_codex_debug_owner_paused()`) or when this run's Codex attempt fails with `DEBUG_FALLBACK_CODES` (`HIGH_DEBUG_QUOTA_EXHAUSTED`, `HIGH_DEBUG_AUTH_FAILED`). If neither route can run, it raises `HIGH_DEBUG_WAITING`.

Shared budget & dispatch handling in `run_high_debug()`:
- Dispatch gate: `worker_dispatch.evaluate(worker_key, None, task_id)` (`HIGH_DEBUG_DISPATCH_REFUSED`).
- Attempt/lineage caps: `len(entries) >= 8` (`HIGH_DEBUG_LIMIT`); `_admit_debug()` and `_reserve_debug()` load `repair_policy.load_policy()` (`HIGH_DEBUG_POLICY_INVALID`) and `repair_policy.admit_debug()` (`HIGH_DEBUG_<CODE>`, `HIGH_DEBUG_LINEAGE_INVALID`).
- Byte limits: `_EVIDENCE_LIMIT = 8192` (`HIGH_DEBUG_EVIDENCE_INVALID`), `_REPORT_LIMIT = 16384` (`HIGH_DEBUG_REPORT_INVALID`). Token/turn/cost budgets: none enforced (`UNKNOWN`).
- Helper timeouts: `_create_d6()` `180` s (`HIGH_DEBUG_D6_CREATE_FAILED`), `git status` `60` s (`HIGH_DEBUG_WROTE_FILES`).

### `codex-debug` (`high_debug.py` · `run_high_debug()`, `_run_codex()`, `_launch_settings()`, `_debug_timeout()`)

- **Timeout**: `_launch_settings('codex-debug', model)` -> `_debug_timeout('codex-debug')` -> `developer_routes.role_timeout('codex-debug')` (`ROUTE_CONFIG_UNAVAILABLE`). Subprocess timeout raises `HIGH_DEBUG_RUN_FAILED`.
- **Account / credential**: `_run_codex()` builds `codex_direct_developer._environment(tmpdir)` and sets `CODEX_HOME` only if `codex_home` is passed; otherwise `codex` CLI uses `~/.codex` under `HOME`. `run_high_debug()` does not call `role_config.resolve_role('codex-debug')`. Auth failure in stdout/stderr raises `HIGH_DEBUG_AUTH_FAILED`.
- **Model & effort**: `_debug_default_model('codex-debug')` (`role_config._registry_default('codex-debug', None)`), admitted via `_admit_debug_model()` (`ROLE_MODEL_NOT_ALLOWED`). Effort is hardcoded in `_CODEX_SETTINGS` (`model_reasoning_effort=high`).
- **Owner-specific values**: per `a13-5-provider-inventory.md`, `developer-routes.json` sets `roles.codex-debug.allowed_models: ["gpt-6.1-sol"]` (`10800` s default timeout).

### `claude-debug` (`high_debug.py` · `run_high_debug()`, `_run_claude()`, `_launch_settings()`, `_debug_timeout()`)

- **Timeout**: `_launch_settings('claude-debug', model)` -> `_debug_timeout('claude-debug')` -> `developer_routes.role_timeout('claude-debug')` (`ROUTE_CONFIG_UNAVAILABLE`). Subprocess timeout raises `HIGH_DEBUG_RUN_FAILED`.
- **Account / credential**: `run_high_debug()` calls `_resolve_debug_role('claude-debug')` (`role_config.resolve_role('claude-debug')`). If `account` and `config_dir` are both None, it falls back to `_resolve_debug_role('reviewer')`. Missing `account` or `config_dir` raises `HIGH_DEBUG_ACCOUNT_UNCONFIGURED`. Passes `config_dir` to `ClaudeRoute({'executable': 'claude', 'config_dir': config_dir}).build_env(tmpdir)`.
- **Model & effort**: `role_settings.get('model') or _debug_default_model('claude-debug')`, admitted via `_admit_debug_model()` (`ROLE_MODEL_NOT_ALLOWED`), verified post-run via `ClaudeRoute.verified_model()` (`HIGH_DEBUG_MODEL_UNVERIFIED`). Effort is hardcoded as `_CLAUDE_EFFORT = 'medium'`.
- **Owner-specific values**: per `a13-5-provider-inventory.md`, `developer-routes.json` sets `roles.claude-debug.allowed_models: ["claude-opus-5-5"]` (`10800` s default timeout).

## 5. What a New User Must Supply Per Route

| Route | Executable / Package | Account / Credential Source | Model / Effort | Timeout / Budget / Steps | Dispatch Entry (`worker-dispatch.json`) |
| --- | --- | --- | --- | --- | --- |
| `agy` (`agy-developer`) | `agy` executable path (validated by `AgyRoute.validate_request()`) | `agy` provider auth under `HOME` or `AGY_HOME` (mechanism `UNKNOWN`) | `model` & `effort` (resolved via `role_config.py` / `developer-routes.json` `routes.agy`) | `routes.agy` `default_timeout` / `max_timeout` / `max_prompt_bytes` / `max_diff_bytes` in `developer-routes.json` | `agy` |
| `claude` (`claude-developer`) | `claude` executable path | Optional `accounts.<name>` (`kind: "claude"`, private `config_dir`) in `config.yaml` (else `HOME`) | `model` & `effort` (resolved via `role_config.py` / `developer-routes.json` `routes.claude`) | `routes.claude` `default_timeout` / `max_timeout` / `max_prompt_bytes` / `max_diff_bytes` in `developer-routes.json` | `claude-developer` |
| `gw-agent` (`gw-agent-developer`) | `api-agent-gateway` installed at `package_path` matching `GATEWAY_SOURCE_DIR` | Gateway profile via `gateway_profiles.load_gateway_profile()` (`api_key_env` resolved by `llm_config.api_key()`, injected as `GW_AGENT_API_KEY`; relationship to `profile.auth_env` `UNKNOWN`), `authorization_ref`, gateway `profile` (`base_url`, `profile_name`, `allowed_data_classes`) | `default_model`, `profile.model`, optional `expected_served_model`, `default_effort` | `routes.gw-agent` timeouts; `profile.context_cap_tokens` / `max_output_tokens`; `task.budgets` (`max_turns`, `max_input_tokens`, `max_output_tokens`, `max_wall_seconds`, `max_tool_result_bytes`, `max_sent_bytes`) | `gw-agent` |
| `opencode` (`opencode-developer`) | `opencode` on `PATH` (or `executable` arg) matching `_VERSION` | OpenCode auth under `HOME` / `XDG_DATA_HOME` (mechanism `UNKNOWN`) | `model` (`provider/model[#variant]`, defaults to code constant `MODEL`) | `routes.opencode` timeouts and byte limits in `developer-routes.json`; optional `steps` (`3..1000`, default `1000`) | `opencode-developer` |
| `codex-developer` | `UNKNOWN` (module not in read set) | `accounts.<name>` (`kind: "codex"`, private `config_dir`) in `config.yaml` | `roles.codex-developer.model` / env / CLI | `UNKNOWN` in adapter; `codex_direct.timeout_seconds` in `config.py` | `codex-developer` |
| `company-gw` | `UNKNOWN` (module not in read set) | `providers.<name>` (`base_url`, `api_key` / `api_key_env`) in `config.yaml` | `providers.<name>.model` / env / CLI | `providers.<name>.timeout_seconds` / `generation.max_tokens` in `config.py` | `company-gw` |
| `codex-reviewer` | `codex` on `PATH` | `codex` account in `config.yaml` (`config_dir` -> `CODEX_HOME`) or `~/.codex` under `HOME`; AI `gh` identity (`ai_gh_config_dir`) | `roles.codex-reviewer` in `developer-routes.json` / `role_config.py`; effort (`_CODEX_REVIEW_EFFORT` default `'high'`) | `roles.codex-reviewer.timeout` in `developer-routes.json` (else `10800` s) | `codex-reviewer` |
| `claude-reviewer` | `claude` + `scripts/claude_bg_dispatch.py` | `accounts.<name>` (`kind: "claude"`, private `config_dir`) bound to `roles.claude-reviewer` (or `reviewer`); AI `gh` identity | `roles.claude-reviewer` in `developer-routes.json` / `role_config.py` | Dispatch script timeout `660` s; session timeout `UNKNOWN` | `claude-reviewer` |
| `agy-reviewer` | `agy` on `PATH` | `agy` provider auth under `HOME` (mechanism `UNKNOWN`; `_dispatch_agy()` supplies no `gh` credential helper and the reviewer does not post or fetch) | `roles.agy-reviewer` (Claude-family) in `developer-routes.json` / `role_config.py`; effort (`_AGY_REVIEW_EFFORT` default `'medium'`) | `roles.agy-reviewer.timeout` in `developer-routes.json` (else `10800` s); `_AGY_REVIEW_MAX_PROMPT` (`128 KiB`) | `agy-reviewer` |
| `codex-debug` | `codex` on `PATH` | Optional `codex_home` arg, else `~/.codex` under `HOME` | `roles.codex-debug` in `developer-routes.json` | `roles.codex-debug.timeout` in `developer-routes.json` (else `10800` s); `repair_policy` debug caps | `codex-debug` |
| `claude-debug` | `claude` on `PATH` | `accounts.<name>` (`kind: "claude"`, private `config_dir`) bound to `roles.claude-debug` or `reviewer` | `roles.claude-debug` in `developer-routes.json` / `role_config.py` | `roles.claude-debug.timeout` in `developer-routes.json` (else `10800` s); `repair_policy` debug caps | `claude-debug` |

## 6. Open Questions

- Open: `opencode_direct_developer.py · run()` hardcodes `MODEL = 'opencode/deepseek-v4.1-flash-free#high'` as its default `model`, `DEFAULT_AGENT_STEPS = 1000`, and does not read `role_config.py` or `config.py` `providers.opencode-developer` directly. How do callers wire `developer-routes.json` (`routes.opencode.default_model`) and `config.py` (`provider_options.steps`, `timeout_seconds`) into `run()`, and which source should own user defaults?
- Open: `agy.py · AgyRoute.build_env()` forwards `AGY_HOME` and `HOME`, while `review_dispatch.py · _dispatch_agy()` passes a stripped `env` without `AGY_HOME`, and `role_config.py · validate_role_config()` only supports `"claude"` and `"codex"` accounts. How should a new user configure and isolate `agy` / `agy-reviewer` credentials?
- Open: `high_debug.py · run_high_debug()` resolves `claude-debug` through `role_config.resolve_role()` (with fallback to `reviewer`) and requires an explicit `account`/`config_dir`, whereas `codex-debug` reads `_debug_default_model('codex-debug')` without calling `resolve_role('codex-debug')` and takes `codex_home` only as a function argument. Should `codex-debug` also read `role_config.resolve_role('codex-debug')` for user-owned accounts and models?
- Open: `review_dispatch.py · _dispatch()` enforces a `660` s subprocess timeout on `scripts/claude_bg_dispatch.py` delivery, while total session timeout and token/turn/cost budgets for `claude-reviewer` are `UNKNOWN` in `review_dispatch.py`. Where are `claude-reviewer` runtime timeouts and budgets enforced?
- Open: `codex_direct_developer.py` and the `company-gw` adapter were outside the read set of this note; should they be inventoried if A13.5 rulings need adapter-level facts for `codex-developer` or `company-gw`?
