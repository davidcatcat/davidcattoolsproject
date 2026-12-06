# A13.6 Public source inclusion rule

Status: design note, proposal only. Docs only. No code, workflow, repository, registry or publication action is taken or described as authorised by this note.
Source inspection basis: Task source SHA `9ad33a6d80c086eacf58cce18dbb7c4f560a780e`; tracking #3182.
Scope: one rule that decides whether a repository path belongs in the public source, where that rule lives, how the current npm tree build measures against it, and what stays open. Code is named by file and function (or module-level constant), never by line. Owner-reserved decisions (repository name, licence, package name, credentials, publication GO) are not made here.
Related: [A13.0 Owner anchors](a13-0-owner-anchors-design.md), [A13.4 packaging resources](a13-4-packaging-resources-design.md), [A13 npm launcher](a13-npm-launcher-design.md). Those notes are linked, not restated.

Facts come only from the files read for this Task. A value or behaviour that those files do not show is marked UNKNOWN.

## 1. Problem

Two later steps must agree on which paths are public:

- the npm package tree, built today by `tools/llmtool/npm/build_tree.py` · `build_tree()` from its own module-level `ALLOWLIST_PATTERNS`;
- a future public source export, which has no definition yet.

If each keeps its own list, the export and the npm tarball can drift: a file could ship to npm without being in the public source, or the reverse. Issue #3182 asks for one definition both read.

## 2. The rule

**Rule.** A repository path is in the public source if and only if all of the following hold:

1. it matches an include entry in the single public-source declaration (section 3);
2. no directory segment of the path is an excluded directory name (`__pycache__`, `tests`, `build`, `dist`, or a name ending in `.egg-info`, the same set `build_tree.py` holds in `_EXCLUDED_DIR_NAMES` and `_EXCLUDED_DIR_SUFFIXES` and applies in `_is_excluded_dir()`);
3. it is a regular file, not a symlink and not a special file (as `build_tree.py` · `_collect_tree_files()` and `_read_regular_bytes()` already refuse).

Each include entry carries one of two tiers:

- `runtime`: shipped in the npm tree and in the public source;
- `source-only`: in the public source but not in the npm tree (for example the build helpers themselves).

The npm tree is then exactly the `runtime` tier, and the public source is both tiers. By construction every repository-derived file in the npm tree is also in the public source.

**The rule is path-only.** It does not inspect content, so the export and the npm build compute the same set from the same declaration with no judgement call. Content is a separate gate applied to that set: every included file must pass an owner-literal check with no allowlisted hit (sections 4 and 5). A path that matches the rule but fails the content gate blocks publication; it does not silently drop out of the set.

**Path mapping is not part of the rule.** `build_tree.py` · `_dest_relative_path()` relocates `scripts/` to `python/llmtool/scripts/` and everything else under `python/`. That mapping is npm packaging. The export keeps repository paths. Both still read the same include set.

### 2.1 Where the rule lives (proposal)

Recommendation: move the include entries, their tiers and the excluded directory names out of `build_tree.py` into one committed declaration under `tools/llmtool/` (file name and format open, section 9). `build_tree.py` · `_matches_allowlist()` and `_is_excluded_dir()` read it, and the future export reads the same file. The pattern matcher `build_tree.py` · `_match_segments()` (segment-wise `fnmatch`, with `**` matching zero or more segments) becomes the one shared matching function, so `**` cannot be interpreted differently by the two readers.

Alternative: keep `ALLOWLIST_PATTERNS` in `build_tree.py` and have the export import it. Fewer files, but the declaration then lives inside an npm-specific helper and has no place for the `source-only` tier.

A guard test should assert that the owner-literal guard's scan set covers every included file (section 4).

## 3. What the npm tree build includes on the base commit

Read from `tools/llmtool/npm/build_tree.py` · `build_tree()`, `_collect_tree_files()`, `ALLOWLIST_PATTERNS`, `_REQUIRED_FILES`; `tools/llmtool/npm/package.json` (`files`); `tools/llmtool/npm/vendor_yaml.py` · `vendor_yaml()`, `_select()`; `tools/llmtool/npm/python_bootstrap.py` · `_run()`; `tools/llmtool/npm/bin/llmtool.js` · `main()`.

`build_tree()` walks only the `llmtool` and `scripts` subdirectories of its source directory (the CLI help names `tools/llmtool`), skips excluded directory names, refuses symlinks and special files, and keeps files that match `ALLOWLIST_PATTERNS`. It requires `llmtool/__init__.py` and both helper scripts (`_REQUIRED_FILES`). The npm `package.json` `files` list names `bin`, `python_bootstrap.py` and `python`.

A file-by-file list of what `llmtool/**/*.py` matches needs a directory listing of `tools/llmtool/llmtool/`, which is outside this Task's read paths. The table therefore classifies by entry; the named modules are those that the read files name.

| npm tree entry | Source | Tier under the rule | Classification | Action needed |
| --- | --- | --- | --- | --- |
| `llmtool/**/*.py` | `build_tree.py` · `ALLOWLIST_PATTERNS` | runtime | Include, but **split**. The wildcard takes every module in the package, including Owner-workflow modules: `worker_dispatch.py` and `test_triage_worker.py` (Owner issue anchors, section 5), `github_identity.py` (Owner and AI logins). `test_triage_worker.py` is a production module, not a test; the `tests` directory exclusion does not drop it. A new module joins the public set automatically. | The literals in section 5 **move** to Owner anchors (A13.0). Whether Owner-workflow modules stay in the public core or move out of the wildcard is open (section 9). |
| `llmtool/skills/*/SKILL.md` | `build_tree.py` · `ALLOWLIST_PATTERNS` | runtime | **Undetermined.** Content not read for this Task. The owner-literal guard scans `.py` only (`test_owner_literal_guard.py` · `production_files()`), so no automated check covers these files. | A content check for Markdown, or a **neutral template** for any skill that carries Owner process. |
| `scripts/claude_bg_dispatch.py` | `build_tree.py` · `ALLOWLIST_PATTERNS`, `_REQUIRED_FILES` | runtime | Include. Scanned by the guard (it scans all of `scripts/`); it has no allowlist entry. Other content not read. | None known. |
| `scripts/d6_worktree_lifecycle.py` | `build_tree.py` · `ALLOWLIST_PATTERNS`, `_REQUIRED_FILES` | runtime | Include, with **replace**: two `RETAIN_RELEASE_REFS` allowlist entries (section 5). | Replace the literal per A13.0 section 3.2 (R1 or R3). |
| `bin/llmtool.js` | `package.json` `files`; repository path `tools/llmtool/npm/bin/llmtool.js` | runtime | Include. `main()` and `REFUSALS` hold fixed refusal text and no Owner value in the read text. Not covered by the guard (JavaScript). | Add to the declaration so the public source carries it. |
| `python_bootstrap.py` | `package.json` `files`; repository path `tools/llmtool/npm/python_bootstrap.py` | runtime | Include. `_run()` holds no Owner value. Outside the guard's scan dirs. | Add to the declaration. |
| `package.json` | npm package root | runtime | Include, as a **neutral template**: `name` is `llmtool-placeholder`, `version` is `0.0.0-placeholder`, `private` is `true`. | The final name and the `private` flag are Owner decisions; not changed here. |
| `python/_vendor/yaml/**` | `vendor_yaml.py` · `vendor_yaml()`, `_select()` | not a repository path | Third-party content written at release time from an operator-supplied PyYAML archive; `_select()` copies the archive licence file when present. | Not part of the public source. Its redistribution belongs to the npm approval (section 6.2). |
| Canonical artifact manifest | `artifact_manifest.py` · `build_manifest()`, `manifest_digests()` | generated | The launcher note says the release packs one. `package.json` `files` names no manifest file, so where it is packed is UNKNOWN. | Open (section 9). |

Paths the npm tree does **not** include today, measured against the rule:

| Path | Read from | Classification |
| --- | --- | --- |
| `npm/build_tree.py`, `npm/vendor_yaml.py` | the files themselves | `source-only`: needed to reproduce the npm tree from the public source. Neither holds an Owner value in the read text. |
| `worker-dispatch.json` | A13.4 note, section 3 | Needed at run time but holds the Owner's live policy. **Replace** with a neutral all-paused template (A13.4 section 6) before it can be in either tier. |
| `developer-routes.json` | A13.4 note, section 4 | Needed at run time. Content not read; A13.4 says no Owner account path, model or repository value may ship. **Replace or template**, open. |
| `llmtool.py` (top level) | `test_owner_literal_guard.py` · `_SCAN_FILES` | Scanned by the guard, not in the npm tree. Its role is UNKNOWN (not read). |
| other `scripts/*.py` | `test_owner_literal_guard.py` · `_SCAN_DIRS`; A13.0 F15 names `scripts/llmtool_monitor.py` | Not in the npm tree. Whether any belong in `source-only` is open. |
| `tests/` | `build_tree.py` · `_EXCLUDED_DIR_NAMES` | Excluded at any depth by the rule as written. Whether public source carries tests is open (section 9); if it does, the rule needs a `source-only` entry that overrides the `tests` exclusion for that root only. |
| `pyproject.toml` | named by `vendor_yaml.py` (`_VERSION` comment) and `launcher_python.py` (module docstring, `requires-python`) | Not read. Declares the PyYAML range and Python floor. Likely `source-only`; open. |

## 4. Where the content gate stands today

`test_owner_literal_guard.py` · `production_files()` scans every `.py` under `tools/llmtool/llmtool` and `tools/llmtool/scripts`, plus `tools/llmtool/llmtool.py`, skipping only `__pycache__`. `find_hits()` applies four static rules (home paths, a concrete GitHub `owner/name`, a fixed issue reference, a runner name) and one dynamic rule, the real AI login from `github_identity.ai_login()`.

Against the rule:

- For `.py` files the guard's scan set covers the `runtime` tier, because both start from the same two directories and the guard skips fewer directories.
- It does not cover `SKILL.md`, `bin/llmtool.js`, `python_bootstrap.py`, `package.json`, or any data file.
- A guard pass is not proof that a file is Owner-neutral. The rules do not match, for example, a bare issue number in a comment or docstring, or an Owner name that is not the AI login. Whether the included files hold such text is UNKNOWN.
- Whether the guard passes on the base commit was not observed; no test was run for this note.

## 5. Exit list for R2: allowlisted Owner literals inside the included paths

All eight entries of `test_owner_literal_guard.py` · `ALLOWLIST` (module-level constant) fall inside the npm tree: three files match `llmtool/**/*.py` and one is an explicit `scripts/` entry. None is in an excluded directory.

| # | File | Function or constant | Label | What the allowlisted line text shows |
| --- | --- | --- | --- | --- |
| 1 | `tools/llmtool/scripts/d6_worktree_lifecycle.py` | UNKNOWN (file not read) | `RETAIN_RELEASE_REFS` | a retain-release issue pattern built from `trust["slug"]` followed by an issue alternation |
| 2 | `tools/llmtool/scripts/d6_worktree_lifecycle.py` | UNKNOWN (file not read) | `RETAIN_RELEASE_REFS` | the canonical repository URL with the #289 / #529 issue alternation |
| 3 | `tools/llmtool/llmtool/worker_dispatch.py` | UNKNOWN (file not read) | `GW_AGENT_POLICY_REFS` | the canonical repository #120 issue URL |
| 4 | `tools/llmtool/llmtool/worker_dispatch.py` | UNKNOWN (file not read) | `GW_AGENT_POLICY_REFS` | the canonical repository URL prefix |
| 5 | `tools/llmtool/llmtool/worker_dispatch.py` | UNKNOWN (file not read) | `GW_AGENT_POLICY_REFS` | one specific comment anchor under #120 |
| 6 | `tools/llmtool/llmtool/worker_dispatch.py` | UNKNOWN (file not read) | `GW_AGENT_POLICY_REFS` | the #120 issue URL inside a boolean condition |
| 7 | `tools/llmtool/llmtool/test_triage_worker.py` | UNKNOWN (file not read) | `TRIAGE_AUTHORIZER` | a pattern accepting any comment under #120 |
| 8 | `tools/llmtool/llmtool/github_identity.py` | module-level `_GITHUB_LOGINS`, returned by `owner_login()` and `ai_login()` (A13.0 F14) | `GITHUB_LOGINS` | the Owner login and the AI login |

The function that holds entries 1 to 7 must be named by the R2 Task, which needs those three files in its read paths. A13.0 recommends where each value moves (A3 anchors file for 3 to 8; R1 or R3 for 1 and 2). Each entry must leave `ALLOWLIST` in the same change that removes its line, or `stale_entries()` fails the guard.

The public-source exit condition this note proposes: `ALLOWLIST` is empty, and the content gate covers every file the rule includes, including the non-`.py` entries in section 4.

## 6. Two approvals

These are separate Owner decisions. This note authorises neither.

### 6.1 What publishing the source discloses

- The full text of every included file: code, comments, docstrings, refusal texts and skill Markdown.
- Any Owner literal still present: the logins, the canonical repository slug in URLs, and the #120, #289 and #529 anchors (section 5), plus any text the guard does not detect (section 4).
- The project's internal process as encoded in included modules and skills: dispatch policy shape, review and D6 workflow, and any issue numbers in comments (whether such comments exist is UNKNOWN; the included modules were not all read).
- If the export carries Git history (open, section 9): every past version of every included path, including literals removed before the export. A snapshot export discloses only the tree at one commit.
- The licence under which all of the above is offered (Owner decision).

### 6.2 What npm publication adds on top

- A registry package name and version claim under an account the Owner controls (name, account and credentials are Owner-reserved; name availability must be verified separately).
- Flipping `package.json` `private` from `true`, and the dist-tag and version policy.
- Code that runs on users' machines: `bin/llmtool.js` · `main()` starts a user Python with `python_bootstrap.py`, which imports `llmtool.entrypoint`.
- Redistribution of third-party code: the vendored PyYAML package and its licence file (`vendor_yaml.py` · `_select()`).
- A release artifact whose bytes are fixed by the canonical manifest (`artifact_manifest.py` · `build_manifest()`, `manifest_digests()`); registry rules on removing a published version must be checked separately.
- Provenance, if used, links the artifact to a build identity.

Because the npm tree is the `runtime` tier of the same rule, npm publication discloses no repository file that the source publication does not, except generated and third-party content (manifest, vendored PyYAML).

## 7. What a minimum public build needs that only the canonical repository provides

| Need | Read from | Canonical repository today | Public repository |
| --- | --- | --- | --- |
| A repository boundary for the output check | `build_tree.py` · `_find_repo_root()`, `_validate_output_dir()` | finds `.git` and refuses output inside the repository | without `.git` the boundary falls back to the source directory; the check still runs but is narrower |
| A pinned PyYAML archive and its sha256 | `vendor_yaml.py` · `vendor_yaml()`, `main()` (`--sha256` is required) | supplied by the release operator; where the pinned digest is recorded is UNKNOWN | must obtain the archive and a published digest independently |
| The list of paths for the manifest | `artifact_manifest.py` · `build_manifest()` takes `relative_paths` from its caller | the caller is UNKNOWN (not read) | needs the same caller, ideally reading the rule's declaration |
| Neutral data files | A13.4 sections 3, 4 and 6 | live Owner policy and route configuration | needs shipped templates, not the live files |
| The real AI login for the guard's dynamic rule | `test_owner_literal_guard.py` · `test_production_python_has_no_new_owner_literal()` calls `github_identity.ai_login()` | the literal tuple | once the logins move (A13.0), the public CI has no Owner anchors file; A13.0 section 7 G2 proposes a committed fingerprint |
| Issue anchors #120, #289, #529 | section 5 | issues exist in the canonical repository | those issues do not exist there; the code paths that check them must take the values from configuration |
| A Git checkout with `origin` for source freshness | A13.4 section 7 | present | a fresh clone of a public repository has one, but `origin` would point at the public repository; whether its trust configuration accepts that is UNKNOWN |
| Tests and CI configuration | `build_tree.py` · `_EXCLUDED_DIR_NAMES` (tests excluded); A13.0 F18 (`ci_trust`) | tests and the Owner's CI configuration | not included by the rule as written; open |

## 8. Non-claims

- No code, build configuration, workflow, repository, registry or GitHub state was changed or inspected beyond the read files.
- No test, build, `npm pack`, export or guard run was performed for this note. Statements about what the build "includes" are read from the code, not observed output.
- Nothing here is authorised. Repository name, licence, package name, credentials and publication GO stay with the Owner.

## 9. Open questions

1. What file name and format should the single declaration have, and should `build_tree.py` read it or keep `ALLOWLIST_PATTERNS` as the declaration that the export imports?
2. Should `llmtool/**/*.py` stay a wildcard, or become an explicit module list so that a new module never becomes public by default?
3. Should Owner-workflow modules (for example `worker_dispatch.py`, `test_triage_worker.py`) be in the public core at all once their literals move, or be split into a private layer?
4. Do the `llmtool/skills/*/SKILL.md` files carry Owner process, and should the content gate be extended to Markdown, JavaScript and JSON?
5. Does the public source carry tests? If so, which, and under which tier, given that the rule excludes `tests` at any depth?
6. Is the export a snapshot or does it carry history?
7. Where is the canonical artifact manifest packed, given that `package.json` `files` names none, and which component supplies `build_manifest()` its path list?
8. Where is the pinned PyYAML archive digest recorded, so that a public build can reproduce `vendor_yaml()` input?
9. Which functions in `d6_worktree_lifecycle.py`, `worker_dispatch.py` and `test_triage_worker.py` hold the allowlisted lines (for the R2 Task, which needs those files in its read paths)?
10. Are `npm/build_tree.py`, `npm/vendor_yaml.py`, `pyproject.toml`, `llmtool.py` and the other `scripts/*.py` in the `source-only` tier?
11. Do `worker-dispatch.json` and `developer-routes.json` ship as templates in the `runtime` tier, or are they generated per user and so absent from both tiers (A13.4 open questions)?

## 10. Gates

- Exact-head documentation check.
- Formal review by a Reviewer of another model family.
