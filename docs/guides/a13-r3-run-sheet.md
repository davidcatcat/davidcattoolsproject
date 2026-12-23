# A13.7 R3 Run Sheet: remote test back end, update, rollback and uninstall

**Procedure only. This sheet allows no run, install, pack or publication by itself, and no run with this sheet is recorded yet.** It follows R3 of the [A13.7 acceptance plan](../design/a13-7-acceptance-plan-draft.md#r3--remote-test-back-end-update-rollback-and-uninstall) and uses [the run evidence check guide](./a13-run-evidence-check.md). The R1 sheet is named as plain text here: `docs/guides/a13-r1-run-sheet.md` (not linked). Read pages decide only what they show; anything else is marked **UNKNOWN**. Steps that need a person answering a prompt are marked **Person at a terminal**. The remote-check step is marked **WAITING** and no run is claimed for it.

## Prepared before the start

- A clean user account on a supported platform (macOS Intel/ARM or Linux `x86_64`/ARM64; macOS is not yet verified), with home `<home>` and no original repository checkout there. Use a per-user install prefix `<home>/<prefix>` inside that home, with no administrator rights.
- Python 3.9 or newer, Node.js 20 or newer and npm on `PATH` (the package manifest requires Node.js `>=20`; clean-machine prerequisites are in [the clean-machine check guide](./a13-4-clean-machine-check.md#rules-before-you-start)).
- A source checkout of `llmtool` outside `<home>` at exact full commits `<old-commit>` and `<new-commit>`, and a PyYAML 6 source archive `<pyyaml-archive>` with the sha256 `<pyyaml-sha256>` published for that archive. No account, host or private path from the run enters the record.
- An authorized external repository `<repo>` and the GitHub sign-in it needs, **Person at a terminal**, prepared as [the install guide describes](./a13-install-guide-draft.md#set-up-your-github-logins-and-ai-sign-in). Prepare a strict JSON `<user-config-file>` with synthetic values as in [clean-machine Step 2a](./a13-4-clean-machine-check.md#2a-preview-the-plan---plan), a synthetic project key `<project-key>`, and a strict JSON `<project-config-file>` for that key as in [install guide Step 6](./a13-install-guide-draft.md#step-6-register-a-project). Use the home-default configuration directory `<home>/.config/llmtool` (do not set `XDG_CONFIG_HOME`) so the restore project-list rule below can apply.
- For the remote test path, the Advisor ruling requires a user-owned host reached over SSH and a user `ssh` place in `places.json` ([remote mode options](../design/a13-2-remote-mode-options.md#5-advisor-ruling-2026-12-23)). The per-project setting and its reader are on `main`; the runner and the remote test provider are not, so their exact commands are **UNKNOWN** (Step 2).
- An unfinished Task record is needed to show that update, restore and uninstall keep an unfinished Task. If the project already has one, note its record path and name as `<task-record>` before Step 3. The read pages show no command that creates an unfinished Task without running a real Issue, and Step 2 is waiting; if none is present, record it as `absent` throughout and state that this preservation check was not exercised (**UNKNOWN**).

### Two packages with different versions, without publication

Choose or prepare two commits of `llmtool` whose `tools/llmtool/npm/package.json` declare two different package versions. On `main` the checked-in manifest is `llmtool-placeholder` at `0.0.0-placeholder` with `"private": true`; no two commits or versions for this run are named in the read files, so the exact pair and its versions are **UNKNOWN** until chosen. To let `llmtool uninstall-report` also tell the two apart, give them distinct matching versions in `pyproject.toml` (`llmtool version:` comes from the packed `pyproject.toml`); otherwise use the package's own `python/install-metadata.json` described below.

Build and pack the older package from `<old-commit>` into an empty `<old-tree>` outside the repository, using that commit's `tools/llmtool/npm` launcher files:

```sh
python3 tools/llmtool/npm/build_tree.py tools/llmtool <old-tree> --commit <old-commit>
python3 tools/llmtool/npm/vendor_yaml.py <pyyaml-archive> --sha256 <pyyaml-sha256> --vendor-dir <old-tree>/python/_vendor
cp <old-checkout>/tools/llmtool/npm/package.json <old-tree>/package.json
cp <old-checkout>/tools/llmtool/npm/python_bootstrap.py <old-tree>/python_bootstrap.py
cp -R <old-checkout>/tools/llmtool/npm/bin <old-tree>/bin
python3 tools/llmtool/npm/pack_manifest.py <old-tree>
npm pack <old-tree>
```

Build and pack the newer package the same way from `<new-commit>` into `<new-tree>`, copying `package.json`, `python_bootstrap.py` and `bin` from `<new-checkout>`:

```sh
python3 tools/llmtool/npm/build_tree.py tools/llmtool <new-tree> --commit <new-commit>
python3 tools/llmtool/npm/vendor_yaml.py <pyyaml-archive> --sha256 <pyyaml-sha256> --vendor-dir <new-tree>/python/_vendor
cp <new-checkout>/tools/llmtool/npm/package.json <new-tree>/package.json
cp <new-checkout>/tools/llmtool/npm/python_bootstrap.py <new-tree>/python_bootstrap.py
cp -R <new-checkout>/tools/llmtool/npm/bin <new-tree>/bin
python3 tools/llmtool/npm/pack_manifest.py <new-tree>
npm pack <new-tree>
```

**Expected answers and the two identities:**

- All commands exit `0`: `build_tree.py` prints the written paths (a commit problem exits `1` with `error:` and `BUILD_TREE_COMMIT_REFUSED`); `vendor_yaml.py` prints the written paths (a refused archive exits `1` with a fixed code); the copies print nothing; `pack_manifest.py` prints the 64-character lowercase hexadecimal artifact digest, `<old-digest>` or `<new-digest>`, the SHA-256 of `artifact-manifest.json`, and writes `artifact-manifest.json` and `python/install-metadata.json`; `npm pack` writes `<old-tarball>` and `<new-tarball>` respectively. The exact npm output text is **UNKNOWN**. The manifest on `main` declares no `scripts` and no dependencies; another commit's scripts and dependencies are **UNKNOWN**.
- Record for the older tarball `<old-tarball>`: commit `<old-commit>`, package version `<old-version>`, artifact digest `<old-digest>`. Record for the newer tarball `<new-tarball>`: commit `<new-commit>`, package version `<new-version>`, artifact digest `<new-digest>`.
- Nothing is published. Do not run `npm publish`. The [release build procedure](./a13-release-build-draft.md) and its read-only release preflight govern a release; a clean preflight is not permission to release, the checked-in placeholder manifest reports findings (`NPM_RELEASE_NAME_PLACEHOLDER`, `NPM_RELEASE_VERSION_PLACEHOLDER`, `NPM_RELEASE_PRIVATE_TRUE`, `NPM_RELEASE_LICENSE_MISSING`, `NPM_RELEASE_LICENSE_TEXT_MISSING`), and release metadata, names and publication wait for the Owner. This local test does not claim a release or a clean preflight.

**Seeing which package is installed afterwards:** run `llmtool uninstall-report`. For a complete installation it prints `llmtool version: <version>` and `install state: installed artifact (verified)`. Compare `<version>` with `<old-version>` and `<new-version>`. Also read the installed package's own `<home>/<prefix>/lib/node_modules/<PACKAGE_NAME>/python/install-metadata.json` (package metadata, not user settings) and compare its `package_version` and `artifact_digest` with the recorded pairs. No command on `main` prints the installed digest; `llmtool uninstall-report` prints the metadata's location and presence, and `llmtool doctor` intentionally exposes only the artifact state, not the identity.

## Steps in order

### Step 1 — Pack, install and set up with the remote test back end

The pack is prepared above; the remote test setting is **WAITING** because no command on `main` configures it or runs remote checks. Do only the install, setup, registration and consent parts on `main`; do not invent a remote setting command.

```sh
npm install --global --prefix <home>/<prefix> <old-tarball>
export PATH="<home>/<prefix>/bin:$PATH"
llmtool --help
llmtool setup --plan --user-config <user-config-file>
llmtool setup --apply --plan-digest <digest> --user-config <user-config-file>
llmtool project register <project-key> --plan --config <project-config-file>
llmtool project register <project-key> --apply --config <project-config-file> --plan-digest <digest>
llmtool doctor
llmtool project list
```

**Person at a terminal (interactive consent prompt):**

```sh
llmtool consent grant <project-key> --operation branch_push --operation pull_request_write --operation issue_write --operation merge
llmtool consent show <project-key>
```

**Expected answers:**

- `npm install --global --prefix` exits `0`, puts the package tree at `<home>/<prefix>/lib/node_modules/<PACKAGE_NAME>` (on `main`, `<PACKAGE_NAME>` is `llmtool-placeholder`) and the command link at `<home>/<prefix>/bin/llmtool`, with no administrator rights. With the manifest on `main`, which declares no `scripts`, it runs no package script; another commit's scripts are **UNKNOWN**. Exact npm output text is **UNKNOWN**.
- `llmtool --help` exits `0` and prints CLI help with none of the launcher refusals `LLMTOOL_PYTHON_INVALID`, `LLMTOOL_PYTHON_NOT_FOUND`, `LLMTOOL_CORE_MISSING`, `LLMTOOL_LAUNCH_FAILED`.
- `setup --plan` exits `0` with `appliable=yes` and a `plan_digest`; `setup --apply` with that digest exits `0` with `step=user_config result=applied` (and any requested data-directory step applied), no `result=refused` or `not_attempted`; all Workers default to `PAUSED`. No accepted input configures a remote test place on `main`.
- `project register --plan` exits `0` with `plan_digest`; `--apply` exits `0` and prints `project <project-key> registered`. It writes `<home>/.config/llmtool/projects/<project-key>/trust.json` and `registry.json`; `<home>/.config/llmtool/projects/<project-key>/trust.previous.json` is absent at first.
- `llmtool doctor` is read-only and reports readiness without printing private values; record its exit status and non-secret readiness lines (for example `overall=ready` when the prepared prerequisites are satisfied and diagnostics metadata is not degraded). `llmtool project list` shows `<project-key>`.
- The consent prompt asks the person to type `yes <project-key>` exactly. `consent grant` exits `0` and prints `Consent recorded for project <project-key>.`; `consent show` (also needs a terminal) prints `project`, `repository`, `operations` and `state: in force` (record `<repo>` in place of a private slug). It writes `<home>/.config/llmtool/consents/<project-key>.json`. A refusal exits `1` with `INTERACTIVE_TERMINAL_REQUIRED`, `CONFIRMATION_DECLINED`, or a fixed code and records no consent.

This finishes the executable part of Step 1. The remote test back end itself is **WAITING** (Step 2).

### Step 2 — Run one real Issue to a merged PR with the remote test back end

**WAITING. No run is recorded here, and no command is written for this step** because the command that configures the setting and the runner are not on `main`.

What the [Advisor ruling](../design/a13-2-remote-mode-options.md#5-advisor-ruling-2026-12-23) settles:

- The first and only `remote` runner is a host the user owns and reaches over SSH. A user-hosted daemon and other CI systems are not part of the first release; a self-hosted GitHub Actions runner is mode `github`, never `remote`.
- The user's per-project setting names an `ssh` place in the user's `places.json`; the project's trust document names only `mode: "remote"` and `command`. No Owner host is a default and SSH keys stay where the user's SSH keeps them.
- Each declared check is one selection entry decided by the command's exit code, as for a local check. llmtool starts the run over the user's SSH connection, has the host prepare the exact 40-character commit, and takes the result only from that call; no signature is asked for.
- Each run gets its own fresh private directory on the host, removed afterwards, runs as the login user with no extra privilege, and is never shared between projects. A missing per-project setting or unreachable host refuses with `EXECUTION_MODE_EVIDENCE_UNAVAILABLE` and never falls back to `local` or `github`.

What the code on `main` does now:

- `project_checks.validate_project_checks`, `execution_mode`, `evidence_binding` and the merge-gate configuration accept `mode: "remote"` with `command` and the `remote` execution mode.
- `task_advance._declared_checks` refuses a project that declares a `remote` check with `PROJECT_DECLARED_CHECKS_REFUSED`; `project_check_step.publish_checks` and `check_evidence_assembly._assemble` refuse non-`local`/`github` checks with `CHECK_EVIDENCE_KIND_UNDECIDED`.
- The per-user setting and its reader (`remote_check_setting.py` `read_remote_check_setting`) are on `main`. Not on `main`: the runner (`remote_check_runner.py` is an unmerged piece), the step that runs the checks and stores their results, the merge-decision reader for stored `remote` results, the removal of the `remote` refusal in `task_advance`, and the setup/doctor wiring.

Record this step as **WAITING**; an absence of a command here is deliberate, not a missing instruction. The remote test provider is **UNKNOWN**.

### Step 3 — Back up per-user files and update to the newer package version

Take the before-state names, presence and SHA-256 digests for the record table (never file content), then run:

```sh
llmtool lifecycle inventory
llmtool lifecycle backup
llmtool lifecycle check <backup-dir>
llmtool uninstall-report
npm install --global --prefix <home>/<prefix> <new-tarball>
llmtool doctor
llmtool lifecycle inventory
llmtool uninstall-report
llmtool project list
```

**Expected answers:**

- `lifecycle inventory` exits `0` and lists one line per per-user file with name, path (redact in the record), state and integer `schema_version` when versioned, plus `config_dir_agreement: AGREE`; it prints no file content.
- `lifecycle backup` exits `0` and prints the new folder path `<backup-dir>` under `<home>/.config/llmtool/lifecycle-backups/<unique-name>`. The backup set has directories `0700`, files `0600`, and `manifest.json` plus the present files among the 13: `config.yaml`, `worker-dispatch.json`, `developer-routes.json`, `single-ai-mode.json`, `places.json`, `deployment.json`, `registry.json`, `owner-anchors.json`, `reviewers.json`, `formal-review.json`, `validated-read-cache.json`, `gateway-profiles.json`, `remote-checks.json`. It holds no project-folder trust, consent, acceptance, Task record or state file. An unreadable or refused source exits `1` with `BACKUP_SOURCE_INVALID` and writes nothing.
- `lifecycle check <backup-dir>` exits `0` and prints `OK`; any fixed code (`BACKUP_DIR_INVALID`, `MANIFEST_MISSING`, `MANIFEST_INVALID`, `FILE_MISSING`, `FILE_INVALID`, `FILE_SIZE_MISMATCH`, `FILE_DIGEST_MISMATCH`, `EXTRA_FILE`) exits `1`; stop and record that failure.
- The first `llmtool uninstall-report` exits `0`, shows the older package version (`<old-version>` when the packed project versions differ) and `install state: installed artifact (verified)`.
- The `npm install --global --prefix` command exits `0`, installs the newer complete package into the same per-user prefix, and changes only the package tree and its `bin` link; with the manifest on `main` (no `scripts`) it runs no package script and leaves every per-user file untouched. Another commit's scripts are **UNKNOWN**. Exact npm output text is **UNKNOWN**.
- `doctor` and the second `lifecycle inventory` succeed; the second `uninstall-report` shows the newer version (`<new-version>`), `install state: installed artifact (verified)` and the metadata location; compare its package metadata with `<new-version>` and `<new-digest>`. `project list` still shows `<project-key>`.
- Every per-user file, `<home>/.config/llmtool/projects/<project-key>/trust.json`, `<home>/.config/llmtool/consents/<project-key>.json`, any acceptance file, and any `<task-record>` have the same name, presence and digest as before the backup. Compare and fill the record table.

### Step 4 — Try an interrupted upgrade and its write-gate refusals once

Make a deterministic incomplete package inside the run's own prefix, needing no administrator rights and touching only `<home>/<prefix>`: rename the newer package's manifest. A real interrupted npm update may leave a different partial tree; that state is **UNKNOWN** in the read files.

```sh
mv <home>/<prefix>/lib/node_modules/<PACKAGE_NAME>/artifact-manifest.json <home>/<prefix>/lib/node_modules/<PACKAGE_NAME>/artifact-manifest.json.interrupted
llmtool lifecycle backup
llmtool setup --apply --plan-digest <digest> --user-config <user-config-file>
llmtool project register <project-key> --apply --config <project-config-file> --plan-digest <digest>
llmtool doctor
llmtool roles
llmtool uninstall-report
llmtool lifecycle inventory
llmtool lifecycle check <backup-dir>
llmtool setup --plan --user-config <user-config-file>
mv <home>/<prefix>/lib/node_modules/<PACKAGE_NAME>/artifact-manifest.json.interrupted <home>/<prefix>/lib/node_modules/<PACKAGE_NAME>/artifact-manifest.json
```

**Expected answers:**

- With the manifest missing but valid install metadata present, the write commands that call `installed_write_gate.require_fresh_install` refuse before writing: `lifecycle backup`, `setup --apply` (any `setup` without `--plan`), `project register --apply`, and likewise `lifecycle restore`, `project update`, `project unregister`, `user-config --apply`, `consent grant`, `consent revoke`, `configure`, `config init`, `trust init`, and fresh-source `task` writes. They exit `1` and print `llmtool: LLMTOOL_ARTIFACT_IDENTITY_MISMATCH` for this incomplete state (other incomplete metadata or manifest states return their fixed `LLMTOOL_ARTIFACT_*` code, or `LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN` when the state is not a recognized code). No file is written and no environment override bypasses the refusal.
- Read-only commands still answer: `doctor`, `roles`, `uninstall-report`, `lifecycle inventory`, `lifecycle check <backup-dir>`, `setup --plan`, `project list`, `config path` and `help`. `uninstall-report` exits `0` and shows `install state: LLMTOOL_ARTIFACT_IDENTITY_MISMATCH`; it changes nothing. Record the refusal lines and exit statuses.
- Moving the one file back restores the complete newer package. Verify with `llmtool uninstall-report` that it again shows `installed artifact (verified)` before Step 5. The install guide's way forward from an incomplete package is reinstalling the complete package; installing the complete earlier package in Step 5 also replaces the tree.

### Step 5 — Go back to the earlier package version and restore the backup

```sh
npm install --global --prefix <home>/<prefix> <old-tarball>
llmtool uninstall-report
llmtool lifecycle check <backup-dir>
llmtool lifecycle restore <backup-dir>
llmtool doctor
llmtool lifecycle inventory
llmtool project list
```

**Expected answers:**

- `npm install` exits `0`, replaces the package tree and command link with the earlier package, and leaves per-user files untouched. With the manifest on `main` (no `scripts`) it runs no package script; another commit's scripts are **UNKNOWN**. `uninstall-report` shows `<old-version>` and `install state: installed artifact (verified)`.
- `lifecycle check <backup-dir>` exits `0` and prints `OK`; on any fixed failure code (exit `1`) stop and do not restore.
- `lifecycle restore <backup-dir>` exits `0` and first prints the path of the new pre-restore backup set it creates (`<pre-restore-backup-dir>`); it then restores every per-user file listed in the backup manifest atomically with mode `0600`. If the manifest does not list any of the last five files (`reviewers.json`, `formal-review.json`, `validated-read-cache.json`, `gateway-profiles.json`, `remote-checks.json`), those five are left as they are.
- The list-of-projects line: when the config directory is the home default, the present `registry.json` is readable, names at least one project, and differs from the backup set's `registry.json`, restore keeps the present `registry.json` and prints one more line: `the list of projects was kept`. Otherwise it restores `registry.json` and prints no such line. Record whether the line appeared; to observe it, the present registry must differ from the backup (for example a project registered after the backup).
- What restore leaves: it never deletes or writes files outside the manifest, earlier backup sets, `<home>/.config/llmtool/projects/<project-key>/` trust files, `consents/`, `acceptances/`, Task records or `<home>/.local/state/llmtool` state. It never writes legacy `trust.json` when it is not in the manifest. An invalid source or a restore failure exits `1` with `RESTORE_SOURCE_INVALID` or the fixed `LLMTOOL_ARTIFACT_*` gate code and changes nothing.
- `doctor`, `lifecycle inventory` and `project list` succeed after restore. The 13 restored files match the backup digests (except a kept `registry.json`, which matches the state just before restore); project trust, consents, acceptances and any unfinished Task record have the same digests as before. Fill the record table.

### Step 6 — Run `uninstall-report`, uninstall the package and check what stays

```sh
llmtool uninstall-report
npm uninstall --global --prefix <home>/<prefix> '<PACKAGE_NAME>'
test ! -e <home>/<prefix>/lib/node_modules/<PACKAGE_NAME>
test ! -e <home>/<prefix>/bin/llmtool
```

Here `<PACKAGE_NAME>` is the name in the packed `package.json` (on `main`, `llmtool-placeholder`); the released package name is **UNKNOWN**.

**Before uninstall:** run `llmtool uninstall-report` and keep its non-secret output with paths replaced by placeholders. It exits `0` and prints `llmtool version: <version>`, `install state: installed artifact (verified)`, one line for each standard data directory (`config`, `project_registry`, `task_store`, `diagnostics`) with `present` or `absent`, one line for each of the 13 per-user files plus any legacy `trust.json` (name, path, state and schema version only), the metadata location line, and the closing line `npm uninstall removes only the llmtool package tree and its command link; every item listed above is kept. Nothing was changed.` It prints no file content and changes nothing.

**By hand before uninstall:** the report on `main` does not name the folders of projects, consents and acceptances. Inspect these by hand and record only names, presence and SHA-256 digests (never content): `<home>/.config/llmtool/projects/` (including `<project-key>/trust.json`), `<home>/.config/llmtool/consents/` (`<project-key>.json`), `<home>/.config/llmtool/acceptances/` (`<project-key>/<head>.json`, if present), and the unfinished Task record if present. Also note `config`, `project_registry`, `task_store` and `diagnostics` directories.

**Uninstall and after-check:** `npm uninstall` exits `0` and removes only the npm package tree and its command link `<home>/<prefix>/bin/llmtool`. With the manifest on `main` (no `scripts`) it runs no package script; another commit's scripts are **UNKNOWN**. Exact npm output text is **UNKNOWN**, and npm cache effects are **UNKNOWN**. The two `test ! -e` checks exit `0` (both paths gone). By hand compare every recorded per-user file, project trust file, consent, acceptance and unfinished Task record: all remain present or absent as before with the same SHA-256 digests; `<home>/.config/llmtool` and the state directory remain; `projects/`, `consents/` and `acceptances/` remain as they were. Nothing was purged; no administrator rights are needed.

## Record

Write only placeholders, command names with private values redacted, exit statuses, named refusal/result lines, package versions/digests, backup folder placeholders, and the table below. Never write file content, sign-in data, a real account, host, repository or private path. Use `present; sha256 <digest>` or `absent; -` in every state cell. Record the run facts above the table (run R3, platform, `main` commit at start, `<old-commit>`/`<old-version>`/`<old-digest>`, `<new-commit>`/`<new-version>`/`<new-digest>`, `<backup-dir>`, `<pre-restore-backup-dir>`, whether `the list of projects was kept` appeared, and each command's exit status and chosen non-secret lines). **No run is recorded yet**; fill this only after a person actually runs the steps.

| Item (name or path) | Before update (Step 3) | After update (Step 3) | After incomplete package and repair (Step 4) | After going back and restore (Step 5) | After uninstall (Step 6) |
| --- | --- | --- | --- | --- | --- |
| Installed package (version / artifact digest / state) | `<old-version> / <old-digest> / verified` | `<new-version> / <new-digest> / verified` | incomplete: `<new-version> / <new-digest> / LLMTOOL_ARTIFACT_IDENTITY_MISMATCH`; repaired: verified | `<old-version> / <old-digest> / verified` | `absent; -` |
| `registry.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` (kept if line printed) | `<present or absent; sha256 ...>` |
| `config.yaml` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `worker-dispatch.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `developer-routes.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `single-ai-mode.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `places.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `deployment.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `owner-anchors.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `reviewers.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `formal-review.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `validated-read-cache.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `gateway-profiles.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `remote-checks.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `projects/<project-key>/trust.json` (registered project) | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `projects/<project-key>/trust.previous.json` (if present) | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `consents/<project-key>.json` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| `acceptances/<project-key>/<head>.json` (if present) | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| legacy `trust.json` (if present) | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |
| unfinished Task record `<task-record>` (if present) | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` | `<present or absent; sha256 ...>` |

After filling the table, state explicitly whether the unfinished Task was absent (so the unfinished-Task check was not exercised) and whether `the list of projects was kept` appeared. Treat any changed digest outside the expected update, restore or kept-registry rule as a failure, not as a pass.
