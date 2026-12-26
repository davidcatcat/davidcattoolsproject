# A13.6 on main: what is built for release and lifecycle, and what is missing (#2793)

`llmtool` `0.1.0` is released on npm as `@davidcatcat/llmtool` — see [State after the release of 0.1.0, 2026-12-26](#state-after-the-release-of-010-2026-12-26).

Gap note for row A13.6 of the [Roadmap](../../tools/llmtool/ROADMAP.md),
read at `b383d292605da3259dcd6910947ad49a5e975078`. The Task named main
`bbe337ac` for its starting facts; the difference between the two was not
examined. The four older A13.6 notes
([a13-6-lifecycle-inventory.md](a13-6-lifecycle-inventory.md),
[a13-6-lifecycle-options.md](a13-6-lifecycle-options.md),
[a13-6-npm-lifecycle-effects.md](a13-6-npm-lifecycle-effects.md), and
[a13-6-public-source-inclusion.md](a13-6-public-source-inclusion.md)) hold
earlier inventories, options, and rulings; where they differ, this page
describes the code and guides read on main.

File names without a folder are in `tools/llmtool/llmtool/`. **UNKNOWN** means
the deciding code was not in the read set. Code references name file and
function (or module-level name), with no line anchors. This page changes no
code and decides nothing for the Owner.

**In short.** Deterministic npm tree building, PyYAML vendoring, manifest and
integrity verification, the install-mode write gate, read-only
`uninstall-report`, and 12-file `lifecycle` backup/check/restore are on main.
What is still missing for A13.6 is TreeGuard packing, compatible schema
migration, keeping newer project registrations on restore (PR #4809 in test),
removing remaining owner literals and `policy.json` from exported trees,
a clean-export/preflight step, update/rollback instructions in the install
guide, and Owner release decisions (`package.json` still carries placeholders
and `"private": true`).

## 1. What A13.6 names, and what does it on main

| Item | What does it on main | State |
| --- | --- | --- |
| Versioned npm build | `tools/llmtool/npm/build_tree.py` (`build_tree`, `build_tree_from_commit`, `main`) copies allowlisted core files from a tree or exact commit into `<output>/python`. `tools/llmtool/npm/vendor_yaml.py` (`vendor_yaml`, `_select`) vendors SHA-256-verified PyYAML into `python/_vendor`, and `tools/llmtool/npm/python_bootstrap.py` (`_run`) launches `llmtool.entrypoint:main`. `npm_package_name.py` (`validate_package_name`) checks package-name syntax. `tools/llmtool/npm/package.json` still has placeholder `name`/`version` and `"private": true`, with no `scripts` or dependencies. | partly |
| Verifiable artifact and checksums | `tools/llmtool/npm/pack_manifest.py` (`write_manifest`, `_collect_relative_paths`, `_build_metadata_bytes`) builds `artifact-manifest.json` via `artifact_manifest.py` (`build_manifest`, `manifest_digests`, `verify_manifest`), computes SHA-256 `artifact_digest` and SHA-512 SRI `integrity` (`npm_integrity.py`, `parse_npm_integrity`), and writes `python/install-metadata.json`. `install_mode.py` (`decide_install_mode`), `artifact_identity.py` (`check_artifact_identity`), `artifact_freshness.py` (`decide_artifact_freshness`), and `installed_write_gate.py` (`require_fresh_install`) enforce verified-install checks (`source_freshness.py` internals beyond `install_state` are UNKNOWN). | done |
| Documented dependencies | `tools/llmtool/npm/vendor_yaml.py` (`_VERSION`, `_check_metadata`) pins pure-Python PyYAML (`>=6.0,<7`), and `tools/llmtool/npm/package.json` declares no npm dependencies. [a13-4-clean-machine-check.md](../guides/a13-4-clean-machine-check.md) and [a13-install-guide-draft.md](../guides/a13-install-guide-draft.md) document Python `>=3.9`, Node.js/npm, and at least one agent CLI on `PATH`, with no bundled Python and no Windows support. The install guide is still `DRAFT` with `<PACKAGE_NAME>`/`<LLMTOOL_CLI>`, and a licence inventory is not yet done ([a13-requirements-inventory-20261212.md](a13-requirements-inventory-20261212.md)). | partly |
| Update | `tools/llmtool/npm/package.json` has no `scripts`, so `npm install`/`update` replaces only the package tree and `bin` link without touching per-user data ([a13-6-npm-lifecycle-effects.md](a13-6-npm-lifecycle-effects.md)). `lifecycle_cli.py` (`add_lifecycle_parser`, `run_lifecycle`) and `lifecycle_backup.py` (`create_backup_set`) snapshot the 12 files in `lifecycle_inventory.py` (`PER_USER_FILES`) before update, gated by `installed_write_gate.py` (`require_fresh_install`). No update section exists in [a13-install-guide-draft.md](../guides/a13-install-guide-draft.md), and `PER_USER_FILES` excludes `projects/<key>/trust.json` and `<HOME>/.local/state/llmtool`. | partly |
| Compatible state migration | `lifecycle_inventory.py` (`inventory_per_user_files`, `_classify_mapping`) reports `absent`, `versioned` (integer `schema_version`), `unversioned`, `unreadable`, or `refused`. [a13-6-lifecycle-options.md](a13-6-lifecycle-options.md) records the Advisor ruling (M1 forward migration with backup in an M3 `N`/`N-1` window, explicit command only), but no schema-migration command or `N`/`N-1` v2 reader/migrator exists on main; current loaders strictly reject unknown keys or non-`1` versions. | missing |
| Rollback | `lifecycle_backup.py` (`create_backup_set`, `check_backup_set`) creates and verifies backup sets with `manifest.json`; `lifecycle_restore.py` (`restore_backup_set`) takes a pre-restore backup and atomically replaces the 12 `PER_USER_FILES` entries (`_atomic_replace_0600`) without deleting unlisted files. Gated by `installed_write_gate.py` (`require_fresh_install`). PR #4809 (keeping the current project list on `restore`) is in test and not merged; `trust.json`, `projects/<key>/trust.json`, and state under `<HOME>/.local/state/llmtool` are not restored; [a13-install-guide-draft.md](../guides/a13-install-guide-draft.md) has no rollback section. | partly |
| Uninstall | `uninstall_report.py` (`build_report`, `run_uninstall_report`, `CLOSING_LINE`) prints read-only version, install state (`_install_state_line`), data directories (`_directory_lines`), per-user files (`_per_user_file_lines`), and metadata path (`_metadata_line`), stating `npm uninstall` keeps all listed items. `tools/llmtool/npm/package.json` has no uninstall scripts, and [a13-install-guide-draft.md](../guides/a13-install-guide-draft.md) documents `uninstall-report` + `npm uninstall`. Still uses `<PACKAGE_NAME>` and has no clean-machine uninstall run recorded. | partly |
| One-way export to a clean public repository | `tools/llmtool/npm/build_tree.py` (`build_tree_from_commit`, `_collect_commit_files`) collects `ALLOWLIST_PATTERNS` from one commit. Per [a13-6-public-source-inclusion.md](a13-6-public-source-inclusion.md), four collected files still carry `ALLOWLIST` owner literals (`worker_dispatch.py`, `test_triage_worker.py`, `github_identity.py`, `scripts/d6_worktree_lifecycle.py`), `build_tree.py` still packs `policy.json` (`_TOP_LEVEL_FILES`), non-Python packed files (`SKILL.md`, `bin/llmtool.js`, `python_bootstrap.py`, `package.json`) are not scanned by the owner-literal guard, and no clean-export script or neutral template exists yet. | partly |
| Split into product core, optional parts, and self-development environment | `tools/llmtool/npm/build_tree.py` (`ALLOWLIST_PATTERNS`, `_EXCLUDED_DIR_NAMES`, `_EXCLUDED_DIR_SUFFIXES`) excludes `tests`, `build`, `dist`, `__pycache__`, and `.egg-info`, and [a13-6-lifecycle-inventory.md](a13-6-lifecycle-inventory.md) / [a13-6-public-source-inclusion.md](a13-6-public-source-inclusion.md) inventory packed vs. per-user files. However, `build_tree.py` still packs `policy.json` (self-development settings) and `scripts/d6_worktree_lifecycle.py`, and no single manifest on main lists product core, optional parts, and self-development environment apart. | partly |
| TreeGuard packed with a pinned version | `tools/llmtool/npm/build_tree.py` (`ALLOWLIST_PATTERNS`) collects only from `tools/llmtool/llmtool`, `tools/llmtool/scripts`, `policy.json`, and `pyproject.toml`. `tools/llmtool/npm/package.json` declares no dependencies. TreeGuard is not packed, and installed-package TreeGuard discovery is open ([a13-requirements-inventory-20261212.md](a13-requirements-inventory-20261212.md)). | missing |

## 2. Would the present code and guides show the exit evidence?

### Verified artifact built from the published source revision

**Not shown yet; code is mostly in place, but placeholder metadata and no
clean-machine run stop it.** `tools/llmtool/npm/build_tree.py`
(`build_tree_from_commit`), `vendor_yaml.py` (`vendor_yaml`), and
`pack_manifest.py` (`write_manifest`) build a manifest-verified tree with
`artifact-manifest.json` and `python/install-metadata.json` from an exact
commit, and [a13-4-clean-machine-check.md](../guides/a13-4-clean-machine-check.md)
(Step 1a) gives the commands. What stops it: `tools/llmtool/npm/package.json`
still carries `"llmtool-placeholder"`, `"0.0.0-placeholder"`, and
`"private": true`; there is no published source revision yet; and
[a13-4-clean-machine-check.md](../guides/a13-4-clean-machine-check.md) and
[a13-release-build-draft.md](../guides/a13-release-build-draft.md) record no
executed build or install.

### Update, rollback, and uninstall each shown once, including one interrupted upgrade

**Not shown yet; blocked by placeholder packaging, missing migration, unmerged
PR #4809, and guide gaps.**

- **What a user does on main for an update:**
  1. Run `llmtool lifecycle backup` (`lifecycle_cli.py` · `run_lifecycle`,
     `lifecycle_backup.py` · `create_backup_set`, gated by
     `installed_write_gate.py` · `require_fresh_install`) to snapshot the 12
     files in `lifecycle_inventory.py` (`PER_USER_FILES`).
  2. Run `npm install -g <pkg>@<new-version>` or `npm update -g <pkg>`
     (`tools/llmtool/npm/package.json` has no `scripts`, so per-user files are
     untouched per [a13-6-npm-lifecycle-effects.md](a13-6-npm-lifecycle-effects.md)).
  3. Run `llmtool lifecycle inventory` and `llmtool doctor` to check state.
  - *Only text / what stops it:* [a13-install-guide-draft.md](../guides/a13-install-guide-draft.md)
    has **no update section**; `lifecycle backup` does not cover
    `projects/<key>/trust.json` or `<HOME>/.local/state/llmtool`; and no
    schema-migration command exists if schemas advance.

- **What a user does on main for a rollback after a bad update:**
  1. Reinstall the prior version with `npm install -g <pkg>@<older-version>`
     (npm has no separate rollback command; [a13-6-npm-lifecycle-effects.md](a13-6-npm-lifecycle-effects.md)).
  2. Verify the pre-update snapshot with `llmtool lifecycle check <backup_dir>`
     (`lifecycle_backup.py` · `check_backup_set`) and restore with
     `llmtool lifecycle restore <backup_dir>` (`lifecycle_restore.py` ·
     `restore_backup_set`, which takes a pre-restore backup first and is gated
     by `installed_write_gate.py` · `require_fresh_install`).
  - *Only text / what stops it:* [a13-install-guide-draft.md](../guides/a13-install-guide-draft.md)
    has **no rollback section**; `restore_backup_set` overwrites `registry.json`
    from the backup until PR #4809 merges; and files outside `PER_USER_FILES`
    are not rolled back.

- **What a user does on main for an interrupted upgrade:**
  1. In an unverified or mixed tree, `installed_write_gate.py` ·
     `require_fresh_install` refuses write commands (`setup --apply`,
     `project register`, `lifecycle backup`, `lifecycle restore`, and others)
     with `LLMTOOL_ARTIFACT_*`, while read-only commands (`doctor`, `roles`,
     `uninstall-report`, `lifecycle inventory`, `lifecycle check`,
     `setup --plan`) remain usable ([a13-install-guide-draft.md](../guides/a13-install-guide-draft.md)).
  2. Inspect state with `llmtool uninstall-report` / `llmtool lifecycle inventory`,
     reinstall the complete package with `npm install -g <pkg>@<version>`, and
     if needed run `llmtool lifecycle restore <backup_dir>`.
  - *Only text / what stops it:* The refusal gate and read-only inspection are
    implemented on main, **but** no non-placeholder package exists to test an
    interrupted `npm` upgrade end-to-end, `npm`'s own partial-tree state on
    interruption is `UNKNOWN` ([a13-6-npm-lifecycle-effects.md](a13-6-npm-lifecycle-effects.md)),
    and `source_freshness.py` (`install_state`) was not in the read set (`UNKNOWN`).

- **What a user does on main for an uninstall:**
  1. Run `llmtool uninstall-report` (`uninstall_report.py` · `run_uninstall_report`)
     to record kept directories and files.
  2. Run `npm uninstall -g <pkg>`.
  - *Only text / what stops it:* `uninstall-report` is implemented on main, while
    the `npm uninstall` step uses `<PACKAGE_NAME>` and has not been run on a
    clean machine ([a13-4-clean-machine-check.md](../guides/a13-4-clean-machine-check.md)).

### Clean export and publication preflight

**No.** `tools/llmtool/npm/build_tree.py` (`ALLOWLIST_PATTERNS`,
`_TOP_LEVEL_FILES`) still collects `policy.json` and four files with
`ALLOWLIST` owner literals ([a13-6-public-source-inclusion.md](a13-6-public-source-inclusion.md)),
non-Python packed files are not scanned for owner literals, TreeGuard is not
packed, and no export script, licence inventory, or publication preflight
exists on main ([a13-requirements-inventory-20261212.md](a13-requirements-inventory-20261212.md)).

### Public publication requires explicit Owner release approval

**Shown as a guard and policy rule, not yet wired into a release flow.**
`tools/llmtool/npm/package.json` sets `"private": true`, and
[a13-release-build-draft.md](../guides/a13-release-build-draft.md),
[a13-install-guide-draft.md](../guides/a13-install-guide-draft.md), and
[a13-6-public-source-inclusion.md](a13-6-public-source-inclusion.md) state that
source export and npm publication each require explicit Owner release approval.

## 3. The missing part, smallest first

| # | Outcome | Files written | Waits for |
| --- | --- | --- | --- |
| 1 | `restore_backup_set` keeps the current project list in `registry.json` instead of dropping newer registrations on rollback (PR #4809). | `lifecycle_restore.py` and its tests | PR #4809 test/review/merge |
| 2 | [a13-install-guide-draft.md](../guides/a13-install-guide-draft.md) documents exact user steps on main for update and rollback, keeping `<PACKAGE_NAME>` marked until release. | `docs/guides/a13-install-guide-draft.md` | Piece 1 |
| 3 | The four `ALLOWLIST` files (`worker_dispatch.py`, `test_triage_worker.py`, `github_identity.py`, `scripts/d6_worktree_lifecycle.py`) hold no Owner literals; `build_tree.py` stops packing Owner `policy.json`; non-Python packed files (`SKILL.md`, `bin/llmtool.js`, `python_bootstrap.py`, `package.json`) are checked for owner literals. | `worker_dispatch.py`, `test_triage_worker.py`, `github_identity.py`, `tools/llmtool/scripts/d6_worktree_lifecycle.py`, `tools/llmtool/tests/test_owner_literal_guard.py`, `tools/llmtool/npm/build_tree.py`, neutral template(s) | A13.0/A13.5 binding-to-settings work |
| 4 | One explicit list separates product core, optional parts, and self-development environment, with a third-party licence inventory (including PyYAML). | Inventory/manifest file and `tools/llmtool/npm/build_tree.py` (if needed) | Piece 3; Owner licence decision |
| 5 | TreeGuard is packed at a pinned version in the npm build, and an installed `llmtool` locates it without the source repository layout. | `tools/llmtool/npm/build_tree.py`, `tools/llmtool/npm/pack_manifest.py` (if needed), TreeGuard locator in `llmtool` | `#3989` installed-package TreeGuard location and removal step |
| 6 | An explicit schema-migration command / doctor action backs up per-user files and migrates supported schemas within the `N`/`N-1` window (failing closed on unsupported versions). | Migration module, `lifecycle_cli.py`, schema readers, tests | First `schema_version: 2` change (or synthetic v2 test fixture); Owner question 4 if state scope expands |
| 7 | A one-way export helper writes a clean-history snapshot from an exact commit using Pieces 3–5, and a publication preflight verifies the clean export, `package.json` metadata, `artifact-manifest.json`, and checksums without publishing. | Export and preflight script(s) under `tools/llmtool/npm/` or `scripts/`, tests | Pieces 3–5; Owner questions 1–3 |
| 8 | On a clean supported Mac or Linux machine, build a verified artifact from the target revision and record one run each of install, update, rollback, interrupted upgrade, `uninstall-report` + `npm uninstall`, clean export, and publication preflight. Public publication waits for explicit Owner release approval (`GO`). | Run evidence record only (no code) | Pieces 1–7; Owner questions 1–3 and explicit release `GO` |

## State and rulings, 2026-12-22

1. Piece 1 is merged by pull request 4809, merge 8723d806: a restore keeps the present project list.
2. Piece 2 is merged by pull request 4823, merge 836f16e4: the install guide has the steps for a backup, an update and going back to an earlier version.
3. Of piece 3, the check of the packed files that are not product Python is merged by pull request 4821, merge 228ff262. The Owner literals in the three allowlisted files that the literal guard test names are open; the question what the packed policy.json should hold is settled by point 10.
4. TreeGuard's pinned version is settled by the Advisor, so question 3 below needs no answer of the Owner: TreeGuard is part of this repository, in tools/treeguard, so the packed TreeGuard is the one of the same exact commit that the build reads, and the manifest of the package covers its files.
5. Piece 5 is merged by pull request 4828, merge 024e11cc; the npm build packs TreeGuard from the same commit into the folder python/treeguard, where the packed worktree script looks for it; no installed package has shown it on a clean machine yet.
6. Piece 6 waits until a file format gets its second version; the licence list of piece 4 is written, see point 7, while the choice of llmtool's own licence stays with the Owner.
7. The list of piece 4 is written: the page a13-6-core-and-licences.md in the same folder, merged by pull request 4837, merge a8e882cf, says which files belong to the core of the product, which are optional and which serve only the development of llmtool itself, and names the licence of each part from others.
8. Pull request 4840, merge f04af106: vendor_yaml.py in tools/llmtool/npm refuses an archive of PyYAML that has no licence text, so a package cannot be built with a copy of PyYAML without its licence.
9. Of piece 7, the release check is merged by pull request 4847, merge efccca10: release_preflight.py in tools/llmtool/npm reads a finished package folder and lists with fixed codes what still stops a release. It publishes nothing and changes nothing, and an answer without findings is not a permission to release. The export of a clean snapshot waits for the answers of the Owner to questions 1 and 2 below.
10. By a ruling of the Advisor the package keeps policy.json. The file was read on main 3a331283: it holds only numbers for repairs, tests, waiting times and merges, and the order of the formal Reviewer routes. It holds no person, no account, no address, no path and no key. An installed llmtool reads these limits when it starts, so they are the defaults of the product. The part of piece 3 in the table above that asks to stop packing the file is not done for this reason.
11. The Owner chose the MIT licence for llmtool on 2026-12-23, and the PM recorded the answer on issue 2793, comment 7958670100. The choice publishes nothing. By a ruling of the Advisor the file with the licence text and the licence field of package.json are added in the release step and not now, because this repository is public and a licence text in it would count at once.
12. Pull request 4851, merge 9d3ac523, wrote into package.json of tools/llmtool/npm that the package needs Node.js 20 or newer and macOS or Linux. This changes nothing about the placeholders for name and version, and no install of a package with this entry is recorded yet.

Where it differs from the text above and from the questions below, this section applies.

## State on main, 2026-12-23

1. Pull request 4843, merge a7ac51c7: the test triage command checks its permission link against the repository in the trust settings, and its module test_triage_worker.py holds no Owner literal any more and has left the list of the literal guard test.
2. Pull request 4839, merge 0f95b041: the two options of the worktree script that need an Owner approval link accept the repository of the trust settings, so the fixed link to llmtool's own repository is gone; the one line of the script that the guard test still lists takes the repository from the trust settings.
3. What is left of piece 3 is worker_dispatch.py: four lines there hold links to llmtool's own repository for the policy of the home LLM.
4. Question 3 below is answered by point 4 of the section before and needs no answer of the Owner; of the questions below, the name and visibility of the public repository, the name of the package with the right to publish and the release itself stay open.
5. Question 4 below is answered by the Advisor and needs no answer of the Owner. The record that counts for a consent is the one file for each project in the folder consents, and for a human acceptance the one file for each project and commit in the folder acceptances.
6. For the first release a backup keeps none of the three: not the trust file of a project, not a consent, not an acceptance; the twelve files stay as they are. Reasons: a consent and an acceptance that were taken back leave no trace, so an old copy could bring them back; and an old trust file could make a project trusted that the user has not registered.
7. A restore never writes one of the three. When the restored list names a project whose folder is missing, llmtool refuses this one project and the others go on; when all its Tasks have ended, the user takes it off the list with project unregister and registers it again. A lapsed consent is given again by the user.
8. The design note a13-6-backup-projects-2793.md of task 8431be25 proposes to keep a copy of the trust file in a backup, or to refuse a restore when the list does not fit the trust files; this ruling applies instead: the restore stays as it is, because leaving the list out would also lose the projects that do fit.
9. One code piece is merged by pull request 4909, merge 8b5830b8: the uninstall report also names the folders of projects, consents and acceptances.

Where it differs from the text above and from the questions below, this section applies.

## State 2026-12-24

1. The Owner answered in chat, relayed at [#2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8036759174): the public repository is `davidcatcat/llmtool` and the first version is `0.1.0`. The npm account name was not given, so the package name is open.
2. The export helper `tools/llmtool/npm/export_source.py` (`export_source`, `main`) is merged by pull request 5075, merge `6f73f2ea`. The sentence in point 9 of the section of 2026-12-22 that the export waits for the Owner was too careful, because the helper only writes a local folder.
3. The order from here: one pull request sets the package name, the version, the `repository` entry, the `license` entry, the licence text, and the README together; the source is exported from the head of that pull request and the Owner approves its digest; that pull request is merged only after this approval, because this repository is public and a licence text in it counts at once; after the merge, the export is made again and must give the same digest. The entry `"private": true` stays in `tools/llmtool/npm/package.json` until the Owner's release GO.
4. Each of these four steps needs its own Owner word: the publication of the source, the workflow file, the npm access, and the release GO.
5. What the npm pages state, read on 2026-12-24: publishing from a GitHub workflow without a stored npm credential (trusted publishing) needs npm `11.5.1` or later, Node.js `22.14.0` or later, and a GitHub-hosted runner, and the `repository` entry in `package.json` must match the public repository (`davidcatcat/llmtool`) exactly ([trusted-publishers](https://docs.npmjs.com/trusted-publishers/)); the `npm trust` command page states that the package must already exist on npm ([npm-trust](https://docs.npmjs.com/cli/v11/commands/npm-trust)); a new setting of this kind expires when no publish succeeds with it within 2 days; and a package under an account name is private unless it is published with public access. Two things are not settled by these pages: whether the very first version can be published this way at all, and whether a finished package file can be published this way with a record of its origin. So the first publish may need the Owner's own npm sign-in, and this is checked again before the Owner is asked for npm access. Nothing has been published.

Where it differs from the text above and from the questions below, this section applies.

## State after the release of 0.1.0, 2026-12-26

1. `llmtool` `0.1.0` is released on npm as `@davidcatcat/llmtool`; the release record is at [#2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8073462031).
2. This answers the open release points on this page (Questions 1 and 2 below): the public repository `davidcatcat/llmtool`, the package name `@davidcatcat/llmtool` (with `0.1.0`, `"license": "MIT"`, `"publishConfig": {"access": "public"}`, and no `"private"` entry in `tools/llmtool/npm/package.json`), the `MIT` licence, and the Owner's release approval at [#2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8070745567).
3. Publishing from a GitHub workflow and npm access for an AI are not set up and each needs its own word of the Owner.
4. The independent security review of the release is settled and A13.7 is closed for `0.1.0` with its recorded limits; see the [closure check in a13-exit-evidence.md](a13-exit-evidence.md#closure-check-of-a136-and-a137-for-llmtool-010).

Where it differs from the text above and from the questions below, this section applies.

## Questions only the Owner can answer

Questions 1 and 2 are open and belong to the release, questions 3 and 4 are
answered and kept as the record of what was asked.

1. **Public repository (#3182):** What are the clean-history public
   repository's name and visibility, and is exporting a snapshot to it
   authorized? The licence is answered, see point 11.
2. **npm package identity and publication (#3182):** What are the npm package
   name and initial release version (replacing `llmtool-placeholder`,
   `0.0.0-placeholder`, and `"private": true` in `tools/llmtool/npm/package.json`),
   who holds npm publishing rights, and is public npm publication approved (`GO`)?
3. **TreeGuard pinned version:** Which exact TreeGuard version or commit is
   pinned for packing in the version 1 npm release? The Advisor has settled it,
   see point 4 of the section State and rulings, 2026-12-22.
4. **Consents and backup scope:** Which per-user record is authoritative for
   user consents and human acceptances, and should `lifecycle backup` and
   `restore` cover `consents/` or `projects/<key>/trust.json` beyond the 12
   files in `PER_USER_FILES`? Answered in the section State on main, 2026-12-23.
