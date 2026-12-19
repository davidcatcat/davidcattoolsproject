# A13.6 lifecycle options: update, rollback, uninstall and interrupted upgrade

Status: proposed design note. Docs only. Nothing in this note is implemented, and no npm install, update, rollback, uninstall, upgrade, or package-tree inspection was run.
Tracking: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793).
Sources: the files and loaders named in section 1. Facts come only from those sources; anything not established there is marked `UNKNOWN`. Code references name file and function only, without line anchors.

## 1. Source basis and reading rules

Read for this note:

- `docs/design/a13-3-state-inventory.md` (per-user state inventory; cited below as **A13.3**).
- `docs/design/a13-4-packaging-resources-design.md` (packaged resources; cited as **A13.4**).
- `docs/design/a13-npm-launcher-design.md` (npm launcher and install record; cited as **launcher**).
- `tools/llmtool/ROADMAP.md` (A13.6 row; cited as **Roadmap**).
- `tools/llmtool/llmtool/config.py` (`user_config_path()`, `_read_yaml()`, `_apply_user()`, `_apply_project()`, `repository_config()`, `_config_view()`, `inspect_config()`, `save_config()`).
- `tools/llmtool/llmtool/project_trust_schema.py` (`validate_project_trust()`, `_build_legacy_view()`, `_TOP_LEVEL_KEYS`).
- `tools/llmtool/llmtool/user_config_paths.py` (`user_config_dir()`, `XDG_CONFIG_HOME_ENV`).

The route and policy schema facts in section 2.4 come from the strict loaders named in A13.4: `developer_routes/__init__.py` · `load_route_config()` and `worker_dispatch.py` · `_parse_policy()`.

Reading rules:

- “npm tree” means the installed package tree described by the launcher: the launcher entry point, the packed Python core, package data, and helper scripts in the npm tarball. The launcher note proposes that layout; it does not observe a real install.
- “Per-user data” means the files outside the npm package tree and outside any repository that A13.3, `config.py`, `user_config_paths.py`, A13.4, or the launcher establish.
- The npm behaviour of update, rollback, uninstall, and interrupted upgrade is not stated in the read files. Those npm tree effects are marked `UNKNOWN` rather than inferred.
- This note proposes no code, no filename, no schema, and no command. Choices are left to the ruling questions in section 7.

## 2. Shared facts from the read files

### 2.1 npm artifact and installed mode

- The launcher note proposes that the published npm tarball contains `package.json`, the `bin` launcher, the packed Python core, package data named by the `files` allowlist, and helper scripts as package data (launcher, section 5). It explicitly goes beyond the tarball being an implicit copy of the repository. These are proposed, not observed.
- The launcher note proposes that installed mode is selected only by a per-user install record written at install, never by the absence of `.git` or a path guess (launcher, sections 4 and 7).
- The proposed record has two parts: installation metadata for `install_mode.py` · `decide_install_mode()`, and artifact identity for `artifact_identity.py` · `check_artifact_identity()` (launcher, section 4).
- The proposed installation metadata carries `schema_version` (integer `1`), `mode` (`installed`), `package_name`, `package_version`, `artifact_digest`, and optional `install_origin`; it refuses `checkout_root`, `git_head`, and unknown fields (launcher, section 4).
- The proposed artifact identity is exactly `name`, `version`, and `integrity`; `check_artifact_identity()` refuses with `ARTIFACT_RECORD_MISSING`, `ARTIFACT_RECORD_UNREADABLE`, or `ARTIFACT_IDENTITY_MISMATCH` (launcher, section 4).
- The launcher note states that if npm supplies no integrity value or its package metadata is unavailable, the install hook writes no record and installed mode stays unavailable; an install that skips hooks likewise leaves installed mode unavailable (launcher, section 4).
- The authoritative observed `integrity` value and the exact per-user record filename are open in the launcher note; both are `UNKNOWN` from the read files (launcher, section 4).
- The launcher note says v1 ships no installer and no bundled Python runtime, and the launcher creates no Python environment (launcher, sections 2 and 3). The note does not state whether npm update, rollback, or uninstall runs the install hook again; that is `UNKNOWN`.

### 2.2 Per-user data paths established by the read files

| Data family | Path or record established by the read files | Source |
| --- | --- | --- |
| User configuration | `<home>/.config/llmtool/config.yaml` from `config.py` · `user_config_path(home)`; `user_config_paths.py` · `user_config_dir(env, home)` returns an absolute `XDG_CONFIG_HOME` value when set, else `<home>/.config/llmtool`. | `config.py`; `user_config_paths.py` |
| Configuration sections | `providers`, `generation`, `active_provider`, `diagnostics`, `codex_direct`, `repository` (legacy), `pm_runtime`, `accounts`, `roles` are the top-level keys accepted by `config.py` · `_apply_user()`. | `config.py` |
| Legacy trust and project index | `<home>/.config/llmtool/trust.json`, `registry.json`, `registry.lock`, and `projects/<key>/trust.json` are recorded by `project_paths.py` · `registry_paths()` in the A13.3 inventory. | A13.3 |
| Project trust shape | Project trust objects carry `schema_version` and are validated by `project_trust_schema.py` · `validate_project_trust()`. | `project_trust_schema.py` |
| Task and runtime state | `<HOME>/.local/state/llmtool/tasks` by `task_store.py` · `default_root`, plus `.worker-availability.json`, `.d6-binding-journal.json`, `.developer-assignments.json`, and per-task lock sidecars. | A13.3 |
| Runtime and evidence state | `skill-ledger.jsonl`, `pm-runtime/`, `approved-install.json`, `owner-instruction-inbox/inbox.json`, `board-ledger.json`, diagnostics home, `review-refusals/`, `review-verdict-posts/`, and `gw-agent-sessions/`. | A13.3 |
| Developer routes and worker policy | `developer_routes/__init__.py` · `load_route_config()` reads `developer-routes.json`; `worker_dispatch.py` · `_policy_path()`, `_policy_candidates()`, and `_parse_policy()` read `worker-dispatch.json`. A per-user policy location is proposed only; a per-user route location is an open question. | A13.4 |
| Install record | Proposed per-user record with installation metadata and artifact identity; exact filename and location are open. | launcher |
| Consents and acceptances | No per-user consent or acceptance file is established by any read file. | `UNKNOWN` |

The Roadmap A13.6 row requires “compatible state migration, rollback and uninstall preserving project/user data by default” (Roadmap, A13.6 row). This note treats that phrase as a default-preservation requirement, not as proof that any current lifecycle command preserves data.

### 2.3 Strict loader behaviour already in the read code

- `config.py` · `_read_yaml()` refuses a non-regular file, a broken symlink, a file over `CONFIG_LIMIT` (64 KiB), malformed YAML, YAML aliases, duplicate or non-string keys, and a non-mapping document. `_read_yaml()` returns `{}` when the file is absent.
- `config.py` · `_apply_user()` rejects any user-config top-level key outside `providers`, `generation`, `active_provider`, `diagnostics`, `codex_direct`, `repository`, `pm_runtime`, `accounts`, and `roles`. `schema_version` is not in that allowed set.
- `config.py` · `repository_config()` refuses a user config containing `repository` with `TRUST_LEGACY_REPOSITORY_CONFIG`, and maps trust errors to `TRUST_REPOSITORY_CONFIG_INVALID` or the trust error code. Repository identity is read from owner trust, not from `config.yaml`.
- `project_trust_schema.py` · `validate_project_trust()` requires the exact `_TOP_LEVEL_KEYS`, requires `schema_version` to be the integer `1`, and otherwise raises `TRUST_SCHEMA_VERSION_UNSUPPORTED` or `TRUST_SCHEMA_INVALID`.
- `config.py` · `save_config()` writes atomically with a temporary file and replaces only with `replace=True`; it creates the parent directory with mode `0700` and refuses to replace a symlink. This is the only per-user writer shown in the read code.
- A13.4 records that `load_route_config()` raises `ROUTE_CONFIG_INVALID` or `ROUTE_CONFIG_UNAVAILABLE` instead of falling back, and that `_parse_policy()` requires the exact worker key set, a decision date, a reason, and evidence bound to trusted repository configuration. `worker_dispatch.py` · `_read_policy_file()` also refuses a symlink, non-regular file, multiple hard links, an oversize file, and a file that changes during the read.
- The launcher note records that `decide_install_mode()` refuses missing, unknown, conflicting, version-mismatched, or digest-mismatched metadata, and that `check_artifact_identity()` requires exactly its three identity fields.

### 2.4 Version markers established by the read files

| File family | Marker in the read files | Consequence for a newer or older loader |
| --- | --- | --- |
| `config.yaml` | No `schema_version`; `_apply_user()` allows a fixed key set that excludes it. | An older loader refuses a newer config that adds `schema_version` or any new top-level key as “forbidden or unsupported field”. A newer loader that starts requiring `schema_version` would refuse every current config until an unversioned-file rule is added. |
| Project trust files | `schema_version` integer `1`, exact top-level keys. | An older loader refuses a newer `schema_version` or extra key. A newer loader that drops version 1 support would refuse current files unless a migration window exists. |
| Install record | Proposed `schema_version` integer `1`; exact decision fields and exact identity fields. | The proposed checks refuse unknown fields and version mismatches. How an older record is handled by a newer loader, or a newer record by an older loader, is `UNKNOWN` until implemented. |
| `developer-routes.json` | `schema_version` integer `1`; `load_route_config()` requires it and rejects another version. | An older loader refuses a newer `schema_version`. A newer loader that drops version 1 support would refuse current files unless a migration window exists. |
| `worker-dispatch.json` | `schema_version` integer `1`; `_parse_policy()` requires it and rejects another version. | An older loader refuses a newer `schema_version`. A newer loader that drops version 1 support would refuse current files unless a migration window exists. |
| `registry.json`, task store, and other A13.3 state | No `schema_version` stated in the read files. | Refusal behaviour across versions is `UNKNOWN`; A13.3 marks the project-scoping and partitioning of this state open. |

## 3. Shared migration and preservation options

These options are defined once and referenced by each lifecycle case in section 4. They are options, not recommendations. This note chooses none of them.

### 3.1 Migration options

- **M1 — Version-gated forward migration with backup.** Each affected file family gets an explicit version marker (or a documented “absent means version 1” rule), a loader that reads the marker before parsing, a backup of the old file, and an atomic write of the migrated file. A loader that meets a newer version it does not support refuses with a distinguishable code and does not rewrite the file. A downgrade path must either restore the backup or read the older schema.
- **M2 — Side-by-side versioned files with dual readers.** The old file is left untouched and a new-version file is written beside it; loaders select the file by an explicit version or a documented precedence. Rollback can continue to read the old file. The cost is two sources of truth, duplicate-write rules, and an ambiguity refusal when both exist and disagree.
- **M3 — Optional compatibility window (variant of M1 or M2).** A loader supports versions N and N-1 only and refuses older or newer versions with a fixed code after the window closes. This is not a separate migration mechanism; it constrains how long M1 or M2 must work.

### 3.2 Preservation options

- **P1 — Lifecycle never deletes per-user data.** Update, rollback, uninstall, and interrupted upgrade leave config, trust, registry, task state, runtime state, and the install record in place. Only an explicit purge or export command removes data, and uninstall prints the preserved location. Before any migration, the old file is backed up.
- **P2 — Snapshot and restore around lifecycle operations.** Before update or migration, a retained snapshot copies the per-user file contents into a snapshot location; a manifest of file versions and digests may be written beside it, but the manifest alone stores no contents. Rollback restores the matching retained snapshot; uninstall keeps the snapshot and the live state; interrupted upgrade resumes from the retained snapshot or rolls back to it. If only a manifest exists, manifest-only restore or resume is unavailable and the recovery path reports that it cannot restore data.
- **P3 — Portable export (variant of P1 or P2).** Lifecycle operations write a version-independent export of per-user data — the file contents or a documented portable representation, plus a manifest of file names, versions and digests — so that a later install can import it. The manifest alone carries no restorable contents. This does not by itself decide whether the live files are deleted.

### 3.3 Doctor reporting principles

The read files establish only `config.py` · `inspect_config()` as a current offline projection: it returns `settings`, `provider_type`, `readiness`, and a `credential` membership state without reading the credential value. The Roadmap A13.4 exit evidence names “version, configuration, project registration and doctor diagnostics” (Roadmap, A13.4 row). The exact doctor command, output format, and lifecycle report location are `UNKNOWN`.

The proposed reporting rules below are requirements for the ruling, not implemented behaviour:

- Report package name and version and installed mode from the install record, without printing identity values or credentials.
- Report artifact identity as a status (`match`, `missing`, `unreadable`, `mismatch`), not as the integrity string.
- Report each per-user family as present/absent/unreadable and its detected schema version or `UNKNOWN`.
- Report migration and preservation actions actually taken, the backup or snapshot location, and any refusal code.
- Report `UNKNOWN` for anything not observed; never turn a missing record or a mixed tree into “ready”.

## 4. Lifecycle cases

### 4.1 Update to a newer version

**npm tree effect.** The read files do not state what npm does to an existing package tree on update. The launcher note proposes that the tarball contains the launcher, packed Python core, package data, and helper scripts, and that installed mode is selected by an install record (launcher, sections 4 and 5). Whether npm replaces the tree atomically, keeps a previous copy, or re-runs the install hook on update is `UNKNOWN`.

**Per-user data effect.** Per-user data lives outside the npm tree: `config.py` · `user_config_path()` and `user_config_paths.py` · `user_config_dir()` place config under the user config area, A13.3 places trust and registry under the user config area and task, runtime, and evidence state under the user state area, and the launcher places the install record per user (launcher, section 4). Replacing the package tree therefore does not by itself rewrite those files. Configuration, project trust, registry, task/runtime state, and any per-user route or policy override (proposed in A13.4, not established as a per-user file) stay at their current versions and are read by the newer loader; consents and acceptances are `UNKNOWN`. Whether an update rewrites the install record is `UNKNOWN`; the launcher note only says the record is written once at install. A newer core may read the old files with a newer loader.

**Strict loader refusals.** Files without a `schema_version` include `config.yaml` (the `_apply_user()` allowed set excludes `schema_version`), and the read files state no marker for `registry.json` or the task/runtime state. A newer loader that requires a version would refuse those current unversioned files unless it treats absence as version 1. Files with a version include project trust (`schema_version` `1`), `developer-routes.json` (`schema_version` `1`, required by `load_route_config()`), `worker-dispatch.json` (`schema_version` `1`, required by `_parse_policy()`), and the proposed install record (`schema_version` `1`); an older loader refuses a newer version, and a newer loader may refuse version `1` if it drops support. A newer `config.yaml` that adds any new top-level key is refused by the current `_apply_user()` as an unsupported field.

**Migration options.** M1 would read a version, back up, migrate to the newer schema, and refuse downgrades it cannot read. M2 would write the newer schema beside the old file and keep the old file readable for rollback. M3 would set how many versions the newer loader still accepts.

**Preservation options.** P1 would leave every per-user file in place and back it up before migration. P2 would retain a pre-update snapshot of the file contents beside the live data; P3 would also write a content-bearing portable export with its manifest.

**Doctor should report.** The new package version and installed mode, the artifact identity status, the detected schema version of config, project trust, route/policy data, registry, task state, and the install record, the migration action and backup location, any refusal code, and `UNKNOWN` for any family the read files do not establish. Doctor must not print credential values or identity strings.

### 4.2 Rollback to an older version

**npm tree effect.** The read files do not state how npm installs an older tarball over a newer one, whether it removes only the newer package tree, or whether it re-runs the install hook. That is `UNKNOWN`. The launcher note requires fail-closed behaviour when the install record and the running artifact do not match (launcher, section 4), so a rollback that leaves a newer record beside an older tree is a mismatch case, not a success.

**Per-user data effect.** The newer core may have written newer per-user schemas before rollback. Those files remain outside the package tree. Configuration, project trust, registry, task/runtime state, and any per-user route or policy override may therefore be at a newer schema than the older loader understands; consents and acceptances are `UNKNOWN`. The read files do not establish a downgrade writer; `config.py` · `save_config()` only replaces a file when called with `replace=True`, and the read code does not call it from a lifecycle command. Whether rollback rewrites or preserves the install record is `UNKNOWN`; the proposed record is written at install, and rollback may or may not count as an install.

**Strict loader refusals.** An older loader with the current `_apply_user()` refuses a newer `config.yaml` that added `schema_version` or any new top-level key. An older `validate_project_trust()` refuses a project trust file whose `schema_version` is not `1` or whose key set changed. An older `load_route_config()` refuses a `developer-routes.json` whose `schema_version` is not `1`, and an older `_parse_policy()` refuses a `worker-dispatch.json` whose `schema_version` is not `1`. A newer install record can be refused by an older `decide_install_mode()` as a version or unknown-field refusal, and a newer artifact identity record can be refused by an older `check_artifact_identity()` if any of its three fields differ. Files without a version marker (currently `config.yaml`, `registry.json`, and the task/runtime state) have no established way to declare the newer schema, so an older loader may accept them while misreading new semantics; that is `UNKNOWN` from the read files and is a reason to define a marker before relying on rollback.

**Migration options.** M1 needs an explicit downgrade or backup-restore path; a forward-only migration is not a rollback. M2 is naturally rollback-friendly because the old-version file is retained and selected explicitly. M3 would state whether the older loader supports the newer file version at all.

**Preservation options.** P1 would keep the newer per-user files untouched and let the older loader refuse what it cannot read, rather than deleting them. P2 would restore the snapshot taken before the update; P3 would import the older export if one exists.

**Doctor should report.** The running (older) package version and the recorded install version, artifact identity status, the schema version of every per-user family, which files were refused and with which fixed code, whether a snapshot or backup was restored, the preserved data location, and `UNKNOWN` where no read file establishes the value. Doctor should not report “ready” when the record and the running artifact disagree.

### 4.3 Uninstall

**npm tree effect.** As established by the npm lifecycle effects addendum ([`a13-6-npm-lifecycle-effects.md`](./a13-6-npm-lifecycle-effects.md), PR #4577), `npm uninstall -g` removes the global package tree and the `bin` symlink (`llmtool` → `bin/llmtool.js`) that npm installed on the package's behalf (npm 7–11), and `tools/llmtool/npm/package.json` on `main` declares no `scripts` field (so no `preuninstall`, `uninstall`, or `postuninstall` hook runs; npm 7–11 also does not support uninstall lifecycle hooks, unlike npm 6). The launcher note says v1 ships no installer (launcher, section 2), so the read files establish no separate uninstall program either. What the addendum leaves `UNKNOWN` for uninstall is whether empty parent directories remain, whether removal is atomic or what partial removal looks like if interrupted, edge cases such as a `bin` link changed outside npm, whether `npm uninstall` evicts any npm cache entry, and whether any other installed version's manifest declares scripts (which npm 7–11 would not run on uninstall).

**Per-user data effect.** The Roadmap A13.6 row requires uninstall to preserve project/user data by default (Roadmap, A13.6 row). Per-user data is outside the npm tree per section 2.2, so a package-tree-only removal would leave configuration, project trust, registry, task/runtime state, and any per-user route or policy override in place. Whether npm or any hook removes anything under the user config or state areas is `UNKNOWN`; the read files establish no cleanup code. Whether the install record is kept or removed is also `UNKNOWN`. Consents and acceptances are `UNKNOWN` because no read file establishes them.

**Strict loader refusals.** No loader runs after the package tree is removed unless another installation reads the files later. On a later reinstall, the same version rules as section 4.1 or 4.2 apply: `config.yaml` has no marker and a fixed allowed key set, project trust, `developer-routes.json`, and `worker-dispatch.json` require `schema_version` `1`, and the install record is proposed with `schema_version` `1`. A reinstall under a newer or older loader may therefore refuse files left by the removed version. The read files do not establish an uninstall-time parser.

**Migration options.** M1 would leave the state at its current version with a version manifest and migrate only on the next run or install. M2 would export or convert the state to a version-independent side-by-side form during uninstall, without deleting the live files. M3 would define whether a later installer supports the left-behind versions.

**Preservation options.** P1 would keep all per-user data, remove only the package tree if npm does so, and print the preserved location. P2 would keep the pre-uninstall snapshot and the live state. P3 would additionally write a portable export so a later install can import without guessing versions.

**Doctor should report.** Doctor must run before the package tree disappears if the CLI is the only entry point; whether a post-uninstall doctor exists is `UNKNOWN`. The pre-uninstall report should state the package version and install mode, the artifact identity status, every per-user family that will be preserved and its location, the schema versions present, whether the install record is kept, and any deletion that will occur. It should report `UNKNOWN` for any npm cleanup behaviour the read files do not establish. A post-uninstall report cannot be claimed without an entry point that survives uninstall.

### 4.4 Interrupted upgrade

**npm tree effect.** The read files do not state whether npm update is atomic, whether an interrupted update can leave a mixed launcher, Python core, package-data, or helper-script tree, or whether npm retries. That is `UNKNOWN`. The launcher note requires the launcher to refuse when the packed core is missing or the artifact identity record does not match (launcher, section 2), and A13.4 requires missing packaged resources to fail closed rather than fall back. Those rules describe the refusal, not the tree state npm leaves.

**Per-user data effect.** An interrupted update can interrupt a migration as well as a package replacement. Configuration, project trust, registry, task/runtime state, and any per-user route or policy override can be left at either version; consents and acceptances are `UNKNOWN`. The read files establish no migration journal and no lifecycle writer beyond `config.py` · `save_config()`, which writes a temporary file and replaces only when called. Whether a partial migration leaves a temporary file, a backup, or a half-written state file is therefore `UNKNOWN`; any implementation must decide whether it writes a backup and a resumable record. Per-user data outside the package tree is otherwise not changed by the package replacement itself.

**Strict loader refusals.** A mixed tree can pair a newer loader with older package data or an older loader with newer per-user files. `config.yaml` without a marker and with a fixed allowed key set, project trust, `developer-routes.json`, and `worker-dispatch.json` with `schema_version` `1`, and the proposed install record with `schema_version` `1` are the concrete refusal points in the read files. A missing or mismatching install record is refused by the proposed `decide_install_mode()` and `check_artifact_identity()` checks. A missing installed resource is refused by the A13.4 rules rather than read from another copy. Whether a partially written per-user file is detected depends on the loader and is `UNKNOWN`.

**Migration options.** M1 would journal the step, resume forward from the last completed step, and refuse if the journal is ambiguous. M2 would keep the old versioned file and restore it, rolling back the upgrade. M3 would decide how many versions the recovery path may cross.

**Preservation options.** P1 would leave all per-user data untouched and refuse to delete anything during recovery. P2 would restore the retained pre-upgrade snapshot (file contents) or resume from that retained snapshot; a digest recorded only in a manifest cannot restore or resume on its own, so recovery without a retained snapshot or export is reported unavailable. P3 would keep a content-bearing export as a last-resort import source.

**Doctor should report.** The last completed and first incomplete lifecycle step if a journal exists, the running package version versus the record version, artifact identity status, whether the tree is complete or mixed, the schema version and readability of each per-user family, any temporary or backup files, the recovery action available, and `UNKNOWN` where npm or the migration path does not establish the state. A doctor running from a mixed tree must report the mismatch and refuse “ready” rather than report the newer version as installed.

## 5. Acceptance boundaries and non-claims

- This note is documentation only. No module was changed, no npm tree was inspected, and no install, update, rollback, uninstall, or upgrade was run.
- The npm tree effects of update, rollback, uninstall, and interrupted upgrade are `UNKNOWN` from the read files; this note does not invent them.
- The install record is a proposal in the launcher note, not an implemented file. Its filename, observed integrity source, and lifecycle rewrite rules remain open there.
- A per-user worker policy is proposed in A13.4, not implemented. A per-user route file and a per-user policy consent or acceptance record are not established by the read files.
- Consents and acceptances are `UNKNOWN`; no path, format, or authority is claimed for them.
- The strict checks in `config.py`, `project_trust_schema.py`, A13.4, and the launcher note remain required. Nothing here disables, bypasses, or weakens a source-freshness, dispatch-policy, route-configuration, project-trust, D6, or Review refusal.
- No public npm publication, release approval, or provenance upload is proposed or authorized by this note.

## 6. Questions for a ruling

1. What per-user records hold consents and acceptances, and which file and function are authoritative for them? The read files establish none. **Still open (2026-12-19):** see [section 7](#7-advisor-technical-rulings-2026-12-19).
2. Should `config.yaml`, `registry.json`, and the A13.3 state files gain an explicit schema marker, or should absence continue to mean the current schema? What supported version window should apply to `developer-routes.json`, `worker-dispatch.json`, project trust, and the install record, each of which requires (or is proposed to require) `schema_version` `1`? **Still open (2026-12-19):** see [section 7](#7-advisor-technical-rulings-2026-12-19).
3. For update and rollback, should M1 (forward migration with backup), M2 (side-by-side files), or M3 (bounded compatibility window) be the ruling, and must rollback be supported across more than one schema version? **Ruled (Advisor technical ruling, 2026-12-19):** see [section 7](#7-advisor-technical-rulings-2026-12-19).
4. Should migration run automatically on first run, or only through an explicit command or doctor action? **Ruled (Advisor technical ruling, 2026-12-19):** see [section 7](#7-advisor-technical-rulings-2026-12-19).
5. Should uninstall preserve all per-user data by default, and if so, which command, if any, is allowed to purge it? Should the install record be kept or removed? **Factual input (PR #4577, [`a13-6-npm-lifecycle-effects.md`](./a13-6-npm-lifecycle-effects.md)):** `npm uninstall` removes only npm's managed package tree and `bin` link, needs no package code to preserve llmtool's per-user paths, and leaves the proposed per-user install record outside npm's removal scope (`tools/llmtool/npm/package.json` on `main` has no `scripts`, and npm 7–11 runs no uninstall hooks). **Open policy choice:** whether llmtool's own design should preserve all per-user data by default, whether to add an explicit purge command (which must run before uninstall or from outside the package), and whether to keep or remove the install record. **Ruled (Advisor technical ruling, 2026-12-19):** see [section 7](#7-advisor-technical-rulings-2026-12-19).
6. Does npm update, rollback, uninstall, or an interrupted upgrade run the install hook again, and what does it do to the package tree? **Answered by PR #4577 ([`a13-6-npm-lifecycle-effects.md`](./a13-6-npm-lifecycle-effects.md)):** Because `tools/llmtool/npm/package.json` on `main` declares no `scripts`, this package has no install or uninstall hook that can run on install, update, older-version install, uninstall, or interruption, while npm documents that global install writes and `npm uninstall -g` removes the global package tree and `bin` symlink (and npm 7–11 runs no uninstall hooks). **Still `UNKNOWN`:** whether `npm update` runs install hooks for another version that declares them, whether npm removes or swaps the old tree atomically on update or older-version install, what partial tree or `bin` link state an interrupted install, update, or uninstall leaves, whether `npm uninstall` evicts npm cache entries or leaves empty parent directories, and what scripts or `bin` entries any other published version's manifest declares.
7. Should a post-uninstall doctor report exist, or is a pre-uninstall report the only supported evidence? If a report survives, where is it stored and how is it trusted? **Ruled (Advisor technical ruling, 2026-12-19):** see [section 7](#7-advisor-technical-rulings-2026-12-19).
8. For an interrupted upgrade, is the recovery authority resume, rollback, or fail closed pending a reinstall? What is the minimum journal or snapshot content? **Ruled (Advisor technical ruling, 2026-12-19):** see [section 7](#7-advisor-technical-rulings-2026-12-19).
9. Which config-location resolver is authoritative: `config.py` · `user_config_path()` under `<home>/.config/llmtool`, or `user_config_paths.py` · `user_config_dir()` with its absolute `XDG_CONFIG_HOME` override? The read files show both without stating which one a lifecycle operation uses. **Still open (2026-12-19):** see [section 7](#7-advisor-technical-rulings-2026-12-19).
10. What exact doctor fields, command, and output schema are required after each lifecycle case, and may doctor print a preserved path or only a status token? **Still open (2026-12-19):** see [section 7](#7-advisor-technical-rulings-2026-12-19).
11. Which preservation option is the default: P1 keep-in-place, P2 snapshot-and-restore, or P3 portable export, and how many backups are retained? **Ruled (Advisor technical ruling, 2026-12-19):** see [section 7](#7-advisor-technical-rulings-2026-12-19).
12. Should the install record and project trust files be migrated by the same mechanism as `config.yaml`, or by a separate versioned reader because their current schemas differ? **Ruled (Advisor technical ruling, 2026-12-19):** see [section 7](#7-advisor-technical-rulings-2026-12-19).

## 7. Advisor technical rulings (2026-12-19)

Status: **Advisor technical rulings** (dated 2026-12-19), not Owner decisions. Spend, scope, and release questions are not technical and are not ruled here.

### 7.1 Ruled questions

- **Questions 11 and 5 (Preservation default and uninstall):** *Advisor technical ruling (2026-12-19).* Preservation **P1** applies: lifecycle operations never delete per-user data. Uninstall keeps every per-user file and the install record, and the user is told where they are kept. Version 1 adds no purge command; adding a purge command later requires its own decision.
- **Question 4 (Migration trigger):** *Advisor technical ruling (2026-12-19).* Migration runs only by an explicit command or a doctor action, never automatically on first run by itself.
- **Question 3 (Update, rollback, and compatibility window):** *Advisor technical ruling (2026-12-19).* **M1** forward migration with a backup of each old file applies, within an **M3** window of the current (`N`) and the previous (`N-1`) schema version. Rollback is supported across one version only, by restoring that backup.
- **Question 12 (Install record and project trust migration):** *Advisor technical ruling (2026-12-19).* The install record and project trust use the same version-gated mechanism as the other files, each with its own reader.
- **Question 8 (Interrupted upgrade recovery):** *Advisor technical ruling (2026-12-19).* An interrupted upgrade fails closed until a reinstall of a complete artifact, with no automatic resume. The minimum record is the backup set.
- **Question 7 (Uninstall doctor report):** *Advisor technical ruling (2026-12-19).* Only a pre-uninstall report is supported evidence; there is no post-uninstall report.

### 7.2 Questions remaining open

- **Question 1 (Consents and acceptances):** *Still open.* No per-user consent or acceptance record or authoritative file/function is established in the read files, and any consent/acceptance policy is non-technical or out of scope here.
- **Question 2 (Schema markers and version windows):** *Still open.* Whether `config.yaml`, `registry.json`, and A13.3 state files gain an explicit `schema_version` marker (or treat absence as current), and the exact supported version window for `developer-routes.json`, `worker-dispatch.json`, project trust, and the install record, remain open pending uninspected state-module review (`UNKNOWN` in the read files) and scope decisions. The schema marker facts for each per-user file family, as read from the code, are recorded in [section 7.4](#74-schema-marker-inventory).
- **Question 9 (Authoritative config-location resolver):** *Still open.* The comparison check now exists as `tools/llmtool/llmtool/config_dir_agreement.py` · `config_dir_agreement()` (pull request 4592), which compares the directory of the path `config.user_config_path` gives with `user_config_paths.user_config_dir` for an environment and home and returns `AGREE`, `DIFFER`, or `XDG_INVALID` with no file system access. Question 9 can be ruled once the check has been run on existing machines and its results recorded.
- **Question 10 (Doctor fields, command, and output schema):** *Still open.* The exact doctor command, output schema, required fields per lifecycle case, and whether doctor may print a preserved path or only a status token remain undecided.

### 7.3 First code pieces implied by the rulings

- **Explicit migration command and doctor migration action (Questions 3, 4):** `tools/llmtool/llmtool/config.py` · `_apply_user()` and `save_config()` for version-gated `config.yaml` handling, old-file backup, and atomic replacement; `tools/llmtool/llmtool/lifecycle_inventory.py` · `inventory_per_user_files()` (from pull request 4589) provides a read-only inventory of the per-user files with each file's state (absent, versioned with its integer schema version, unversioned, unreadable or refused), which migration relies on; explicit migration CLI command and doctor migration action entry point: `UNKNOWN` (no lifecycle migration or doctor command module is established in the read files).
- **Version-gated M1 readers/migrators within the M3 (`N` / `N-1`) window and one-version backup-restore rollback (Questions 3, 12):** `tools/llmtool/llmtool/config.py` · `_apply_user()` (for `config.yaml`), `tools/llmtool/llmtool/project_trust_schema.py` · `validate_project_trust()` (own reader for project trust), `install_mode.py` · `decide_install_mode()` and `artifact_identity.py` · `check_artifact_identity()` (proposed own readers for the install record), and `developer_routes/__init__.py` · `load_route_config()` and `worker_dispatch.py` · `_parse_policy()` (route/policy readers); backup-restore rollback entry point: `UNKNOWN`.
- **Pre-uninstall report and preserved-location output (Questions 5, 7, 11):** `tools/llmtool/llmtool/config.py` · `inspect_config()` (existing offline config/readiness projection); `tools/llmtool/llmtool/lifecycle_inventory.py` · `inventory_per_user_files()` (from pull request 4589) provides a read-only inventory of the per-user files with each file's state (absent, versioned with its integer schema version, unversioned, unreadable or refused), which the pre-uninstall report relies on; pre-uninstall report generator and preserved-location printer: `UNKNOWN` (no uninstall or doctor command module is established in the read files).
- **Interrupted-upgrade fail-closed gate and minimum backup-set check (Question 8):** `install_mode.py` · `decide_install_mode()` and `artifact_identity.py` · `check_artifact_identity()` (proposed fail-closed artifact/install-record checks); backup-set presence/integrity check before migration or recovery: `UNKNOWN`.
- **Authoritative config-location resolver (Question 9):** `tools/llmtool/llmtool/config_dir_agreement.py` · `config_dir_agreement()` (from pull request 4592) compares the directory of the path `config.user_config_path` gives with `user_config_paths.user_config_dir` for an environment and home and returns `AGREE`, `DIFFER`, or `XDG_INVALID` with no file system access; running the check on existing machines and recording its results is still needed before Question 9 can be ruled.

### 7.4 Schema marker inventory

Read from the code on `main` at `de8730d1`: one row per per-user file family. Each fact is as found in the named reader; `UNKNOWN` means the read code does not show it. Where a row says integer `1`, the reader checks the type exactly (`type(...) is int`), so a JSON `true` or `1.0` counts as another value. “Absent marker” means the file exists but carries no marker field; an absent file is a separate case and is not covered here.

| File | Reader (file · function) | Marker field | Accepted values | Absent marker | Other value |
| --- | --- | --- | --- | --- | --- |
| `config.yaml` | `config.py` · `_config_view()`, which reads with `_read_yaml()` and checks with `_apply_user()` | None. `schema_version` is not in the `_apply_user()` allowed key set. | Not applicable. | Not applicable: no current file carries a marker, and every current file is read without one. | A `schema_version` key is refused by `config.py` · `_fields()`, which raises `LLMToolError` with the message `user config: forbidden or unsupported field`; no separate fixed code is shown. |
| `worker-dispatch.json` | `worker_dispatch.py` · `evaluate_for()`, which reads with `_read_policy_file()` and parses with `_parse_policy()` | `schema_version` | Integer `1` (`POLICY_SCHEMA_VERSION`). | Refused: `_parse_policy()` requires the exact top-level key set `schema_version`, `workers` and raises `ValueError`; `evaluate_for()` returns a denied decision with `WORKER_POLICY_INVALID`. | Refused with `WORKER_POLICY_INVALID`, by the same path. |
| `developer-routes.json` | `developer_routes/__init__.py` · `load_route_config()`; the default path comes from `_default_route_config_path()` | `schema_version` | Integer `1`. | Refused with `ROUTE_CONFIG_INVALID`: the top-level keys must be `schema_version` and `routes`, plus the optional `roles` and `remote_test_timeout`. | Refused with `ROUTE_CONFIG_INVALID`. |
| `single-ai-mode.json` | `single_ai_mode.py` · `user_setting_enabled()`; the path comes from `setting_path()` | None. | Not applicable. The setting turns the mode on only when the file is exactly `{"single_ai_mode": true}`. | Not applicable: no current file carries a marker. | A `schema_version` key makes the file another shape: `user_setting_enabled()` returns `False` with no refusal code, so the file is ignored and `enabled()` follows the policy value alone. |
| `places.json` | `place_catalogue.py` · `read_place_catalogue()`, which checks with `_checked_catalogue()` | None in `places.json`; the only top-level key is `places`. Its adjacent endpoint history file (`history_path_for()`) carries `format`. `_read_history()` accepts integer `1` and refuses an absent or other value with `PLACE_CATALOGUE_HISTORY_INVALID`. | Not applicable. | Not applicable: no current file carries a marker. | A `schema_version` key is refused with `PLACE_CATALOGUE_SHAPE_INVALID`. |
| `deployment.json` | `deployment_setting.py` · `read_deployment_setting()`, which checks with `_checked()` | None; the top-level keys are `roles` and the optional `tests`. | Not applicable. | Not applicable: no current file carries a marker. | A `schema_version` key is refused with `DEPLOYMENT_SHAPE_INVALID`. |
| Project registry `registry.json` | The path comes from `project_paths.py` · `registry_paths()`. `project_registry_update.py` · `update_registry()` writes the document. `project_register_plan.py` · `build_register_plan()` reads it through `project_files_read.read_registry()`. `update_registry()` checks an existing document with `project_key.check_registry()`. | `schema_version`, written as integer `1` by `update_registry()`. `build_register_plan()` uses `{"schema_version": 1, ...}` as the empty registry when the file is absent. | `UNKNOWN`: the check is in `project_key.py` · `check_registry()` and `project_files_read.py` · `read_registry()`, which are not in the read code. | `UNKNOWN`, for the same reason. | `UNKNOWN`, for the same reason. |
| Project trust: the legacy `trust.json` and `projects/<key>/trust.json` (paths from `project_paths.py` · `registry_paths()`) | `trust.py` · `load_trust()` with `_validate_schema()` for the legacy file; `project_trust_schema.py` · `validate_project_trust()` for a project trust object (the read code does not show the loader for the per-project file) | `schema_version` | Integer `1`. | Refused with `TRUST_SCHEMA_INVALID`: `trust.py` · `_exact()` requires the exact key set. | Refused with `TRUST_SCHEMA_VERSION_UNSUPPORTED`. |
| `owner-anchors.json` | `owner_anchors.py` · `load_owner_anchors()`, which checks with `_validate_schema()` | `schema_version` | Integer `1`. | Refused with `OWNER_ANCHORS_SCHEMA_INVALID`, because `schema_version` is in `_TOP_LEVEL_REQUIRED`. | Refused with `OWNER_ANCHORS_SCHEMA_VERSION_UNSUPPORTED`. |
| Install metadata `install-metadata.json` | `source_freshness.py` · `_artifact_status()` looks for it in the `llmtool` package directory and its parent and passes the parsed object to `install_mode.decide_install_mode()`. `tools/llmtool/npm/pack_manifest.py` · `_build_metadata_bytes()` writes it. | `schema_version`, written as integer `1` by `_build_metadata_bytes()`. | `UNKNOWN`: `install_mode.py` · `decide_install_mode()` decides, and it is not in the read code. | `UNKNOWN` which code `decide_install_mode()` raises. `_artifact_status()` returns that code if it is in `install_mode.ARTIFACT_ERROR_CODES`, else `install_mode.ARTIFACT_METADATA_INVALID`; the string value of either is not in the read code. | `UNKNOWN`, by the same path as an absent marker. |

This subsection records facts only and makes no ruling. Question 2 stays open until the Advisor rules on it from this table.
