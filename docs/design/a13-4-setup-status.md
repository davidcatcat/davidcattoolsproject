# A13.4 Setup and Packaging Status

**Status record only.** This page is a status record of the A13.4 Roadmap row against the authorized read set and decides nothing. It changes no policy, design, or Roadmap entry (`tools/llmtool/ROADMAP.md` is unchanged).

Sources read for this edit:
- `docs/design/a13-4-github-identity.md`
- `docs/design/a13-4-providers-models-roles.md`
- `docs/guides/a13-4-clean-machine-check.md`
- `docs/guides/a13-install-guide-draft.md`
- `tools/llmtool/ROADMAP.md`
- `tools/llmtool/llmtool/doctor.py`
- `tools/llmtool/llmtool/setup_cli.py`
- `tools/llmtool/llmtool/setup_plan.py`
- `tools/llmtool/llmtool/user_config_plan.py`

Recorded runs on issue 3094:
- **Run 5, 2026-12-19:** a fresh Linux arm64 machine with Python 3.9 (main `4f978ab2`), installed from a locally packed npm package (evidence comment c7869952227). It showed non-interactive plan and apply, guided setup, `doctor`, `llmtool roles` exiting `1` as expected, the three step-6a refusals, and `llmtool uninstall-report`.
- **Run 6, phase A, 2026-12-22:** a reused Linux arm64 test host with new empty homes, not a pristine machine (evidence comment 7950808330). A package packed from main `1a883704` was installed into a new prefix; the plan and apply of setup worked with every Worker paused; the guided form worked in a real terminal; the three refusals of step 6a came with their codes. Steps 4, 5, 6b and 7 were not run and wait for the Owner.
- **Platform coverage:** install from a local package was shown on Linux arm64 only. macOS and Linux x86_64 were not run, and Windows stays deferred.

## A13.4 Scope and Exit Evidence Status

| Kind | Item | Status | Pull request | Summary |
| --- | --- | --- | --- | --- |
| Scope | npm as primary end-user installation channel (retain Python core; user brings Python) | in work | 4578, 4579, 4581, 4588 | Package files and launcher exist under `tools/llmtool/npm`; the build writes `install-metadata.json` and the fresh-source gate accepts only a verified installed tree (PRs 4578, 4579, 4581; guide PR 4588). Shown on Linux arm64 only (runs 5 and 6A); macOS and Linux x86_64 not run; Windows deferred. |
| Scope | Guided first-run setup (interactive human path, #3094) | in work | 4561, 4885 | Guided question-and-answer form merged in PR 4561; shown in a real terminal on Linux arm64 in runs 5 and 6A. PR 4885 (merge `94b284ac`, 2026-12-23, `setup_guided.py`) adds, after the single-AI or several-AIs question, a question on choosing the AI routes and models now (default no), asking for the routes `agy`, `claude`, and `opencode` and the models of the five Reviewer and Debug roles; values in a valid developer-routes.json are kept unless the user answers otherwise, and the form shows which values are set or changed before the last question. Shown by tests only; not run on macOS or Linux x86_64. |
| Scope | Reconfiguration | in work | 4561, 4573, 4885 | `user_config_plan.py` updates existing route, mode, place, and deployment files and keeps an existing policy unchanged; tests merged in PR 4573, and interactive reconfiguration is the guided form (PR 4561). A second guided run (PR 4885, merge `94b284ac`) keeps the route and role values the user already has in a valid developer-routes.json. No separate clean-machine reconfiguration showing is recorded; macOS and Linux x86_64 not run. |
| Scope | Equivalent noninteractive path for AI agents | in work | not stated in this request | `setup --plan` and `setup --apply --plan-digest` exist (`setup_cli.py`, `setup_plan.py`) and were shown on Linux arm64 in runs 5 and 6A. Not run on macOS or Linux x86_64. |
| Scope | Single-AI or several AIs | in work | not stated in this request | Optional `single_ai_mode` is validated and `single-ai-mode.json` is planned (`user_config_plan.py`). No clean-machine showing is recorded in runs 5 or 6A; macOS and Linux x86_64 not run. |
| Scope | Providers, models, and roles (and all-paused policy) | in work | 4572, 4797, 4853, 4885 | All-paused policy and `agy`/existing `gw-agent` routes are planned; `llmtool roles` is shown by setup (PR 4572) and doctor (PR 4797), and the guide has a models-and-roles section (PR 4848). Setup input for `claude`, `opencode`, and role models is merged in PR 4853 (merge `e6cf242d`), and PR 4885 (merge `94b284ac`, 2026-12-23, `setup_guided.py`) makes the guided form ask for the routes `agy`, `claude`, and `opencode` and the models of the five Reviewer and Debug roles too, with values in a valid developer-routes.json kept unless the user answers otherwise and set-or-changed values shown before the last question; shown by tests only, with no clean-machine run recorded, and broader provider, model, and role coverage remains open. Run 5 showed `llmtool roles` exit `1` as expected; macOS and Linux x86_64 not run. |
| Scope | Execution place with hosts and places, and test back end (via `places` and `deployment`) | in work | not stated in this request | `places.json` and `deployment.json` are validated and planned (`user_config_places_plan.py`). Not separately shown in runs 5 or 6A; macOS and Linux x86_64 not run. |
| Scope | GitHub identity | in work | 4571, 4576, 4787, 4833, 4841 | Design note PR 4571; read-only readiness check PR 4576 is shown by doctor and the setup preview with fixed codes only and never blocks setup (PR 4787); guide GitHub logins section is PR 4841. PR 4833 (merge `db4ef0d3`) made the home LLM block of `owner-anchors.json` optional. A clean-machine showing with a sign-in is still missing: steps 4, 5, 6b and 7 were not run in run 6A and wait for the Owner; macOS and Linux x86_64 not run. |
| Scope | Project registration | in work | 4645, 4651 | `setup_plan.py` and `setup_cli.py` plan and commit project registration through the merged registration modules; registration fix merged in PR 4651 (design note PR 4645, issue 4640). Step 4 was not run (needs a real GitHub repository and `gh` sign-in) and waits for the Owner. |
| Scope | Data directories | in work | 4566, 4569 | Design note PR 4566; standard per-user directories (`config`, `project_registry`, `task_store`, `diagnostics`) merged in PR 4569 and planned/applied by setup in runs 5 and 6A. Custom and backup locations remain left for later. |
| Scope | Doctor (reuse merged doctor) | in work | 4797, 4787 | `setup_plan.py` calls `doctor.readiness`; setup reports readiness and blocks `--apply` on required failures. Doctor shows the roles report (PR 4797) and the optional GitHub identity component (PR 4787). Run 5 recorded a doctor run; step 5 was not run in run 6A and waits for the Owner. |
| Scope | Supported platforms (macOS Intel/ARM, Linux x86_64/ARM64 as verified; Windows deferred) | in work | — | Install from a local package was shown on Linux arm64 only (runs 5 and 6A). macOS (Intel/ARM) and Linux x86_64 were not run; Windows remains deferred. |
| Exit evidence | Install from a locally packed npm artifact on a clean supported machine | in work | 4574, 4578, 4579, 4581, 4588, 4617 | Package files, pack steps, `install-metadata.json`, and the verified installed-tree gate are on main (PRs 4574, 4578, 4579, 4581, 4588, 4617). A locally packed npm install was shown on Linux arm64 only in run 5 (fresh machine) and run 6A (reused host, new empty homes); macOS and Linux x86_64 were not run. |
| Exit evidence | Setup, preview/apply, registration, and doctor work with no original repo, no Owner-specific path, and no internal file edits | in work | 4574, 4645, 4651 | Setup, guided setup, and registration code exist without Owner-specific paths (guide PR 4574). Runs 5 and 6A showed setup plan/apply (every Worker paused) and guided setup on Linux arm64; run 5 also showed doctor and `llmtool roles` exiting `1` as expected, and the run-5 registration step refused before PR 4651. Registration fix merged in PR 4651 (PR 4645, issue 4640), but step 4, step 5 in run 6A, step 6b, and step 7 were not run and wait for the Owner; macOS and Linux x86_64 were not run. After apply, doctor still reports `dispatch_policy` `WORKER_REPOSITORY_CONFIG_INVALID` until the owner trust file exists (issue 4640). |
| Exit evidence | Interruption recovery | in work | 4568, 4574, 4645, 4651 | `_apply_plan` halts at the first refusal and marks later steps `not_attempted`; tests merged in PR 4568 and guide PR 4574. Runs 5 and 6A did not run step 6b; it waits for the Owner. Shown by tests only, not on a clean machine; macOS and Linux x86_64 not run. |
| Exit evidence | Human and noninteractive paths each shown once | in work | 4561, 4574 | Noninteractive path in `setup_cli.py` and guided path merged in PR 4561 (guide PR 4574). Both paths were shown on Linux arm64 in runs 5 and 6A; macOS and Linux x86_64 were not run. |
| Exit evidence | Paused/blocked readiness where authorization or prerequisites are missing | in work | 4574 | Paused defaults and the `SETUP_CLI_INPUT_INVALID`, `SETUP_CLI_PLAN_DIGEST_MISMATCH`, and `SETUP_GUIDED_TTY_REQUIRED` refusals exist (guide PR 4574). Runs 5 and 6A showed every Worker `PAUSED` and the three step-6a refusals on Linux arm64; run 5 also ran `llmtool uninstall-report`. macOS and Linux x86_64 were not run. |
| Exit evidence | Public npm publication and package-name availability separately verified/authorized | missing | — | Install guide records the package name as `UNKNOWN` pending an Owner release decision; no public publication or availability verification has occurred. |

## Merged design notes and guide references

- **Data directories:** design note merged in PR 4566; standard per-user setup step merged in PR 4569.
- **Providers, models, and roles:** design note merged in PR 4567; roles report shown by setup (PR 4572) and doctor (PR 4797); guide models-and-roles section is PR 4848; setup input for `claude`, `opencode`, and role models is merged in PR 4853 (merge `e6cf242d`), and the guided form now asks for these values too (PR 4885, merge `94b284ac`).
- **GitHub identity:** design note merged in PR 4571; readiness check merged in PR 4576 and shown by doctor and the setup preview since PR 4787; PR 4833 (merge `db4ef0d3`) made the home LLM block of `owner-anchors.json` optional; guide GitHub logins section is PR 4841.
- **Installed-mode freshness gate:** design note merged in PR 4578; build manifest PR 4579 and installed-tree gate PR 4581 close the gap; guide updated in PR 4588.
- **Clean-machine guide and uninstall report:** guide PR 4574; guide sections on GitHub logins (PR 4841), models and roles (PR 4848), and backup and update (PR 4823); pack steps rewritten in PR 4617; `llmtool uninstall-report` added in PR 4584 and extended in PR 4599; Step 7 and the uninstalling section are PRs 4601 and 4603; registration fix PR 4651 (PR 4645, issue 4640).

## What is still missing before exit evidence

- **Platform coverage:** locally packed install is shown on Linux arm64 only (runs 5 and 6A); macOS (Intel/ARM) and Linux x86_64 were not run, and Windows remains deferred.
- **Steps not run in run 6A:** steps 4 (project registration), 5 (doctor and roles), 6b (interruption recovery), and 7 (uninstall-report) were not run and wait for the Owner.
- **Reconfiguration, single-AI/several, and execution place:** no separate clean-machine showing is recorded.
- **Providers, models, and roles:** setup input for `claude`, `opencode`, and role models is merged in PR 4853 (merge `e6cf242d`), and the guided form now asks for these values too (PR 4885, merge `94b284ac`), so both forms take them; what is still missing is a clean-machine run with these questions, and wider coverage remains open.
- **GitHub identity:** a clean-machine showing with a GitHub sign-in is missing, and support for a single GitHub account is open (`UNKNOWN`).
- **Data directories:** custom and backup locations are left for later.
- **Release verification and authorization:** separate Owner release decision and verification for the npm package name, package-name availability, and public npm publication (`UNKNOWN` in the read files).
