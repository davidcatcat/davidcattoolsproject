# Status of the old settings retirement

Status: the four old user-level settings files are retired on main (`P-Retire-1a`, `P-Retire-1bc`, and the narrowed `P-Retire-2` are merged); retiring the old names still read on main is cut into pieces in [old-names-settings-retirement-4203.md](old-names-settings-retirement-4203.md) (pull request 4720) and [old-names-backend-retirement-4203.md](old-names-backend-retirement-4203.md) (pull request 4721); two pieces are merged (backend piece N1, pull request 4724, and settings piece 1, pull request 4725), and the others are in work or waiting for an Owner answer.

The design note is [old-settings-retirement-4203.md](old-settings-retirement-4203.md) in this folder, where the options and the pieces are described.

## Decision

The Owner chose option B of that note: a hard refusal of the four old user-level settings files, and removal of the old names. Under that decision, the four old user-level files (`claude-route.json`, `opencode-route.json`, `remote-test.json`, and `selfdev-test-backend.json`) are now retired on `main`, with `ec2-<n>` test-host names kept readable as aliases by design.

## Current state on main

- All four old user-level settings files are retired on `main` outside the settings converter, and a present old file is refused with a fixed code naming the paired settings (`places.json` and `deployment.json`).
- Once the two new files exist and are verified, the old mode is no longer needed, and the deployment setting decides commands from each run's boundary proof and recorded network acceptance.
- `P-Retire-2` was narrowed by an Advisor ruling to the informational inventory host IDs in [execution-resources.json](../../tools/llmtool/execution-resources.json).
- Retiring the remaining old names still read in `tools/llmtool` on `main` is cut into pieces in [old-names-settings-retirement-4203.md](old-names-settings-retirement-4203.md) (pull request 4720) and [old-names-backend-retirement-4203.md](old-names-backend-retirement-4203.md) (pull request 4721); two pieces are merged (backend piece N1, pull request 4724, and settings piece 1, pull request 4725), and the others are in work or waiting for an Owner answer.

## Old names still read on main

A search of `tools/llmtool` on `main` (`aecc34ca`) still finds these old names:

- `BACKEND_EC2`: in `remote_test_part1.py`, `selfdev_test_backend.py`, `settings_migration.py`, `task_advance.py`, `task_store.py`, and `test_place_selection.py`.
- `github-hosted` (backend name): in `hosted_ci_repair.py`, `project_checks.py`, `selfdev_test_backend.py`, and `task_completion.py`.
- `full_to_mac` and `remote_commands` (setting values): `full_to_mac` in `developer_place_selection.py`, `developer_routes/claude.py`, `remote_route_setting.py`, `settings_migration.py`, and `task_submission_cli.py`, and `remote_commands` in `developer_place_selection.py`, `remote_route_setting.py`, `settings_migration.py`, `opencode_direct_developer.py`, `task_submission_cli.py`, and others.
- `config_dir`, `opencode_data_dir`, `agy_data_dir`, and `codex_home` (remote runner parameter names): in `remote_run_process.py`; `config_dir` keeps its name by an Advisor ruling.
- `ec2-<n>` test-host names: stay readable as aliases by design.

Retiring these names is cut into pieces in [old-names-settings-retirement-4203.md](old-names-settings-retirement-4203.md) (pull request 4720) and [old-names-backend-retirement-4203.md](old-names-backend-retirement-4203.md) (pull request 4721): in work, not merged, are backend piece N2 (the backend constant names, pull request 4732) and settings piece 3 (the remote runner option names `opencode_data_dir`, `agy_data_dir`, and `codex_home`; `config_dir` keeps its name by an Advisor ruling because it holds no vendor, cloud or machine word); waiting for an Owner answer before they are cut are settings piece 2 (question O-2 of the settings note), settings piece 5 (question O-1), and backend pieces N3 and N4 (the questions of section 7 of the backend note); settings piece 4 follows piece 3.

## Order

1. **Merged:** The deployment setting path proves the boundary at the point of decision and turns commands on for the local home LLM place (PR 4417) and for the remote Claude (PR 4405) and OpenCode (PR 4443) places.
2. **Decided:** The move to the new files and the home LLM commands decision are decided by the Owner and recorded on Issue 4202 (comment 7798325711).
3. **Merged:** The prerequisites of the retirement named in [session-runs-in-one-run-mechanism-4203.md](session-runs-in-one-run-mechanism-4203.md) are merged (pull requests 4310 and 4329).
4. **Merged (`P-Retire-1a`, commit `b7c7e04d`, pull request 4560):** The old exact-head test backend file `selfdev-test-backend.json` is retired outside the settings converter.
5. **Merged (`P-Retire-1bc`, commit `80cfe707`, pull request 4594):** The old route files `claude-route.json` and `opencode-route.json` and the old remote test file `remote-test.json` are retired outside the settings converter, and a present old file is refused with a fixed code naming the paired settings.
6. **Merged (`P-Retire-2`, narrowed by an Advisor ruling, commit `15af6842`, pull request 4625):** The informational execution-resources inventory ([execution-resources.json](../../tools/llmtool/execution-resources.json)) names its hosts `local`, `remote-1`, and `remote-2` instead of `local-mac`, `aws-ec2`, and `aws-ec2-2`.
7. **In work:** Retiring the old names still read on `main` (listed above) is cut into pieces in [old-names-settings-retirement-4203.md](old-names-settings-retirement-4203.md) (pull request 4720) and [old-names-backend-retirement-4203.md](old-names-backend-retirement-4203.md) (pull request 4721); two pieces are merged (backend piece N1, pull request 4724, and settings piece 1, pull request 4725), and the others are in work (backend piece N2 and settings piece 3) or waiting for an Owner answer (settings pieces 2 and 5, and backend pieces N3 and N4); settings piece 4 follows piece 3.

## A machine with no settings files

On a machine with no settings files at all, a Developer run is on the Mac and the test place is EC2, as the code's defaults say. That is not an old setting.
