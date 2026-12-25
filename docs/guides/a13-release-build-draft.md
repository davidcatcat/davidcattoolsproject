# A13 npm Release Build Procedure (DRAFT)

Status: **DRAFT**. Docs only. Nothing in this note authorizes a build or public npm publication, and publication requires explicit Owner release GO. Nothing in this note claims a released package. No commands, builds, packs, installs, release preflight checks, or publications were run, and no scripts or code were added.

Tracking issue: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793); launcher ruling relayed at [#2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7284446768).

Source inspection basis: [A13.4 packaging resources design](../design/a13-4-packaging-resources-design.md), [A13 npm launcher design](../design/a13-npm-launcher-design.md), [A13.6 gap note](../design/a13-6-gap-on-main-2793.md), [clean-machine check](./a13-4-clean-machine-check.md), [llmtool ROADMAP](../../tools/llmtool/ROADMAP.md), and the npm helpers `tools/llmtool/npm/build_tree.py`, `tools/llmtool/npm/vendor_yaml.py`, `tools/llmtool/npm/pack_manifest.py`, `tools/llmtool/npm/release_preflight.py`, `tools/llmtool/npm/package.json`, `tools/llmtool/npm/LICENSE` and `tools/llmtool/npm/README.md`, together with the relayed launcher ruling linked above. Facts in this note come only from those read files and the relayed launcher ruling; anything not settled there is marked `UNKNOWN`. Code references name file and function only, without line anchors.

## Non-authorization and release gates

- Nothing in this draft authorizes running a release build, packing a release artifact, or publishing to npm.
- Public npm publication requires explicit Owner release GO and a separate package-name availability check (alongside dist-tag, provenance, and release-security requirements in A13.4 and A13.6).
- Strict production checks remain required: nothing here disables, bypasses, or weakens source freshness, worker dispatch policy, developer route configuration, D6, or Review refusals.

## Ordered release build steps

The helpers named in these steps are on main. The exact commands for the file steps and the local install are held in the [clean-machine check guide](./a13-4-clean-machine-check.md) and are linked, not repeated. No step below has been run, so no step has evidence yet.

### 0. Export the public source of one commit

- **Helper and call:** `tools/llmtool/npm/export_source.py` (`export_source`, `main`), run from a checkout of that same commit, because the file selection is that of the `build_tree.py` beside it:
  ```sh
  python3 tools/llmtool/npm/export_source.py tools/llmtool <commit> <source>
  ```
  `<commit>` is the exact full commit id and `<source>` an empty or absent folder outside the repository. The helper refuses and writes nothing when the `export_source.py`, `build_tree.py` or `artifact_manifest.py` it runs with differs from the one in that commit or is missing there.
- **Prints:** the written paths in order and, as the last line, one SHA-256 digest over all paths, sizes and file digests, so that a person can approve exactly this source. A refusal exits 1 with an `error:` line.
- **No permission:** running it publishes nothing and is no permission to publish. The licence text and the README of the npm folder are in the export twice with the same bytes: at their place in `tools/llmtool/npm` and as `LICENSE` and `README.md` at the top. The helper refuses and writes nothing when one of them is missing in the commit or is no regular file. The `README.md` at the top of this repository is not exported.

### 1. Build the packed Python tree with the tree builder

- **Helper:** `tools/llmtool/npm/build_tree.py` (`build_tree`, `build_tree_from_commit`, `main`); the command is item 1 of [clean-machine Step 1a](./a13-4-clean-machine-check.md#1a-pack-the-npm-artifact).
- **Inputs:** the `tools/llmtool` source directory, an exact full commit id, and an empty or absent output directory `<tree>` outside the repository.
- **Outputs:** `<tree>/python` holding the allowlisted files: `llmtool/**/*.py`, `llmtool/skills/*/SKILL.md`, `scripts/claude_bg_dispatch.py`, `scripts/d6_worktree_lifecycle.py`, TreeGuard from the same commit under `python/treeguard/treeguard/**/*.py`, `policy.json`, and `pyproject.toml`; it prints the written relative paths. Tests, build and dist folders, `__pycache__`, `.egg-info`, links, and files outside the allowlist are excluded or refused.
- **Stopping answers:** exits 1 with an `error:` line; commit read errors carry the fixed code `BUILD_TREE_COMMIT_REFUSED` (`CommitBuildError.code`). A non-empty output folder, an output folder inside the repository, a symlink, or a missing required source file is also refused.
- **Evidence:** exact commit id, `<tree>` path, and the printed list of written relative paths. Nothing in this step has been run.

### 2. Vendor PyYAML from an operator-supplied archive and its expected sha256

- **Helper:** `tools/llmtool/npm/vendor_yaml.py` (`vendor_yaml`, `_select`, `main`); the command is item 3 of [clean-machine Step 1a](./a13-4-clean-machine-check.md#1a-pack-the-npm-artifact).
- **Inputs:** a PyYAML 6 source archive (`.tar.gz` or `.whl`) whose metadata names PyYAML and a version in the 6.x range, its expected sha256 digest, and `<tree>/python/_vendor` as the empty or absent vendor directory.
- **Outputs:** the pure-Python `yaml/*.py` files and `yaml/LICENSE` written under `<tree>/python/_vendor`; it prints the written paths relative to the vendor directory. It uses no network, runs no pip, and does not import or execute the archive; every check finishes before the first write.
- **Stopping answers:** fixed refusal codes printed to stderr with exit 1: `UNSAFE_MEMBER_PATH`, `DUPLICATE_MEMBER`, `LINK_MEMBER`, `SPECIAL_MEMBER`, `ARCHIVE_TYPE_UNSUPPORTED`, `EXPECTED_SHA256_INVALID`, `VENDOR_DIR_NAME_INVALID`, `VENDOR_DIR_INVALID`, `VENDOR_DIR_NOT_EMPTY`, `ARCHIVE_UNREADABLE`, `ARCHIVE_SHA256_MISMATCH`, `ARCHIVE_INVALID`, `METADATA_MISSING`, `METADATA_INVALID`, `PROJECT_NAME_MISMATCH`, `VERSION_OUT_OF_RANGE`, `ARCHIVE_LAYOUT_INVALID`, `NO_PURE_PYTHON_PACKAGE`, `LICENSE_MISSING`, `VENDOR_WRITE_FAILED`.
- **Evidence:** archive filename, expected and verified sha256 digest, vendor directory path, and the printed list of written relative paths. Nothing in this step has been run.

### 3. Copy `package.json`, `python_bootstrap.py` and `bin` into the tree root by hand

- **Helper:** none; these files are copied by hand from `tools/llmtool/npm` (`package.json`, `LICENSE`, `README.md`, `python_bootstrap.py`, and the `bin` directory) with the command in item 2 of [clean-machine Step 1a](./a13-4-clean-machine-check.md#1a-pack-the-npm-artifact). This guide puts PyYAML before the hand copy; both only add files, and the manifest in step 4 must run after both.
- **Inputs:** `tools/llmtool/npm/package.json`, `tools/llmtool/npm/LICENSE`, `tools/llmtool/npm/README.md`, `tools/llmtool/npm/python_bootstrap.py`, `tools/llmtool/npm/bin`, and `<tree>` from step 1.
- **Outputs:** `<tree>/package.json`, `<tree>/LICENSE`, `<tree>/README.md`, `<tree>/python_bootstrap.py`, and `<tree>/bin/`, with the launcher entry `bin/llmtool.js`; the copy prints nothing when it succeeds. The copied `package.json` has the name `@davidcatcat/llmtool`, the version `0.1.0`, the licence `MIT`, a `repository` entry with the address `git+https://github.com/davidcatcat/llmtool.git`, and a `publishConfig` entry with public access, because a scoped package is private otherwise. It still has `"private": true`, which is taken out only after the Owner's release GO.
- **Stopping answers:** a failed copy exits nonzero; there is no helper refusal code. The next step refuses a missing or unreadable `package.json` with `ARTIFACT_MANIFEST_UNREADABLE`.
- **Evidence:** the list of copied files, their source paths, and the tree path. Nothing in this step has been run.

### 4. Write the manifest and install metadata over the finished tree

- **Helper:** `tools/llmtool/npm/pack_manifest.py` (`write_manifest`, `_collect_relative_paths`, `_build_metadata_bytes`, `main`), using `tools/llmtool/llmtool/artifact_manifest.py` (`build_manifest`, `manifest_digests`) and `tools/llmtool/llmtool/install_mode.py` (`decide_install_mode`); the command is item 4 of [clean-machine Step 1a](./a13-4-clean-machine-check.md#1a-pack-the-npm-artifact).
- **Inputs:** the finished `<tree>` from steps 1–3.
- **Outputs:** `<tree>/artifact-manifest.json` listing every file under the tree except the manifest itself and `python/install-metadata.json`, with each file's path, sha256, and size; `<tree>/python/install-metadata.json` with `schema_version` 1, `mode` `"installed"`, `package_name`, `package_version`, and `artifact_digest`; and the printed 64-character hexadecimal `artifact_digest`, the SHA-256 of the manifest bytes as written. The manifest self-coverage question is settled: it leaves out itself and the install metadata, and running it last of the file steps makes every covered file final.
- **Stopping answers:** fixed refusal codes printed to stderr with exit 1 and no file written: `ARTIFACT_MANIFEST_INVALID`, `ARTIFACT_MANIFEST_UNREADABLE`, `ARTIFACT_MANIFEST_NOT_REGULAR`, `ARTIFACT_MANIFEST_PATH_INVALID`, `ARTIFACT_MANIFEST_DUPLICATE_PATH`; a `decide_install_mode` refusal becomes `ARTIFACT_MANIFEST_INVALID`.
- **Evidence:** the printed `artifact_digest`, `<tree>/artifact-manifest.json`, `<tree>/python/install-metadata.json`, and the tree path. Nothing in this step has been run.

### 5. Run the read-only release check before packing

- **Helper and call:** `tools/llmtool/npm/release_preflight.py` (`preflight`, `main`), merged by pull request 4847:
  ```sh
  python3 tools/llmtool/npm/release_preflight.py <tree>
  ```
- **Reads only:** it writes nothing, uses no network, starts no program, and shows no file content, no path outside the folder, and no value from `package.json`. It prints one fixed code per finding and exits 1 on any finding; with no finding it prints `NPM_RELEASE_NO_FINDINGS` and exits 0. A clean answer is not permission to release: the release remains the Owner's decision.
- **Fixed finding codes, grouped by what the person does about them:**
  - Pass a plain, readable finished folder: `NPM_RELEASE_FOLDER_UNREADABLE`.
  - Fix the `package.json` fields: `NPM_RELEASE_PACKAGE_JSON_MISSING`, `NPM_RELEASE_PACKAGE_JSON_UNREADABLE`, `NPM_RELEASE_NAME_PLACEHOLDER`, `NPM_RELEASE_NAME_INVALID`, `NPM_RELEASE_VERSION_PLACEHOLDER`, `NPM_RELEASE_VERSION_INVALID`, `NPM_RELEASE_PRIVATE_TRUE`, `NPM_RELEASE_LICENSE_MISSING`.
  - Add licence texts: `NPM_RELEASE_LICENSE_TEXT_MISSING` for a missing non-empty top-level `LICENSE` or `COPYING` file, and `NPM_RELEASE_PYYAML_LICENSE_MISSING` for a missing `python/_vendor/yaml/LICENSE`.
  - Remove the link or rebuild without links: `NPM_RELEASE_LINK_INSIDE`.
  - Rebuild the tree or rewrite the manifest over the finished files: `NPM_RELEASE_MANIFEST_MISSING`, `NPM_RELEASE_MANIFEST_UNREADABLE`, `NPM_RELEASE_MANIFEST_INVALID`, `NPM_RELEASE_MANIFEST_FILE_MISSING`, `NPM_RELEASE_MANIFEST_FILE_CHANGED`, `NPM_RELEASE_FILE_UNLISTED`.
  - Re-run `pack_manifest.py` after `package.json` is final: `NPM_RELEASE_INSTALL_METADATA_MISSING`, `NPM_RELEASE_INSTALL_METADATA_UNREADABLE`, `NPM_RELEASE_INSTALL_METADATA_NAME_MISMATCH`, `NPM_RELEASE_INSTALL_METADATA_VERSION_MISMATCH`, `NPM_RELEASE_INSTALL_METADATA_DIGEST_MISMATCH`.
  - Clean answer: `NPM_RELEASE_NO_FINDINGS`, exit 0, no permission to release.
- **Present `package.json` finding on purpose:** a folder finished as in steps 1–4 gives only `NPM_RELEASE_PRIVATE_TRUE`, because the `private` entry is taken out only after the Owner's release GO. When it is taken out, run `pack_manifest.py` and this check again before packing.
- **Outputs:** the finding codes and exit status, or `NPM_RELEASE_NO_FINDINGS` on a clean run.
- **Evidence:** command, exit status, and printed codes, with no file content or secret. Nothing in this step has been run; no clean result is claimed.

### 6. Pack the tree with npm

- **Helper:** npm's pack command; no repository helper wraps it. The command is item 5 of [clean-machine Step 1a](./a13-4-clean-machine-check.md#1a-pack-the-npm-artifact).
- **Inputs:** the finished `<tree>` from step 4, after step 5 reports no finding other than `NPM_RELEASE_PRIVATE_TRUE`; `package.json` declares the `files` allowlist `bin`, `python_bootstrap.py`, `python`, and `artifact-manifest.json`; npm packs `package.json`, `LICENSE` and `README.md` without an entry there.
- **Outputs:** the local tarball `davidcatcat-llmtool-0.1.0.tgz` written by npm and the npm output lines including the tarball filename.
- **Stopping answers:** a nonzero pack exit; there is no repository refusal code. Do not pack while step 5 reports any other finding. A tarball packed while `NPM_RELEASE_PRIVATE_TRUE` is left is for the local check in step 7 only and is not the one to publish.
- **Evidence:** exit status, `npm pack` output lines with the tarball filename and local paths redacted, and the recorded tarball digest or integrity. Nothing in this step has been run.

### 7. Install the packed tarball locally and check the launcher

- **Helper:** npm local install plus the launcher `tools/llmtool/npm/bin/llmtool.js` (`main`, `choosePython`, `qualifies`, `run`), which starts `tools/llmtool/npm/python_bootstrap.py` (`_run`) and `llmtool.entrypoint:main`. The commands are in [clean-machine Step 1b](./a13-4-clean-machine-check.md#1b-install-from-the-packed-file-on-the-clean-user-account).
- **Inputs:** the `.tgz` from step 6; a clean user account on a supported platform (macOS Intel or ARM, or Linux x86_64 or ARM64), Node.js and npm, Python 3.9 or newer on `PATH` or in `LLMTOOL_PYTHON`, and a per-user install prefix inside the account's home with no administrator rights and no source checkout.
- **Outputs:** the package installed in that prefix, the prefix `bin` directory on `PATH`, and the launcher help exiting 0 with CLI help.
- **Stopping answers:** a nonzero install exit; launcher refusal codes `LLMTOOL_CORE_MISSING`, `LLMTOOL_PYTHON_NOT_FOUND`, `LLMTOOL_PYTHON_INVALID`, and `LLMTOOL_LAUNCH_FAILED`; or a nonzero help exit.
- **Evidence:** commands with private paths redacted, exit statuses, non-secret output lines, tested OS and architecture, Python version, and confirmation that no source checkout or Owner-specific path was used. Nothing in this step has been run.
- **Installed copy:** before a feature that is for users of an installed llmtool is called done, make the [installed-copy check](./a13-installed-copy-check.md) and record it as that page says.

### 8. Publish only after the Owner release GO and a package-name check

- **Helper:** none on main for publication; no publication command is authorized or run here.
- **Inputs:** the verified tarball and evidence from steps 1–7, explicit Owner release GO, and a separate package-name availability check. The Owner chose the public repository `davidcatcat/llmtool`, the package name `@davidcatcat/llmtool`, the version `0.1.0`, the licence MIT, and the npm account `davidcatcat`; that choice is no release GO. After the GO, `"private": true` is taken out, and steps 4–7 are repeated before publication, with no finding left in step 5; this guide proposes no date.
- **npm README:** the text is [tools/llmtool/npm/README.md](../../tools/llmtool/npm/README.md), copied into the package in step 3.
- **Outputs:** the published npm package only after GO; not performed, and nothing in this note claims a released package.
- **Stopping answers:** no fixed helper code exists on main; missing Owner release GO, a missing package-name availability check, or any release check finding stops publication.
- **Evidence:** relayed Owner release GO record (`actor=PM`), package-name availability check record, published package name, version and dist-tag, and npm integrity and provenance record. None exists yet; publication has never been run.
