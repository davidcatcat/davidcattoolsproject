# A13.6 npm lifecycle effects for the llmtool npm package

Status: proposed design note. Docs only. No npm command was run, and no installed package tree, bin link, cache entry, or interrupted operation was observed.
Tracking: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793).
Answers: question 6 of [the lifecycle options note](./a13-6-lifecycle-options.md), using the per-user data inventory in [the lifecycle inventory](./a13-6-lifecycle-inventory.md) and the package files on main named in section 2.

## 1. Sources and citation rules

Public npm CLI documentation cited here:

| Citation | Documentation page | npm major versions used |
| --- | --- | --- |
| [npm-install] | npm CLI, `npm-install` | npm 7–11 |
| [npm-update] | npm CLI, `npm-update` | npm 7–11 |
| [npm-uninstall] | npm CLI, `npm-uninstall` | npm 7–11 |
| [npm-scripts] | npm CLI, `scripts` (life cycle scripts) | npm 7–11 |
| [npm-scripts-v6] | npm CLI, `scripts` (life cycle scripts) | npm 6 |
| [npm-folders] | npm CLI, `folders` | npm 7–11 |
| [npm-package-json] | npm CLI, `package.json` | npm 7–11 |
| [npm-config] | npm CLI, `config` | npm 7–11 |
| [npm-cache] | npm CLI, `npm-cache` | npm 7–11 |

Reading rules:

- “This package” means the manifest and files at `tools/llmtool/npm/package.json`, `tools/llmtool/npm/bin/llmtool.js`, `tools/llmtool/npm/python_bootstrap.py`, `tools/llmtool/npm/build_tree.py`, and `tools/llmtool/npm/pack_manifest.py` on main. The manifest names itself `llmtool-placeholder` at version `0.0.0-placeholder`; no other version's manifest or published tarball was read, so another version's scripts, dependencies, and `bin` declarations are `UNKNOWN`.
- An npm claim cites the page it comes from and the npm major version range the page applies to. Anything the cited pages do not settle is marked `UNKNOWN`, not inferred.
- No installed prefix, cache path, or machine state was inspected. Paths below are documented paths relative to `{prefix}`, `{cache}`, or the user's home; their actual values here are `UNKNOWN`.
- Code references name file and function, without line anchors.

## 2. This package's own files on main

- `tools/llmtool/npm/package.json` has a `bin` mapping of `llmtool` to `bin/llmtool.js`. On install, npm documents that it symlinks a declared bin into `{prefix}/bin` for a global install ([npm-package-json], npm 7–11).
- Its `files` list is `bin`, `python_bootstrap.py`, `python`, and `artifact-manifest.json`. npm's package manifest rules govern the packed files listed by `files` ([npm-package-json], npm 7–11). The files on main do not establish the contents of any other published version's tarball.
- `tools/llmtool/npm/package.json` has no `scripts` field at all. It therefore declares no `preinstall`, `install`, `postinstall`, `prepare`, `preuninstall`, `uninstall`, or `postuninstall` script, and no other lifecycle script. It also declares no dependencies.
- `private` is true. npm documents that `"private": true` prevents publication ([npm-package-json], npm 7–11). Together with the placeholder name and version, this is not evidence of a published registry package; effects of installing a published version remain hypothetical.
- The build helpers are not lifecycle scripts: `tools/llmtool/npm/build_tree.py` · `build_tree()` and `build_tree_from_commit()` build a tree for packaging, `tools/llmtool/npm/pack_manifest.py` · `write_manifest()` writes `artifact-manifest.json` into a built tree, `tools/llmtool/npm/bin/llmtool.js` · `main()` checks packed files and launches Python, and `tools/llmtool/npm/python_bootstrap.py` · `_run()` starts the packed core. Nothing in `package.json` invokes them through `scripts`.

## 3. Effects of each lifecycle operation

### 3.1 Fresh global install

**Installed tree.** npm's global package location is `{prefix}/lib/node_modules/<package>` on POSIX and `{prefix}/node_modules/<package>` on Windows ([npm-folders], npm 7–11). A global install places the package tree in that location. The global prefix is configurable through `prefix` ([npm-config], npm 7–11); its value on any machine is `UNKNOWN` here. The exact extraction order and whether npm removes a pre-existing tree first are not stated on the cited install and folders pages; for an already-installed package the replacement cases are sections 3.2 and 3.3.

**Bin link.** On install, npm symlinks each declared `bin` entry into `{prefix}/bin` for a global install on POSIX, or the Windows equivalent under the global prefix ([npm-package-json], npm 7–11). The folders page gives `{prefix}/bin` on POSIX and `{prefix}` on Windows for global executables ([npm-folders], npm 7–11). For this package's main manifest the declared link is `llmtool` → `bin/llmtool.js`. The link count, permissions, and platform shim details on a particular machine are `UNKNOWN`.

**Lifecycle scripts.** For an install, npm documents `preinstall` (before the package is installed), `install` (after), and `postinstall` (after), when declared in `package.json` ([npm-scripts], npm 7–11). `prepare` is documented around packing and publishing and around installs from git or a local install with no arguments, not as this global registry-install hook ([npm-scripts], npm 7–11). This package declares none of them, so no package lifecycle script runs. Because the main manifest also has no dependencies, no dependency package exists that could supply one.

**Outside the package tree.** npm installs the package tree and bin link under the global prefix and uses its cache ([npm-folders], npm 7–11; [npm-config], npm 7–11; [npm-cache], npm 7–11). With no package scripts, the package itself executes no code during install. Outside-tree effects on llmtool's per-user data are covered in section 6.

### 3.2 Update to another version

**Installed tree.** npm's update command updates listed packages to the latest version selected by `tag` while respecting semver, also installs missing packages, and with `-g` updates globally installed packages ([npm-update], npm 7–11). A specific version can instead be installed with `npm install -g <package>@<version>` ([npm-install], npm 7–11). After a successful update the selected version occupies the global package location ([npm-update], npm 7–11; [npm-install], npm 7–11), but the pages do not state whether npm removes the old tree before writing the new one, swaps atomically, or retains a previous copy. Those mechanics are `UNKNOWN` ([npm-update], npm 7–11; [npm-install], npm 7–11).

**Bin link.** The target version's `bin` field governs what npm links on install ([npm-package-json], npm 7–11). Only main's manifest was read, so another version's `bin` declaration is `UNKNOWN`. If it has the same declaration as main, the documented install rule gives a global `llmtool` link to `bin/llmtool.js` under the updated package tree ([npm-package-json], npm 7–11). Whether an existing link is removed and recreated, and when that happens relative to the tree replacement, is not stated; that timing and any stale-link outcome are `UNKNOWN`.

**Lifecycle scripts.** The scripts page defines no `preupdate`, `update`, or `postupdate` hook ([npm-scripts], npm 7–11). The update page does not state whether the newly selected version's `preinstall`, `install`, and `postinstall` scripts run when an existing global package is updated; that is `UNKNOWN` ([npm-update], npm 7–11). When the update is performed as `npm install -g <package>@<version>`, the install hooks documented for `npm-install` apply ([npm-install], npm 7–11; [npm-scripts], npm 7–11). This package declares no scripts, so no package-authored script runs in either path; whether a different version declares install scripts is `UNKNOWN`.

**Outside the package tree.** npm uses the global prefix and cache as in section 3.1 ([npm-folders], npm 7–11; [npm-config], npm 7–11; [npm-cache], npm 7–11). For main's manifest there is no package script to touch any other path. Any other version's script effects are `UNKNOWN`.

### 3.3 Install of an older version

**Installed tree.** The install synopsis accepts an explicit `@<version>`, so `npm install -g <package>@<older-version>` requests that older version in the global package location ([npm-install], npm 7–11; [npm-folders], npm 7–11). The pages do not state whether npm uninstalls the newer tree first, replaces files in place, retains other versions, or rolls back on failure; those mechanics are `UNKNOWN`. No rollback command separate from installing a version is documented on these pages ([npm-install], npm 7–11; [npm-update], npm 7–11).

**Bin link.** The older version's `bin` declaration was not read, so it is `UNKNOWN`. If the older version declares the same mapping as main, the documented install rule creates the global `llmtool` link to that older tree's `bin/llmtool.js` ([npm-package-json], npm 7–11). How npm handles a link left by the newer version when the older version renames, removes, or changes its `bin` entry is not stated; that outcome is `UNKNOWN`.

**Lifecycle scripts.** Installing an older version with `npm install` follows the install hook rules: `preinstall`, `install`, and `postinstall` if that version declares them ([npm-install], npm 7–11; [npm-scripts], npm 7–11). Main declares no scripts, so the main manifest has none; the older version's manifest and scripts were not read, so whether it declares any is `UNKNOWN`.

**Outside the package tree.** npm uses the global prefix and cache ([npm-folders], npm 7–11; [npm-config], npm 7–11; [npm-cache], npm 7–11). No package script exists on main; an older version's scripts, if any, are `UNKNOWN` and could execute arbitrary commands as the installing user ([npm-scripts], npm 7–11).

### 3.4 Uninstall

**Installed tree.** `npm uninstall -g <package>` removes a globally installed package, and the uninstall page describes the result as completely removing everything npm installed on the package's behalf ([npm-uninstall], npm 7–11). That covers the package tree under the global package directory ([npm-folders], npm 7–11). Whether empty parent directories remain, whether removal is atomic, and what partial removal looks like if interrupted are not stated and are `UNKNOWN`.

**Bin link.** The global bin link is installed by npm from the package's `bin` field ([npm-package-json], npm 7–11; [npm-folders], npm 7–11). The uninstall page's removal of everything npm installed on the package's behalf therefore covers the link; the page does not give a separate link-removal procedure, so edge cases such as a link changed outside npm are `UNKNOWN`.

**Lifecycle scripts.** In npm 7–11 the scripts page does not provide `preuninstall`, `uninstall`, or `postuninstall` hooks; those uninstall lifecycle hooks are not supported ([npm-scripts], npm 7–11). In npm 6 the scripts page documented `preuninstall`, `uninstall`, and `postuninstall`, which npm would run around uninstall when declared ([npm-scripts-v6], npm 6). Main's package declares no scripts, so no uninstall script runs under either range on main. Whether another installed version declares such scripts is `UNKNOWN`; npm 7–11 would not run them even if it did.

**Outside the package tree.** The uninstall page describes removal of what npm installed on the package's behalf; it documents no scan or deletion of arbitrary user data directories, and it does not document clearing the cache ([npm-uninstall], npm 7–11; [npm-cache], npm 7–11). With no package scripts, main runs no code during uninstall. On npm 7–11 an uninstall script would not run even if present ([npm-scripts], npm 7–11); on npm 6 an undeclared-or-unknown uninstall script could touch outside paths if some version declared one ([npm-scripts-v6], npm 6). Whether uninstall evicts any cache entry is `UNKNOWN`.

## 4. Interrupted install or update

The cited npm install and update pages do not state that a global install or update is atomic, journaled, resumable, or rolled back after `SIGINT`, `SIGTERM`, a network failure, or a crash ([npm-install], npm 7–11; [npm-update], npm 7–11). The following are therefore `UNKNOWN`:

- whether the old package tree remains, is partially removed, or is left mixed with new-version files;
- whether the bin link points to the old tree, the new tree, or a missing target;
- whether rerunning the command resumes the interrupted work or repairs the tree;
- whether an interrupted install or update would run install lifecycle scripts again on retry;
- whether interruption during an update can leave different file states for this package's launcher, Python core, helper scripts, and manifest.

The config page documents fetch retry settings such as `fetch-retries` ([npm-config], npm 7–11), but those are network-fetch retry controls, not a documented promise about on-disk tree atomicity or recovery. Interrupted uninstall is likewise not documented and is `UNKNOWN` ([npm-uninstall], npm 7–11). Since main's manifest has no lifecycle scripts, no package script can be left running for this package's own install or update, but npm itself could still leave a partial tree or link (`UNKNOWN`).

Observation, not a promise by npm: on 2026-12-25 an npm update of llmtool 0.1.0 was ended with a kill signal at eight different moments, each in its own empty home folder, on one Mac on Intel. Four of the eight tries were really interrupted (two early and two during the folder exchange), and npm had already finished in the other four. In the two ended early, the old package was untouched and worked; in the two ended while npm exchanged the folders, the `llmtool` command was missing and the old package lay under a hidden name beside the new folder. In all eight tries the settings files were unchanged, and running the same install command once more gave a complete package each time. Limits of this observation: the old and new versions were the same, one npm version was used, no Task was running, there was no loss of power, an interruption between two different versions stays open, and an interrupted uninstall was not tried. Record: [#2793, comment 8074714734](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8074714734).

## 5. npm cache

The cache location is configurable through `cache`, with documented default `~/.npm` on POSIX and `%LocalAppData%\npm-cache` on Windows ([npm-config], npm 7–11). The cache page exposes adding a tarball file, folder, tarball URL, or `name@version`, and says `npm cache verify` checks the cache index and cached data; it describes the cache as strictly a cache, not persistent or reliable storage, with no guarantee of data longevity, and provides `npm cache clean` to clear it ([npm-cache], npm 7–11). Thus npm's cache can retain downloaded package content and its cache index/metadata after the package is installed, updated, or uninstalled ([npm-cache], npm 7–11; [npm-config], npm 7–11). No document cited here states that uninstall clears it, or which particular entries an uninstall may evict; those are `UNKNOWN` ([npm-uninstall], npm 7–11; [npm-cache], npm 7–11).

## 6. Files outside the package tree and per-user data

The per-user paths in the [lifecycle options note](./a13-6-lifecycle-options.md) and [lifecycle inventory](./a13-6-lifecycle-inventory.md) — configuration and overrides under the user config directory, trust and registry files, task and runtime state under `<HOME>/.local/state/llmtool`, diagnostics, ledgers, review receipts, owner inbox, `gw-agent` sessions, and external CLI stores — are not npm's global package directory, global bin directory, or cache ([npm-folders], npm 7–11; [npm-config], npm 7–11; [npm-cache], npm 7–11). Npm's own user config is at `~/.npmrc` by default through `userconfig` ([npm-config], npm 7–11), a separate file from llmtool's configuration; install, update, and uninstall are not documented as writing it, and no cited page mentions `~/.config/llmtool` or `~/.local/state/llmtool` ([npm-config], npm 7–11; [npm-install], npm 7–11; [npm-update], npm 7–11; [npm-uninstall], npm 7–11).

Lifecycle scripts are package-supplied commands ([npm-scripts], npm 7–11). For a package that declares them, npm documents when they run but does not document confining their file writes to the package tree, so their outside-tree effects are script-defined. This package declares none, so install, update, older-version install, and uninstall run no package code and touch none of those per-user directories on its behalf. The launcher's proposed per-user install record is also outside npm's managed tree ([lifecycle options](./a13-6-lifecycle-options.md), section 2.2); npm does not create, update, or remove it, and with no install or uninstall scripts the package does not either ([npm-install], npm 7–11; [npm-update], npm 7–11; [npm-uninstall], npm 7–11). Actual npm prefix, cache, and log locations can be reconfigured and were not observed, so machine-specific paths are `UNKNOWN` ([npm-config], npm 7–11).

## 7. What this means for the preservation options

- **P1 — keep per-user data by default.** Keeping llmtool's per-user data across npm uninstall needs no new package code for the current manifest. npm uninstall removes the package tree and bin link it installed ([npm-uninstall], npm 7–11; [npm-folders], npm 7–11; [npm-package-json], npm 7–11), leaves the llmtool per-user paths outside that scope, and on npm 7–11 runs no uninstall lifecycle scripts ([npm-scripts], npm 7–11). Main declares no scripts in any case. The proposed install record also remains because npm does not manage it. An explicit purge or export command must run before uninstall (while the CLI is still installed) or from outside the package; a post-uninstall lifecycle hook is not available on npm 7–11 ([npm-scripts], npm 7–11).
- **P2 — snapshot and restore.** Snapshots are not needed merely to stop npm uninstall from deleting per-user data. They remain relevant to migration, rollback, and interrupted-upgrade recovery; this note does not settle those. npm's cache is not a substitute for a retained snapshot: the cache page calls it strictly a cache with no longevity guarantee ([npm-cache], npm 7–11).
- **P3 — portable export.** The same applies: export is not needed for npm uninstall preservation, but remains a separate policy for future installs and version changes. Nothing in the cited npm pages supplies such an export.

If the package later adds an install or uninstall script, these conclusions change for that version: install scripts can run on install, and npm 6 could run uninstall scripts, though npm 7–11 would not ([npm-scripts], npm 7–11; [npm-scripts-v6], npm 6). The proposed install record cannot be written by an install hook unless some version actually declares one; main does not.

## 8. Questions of section 6 settled by this note

- **Question 6 (npm update, rollback, uninstall, or interrupted upgrade rerunning the install hook and changing the package tree):** settled for the package itself. `tools/llmtool/npm/package.json` on main has no `scripts`, so this package has no install hook that can run on install, update, older-version install, uninstall, or an interrupted operation. For npm generally, the cited pages document install hooks on install, no uninstall hooks on npm 7–11 (the npm 6 hooks differ), and tree/bin effects of global install and uninstall. Whether `npm update` runs install hooks for a new version and what tree/bin state an interrupted install or update leaves remain `UNKNOWN` ([npm-update], npm 7–11; [npm-install], npm 7–11; [npm-scripts], npm 7–11; [npm-scripts-v6], npm 6).
- **Question 5 (preserve per-user data by default; purge command; keep or remove the install record):** this note settles only the factual input. npm uninstall does not need package code to preserve the per-user paths, and the proposed install record stays outside npm's removal scope ([npm-uninstall], npm 7–11; [npm-scripts], npm 7–11). The policy choice of whether to preserve, whether to add a purge command, and whether to keep or remove the record in llmtool's own design is still a ruling.
- **Other questions:** this note does not settle questions 1–4 or 7–12 of the lifecycle options note. In particular, question 8 (recovery authority after interruption) remains `UNKNOWN`, and question 11 (which preservation option is the default) remains a ruling.

[npm-install]: https://docs.npmjs.com/cli/v10/commands/npm-install
[npm-update]: https://docs.npmjs.com/cli/v10/commands/npm-update
[npm-uninstall]: https://docs.npmjs.com/cli/v10/commands/npm-uninstall
[npm-scripts]: https://docs.npmjs.com/cli/v10/using-npm/scripts
[npm-scripts-v6]: https://docs.npmjs.com/cli/v6/using-npm/scripts
[npm-folders]: https://docs.npmjs.com/cli/v10/configuring-npm/folders
[npm-package-json]: https://docs.npmjs.com/cli/v10/configuring-npm/package-json
[npm-config]: https://docs.npmjs.com/cli/v10/using-npm/config
[npm-cache]: https://docs.npmjs.com/cli/v10/commands/npm-cache
