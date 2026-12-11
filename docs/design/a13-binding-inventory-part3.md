# A13 Binding Inventory, Part 3 — OSR-16 to OSR-21

Status: documentation only. This note writes no code, CI, runtime or release
change. It is the item-level binding list for the OSR items OSR-16 to OSR-21,
read from the files named in this Task.

## Reading pin and limits

Read at main `340ac5ac9b252f06227769d575ab59a810ee6333`. The code and the
source crosswalk notes were read at that commit as it stands; the notes keep
their own older pins and those are named in the row evidence where the note
supplies one.

- The historical totals of 43 and 40 are **not reproduced** here. The
  reconciliation note records them as different counting units: 43 inventory
  entries (9 trust anchors + 3 deny-list points) and 40 recheck rows, with no
  one-to-one mapping between the units and no item-level list.
  See [a13-inventory-count-reconciliation.md](./a13-inventory-count-reconciliation.md).
  This part's rows are its own reading of six OSR items and are not a subset of,
  and must not be added to, either total.
- For OSR-16, OSR-17 and OSR-21 the store and the command module were not read:
  the TaskStore (`tools/llmtool/llmtool/task_store.py`) and the command module
  (`tools/llmtool/llmtool/cli.py`). The Task command implementation
  (`tools/llmtool/llmtool/task_submission_cli.py`) was also not read. Rows for
  those items are taken from the smaller modules (`config.py`,
  `worker_dispatch.py`, `pm_runtime.py`, `chat_tui_theme.py`); where one of the
  unread modules would decide a row, the row says so.
- No code was executed and no runtime, CI, provider or platform behaviour is
  claimed. A binding that is present in code is recorded as present; it is not
  evidence that the bound path ran.

## Row counts in this part

| State (disposition used below) | Rows |
|---|---:|
| present | 24 |
| partial | 4 |
| carried over | 1 |
| undecided | 1 |
| gone | 2 |
| **Total** | **32** |

Per OSR item: OSR-16 = 4, OSR-17 = 5, OSR-18 = 4, OSR-19 = 6, OSR-20 = 5,
OSR-21 = 8.

## Rows

Fields follow the reconciliation note: `source_id`, `evidence_at_pinned_sha`,
`consumer`, `disposition`, `target_milestone`, `duplicate_of`. `location` and
`binds_to` are added to identify the binding. All code locations name a file
and a function or constant, with no line numbers.

### OSR-16 — platform and Windows (source: [a13-osr-platform-crosswalk.md](./a13-osr-platform-crosswalk.md))

| source_id | location | binds_to | consumer | evidence_at_pinned_sha | disposition | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| OSR-16 | `config.py`, `user_config_path` | user config at `~/.config/llmtool/config.yaml`; no Windows `%APPDATA%` branch in this module | `_config_view`, `inspect_config`, `pm_claude_config_dir` | code at `340ac5ac`; [a13-osr-platform-crosswalk.md](./a13-osr-platform-crosswalk.md) | present — POSIX home path binding; Windows remains deferred under the Roadmap | A13.4 / A13.7 | Unknown (preserved) |
| OSR-16 | `config.py`, `_inspection_env_name` | environment-name matching is case-insensitive only when `sys.platform == 'win32'`; exact names elsewhere | `_config_view` inspection path, `inspect_config` | code at `340ac5ac`; [a13-osr-platform-crosswalk.md](./a13-osr-platform-crosswalk.md) | present — a Windows branch exists in this module; it was not run | A13.4 / A13.7 | Unknown (preserved) |
| OSR-16 | `chat_tui_theme.py`, `settings_path` | TUI settings at `~/.local/state/llmtool/tui-settings.json`; no Windows state-directory branch | `load_settings`, `save_settings` | code at `340ac5ac`; [a13-osr-platform-crosswalk.md](./a13-osr-platform-crosswalk.md) | present — POSIX state path binding | A13.4 / A13.7 | Unknown (preserved) |
| OSR-16 | `worker_dispatch.py`, `_installed_layout`, `_checkout_policy_path`, `_policy_path` | installed-vs-source layout comes from `sysconfig` `purelib`/`platlib`; policy file is looked up under the repository or installed data directory | `evaluate_for`, `authorize_dispatch` | code at `340ac5ac`; [a13-osr-platform-crosswalk.md](./a13-osr-platform-crosswalk.md) | present — platform install-layout binding; no separate Windows startup branch was read | A13.4 / A13.7 | Unknown (preserved) |

### OSR-17 — project state and runtime directories (source: [a13-osr-crosswalk.md](./a13-osr-crosswalk.md))

| source_id | location | binds_to | consumer | evidence_at_pinned_sha | disposition | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| OSR-17 | `pm_runtime.py`, `current_binding` (and the same default in `list_bindings`, `select_binding`, `create_dedicated_pm`, `_session_state_root`, `PMRuntime.open`) | PM runtime state root is `Path.home() / '.local/state/llmtool/pm-runtime'` | PM binding read, list, select and create paths | code at `340ac5ac`; [a13-osr-crosswalk.md](./a13-osr-crosswalk.md) | partial — PM default is present; the TaskStore and diagnostics defaults are not read, so the crosswalk's stated difference is not re-decided | A13.1 (project state); A13.3 (isolation) | unverified — no historical matching-row linkage |
| OSR-17 | `pm_runtime.py`, `_ensure_state_dir` | PM state directory must be absolute, owned by this user, and mode `0700` | `current_binding`, `list_bindings`, `select_binding`, `create_dedicated_pm`, `_session_state_root` | code at `340ac5ac`; [a13-osr-crosswalk.md](./a13-osr-crosswalk.md) | partial — the PM ownership and mode check is present; it says nothing about the unread TaskStore or diagnostics paths | A13.1 (project state); A13.3 (isolation) | unverified — no historical matching-row linkage |
| OSR-17 | `config.py`, `pm_claude_config_dir`, `validate_pm_claude_config_dir`, `_validate_pm_runtime` | PM Claude account directory comes only from the trusted user-config key `pm_runtime.claude_config_dir`, and must be an absolute path | `pm_runtime.PMRuntime.open` | code at `340ac5ac`; [a13-osr-crosswalk.md](./a13-osr-crosswalk.md) | partial — PM configuration path is present; the diagnostic path is not read | A13.1 (project state); A13.3 (isolation) | unverified — no historical matching-row linkage |
| OSR-17 | `pm_runtime.py`, `_session_live_elsewhere` | PM session liveness reads `ps -axo` and looks for a process basename of `claude` | PM session validation path | code at `340ac5ac`; [a13-osr-crosswalk.md](./a13-osr-crosswalk.md) | partial — the POSIX process probe is present; no TaskStore or diagnostics comparison is made here | A13.1 (project state); A13.3 (isolation) | unverified — no historical matching-row linkage |
| OSR-17 | `tools/llmtool/llmtool/task_store.py`, TaskStore default state directory (file not read) | the TaskStore state directory named by the OSR-17 note; its default and its difference from the PM and diagnostics paths cannot be decided from the read files | TaskStore (not read) | source note only; code not read | undecided — `tools/llmtool/llmtool/task_store.py` is not in this part's read list and was not read; the command module `tools/llmtool/llmtool/cli.py` was also not read for this part | A13.1 (project state); A13.3 (isolation) | unverified — no historical matching-row linkage |

### OSR-18 — AGY isolation and write boundary (source: [a13-osr-agy-isolation-crosswalk.md](./a13-osr-agy-isolation-crosswalk.md))

| source_id | location | binds_to | consumer | evidence_at_pinned_sha | disposition | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| OSR-18 | `developer_routes/write_boundary.py`, `for_platform` | `SandboxExecBoundary` is selected on `darwin`; `UnsupportedBoundary` is selected on every other platform | shared route and AGY Developer write-boundary check | code at `340ac5ac`; [a13-osr-agy-isolation-crosswalk.md](./a13-osr-agy-isolation-crosswalk.md) | carried over — Mac-only isolation implementation preserved; no live-provider acceptance is inferred | Portable provider-host acceptance carried to A13.5 and A13.7 | source note pairs #396 comment `6552370022` with #2793 comment `7210501920` (identity unverified; raw inventory absent) |
| OSR-18 | `developer_routes/write_boundary.py`, `SandboxExecBoundary._policy` | policy resolves the task root, `.git` pointer, Git common directory via `/usr/bin/git`, the user home, configured denied directories and writable paths | `prepare`, `verify` | code at `340ac5ac`; [a13-osr-agy-isolation-crosswalk.md](./a13-osr-agy-isolation-crosswalk.md) | present — macOS sandbox policy binding is in the code | Portable provider-host acceptance carried to A13.5 and A13.7 | source note pairs #396 comment `6552370022` with #2793 comment `7210501920` (identity unverified; raw inventory absent) |
| OSR-18 | `developer_routes/write_boundary.py`, `SandboxExecBoundary.verify` | verification invokes `/usr/bin/sandbox-exec` and runs write probes through the macOS kernel wrapper | shared route write-isolation evidence | code at `340ac5ac`; [a13-osr-agy-isolation-crosswalk.md](./a13-osr-agy-isolation-crosswalk.md) | present — the check is a macOS-only probe; it was not run | Portable provider-host acceptance carried to A13.5 and A13.7 | source note pairs #396 comment `6552370022` with #2793 comment `7210501920` (identity unverified; raw inventory absent) |
| OSR-18 | `developer_routes/write_boundary.py`, `UnsupportedBoundary.verify` | every non-macOS platform returns `verified: False` with no probes | shared route and AGY Developer write-boundary check | code at `340ac5ac`; [a13-osr-agy-isolation-crosswalk.md](./a13-osr-agy-isolation-crosswalk.md) | present — Linux is classified unsupported, not accepted as a host that can run the check | Portable provider-host acceptance carried to A13.5 and A13.7 | source note pairs #396 comment `6552370022` with #2793 comment `7210501920` (identity unverified; raw inventory absent) |

### OSR-19 — OpenCode direct route and separate Host path (source: [a13-osr-config-crosswalk.md](./a13-osr-config-crosswalk.md))

| source_id | location | binds_to | consumer | evidence_at_pinned_sha | disposition | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| OSR-19 | `opencode_direct_developer.py`, `MODEL`, `_FREE_MODEL`, `is_free_model` | the direct route's default model is `opencode/deepseek-v4.1-flash-free#high`; `is_free_model` recognises the hosted free-model form | direct OpenCode Developer defaults | code at `340ac5ac`; [a13-osr-config-crosswalk.md](./a13-osr-config-crosswalk.md) | present — free default and free-model classifier are in the code | A13.5 / A13.7 handoff | unverified |
| OSR-19 | `opencode_direct_developer.py`, `_OPENCODE_MODEL`, `is_valid_model`, `validate_model` | model validation accepts any well-formed OpenCode provider/model id, free or paid, with an optional variant; it is not free-only | direct OpenCode Developer route | code at `340ac5ac`; [a13-osr-config-crosswalk.md](./a13-osr-config-crosswalk.md) | present — direct validation is not free-only | A13.5 / A13.7 handoff | unverified |
| OSR-19 | `opencode_direct_developer.py`, `validate_model` (former free-only gate) | the current code has no free-only launch gate: `validate_model` calls `is_valid_model`; `is_free_model` remains a classifier only | direct OpenCode Developer route | code at `340ac5ac`; [a13-osr-config-crosswalk.md](./a13-osr-config-crosswalk.md) | gone — the free-only gate is absent from the current code and replaced by the general `is_valid_model` / `validate_model` gate | A13.5 / A13.7 handoff | unverified |
| OSR-19 | `opencode_native_credential.py`, `database_path`, `PINNED_OPENCODE_VERSION`, `INTEGRATION_ID`, `ActiveOpenCodeCredential.take` | one-use read of the active OpenCode credential from the local v2.0.32 SQLite schema; default `~/.local/share/opencode/opencode.db`, with `OPENCODE_DB` and `XDG_DATA_HOME` path overrides | Host admission and readiness (the consuming Host module is not read) | code at `340ac5ac`; [a13-osr-config-crosswalk.md](./a13-osr-config-crosswalk.md) | present — local user-data binding; no credential value is copied here | A13.5 / A13.7 handoff | unverified |
| OSR-19 | `opencode_result_receipt.py`, `reconcile`, `reserve_host_launch`, `record_host_receipt`, `STORE_SCHEMA` | Host-side result receipt and durable reconciliation store supplied by the caller; `accepted` is always `False` and the receipt is not review or merge evidence | Host wiring and G3 result delivery (consumer not read) | code at `340ac5ac`; [a13-osr-config-crosswalk.md](./a13-osr-config-crosswalk.md) | present — the Host path is separate from the direct CLI adapter | A13.5 / A13.7 handoff | unverified |
| OSR-19 | `opencode_direct_developer.py`, `_CONDITION_EVIDENCE`, `condition_evidence` | `OPENCODE_FREE_LIMIT` and `OPENCODE_RATE_LIMITED` are surfaced as condition evidence | direct route error classification | code at `340ac5ac`; [a13-osr-config-crosswalk.md](./a13-osr-config-crosswalk.md) | present — quota/rate conditions are named; no paid fallback is asserted by this module | A13.5 / A13.7 handoff | unverified |

### OSR-20 — Claude provider and PM configuration selection (source: [a13-osr-config-crosswalk.md](./a13-osr-config-crosswalk.md))

| source_id | location | binds_to | consumer | evidence_at_pinned_sha | disposition | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| OSR-20 | `config.py`, `pm_claude_config_dir`, `validate_pm_claude_config_dir`, `_validate_pm_runtime` | PM Claude account directory is selected only from the trusted user-config key `pm_runtime.claude_config_dir` | `pm_runtime.PMRuntime.open` | code at `340ac5ac`; [a13-osr-config-crosswalk.md](./a13-osr-config-crosswalk.md) | present — a PM-specific selection path | A13.5 / A13.7 handoff | unverified |
| OSR-20 | `pm_runtime.py`, `create_dedicated_pm`, `PMRuntime.open` | PM binds through `role_config.resolve_role('pm')` and sets `CLAUDE_CONFIG_DIR` for the PM child | dedicated PM process | code at `340ac5ac`; [a13-osr-config-crosswalk.md](./a13-osr-config-crosswalk.md) | present — PM selection is separate; `role_config` itself is not read | A13.5 / A13.7 handoff | unverified |
| OSR-20 | `providers/claude_cli.py`, `ClaudeCLIProvider._child_environment` | provider Claude CLI uses `LLMTOOL_CLAUDE_CLI_HOME`, else `HOME`, and forwards only a named environment subset; it does not read `pm_runtime.claude_config_dir` | generic Claude provider `complete` and review invocation | code at `340ac5ac`; [a13-osr-config-crosswalk.md](./a13-osr-config-crosswalk.md) | present — provider and PM use different configuration selection | A13.5 / A13.7 handoff | unverified |
| OSR-20 | `providers/claude_cli.py`, `ClaudeCLIProvider._temporary_directory`, `_invoke` | provider runs in an isolated temporary working directory under `/tmp` or `/var/tmp`, choosing the executable with `shutil.which('claude')` | generic Claude provider | code at `340ac5ac`; [a13-osr-config-crosswalk.md](./a13-osr-config-crosswalk.md) | present — provider isolation selection is in this module | A13.5 / A13.7 handoff | unverified |
| OSR-20 | `providers/claude_cli.py`, `_invoke_review_job` | a review job requires an absolute `auth_home` and admits the model through `role_config.check_registry_model('claude-reviewer', ...)` | Reviewer Host path | code at `340ac5ac`; [a13-osr-config-crosswalk.md](./a13-osr-config-crosswalk.md) | present — the review configuration path is separate; `role_config` is not read | A13.5 / A13.7 handoff | unverified |

### OSR-21 — fixed worker set and provider handoff (source: [a13-osr-runtime-crosswalk.md](./a13-osr-runtime-crosswalk.md))

| source_id | location | binds_to | consumer | evidence_at_pinned_sha | disposition | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| OSR-21 | `worker_dispatch.py`, `WORKERS` | a fixed frozenset of nine worker ids: `codex-developer`, `claude-developer`, `opencode-developer`, `agy`, `company-gw`, `gw-agent`, `claude-reviewer`, `codex-reviewer`, `agy-reviewer` | `_parse_policy`, `evaluate`, `authorize_dispatch`, `task_store_attempts` | code at `340ac5ac`; [a13-osr-runtime-crosswalk.md](./a13-osr-runtime-crosswalk.md) | present — the fixed worker set remains | A13.1 (policy); A13.5 (provider handoff) | unverified (raw ID unavailable) |
| OSR-21 | `worker_dispatch.py`, `DEBUG_WORKERS` | a separate fixed set, `codex-debug` and `claude-debug`; a policy may contain both, and a pre-debug policy of exactly `WORKERS` still parses | `_parse_policy`, `evaluate` | code at `340ac5ac`; [a13-osr-runtime-crosswalk.md](./a13-osr-runtime-crosswalk.md) | present — the debug worker binding is fixed | A13.1 (policy); A13.5 (provider handoff) | unverified (raw ID unavailable) |
| OSR-21 | `worker_dispatch.py`, `RETIRED_WORKER_ALIASES`, `stored_worker_id` | stored records carrying `company-gw-agent` read as `gw-agent`; a new dispatch naming the retired id is refused with `WORKER_ID_RETIRED_ALIAS` | stored-record readers, `evaluate`, audit matching | code at `340ac5ac`; [a13-osr-runtime-crosswalk.md](./a13-osr-runtime-crosswalk.md) | present — the replacement mapping is in the code | A13.1 (policy); A13.5 (provider handoff) | unverified (raw ID unavailable) |
| OSR-21 | `worker_dispatch.py`, `evaluate` (former `company-gw-agent` dispatch key) | the id is no longer a usable dispatch key; it is replaced by `gw-agent`, with stored reads mapped through `RETIRED_WORKER_ALIASES` | `evaluate` | code at `340ac5ac`; [a13-osr-runtime-crosswalk.md](./a13-osr-runtime-crosswalk.md) | gone — replaced by `gw-agent` | A13.1 (policy); A13.5 (provider handoff) | unverified (raw ID unavailable) |
| OSR-21 | `worker_dispatch.py`, `_PROVIDER_TYPES` | maps `company-gw`, `codex`, `opencode`, `claude`, `agy` and `gw-agent` profiles to their provider type strings | `_initial_provider_binding` | code at `340ac5ac`; [a13-osr-runtime-crosswalk.md](./a13-osr-runtime-crosswalk.md) | present — the profile-to-provider binding is fixed | A13.1 (policy); A13.5 (provider handoff) | unverified (raw ID unavailable) |
| OSR-21 | `worker_dispatch.py`, `_START_RETRY_CLASSIFIERS` | maps `claude`, `agy` and `gw-agent` to their start-failure classifiers for a start retry | `_start_retry_valid` | code at `340ac5ac`; [a13-osr-runtime-crosswalk.md](./a13-osr-runtime-crosswalk.md) | present — provider handoff stays open | A13.1 (policy); A13.5 (provider handoff) | unverified (raw ID unavailable) |
| OSR-21 | `worker_dispatch.py`, `_GW_AGENT_PAUSED_REF`, `_GW_AGENT_OWNER_REF` | gw-agent policy evidence is pinned to this repository and Owner record: `https://github.com/davidcatcat/davidcattoolsproject/issues/120` and its comment anchor | `_parse_policy` gw-agent validation | code at `340ac5ac`; [a13-osr-runtime-crosswalk.md](./a13-osr-runtime-crosswalk.md) | present — a repository/Owner binding; the external record is not read | A13.1 (policy); A13.5 (provider handoff) | unverified (raw ID unavailable) |
| OSR-21 | `worker_dispatch.py`, `_checkout_policy_path`, `_policy_path`, `_policy_candidates` | source checkout policy is `worker-dispatch.json` at the repository root; per-user policy is under `XDG_CONFIG_HOME/llmtool/worker-dispatch.json`; installed policy is the sysconfig data-file copy | `evaluate_for`, `authorize_dispatch` | code at `340ac5ac`; [a13-osr-runtime-crosswalk.md](./a13-osr-runtime-crosswalk.md) | present — repository, user and installed-layout bindings are in the code; `task_store.py` and `task_submission_cli.py` were not read | A13.1 (policy); A13.5 (provider handoff) | unverified (raw ID unavailable) |

## What these rows do not settle

- They do not recover the 43 inventory entries or the 40 recheck rows as lists,
  and they do not map this part's rows onto either total.
- They do not decide OSR-17's stated TaskStore/diagnostics difference: the
  TaskStore (`task_store.py`) and diagnostics modules were not read. The
  undecided row names `task_store.py`.
- They do not prove that any provider, CI, platform or sandbox path ran. A
  present binding is source evidence only.
- `duplicate_of` is `Unknown (preserved)`, `unverified` or the source note's own
  pairing as stated; no duplicate is collapsed or counted here.

## Links

All links above are relative file links in this directory:
[a13-inventory-count-reconciliation.md](./a13-inventory-count-reconciliation.md),
[a13-exit-evidence.md](./a13-exit-evidence.md),
[a13-osr-platform-crosswalk.md](./a13-osr-platform-crosswalk.md),
[a13-osr-crosswalk.md](./a13-osr-crosswalk.md),
[a13-osr-agy-isolation-crosswalk.md](./a13-osr-agy-isolation-crosswalk.md),
[a13-osr-config-crosswalk.md](./a13-osr-config-crosswalk.md),
[a13-osr-runtime-crosswalk.md](./a13-osr-runtime-crosswalk.md). This note uses
no in-page anchors.

## Gates

- Exact-head hosted docs check on the exact commit this file accompanies.
- Formal review by `codex-reviewer` before acceptance.

Docs only: no code, CI, runtime, Task-state or external repository changes.
