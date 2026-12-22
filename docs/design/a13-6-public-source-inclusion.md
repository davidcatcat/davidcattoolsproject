# A13.6 Public-source inclusion

Status: design note, proposal only. Docs only. No code, workflow, repository or registry action was taken, and no test was run for this note. Nothing in this note is authorised: publishing the source and publishing to npm each need their own Owner decision (section 5).
Tracking: [#3182](https://github.com/davidcatcat/davidcattoolsproject/issues/3182). Base commit: `9ad33a6d`.
Scope: code is named by file and function (or module-level name), never by line. Facts come only from the files read for this note. Where no read source decides a point, it says UNKNOWN. Open points are questions in section 7, not decisions.

## 1. The rule

**A path is in the public source when all three conditions hold:**

1. **Included.** The path is selected by the npm tree build's inclusion list. That list is `tools/llmtool/npm/build_tree.py`: `ALLOWLIST_PATTERNS` matched by `_matches_allowlist`, walked by `_collect_tree_files`, which skips directories named in `_EXCLUDED_DIR_NAMES` (`__pycache__`, `tests`, `build`, `dist`) or ending in `_EXCLUDED_DIR_SUFFIXES` (`.egg-info`).
2. **Owner-neutral.** The owner-literal guard reports no hit for the path, and its exception list has no entry for the path. The guard is `tools/llmtool/tests/test_owner_literal_guard.py`: the hit rules are `_STATIC_RULES` plus the AI login, applied by `find_hits`, and the exception list is the `ALLOWLIST` dict, keyed by (repository-relative path, stripped line text).
3. **Not live state.** The path is not an Owner's live configuration or per-user state, for example the checkout `worker-dispatch.json` policy, `developer-routes.json`, `trust.json` or an approved-install pin. Where a build needs such a file, a neutral template takes its place (section 6).

**Where the rule lives.** Condition 1 lives only in `build_tree.py` (`ALLOWLIST_PATTERNS`, `_EXCLUDED_DIR_NAMES`, `_EXCLUDED_DIR_SUFFIXES`, `_matches_allowlist`, `_collect_tree_files`). Condition 2 lives only in `test_owner_literal_guard.py` (`_STATIC_RULES`, `find_hits`, `find_violations`, `ALLOWLIST`, `production_files`). If a source export reads the same two definitions and keeps no list of its own, the export and the npm tree agree by construction. Whether the export calls `build_tree.py` directly, or both move to one shared definition, is question Q1. The separate groups of this repository's parts and the inventory of third-party licences are in [A13.6 core and licences](a13-6-core-and-licences.md).

## 2. What the npm tree build includes on `9ad33a6d`

Sources: `build_tree.py` (`ALLOWLIST_PATTERNS`, `_collect_tree_files`, `_dest_relative_path`, `_REQUIRED_FILES`), `npm/package.json` (`files`), `npm/python_bootstrap.py` (`_run`), `npm/bin/llmtool.js` (`main`), `npm/vendor_yaml.py` (`vendor_yaml`, `_select`).

`build_tree.build_tree` copies the collected files to `python/<path>`, and `scripts/*` to `python/llmtool/scripts/<name>` (`_dest_relative_path`). It refuses if `llmtool/__init__.py` or either named script is missing (`_REQUIRED_FILES`). `package.json` `files` packs `bin`, `python_bootstrap.py` and `python`.

| Entry | Included by | Condition 2 (owner-neutral) | Classification |
| --- | --- | --- | --- |
| `llmtool/worker_dispatch.py` | `llmtool/**/*.py` | Fails: four `ALLOWLIST` keys (section 4, entries 3 to 6) | Must split: move the literals out (R2) |
| `llmtool/test_triage_worker.py` | `llmtool/**/*.py` | Fails: one key (entry 7) | Must split (R2) |
| `llmtool/github_identity.py` | `llmtool/**/*.py` | Fails: one key (entry 8) | Must split (R2) |
| Every other collected `.py` under `llmtool/` | `llmtool/**/*.py` | Satisfies, by the method in section 3 | In the public source |
| `scripts/d6_worktree_lifecycle.py` | named pattern | Fails: two keys (entries 1 and 2) | Must split (R2) |
| `scripts/claude_bg_dispatch.py` | named pattern | Satisfies, by the method in section 3 | In the public source |
| `llmtool/skills/*/SKILL.md` (five files on `9ad33a6d`: `analyze-log`, `context-pack`, `log-triage`, `review-diff`, `test-triage`) | `llmtool/skills/*/SKILL.md` | UNKNOWN: not Python, and no guard scans it (section 3.3) | Undecided by rule 2 (Q3) |
| `bin/llmtool.js` | `package.json` `files` | UNKNOWN: no guard scans it | Undecided by rule 2 (Q3) |
| `python_bootstrap.py` | `package.json` `files` | UNKNOWN: `.py`, but outside the guard's scan dirs (`production_files` scans only `llmtool`, `scripts` and `llmtool.py`) | Undecided by rule 2 (Q3) |
| `package.json` | npm package root | UNKNOWN: no guard scans it | Name and version are placeholders and `private` is `true`; a neutral release value must replace them before any npm publication (section 5.2) |
| `python/_vendor/yaml/...` | written by `vendor_yaml.vendor_yaml` from an operator-supplied PyYAML archive | Not repository source | Third-party, npm artifact only; not part of a source export (section 5.2) |
| Checkout `worker-dispatch.json`, `developer-routes.json` | Not collected: `ALLOWLIST_PATTERNS` names neither | n/a | Excluded by condition 3; needs a neutral template (section 6) |

The release helpers `build_tree.py` and `vendor_yaml.py` are not packed (`package.json` `files` does not name them). Whether a source export carries them is question Q2.

## 3. Condition 2 for the collected Python files: method and result

### 3.1 Method

Each step names the function or test that proves it.

1. **The guard scans every `.py` file the tree build collects.** `test_owner_literal_guard.production_files` takes `rglob('*.py')` under `tools/llmtool/llmtool` and `tools/llmtool/scripts` (plus `tools/llmtool/llmtool.py`), and skips only paths with a `__pycache__` part. `build_tree._collect_tree_files` collects `.py` files only through `llmtool/**/*.py` under `llmtool/` and the two named files under `scripts/`. It skips `__pycache__`, `tests`, `build`, `dist` and `*.egg-info` directories, a superset of the guard's skip, and it refuses symlinks. Every collected `.py` file is therefore in the guard's scanned set. `test_production_python_has_no_new_owner_literal` also asserts that `github_identity.py` and `scripts/d6_worktree_lifecycle.py` are scanned.
2. **The exception keys are exactly the failing set.** `test_production_python_has_no_new_owner_literal` asserts two things over the scanned files:
   - No violations: every hit's (path, stripped line) is an `ALLOWLIST` key (`find_violations`). So every file with a hit has a key.
   - No stale entries: every `ALLOWLIST` key matched a hit on a scanned line (`stale_entries`). So every keyed path has a hit.

   On a passing run, the paths with any hit and the paths named in `ALLOWLIST` keys are therefore the same set. `FindViolationsTest.test_allowlist_is_exact_per_path_and_text` and `FindViolationsTest.test_unmatched_allowlist_entry_is_stale` show that the match is exact per path and text, and that an unmatched key is reported as stale. Under condition 2, a scanned file fails if and only if its path appears in an `ALLOWLIST` key.
3. **The guard passed on the base commit.** On `9ad33a6d` the check `check (Linux 3.14)` reported success: <https://github.com/davidcatcat/davidcattoolsproject/actions/runs/47625557058/job/146009053835>. This is cited from the Task as evidence. The Developer did not run it, and this note did not open the job log.

### 3.2 Result on `9ad33a6d`

- `tools/llmtool/llmtool/` holds 316 `.py` files on `9ad33a6d`. The listing is posted at <https://github.com/davidcatcat/davidcattoolsproject/issues/3182#issuecomment-7455273760> and is cited from the Task.
- The paths that fail condition 2 are the four paths in the `ALLOWLIST` keys:
  - `tools/llmtool/llmtool/worker_dispatch.py`;
  - `tools/llmtool/llmtool/test_triage_worker.py`;
  - `tools/llmtool/llmtool/github_identity.py`;
  - `tools/llmtool/scripts/d6_worktree_lifecycle.py`.

  All four are collected by the build: the three package files sit directly under `llmtool/`, and the script is named in `ALLOWLIST_PATTERNS`.
- Every other collected `.py` file satisfies condition 2 on that commit. That is every collected file among the remaining 313 package files, plus `scripts/claude_bg_dispatch.py`. A package file below a `tests`, `build`, `dist`, `__pycache__` or `*.egg-info` directory is not collected and needs no classification. How many of the 316 sit below such a directory is not stated in the files read for this note.

### 3.3 What the method does not cover

These are left as they are; this note does not classify them.

- **Non-Python files the build copies.** The five `llmtool/skills/*/SKILL.md` files are copied by `ALLOWLIST_PATTERNS` but are not scanned by `production_files`. The same holds for the packed `bin/llmtool.js`, `python_bootstrap.py` and `package.json`. Condition 2 is UNKNOWN for them (Q3).
- **Anything no guard rule looks for.** `_STATIC_RULES` matches only home paths (`/Users/`, `/home/`), a literal `github.com` owner/name, an `issues/` reference followed by a digit or a `(?:` group, and runner names. `find_hits` adds the AI login. An Owner-specific value in any other form passes the guard and is not covered. Examples are a bare `#NNNN` issue reference in a comment or docstring, the Owner login in another spelling, a personal domain, or a project name.

UNKNOWN in this section is only where no read source decides.

## 4. Exit list for R2: owner literals the guard still allows inside included paths

Every `ALLOWLIST` entry on `9ad33a6d` falls inside an included path (section 3.2). Entries are listed in `ALLOWLIST` order, by file and the function or module-level name that holds the line. Literal values are described, not repeated.

| # | File | Holder (function or module-level name) | Guard label | What it holds |
| --- | --- | --- | --- | --- |
| 1 | `scripts/d6_worktree_lifecycle.py` | `_retain_release_re` | `RETAIN_RELEASE_REFS` | A pattern built from `trust["slug"]` and `trust["retain_release_issues"]`. The hit comes from the `issues/(?:` rule; the line holds no Owner value itself (Q4) |
| 2 | `scripts/d6_worktree_lifecycle.py` | module-level `OWNER_APPROVED_RETAIN_RELEASE_RE`, read by `_parse_owner_approved_retain_release` and `owner_approved_retain_release`; `OWNER_APPROVED_DISCARD_RE` (read by `_parse_owner_approved_discard`) is derived from its pattern | `RETAIN_RELEASE_REFS` | The Owner repository URL with the issue alternation 289 and 529 |
| 3 | `llmtool/worker_dispatch.py` | module-level `_GW_AGENT_PAUSED_REF`, read by `_parse_policy` | `GW_AGENT_POLICY_REFS` | The Owner repository URL for issue 120 |
| 4 | `llmtool/worker_dispatch.py` | module-level `_GW_AGENT_OWNER_REF` (first part), read by `_parse_policy` | `GW_AGENT_POLICY_REFS` | The Owner repository URL prefix |
| 5 | `llmtool/worker_dispatch.py` | module-level `_GW_AGENT_OWNER_REF` (second part) | `GW_AGENT_POLICY_REFS` | Issue 120 and one specific comment id |
| 6 | `llmtool/worker_dispatch.py` | `_parse_policy`, the inline evidence literal for the PM-paused `gw-agent` entry | `GW_AGENT_POLICY_REFS` | The Owner repository URL for issue 120 |
| 7 | `llmtool/test_triage_worker.py` | module-level `_AUTHORIZER`, read by `_grant` | `TRIAGE_AUTHORIZER` | A pattern for any comment under the Owner repository's issue 120 |
| 8 | `llmtool/github_identity.py` | module-level `_GITHUB_LOGINS`, read by `owner_login` and `ai_login` and, through them, by `github_identity` | `GITHUB_LOGINS` | The Owner GitHub login and the AI GitHub login |

Entry 8 is read from `github_identity.py`. `_GITHUB_LOGINS` is a module-level tuple. `owner_login()` returns its first element and `ai_login()` its second. `github_identity(home)` checks the pair against `_GITHUB_LOGIN_PATTERN` and that the two logins differ. `source_freshness._fetch_origin_main` uses the same module's `ai_github_env`, which reads no login.

Where each value should live instead is the subject of the A13.0 note (`docs/design/a13-0-owner-anchors-design.md`). This note does not decide it. Under the guard's own rule, an entry leaves `ALLOWLIST` in the same change that removes its line (`stale_entries`).

## 5. The two approvals

The two approvals are separate decisions. Neither is given by this note.

### 5.1 Publishing the source

This approval covers what becomes readable by anyone:

- the included paths of section 2, as they stand at the published commit;
- until R2 lands, the eight section 4 values: the Owner and AI GitHub logins, the Owner repository slug, issue numbers 120, 289 and 529, and one comment id under issue 120;
- whatever no guard rule looks for (section 3.3), including issue numbers and Owner context in comments and docstrings, and the contents of the `SKILL.md` files;
- the enforcement logic itself: dispatch policy parsing (`worker_dispatch._parse_policy`, `evaluate`), D6 lifecycle checks (`d6_worktree_lifecycle.py`), source freshness (`source_freshness.py`) and the trust file location read by the lifecycle script (`_read_trust_bytes`, `_load_trust`);
- the Git history, if a repository rather than a snapshot is published. Earlier commits may hold values that the current tree no longer holds. No history was read for this note (Q5).

### 5.2 Publishing to npm, on top of the source

- **A registry artifact under a package name.** `package.json` today has a placeholder `name` and `version` and `"private": true`, so a release value must replace them. Name availability and registry policy were not read for this note.
- **Redistribution of third-party code.** `vendor_yaml.vendor_yaml` writes the pure-Python `yaml` package and, when present, its license file (`_select`) under `python/_vendor`. A source export does not carry this.
- **Code that runs on users' machines.** `bin/llmtool.js` `main` selects a Python 3.9+ (`choosePython`, `qualifies`) and runs `python -I python_bootstrap.py`. `python_bootstrap._run` puts `python/` and `python/_vendor` first on `sys.path` and calls `llmtool.entrypoint.main`.
- **An artifact identity.** A canonical manifest with its digests (`artifact_manifest.build_manifest`, `manifest_digests`, `verify_manifest`; the integrity form is parsed by `npm_integrity.parse_npm_integrity`). The manifest proves only that the packed files are unchanged. It says nothing about Owner trust or task authorisation (A13 npm launcher note, section 7).
- **Install-time refusal texts the user sees.** `llmtool.js` `REFUSALS`, mirrored by `launcher_remediation._LINES`.

## 6. What a minimum public build needs that the canonical repository provides

1. **A checkout dispatch policy of its own.** In the source-checkout layout, `worker_dispatch.evaluate` reads the checkout policy (`_checkout_policy_path`, the `worker-dispatch.json` beside the package directory) on every call. This happens whenever the active path is the default path, even when `_policy_path` selected a per-user file (`_user_policy_path`).
   - A missing checkout policy refuses with `WORKER_POLICY_MISSING`.
   - A checkout policy that differs from the selected file refuses with `WORKER_POLICY_AMBIGUOUS`. Any other existing candidate from `_policy_candidates` that differs gets the same refusal.

   A public source checkout therefore needs its own checkout policy. A per-user file alone cannot supply it under the current code. Only an installed layout (`_installed_layout` true: the package directly under `purelib` or `platlib`) lets a valid per-user file decide alone.

   The canonical repository's policy cannot simply be copied. `_parse_policy` binds every `evidence` and `owner_assignment_ref` to patterns built from `repository_config()` (`_build_reference_patterns`: slug, dispatch issue, evidence PR). The `gw-agent` entry is also held to the literals in section 4, entries 3 to 6. A neutral all-paused template meets condition 3. The A13.4 note (section 6) records that such a template cannot satisfy `_parse_policy` before the user's repository configuration exists (Q6).

   **The npm tree hits the same rule.** In the packed tree the package sits at `python/llmtool/`. That is not under `purelib` or `platlib`, so `_installed_layout` returns false and the layout counts as a source checkout. `_checkout_policy_path` then names `python/worker-dispatch.json`, which `build_tree` does not write. Reading the code, the npm tree as built today refuses every dispatch with `WORKER_POLICY_MISSING`. This was not run (Q6).
2. **A route configuration.** Per the A13.4 note (section 4), `developer_routes/__init__.py` `load_route_config` reads `developer-routes.json` from a source-layout path and refuses with `ROUTE_CONFIG_UNAVAILABLE` or `ROUTE_CONFIG_INVALID` without it. `ALLOWLIST_PATTERNS` does not collect it. `developer_routes/__init__.py` was not read for this note.
3. **A Git checkout in the canonical layout with an `origin` `main`, or an approved-install pin.** `source_freshness.source_freshness` takes the repository root as the fourth parent of `llmtool.__file__`, so the package must sit at `<repo>/tools/llmtool/llmtool`. It then uses either:
   - the per-user pin (`read_pin`), or
   - `refs/remotes/origin/main` after `_fetch_origin_main`.

   `_fetch_origin_main` runs with `github_identity.ai_github_env`, which points Git at the AI-only `gh` credential configuration. `code_tree` reads `git ls-tree HEAD tools/llmtool/`. Without these, `require_fresh_source` refuses (for example `LLMTOOL_SOURCE_UNKNOWN`) unless `LLMTOOL_ALLOW_STALE_SOURCE=1` is set. That override is an emergency or test switch and is not a build answer.
4. **The two helper scripts at the expected place.** `build_tree._REQUIRED_FILES` requires `scripts/claude_bg_dispatch.py` and `scripts/d6_worktree_lifecycle.py`. The A13.4 note (section 5) records that `review_dispatch.py` and `high_debug.py` find them relative to the source layout.
5. **A pinned PyYAML archive and its sha256 for the npm build.** `vendor_yaml.vendor_yaml` takes these from the release operator. Neither the canonical repository nor a public one holds them as source.

The per-user `trust.json` (`d6_worktree_lifecycle._read_trust_bytes`), the approved-install pin (`source_freshness.pin_path`) and the AI `gh` configuration (`github_identity.ai_gh_config_dir`) are per-user in both cases. Neither repository provides them.

## 7. Open questions

- **Q1.** Should a source export call `build_tree._collect_tree_files` directly, or should condition 1 move into one shared definition that both read?
- **Q2.** Does a source export carry the npm packaging and release helpers (`npm/build_tree.py`, `npm/vendor_yaml.py`, `npm/python_bootstrap.py`, `npm/bin/llmtool.js`, `npm/package.json`)?
- **Q3.** How is condition 2 decided for files no guard scans (the `SKILL.md` files, `bin/llmtool.js`, `python_bootstrap.py`, `package.json`)? Should the guard's scan widen, or should a separate check cover them?
- **Q4.** Exit entry 1 (`_retain_release_re`) holds no Owner value but matches the `issues/(?:` rule. Should R2 refine the rule, reshape the line, or keep the entry with a label that says so?
- **Q5.** Does publication mean a snapshot or a repository with history? If history, what review covers values held only in earlier commits?
- **Q6.** What does a public checkout, and the npm tree, place at the checkout-policy path so that `worker_dispatch.evaluate` neither refuses nor carries Owner policy? Is that a generated all-paused file, or a code change to `_checkout_policy_path` / `_installed_layout` for the packed layout?
  **Answer:** Answered by the addendum of this note: the packed tree part merged in pull request 4559, and the per-user all-paused policy comes from the setup's user-config plan (`user_config_plan`, `policy_template.build_all_paused_policy`). A public source checkout still needs a checkout policy of its own, as the addendum says.
- **Q7.** Section 3.3 lists forms of Owner-specific data no guard rule looks for. Should R2 add rules for them before publication?

## 8. Non-claims

- No test, build, export, pack, install or publication was run for this note. The CI result in section 3.1 is cited evidence, not a run by the Developer.
- No module, guard, workflow, repository setting or registry entry was changed.
- Nothing here authorises publishing the source or publishing to npm. Strict production checks (dispatch policy, source freshness, route configuration, D6, the owner-literal guard) stay as they are.

## Addendum: the checkout policy in the packed tree and a public checkout (Q6)

### Re-check of section 6 item 1

The section 6 item 1 reading **holds** against the read code (`tools/llmtool/llmtool/worker_dispatch.py`, `tools/llmtool/llmtool/config.py`, `tools/llmtool/npm/build_tree.py`):

- **Checkout policy lookup and ambiguity:** `worker_dispatch.evaluate` delegates to `worker_dispatch.evaluate_for`, which resolves `(path, default_path)` via `worker_dispatch._selected_policy_paths` (using `worker_dispatch._policy_path` and `worker_dispatch._user_policy_path`). Whenever `path == default_path` (including when `_policy_path` selected a per-user file, or when `environ` selects a different home so `_selected_policy_paths` returns `(selected, selected)`), `evaluate_for` calls `worker_dispatch._checkout_policy_path`. Unless `worker_dispatch._installed_layout` returns true (`llmtool` directly under `sysconfig.get_path('purelib')` or `sysconfig.get_path('platlib')`), `_checkout_policy_path` returns `worker-dispatch.json` beside the `llmtool` package directory and `worker_dispatch._read_policy_file` reads it. A missing checkout policy raises `FileNotFoundError` and refuses with `WORKER_POLICY_MISSING`; a checkout policy or any other entry in `worker_dispatch._policy_candidates` that differs from the selected file refuses with `WORKER_POLICY_AMBIGUOUS`.
- **Packed tree behaviour:** `build_tree.build_tree` collects only `ALLOWLIST_PATTERNS` (`build_tree._matches_allowlist`, `build_tree._collect_tree_files`) and writes them under `python/llmtool/` (`build_tree._dest_relative_path`). It does not write `python/worker-dispatch.json`. Because `python/llmtool/` is not under `purelib` or `platlib`, `_installed_layout` returns false and `_checkout_policy_path` points to `python/worker-dispatch.json`, so `evaluate_for` refuses with `WORKER_POLICY_MISSING`.
- **Repository-config order and `gw-agent` detail:** Before reading any policy file, `evaluate_for` calls `worker_dispatch._build_reference_patterns` on `worker_dispatch._dispatch_repository` (which calls `config.repository_config` when no project is selected, or `worker_dispatch._own_repository_config` otherwise). If the user's trust/repository configuration is missing or invalid, `evaluate_for` refuses with `WORKER_REPOSITORY_CONFIG_INVALID` before `WORKER_POLICY_MISSING` is reached. In `worker_dispatch._parse_policy`, every worker entry requires `decided_by` to be `'Owner'` (except `gw-agent` when `PAUSED` by `'PM'` with `_GW_AGENT_PAUSED_REF`) and `evidence` to match `policy_evidence_ref` from `_build_reference_patterns`. Notably, `_parse_policy` also admits a `PAUSED` `gw-agent` entry with `decided_by` `'Owner'` and `evidence` matching `policy_evidence_ref` (`is_repository_paused`), so a `PAUSED` `gw-agent` entry does not require the hardcoded `_GW_AGENT_PAUSED_REF` literal; however, an `ALLOWED` `gw-agent` entry still requires `_GW_AGENT_OWNER_REF`.

### Options for Q6

All options keep `worker-dispatch.json` as the sole source of dispatch authority and keep missing or invalid policy refusals (`WORKER_POLICY_MISSING`, `WORKER_POLICY_INVALID`, `WORKER_POLICY_AMBIGUOUS`, `WORKER_REPOSITORY_CONFIG_INVALID`) intact without silent defaults.

1. **Option 1: The build writes a neutral policy file** (`build_tree.build_tree` writes a static all-`PAUSED` `python/worker-dispatch.json`, and a public checkout carries a static all-`PAUSED` `tools/llmtool/worker-dispatch.json`).
   - **Can a neutral file pass `_parse_policy` without any Owner value?** **No.** `_parse_policy` requires every worker's `evidence` to match `policy_evidence_ref` built from `config.repository_config` (`slug`, `dispatch_issue`, `dispatch_evidence_pr`), or for `gw-agent` the hardcoded `_GW_AGENT_PAUSED_REF` / `_GW_AGENT_OWNER_REF` literals. A static neutral file cannot match an arbitrary user's `repository_config` without either embedding Owner literals or weakening `_parse_policy`. Even if a user later wrote a valid per-user policy at `_user_policy_path`, `evaluate_for` would refuse with `WORKER_POLICY_AMBIGUOUS` because the per-user file would differ from the static checkout file.
   - **Cost:** Low to emit a static file in `build_tree`, but unworkable without either weakening `_parse_policy` (disallowed) or mutating the packed tree per user (which breaks read-only installs and manifest verification).
   - **Security effect:** Does not weaken refusals if `_parse_policy` stays strict, because the static file is rejected as `WORKER_POLICY_INVALID` (or `WORKER_REPOSITORY_CONFIG_INVALID` before trust exists) and blocks per-user decisions via `WORKER_POLICY_AMBIGUOUS`.

2. **Option 2: The packed layout is recognised as installed so a per-user policy decides alone** (`worker_dispatch._installed_layout` positively recognises the packed npm layout in addition to `purelib` and `platlib`, so `worker_dispatch._checkout_policy_path` returns `None` in the packed tree).
   - **Can a neutral file pass `_parse_policy` without any Owner value?** **No static neutral file is shipped.** Instead, `evaluate_for` reads `_user_policy_path` alone (provided no other candidate in `_policy_candidates` exists and differs). A user-authored or generated all-`PAUSED` per-user file **can** pass `_parse_policy` without any Owner value once `config.repository_config` exists, using the user's own `policy_evidence_ref` (including `gw-agent` as `PAUSED` via `is_repository_paused`, though `gw-agent` `ALLOWED` still requires `_GW_AGENT_OWNER_REF`).
   - **Cost:** Small, localized change in `worker_dispatch._installed_layout`. By itself, it solves only the packed tree: `_user_policy_path` still refuses `WORKER_POLICY_MISSING` until created, and a public source checkout still has `_installed_layout` false and still requires its own checkout `worker-dispatch.json`. Whether the packed tree already carries a distinct bootstrap or manifest marker for `_installed_layout` to check is **UNKNOWN** from the files read for this addendum.
   - **Security effect:** Preserves fail-closed refusals (`WORKER_POLICY_MISSING` if no per-user policy exists, `WORKER_POLICY_INVALID` if malformed, `WORKER_POLICY_AMBIGUOUS` if multiple candidates disagree). Requires positive identification of the packed layout (not a loose directory-name check) so a broken source checkout is never misclassified as installed.

3. **Option 3: A user-level policy written by the setup's user-config step** (after `config.repository_config` / trust is configured, setup writes an all-`PAUSED` `worker-dispatch.json` at `_user_policy_path`, and for a public source checkout the user writes or generates a local checkout `worker-dispatch.json`).
   - **Can a neutral file pass `_parse_policy` without any Owner value?** **Yes, once `config.repository_config` exists** (and **no** before it exists). Setup can populate `evidence` from the user's `repository_config` (`slug`, `dispatch_issue`, `dispatch_evidence_pr`) so every worker—including `gw-agent` in `PAUSED` state via `is_repository_paused`—passes `_parse_policy` with no Owner value. (`gw-agent` `ALLOWED` remains gated on `_GW_AGENT_OWNER_REF` unless `_parse_policy` is changed separately.)
   - **Cost:** Medium; requires adding policy materialization to the setup's user-config flow. How the setup flow is currently structured is **UNKNOWN** because its modules were not in the read set. Without Option 2, Option 3 alone does not unblock the packed tree, because `_checkout_policy_path` still demands `python/worker-dispatch.json`.
   - **Security effect:** Preserves all refusals and starts every worker as `PAUSED` until the user explicitly enables one. Keeps Owner values out of both the packed tree and public source.

### Recommendation

Adopt **Option 2 for the packed tree, paired with Option 3 for user onboarding** (and for a public source checkout, user-local policy generation under Option 3 after `config.repository_config` is set). Option 1 cannot pass `_parse_policy` without Owner values or weakening validation, while Option 2 and Option 3 complement each other: Option 2 removes the impossible `python/worker-dispatch.json` requirement in the packed tree without weakening source-checkout checks, and Option 3 gives a new user a valid all-`PAUSED` per-user policy once their repository trust is configured.

**Smallest first code piece:** Update `worker_dispatch._installed_layout` in `tools/llmtool/llmtool/worker_dispatch.py` to positively recognise the packed npm layout (in addition to `purelib` and `platlib`) so `worker_dispatch._checkout_policy_path` returns `None` for the packed tree while `worker_dispatch.evaluate_for` continues to enforce `WORKER_POLICY_MISSING`, `WORKER_POLICY_INVALID`, and `WORKER_POLICY_AMBIGUOUS` on `_user_policy_path`.
