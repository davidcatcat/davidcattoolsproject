# A13 npm Release Build Procedure (DRAFT)

Status: **DRAFT**. Docs only. Nothing in this note authorizes a build or public npm publication, and publication requires explicit Owner release GO. Nothing in this note claims a released package. No commands, builds, packs, installs, or publications were run, and no scripts or code were added.

Tracking issue: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793); launcher ruling relayed at [#2793 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7284446768).

Source inspection basis: [A13.4 packaging resources design](../design/a13-4-packaging-resources-design.md), [A13 npm launcher design](../design/a13-npm-launcher-design.md), [llmtool ROADMAP](../../tools/llmtool/ROADMAP.md), and [pyproject.toml](../../tools/llmtool/pyproject.toml). Facts in this note come only from those files; unspecified details are marked `UNKNOWN`, and modules not yet merged are marked **in flight**. Code references name file and function only, without line anchors.

## Non-authorization and release gates

- Nothing in this draft authorizes running a release build, packing a release artifact, or publishing to npm.
- Public npm publication requires explicit Owner release GO and a separate package-name availability check (alongside dist-tag, provenance, and release-security requirements in A13.4 and A13.6).
- Strict production checks remain required: nothing here disables, bypasses, or weakens source freshness, worker dispatch policy, developer route configuration, D6, or Review refusals.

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

- **Status:** **in flight** (vendoring module and function: `UNKNOWN`, not yet merged; dependency provisioning is an open question in `a13-npm-launcher-design.md`).
- **Inputs:**
  - Operator-supplied archive for `PyYAML` (`PyYAML>=6.0,<7` declared in `pyproject.toml`, imported by `config.py`; `UNKNOWN` exact archive format or filename).
  - Expected `sha256` digest for the operator-supplied archive (`UNKNOWN` pinning source).
  - External output directory containing the packed Python tree from Step 1.
- **Outputs:** Verified vendored PyYAML files inside the external output directory (`UNKNOWN` exact target subdirectory), with no bundled Python runtime and no install-time network download.
- **Stopping refusal codes:** `UNKNOWN` (not defined in the read files; missing required dependency or checksum mismatch must fail closed).
- **Evidence to keep:** Operator-supplied archive filename/version, expected and verified `sha256` digest, and vendored file list (`UNKNOWN` exact record format).

### 3. Build the manifest over every packed file and record the artifact digest and integrity

- **Status:** **in flight** (manifest builder module and function: `UNKNOWN`, not yet merged; `install_mode.py` · `decide_install_mode()` and `artifact_identity.py` · `check_artifact_identity()` are referenced in `a13-npm-launcher-design.md`).
- **Inputs:**
  - Every packed file in the external output directory from Steps 1–2.
  - Installation metadata contract referenced in `a13-npm-launcher-design.md` (`install_mode.py` · `decide_install_mode()`): `schema_version` (`1`), `mode` (`"installed"`), `package_name`, `package_version`, `artifact_digest` (64 lowercase hexadecimal characters), and optional `install_origin`, with no `checkout_root` or `git_head`.
  - Note on `integrity`: `a13-npm-launcher-design.md` defines `integrity` (`artifact_identity.py` · `check_artifact_identity()`, alongside `name` and `version`) as the npm integrity value for the installed tarball, not a digest of the staged Python tree, and leaves the independent runtime source for observed `integrity` as an open design question. Because the `.tgz` tarball has not been created yet at Step 3, npm tarball `integrity` is not an input or output here and remains pending until Step 5 (`npm pack`) and Step 6 / installation.
- **Outputs:** Manifest over every packed file and recorded manifest / `artifact_digest` (`UNKNOWN` exact manifest filename and schema). Tarball `integrity` is pending until packing (Step 5) and installation (Step 6) provide it.
- **Stopping refusal codes:** `UNKNOWN` for manifest generation; runtime identity and install-mode checks use `ARTIFACT_RECORD_MISSING`, `ARTIFACT_RECORD_UNREADABLE`, and `ARTIFACT_IDENTITY_MISMATCH` in `artifact_identity.py` · `check_artifact_identity()`, while `install_mode.py` · `decide_install_mode()` refuses missing, unknown, conflicting, version-mismatched, or digest-mismatched metadata (exact refusal code names for `decide_install_mode()`: `UNKNOWN`).
- **Evidence to keep:** Manifest file, per-file checksums, and recorded manifest / `artifact_digest` (`UNKNOWN` exact format); tarball `integrity` remains pending until Step 5 and Step 6.

### 4. Copy `package.json`, the `bin` directory and the Python bootstrap file, with name and version supplied by the Owner release decision

- **Status:** **in flight** (staging/copy module and function: `UNKNOWN`, not yet merged).
- **Inputs:**
  - `package.json` (`UNKNOWN` exact template path and `files` allowlist entries).
  - Launcher `bin` directory (`UNKNOWN` exact entry-point filename; Node entry point that discovers Python 3.9 or newer and starts the packed Python core).
  - Python bootstrap file (`UNKNOWN` exact filename; `pyproject.toml` defines Python entry point `llmtool.entrypoint:main`).
  - Package `name` and `version` supplied by the Owner release decision (`UNKNOWN` until Owner release decision).
- **Outputs:** Staged npm package directory outside the repository containing `package.json` (with Owner-supplied `name` and `version`), `bin`, Python bootstrap file, packed Python tree, vendored PyYAML, and manifest.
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
- **Stopping refusal codes:** `ARTIFACT_RECORD_MISSING`, `ARTIFACT_RECORD_UNREADABLE`, `ARTIFACT_IDENTITY_MISMATCH` (`artifact_identity.py` · `check_artifact_identity()`); `ROUTE_CONFIG_INVALID`, `ROUTE_CONFIG_UNAVAILABLE` (`developer_routes/__init__.py` · `load_route_config()`); `WORKER_POLICY_AMBIGUOUS` (`worker_dispatch.py` · `evaluate()`); `LLMTOOL_SOURCE_STALE`, `LLMTOOL_SOURCE_UNAPPROVED`, `LLMTOOL_SOURCE_DIRTY`, `LLMTOOL_SOURCE_UNKNOWN` (`source_freshness.py` · `require_fresh_source()`); launcher Python-missing, dependency-missing, and `llmtool doctor` refusal codes: `UNKNOWN`.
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
