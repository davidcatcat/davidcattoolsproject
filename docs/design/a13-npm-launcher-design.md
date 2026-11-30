# A13 npm Launcher Design

Status: proposed design note for the A13 npm distribution launcher. Docs only. Nothing in this note is implemented, and no npm package, install, Python probe, or publication was run.
Source inspection basis: Task source SHA `45bea89ed428b397a007e3e4937b0c14d1b8b2fd`; tracking #2793.
Scope: the launcher that fronts the Python core in the npm distribution, how it finds a user Python 3.9 or newer, the artifact identity record written at install, the npm pack layout, and how the A13.4 resource resolver finds package data from that layout. Code references name file and function only, without line anchors. This note sets no byte limit.
Related: [A13.4 packaging resources](a13-4-packaging-resources-design.md) and the [llmtool ROADMAP](../../tools/llmtool/ROADMAP.md) A13 row. Those notes and the ROADMAP are linked, not restated here.

## 1. Problem

The npm distribution keeps the Python core. An npm user receives a JavaScript package, and that package needs a launcher that finds a suitable user Python and runs the core from the packed tree. The A13.4 note covers the data and helper-script resources the core reads. This note covers the hop before them: how the npm artifact is laid out, how the launcher starts the core, and what record identifies the artifact once it is installed.

Two constraints shape the design:

- v1 ships no installer and no bundled Python runtime. The launcher does not provision Python, does not download an interpreter, and does not write a Python environment. It only discovers and uses a Python the user already has.
- Installed mode is chosen only by installation metadata. A missing `.git` directory, a path shape, or a file-naming guess is not enough, so a source checkout with a broken `.git` still behaves as it does today.

## 2. Launcher responsibilities

Proposed, not implemented: a small Node entry point at the package `bin` path that does only the work needed to start the Python core.

- Resolve the packed Python core location relative to the installed launcher, not relative to the current working directory.
- Discover a user Python 3.9 or newer as described in section 3.
- Start the core with the user’s arguments, preserving exit status and standard streams so the core keeps its existing command-line contract.
- Pass through no secrets and print no interpreter path, environment dump, or raw launch diagnostics beyond a fixed refusal name.
- Refuse with a fixed code when no suitable interpreter exists, when the packed core is missing, or when the artifact identity record does not match the installed artifact. Do not fall back to a stale global install or to a different package copy.
- Leave worker dispatch, route configuration, D6 and Review refusals to the core and its existing modules. The launcher does not duplicate or relax those checks.

The launcher is not an installer. It does not create `~/.local/state/llmtool` contents, materialize policy or route files, or edit the user’s shell configuration.

## 3. Python discovery for 3.9 or newer

Proposed, not implemented: discovery is bounded, local, and fail-closed.

- Candidate interpreters come from an explicit user override first, then from the usual `PATH` names for Python 3, and optionally from the Windows `py -3` launcher. The exact candidate order is an open question.
- A candidate qualifies only if a probe reports a major version of 3 and a minor version of at least 9. The probe must not import project code, run user configuration, or touch the network.
- The first qualifying candidate is used. The launcher records nothing about the choice beyond what the existing core and logs already record.
- If no candidate qualifies, the launcher refuses with a fixed code that names the missing requirement, Python 3.9 or newer. It does not attempt to install or upgrade Python.
- v1 bundles no Python runtime. There is no embedded interpreter, no vendored Python distribution, and no download of one during install or first run.
- v1 ships no installer. There is no separate setup program, no runtime provisioning step, and no generated Python environment; npm’s own package install is the only install step.

Open questions:

- Open: what is the exact candidate order, and does an explicit override variable take precedence over every `PATH` entry?
- Open: should the launcher accept any Python 3.9 or newer, or also enforce a tested upper bound?
- Open: is `py -3` in scope for v1 on Windows, or only direct Python 3 executables?

## 4. Artifact identity record written at install

Proposed, not implemented: the npm install writes one per-user record that identifies the installed artifact. The record has two parts with separate jobs: installation metadata that `install_mode.py` · `decide_install_mode()` validates to select installed mode, and artifact identity that `artifact_identity.py` · `check_artifact_identity()` compares with the running installation. Both parts are written from npm data at install; first run does not infer either part from the installed path or from the absence of `.git`.

Installation metadata — every field the install-mode decision requires:

- `schema_version`, the integer `1`, and `mode`, the string `installed`.
- `package_name` and `package_version`, both non-empty strings taken from the installed package metadata.
- `artifact_digest`, exactly 64 lowercase hexadecimal characters. This is the decision contract’s own digest field. It is not the artifact identity and is never presented or compared as the identity value; the install hook records it only so `decide_install_mode()` can validate the installation.
- `install_origin`, optional, when the package manager exposes where the package came from.
- No `checkout_root` and no `git_head`. Installed mode refuses source fields and unknown fields, and it is refused when the caller reports a Git directory.

Artifact identity — every field the identity check expects:

- `name`, `version`, and `integrity`, exactly those three non-empty text fields, as `check_artifact_identity()` requires.
- `integrity` is the npm integrity value recorded for the installed tarball, for example the integrity field npm records for the package. It is public package-integrity data, not a credential.
- The artifact identity is the npm integrity value recorded at install, not a digest computed after install. The install hook copies the value verbatim. It does not re-hash the installed tree, and it does not substitute a newly computed digest for the recorded integrity value.
- `check_artifact_identity()` compares the recorded identity mapping with an observed mapping of the same three fields and fails closed with the fixed `ARTIFACT_RECORD_MISSING`, `ARTIFACT_RECORD_UNREADABLE`, or `ARTIFACT_IDENTITY_MISMATCH` code. Refusals never repeat the values.
- What supplies the observed `integrity` for the running package is not established by this note. The unpacked package tree does not itself carry the tarball integrity value, so that value cannot simply be read back from the installed files. Until a source and its binding to the running artifact are chosen, the observed-integrity side is an unresolved design question, and installed mode is not claimed to be verified on that basis.

Record shape and failure:

- One per-user file holds both parts: the installation metadata mapping is passed to `decide_install_mode()` and the identity mapping to `check_artifact_identity()`. The identity fields are not added to the decision mapping, because `decide_install_mode()` refuses unknown fields, and the decision fields are not added to the identity mapping, because `check_artifact_identity()` requires exactly its three fields.
- The file is per user, under the user state area already used by the core, alongside or beside the existing approved-install pin described in the A13.4 note. The exact filename is an open question. It is outside the npm package tree and outside any repository.
- The record carries no Owner-specific GitHub account, repository, task identifier, or policy decision.
- The record is written once at install by the package’s install hook, from metadata the package manager already holds. If npm supplies no integrity value, or its package metadata is unavailable, the install hook writes no record and installed mode stays unavailable. A package manager that skips install hooks must also leave installed mode unavailable rather than guessing, because installed mode is selected only by this metadata.
- A missing, unreadable, malformed, or mismatching record fails closed with a distinguishable refusal. It is never treated as fresh, approved, or equivalent to a source checkout.

Relationships to existing code, proposed only:

- `install_mode.py` · `decide_install_mode()` is unchanged. The record supplies its required fields, and the function still refuses missing, unknown, conflicting, version-mismatched, or digest-mismatched metadata.
- `artifact_identity.py` · `check_artifact_identity()` is unchanged. Its recorded identity is the npm integrity value, not the `artifact_digest` carried for the decision.
- `source_freshness.py` · `source_freshness()`, `require_fresh_source()` keep their source-checkout checks. Installed mode is a separate branch selected by the record, not by the absence of `.git`.
- `source_freshness.py` · `pin_path()`, `read_pin()` keep the optional per-user approved-install pin. Whether installed mode also consults that pin is an open question, consistent with the A13.4 note.

Open questions:

- Open: how should the install hook fill `artifact_digest` with 64 lowercase hexadecimal characters while keeping the npm integrity value itself as the artifact identity, for example from a `sha256` integrity value when one is available?
- Open: what independent source supplies the observed `integrity` for the running package, and how does that value bind to the exact unpacked artifact the launcher started? The unpacked tree does not carry the tarball integrity, so this is undecided and must be resolved before `check_artifact_identity()` can establish a match in installed mode.
- Open: how a linked-directory install establishes an `artifact_digest`, given that it has no tarball bytes to hash, and whether such an install can select installed mode at all?
- Open: what status vocabulary should installed mode use for a missing or mismatching identity record, given that reusing the source-mode codes may mislead?
- Open: which install-hook mechanism writes the record for each supported package manager, and what fixed refusal name should an install with hooks skipped report?
- Open: should installed mode consult the existing approved-install pin in addition to the artifact record, and if so, in which order?

## 5. npm pack layout

Proposed, not implemented: the published tarball is an allowlist, not an implicit copy of the repository.

- Package root: `package.json`, the launcher entry point under `bin`, and only the files named by the package’s `files` allowlist.
- Python core: the `llmtool` package modules and the developer-route modules that the core imports, packed inside the artifact so the launcher can start them without a source checkout.
- Package data: the data files identified in the A13.4 note, shipped as package data at a location the resolver can find. Their final names and whether each is a shipped default or a per-user generated file remain open in the A13.4 note and are not decided here.
- Helper scripts as package data: `scripts/d6_worktree_lifecycle.py` and `scripts/claude_bg_dispatch.py` are shipped as package data inside the artifact, not assumed to exist beside an installed package. They are found source-first, then installed, as section 6 describes.
- Excluded: tests, local task workspaces, Git metadata, caches, per-user state, and any Owner-specific configuration. No Python runtime and no installer are packed.
- Python dependencies: the core declares runtime dependencies in its Python package metadata, and `config.py` imports PyYAML. Because v1 ships no installer and the launcher creates no Python environment, the launcher does not run a package manager and does not install these dependencies into the user’s interpreter. How a clean user Python obtains them is not decided here; it is an open question in this section rather than a silent assumption. A missing required dependency must fail closed with a fixed refusal name and must not be worked around by bundling a different interpreter or environment.
- Integrity: the published tarball is the unit npm records and the unit the install-time identity record names.

Open questions:

- Open: how should a clean user Python obtain the core’s declared runtime dependencies such as PyYAML, given that v1 has no installer and the launcher creates no Python environment? Options not yet chosen include vendoring the dependencies as package data, requiring the user to supply an interpreter that already has them, and another mechanism. What fixed refusal name should the launcher report when a required dependency is missing?
- Open: should the Python core be packed as a Python package tree read by the launcher, or as a wheel nested inside the npm tarball and installed by a hook?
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
- Installed mode is proposed to be chosen only by the installation metadata record, never by a missing `.git` directory or a path guess.
- The npm integrity value is proposed as the artifact identity in a per-user install record, not as a representation of Owner trust or task authorization.
- Helper scripts are proposed as package data found source-first and then installed. No module was changed, no resource was moved, and no build configuration was edited.
- The strict production checks described in the A13.4 note remain required. Nothing here disables, bypasses, or weakens a source-freshness, dispatch-policy, route-configuration, D6, or Review refusal.
- No npm artifact, wheel, install, or interpreter probe was produced or inspected for this note.

## 8. Gates

- Exact-head documentation check.
- Formal review by a Reviewer of another model family.
