# A13.6 Public source inclusion rule

Status: proposed design note. Docs only. Nothing in this note is implemented, authorised or decided. No export, build, pack, scan, test, repository creation or registry action was run for it.
Source inspection basis: Task source SHA `9ad33a6d80c086eacf58cce18dbb7c4f560a780e`; tracking #3182.
Scope: one rule that decides whether a repository path belongs in the public source, where that rule should live, how the npm tree build classifies against it, the owner-literal exit list inside the included paths, the two approvals, and what a minimum public build needs from the canonical repository. Code is named by file and function or module-level name, never by line.
Related: [A13.0 owner anchors](a13-0-owner-anchors-design.md), [A13.4 packaging resources](a13-4-packaging-resources-design.md), [A13 npm launcher](a13-npm-launcher-design.md). Those notes are linked, not restated.

Reserved for the Owner and not decided here: the public repository name, the licence, the npm package name, any credential or registry account, and the publication GO for either the source or the package.

## 1. The rule

**Rule.** A repository path is in the public source if and only if both hold:

1. **Listed.** It matches a pattern in one public-source allowlist. Every other path is excluded by default.
2. **Owner-neutral.** It holds no Owner-specific literal. For a production Python file, this means the #369 owner-literal guard (`tools/llmtool/tests/test_owner_literal_guard.py`, `find_hits` with `_STATIC_RULES` plus the AI-login rule) reports no hit and the guard's `ALLOWLIST` has no entry for that path.

A path that is listed but not owner-neutral is **not yet included**. It is on the exit list (section 4) until its literal is gone and its `ALLOWLIST` entry is deleted. The guard's allowlist is a record of known exceptions. It does not make a path owner-neutral.

**Relationship to the npm tree.** The npm tree is a subset of the public source by construction. Every path the npm build copies must satisfy the rule, and the build adds only generated or third-party files that are not repository paths (section 3.3). On the base commit this subset relationship does **not** hold yet: the tree includes the four files listed in section 3.2, which are listed but not owner-neutral.

**Where the rule lives (proposal).** Today the only path allowlist for a distribution is `tools/llmtool/npm/build_tree.py`, module-level `ALLOWLIST_PATTERNS`, matched by `_matches_allowlist` (segment-wise `fnmatch` with `**`) after `_collect_tree_files` skips the directory names in `_EXCLUDED_DIR_NAMES` and `_EXCLUDED_DIR_SUFFIXES`. The proposal is:

- Keep one machine-readable list of public-source patterns, plus the exclusion names, as a module-level constant in one standard-library-only Python module that both the source export and `build_tree.py` import. Both would use the same matcher, `_matches_allowlist` and `_match_segments`, moved into that module unchanged.
- Keep the npm subset as a second constant in the same module, so `build_tree.py` reads both the npm subset and the public-source list from one place. A test checks that every npm pattern is covered by the public-source list.
- Keep the owner-neutral half in the existing guard. Its scan scope (`_SCAN_DIRS`, `_SCAN_FILES` in `production_files`) would need to cover every listed path. Section 5 lists the gaps as questions.
- Do not use a JSON data file for the list. `tools/llmtool/llmtool/source_freshness.py` `code_tree` includes every `tools/llmtool/*.json` blob (module-level `_JSON_BLOB`) in the code-tree digest. A new JSON file there would therefore change that digest as a side effect.

The module name and its directory are open (Q1).

## 2. What the npm tree build includes on the base commit

From `tools/llmtool/npm/build_tree.py` `build_tree`:

- It collects files only under `<source_dir>/llmtool` and `<source_dir>/scripts` (two `_collect_tree_files` calls). `main` documents `source_dir` as the repository `tools/llmtool` directory.
- It skips directories named `__pycache__`, `tests`, `build` and `dist`, and directories ending in `.egg-info` (`_is_excluded_dir`). It refuses symlinks and special files.
- It keeps a file only if its relative path matches `ALLOWLIST_PATTERNS`: `llmtool/**/*.py`, `llmtool/skills/*/SKILL.md`, `scripts/claude_bg_dispatch.py` and `scripts/d6_worktree_lifecycle.py`.
- `_REQUIRED_FILES` must be present: `llmtool/__init__.py` and the two scripts.
- `_dest_relative_path` writes package files under `python/` and scripts under `python/llmtool/scripts/`.

From `tools/llmtool/npm/package.json` (`files`): the package carries `bin`, `python_bootstrap.py` and `python`. `name` and `version` are placeholders and `private` is `true`.

From `tools/llmtool/npm/vendor_yaml.py` `vendor_yaml` and `_select`: the release operator vendors only the `.py` files of the PyYAML `yaml` package, plus the archive licence file when present, into `python/_vendor/yaml/`. They are taken from an archive the operator supplies with its expected sha256.

From `tools/llmtool/llmtool/artifact_manifest.py` (module docstring, `build_manifest`, `verify_manifest`): a canonical JSON manifest of packed paths, sha256 and size can be built and verified. Where the manifest sits in the package is not stated in the files read (Q6).

Not in the npm tree, by the same code: `tools/llmtool/llmtool.py`, any `tools/llmtool/*.json` (including `worker-dispatch.json`), `tests/`, every other file under `scripts/`, and any non-`.py` file in the package other than `skills/*/SKILL.md`.

## 3. Classification against the rule

### 3.1 Entries that satisfy the rule as far as was checked

| npm tree entry (source path) | Listed | Owner-neutral | Basis |
| --- | --- | --- | --- |
| `tools/llmtool/npm/bin/llmtool.js` | needs listing | no guard hit by search | Not scanned by the guard (it scans `.py` only, `production_files`). `main` and `choosePython` hold no repository or owner value. |
| `tools/llmtool/npm/python_bootstrap.py` | needs listing | no guard hit by search | Outside the guard's `_SCAN_DIRS`. `_run` only prepends `python` and `python/_vendor` to `sys.path` and calls `llmtool.entrypoint.main`. |
| `tools/llmtool/npm/package.json` | needs listing | yes, placeholders only | `name` and `version` are placeholders. The Owner sets the final values. |
| `llmtool/skills/{analyze-log,context-pack,log-triage,review-diff,test-triage}/SKILL.md` | yes (npm pattern) | no hit by search | The guard does not scan `.md`. A search of the five files for the guard patterns, GitHub URLs, issue references and home paths found nothing. |
| `llmtool/artifact_manifest.py`, `npm_integrity.py`, `launcher_python.py`, `launcher_remediation.py` | yes | no hit by search | Pure modules by their docstrings (`parse_npm_integrity`, `select_interpreter`, `remediation_line`). Scanned by the guard, with no `ALLOWLIST` entry. |
| `llmtool/source_freshness.py` | yes | no hit by search | Scanned by the guard, with no `ALLOWLIST` entry. It still depends on a Git checkout (section 6). |
| `scripts/claude_bg_dispatch.py` | yes | no hit by search | Scanned by the guard, with no `ALLOWLIST` entry. Its account default is the user's `~/.claude`, derived from `pwd` in the code, not a fixed path. |
| every other `llmtool/**/*.py` | yes | UNKNOWN per file | Not read for this Task. The guard reports any non-allowlisted hit, so the files outside section 3.2 rely on the guard passing on the base commit. That result was not observed here (no test was run). |

The three `npm/` files are not repository paths that `build_tree` copies. They form the package root, so the public-source list has to name them separately (Q2).

### 3.2 Entries that must move, split or be replaced before inclusion

All four are inside `llmtool/**/*.py` or the two script patterns, so the npm tree includes them today.

| Source path | Why it fails the rule | Needed change |
| --- | --- | --- |
| `tools/llmtool/llmtool/worker_dispatch.py` | `_GW_AGENT_PAUSED_REF`, `_GW_AGENT_OWNER_REF` and an inline literal in `_parse_policy` hold canonical-repository issue 120 references | **Move** the values to an Owner-controlled anchor (A13.0 note, option A3), or **replace** them with references built from `repository_config()` the way `_build_reference_patterns` already builds them |
| `tools/llmtool/llmtool/test_triage_worker.py` | `_AUTHORIZER` accepts only issue 120 comment URLs on the canonical repository | **Replace** with a pattern built from the trusted repository configuration, as above |
| `tools/llmtool/llmtool/github_identity.py` | `_GITHUB_LOGINS` holds the Owner login and the AI login (known from the guard key only; the file is not in read_paths) | **Move** to a per-user source (A13.0 note, option A3) |
| `tools/llmtool/scripts/d6_worktree_lifecycle.py` | `OWNER_APPROVED_RETAIN_RELEASE_RE` holds the canonical repository URL with issues 289 and 529. `OWNER_APPROVED_DISCARD_RE` is derived from it. `_retain_release_re` holds an allowlisted line that is a rule hit only | **Replace** the module-level pattern with the trust-built `_retain_release_re` form. **Split** is an alternative (Q4) |

Entries that are not repository files but must be replaced by a neutral template or a per-user file for a public build: `worker-dispatch.json` (section 6). Whether `developer-routes.json` belongs here too is Q7.

### 3.3 Files the build adds that are not repository paths

- `python/_vendor/yaml/*.py` and `python/_vendor/yaml/LICENSE`, from `vendor_yaml`. These are third-party files and are outside the rule. They are a matter for npm publication (section 5), not for the source export.
- The canonical manifest from `artifact_manifest.build_manifest`. It is generated and outside the rule.

## 4. Exit list for R2: owner literals the guard still allows inside included paths

Source: `tools/llmtool/tests/test_owner_literal_guard.py` module-level `ALLOWLIST` (eight entries, four labels). Each entry below names the file and the function or module-level name. The names were read from the source, except where marked. All eight sit inside the npm tree's included paths. Literal values are not repeated here.

| # | File | Function or module-level name | Guard label | What it holds |
| --- | --- | --- | --- | --- |
| 1 | `tools/llmtool/scripts/d6_worktree_lifecycle.py` | `_retain_release_re` | `RETAIN_RELEASE_REFS` | No Owner value: the pattern is built from `trust["slug"]` and `trust["retain_release_issues"]`. The line hits the `issues/(?:` rule only |
| 2 | `tools/llmtool/scripts/d6_worktree_lifecycle.py` | module-level `OWNER_APPROVED_RETAIN_RELEASE_RE` (read by `_parse_owner_approved_retain_release` and `owner_approved_retain_release`) | `RETAIN_RELEASE_REFS` | canonical repository URL, issues 289 and 529 |
| 3 | `tools/llmtool/llmtool/worker_dispatch.py` | module-level `_GW_AGENT_PAUSED_REF` (read by `_parse_policy`) | `GW_AGENT_POLICY_REFS` | canonical repository issue 120 URL |
| 4 | `tools/llmtool/llmtool/worker_dispatch.py` | module-level `_GW_AGENT_OWNER_REF`, first line (read by `_parse_policy`) | `GW_AGENT_POLICY_REFS` | canonical repository URL prefix |
| 5 | `tools/llmtool/llmtool/worker_dispatch.py` | module-level `_GW_AGENT_OWNER_REF`, second line | `GW_AGENT_POLICY_REFS` | one specific issue 120 comment anchor |
| 6 | `tools/llmtool/llmtool/worker_dispatch.py` | `_parse_policy`, inline literal in the `gw-agent` `decided_by == 'PM'` condition | `GW_AGENT_POLICY_REFS` | canonical repository issue 120 URL, duplicating `_GW_AGENT_PAUSED_REF` |
| 7 | `tools/llmtool/llmtool/test_triage_worker.py` | module-level `_AUTHORIZER` (read by `_grant`) | `TRIAGE_AUTHORIZER` | canonical repository issue 120 comment pattern |
| 8 | `tools/llmtool/llmtool/github_identity.py` | module-level `_GITHUB_LOGINS` (name taken from the guard key; the file was not read) | `GITHUB_LOGINS` | Owner login and AI login |

Not on the allowlist, but carrying an Owner value inside an included path, so it belongs on the same exit list:

- `tools/llmtool/scripts/d6_worktree_lifecycle.py` module-level `OWNER_APPROVED_DISCARD_RE` (read by `_parse_owner_approved_discard`). It is built from `OWNER_APPROVED_RETAIN_RELEASE_RE.pattern` and so inherits the canonical repository URL with no line of its own. The guard cannot see it, so it must change in the same step as entry 2.

The guard's `stale_entries` check fails when a literal is removed without its `ALLOWLIST` entry, so R2 must remove each entry together with its line. Entry 1 has no value to move, so it leaves the list only if the line changes or the guard rule changes (Q3).

## 5. Two approvals, kept separate

**A. Publishing the source discloses:**

- The code of every included path, including the design of the D6, review, dispatch and trust checks, such as `worker_dispatch._parse_policy`, `d6_worktree_lifecycle._load_trust` and `_read_trust_bytes`, and the receipt rules in `claude_bg_dispatch.py`.
- Any section 4 literal not yet removed: the canonical repository identity, specific issue and comment anchors, and the two GitHub logins. R2 exists so that this list is empty before approval A.
- Whatever history the export carries. Whether the export carries history is Q5. History would also disclose literals already removed from the tree.
- Any listed non-Python file that the guard does not scan (`.md`, `.js`, `.json`).

**B. npm publication adds on top of A:**

- A named, versioned artifact in a public registry under an account. `package.json` `name` and `version` are placeholders, and `private` is `true`, so publication needs an Owner change to the package metadata.
- Redistribution of third-party code: vendored PyYAML and its licence file (`vendor_yaml._select`).
- Code that runs on users' machines through `bin` (`bin/llmtool.js` `main` starts the user's Python on `python_bootstrap.py`).
- A generated manifest and integrity values (`artifact_manifest.manifest_digests`) that identify one exact artifact.
- Registry credentials and any provenance setting. Neither is handled by any file read here.

Approval A does not imply approval B. B requires A first, because the npm tree is a subset of the public source (section 1).

## 6. What a minimum public build needs that the canonical repository provides

Each item names the code that needs it. A public repository created from the export would not provide it unless the export or onboarding adds it.

1. **Build inputs.** `build_tree.build_tree` needs the `llmtool` and `scripts` directories. `vendor_yaml.vendor_yaml` needs a PyYAML archive and its sha256 from the release operator. The module-level `_VERSION` comment in `vendor_yaml.py` says the 6.x range is the one declared in `pyproject.toml`, which is not in the npm tree (Q2).
2. **A worker dispatch policy file.** `worker_dispatch._policy_path` looks for a per-user file (`_user_policy_path`), then `worker-dispatch.json` beside the package's parent directory, then inside the package, then the `sysconfig` data path. The npm tree ships none of them. `_installed_layout` is true only under purelib or platlib, so the npm `python/llmtool` layout counts as a source checkout. `_checkout_policy_path` therefore names `python/worker-dispatch.json`, which does not exist. The canonical repository supplies this file. A public build needs a neutral template or a per-user file (A13.4 note, section 6).
3. **Trusted repository configuration.** `worker_dispatch._build_reference_patterns` reads `repository_config()` (slug, dispatch issue, evidence PR). `d6_worktree_lifecycle._retain_release_re` reads the trust slug and `retain_release_issues`, through `_load_trust` and `_read_trust_bytes`. Those values describe the user's own repository. A public build must have them per user, not copied from the Owner.
4. **Approval anchors on the canonical repository.** Section 4 entries 2 to 7 and `OWNER_APPROVED_DISCARD_RE` accept only comments on canonical-repository issues 120, 289 and 529. A user of a public repository has no such issues, so those paths refuse until R2 lands.
5. **A Git checkout with `origin/main`.** `source_freshness.source_freshness` takes the repository root from `llmtool.__file__` (`parents[3]`). It runs `git rev-parse`, `git status` and `git merge-base`, and fetches `origin main` through `_fetch_origin_main` with `github_identity.ai_github_env`. `code_tree` runs `git ls-tree HEAD tools/llmtool/`. In the npm layout neither has a checkout, and `require_fresh_source` refuses unless `LLMTOOL_ALLOW_STALE_SOURCE` is set. The installed-mode design is in the A13 npm launcher note. A public repository would have its own `origin/main` and its own commit IDs, so an approved-install pin (`read_pin`) recorded against canonical commits would not match.
6. **The rule-JSON set in the code-tree digest.** `code_tree` includes every `tools/llmtool/*.json` blob (`_JSON_BLOB`). Which of those files the public source lists changes the digest that a public checkout computes (Q7).
7. **The guard itself.** `test_owner_literal_guard.py` is under `tests/`, which `build_tree` excludes. The owner-neutral half of the rule needs it to run on the public source. Its `test_production_python_has_no_new_owner_literal` asserts a non-empty `github_identity.ai_login()`, which is tied to entry 8 (A13.0 note, section 7).

## 7. Open questions

- **Q1.** Which module and directory hold the public-source list and the npm subset? Is it under `tools/llmtool/npm/`, beside `build_tree.py`, or at a neutral location the export can import without the npm directory?
- **Q2.** Does the public source include more than the npm tree? For example `tools/llmtool/llmtool.py`, `pyproject.toml`, `tests/`, the `npm/` helpers, docs, or the other `scripts/`. Each added kind needs its own owner-neutral check. The guard scans only `.py` under `llmtool`, `scripts` and `llmtool.py`.
- **Q3.** Should entry 1 (`_retain_release_re`) leave the exit list by narrowing the guard's `issues/(?:` rule, by reshaping the line, or by an explicit neutral-line label? The guard currently has no label for a non-Owner hit.
- **Q4.** Should `d6_worktree_lifecycle.py` be split, so that the Owner-only retain-release and discard paths stay outside the public source? Or should their patterns be made trust-built, like `_retain_release_re`?
- **Q5.** Is the export a tree snapshot or does it carry history? If it carries history, how are removed literals handled?
- **Q6.** Where does the canonical manifest from `artifact_manifest.build_manifest` sit in the package, and is it a listed path or generated only?
- **Q7.** Which `tools/llmtool/*.json` files, if any, are public-source paths? Which ship as neutral templates (`worker-dispatch.json`) and which become per-user files? Does `developer-routes.json` belong in this group? It was not read for this Task.
- **Q8.** The A13.4 note describes the helper-script lookup as `parents[1] / 'scripts'`. `build_tree._dest_relative_path` places the scripts at `python/llmtool/scripts/`. Do the two agree in the npm layout? The lookup code was not read for this Task.
- **Q9.** Does the guard pass on the base commit, so that the "UNKNOWN per file" row in section 3.1 can rely on it? This was not run for this note.
- **Q10.** Should the owner-neutral check extend to the non-`.py` listed files (`SKILL.md`, `llmtool.js`, `package.json`)? This note checked them by search only.

## 8. Non-claims

- No code, workflow, repository, registry or package action was taken or is authorised by this note.
- No test, guard run, build, pack, export or scan was run. Statements about guard results are about what the guard code does, not observed results.
- The repository name, licence, package name, credentials and publication GO remain Owner decisions.
