# A13 npm Release Build Procedure (DRAFT)

Status: **DRAFT**. Docs only. Nothing in this note authorizes a build or public npm publication, and publication requires explicit Owner release GO. Nothing in this note claims a released package. No commands, builds, packs, installs, or publications were run, and no scripts or code were added.

Tracking issue: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793); launcher ruling relayed at [#2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7284446768).

Source inspection basis: [A13.4 packaging resources design](../design/a13-4-packaging-resources-design.md), [A13 npm launcher design](../design/a13-npm-launcher-design.md), [llmtool ROADMAP](../../tools/llmtool/ROADMAP.md), and [pyproject.toml](../../tools/llmtool/pyproject.toml), together with the relayed launcher ruling linked above. Facts in this note come only from those read files and the relayed launcher ruling; unspecified details are marked `UNKNOWN`, and modules not yet merged are marked **in flight**. Code references name file and function only, without line anchors.

## Non-authorization and release gates

- Nothing in this draft authorizes running a release build, packing a release artifact, or publishing to npm.
- Public npm publication requires explicit Owner release GO and a separate package-name availability check (alongside dist-tag, provenance, and release-security requirements in A13.4 and A13.6).
- Strict production checks remain required: nothing here disables, bypasses, or weakens source freshness, worker dispatch policy, developer route configuration, D6, or Review refusals.

## What is on main, 2026-12-22

The steps below were written while the work was in flight; as of 2026-12-22 the steps are on main, and this lists what is there.

1. Step 1: `build_tree.py` in `tools/llmtool/npm` builds the Python tree from an exact commit into an empty folder outside the repository; its function is `build_tree`.
2. Step 2: `vendor_yaml.py` in the same folder copies PyYAML from an archive that the operator supplies, after a check of the given digest, into the vendor folder inside the python folder of the tree.
3. The files `package.json`, `python_bootstrap.py` and the folder `bin` are copied by hand before the manifest is written, so step 4 of this guide comes before step 3; this settles the open question about the order.
4. Step 3: `pack_manifest.py` writes `artifact-manifest.json` and `python/install-metadata.json` and prints the digest. The manifest leaves out itself and the install metadata; this settles the open question about the manifest covering itself.
5. Step 5: `npm pack` makes the archive from the finished folder.
6. Step 6: the page `a13-4-clean-machine-check.md` in the same folder has the exact commands for these steps and for a local install, and the page `a13-4-setup-status.md` in `docs/design` says what was run on a clean machine.
7. Step 7: nothing is published; `package.json` still has a placeholder name and version and is marked private, and the publication waits for the Owner's release decision.

Where it differs from the steps below, the section applies.

## Ordered release build steps

### 1. Build the packed Python tree with the tree builder into an output directory outside the repository

- **Status:** **in flight** (tree builder module and function: `UNKNOWN`, not yet merged).
- **Inputs:**
  - Repository Python core (`llmtool*` packages per `pyproject.toml`, plus developer-route modules imported by the core).
  - Package data: `skills/*/SKILL.md` (declared in `pyproject.toml`), helper scripts `scripts/d6_worktree_lifecycle.py` and `scripts/claude_bg_dispatch.py`, and data files (`worker-dispatch.json`, `developer-routes.json`, whose final default/template status remains open in A13.4).
  - An operator-selected output directory outside the repository (`UNKNOWN` exact path or CLI option).
  - Exclusions from `a13-npm-launcher-design.md`: tests, local task workspaces, Git metadata, caches, per-user state, Owner-specific configuration, Python runtime, and installer.
- **Outputs:** Packed Python tree in the external output directory (`UNKNOWN` exact directory layout).
- **Stopping refusal codes:** `UNKNOWN` (not defined in the read files).
- **Evidence to keep:** Source commit SHA, external output directory path, and packed file inventory (`UNKNOWN` exact record format).

### 2. Vendor PyYAML from an operator-supplied archive and its expected sha256

- **Status:** **in flight** (vendoring module and function: `UNKNOWN`, not yet merged; the [launcher ruling](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7284446768) supersedes the open dependency-provisioning question in `a13-npm-launcher-design.md` by deciding vendored pure-Python PyYAML).
- **Inputs:**
  - Operator-supplied archive for pure-Python `PyYAML`, pinned to an exact version inside `>=6,<7` (per the launcher ruling, refining `PyYAML>=6.0,<7` declared in `pyproject.toml` and imported by `config.py`; exact pinned version and archive filename: `UNKNOWN` in the read files).
  - Expected `sha256` digest for the operator-supplied archive (`UNKNOWN` pinning source).
  - External output directory containing the packed Python tree from Step 1.
- **Outputs:** Verified vendored pure-Python PyYAML files inside the external output directory on a private import path added only by the launcher (exact target subdirectory name: `UNKNOWN`), with no bundled Python runtime and no install-time network download.
- **Stopping refusal codes:** `LLMTOOL_PYTHON_DEPENDENCY_MISSING` for a failed vendored import (per the launcher ruling); build-time missing-archive or checksum-mismatch refusal code names: `UNKNOWN` (not defined in the read files; missing archive or checksum mismatch must fail closed).
- **Evidence to keep:** Operator-supplied archive filename and exact pinned PyYAML version (within `>=6,<7`), expected and verified `sha256` digest, private import path location, and vendored file list (`UNKNOWN` exact record format).

### 3. Build the manifest over every packed file and record the artifact digest and integrity

- **Status:** **in flight** and **blocked on unresolved design points** (manifest builder module and function: `UNKNOWN`, not yet merged; `install_mode.py` · `decide_install_mode()` and `artifact_identity.py` · `check_artifact_identity()` are referenced in `a13-npm-launcher-design.md`). Two unresolved blockers prevent completing this step as a finalized sequence: (1) final-byte staging/finalization before hashing when Step 4 supplies/copies `package.json` (with Owner-supplied `name` and `version`), `bin`, and the Python bootstrap file (`UNKNOWN` in the read files); and (2) manifest self-coverage when the manifest itself is placed in the tarball (`UNKNOWN` in the read files).
- **Inputs:**
  - Packed files intended for the tarball: the packed Python tree from Step 1, the vendored PyYAML from Step 2, and the package files handled in Step 4 (`package.json` with Owner-supplied `name` and `version`, the `bin` directory, and the Python bootstrap file). Final bytes must exist before hashing, and Step 4 must not modify or invalidate any recorded hash; how those Step 4 files are staged/finalized prior to Step 3 hashing while preserving the seven-step order is **unresolved** (`UNKNOWN` in the read files).
  - Manifest self-coverage rule: **unresolved** (`UNKNOWN` in the read files). Because the manifest is placed in the tarball (Step 4), covering "every packed file" without an explicit exclusion, detached verification, or other self-reference rule creates a self-referential checksum problem.
  - Installation metadata contract referenced in `a13-npm-launcher-design.md` (`install_mode.py` · `decide_install_mode()`): `schema_version` (`1`), `mode` (`"installed"`), `package_name`, `package_version`, `artifact_digest` (64 lowercase hexadecimal characters), and optional `install_origin`, with no `checkout_root` or `git_head`.
  - Supersession note: the [launcher ruling](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7284446768) supersedes the earlier tarball-integrity design in `a13-npm-launcher-design.md`. `artifact_digest` is the SHA-256 digest of the canonical manifest, and identity `integrity` (`artifact_identity.py` · `check_artifact_identity()`, alongside `name` and `version`) is the SHA-512 SRI of those canonical manifest bytes, both available when the manifest is built rather than deferred to `npm pack` or install.
- **Outputs:** Intended canonical manifest over the covered packed files (subject to the **unresolved** staging-order and manifest self-coverage rules above; `UNKNOWN` exact manifest filename and schema), `artifact_digest` (SHA-256 of the canonical manifest, 64 lowercase hexadecimal characters), and identity `integrity` (SHA-512 SRI of those canonical manifest bytes).
- **Stopping refusal codes:** `UNKNOWN` for manifest generation (and any refusal for unstaged/mutated inputs or unresolved self-coverage); runtime identity and install-mode checks use `ARTIFACT_RECORD_MISSING`, `ARTIFACT_RECORD_UNREADABLE`, and `ARTIFACT_IDENTITY_MISMATCH` in `artifact_identity.py` · `check_artifact_identity()`, while `install_mode.py` · `decide_install_mode()` refuses missing, unknown, conflicting, version-mismatched, or digest-mismatched metadata (exact refusal code names for `decide_install_mode()`: `UNKNOWN`).
- **Evidence to keep:** Canonical manifest file, per-file checksums over the covered packed files (qualified by the **unresolved** staging-order and manifest self-coverage rules; no unconditional claim of covering the manifest's own final bytes), `artifact_digest` (SHA-256 of the canonical manifest), and identity `integrity` (SHA-512 SRI of the canonical manifest bytes) (`UNKNOWN` exact format).

### 4. Copy `package.json`, the `bin` directory and the Python bootstrap file, with name and version supplied by the Owner release decision

- **Status:** **in flight** (staging/copy module and function: `UNKNOWN`, not yet merged; coordination with Step 3 so copied/finalized bytes precede hashing and are not mutated after Step 3 is **unresolved** / `UNKNOWN` in the read files).
- **Inputs:**
  - `package.json` (`UNKNOWN` exact template path and `files` allowlist entries).
  - Launcher `bin` directory (`UNKNOWN` exact entry-point filename; Node entry point that discovers Python 3.9 or newer and starts the packed Python core).
  - Python bootstrap file (`UNKNOWN` exact filename; `pyproject.toml` defines Python entry point `llmtool.entrypoint:main`).
  - Package `name` and `version` supplied by the Owner release decision (`UNKNOWN` until Owner release decision).
- **Outputs:** Staged npm package directory outside the repository containing `package.json` (with Owner-supplied `name` and `version`), `bin`, Python bootstrap file, packed Python tree, vendored PyYAML, and manifest (with the **unresolved** requirement that Step 4 must not invalidate any hashes recorded in Step 3, and that manifest self-coverage in Step 3 remains **unresolved**).
- **Stopping refusal codes:** `UNKNOWN` (not defined in the read files).
- **Evidence to keep:** Staged `package.json` `name` and `version`, Owner release decision reference, and list of copied `package.json`, `bin`, and bootstrap files.

### 5. Run `npm pack` and inspect the file list against the `files` allowlist

- **Status:** **in flight** (pack/inspection wrapper or automation, if any: `UNKNOWN`, not yet merged).
- **Inputs:**
  - Staged npm package directory from Step 4.
  - `package.json` `files` allowlist (`UNKNOWN` exact entries).
- **Outputs:** Packed `.tgz` tarball, tarball file list, and tarball integrity/digest (`UNKNOWN` exact artifact filename).
- **Stopping refusal codes:** `UNKNOWN` (not defined in the read files).
- **Evidence to keep:** Packed tarball filename, inspection result confirming every packed file matches the `files` allowlist and exclusions (no tests, local task workspaces, Git metadata, caches, per-user state, Owner-specific configuration, Python runtime, or installer), and tarball `integrity` / `sha256`.

### 6. Verify a local install of the packed tarball in a temporary prefix and then run `llmtool doctor`

- **Status:** **in flight** (local install verification and the A13 `llmtool doctor` probes for launcher Python discovery, installed-mode metadata, artifact identity, and packaged resource resolution are not yet merged; `llmtool doctor` / diagnostics is an A13.4 deliverable in `tools/llmtool/ROADMAP.md`, and whether any pre-existing `llmtool doctor` subcommand covers unrelated checks is `UNKNOWN` from the read files).
- **Inputs:**
  - Packed tarball from Step 5.
  - Temporary install prefix (`UNKNOWN` exact path) on a clean supported environment (macOS Intel/ARM or Linux x86_64/ARM64) with user Python `>=3.9` and no source checkout or Owner-specific paths.
- **Outputs:** Local install result in the temporary prefix and `llmtool doctor` diagnostic output (`UNKNOWN` exact output schema). The A13 probes intended to check launcher Python discovery, installed-mode metadata, artifact identity, and A13.4 packaged resource resolution (`worker_dispatch.py` · `_policy_path()`, `developer_routes/__init__.py` · `load_route_config()`, `review_dispatch.py` · `_create_d6()`, `_bind_d6()`, `_dispatch()`, `high_debug.py` · `_create_d6()`, and `source_freshness.py` · `source_freshness()`, `require_fresh_source()`) are **in flight**; current `llmtool doctor` output cannot establish these results.
- **Stopping refusal codes:** `ARTIFACT_RECORD_MISSING`, `ARTIFACT_RECORD_UNREADABLE`, `ARTIFACT_IDENTITY_MISMATCH` (`artifact_identity.py` · `check_artifact_identity()`); `LLMTOOL_PYTHON_DEPENDENCY_MISSING` (failed vendored PyYAML import, per the launcher ruling); `ROUTE_CONFIG_INVALID`, `ROUTE_CONFIG_UNAVAILABLE` (`developer_routes/__init__.py` · `load_route_config()`); `WORKER_POLICY_AMBIGUOUS` (`worker_dispatch.py` · `evaluate()`); `LLMTOOL_SOURCE_STALE`, `LLMTOOL_SOURCE_UNAPPROVED`, `LLMTOOL_SOURCE_DIRTY`, `LLMTOOL_SOURCE_UNKNOWN` (`source_freshness.py` · `require_fresh_source()`); launcher Python-missing and `llmtool doctor` refusal codes: `UNKNOWN`.
- **Evidence to keep:** Temporary prefix install status, `llmtool doctor` output (current `llmtool doctor` output alone cannot establish launcher discovery, installed-mode metadata, artifact identity, or packaged resource resolution until the **in flight** A13 probes are merged), tested OS/architecture and Python version, and confirmation that no source checkout or Owner-specific paths were used.

### 7. Publish only after the Owner release GO and a package name check

- **Status:** **in flight** (blocked on explicit Owner release GO and separate package-name availability verification; publication module/workflow: `UNKNOWN`, not yet merged).
- **Inputs:**
  - Verified tarball and evidence from Steps 1–6.
  - Explicit Owner release GO (`UNKNOWN` until granted).
  - Separate package-name availability check (`UNKNOWN` until verified).
- **Outputs:** Published npm package (not performed; nothing in this note claims a released package).
- **Stopping refusal codes:** `UNKNOWN` (not defined in the read files).
- **Evidence to keep:** Relayed Owner release GO record (`actor=PM`), package-name availability check record, published package name/version/dist-tag, and npm integrity/provenance record (`UNKNOWN` until publication).
