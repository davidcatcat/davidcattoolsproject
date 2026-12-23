# A13.6 Backup of project trust files, consents and acceptances (#2793)

Status: **design note only. Changes no code and no other page.** It records
facts from the read set and gives the Advisor a proposal to rule on.

File names without a folder are in `tools/llmtool/llmtool/`. Code references
name file and function or module-level name, with no line anchors. **UNKNOWN**
means the deciding code was not in the read set.

## 1. Recommendation in short

| Record | Backup keeps it? | Restore | Reason |
| --- | --- | --- | --- |
| Per-project trust: `projects/<key>/trust.json` | **Yes**, as a read-only recovery copy | **Show only, never write** | The settings and roots are hard to reconstruct. Writing an old copy could make an unregistered project trusted or leave the list and trust file disagreeing; trust is created or changed only by `project register` or `project update`. |
| External-write consent: `consents/<key>.json` | **No** | **Neither write nor show from backup** | Consent is live authorization bound to the current project trust digest. Revoking removes the file without a tombstone, so a backup copy cannot be told apart from a lapsed or revoked consent. `consent show` is authoritative. |
| Human acceptance: `acceptances/<project>/<head>.json` | **No** | **Neither write nor show from backup** | It approves one exact commit head and has no revocation history. Restoring it could revive an approval for an old head; it is not needed to recover settings. |

No sign-in data is to enter a backup. The present backup reads only the named
allowlist in `lifecycle_inventory.PER_USER_FILES`; the proposal keeps that
allowlist and never copies a configuration directory wholesale.

## 2. Facts: files, writers and bindings

### 2.1 Registered projects

- **Project list:** `$HOME/.config/llmtool/registry.json`. Its document has
  `schema_version: 1`, a `projects` mapping whose entries hold
  `trust_sha256`, and `legacy_migration`.
  - First write: `project_register_commit.commit_register_plan` →
    `_commit_locked` calls `update_registry`, serializes with
    `_registry_bytes`, writes `projects/<key>/trust.json` first with
    `write_project_file`, then writes `registry.json` as the commit point.
  - Settings update: `project_settings_update.commit_settings_update_plan` →
    `_commit_locked` writes `projects/<key>/trust.previous.json` (the old
    settings), then `projects/<key>/trust.json`, then `registry.json` through
    `_updated_registry` with the new `trust_sha256`. The registry write is the
    commit point.
  - Unregister: `project_unregister.build_unregister_plan` → `_build` removes
    only the project's entry from the registry document;
    `commit_unregister_plan` → `_commit_locked` writes `registry.json`.
    Nothing in `projects/<key>/` is deleted.
- **Per-project trust:** `$HOME/.config/llmtool/projects/<key>/trust.json`
  (path from `project_paths.registry_paths`, cited in
  [a13-4-data-directories.md](a13-4-data-directories.md) and
  [a13-6-lifecycle-inventory.md](a13-6-lifecycle-inventory.md)). It carries
  the project's settings, including roots, repository identity and
  `schema_version: 1`. `project_register_commit._commit_locked` creates it;
  `project_settings_update._commit_locked` replaces it.
- **Previous settings copy:**
  `$HOME/.config/llmtool/projects/<key>/trust.previous.json`, written by
  `project_settings_update._copy_path` / `_commit_locked`. It is the base of
  an unfinished update, not a version history.
- **Legacy single-project trust:** `$HOME/.config/llmtool/trust.json`.
  `trust.load_trust` → `_read_trust_bytes` reads it when `LLMTOOL_PROJECT` is
  not set; the per-project selection path is outside the read set (UNKNOWN).
  It is not the per-project trust file.

### 2.2 Consent and acceptance records

- **External-write consent:** one JSON file per project key at
  `<user_config_dir>/consents/<key>.json`.
  `external_write_consent_store.CONSENT_DIRECTORY` is `'consents'`, and
  `_record_path` builds the path under `user_config_dir(env, home)`.
  `consent_cli` (`_grant`, `_show`, `_revoke`) is the interactive command;
  `external_write_consent_store.save`, `load` and `revoke` store, read and
  unlink the file.
  - Fields seen in the read code: `project_id`, `operations`, `trust_sha256`.
    `_validate_record` and `_record_project_key` check `project_id` through
    `check_external_write`. The complete record schema and any version or
    expiry field live in `external_write_authorization` (not in the read
    set), so they are UNKNOWN.
  - **Binding and lapse:** the record is bound to the project by
    `project_id` and the file path key, and to its settings by `trust_sha256`.
    `consent_cli._resolve_project` takes the digest from the registry entry,
    `_in_force` calls `check_external_write(record, project.key,
    project.trust_sha256, record['operations'][0])`, and a
    `REFUSE_TRUST_MISMATCH` result makes `_record_lines` print
    `state: lapsed (the project trust file changed)`.
    `external_write_consent_store.allowed` likewise passes the current trust
    digest and its docstring says a mismatch lapses. Because
    `trust_sha256` is the SHA-256 of the trust file bytes, any settings update
    or schema change changes the digest and lapses the consent (also stated in
    `project_settings_update` and [a13-1-o7-update-ruling.md](a13-1-o7-update-ruling.md)).
    `revoke` unlinks the file; absence means no consent. No revocation
    tombstone or schema-version binding is visible in the read code (UNKNOWN
    beyond it).
- **Human manual acceptance:** one JSON file per project and full commit head
  at `<user_config_dir>/acceptances/<project>/<head>.json`.
  `manual_acceptance_store.ACCEPTANCES_DIRNAME` is `"acceptances"`;
  `acceptance_path` builds the path; `save_manual_acceptance`,
  `load_manual_acceptance` and `remove_manual_acceptance` store, read and
  unlink it.
  - The stored object has exactly `_RECORD_FIELDS = {"project", "head",
    "accepted", "authorized"}`. Both booleans must be true, and `head` must be
    a full commit head through `is_full_commit_head`.
  - It is bound only to the project key and that commit head. It has no
    `trust_sha256`, no settings digest and no schema version. A request for a
    different head finds no record; `remove_manual_acceptance` deletes the
    record. Whether a caller treats a settings update as invalidating an
    acceptance is outside the read set (UNKNOWN); this module has no such
    link.

### 2.3 Sign-in data

No sign-in, credential or token store is named in these project or consent
records. The read set does not enumerate the product's sign-in files; their
names and locations are UNKNOWN. The existing backup never walks the
configuration tree: `lifecycle_backup.create_backup_set` inspects only
`lifecycle_inventory.PER_USER_FILES`. External CLI session directories
(`<HOME>/.claude`, `<HOME>/.codex`) are listed as independent stores in
[a13-6-lifecycle-inventory.md](a13-6-lifecycle-inventory.md) and are outside
this backup.

## 3. What lifecycle currently keeps, writes and reports

`lifecycle_inventory.PER_USER_FILES` has twelve names. The literal names in
the module are `config.yaml`, `registry.json`, `owner-anchors.json`,
`reviewers.json`, `formal-review.json`, `validated-read-cache.json` and
`gateway-profiles.json`; `POLICY_FILE` is `policy.json` (also pinned by the
test below); `ROUTES_FILE`, `SINGLE_AI_MODE_FILE`, `PLACES_FILE` and
`DEPLOYMENT_FILE` come from `user_config_plan` and
`user_config_places_plan` (not in the read set, exact filenames UNKNOWN).
No per-project trust, consent or acceptance file is in that tuple.

| Operation | Code path | What it does |
| --- | --- | --- |
| Backup | `lifecycle_cli.run_lifecycle` → `_run_action` → `lifecycle_backup.create_backup_set` | Calls `lifecycle_inventory.inventory_per_user_files`, accepts only `absent`, `versioned` or `unversioned` states, and copies present `PER_USER_FILES` byte for byte into `<config_dir>/lifecycle-backups/<name>/` with `manifest.json` (`schema_version: 1`, entries `name`, `state`, `schema_version`, `size`, `sha256`). It reads no project trust, consent or acceptance file. |
| Backup check | `lifecycle_backup.check_backup_set` → `_parse_manifest` | Accepts only manifest schema version `1`, exact manifest keys, and names in the current `PER_USER_FILES`; verifies size, SHA-256 and no extra entries. |
| Restore | `lifecycle_restore.restore_backup_set_with_report` (wrapper `restore_backup_set`) | Verifies the set is a direct child of `<config_dir>/lifecycle-backups`, `check_backup_set` is `OK`, and every manifest name is in `PER_USER_FILES` with no duplicate. Takes a pre-restore backup with `create_backup_set`, then atomically replaces each accepted file `0600` through `_atomic_replace_0600`. It skips `registry.json` when `_keeps_present_registry` is true (home-default config dir, present registry readable, at least one project, bytes differ). It never reads or writes `projects/<key>/trust.json`, `consents/` or `acceptances/`. |
| Inventory | `lifecycle_inventory.inventory_per_user_files`; CLI `lifecycle_cli._run_action` | Returns one `PerUserFileStatus` per `PER_USER_FILES` name (state and integer `schema_version` only, no contents), plus a config-dir agreement line in the CLI. `inventory_trust_file` separately inspects the legacy config-dir `trust.json`; `lifecycle_cli` does not call it. Per-project trust, consents and acceptances are not listed. |
| Uninstall report | `uninstall_report.build_report` → `_per_user_file_lines` | Calls `inventory_per_user_files` and appends `inventory_trust_file`, printing name, path, state and schema version only. It therefore names the twelve files plus the legacy `trust.json`, but no per-project trust, consent or acceptance file. `CLOSING_LINE` says every listed item is kept. |

Thus a backup keeps `registry.json` but neither the per-project trust files
nor consents or acceptances. A restore writes back only manifest entries in
`PER_USER_FILES` (the registry subject to the keep rule), so it writes none
of the per-project trust, consent or acceptance files either.

### 3.1 What a user meets when the list and a trust file do not fit

`restore_backup_set_with_report` performs no project-trust check. Restoring a
backup registry, or keeping a present one, can therefore leave
`registry.json` naming a project whose `projects/<key>/trust.json` is missing,
or whose bytes are older or newer than the registry's `trust_sha256`.

The registry entry stores only `trust_sha256`; it has no trust version,
timestamp or direction. Older and newer trust bytes therefore produce the
same digest mismatch unless the file's own `schema_version` is unsupported.
What the read code does:

- **`project list`** (`project_cli.run_project_list` → `_trust_files`) reads
  each project's trust file with `project_files_read.read_project_trust`. A
  missing file yields no bytes; malformed or too-large files use the
  sentinels. The row statuses come from `project_listing.list_projects` (not
  in the read set), so the exact status text and codes are UNKNOWN.
- **`project update`** (`project_settings_update.build_settings_update_plan`
  → `_read_base`, reached by `run_project_update`):
  - trust file **missing** → `TRUST_MISSING`;
  - trust digest differs from the registry entry → if
    `projects/<key>/trust.previous.json` has the registered digest, that copy
    is used as the base to complete an interrupted update; otherwise
    `PROJECT_TRUST_DIGEST_MISMATCH`.
  The commit path repeats the plan under the lock and refuses
  `TRUST_CHANGED_DURING_RUN` if it changed.
- **A new `project register`** (`project_register_plan.build_register_plan` →
  `_registered_projects`) reads every registered project's trust file. A
  missing file, parse failure, selection mismatch or invalid root is mapped
  to `PROJECT_UNIQUENESS_UNVERIFIED`.
- **Trust schema:** a per-project trust file with `schema_version` other than
  `1` fails `project_trust_schema.validate_project_trust`
  (`TRUST_SCHEMA_VERSION_UNSUPPORTED`, recorded in
  [a13-6-lifecycle-inventory.md](a13-6-lifecycle-inventory.md); that module
  is not in this read set). The legacy loader `trust._validate_schema` has
  the same strict version rule and code.
- **Consent commands** (`consent_cli._resolve_project`): a registered key
  with a missing or mismatched trust file fails `check_project_selection`
  before grant, show or revoke; the exact code raised by
  `project_selection` is outside the read set (UNKNOWN). If a refusal carries
  no plain upper-case code, `_refusal_code` prints `CONSENT_REFUSED`.
- **`project unregister`** (`project_unregister.build_unregister_plan` →
  `_build`) reads only the registry, migration marker and Task records, not
  the project trust file; it can remove an entry whose trust file is missing
  or damaged when all its Tasks have ended. It does not delete
  `projects/<key>/`, so the key still collides if registered again
  (`project_unregister._render`).

The restore command itself returns `RESTORE_SOURCE_INVALID` only for an
invalid backup set or path; it has no list/trust refusal today.

## 4. Rules for the proposal

1. A restore never writes a consent or acceptance, so it can never bring back
   one that lapsed or was revoked. Since revocation deletes the record and
   leaves no tombstone, the only safe rule is not to restore them at all.
2. A restore never writes `projects/<key>/trust.json` or
   `trust.previous.json`. A project becomes trusted only through explicit
   `project register`; settings change only through explicit `project update`.
3. Before a restore writes any file, the resulting registry (the kept present
   one or the one from the backup) must agree with the present project trust
   files: every listed key must have a readable trust file whose SHA-256
   equals the registry's `trust_sha256` and whose schema validates. A mismatch
   is refused with a fixed code and nothing is changed; it is never repaired
   by writing a trust file or editing the registry.
4. Manifest schema version `1` backup sets remain readable and restorable.
   New trust copies use a new optional manifest version or section, while
   `_parse_manifest` and `check_backup_set` continue to accept version `1`
   sets with only the old twelve-file list.
5. Backups use an explicit allowlist of file names. Adding project trust
   copies must not turn into a directory walk and must not include
   `consents/`, `acceptances/`, `trust.previous.json`, external CLI session
   stores or any UNKNOWN sign-in file.

## 5. Pieces, smallest first

None of the files below is in `tools/llmtool/sensitive-paths.json` (exact
list, prefixes or globs). The sensitive project writers
(`project_register_commit.py`, `project_settings_update.py`,
`project_unregister.py`, `trust.py`) need no change in these pieces; if the
Advisor later asks for a change there, it is a sensitive-path change.

| # | Outcome | Files written | Waits for | File in `sensitive-paths.json`? | Tests |
| --- | --- | --- | --- | --- | --- |
| 1 | Restore validates the resulting registry against present `projects/<key>/trust.json` before any target write. Missing trust, digest mismatch or unsupported schema refuses with a new fixed `RESTORE_PROJECT_TRUST_MISMATCH` and changes nothing; no trust file is written and no registry is mended. Present registry that already agrees still restores the other files. | `lifecycle_restore.py`; new `tools/llmtool/tests/test_lifecycle_restore_project_trust_2793.py` | Advisor ruling on this note | No | Existing `test_lifecycle_trust_listed_2793.py`; new tests for missing, older/newer mismatch, schema refusal and unchanged files. |
| 2 | Backup keeps current per-project `projects/<key>/trust.json` files as opaque recovery copies for registered keys, in a new manifest section or schema version `2`, while readers still accept version `1`. Consents, acceptances, `trust.previous.json` and sign-in paths are never copied; an unreadable registered trust refuses `BACKUP_SOURCE_INVALID` before writing. | `lifecycle_inventory.py`, `lifecycle_backup.py`; new `tools/llmtool/tests/test_lifecycle_backup_project_trust_2793.py` | Piece 1; Advisor ruling | No | Existing `test_lifecycle_trust_listed_2793.py` (schema 1 and old file list); new tests for version 1 compatibility and excluded record types. |
| 3 | Restore shows which keys have a trust copy in a version `2` backup (key, schema version and digest only) and states that it was not restored; it writes no project trust, consent or acceptance file. Version `1` backups restore as before and show nothing extra. | `lifecycle_restore.py`, `lifecycle_cli.py`; new `tools/llmtool/tests/test_lifecycle_restore_show_trust_2793.py` | Piece 2 | No | Existing `test_lifecycle_trust_listed_2793.py`; new tests that trust bytes stay untouched and output carries no file contents. |
| 4 | `lifecycle inventory` and `uninstall-report` report per-project trust presence and schema version, and whether a `consents/<key>.json` or `acceptances/<project>/<head>.json` file exists, as names, paths and state only, never contents. The uninstall closing line stays true; consents and acceptances remain outside backup. | `lifecycle_inventory.py`, `lifecycle_cli.py`, `uninstall_report.py`; new `tools/llmtool/tests/test_lifecycle_project_records_listed_2793.py` | Pieces 1–3; Advisor choice on report scope | No | Existing `test_lifecycle_trust_listed_2793.py`; new tests for no content, no sign-in path and report lines. |

### 5.1 Present tests that fix the file list

The one test file in the read set is
`tools/llmtool/tests/test_lifecycle_trust_listed_2793.py`:

- `LifecycleTrustListedTests.test_per_user_files_and_inventory_per_user_files_unchanged`
  pins that `TRUST_FILE` is not in `PER_USER_FILES` and that the inventory
  order equals `PER_USER_FILES`.
- `test_inventory_trust_file_states_and_no_content_returned` and
  `test_inventory_trust_file_respects_xdg_and_refuses_relative_xdg` pin the
  separate legacy `trust.json` inventory and its no-content states.
- `test_uninstall_report_lists_trust_json_without_content_or_per_project_trust`
  pins that the uninstall report names legacy `trust.json` and does not name
  a per-project trust file.
- `test_backup_and_restore_keep_unchanged_file_set_without_trust_json` pins
  that a backup set with policy and legacy trust contains only `policy.json`
  in its manifest and that restore leaves legacy `trust.json` untouched.

Other repository tests are outside the read set (UNKNOWN). No test in the
read set pins per-project trust, consent or acceptance handling yet.
