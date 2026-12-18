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

## A13.4 Scope and Exit Evidence Status

Pull request numbers for merged items are marked `UNKNOWN` because neither the task request nor the read files state them.

| Kind | Item | Status | Pull request | Summary |
| --- | --- | --- | --- | --- |
| Scope | npm as primary end-user installation channel (retain Python core; user brings Python) | missing | — | No npm package, launcher, or install-record code is in the read files, and `docs/guides/a13-install-guide-draft.md` records the package name, install scope, CLI invocation, and dependency provisioning as `UNKNOWN`. |
| Scope | Guided first-run setup (interactive human path, #3094) | missing | — | `docs/guides/a13-install-guide-draft.md` states that a guided question-and-answer form of `setup` is not yet on `main`. |
| Scope | Reconfiguration | in work | — | `tools/llmtool/llmtool/user_config_plan.py` (`build_user_config_plan`, `_plan_routes`, `_plan_single_ai_mode`) and `tools/llmtool/llmtool/user_config_places_plan.py` (`plan_extra_files`) plan updates to existing route, mode, place, and deployment files, while `_plan_policy` keeps an existing policy unchanged and interactive reconfiguration is missing. |
| Scope | Equivalent noninteractive path for AI agents | merged | UNKNOWN | `tools/llmtool/llmtool/setup_cli.py` (`add_setup_parser`, `run_setup`, `_apply_plan`) and `tools/llmtool/llmtool/setup_plan.py` (`build_setup_plan`) implement non-interactive `setup --plan` and `setup --apply --plan-digest`. |
| Scope | Single-AI or several AIs | merged | UNKNOWN | `tools/llmtool/llmtool/user_config_plan.py` (`_check_document`, `_plan_single_ai_mode`, `_build_plan`) validates the optional `single_ai_mode` boolean and plans `single-ai-mode.json` in the per-user home configuration directory. |
| Scope | Providers, models, and roles (and all-paused policy) | in work | — | `tools/llmtool/llmtool/policy_template.py` (`build_all_paused_policy`) and `tools/llmtool/llmtool/user_config_plan.py` (`_plan_policy`, `_plan_routes`, `_apply_routes`) plan an all-paused policy and `agy` or existing `gw-agent` routes, while other providers, models, and role bindings are `UNKNOWN`. |
| Scope | Execution place with hosts and places, and test back end (via `places` and `deployment`) | merged | UNKNOWN | `tools/llmtool/llmtool/user_config_plan.py` (`_build_plan`) and `tools/llmtool/llmtool/user_config_places_plan.py` (`plan_extra_files`) validate and plan `places.json` and `deployment.json` against the place catalogue and deployment checks. |
| Scope | GitHub identity | in work | — | `tools/llmtool/llmtool/user_config_plan.py` (`_plan_policy`) checks repository reference patterns and `tools/llmtool/llmtool/setup_plan.py` (`_UnscopedReaders`, `_project_register_step`) treats the GitHub user reader as unscoped during planning, leaving interactive GitHub identity setup `UNKNOWN`. |
| Scope | Project registration | merged | UNKNOWN | `tools/llmtool/llmtool/setup_plan.py` (`build_setup_plan`, `_project_register_step`) and `tools/llmtool/llmtool/setup_cli.py` (`_apply_step`, `run_setup`) plan and commit project registration using the merged registration modules. |
| Scope | Data directories | missing | — | `tools/llmtool/llmtool/user_config_plan.py` (`_resolve_directory`) resolves only the per-user configuration directory, and general data-directory configuration is `UNKNOWN` in the read files. |
| Scope | Doctor (reuse merged doctor) | merged | UNKNOWN | `tools/llmtool/llmtool/setup_plan.py` (`build_setup_plan`) calls `doctor.readiness` and `tools/llmtool/llmtool/setup_cli.py` (`run_setup`, `_format_text`, `_plan_json`) reports readiness and blocks `--apply` on required failures. |
| Scope | Supported platforms (macOS Intel/ARM, Linux x86_64/ARM64 as verified; Windows deferred) | missing | — | `docs/guides/a13-install-guide-draft.md` records that no clean-machine platform verification has run and native Windows support remains deferred. |
| Exit evidence | Install from a locally packed npm artifact on a clean supported machine | missing | — | `docs/guides/a13-install-guide-draft.md` states that no npm package, local pack, or clean-machine install has occurred. |
| Exit evidence | Setup, preview/apply, registration, and doctor work with no original repo, no Owner-specific path, and no internal file edits | in work | — | `tools/llmtool/llmtool/setup_cli.py` (`run_setup`), `tools/llmtool/llmtool/setup_plan.py` (`build_setup_plan`), `tools/llmtool/llmtool/user_config_plan.py` (`build_user_config_plan`), and `tools/llmtool/llmtool/policy_template.py` (`build_all_paused_policy`) run without Owner-specific paths, but clean-machine execution without the original repository is not yet shown. |
| Exit evidence | Interruption recovery | missing | — | `tools/llmtool/llmtool/setup_cli.py` (`_apply_plan`) halts at the first step refusal and marks later steps `not_attempted`, while full interruption recovery across interrupted runs is `UNKNOWN`. |
| Exit evidence | Human and noninteractive paths each shown once | missing | — | Only the non-interactive path exists in `tools/llmtool/llmtool/setup_cli.py` (`run_setup`), the guided human path is not yet on `main`, and neither path has been demonstrated on a clean installed machine. |
| Exit evidence | Paused/blocked readiness where authorization or prerequisites are missing | in work | — | `tools/llmtool/llmtool/policy_template.py` (`build_all_paused_policy`), `tools/llmtool/llmtool/setup_plan.py` (`SetupPlan.appliable`), and `tools/llmtool/llmtool/setup_cli.py` (`run_setup`) enforce paused defaults and `SETUP_CLI_PLAN_NOT_APPLIABLE`, but clean-machine exit evidence is not yet recorded. |
| Exit evidence | Public npm publication and package-name availability separately verified/authorized | missing | — | `docs/guides/a13-install-guide-draft.md` records the package name as `UNKNOWN` pending an Owner release decision and states no public publication or verification has occurred. |

## What is still missing before exit evidence

- **npm packaging and launcher:** Packaging, the CLI entry point, install-record handling, and how a clean user Python obtains core runtime dependencies (`UNKNOWN` in the read files).
- **Guided human setup and reconfiguration:** An interactive question-and-answer `setup` flow and interactive reconfiguration of existing policy/route settings (`docs/guides/a13-install-guide-draft.md` notes guided `setup` is not yet on `main`).
- **Interruption recovery:** Resumable recovery across an interrupted setup or apply run (`UNKNOWN` in the read files beyond `_apply_plan` stopping on first refusal in `tools/llmtool/llmtool/setup_cli.py`).
- **Providers, models, and roles:** Support in setup planning for providers, models, and role bindings beyond `agy` and updating an existing `gw-agent` profile (`UNKNOWN` in the read files).
- **Data directories:** Setup and doctor coverage for user/project data directories beyond the per-user configuration directory resolved by `_resolve_directory` in `tools/llmtool/llmtool/user_config_plan.py` (`UNKNOWN` in the read files).
- **GitHub identity onboarding:** Interactive or guided GitHub identity configuration (`UNKNOWN` in the read files).
- **Clean-machine validation:** Installing from a locally packed npm artifact on clean supported macOS and Linux machines and exercising human setup, non-interactive setup, preview/apply, interruption recovery, registration, doctor, and paused/blocked readiness without the original repository or internal file edits.
- **Release verification and authorization:** Separate Owner release decision and verification for the npm package name, package-name availability, and public npm publication (`UNKNOWN` in the read files).
