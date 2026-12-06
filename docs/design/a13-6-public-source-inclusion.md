# A13.6 Public source inclusion: one rule for the export and the npm tree

Status: design note, proposal only. Docs only. No code, workflow, repository, package or registry action is taken or described as authorised by this note.
Source inspection basis: Task source SHA `9ad33a6d80c086eacf58cce18dbb7c4f560a780e`; tracking #3182.
Scope: the rule that decides whether a path belongs in the public source, its classification of what the npm tree build includes today, the owner-literal exit list for the next step, and the open points. Code is named by file and function (or module-level name), never by line. Facts come only from the files read for this Task; anything else is UNKNOWN.
Related: [A13.0 owner anchors](a13-0-owner-anchors-design.md), [A13.4 packaging resources](a13-4-packaging-resources-design.md), [A13 npm launcher](a13-npm-launcher-design.md). Those notes are linked, not restated.

Reserved for the Owner and not decided here: the public repository name, the licence, the npm package name, every credential, and the publication GO for either the source or the package.

## 1. Problem

Today three separate lists say which files leave the canonical repository, and they disagree:

| List | Where it lives | What it covers |
| --- | --- | --- |
| Build allowlist | `tools/llmtool/npm/build_tree.py` · `ALLOWLIST_PATTERNS`, `_EXCLUDED_DIR_NAMES`, `_EXCLUDED_DIR_SUFFIXES`, applied by `_collect_tree_files()` through `_matches_allowlist()` and `_is_excluded_dir()` | `llmtool/**/*.py`, `llmtool/skills/*/SKILL.md`, and two named files under `scripts/`, skipping `__pycache__`, `tests`, `build`, `dist` and `*.egg-info` directories |
| npm `files` | `tools/llmtool/npm/package.json` · `files` | `bin`, `python_bootstrap.py`, `python` (the builder's output directory) |
| Owner-literal guard scope | `tools/llmtool/tests/test_owner_literal_guard.py` · `_SCAN_DIRS`, `_SCAN_FILES`, `production_files()` | every `.py` under `llmtool/` and `scripts/`, plus `llmtool.py` |

The guard scans `.py` files only, so it does not see the five included `SKILL.md` files or the npm-side files (`bin/llmtool.js`, `python_bootstrap.py`). It scans every script under `scripts/` although the build ships two of them, and it scans `llmtool.py`, which the build does not ship. A later source export would be a fourth list. #3182 asks for one definition that the export and the npm tree both read.

## 2. The rule

**Rule.** A path, written relative to `tools/llmtool/` in POSIX form, is in the public source if and only if it matches at least one entry of the single public-source pattern list and none of its directory segments is an excluded directory name. Nothing else adds a path: not being tracked in Git, not existing on disk, not appearing in `package.json` `files`, and not being in the guard's scan scope.

The npm runtime tree is not a second rule. It is the subset of public-source paths whose pattern entry is marked as part of the npm tree. The export takes every public-source path; the npm build takes the marked subset. Both therefore read one list.

**Publication precondition (not part of membership).** Every public-source path must pass the owner-literal scan with an empty allowlist, extended to every file type the list admits. A path that fails is a blocker to fix (section 4), never a reason to drop it silently from the list. This keeps "is it public?" (the rule) apart from "is it ready?" (the precondition).

The matching semantics are the ones `build_tree.py` already has: `_match_segments()` matches segment by segment with `fnmatch.fnmatchcase`, `**` matches zero or more segments, and `_is_excluded_dir()` drops a directory by exact name or by the `.egg-info` suffix. `_collect_tree_files()` refuses symlinks and non-regular files instead of skipping them. The rule keeps those semantics.

**Where the rule lives (proposal).** One stdlib-only module beside the builder, for example `tools/llmtool/npm/public_source.py` (name proposed). It would hold what is now in `build_tree.py`: the pattern list (with an npm mark per entry), the excluded directory names and suffixes, and the match function. Three readers would import it:

- `build_tree.py` · `build_tree()` for the npm subset, in place of its own `ALLOWLIST_PATTERNS`;
- the source export, for the full set;
- the owner-literal guard, so its scan scope is the public-source set instead of its own `_SCAN_DIRS` and `_SCAN_FILES`.

Why there: `build_tree.py` already holds the only executable definition, it is stdlib-only, and it sits outside the `llmtool` package, so the rule does not ship inside the runtime it describes. Whether the rule should instead be a data file is listed as a question (section 7).

The destination mapping is separate from membership. `build_tree.py` · `_dest_relative_path()` places `scripts/<name>` at `python/llmtool/scripts/<name>` and everything else at `python/<path>`. A path's membership does not change with that mapping; the export keeps source paths.

## 3. What the npm tree build includes on the base commit, classified

Inventory method: the build patterns (`build_tree.py` · `ALLOWLIST_PATTERNS`) were applied to a file-name listing of the D6 worktree at the source SHA, under `tools/llmtool/llmtool/` and `tools/llmtool/scripts/`. File contents were read only for the files in this Task's read paths. No directory under `tools/llmtool/llmtool/` is named `tests`, `build`, `dist` or `*.egg-info`, so the exclusions drop nothing there except `__pycache__`, which holds no `.py` source.

Classes used below:

- **Include**: public source as is.
- **Split**: the file stays public, but the owner-specific values it holds must move out to Owner configuration (the A13.0 anchors proposal) before publication.
- **Move**: the file stays public, but its location does not fit the rule and the destination mapping cleanly and has to be settled.
- **Template**: the file holds Owner state and must be replaced by a neutral template in the public source.
- **Outside**: in the npm tree, but not this project's source; not governed by the rule.

"Include" for a Python module whose content was not read rests on the owner-literal guard: a scanned file with a hit outside `ALLOWLIST` fails `test_production_python_has_no_new_owner_literal`. That holds only if the guard passes at the base commit, which was not run for this note (UNKNOWN). The guard catches only its rule shapes (section 5), so "Include" means "no guard-shaped owner literal", not "reviewed for disclosure".

### 3.1 Files the build patterns match (`build_tree.build_tree()` output)

| npm tree path | Source path (under `tools/llmtool/`) | Count | Class | Basis |
| --- | --- | --- | --- | --- |
| `python/llmtool/*.py` | `llmtool/*.py`, except the three named below | 300 | Include | guard scope, `ALLOWLIST` has no entry for them; contents read only for `artifact_manifest.py`, `launcher_python.py`, `launcher_remediation.py`, `npm_integrity.py` (no owner literal seen) |
| `python/llmtool/worker_dispatch.py` | `llmtool/worker_dispatch.py` | 1 | **Split** | module-level `_GW_AGENT_PAUSED_REF`, `_GW_AGENT_OWNER_REF`, and an inline copy in `_parse_policy()` (section 4) |
| `python/llmtool/github_identity.py` | `llmtool/github_identity.py` | 1 | **Split** | module-level `_GITHUB_LOGINS` (section 4) |
| `python/llmtool/test_triage_worker.py` | `llmtool/test_triage_worker.py` | 1 | **Split** | one `TRIAGE_AUTHORIZER` entry (section 4) |
| `python/llmtool/developer_routes/*.py` | `llmtool/developer_routes/*.py` | 6 | Include | guard scope, no `ALLOWLIST` entry |
| `python/llmtool/providers/*.py` | `llmtool/providers/*.py` | 7 | Include | guard scope, no `ALLOWLIST` entry |
| `python/llmtool/skills/analyze-log/SKILL.md` | same under `llmtool/` | 1 | Include | content read: generic log-analysis prompt; no owner name, path, URL or issue number |
| `python/llmtool/skills/context-pack/SKILL.md` | same under `llmtool/` | 1 | Include | content read: generic JSON context-packet schema and rules; no owner-specific value |
| `python/llmtool/skills/log-triage/SKILL.md` | same under `llmtool/` | 1 | Include | content read: generic log-triage schema and rules; no owner-specific value |
| `python/llmtool/skills/review-diff/SKILL.md` | same under `llmtool/` | 1 | Include | content read: generic diff-review instructions; no owner-specific value |
| `python/llmtool/skills/test-triage/SKILL.md` | same under `llmtool/` | 1 | Include | content read: generic test-failure clustering schema and rules; no owner-specific value |
| `python/llmtool/scripts/claude_bg_dispatch.py` | `scripts/claude_bg_dispatch.py` | 1 | **Move** | outside the `llmtool` package in source; `_dest_relative_path()` relocates it; no `ALLOWLIST` entry |
| `python/llmtool/scripts/d6_worktree_lifecycle.py` | `scripts/d6_worktree_lifecycle.py` | 1 | **Move** and **Split** | relocated by `_dest_relative_path()`; two `RETAIN_RELEASE_REFS` entries (section 4) |

Totals: 316 Python modules under `llmtool/` (303 directly in the package, 6 in `developer_routes/`, 7 in `providers/`), 5 skill documents, 2 scripts: 323 files. `build_tree.py` · `_REQUIRED_FILES` makes `llmtool/__init__.py` and both scripts mandatory, and `bin/llmtool.js` · `main()` refuses `LLMTOOL_CORE_MISSING` unless `python/llmtool/__init__.py` and `python/llmtool/entrypoint.py` exist.

The two scripts are "Move" because the source path (`scripts/`, beside the package) and the npm path (inside the package) differ, and A13.4 section 5 leaves open whether they become package data or an entry point. Under the rule both paths are fine as long as one list names the source path and the mapping stays a separate, documented step.

The five skill documents are not scanned by the owner-literal guard (`production_files()` collects `*.py` only). Their classification rests on reading them, not on the guard.

### 3.2 npm tree entries that do not come from the build patterns

| npm tree path | Source | Class | Basis |
| --- | --- | --- | --- |
| `package.json` | `npm/package.json` | Include; values reserved | `name` and `version` are placeholders and `private` is `true`, which blocks publication; the real name, version and the removal of `private` are Owner decisions |
| `bin/llmtool.js` | `npm/bin/llmtool.js` (via `files: bin`) | Include | content read: fixed refusal table `REFUSALS`, interpreter choice in `choosePython()`, launch in `run()`; no owner-specific value. Not scanned by the guard (not Python) |
| `python_bootstrap.py` | `npm/python_bootstrap.py` | Include | content read: `_run()` puts `python` and `python/_vendor` first on `sys.path` and calls `llmtool.entrypoint.main`; no owner-specific value. Not scanned by the guard (outside `_SCAN_DIRS`) |
| `python/_vendor/yaml/*.py`, `python/_vendor/yaml/LICENSE` | release operator's PyYAML archive, via `npm/vendor_yaml.py` · `vendor_yaml()` and `_select()` | Outside | third-party code, not in the repository; checked against an operator-supplied sha256 and the 6.x version range in `_check_metadata()` |

These npm-side files are part of the public source only if the pattern list names them (question Q2).

### 3.3 Not in the npm tree today, needing a template if added

`worker-dispatch.json` and `developer-routes.json` are not matched by the build patterns. `worker_dispatch.py` · `_parse_policy()` shows the policy file is Owner state: each entry carries `decided_by`, `decided_at`, `reason`, `evidence` and optional `owner_assignments` with task ids and comment references. If either file joins the public source it must be a neutral template (A13.4 section 6 proposes an all-paused one). Not shipping it has a consequence for a source checkout (section 6).

## 4. Owner-literal exit list (input to the next step, R2 of #3182)

These are all eight `ALLOWLIST` entries in `test_owner_literal_guard.py`. All eight fall inside the included paths of section 3.1. The values are not repeated here; each row names the location, the guard label, and what the literal holds. "R2" here is the next step of #3182, not the R2 rotation option of the A13.0 note.

| # | File | Location (function or module-level name) | Guard label | What it holds |
| --- | --- | --- | --- | --- |
| 1 | `llmtool/worker_dispatch.py` | module-level `_GW_AGENT_PAUSED_REF` | `GW_AGENT_POLICY_REFS` | canonical repository URL with the #120 issue anchor |
| 2 | `llmtool/worker_dispatch.py` | module-level `_GW_AGENT_OWNER_REF`, first string part | `GW_AGENT_POLICY_REFS` | canonical repository URL prefix |
| 3 | `llmtool/worker_dispatch.py` | module-level `_GW_AGENT_OWNER_REF`, second string part | `GW_AGENT_POLICY_REFS` | the #120 issue anchor with one specific comment id |
| 4 | `llmtool/worker_dispatch.py` | `_parse_policy()`, the `gw-agent` PM-paused clause of the per-worker check | `GW_AGENT_POLICY_REFS` | an inline copy of the value of `_GW_AGENT_PAUSED_REF` |
| 5 | `llmtool/github_identity.py` | module-level `_GITHUB_LOGINS` (the guard key is the assignment itself; A13.0 section 2 F14 names the tuple and its accessors `owner_login()`, `ai_login()`) | `GITHUB_LOGINS` | the Owner login and the AI login |
| 6 | `llmtool/test_triage_worker.py` | UNKNOWN: the file is not in this Task's read paths | `TRIAGE_AUTHORIZER` | a pattern accepting any comment under #120 in the canonical repository |
| 7 | `scripts/d6_worktree_lifecycle.py` | UNKNOWN: the file is not in this Task's read paths | `RETAIN_RELEASE_REFS` | an issue-URL pattern built from the trusted `slug`; it hits the guard's issue-alternation rule, not an owner value |
| 8 | `scripts/d6_worktree_lifecycle.py` | UNKNOWN: the file is not in this Task's read paths | `RETAIN_RELEASE_REFS` | canonical repository URL with the #289 and #529 issue alternation |

Notes from the read code:

- Entry 4 duplicates entry 1 by value. `_parse_policy()` compares `evidence` with the literal in its first `gw-agent` clause and with `_GW_AGENT_PAUSED_REF` in the next; the later `gw-agent` block (`is_pm_paused`, `is_repository_paused`, `is_owner_allowed`) uses the constants only. Removing entries 1 to 4 means giving those constants a source in Owner configuration, as A13.0 section 3.3 proposes.
- `worker_dispatch.py` · `_build_reference_patterns()` already builds the general evidence patterns from `repository_config()` (`slug`, `dispatch_issue`, `dispatch_evidence_pr`); it holds no literal. Only the `gw-agent` exceptions are hard-coded.
- Entry 7 needs no new value; whether it can be rewritten so the guard's issue rule does not fire, or whether that rule needs an exemption for a slug-built pattern, is for R2.
- The guard's dynamic rule (the AI login from `github_identity.ai_login()`, added in `find_hits()`) means entry 5 also drives the guard itself; A13.0 section 7 covers what happens to the guard once that login is no longer in code.

## 5. Two approvals, kept apart

### 5.1 What publishing the source discloses

Publishing the public-source set makes readable, to anyone and permanently:

- every included module, with its comments and docstrings. The read files show internal issue references in comments (for example `worker_dispatch.py` cites #1502, #1019, #1148, #1815, #2188, #2281, #2793 and #3495), process roles (Owner, PM, Reviewer, D6) and the worker and provider names in `WORKERS`, `DEBUG_WORKERS` and `_PROVIDER_TYPES`, including a `company-gw` route;
- the eight owner literals of section 4, unless R2 removes them first: the canonical repository identity, two GitHub logins, issue numbers and one specific comment id;
- the five skill prompts (section 3.1);
- the rule itself and the build tools, if the pattern list includes them (Q2);
- the repository history, if the export carries history rather than a snapshot (Q4).

None of this needs a registry, a package name or a credential. It needs the Owner's GO on what is disclosed, the repository name and the licence.

### 5.2 What npm publication adds on top

npm publication adds, beyond the source disclosure:

- a package name claimed in a public registry, and a version that cannot be reused once published; today both are placeholders and `private: true` blocks publication (`npm/package.json`);
- a registry account and its credentials, and any provenance record;
- redistribution of third-party code: vendored PyYAML and its licence file (`vendor_yaml.py` · `_select()`), which the source export does not carry;
- an executable that runs on other people's machines: `bin/llmtool.js` picks an interpreter (`choosePython()`, honouring `LLMTOOL_PYTHON`) and starts the core with `-I`;
- the built layout (`_dest_relative_path()`), which differs from the source layout, and the artifact identity checks (`artifact_manifest.py` · `build_manifest()`, `manifest_digests()`, `verify_manifest()`) that bind users to that exact tree.

A source GO does not imply an npm GO. An npm GO presupposes the source GO, because the package content is a subset of the public source.

## 6. What a minimum public build needs that only the canonical repository provides

Read from the code:

- **A `.git` directory for the output boundary.** `build_tree.py` · `_validate_output_dir()` uses `_find_repo_root()` to refuse an output directory anywhere inside the repository. Without `.git` the boundary falls back to the source directory alone, which is narrower. A public checkout with Git keeps the full check; an archive export does not.
- **The worker dispatch policy in a source checkout.** `worker_dispatch.py` · `_checkout_policy_path()` returns `tools/llmtool/worker-dispatch.json` whenever `_installed_layout()` is false, and `evaluate()` reads it on every call, returning `WORKER_POLICY_MISSING` if it is absent. A public source checkout is not an installed layout, so it needs that file. Its entries need evidence that `_parse_policy()` accepts, and that evidence must match `_build_reference_patterns(repository_config())`, i.e. the user's own trusted repository configuration. A `gw-agent` entry is accepted only through the two hard-coded references or the repository's own evidence (PAUSED only).
- **Owner-only anchors.** The `gw-agent` references and the retain-release issues (section 4) point at issues in the canonical repository. A public repository has its own issue numbers, so those anchors cannot be satisfied there until R2 moves them into configuration.
- **The PyYAML archive.** `vendor_yaml.py` · `vendor_yaml()` needs an operator-supplied archive and its sha256. Neither the canonical nor a public repository holds them; this is a release input, not a repository asset.
- **The npm-side files.** `bin/llmtool.js`, `python_bootstrap.py` and `package.json` live under `npm/`, outside the build patterns. A public build needs them in the public source (Q2).
- **The guard's real AI login.** `test_owner_literal_guard.py` · `test_production_python_has_no_new_owner_literal()` asserts `github_identity.ai_login()` is non-empty. A public repository that has removed the login cannot run the guard as written; A13.0 section 7 proposes a fingerprint.

From the linked notes, not re-read here: `source_freshness.py` runs Git in the checkout and `code_tree()` lists `tools/llmtool/` (A13.4 section 7), so a public repository with a different layout or no `.git` changes that check; `developer-routes.json` is read from the source layout by `developer_routes/__init__.py` · `load_route_config()` (A13.4 section 4) and is not in the build patterns; the trust file lives in the Owner's home (A13.0 F6).

UNKNOWN: which step joins the `build_tree()` output with the `npm/` files into one staging tree, and which caller passes the path list to `artifact_manifest.build_manifest()`. Neither is in the read files, and `package.json` `files` names no manifest file.

## 7. Open questions

- Q1. Should the rule live in a stdlib-only module (proposed above), or in a data file read by the builder, the export and the guard? A data file needs one reader to match the current `_match_segments()` semantics exactly.
- Q2. Which paths outside the current build patterns are public source: the `npm/` files (`package.json`, `bin/llmtool.js`, `python_bootstrap.py`, `build_tree.py`, `vendor_yaml.py`), `pyproject.toml`, `llmtool.py`, the other `scripts/*.py` the guard scans, a licence file?
- Q3. Are tests public source? `build_tree.py` excludes every `tests` directory. The guard test holds the owner literals in its own `ALLOWLIST` keys, so exporting it before R2 would disclose them.
- Q4. Is the export a snapshot of the public-source set, or a history-carrying repository? History would disclose every earlier revision, including files outside the set.
- Q5. Is the rule's root `tools/llmtool/`, as proposed, or the repository root?
- Q6. Should the owner-literal scan cover every file type the rule admits (Markdown, JavaScript, JSON), and with which rules?
- Q7. Are the internal issue references, role names and route names in comments and constants (section 5.1) acceptable disclosure, or a further exit list beyond the guard's eight entries?
- Q8. For the two scripts: package data inside `llmtool/` or an installed entry point (A13.4 section 5)? The answer decides whether their source path moves.
- Q9. Do `worker-dispatch.json` and `developer-routes.json` join the public source as templates (A13.4 sections 3, 4, 6), or stay out with a documented first-run step?
- Q10. Where exactly do entries 6, 7 and 8 of section 4 sit (function or module-level name)? Their files were outside this Task's read paths.
- Q11. Does the owner-literal guard pass at the base commit? This note relies on it for the "Include" class but did not run it.

## 8. Non-claims

- No code, build configuration, workflow, repository, package or registry was changed, created or contacted. No test, build, scan, pack or install was run.
- Nothing here authorises publication of the source or the package, or decides the repository name, licence, package name or credentials.
- The file counts in section 3 come from a file-name listing of the D6 worktree at the source SHA; module contents were read only where stated.
- Nothing here relaxes a production check. The rule adds no exemption to the owner-literal guard, the dispatch policy parser, the builder's symlink and file-type refusals, or the artifact manifest checks.
