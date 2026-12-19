# A13.4 Installed-Mode Freshness Gate

Status: proposed design note. Docs only. No code was modified, and no tests or documentation checks were run.
Sources: only the files listed in section 1. Anything not established by those files is marked `UNKNOWN`. Code references name file and function only, without line anchors.

## 1. Source basis

Read for this note:

- `docs/design/a13-6-lifecycle-options.md`
- `docs/design/a13-npm-launcher-design.md`
- `tools/llmtool/llmtool/artifact_freshness.py` (`decide_artifact_freshness()`)
- `tools/llmtool/llmtool/artifact_identity.py` (`check_artifact_identity()`, `_readable()`)
- `tools/llmtool/llmtool/install_mode.py` (`decide_install_mode()`, `_validate_source_metadata()`, `_validate_installed_metadata()`)
- `tools/llmtool/llmtool/source_freshness.py` (`pin_path()`, `read_pin()`, `_fetch_origin_main()`, `code_tree()`, `source_freshness()`, `require_fresh_source()`)
- `tools/llmtool/npm/bin/llmtool.js` (`main()`, `choosePython()`, `qualifies()`, `run()`, `refuse()`)
- `tools/llmtool/npm/build_tree.py` (`build_tree()`, `build_tree_from_commit()`, `_dest_relative_path()`)
- `tools/llmtool/npm/pack_manifest.py` (`write_manifest()`, `_collect_relative_paths()`, `MANIFEST_NAME`)

## 2. Current behaviour of the fresh-source gate on `main`

### 2.1 In a source checkout

In `tools/llmtool/llmtool/source_freshness.py`, `require_fresh_source()` calls `source_freshness()` and passes only when `source_freshness()` returns `'OK'`:

1. `source_freshness()` resolves `llmtool.__file__` and computes `repo_root = package_file.parents[3]`, assuming the source layout `<repo>/tools/llmtool/llmtool/__init__.py`.
2. It runs `git rev-parse --show-toplevel` in `repo_root` and requires exit code `0` with output matching `repo_root.resolve()`; otherwise it returns `'UNKNOWN'`.
3. It calls `read_pin()`, which reads `<home>/.local/state/llmtool/approved-install.json` (`pin_path()`). Missing pin returns `None`; an invalid, symlinked, wrong-mode, oversize, or malformed pin raises `ValueError` or `OSError`, which `source_freshness()` catches and turns into `'UNKNOWN'`.
4. **When `pin` is present**:
   - `git status --porcelain` non-empty returns `'DIRTY'` (non-zero exit returns `'UNKNOWN'`).
   - `git rev-parse --verify HEAD` equal to `pin['approved_sha']` returns `'OK'`.
   - Otherwise `git merge-base --is-ancestor pin['approved_sha'] HEAD` returns `'UNAPPROVED'` on exit `0`, `'STALE'` on exit `1`, or `'UNKNOWN'` otherwise.
5. **When `pin` is absent (`None`)**:
   - `_fetch_origin_main()` fetches `origin` `main` via `github_identity.ai_github_env()`.
   - `git rev-parse --verify HEAD` and `git rev-parse --verify refs/remotes/origin/main` must both succeed (else `'UNKNOWN'`).
   - Non-empty `git status --porcelain` returns `'DIRTY'`.
   - `HEAD != refs/remotes/origin/main` returns `'STALE'`; equality returns `'OK'`.
6. **Refusal and override in `require_fresh_source()`**:
   - Any status other than `'OK'` maps through `_ERROR_CODES` (`STALE` -> `LLMTOOL_SOURCE_STALE`, `UNAPPROVED` -> `LLMTOOL_SOURCE_UNAPPROVED`, `DIRTY` -> `LLMTOOL_SOURCE_DIRTY`, `UNKNOWN`/other -> `LLMTOOL_SOURCE_UNKNOWN`).
   - If `os.environ.get('LLMTOOL_ALLOW_STALE_SOURCE') == '1'`, `require_fresh_source()` emits a `RuntimeWarning` (`<code>: source freshness check overridden`) and returns `status`.
   - Otherwise it raises `LLMToolError(code)` with `error.completion_code = code`.

Which CLI entry points invoke `require_fresh_source()` is `UNKNOWN` from the read files because `entrypoint.py` and `python_bootstrap.py` were not in `read_paths`.

### 2.2 In the packed npm tree

In `tools/llmtool/npm/build_tree.py`, `build_tree()` copies allowlisted files into `<output_dir>/python/llmtool/...` (mapping `scripts/*.py` to `python/llmtool/scripts/*.py` via `_dest_relative_path()`), excluding `__pycache__`, `tests`, `build`, `dist`, `*.egg-info`, and `.git`. `tools/llmtool/npm/pack_manifest.py` · `write_manifest()` writes `artifact-manifest.json` (`MANIFEST_NAME`) at `<tree>/artifact-manifest.json`. `tools/llmtool/npm/bin/llmtool.js` · `main()` verifies that `python/`, `python_bootstrap.py`, `python/llmtool/__init__.py`, and `python/llmtool/entrypoint.py` exist, selects Python 3.9+ via `choosePython()`, and spawns `python -I python_bootstrap.py ...`.

When `source_freshness.py` · `source_freshness()` runs inside this packed tree:

- `package_file` is `<root>/python/llmtool/__init__.py`, so `package_file.parents[3]` is the parent directory of `<root>`.
- Because the packed tree has no `.git` directory, `git rev-parse --show-toplevel` either fails or resolves to an unrelated enclosing Git repository that does not equal `repo_root`.
- `source_freshness()` therefore returns `'UNKNOWN'`, and `require_fresh_source()` raises `LLMToolError('LLMTOOL_SOURCE_UNKNOWN')` (unless `LLMTOOL_ALLOW_STALE_SOURCE=1` is set).
- `source_freshness.py` currently has no installed-mode branch and does not import `install_mode.py`, `artifact_identity.py`, or `artifact_freshness.py`.

## 3. Existing pieces, their inputs, and where inputs come from

| Component (file and function) | Decision made | Required inputs | Source of inputs (and gaps) |
| --- | --- | --- | --- |
| `tools/llmtool/llmtool/install_mode.py` · `decide_install_mode()` | Pure; selects `InstallMode.SOURCE` vs `InstallMode.INSTALLED` (`InstallDecision`), or raises `LLMToolError` with `LLMTOOL_ARTIFACT_METADATA_MISSING`, `LLMTOOL_ARTIFACT_METADATA_INVALID`, `LLMTOOL_ARTIFACT_METADATA_CONFLICT`, `LLMTOOL_ARTIFACT_VERSION_MISMATCH`, or `LLMTOOL_ARTIFACT_DIGEST_MISMATCH`. | `metadata` mapping (`schema_version: 1`, `mode`, plus mode-specific fields: for `installed`, required `package_name`, `package_version`, `artifact_digest` as 64 lowercase hex chars, optional `install_origin`, no `checkout_root`/`git_head`/unknown keys); `has_git_dir` (`False` alone never selects `INSTALLED`; `True` with `installed` raises conflict); optional `expected_version` and `expected_digest`. | `artifact_digest` is the SHA-256 hex digest of `artifact-manifest.json` bytes returned by `pack_manifest.py` · `write_manifest()`. `package_name` and `package_version` are proposed in `a13-npm-launcher-design.md` to come from installed package metadata (`package.json`). No read file currently writes or passes the `metadata` mapping at build or launch time. |
| `tools/llmtool/llmtool/artifact_identity.py` · `check_artifact_identity()` | Pure; compares recorded identity with observed identity and returns `ARTIFACT_IDENTITY_MATCH`, `ARTIFACT_RECORD_MISSING`, `ARTIFACT_RECORD_UNREADABLE`, or `ARTIFACT_IDENTITY_MISMATCH`. | `record` (`dict` with exact non-empty `str` keys `name`, `version`, `integrity`, or `None`) and `observed` (`dict` with the same three exact non-empty `str` keys). | Per `a13-npm-launcher-design.md`, `name` and `version` come from package metadata and `integrity` is the `sha512` SRI of the canonical `artifact-manifest.json` bytes recomputed from installed files on disk at run time. `pack_manifest.py` · `write_manifest()` computes `(artifact_digest, _integrity)` via `artifact_manifest.manifest_digests()` but discards `_integrity`. Neither the build nor the launcher currently writes `record` or computes `observed`. |
| `tools/llmtool/llmtool/artifact_freshness.py` · `decide_artifact_freshness()` | Pure; returns `SOURCE_FRESHNESS_CHECK_REQUIRED` for `InstallMode.SOURCE`; for `InstallMode.INSTALLED`, maps `ARTIFACT_IDENTITY_MATCH` -> `'FRESH'` and other identity codes to `LLMTOOL_ARTIFACT_*`; passes through `ARTIFACT_ERROR_CODES` strings; fails closed to `LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN`. | `install_mode_result` (`InstallDecision`, `InstallMode`, or `ARTIFACT_ERROR_CODES` string) and `identity_result` (status from `check_artifact_identity()`). | Outputs of `install_mode.py` · `decide_install_mode()` and `artifact_identity.py` · `check_artifact_identity()`. Not yet called by `source_freshness.py`. |
| `tools/llmtool/npm/build_tree.py` · `build_tree()` | Copies allowlisted `llmtool/**/*.py`, `llmtool/skills/*/SKILL.md`, and the two helper scripts into `<output_dir>/python/`. | `source_dir`, `output_dir`, optional exact `commit`. | Reads working tree or exact Git commit. Does not write `package.json`, `python_bootstrap.py`, or install metadata. |
| `tools/llmtool/npm/pack_manifest.py` · `write_manifest()` | Walks built tree (excluding `MANIFEST_NAME`), builds canonical manifest bytes via `artifact_manifest.build_manifest()`, writes `artifact-manifest.json`, returns `artifact_digest` (SHA-256 hex). | `tree` directory path. | Computes `(artifact_digest, _integrity)` via `artifact_manifest.manifest_digests()`, writes `artifact-manifest.json`, and returns only `artifact_digest` (discarding `_integrity`). |
| `tools/llmtool/npm/bin/llmtool.js` · `main()` | Checks existence of `python/`, `python_bootstrap.py`, `python/llmtool/__init__.py`, `python/llmtool/entrypoint.py`; discovers Python 3.9+; spawns `python -I python_bootstrap.py ...`. | Built npm tree on disk, `LLMTOOL_PYTHON` or `PATH`. | Performs no manifest read, no file hashing, no `decide_install_mode()` or `check_artifact_identity()` check, and passes no install metadata or verified marker to Python. |

### What is still missing and what is `UNKNOWN`

Missing in the read code:

- **Gate wiring in `source_freshness.py`**: `source_freshness()` and `require_fresh_source()` have no installed-mode path and never call `decide_install_mode()`, `check_artifact_identity()`, or `decide_artifact_freshness()`.
- **Installation metadata emission and loading**: Nothing in `build_tree.py`, `pack_manifest.py`, or `llmtool.js` writes or reads the `metadata` mapping required by `decide_install_mode()`.
- **Runtime manifest verification and identity construction**: Nothing in the read files reads `artifact-manifest.json` at run time, hashes the unpacked files on disk, recomputes the `sha512` SRI `integrity`, or builds the `record` and `observed` dicts for `check_artifact_identity()`. `pack_manifest.py` · `write_manifest()` discards `_integrity`.

Marked `UNKNOWN` from the read files:

- The contents and functions of `llmtool/artifact_manifest.py` (imported by `pack_manifest.py`, not in `read_paths`), including whether a runtime disk-verification helper already exists there.
- The contents of `python_bootstrap.py` and `llmtool/entrypoint.py` (referenced by `llmtool.js`, not in `read_paths`), including which commands call `require_fresh_source()`.
- The contents of `package.json` and any npm release/pack script outside `build_tree.py` and `pack_manifest.py` (not in `read_paths`).
- The exact filename and storage location of the optional per-user install record (open in `docs/design/a13-npm-launcher-design.md` and `docs/design/a13-6-lifecycle-options.md`).
- Whether installed mode should also consult `approved-install.json` (`source_freshness.py` · `pin_path()`, `read_pin()`), and in what order (open in `docs/design/a13-npm-launcher-design.md`).
- How a linked-directory install establishes `artifact_digest` (open in `docs/design/a13-npm-launcher-design.md`).

## 4. Options for passing the gate only when the installed tree matches its claimed artifact

Every option below preserves four invariants:

1. A missing `.git` directory alone never selects installed mode.
2. Missing or contradictory installation/identity metadata fails closed.
3. `LLMTOOL_ALLOW_STALE_SOURCE=1` keeps its emergency override meaning.
4. Source-checkout behaviour in `source_freshness.py` does not change.

### Option 1: Python gate calls `decide_install_mode()`, `check_artifact_identity()`, and `decide_artifact_freshness()`

`source_freshness.py` · `require_fresh_source()` (via a helper) checks for explicit installation metadata before running `source_freshness()`. If no installed metadata is present (or metadata declares `mode == 'source'`), it runs the existing `source_freshness()` Git check unchanged. If installed metadata is present, it calls `install_mode.py` · `decide_install_mode(metadata, has_git_dir=...)` (failing closed on `LLMTOOL_ARTIFACT_METADATA_*` or if a `.git` directory exists). When `InstallMode.INSTALLED` is selected, Python verifies `artifact-manifest.json` against the unpacked files on disk, builds `record` and `observed`, calls `artifact_identity.py` · `check_artifact_identity()`, and passes both to `artifact_freshness.py` · `decide_artifact_freshness()`. Only `'FRESH'` passes; any `LLMTOOL_ARTIFACT_*` status raises `LLMToolError` with that `completion_code` (or warns and overrides when `LLMTOOL_ALLOW_STALE_SOURCE=1`).

- **Cost**: Medium. Requires a small metadata emitter/loader and runtime manifest verification in Python, plus hashing packed files on disk when the gate runs. No Node crypto or manifest logic is needed in `llmtool.js`.
- **Security effect**: Strongest end-to-end binding in the core. Invoking Python directly (bypassing `llmtool.js`) still runs the full metadata, manifest, and identity checks. (As noted in `source_freshness.py`, a same-user process can still set `LLMTOOL_ALLOW_STALE_SOURCE=1` or modify local files, so this remains an integrity/accident guard rather than a cross-user boundary.)

### Option 2: Launcher (`llmtool.js`) verifies artifact identity and passes a verified marker to Python

`llmtool.js` · `main()` reads `package.json` and `artifact-manifest.json`, hashes every packed file on disk, recomputes the manifest digest/`sha512` SRI, and refuses before spawning Python if any file or digest mismatches. On success, it passes a verified marker (such as an environment variable or flag to `python_bootstrap.py`) so `source_freshness.py` · `require_fresh_source()` accepts installed mode without re-verifying.

- **Cost**: Medium-high. Duplicates manifest parsing and SHA-256/SHA-512 verification in Node (`llmtool.js`) even though `artifact_manifest.py` already exists in Python, and requires defining a launcher-to-Python handoff contract.
- **Security effect**: Weaker than Option 1 if Python trusts the marker without re-verifying: any caller invoking `python -I python_bootstrap.py` or `llmtool` directly with the marker set could bypass identity verification. Furthermore, if `llmtool.js` refuses before Python starts, `LLMTOOL_ALLOW_STALE_SOURCE=1` would need explicit handling in `llmtool.js` or would no longer override an installed-tree failure.

### Option 3: Gate stays as is; installed use relies on `approved-install.json` or `LLMTOOL_ALLOW_STALE_SOURCE=1`

`source_freshness.py` is left unchanged. Because the packed tree has no `.git` directory, `source_freshness()` returns `'UNKNOWN'` and `require_fresh_source()` raises `LLMTOOL_SOURCE_UNKNOWN`. Note that in `source_freshness.py` · `source_freshness()` on `main`, `git rev-parse --show-toplevel` runs *before* `read_pin()`, and `read_pin()` is followed by `git status --porcelain` and `git rev-parse --verify HEAD`. Thus `approved-install.json` alone cannot pass `source_freshness()` in a `.git`-less npm tree without modifying `source_freshness.py`; only `LLMTOOL_ALLOW_STALE_SOURCE=1` would allow execution unless `source_freshness.py` is changed to support a non-Git pin.

- **Cost**: Lowest code cost (zero changes if using `LLMTOOL_ALLOW_STALE_SOURCE=1`, or a small pin-reader branch if extending `read_pin()`), but high operational cost because every installed invocation fails with `LLMTOOL_SOURCE_UNKNOWN` or requires an explicit override/pin.
- **Security effect**: Weakest. Relying on `LLMTOOL_ALLOW_STALE_SOURCE=1` normalizes the emergency override and disables freshness/integrity checks across all runs, while `install_mode.py`, `artifact_identity.py`, and `artifact_freshness.py` remain unused. Extending `approved-install.json` without manifest verification would still not verify unpacked disk files against `artifact-manifest.json`.

## 5. Recommendation and smallest first code piece

**Recommendation**: **Option 1**. The pure decision modules (`install_mode.py` · `decide_install_mode()`, `artifact_identity.py` · `check_artifact_identity()`, `artifact_freshness.py` · `decide_artifact_freshness()`) and canonical manifest builder (`pack_manifest.py` · `write_manifest()`) already live in Python. Keeping verification in Python avoids duplicating manifest/hashing code in `llmtool.js`, avoids a spoofable launcher-to-Python marker, and ensures `require_fresh_source()` fails closed even when Python is invoked directly.

**Smallest first code piece**:

Add an installed-mode branch in `tools/llmtool/llmtool/source_freshness.py` · `require_fresh_source()` (with a small metadata/manifest helper in `source_freshness.py`):

1. Read explicit installation metadata if present (never inferring installed mode from a missing `.git` directory). If absent or `mode == 'source'`, run `source_freshness()` unchanged.
2. If present, call `install_mode.py` · `decide_install_mode()` with `has_git_dir` probed from the package root.
3. On `InstallMode.INSTALLED`, verify `artifact-manifest.json` against the unpacked tree, call `artifact_identity.py` · `check_artifact_identity()`, and pass both results to `artifact_freshness.py` · `decide_artifact_freshness()`.
4. Return on `'FRESH'`; otherwise map any `LLMTOOL_ARTIFACT_*` status to `LLMToolError` with `completion_code` set (or warn and return when `LLMTOOL_ALLOW_STALE_SOURCE=1`).

(Follow-on build/pack wiring in `pack_manifest.py` · `write_manifest()` can then record the installation metadata alongside `artifact-manifest.json` using the `artifact_digest` and `integrity` it already computes.)
