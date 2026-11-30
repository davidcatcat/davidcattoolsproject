# A13 npm Launcher Design

Status: proposed design note for the A13 npm distribution launcher. Docs only. Nothing in this note is implemented, and no npm package, install, Python probe, or publication was run.
Source inspection basis: Task source SHA `45bea89ed428b397a007e3e4937b0c14d1b8b2fd`; tracking #2793.
Scope: the launcher that fronts the Python core in the npm distribution, how it finds a user Python 3.9 or newer, how artifact identity is verified from the packed manifest (with an optional per-user install record), the npm pack layout, and how the A13.4 resource resolver finds package data from that layout. Code references name file and function only, without line anchors. This note sets no byte limit.
Related: [A13.4 packaging resources](a13-4-packaging-resources-design.md) and the [llmtool ROADMAP](../../tools/llmtool/ROADMAP.md) A13 row. Those notes and the ROADMAP are linked, not restated here.

## 1. Problem

The npm distribution keeps the Python core. An npm user receives a JavaScript package, and that package needs a launcher that finds a suitable user Python and runs the core from the packed tree. The A13.4 note covers the data and helper-script resources the core reads. This note covers the hop before them: how the npm artifact is laid out, how the launcher starts the core, and how the artifact is identified and verified once it is installed.

Two constraints shape the design:

- v1 ships no installer and no bundled Python runtime. The launcher does not provision Python, does not download an interpreter, and does not write a Python environment. It only discovers and uses a Python the user already has.
- Installed mode is chosen only by installation metadata. A missing `.git` directory, a path shape, or a file-naming guess is not enough, so a source checkout with a broken `.git` still behaves as it does today.

## 2. Launcher responsibilities

Proposed, not implemented: a small Node entry point at the package `bin` path that does only the work needed to start the Python core.

- Resolve the packed Python core location relative to the installed launcher, not relative to the current working directory.
- Discover a user Python 3.9 or newer as described in section 3.
- Start the core with the user’s arguments, preserving exit status and standard streams so the core keeps its existing command-line contract.
- Pass through no secrets and print no interpreter path, environment dump, or raw launch diagnostics beyond a fixed refusal name.
- Refuse with a fixed code when no suitable interpreter exists, when the packed core is missing, when a required Python dependency fails to load (`LLMTOOL_PYTHON_DEPENDENCY_MISSING`), or when the artifact identity does not match the installed files (or an optional per-user install record mismatches). Do not fall back to a stale global install or to a different package copy.
- Leave worker dispatch, route configuration, D6 and Review refusals to the core and its existing modules. The launcher does not duplicate or relax those checks.

The launcher is not an installer. It does not create `~/.local/state/llmtool` contents, materialize policy or route files, or edit the user’s shell configuration.

## 3. Python discovery for 3.9 or newer

Proposed, not implemented: discovery is bounded, local, and fail-closed.

- Candidate interpreters are tried in fixed order: first the `LLMTOOL_PYTHON` environment variable (which must be an absolute path; an invalid value refuses immediately with no fallback past it), then `python3` on `PATH`, then `python` on `PATH`. The Windows `py` launcher (`py -3`) is out of scope for v1.
- A candidate qualifies only if a probe reports a major version of 3 and a minor version of at least 9, with no upper bound. The probe must not import project code, run user configuration, or touch the network.
- The first qualifying candidate is used (unless `LLMTOOL_PYTHON` is set and invalid, which refuses without fallback). The launcher records nothing about the choice beyond what the existing core and logs already record.
- If no candidate qualifies, the launcher refuses with a fixed code that names the missing requirement, Python 3.9 or newer. It does not attempt to install or upgrade Python.
- v1 bundles no Python runtime. There is no embedded interpreter, no vendored Python distribution, and no download of one during install or first run.
- v1 ships no installer. There is no separate setup program, no runtime provisioning step, and no generated Python environment; npm’s own package install is the only install step.

Questions (decided):

- Decided ([Advisor ruling](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7284446768)): what is the exact candidate order, and does an explicit override variable take precedence over every `PATH` entry? Candidate order is `LLMTOOL_PYTHON` (an absolute path; an invalid value refuses with no fallback past it), then `python3`, then `python`.
- Decided ([Advisor ruling](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7284446768)): should the launcher accept any Python 3.9 or newer, or also enforce a tested upper bound? Accept version 3.9 or newer with no upper bound.
- Decided ([Advisor ruling](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7284446768)): is `py -3` in scope for v1 on Windows, or only direct Python 3 executables? The Windows `py` launcher is out of version 1.

## 4. Artifact identity and installation metadata

Proposed, not implemented: the release packs a manifest in the tarball listing every packed file path and `sha256` in canonical JSON. No install hook is needed, and a per-user install record is optional. Installation metadata has two parts with separate jobs: metadata that `install_mode.py` · `decide_install_mode()` validates to select installed mode, and artifact identity that `artifact_identity.py` · `check_artifact_identity()` compares against the running installation. First run does not infer either part from an unverified path shape or from the absence of `.git`.

Installation metadata — every field the install-mode decision requires:

- `schema_version`, the integer `1`, and `mode`, the string `installed`.
- `package_name` and `package_version`, both non-empty strings taken from the installed package metadata.
- `artifact_digest`, exactly 64 lowercase hexadecimal characters: the `sha256` of the canonical manifest bytes packed in the tarball. This is the decision contract’s own digest field, so `decide_install_mode()` can validate the installation.
- `install_origin`, optional, when exposed.
- No `checkout_root` and no `git_head`. Installed mode refuses source fields and unknown fields, and it is refused when the caller reports a Git directory.

Artifact identity — every field the identity check expects:

- `name`, `version`, and `integrity`, exactly those three non-empty text fields, as `check_artifact_identity()` requires.
- `integrity` is the `sha512` SRI of the canonical manifest bytes, recomputed from the installed files at run time. It is not the npm tarball integrity value: a global `npm install` writes no hidden lockfile, so the npm integrity value is not observable after install.
- At run time, the runtime verifies each packed file path and `sha256` listed in the canonical manifest against the installed files on disk and recomputes the `sha512` SRI of the canonical manifest bytes as the observed `integrity`.
- `check_artifact_identity()` compares the expected identity mapping with this run-time observed mapping of the same three fields and fails closed with the fixed `ARTIFACT_RECORD_MISSING`, `ARTIFACT_RECORD_UNREADABLE`, or `ARTIFACT_IDENTITY_MISMATCH` code. Refusals never repeat the values.

Record shape and failure:

- No install hook is needed, and the per-user install record is optional. Whether read from the packed manifest and package metadata or from an optional per-user install record, the installation metadata mapping is passed to `decide_install_mode()` and the identity mapping to `check_artifact_identity()`. The identity fields are not added to the decision mapping, because `decide_install_mode()` refuses unknown fields, and the decision fields are not added to the identity mapping, because `check_artifact_identity()` requires exactly its three fields.
- If an optional per-user install record is present, it is stored per user under the user state area already used by the core, alongside or beside the existing approved-install pin described in the A13.4 note. The exact filename is an open question. It is outside the npm package tree and outside any repository.
- The metadata and any optional record carry no Owner-specific GitHub account, repository, task identifier, or policy decision.
- A missing, unreadable, malformed, or mismatching packed manifest fails closed with a distinguishable refusal. Absence of the optional per-user install record is allowed, and when present, an unreadable, malformed, or mismatching record fails closed with a distinguishable refusal. Neither case is ever treated as fresh, approved, or equivalent to a source checkout.

Relationships to existing code, proposed only:

- `install_mode.py` · `decide_install_mode()` is unchanged. The installation metadata supplies its required fields (with `artifact_digest` set to the `sha256` of the canonical manifest), and the function still refuses missing, unknown, conflicting, version-mismatched, or digest-mismatched metadata.
- `artifact_identity.py` · `check_artifact_identity()` is unchanged. Its `integrity` is the `sha512` SRI of the canonical manifest bytes recomputed from the installed files at run time, not the `artifact_digest` carried for the decision.
- `source_freshness.py` · `source_freshness()`, `require_fresh_source()` keep their source-checkout checks. Installed mode is a separate branch selected by the installation metadata, not by the absence of `.git`.
- `source_freshness.py` · `pin_path()`, `read_pin()` keep the optional per-user approved-install pin. Whether installed mode also consults that pin is an open question, consistent with the A13.4 note.

Questions:

- Decided ([Advisor ruling](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7284446768)): how should the install hook fill `artifact_digest` with 64 lowercase hexadecimal characters while keeping the npm integrity value itself as the artifact identity, for example from a `sha256` integrity value when one is available? No install hook is used; `artifact_digest` is the `sha256` of the canonical manifest packed in the tarball, and the identity `integrity` is the `sha512` SRI of the canonical manifest bytes (not the npm integrity value).
- Decided ([Advisor ruling](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7284446768)): what independent source supplies the observed `integrity` for the running package, and how does that value bind to the exact unpacked artifact the launcher started? The release packs a canonical JSON manifest listing every packed file path and `sha256`; at run time, the `sha512` SRI of the canonical manifest bytes is recomputed from the installed files on disk (evidence: a global npm install writes no hidden lockfile, so the npm integrity value is not observable after install).
- Open: how a linked-directory install establishes an `artifact_digest`, given that it has no tarball bytes to hash, and whether such an install can select installed mode at all?
- Open: what status vocabulary should installed mode use for a missing or mismatching identity record, given that reusing the source-mode codes may mislead?
- Decided ([Advisor ruling](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7284446768)): which install-hook mechanism writes the record for each supported package manager, and what fixed refusal name should an install with hooks skipped report? No install hook is needed, and the per-user install record is optional.
- Open: should installed mode consult the existing approved-install pin in addition to the artifact record, and if so, in which order?

## 5. npm pack layout

Proposed, not implemented: the published tarball is an allowlist, not an implicit copy of the repository.

- Package root: `package.json`, the launcher entry point under `bin`, the canonical JSON manifest listing every packed file path and `sha256`, and only the files named by the package’s `files` allowlist.
- Python core: the `llmtool` package modules and the developer-route modules that the core imports, packed as a package tree run in place, with no nested wheel and no `pip` at install, so the launcher can start them without a source checkout.
- Package data: the data files identified in the A13.4 note, shipped as package data at a location the resolver can find. Their final names and whether each is a shipped default or a per-user generated file remain open in the A13.4 note and are not decided here.
- Helper scripts as package data: `scripts/d6_worktree_lifecycle.py` and `scripts/claude_bg_dispatch.py` are shipped as package data inside the artifact, not assumed to exist beside an installed package. They are found source-first, then installed, as section 6 describes.
- Excluded: tests, local task workspaces, Git metadata, caches, per-user state, and any Owner-specific configuration. No Python runtime, no nested wheel, and no installer are packed.
- Python dependencies: `config.py` imports PyYAML, and v1 runs the packed package tree in place with no nested wheel and no `pip` at install. Pure-Python PyYAML is vendored in the package, pinned inside the 6.x range, placed on a private module path, and covered by the canonical manifest. A failed load of a required dependency fails closed with `LLMTOOL_PYTHON_DEPENDENCY_MISSING` and must not be worked around by bundling a different interpreter or running `pip`.
- Integrity: the published tarball packs a canonical JSON manifest listing every packed file path and `sha256` (covering the core, vendored PyYAML on its private module path, and packed data and scripts). The artifact digest is the `sha256` of that canonical manifest, and the identity integrity is the `sha512` SRI of the canonical manifest bytes, recomputed from the installed files at run time.

Questions:

- Decided ([Advisor ruling](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7284446768)): how should a clean user Python obtain the core’s declared runtime dependencies such as PyYAML, given that v1 has no installer and the launcher creates no Python environment? Options not yet chosen include vendoring the dependencies as package data, requiring the user to supply an interpreter that already has them, and another mechanism. What fixed refusal name should the launcher report when a required dependency is missing? Pure-Python PyYAML is vendored, pinned inside the 6.x range, on a private module path, and covered by the manifest; a failed load refuses `LLMTOOL_PYTHON_DEPENDENCY_MISSING`.
- Decided ([Advisor ruling](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7284446768)): should the Python core be packed as a Python package tree read by the launcher, or as a wheel nested inside the npm tarball and installed by a hook? Packed as a package tree run in place, with no nested wheel and no `pip` at install.
- Open: do `worker-dispatch.json` and `developer-routes.json` ship as defaults, as templates, or not at all, given the unresolved A13.4 questions?
- Open: which package-data directory and installed path should hold the two helper scripts, and should both scripts share one directory?

## 6. How the A13.4 resource resolver finds package data

The A13.4 note proposes portable lookup rules. This note fixes only the npm-specific half: the installed location a resolver falls back to, and the order in which lookups run.

Proposed, not implemented:

- Source-first, then installed. A resolver keeps its current source-checkout lookup so self-development is unchanged, and tries the installed package-data location only when the source path is not the active installation.
- Installed lookups are derived from the module’s own packed location, not from `Path(__file__).resolve().parents[...]` arithmetic that assumes the source layout. The installed path is therefore stable when the artifact is unpacked under an npm package directory.
- Installed mode for these lookups is selected by the same install metadata as section 4, not by the absence of a source file. A source checkout with a broken layout still fails as today.
- A missing installed resource fails closed with the module’s existing refusal or a distinguishable installed-mode refusal. Packaging adds no silent default and no relaxed parser.

Which modules this touches, by file and function:

- `worker_dispatch.py` · `_policy_path()`, `_policy_candidates()`, `_read_policy_file()`, `_parse_policy()`: keep source and package-sibling candidates, add the installed package-data candidate, and keep the ambiguity refusal and strict file checks unchanged.
- `developer_routes/__init__.py` · `load_route_config()`, `role_timeout()`, `remote_test_timeout()`: resolve the route data file from a documented installed location, and keep `ROUTE_CONFIG_INVALID` and `ROUTE_CONFIG_UNAVAILABLE`.
- `review_dispatch.py` · `_create_d6()`, `_bind_d6()`, `_dispatch()`: find `d6_worktree_lifecycle.py` and `claude_bg_dispatch.py` source-first, then as installed package data, and keep the bounded timeouts and fixed refusal names.
- `high_debug.py` · `_create_d6()`: same lifecycle-script order for the Debug D6 path.
- `source_freshness.py` · `source_freshness()`, `require_fresh_source()`: keep Git checks for source mode and add the metadata-selected installed branch; do not let installed mode mean “fresh”.

Open questions:

- Open: should resolvers share one helper for source-first-then-installed lookup, or each keep its own candidate list?
- Open: what installed-mode refusal names should the routes, D6, and freshness paths use if the portable refusal set is not reused as-is?

## 7. Acceptance boundaries and non-claims

- Public npm publication is not authorized by this note. Publishing, dist-tags, package-name availability, provenance upload, and release approval need explicit Owner authorization and separate verification.
- v1 ships no installer and no bundled Python runtime. This note proposes no runtime download and no environment provisioning.
- Installed mode is proposed to be chosen only by the installation metadata (validated from the packed manifest and any optional per-user install record), never by a missing `.git` directory or a path guess.
- The canonical-manifest `sha512` SRI identity (recomputed from the installed files at run time, alongside any optional per-user install record) verifies artifact integrity only, not Owner trust or task authorization.
- Helper scripts are proposed as package data found source-first and then installed. No module was changed, no resource was moved, and no build configuration was edited.
- The strict production checks described in the A13.4 note remain required. Nothing here disables, bypasses, or weakens a source-freshness, dispatch-policy, route-configuration, D6, or Review refusal.
- No npm artifact, wheel, install, or interpreter probe was produced or inspected for this note.

## 8. Gates

- Exact-head documentation check.
- Formal review by a Reviewer of another model family.
