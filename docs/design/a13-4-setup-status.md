# A13.4 Setup and Packaging Status

**Status record only.** This page is a status record of the A13.4 Roadmap row against the authorized read set and decides nothing. It changes no policy, design, or Roadmap entry (`tools/llmtool/ROADMAP.md` is unchanged).

Sources read:
- `tools/llmtool/ROADMAP.md` (A13.4 milestone row)
- `docs/guides/a13-install-guide-draft.md`
- `tools/llmtool/llmtool/policy_template.py`
- `tools/llmtool/llmtool/setup_cli.py`
- `tools/llmtool/llmtool/setup_plan.py`
- `tools/llmtool/llmtool/user_config_places_plan.py`
- `tools/llmtool/llmtool/user_config_plan.py`
- `tools/llmtool/npm/package.json`
- `tools/llmtool/npm/bin/llmtool.js`
- `tools/llmtool/llmtool/roles_cli.py`
- `docs/design/a13-4-github-identity.md`
- `docs/guides/a13-4-clean-machine-check.md`
- `tools/llmtool/llmtool/setup_data_dirs.py`
- `tools/llmtool/tests/test_setup_interrupt_recovery_3094.py`

## A13.4 Scope and Exit Evidence Status

| Kind | Item | Status | Pull request | Summary |
| --- | --- | --- | --- | --- |
| Scope | npm as primary end-user installation channel (retain Python core; user brings Python) | in work | — | The package files exist under `tools/llmtool/npm` (`package.json` and the `bin/llmtool.js` launcher, `main` and `choosePython`), while a locally packed install on a clean machine is still missing. |
| Scope | Guided first-run setup (interactive human path, #3094) | merged | 4561 | The guided question-and-answer form of `setup` merged in pull request 4561; only its clean-machine showing is still missing. |
| Scope | Reconfiguration | in work | — | `tools/llmtool/llmtool/user_config_plan.py` (`build_user_config_plan`, `_plan_routes`, `_plan_single_ai_mode`) and `tools/llmtool/llmtool/user_config_places_plan.py` (`plan_extra_files`) plan updates to existing route, mode, place, and deployment files, while `_plan_policy` keeps an existing policy unchanged and interactive reconfiguration is missing. |
| Scope | Equivalent noninteractive path for AI agents | merged | not stated in this request | `tools/llmtool/llmtool/setup_cli.py` (`add_setup_parser`, `run_setup`, `_apply_plan`) and `tools/llmtool/llmtool/setup_plan.py` (`build_setup_plan`) implement non-interactive `setup --plan` and `setup --apply --plan-digest`. |
| Scope | Single-AI or several AIs | merged | not stated in this request | `tools/llmtool/llmtool/user_config_plan.py` (`_check_document`, `_plan_single_ai_mode`, `_build_plan`) validates the optional `single_ai_mode` boolean and plans `single-ai-mode.json` in the per-user home configuration directory. |
| Scope | Providers, models, and roles (and all-paused policy) | in work | — | `tools/llmtool/llmtool/policy_template.py` (`build_all_paused_policy`) and `tools/llmtool/llmtool/user_config_plan.py` (`_plan_policy`, `_plan_routes`, `_apply_routes`) plan an all-paused policy and `agy` or existing `gw-agent` routes. The read-only report exists as `llmtool roles` (`tools/llmtool/llmtool/roles_cli.py`: `role_lines`, `run_roles`), while other providers, models, and role bindings are `UNKNOWN`. |
| Scope | Execution place with hosts and places, and test back end (via `places` and `deployment`) | merged | not stated in this request | `tools/llmtool/llmtool/user_config_plan.py` (`_build_plan`) and `tools/llmtool/llmtool/user_config_places_plan.py` (`plan_extra_files`) validate and plan `places.json` and `deployment.json` against the place catalogue and deployment checks. |
| Scope | GitHub identity | in work | 4571 | `tools/llmtool/llmtool/user_config_plan.py` (`_plan_policy`) checks repository reference patterns and `tools/llmtool/llmtool/setup_plan.py` (`_UnscopedReaders`, `_project_register_step`) treats the GitHub user reader as unscoped during planning. The design note `docs/design/a13-4-github-identity.md` merged in pull request 4571; its recommended first piece—a read-only, non-secret GitHub identity readiness check in `doctor.readiness` (`owner_anchors.preflight` / `owner_anchors.load_owner_anchors` and `github_identity.ai_gh_config_dir` directory check)—is not yet started. |
| Scope | Project registration | merged | not stated in this request | `tools/llmtool/llmtool/setup_plan.py` (`build_setup_plan`, `_project_register_step`) and `tools/llmtool/llmtool/setup_cli.py` (`_apply_step`, `run_setup`) plan and commit project registration using the merged registration modules. |
| Scope | Data directories | in work | 4569 | The data directories design note merged in pull request 4566, and the setup step (`tools/llmtool/llmtool/setup_data_dirs.py`: `plan_data_directories`, `apply_data_directories_plan`) merged in pull request 4569 for the standard per-user directories (`config`, `project_registry`, `task_store`, `diagnostics`), with custom locations and backup locations still left for later as its note says. |
| Scope | Doctor (reuse merged doctor) | merged | not stated in this request | `tools/llmtool/llmtool/setup_plan.py` (`build_setup_plan`) calls `doctor.readiness` and `tools/llmtool/llmtool/setup_cli.py` (`run_setup`, `_format_text`, `_plan_json`) reports readiness and blocks `--apply` on required failures. |
| Scope | Supported platforms (macOS Intel/ARM, Linux x86_64/ARM64 as verified; Windows deferred) | missing | — | `docs/guides/a13-install-guide-draft.md` records that no clean-machine platform verification has run and native Windows support remains deferred. |
| Exit evidence | Install from a locally packed npm artifact on a clean supported machine | missing | 4574 | The package files exist under `tools/llmtool/npm` (`package.json` and the `bin/llmtool.js` launcher, `main` and `choosePython`), and `docs/guides/a13-4-clean-machine-check.md` (pull request 4574) gives the steps to follow, while the clean-machine evidence itself is still missing. |
| Exit evidence | Setup, preview/apply, registration, and doctor work with no original repo, no Owner-specific path, and no internal file edits | in work | 4574 | `tools/llmtool/llmtool/setup_cli.py` (`run_setup`), `tools/llmtool/llmtool/setup_plan.py` (`build_setup_plan`), `tools/llmtool/llmtool/user_config_plan.py` (`build_user_config_plan`), and `tools/llmtool/llmtool/policy_template.py` (`build_all_paused_policy`) run without Owner-specific paths, and `docs/guides/a13-4-clean-machine-check.md` (pull request 4574) gives the steps to follow, while clean-machine evidence itself is still missing. |
| Exit evidence | Interruption recovery | in work | 4568, 4574 | `tools/llmtool/llmtool/setup_cli.py` (`_apply_plan`) halts at the first step refusal and marks later steps `not_attempted`. Interruption recovery across interrupted `setup --apply` runs is shown by tests merged in pull request 4568 (`tools/llmtool/tests/test_setup_interrupt_recovery_3094.py`: `SetupInterruptRecoveryTests`, `test_stop_after_some_user_config_files_converges`, `test_stop_between_user_config_and_registration_converges`, `test_holder_killed_while_holding_the_lock_converges`), while its clean-machine showing—following `docs/guides/a13-4-clean-machine-check.md` (pull request 4574)—is still missing. |
| Exit evidence | Human and noninteractive paths each shown once | in work | 4561, 4574 | The non-interactive path exists in `tools/llmtool/llmtool/setup_cli.py` (`run_setup`) and the guided human path merged in pull request 4561; `docs/guides/a13-4-clean-machine-check.md` (pull request 4574) gives the steps to follow, while clean-machine evidence itself is still missing. |
| Exit evidence | Paused/blocked readiness where authorization or prerequisites are missing | in work | 4574 | `tools/llmtool/llmtool/policy_template.py` (`build_all_paused_policy`), `tools/llmtool/llmtool/setup_plan.py` (`SetupPlan.appliable`), and `tools/llmtool/llmtool/setup_cli.py` (`run_setup`) enforce paused defaults and `SETUP_CLI_PLAN_NOT_APPLIABLE`, and `docs/guides/a13-4-clean-machine-check.md` (pull request 4574) gives the steps to follow, while clean-machine evidence itself is still missing. |
| Exit evidence | Public npm publication and package-name availability separately verified/authorized | missing | — | `docs/guides/a13-install-guide-draft.md` records the package name as `UNKNOWN` pending an Owner release decision and states no public publication or verification has occurred. |

## Merged design notes

- **Data directories:** design note merged in pull request 4566; the standard per-user setup step (`tools/llmtool/llmtool/setup_data_dirs.py`) merged in pull request 4569.
- **Providers, models, and roles:** design note `docs/design/a13-4-providers-models-roles.md` merged in pull request 4567; the read-only report exists as `llmtool roles`.
- **GitHub identity:** design note `docs/design/a13-4-github-identity.md` merged in pull request 4571.

## What is still missing before exit evidence

- **Locally packed npm install:** The package files exist under `tools/llmtool/npm` (`package.json` and the `bin/llmtool.js` launcher); `docs/guides/a13-4-clean-machine-check.md` (pull request 4574) gives the steps to follow, while a locally packed install and evidence on a clean machine remain missing.
- **Guided human setup and reconfiguration:** The guided question-and-answer `setup` form merged in pull request 4561 and only its clean-machine showing (following `docs/guides/a13-4-clean-machine-check.md`, pull request 4574) is still missing; interactive reconfiguration of existing policy/route settings remains missing.
- **Interruption recovery:** Shown by tests merged in pull request 4568 (`tools/llmtool/tests/test_setup_interrupt_recovery_3094.py`: `SetupInterruptRecoveryTests`), while its clean-machine showing (following `docs/guides/a13-4-clean-machine-check.md`, pull request 4574) remains missing.
- **Providers, models, and roles:** The design note merged in pull request 4567 and the read-only report exists as `llmtool roles` (`tools/llmtool/llmtool/roles_cli.py`: `role_lines`, `run_roles`). Showing that report from setup or doctor, and support in setup planning for providers, models, and role bindings beyond `agy` and updating an existing `gw-agent` profile, remain missing (`UNKNOWN` in the read files).
- **Data directories:** The design note merged in pull request 4566, and the setup step (`tools/llmtool/llmtool/setup_data_dirs.py`: `plan_data_directories`, `apply_data_directories_plan`) merged in pull request 4569 for the standard per-user directories; custom locations and backup locations remain left for later as its note says.
- **GitHub identity onboarding:** The design note `docs/design/a13-4-github-identity.md` merged in pull request 4571; its recommended first piece—a read-only, non-secret GitHub identity readiness check in `doctor.readiness` (`owner_anchors.preflight` / `owner_anchors.load_owner_anchors` and `github_identity.ai_gh_config_dir`)—is not yet started.
- **Clean-machine validation:** `docs/guides/a13-4-clean-machine-check.md` (pull request 4574) gives the steps to follow for installing from a locally packed npm artifact on clean supported macOS and Linux machines and exercising human setup, non-interactive setup, preview/apply, interruption recovery, registration, doctor, and paused/blocked readiness without the original repository or internal file edits; the clean-machine runs and exit evidence themselves remain missing.
- **Release verification and authorization:** Separate Owner release decision and verification for the npm package name, package-name availability, and public npm publication (`UNKNOWN` in the read files).
