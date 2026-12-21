# Status of the old settings retirement

Status: the four old user-level settings files are retired on main (`P-Retire-1a`, `P-Retire-1bc`, and the narrowed `P-Retire-2` are merged); retiring the old names still read on main is cut into pieces in [old-names-settings-retirement-4203.md](old-names-settings-retirement-4203.md) (pull request 4720) and [old-names-backend-retirement-4203.md](old-names-backend-retirement-4203.md) (pull request 4721); five pieces are merged (backend piece N1, pull request 4724; backend piece N2, pull request 4732; settings piece 1, pull request 4725; settings piece 2, pull request 4738; and settings piece 3, pull request 4736), nothing is in work now, and the four remaining pieces (settings pieces 4 and 5, and backend pieces N3 and N4) wait for one Owner answer, asked on issue 4203 on 2026-12-21, whether the settings converter is kept or retired.

The design note is [old-settings-retirement-4203.md](old-settings-retirement-4203.md) in this folder, where the options and the pieces are described.

## Decision

The Owner chose option B of that note: a hard refusal of the four old user-level settings files, and removal of the old names. Under that decision, the four old user-level files (`claude-route.json`, `opencode-route.json`, `remote-test.json`, and `selfdev-test-backend.json`) are now retired on `main`, with `ec2-<n>` test-host names kept readable as aliases by design.

## Current state on main

- All four old user-level settings files are retired on `main` outside the settings converter, and a present old file is refused with a fixed code naming the paired settings (`places.json` and `deployment.json`).
- Once the two new files exist and are verified, the old mode is no longer needed, and the deployment setting decides commands from each run's boundary proof and recorded network acceptance.
- `P-Retire-2` was narrowed by an Advisor ruling to the informational inventory host IDs in [execution-resources.json](../../tools/llmtool/execution-resources.json).
- Retiring the remaining old names still read in `tools/llmtool` on `main` is cut into pieces in [old-names-settings-retirement-4203.md](old-names-settings-retirement-4203.md) (pull request 4720) and [old-names-backend-retirement-4203.md](old-names-backend-retirement-4203.md) (pull request 4721); five pieces are merged (backend piece N1, pull request 4724; backend piece N2, pull request 4732; settings piece 1, pull request 4725; settings piece 2, pull request 4738; and settings piece 3, pull request 4736), nothing is in work now, and the four remaining pieces (settings pieces 4 and 5, and backend pieces N3 and N4) wait for one Owner answer, asked on issue 4203 on 2026-12-21, whether the settings converter is kept or retired.

## Old names still read on main

A search of `tools/llmtool` on `main` (`8a9c539a`) still finds these old names:

- `github-hosted` (backend name): in `hosted_ci_repair.py`, `project_checks.py`, `selfdev_test_backend.py`, and `task_completion.py`.
- `full_to_mac` and `remote_commands` (setting keys of the old route files): in the settings converter and in the modules that read an old route file.
- Remote runner option names: three of them (for the OpenCode sign-in folder, the AGY data folder, and the Codex home folder) have neutral names since pull request 4736, and `config_dir` keeps its name by an Advisor ruling; the host entry keys `opencode_data_dir` and `agy_data_dir` remain, in `developer_place_selection.py`, `remote_developer_run.py`, and `settings_migration.py`.
- `ec2-<n>` test-host names: stay readable as aliases by design.

Retiring these names is cut into pieces in [old-names-settings-retirement-4203.md](old-names-settings-retirement-4203.md) (pull request 4720) and [old-names-backend-retirement-4203.md](old-names-backend-retirement-4203.md) (pull request 4721); nothing is in work now, and the four remaining pieces (settings pieces 4 and 5, and backend pieces N3 and N4) wait for one Owner answer, asked on issue 4203 on 2026-12-21, whether the settings converter is kept or retired; the second question asked with it is whether the error code `REMOTE_HOST_NOT_EC2` and the stored completion source `EC2_REMOTE_TEST` are in scope.

## Order

1. **Merged:** The deployment setting path proves the boundary at the point of decision and turns commands on for the local home LLM place (PR 4417) and for the remote Claude (PR 4405) and OpenCode (PR 4443) places.
2. **Decided:** The move to the new files and the home LLM commands decision are decided by the Owner and recorded on Issue 4202 (comment 7798325711).
3. **Merged:** The prerequisites of the retirement named in [session-runs-in-one-run-mechanism-4203.md](session-runs-in-one-run-mechanism-4203.md) are merged (pull requests 4310 and 4329).
4. **Merged (`P-Retire-1a`, commit `b7c7e04d`, pull request 4560):** The old exact-head test backend file `selfdev-test-backend.json` is retired outside the settings converter.
5. **Merged (`P-Retire-1bc`, commit `80cfe707`, pull request 4594):** The old route files `claude-route.json` and `opencode-route.json` and the old remote test file `remote-test.json` are retired outside the settings converter, and a present old file is refused with a fixed code naming the paired settings.
6. **Merged (`P-Retire-2`, narrowed by an Advisor ruling, commit `15af6842`, pull request 4625):** The informational execution-resources inventory ([execution-resources.json](../../tools/llmtool/execution-resources.json)) names its hosts `local`, `remote-1`, and `remote-2` instead of `local-mac`, `aws-ec2`, and `aws-ec2-2`.
7. **Merged and waiting:** Retiring the old names still read on `main` (listed above) is cut into pieces in [old-names-settings-retirement-4203.md](old-names-settings-retirement-4203.md) (pull request 4720) and [old-names-backend-retirement-4203.md](old-names-backend-retirement-4203.md) (pull request 4721); five pieces are merged (backend piece N1, pull request 4724; backend piece N2, pull request 4732; settings piece 1, pull request 4725; settings piece 2, pull request 4738; and settings piece 3, pull request 4736), nothing is in work now, and the four remaining pieces (settings pieces 4 and 5, and backend pieces N3 and N4) wait for one Owner answer, asked on issue 4203 on 2026-12-21, whether the settings converter is kept or retired.

## A machine with no settings files

On a machine with no settings files at all, a Developer run is on the Mac and the test place is EC2, as the code's defaults say. That is not an old setting.
