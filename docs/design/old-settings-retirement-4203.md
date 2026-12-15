# Design note: retirement of old settings files and old names (#4203)

Status: design note only. It is an inventory and a proposal; it decides nothing, retires nothing, and changes no code or setting. [worker-dispatch.json](../../tools/llmtool/worker-dispatch.json) remains the sole source of dispatch authority.

Source commit: `8ed065e3ed9ff77ccb332baa50c4233224d472b6`.

## How this note separates code facts from reasoning

Statements marked **[Read]** come directly from files in `read_paths` read in this session. Statements marked **[Reasoning]** are the writer's analysis or proposals. Anything in files outside `read_paths`—including `task_advance.py`, `task_submission_cli.py`, `test_place_selection.py`, `developer_routes/claude.py`, `opencode_direct_developer.py`, `claude_run_commands.py`, `remote_developer_run.py`, `remote_test.py`, `remote_test_part1.py`, `remote_test_part2.py`, and their test files—is **UNKNOWN** and marked as such where relevant.

Files read for this note:

- [place-ability-test-place-4139.md](place-ability-test-place-4139.md)
- [session-runs-in-one-run-mechanism-4203.md](session-runs-in-one-run-mechanism-4203.md)
- [developer-routes.json](../../tools/llmtool/developer-routes.json)
- [execution-resources.json](../../tools/llmtool/execution-resources.json)
- [config.py](../../tools/llmtool/llmtool/config.py)
- [deployment_setting.py](../../tools/llmtool/llmtool/deployment_setting.py)
- [developer_place_selection.py](../../tools/llmtool/llmtool/developer_place_selection.py)
- [place_catalogue.py](../../tools/llmtool/llmtool/place_catalogue.py)
- [remote_route_setting.py](../../tools/llmtool/llmtool/remote_route_setting.py)
- [remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py)
- [selfdev_test_backend.py](../../tools/llmtool/llmtool/selfdev_test_backend.py)
- [settings_migration.py](../../tools/llmtool/llmtool/settings_migration.py)
- [task_store.py](../../tools/llmtool/llmtool/task_store.py)
- [test_deployment_setting.py](../../tools/llmtool/tests/test_deployment_setting.py)
- [test_place_catalogue.py](../../tools/llmtool/tests/test_place_catalogue.py)
- [test_remote_route_setting_3718.py](../../tools/llmtool/tests/test_remote_route_setting_3718.py)
- [test_settings_migration.py](../../tools/llmtool/tests/test_settings_migration.py)

## 1. Fact-check against `main`

- **Fact 1 (#4139 step 8b and O-10)**: **[Read]** Confirmed in [place-ability-test-place-4139.md](place-ability-test-place-4139.md) (§4 step 8b, §5 O-10, and §6 `#4203`) and [session-runs-in-one-run-mechanism-4203.md](session-runs-in-one-run-mechanism-4203.md) (§7 O-10 and §8 `P-Retire`). Retirement of the old setting files and old names is the last part of step 8b, gated on Owner decision O-10, after Reviewer, Debug, and PM runs go through `place_run` on `local`.
- **Fact 2 (file list)**: **[Read]** Confirmed in [session-runs-in-one-run-mechanism-4203.md](session-runs-in-one-run-mechanism-4203.md) (§7 O-10 and §8 `P-Retire`): the four old user-level files are `claude-route.json`, `opencode-route.json`, `remote-test.json`, and `selfdev-test-backend.json`, and the seven product files named for `P-Retire` are `remote_route_setting.py`, `selfdev_test_backend.py`, `task_store.py`, `settings_migration.py`, `developer-routes.json`, `execution-resources.json`, and `remote_run_process.py`. Note from reading `developer-routes.json` on `main`: `routes.claude.remote_commands` is already absent in [developer-routes.json](../../tools/llmtool/developer-routes.json). Note from reading [developer_place_selection.py](../../tools/llmtool/llmtool/developer_place_selection.py): `_host` still translates `places.json` entries back into legacy host-entry field names (`config_dirs`, `opencode_data_dir`, `places`, `ssh_config`) for callers, and [remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py) (`build_remote_runner`, `_sandbox_plan`) still uses `config_dir`, `opencode_data_dir`, `agy_data_dir`, and `codex_home`.
- **Fact 3 (legacy view and new files)**: **[Read]** Partly confirmed, with an important distinction on `main`:
  - The new user-level files are `places.json` ([place_catalogue.py](../../tools/llmtool/llmtool/place_catalogue.py)) and `deployment.json` ([deployment_setting.py](../../tools/llmtool/llmtool/deployment_setting.py)), plus the endpoint-binding history `place-id-endpoints.json`.
  - When neither `places.json` nor `deployment.json` exists, `settings_migration.read_settings` builds a `View` from the four old files via `_legacy` and `_build`.
  - However, runtime callers on `main` do not all go through `settings_migration._legacy`: `settings_migration.developer_view` falls back directly to `remote_route_setting.read_route_setting`; `selfdev_test_backend.read_setting` falls back to `selfdev_test_backend.read_legacy_setting` when `test_place_selection.read` returns `None`; and `task_store.read_remote_test_hosts` falls back to `task_store.read_legacy_remote_test_hosts` when `test_place_selection.read` returns `None`.
  - When both new files exist alongside any old file in `OLD`, `settings_migration.read_new_settings` runs `_agree(view, _legacy(root, preview=True))` and refuses with `SETTINGS_LEGACY_CONFLICT` if they disagree. When only one of `places.json` or `deployment.json` exists, `read_new_settings` refuses with `SETTINGS_PAIR_INCOMPLETE`.

## 2. Inventory of old settings files and old names

### 2.1 Old user-level settings files

All four files live under the user configuration directory (`~/.config/llmtool/`).

#### 1. `claude-route.json` and 2. `opencode-route.json`

- **What each holds (field names only)** **[Read]** ([remote_route_setting.py](../../tools/llmtool/llmtool/remote_route_setting.py) docstring, `_selection`, `_checked_entry`):
  - Top-level keys: `route` (`"mac"` or `"remote"`), `host_entry` (single host object, when `route` is `"remote"`), `host_entries` (ordered list of host objects, when `several_hosts=True`), `full_to_mac` (`"on"` or `"off"`, optional with remote), `remote_commands` (`"on"` or `"off"`, optional).
  - Host entry keys (validated by `remote_developer_run._validate_host_entry`, **UNKNOWN** exact validator body): `host`, `user`, `repo_path`, `executable`, `config_dirs` (account-to-directory map), and optional `places`, `ssh_config`, `base`, `opencode_data_dir`, `agy_data_dir`, `port` (observed in `test_remote_route_setting_3718.py`).
- **Readers and writers (file · function)**:
  - **[Read]** Reader: [remote_route_setting.py](../../tools/llmtool/llmtool/remote_route_setting.py) `read_route_setting` (calls `_checked_path`, `_read_bytes`, `_parse`, `_selection`, `_checked_entry`, `_checked_entries`).
  - **[Read]** Reader: [settings_migration.py](../../tools/llmtool/llmtool/settings_migration.py) `_legacy` (calls `remote_route_setting.read_route_setting` for `ROUTES = ('claude', 'opencode')`), `developer_view` (calls `read_route_setting` when `NEW` files are absent).
  - **[Read]** Reader: [developer_place_selection.py](../../tools/llmtool/llmtool/developer_place_selection.py) `select` -> `migration.developer_view` -> `_legacy_selection`.
  - **[Read]** Writer: [settings_migration.py](../../tools/llmtool/llmtool/settings_migration.py) `convert(to_legacy=True)` -> `_reverse` + `_write` (writes `claude-route.json` and `opencode-route.json` with mode `0600` for rollback).
  - **UNKNOWN**: Direct callers of `remote_route_setting.read_route_setting` or `developer_place_selection.select` in `developer_routes/claude.py`, `opencode_direct_developer.py`, and `task_submission_cli.py` (not in `read_paths`).
- **What the new setting carries in its place** **[Read]**:
  - [place_catalogue.py](../../tools/llmtool/llmtool/place_catalogue.py) (`places.json`): each remote host becomes an `ssh` place (`id` such as `run-<n>`, `kind`, `host`, `user`, `ssh_config`, `repo_path`, `python`, `capacity` from `places`, `routes.<route>` with `executable`, `signin`, `confinement`). Auxiliary legacy keys (`base`, `opencode_data_dir`, `agy_data_dir`) are stored under `@legacy-<key>` in `signin` by `settings_migration._route_spec`.
  - [deployment_setting.py](../../tools/llmtool/llmtool/deployment_setting.py) (`deployment.json`): `roles.claude-developer` and `roles.opencode-developer` carry `places`, `overflow` (from `full_to_mac: "on"`), and `commands` (from `remote_commands: "on"`).
- **What a machine with only these old files does on `main`** **[Read]**:
  - `settings_migration.developer_view` reads the old file directly via `remote_route_setting.read_route_setting`; `settings_migration.read_settings` builds a `View` via `_legacy`. Absent file means Mac (`local`).

#### 3. `remote-test.json` (and companion `remote-test-host-names.json`)

- **What it holds (field names only)** **[Read]** ([task_store.py](../../tools/llmtool/llmtool/task_store.py) `REMOTE_TEST_HOST_KEYS`, `REMOTE_TEST_HOST_OPTIONS`, `read_legacy_remote_test_hosts`; [settings_migration.py](../../tools/llmtool/llmtool/settings_migration.py) `_preview_hosts`):
  - Single-host shape: `host`, `user`, `repo_path`, `python`, plus optional `connect_timeout`, `keepalive_interval`.
  - Multi-host shape: `default` (host name `ec2-<n>`) and `hosts` (list of 1–16 objects, each with `name` plus the host keys above).
  - Companion history file `remote-test-host-names.json`: `format` (`1`) and `hosts` (map of `ec2-<n>` to `[user, host]`).
- **Readers and writers (file · function)**:
  - **[Read]** Reader: [task_store.py](../../tools/llmtool/llmtool/task_store.py) `read_remote_test_hosts` -> `read_legacy_remote_test_hosts` (when `test_place_selection.read` returns `None`).
  - **[Read]** History reader/writer: [task_store.py](../../tools/llmtool/llmtool/task_store.py) `bind_remote_test_host_names`, `_read_host_history`.
  - **[Read]** Reader: [settings_migration.py](../../tools/llmtool/llmtool/settings_migration.py) `_legacy` (calls `_preview_hosts` in preview mode or `task_store.read_legacy_remote_test_hosts` otherwise) and `_check_history` (calls `task_store.bind_remote_test_host_names(..., record=False)`).
  - **[Read]** Writer: [settings_migration.py](../../tools/llmtool/llmtool/settings_migration.py) `convert(to_legacy=True)` -> `_reverse` + `_write` (writes `remote-test.json` with mode `0600`).
  - **UNKNOWN**: Callers of `read_remote_test_hosts` in `remote_test_part1.py`, `remote_test_part2.py`, `remote_test.py`, `task_advance.py`, or `test_place_selection.py` (not in `read_paths`).
- **What the new setting carries in its place** **[Read]**:
  - `places.json`: each test host becomes an `ssh` place (`id` `test-<n>` from `ec2-<n>`, `kind`, `host`, `user`, `repo_path`, `python`, `connect_timeout`, `keepalive_interval`, `capacity: 1`, `routes: {"claude": UNAVAILABLE}`).
  - `place-id-endpoints.json` ([place_catalogue.py](../../tools/llmtool/llmtool/place_catalogue.py) `_bind_place_ids`): replaces `remote-test-host-names.json` for binding place IDs to endpoints.
  - `deployment.json`: `tests.exact_head` holds the ordered list of place IDs (default first).
- **What a machine with only `remote-test.json` does on `main`** **[Read]**:
  - `task_store.read_remote_test_hosts` calls `read_legacy_remote_test_hosts`, returning `(default, hosts)` with `ec2-<n>` names, and `bind_remote_test_host_names` enforces/records `remote-test-host-names.json`.

#### 4. `selfdev-test-backend.json`

- **What it holds (field names only)** **[Read]** ([selfdev_test_backend.py](../../tools/llmtool/llmtool/selfdev_test_backend.py) `ALLOWED_KEYS`, `IGNORED_KEYS`, `read_legacy_setting`):
  - `backend` (`"ec2"`, `"github-hosted"`, or `"local"`), `local_risk_acknowledged` (boolean `true`, required iff `backend == "local"`), and ignored legacy key `ec2_busy_limit`.
- **Readers and writers (file · function)**:
  - **[Read]** Reader: [selfdev_test_backend.py](../../tools/llmtool/llmtool/selfdev_test_backend.py) `read_setting` -> `read_legacy_setting` (when `_paired` / `test_place_selection.read` returns `None`), `read_backend`, `switch_to_hosted_instruction`, `switch_to_ec2_instruction`.
  - **[Read]** Reader: [settings_migration.py](../../tools/llmtool/llmtool/settings_migration.py) `_legacy` (calls `backend.read_legacy_setting`).
  - **[Read]** Writer: [settings_migration.py](../../tools/llmtool/llmtool/settings_migration.py) `convert(to_legacy=True)` -> `_reverse` + `_write` (writes `selfdev-test-backend.json` with mode `0600`).
  - **UNKNOWN**: Callers in `task_advance.py` and `test_place_selection.py` (not in `read_paths`; cited in [place-ability-test-place-4139.md](place-ability-test-place-4139.md) §2.2).
- **What the new setting carries in its place** **[Read]**:
  - `places.json`: a `ci` place (`id: "suite"`, `kind: "ci"`, `workflow: ".github/workflows/llmtool-remote-test.yml"`) for hosted runs, `ssh` places for SSH test hosts, or `local` place.
  - `deployment.json`: `tests.exact_head` (ordered place IDs) and `tests.local_risk_acknowledged` (required `true` if any `local` place is in `exact_head` or `in_run`).
- **What a machine with only `selfdev-test-backend.json` does on `main`** **[Read]**:
  - `selfdev_test_backend.read_setting` calls `read_legacy_setting`, defaulting to `ec2` when the file is absent.

### 2.2 Old names in settings, code and repository files

| Old name | Where it lives | Readers / writers (`file · function`) | New setting / name | Behaviour on `main` with old files only |
|---|---|---|---|---|
| `route: "mac"` (and `route: "remote"`) | `claude-route.json`, `opencode-route.json` | **[Read]** `remote_route_setting.py` `_selection`; `settings_migration.py` `_build`, `_reverse`; `developer_place_selection.py` `_legacy_selection` | `deployment.json` `roles.<role>.places` naming `local` (or `ssh` place IDs) | **[Read]** `route: "mac"` maps to `local` in `settings_migration._build` and `MAC` in `developer_place_selection.Selection.result`. |
| `full_to_mac` | `claude-route.json`, `opencode-route.json` | **[Read]** `remote_route_setting.py` `_full_to_mac`, `_selection`; `settings_migration.py` `_build`, `_reverse`; `developer_place_selection.py` `_legacy_selection` | `deployment.json` `roles.<role>.overflow: "local"` | **[Read]** `"on"` enables overflow to Mac when all remote hosts are full. |
| `remote_commands` | `claude-route.json`, `opencode-route.json`; formerly `developer-routes.json` `routes.claude.remote_commands` | **[Read]** `remote_route_setting.py` `_remote_commands`, `_selection`; `settings_migration.py` `legacy_commands`; `developer_place_selection.py` `_legacy_selection`. **[Read]** Already absent in `developer-routes.json`. **UNKNOWN** `claude_run_commands.py` / `developer_routes/claude.py` | `deployment.json` `roles.<role>.commands: {<place_id>: "on"}` | **[Read]** On `main`, `legacy_commands` maps `"on"` on remote hosts to `commands.<place_id> = "on"`; `developer_place_selection.Selection.decide` uses `legacy_enabled`. |
| Legacy host-entry keys (`config_dirs`, `places`, `base`, `opencode_data_dir`, `agy_data_dir`) and `remote_run_process.py` (`config_dir`, `opencode_data_dir`, `agy_data_dir`, `codex_home`) | `claude-route.json`, `opencode-route.json`, `developer_place_selection.py`, `remote_run_process.py` | **[Read]** `settings_migration.py` `_route_spec`, `_entry`; `developer_place_selection.py` `_host`; `remote_run_process.py` `_sandbox_plan`, `build_remote_runner` | `places.json` `routes.<route>` (`signin`, `capacity`, `confinement`). `remote_run_process.py` parameter names remain until `P-Retire`. | **[Read]** `settings_migration._route_spec` preserves `base`, `opencode_data_dir`, `agy_data_dir` as `@legacy-*` entries in `signin` so `--to-legacy` is lossless. |
| `ec2`, `github-hosted`, `BACKEND_EC2`, `BACKEND_GITHUB_HOSTED`, `ec2_busy_limit`, `switch_to_ec2_instruction` | `selfdev-test-backend.json`, `selfdev_test_backend.py`, `task_store.py` | **[Read]** `selfdev_test_backend.py` `read_legacy_setting`, `attempt_backend`, `switch_to_ec2_instruction`; `task_store.py` `_remote_test_receipt_stamp`, `later_remote_test_host_outcome`, `_valid_remote_test_host_fields`; `settings_migration.py` `_build`, `_reverse` | `places.json` place `kind` (`ssh`, `ci`, `local`) and `deployment.json` `tests.exact_head` | **[Read]** `selfdev_test_backend.read_setting` returns `backend` (`ec2` by default); `attempt_backend` classifies old receipts by `actions` / `command_digest`. |
| `ec2-<n>` (`REMOTE_TEST_DEFAULT_HOST`, `REMOTE_TEST_HOST_NAME`) | `remote-test.json`, `remote-test-host-names.json`, `task_store.py` (receipts & outcomes) | **[Read]** `task_store.py` `valid_remote_test_host`, `read_legacy_remote_test_hosts`, `bind_remote_test_host_names`; `settings_migration.py` `_checked`, `_check_history`, `_build`, `_reverse` | `places.json` `test-<n>` (bound in `place-id-endpoints.json`); `ec2-<n>` kept as read-only aliases for old receipts | **[Read]** `read_legacy_remote_test_hosts` returns `ec2-<n>`; `settings_migration.View.aliases` maps `ec2-<n>` -> `test-<n>`. |
| `local-mac`, `aws-ec2`, `aws-ec2-2` | [execution-resources.json](../../tools/llmtool/execution-resources.json) | **[Read]** Static inventory only (`remote_development_authority: "NOT_GRANTED"`). No reader in `read_paths` uses it for decisions. | Neutral place IDs or updated non-vendor inventory ids (informational only) | **[Read]** Informational file only; no effect on runtime behaviour. |

## 3. Tests that pin the old files and the legacy view

- **[Read]** [test_remote_route_setting_3718.py](../../tools/llmtool/tests/test_remote_route_setting_3718.py): pins `remote_route_setting.read_route_setting` (absent file -> Mac, `{"route": "mac"}`, `{"route": "remote", "host_entry": ...}`, malformed shapes, non-regular/FIFO/symlink/ownership/size checks).
- **[Read]** [test_settings_migration.py](../../tools/llmtool/tests/test_settings_migration.py): pins `settings_migration` (`read_settings` legacy view, `convert --dry-run` / `--write` / `--to-legacy`, `SETTINGS_FILE_EXISTS`, `SETTINGS_LEGACY_CONFLICT`, `ec2-<n>` <-> `test-<n>` aliases, `local_risk_acknowledged`, `github-hosted`).
- **[Read]** [test_place_catalogue.py](../../tools/llmtool/tests/test_place_catalogue.py) (`ReaderIsolationTest.test_exact_reader_users_including_developer_selection`): pins the exact set of modules importing `place_catalogue`, `deployment_setting`, and `settings_migration`.
- **[Read]** [test_deployment_setting.py](../../tools/llmtool/tests/test_deployment_setting.py): pins `deployment_setting.read_deployment_setting` and `command_ability` (`PLACE_CANNOT_CONFINE_COMMANDS`, `DEPLOYMENT_LOCAL_ACK_REQUIRED`, `DEPLOYMENT_READ_ONLY_COMMANDS`).
- **UNKNOWN**: Test files outside `read_paths` (such as `test_remote_test.py`, `test_selfdev_test_backend_places.py`, and route delegate tests) were not read in this session.

## 4. Retirement options

**[Reasoning]** Below are three options for what retiring the old files and old names means, once `#4201`, `#4202`, and the `place_run` work in `#4203` are complete.

### Option A: Legacy-view-only grace period, then refuse

1. **What it means**: Remove direct legacy fallbacks so old files are accepted *only* through `settings_migration` (either by requiring `--write` or reading via `settings_migration.read_settings`) for a stated grace period, after which legacy files are refused.
2. **What changes (file · function)**:
   - `settings_migration.py` (`developer_view`): remove direct `remote_route_setting.read_route_setting` fallback and route through `read_settings` (or warn/fail if un-migrated after the grace window).
   - `selfdev_test_backend.py` (`read_setting`) and `task_store.py` (`read_remote_test_hosts`): route absent `test_place_selection` through `settings_migration.read_settings` during the grace period, then refuse in phase 2.
   - Phase 2 matches Option B below.
3. **Effect on a machine with only old files**:
   - During the grace period, a machine with only old files still works (provided all four old files are consistent with `settings_migration._legacy`), but any partial/inconsistent old setup surfaces immediately. After the grace period, it is refused until `settings_migration --write` is run.
4. **Way back**:
   - Revert the phase-1 or phase-2 commit; if `places.json` / `deployment.json` were written, `python -m llmtool.settings_migration --to-legacy` restores the old files.

### Option B: Hard refusal of old files and removal of old names (Recommended)

1. **What it means**: Once pre-retirement checks (§5) confirm every active machine has `places.json` and `deployment.json`, retire the four old files and the old names in one step. Any old file present (alone or alongside the new files) is refused with a fixed error naming `places.json`, `deployment.json`, and `python -m llmtool.settings_migration --write`. Old receipt aliases (`ec2-<n>`) remain read-only so historical Task records stay valid.
2. **What changes (file · function)**:
   - `remote_route_setting.py`: retire `read_route_setting` (or replace with a refusal returning a fixed code naming `deployment.json` / `places.json` for callers, and remove `full_to_mac` / `remote_commands` / `route: "mac"` parsing).
   - `selfdev_test_backend.py`: retire `read_legacy_setting`, `BACKEND_EC2`, `BACKEND_GITHUB_HOSTED`, `ec2_busy_limit`, and `switch_to_ec2_instruction`; `read_setting` and `read_backend` require `test_place_selection` (`deployment.json` + `places.json`) and refuse otherwise; `attempt_backend` keeps read-only classification of historical receipts.
   - `task_store.py`: retire `read_legacy_remote_test_hosts` and `remote-test.json` reading; `read_remote_test_hosts` requires `test_place_selection`; keep `REMOTE_TEST_HOST_NAME` / `valid_remote_test_host` read-only for historical `remote_test_receipts` and `remote_test_outcomes`.
   - `settings_migration.py`: remove `_legacy` fallback in `read_settings` and `developer_view`; refuse if any `OLD` file is present (instead of `_agree`), while keeping `--write` (if needed as an explicit one-shot import) or retiring the converter after migration.
   - `developer-routes.json`: keep `remote_commands` absent (already absent on `main`).
   - `execution-resources.json`: replace or remove `local-mac`, `aws-ec2`, `aws-ec2-2` ids if still present.
   - `remote_run_process.py`: retire legacy parameter/field names (`config_dir`, `opencode_data_dir`, `agy_data_dir`, `claude_commands`, `opencode_commands`) once all callers pass neutral `place_run` / `places.json` route specs.
3. **Effect on a machine with only old files**:
   - Every Developer dispatch, `task advance` test-place lookup, and `settings_migration.read_settings` refuses immediately with a fixed code directing the user to run `python -m llmtool.settings_migration --write` (or create `places.json` and `deployment.json`). Nothing falls back to `local` or `ec2`.
4. **Way back**:
   - Revert the retirement commit and, if old files were removed, run `python -m llmtool.settings_migration --to-legacy` (from a pre-retirement checkout) to regenerate `claude-route.json`, `opencode-route.json`, `remote-test.json`, and `selfdev-test-backend.json`.

### Option C: Retire old names in code/repo only; keep reading old user files indefinitely

1. **What it means**: Remove `switch_to_ec2_instruction`, `execution-resources.json` vendor/machine ids, and `developer-routes.json` `remote_commands`, and rename internal `remote_run_process.py` parameters, but leave `_legacy` / `read_legacy_*` readers active forever.
2. **What changes**: Only `execution-resources.json`, `selfdev_test_backend.py` (`switch_to_ec2_instruction`), and `remote_run_process.py` parameter names.
3. **Effect on a machine with only old files**: No change; old files keep working indefinitely, which leaves two parallel settings schemas (`OLD` and `NEW`) permanently in `task_store.py`, `selfdev_test_backend.py`, and `remote_route_setting.py`.
4. **Way back**: Revert the commit.

### Recommendation

**[Reasoning]** **Recommend Option B** (hard refusal of the four old files and removal of old names, while keeping `ec2-<n>` receipt aliases read-only), executed *only after* the pre-retirement checks in §5 pass on every machine in use. Option B eliminates the dual-schema maintenance and `SETTINGS_LEGACY_CONFLICT` surface cleanly while keeping historical Task records readable.

## 5. Pre-retirement checks on machines in use

**[Reasoning]** Before retiring the old files (Option B), run these checks on every machine where llmtool runs (without naming any machine, account, or path here):

1. **New files exist with valid permissions and pass validation**: Verify `places.json` and `deployment.json` exist in the user config directory with mode `0600`, owned by the user, and `python -m llmtool.settings_migration --dry-run` / `read_settings()` succeeds with no `SETTINGS_PAIR_INCOMPLETE` or `SETTINGS_LEGACY_CONFLICT` error.
2. **All active roles and test places resolve**: Verify `deployment.json` assigns every active Developer role, Reviewer/Debug role, `pm`, and `tests.exact_head` (and `tests.in_run` if used) to valid IDs in `places.json`.
3. **Endpoint bindings and in-flight Tasks are clean**: Verify `place-id-endpoints.json` has recorded the active place IDs without `PLACE_CATALOGUE_ENDPOINT_CHANGED`, and no active in-flight Task depends on un-migrated legacy host-config files.
4. **Old files backed up and removed**: After verifying `places.json` and `deployment.json` match the intended deployment, archive/remove the four old files (`claude-route.json`, `opencode-route.json`, `remote-test.json`, `selfdev-test-backend.json`) so no stale old file triggers a refusal after retirement.

## 6. The one question for the Owner

**[Reasoning]**

> **Question for the Owner (O-10):** Once all roles run through `place_run` and every machine in use has `places.json` and `deployment.json` verified (§5), how should we retire the four old setting files (`claude-route.json`, `opencode-route.json`, `remote-test.json`, `selfdev-test-backend.json`) and their old names?
>
> - **Option B (Recommended):** Refuse the four old files outright with a message pointing to `places.json` / `deployment.json` (and `settings_migration --write`), remove the old names (`route: "mac"`, `full_to_mac`, `remote_commands`, `ec2`/`github-hosted`, `switch_to_ec2_instruction`, `execution-resources.json` machine IDs, and legacy `remote_run_process.py` parameter names), and keep `ec2-<n>` read-only as aliases for historical Task receipts.
> - **Option A:** Route all old-file reads through `settings_migration`'s legacy view for a stated grace period first, then switch to Option B's refusal.
> - **Option C:** Retire only the old names in repo/code and keep reading the old user files indefinitely.

## 7. Proposed package split

**[Reasoning]** Splitting `P-Retire` into two sequential packages keeps changes focused and easy to review and revert:

| Package | Scope | Product files | Test files | Depends on |
|---|---|---|---|---|
| **P-Retire-1** | Retire the four old user-level files and legacy readers (`claude-route.json`, `opencode-route.json`, `remote-test.json`, `selfdev-test-backend.json`); keep `ec2-<n>` receipt aliases read-only | `tools/llmtool/llmtool/remote_route_setting.py`, `tools/llmtool/llmtool/selfdev_test_backend.py`, `tools/llmtool/llmtool/task_store.py`, `tools/llmtool/llmtool/settings_migration.py` | `tools/llmtool/tests/test_remote_route_setting_3718.py`, `tools/llmtool/tests/test_settings_migration.py`, `tools/llmtool/tests/test_place_catalogue.py`, backend/store tests (**UNKNOWN** exact names) | `#4201`, `#4202`, `P-PM`, `P-Sess-2`, §5 checks, and Owner decision **O-10** |
| **P-Retire-2** | Retire old names in repo config and remote runner (`developer-routes.json`, `execution-resources.json`, `remote_run_process.py`) | `tools/llmtool/developer-routes.json`, `tools/llmtool/execution-resources.json`, `tools/llmtool/llmtool/remote_run_process.py` | Remote runner / route config tests (**UNKNOWN** exact names) | **P-Retire-1** (and callers in `developer_place_selection.py` / `place_run.py` already updated) |
