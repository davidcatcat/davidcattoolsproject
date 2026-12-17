# Design note: Test path profile and remaining repository literals (#2793)

Status: design note only (no code changes).

Markers used in this document:
- `[Read]` — fact directly observed in a file in `read_paths`, citing file and function/symbol.
- `[Reasoning]` — design inference, classification, option trade-off, or cut-up plan.
- `UNKNOWN` — detail not present in `read_paths` (for example, test files or callers outside `read_paths`).

---

## 1. Current `TestProfile` contract and why it cannot answer the remaining places

- `[Read]` (`tools/llmtool/llmtool/test_profile.py`: `TestProfile`, `TestProfileError`, `_RUNNER_KINDS`, `_DEFAULT_PROFILE`, `default_profile`):
  - `TestProfile` is an immutable value object holding `entries`: an ordered tuple of `(compiled_regex_pattern, kind)` pairs, where `kind` must be `'unittest'` or `'script'` (`_RUNNER_KINDS`).
  - Its only lookup method is `kind_for(relative_path: str) -> str | None`, which iterates `entries` in order and returns the `kind` of the first entry whose pattern `fullmatch`es `relative_path`, or `None`.
  - `default_profile()` returns `_DEFAULT_PROFILE`, which contains two entries in order:
    1. `r'tools/llmtool/tests/test_[A-Za-z0-9_]+\.py\Z'` → `'unittest'`
    2. `r'scripts/test_[A-Za-z0-9_]+\.py\Z'` → `'script'`
- `[Read]` (`tools/llmtool/tests/test_test_profile.py`, `tools/llmtool/tests/test_a13_custom_test_profile.py`, `tools/llmtool/tests/test_a13_test_profile_wiring.py`):
  - Existing tests pin `TestProfile` immutability, entry-order equality, `fullmatch` semantics, `TEST_PROFILE_INVALID` refusals, and `task_completion._registered_test` / `run_bounded_worktree_tests` reading `default_profile()`.
- `[Read]` (`tools/llmtool/llmtool/execution_mode.py`):
  - Explicitly notes that `TestProfile` runner kinds (`'unittest'`, `'script'`) are distinct from `EXECUTION_MODES` (`'local'`, `'github'`, `'remote'`).
- `[Reasoning]` **Why `kind_for(relative_path)` is insufficient:**
  - `TestProfile.kind_for` is a **path → kind** predicate. It can classify an already-known relative path, which is why completion, test run evidence, test request command admission, `remote_test_part5` admission, and `task_advance` admission already use it.
  - The remaining unwired places need **structural / inverse queries** that `kind_for` cannot answer:
    1. **Search folders:** Which directories hold tests when scanning for test files or resolving bare module names? (Today `read_scope_advice._test_search_paths` parses regex metacharacters out of `TestProfile.entries` as a workaround.)
    2. **Module name → repository path(s):** Given a bare module name such as `test_foo`, which file path(s) in the repository could correspond to it?
    3. **Path → module stem:** Given a test file path, what is its module stem (e.g. `test_foo`)?
    4. **Discovery root / `cwd`:** Which directory and `cwd` should `python3 -m unittest discover -s <dir> -p <file>` use?

---

## 2. Inventory of remaining literal test-path and test-folder places in `read_paths`

### 2.1 `tools/llmtool/llmtool/task_advance.py`

1. **Chat window Owner-acceptance rule** — `[Read]` (`task_advance.py`: `_owner_acceptance_required`, lines 590–635):
   - **What it checks:** Matches `tools/llmtool/llmtool/chat_tui[^/]*\.py`, `tools/llmtool/llmtool/tui_[^/]*\.py`, `tools/llmtool/tests/tui_pty_driver.py`, `tools/llmtool/tests/test_chat_tui[^/]*`, `tools/llmtool/tests/test_tui_[^/]*`.
   - **What it needs to know:** Whether a PR touches llmtool's own interactive chat/TUI files or TUI tests that require explicit Owner product acceptance.
   - **Classification:** `[Reasoning]` **Repository-specific rule** (Owner O3 #1943 policy for this repo's TUI). Must stay a repository literal or move to an llmtool-repo policy setting; never part of a general project `TestProfile`.

2. **Failing test dependencies** — `[Read]` (`task_advance.py`: `_failing_test_dependencies`, lines 1647–1677):
   - **What it checks:** Given `failing_modules`, constructs `path = f'tools/llmtool/tests/{module}.py'` to fetch the test file from GitHub and parses `llmtool.*` imports (`name.startswith('llmtool.')`).
   - **What it needs to know:** (a) Where a named failing `unittest` module's file lives (`module` → `path`), and (b) which source package prefix (`llmtool.`) counts as an internal dependency.
   - **Classification:** `[Reasoning]` (a) **General project test property** (module → path lookup); (b) **Repository-specific source-package rule** (`llmtool.` import filter, similar to `_in_source_package`).

3. **Paths tried for an admissible test module** — `[Read]` (`task_advance.py`: `_resolve_admissible_test_modules`, lines 1745–1770):
   - **What it checks:** Normalizes `tests/...` shorthand to `tools/llmtool/{item}`, and for a bare module name tries `[f'tools/llmtool/tests/{item}.py', f'scripts/{item}.py']` in `d6_root`.
   - **What it needs to know:** Ordered candidate repository paths for a bare module name (and whether legacy `tests/` shorthand is enabled for this repo).
   - **Classification:** `[Reasoning]` Candidate path generation from ordered test directories is a **general project test property**; the `tests/` → `tools/llmtool/tests/` shorthand is a **repository-specific compatibility rule**.

4. **Folders searched for a test module** — `[Read]` (`task_advance.py`: `_TEST_MODULE_SEARCH_DIRS` at line 2140, `_module_candidate_paths` at lines 2163–2179, used by `_resolve_bare_modules`, `_distinct_modules`, `_bare_module_unnameable`, `_module_in_write`, `_outside_read_files`):
   - **What it checks:** `_TEST_MODULE_SEARCH_DIRS = ('tools/llmtool/tests', 'scripts')`; `_module_candidate_paths` rewrites `tests/...` to `tools/llmtool/{path}` and builds `[f'{directory}/{stem}.py' for directory in _TEST_MODULE_SEARCH_DIRS]`.
   - **What it needs to know:** The ordered list of test search directories and candidate paths for a module stem.
   - **Classification:** `[Reasoning]` Ordered test search directories are a **general project test property**; the `tests/` → `tools/llmtool/tests/` prefix rewrite is a **repository-specific compatibility rule**.

5. **Path built from a requested module name** — `[Read]` (`task_advance.py`: `_TEST_MODULE_NAME` at lines 3775–3776, `_test_module_path` at lines 3779–3786, used by `_receipt_present_module_failed` at lines 3821–3853 and `_stale_base_remote_fail` at lines 3856–3900):
   - **What it checks:** Matches `r'(?:tools/llmtool/tests/)?(test_[A-Za-z0-9_]{1,100})(?:\.py)?\Z'` and builds `f'tools/llmtool/tests/{match.group(1)}.py'`.
   - **What it needs to know:** The primary `unittest` directory (or module → path resolver) to map a requested remote module name to its repository path.
   - **Classification:** `[Reasoning]` **General project test property** (mapping a `unittest` module name to its repository path).

6. **Helper files a carried change may hold** — `[Read]` (`task_advance.py`: `_CARRY_TEST_HELPERS` at lines 4873–4875, `_carry_test_file` at lines 4881–4892):
   - **What it checks:** `_CARRY_TEST_HELPERS` enumerates `tui_pty_driver.py`, `notification_fixture.py`, `review_trust_fixture.py` under `tools/llmtool/tests/`. `_carry_test_file(path)` accepts `re.fullmatch(r'(?:tools/llmtool/tests|scripts)/test_[^/]*\.py', path)` or `path in _CARRY_TEST_HELPERS`.
   - **What it needs to know:** (a) Whether `path` is a recognized test file, and (b) whether `path` is one of this repository's allowed non-`test_*` test helper fixtures.
   - **Classification:** `[Reasoning]` (a) Test-file recognition is a **general project test property** (`TestProfile.kind_for(path) is not None`); (b) `_CARRY_TEST_HELPERS` is a **repository-specific rule** (stays a repo literal or moves to a repo setting).

7. **Pattern kept for old importers** — `[Read]` (`task_advance.py`: `_PR_TEST_MODULE_PATH`, lines 8077–8078):
   - **What it checks:** `re.compile(r'tools/llmtool/tests/(test_[a-z0-9_]{1,80})\.py\Z')` with comment `"Retained for existing importers that still need the historical extractor."`
   - **What it needs to know:** Whether any external module still imports `_PR_TEST_MODULE_PATH` (`UNKNOWN` outside `read_paths`).
   - **Classification:** `[Reasoning]` **Repository-specific legacy compatibility constant**. Keep as-is until importers outside `read_paths` are audited and migrated.

8. **Other literals noted in `task_advance.py`** — `[Read]`:
   - `MAC_CI_PR_PATHS` (lines 639–642) lists `scripts/test_llmtool_monitor.py` and `scripts/test_llmtool_monitor_github_reads.py` (mirrors the Mac CI workflow trigger paths).
   - `_in_source_package(path)` (lines 2283–2290) uses `ci_failure_overlap._LLMTOOL_SOURCE_PREFIX`.
   - Already wired to `TestProfile`: `_admission_test_profile`, `_admission_test_module_stem`, `_pinned_test_modules_for_repo`, `_pr_changed_test_modules`, `_ci_rerun_pr_changed_test_stems`, `_declared_test_modules`.
   - **Classification:** `[Reasoning]` `MAC_CI_PR_PATHS` and `_in_source_package` are **repository-specific rules** and stay literals/repo settings.

### 2.2 `tools/llmtool/llmtool/task_submission_cli.py`

1. **Listing test paths of a remote Task** — `[Read]` (`task_submission_cli.py`: `_remote_task_test_paths`, lines 7214–7251):
   - **What it checks:**
     - When `task_contract.test_commands` is absent/empty, builds default commands `['python3', '-m', 'unittest', 'discover', '-s', 'tools/llmtool/tests', '-p', Path(path).name]` with `cwd='.'` for `read_paths` matching flat `tools/llmtool/tests/test_*.py`.
     - Validates every `test_commands` entry has `cwd == '.'` and `argv` of shape `['python'|'python3', '-m', 'unittest', 'discover', '-s', 'tools/llmtool/tests', '-p', 'test_[a-z0-9_]{1,80}.py']`, then reconstructs `'tools/llmtool/tests/' + argv[7]`.
     - Cross-checks against flat `tools/llmtool/tests/test_*.py` in `read_paths` and `remote_test._admitted_modules`.
   - **What it needs to know:** (a) Which directory/cwd `unittest discover` uses for remote-admissible tests, and (b) how to map between a `read_path` / discovery `-p` filename and a repository-relative test path.
   - **Classification:** `[Reasoning]` **General project test property** (unittest discovery root + path↔module mapping).

2. **Writing the Codex Developer prompt** — `[Read]` (`task_submission_cli.py`: `_codex_direct_prompt`, lines 9444–9516, specifically lines 9451–9460):
   - **What it checks:** When `task_contract.test_commands` is absent/empty, builds `['python3', '-m', 'unittest', 'discover', '-s', 'tools/llmtool/tests', '-p', Path(path).name]` with `cwd='.'` for `read_paths` matching flat `tools/llmtool/tests/test_*.py`.
   - **What it needs to know:** Which `read_paths` are `unittest` test files and what `-s <dir>` / `cwd` command runs each one.
   - **Classification:** `[Reasoning]` **General project test property** (unittest discovery root + `unittest` path selection).

### 2.3 Single places in the remaining four files

1. **`tools/llmtool/llmtool/ci_failure_overlap.py`** — `[Read]` (`_FIXTURE_CHECK_TEST_PREFIXES` at line 22, `_OWNER_GUARD_SOURCE_PREFIXES` at line 23, `_reads_changed` at lines 55–77):
   - **What it checks:** Hardcodes `'test_fixture_check'` (matching `test_*.py` under `('tools/llmtool/tests/', 'scripts/')`) and `'test_owner_literal_guard'` (matching `tools/llmtool/llmtool/` or `tools/llmtool/scripts/`).
   - **What it needs to know:** Whether a PR's changed paths overlap two specific self-dev CI checks (`test_fixture_check` and `test_owner_literal_guard`).
   - **Classification:** `[Reasoning]` **Repository-specific rule** (self-dev CI check names and paths). Stays a repository literal or moves to a repository CI-overlap setting.

2. **`tools/llmtool/llmtool/main_incident_store.py`** — `[Read]` (`_TEST_MODULE` at line 170, `_TEST_PATH` at line 171, `failing_test_module` at lines 342–360):
   - **What it checks:** `_TEST_PATH = re.compile(r'tools/llmtool/tests/(test_[a-z0-9_]{1,80})\.py')` extracts the module stem from a test path when recording/reading failing-test incidents.
   - **What it needs to know:** Given a test path, whether it is a `unittest` test path and what its module stem is.
   - **Classification:** `[Reasoning]` **General project test property** (test path → module stem extraction), though stored incident records for this repo must keep matching historical `tools/llmtool/tests/<stem>.py` values.

3. **`tools/llmtool/llmtool/spec_template.py`** — `[Read]` (`_code_writes` at lines 210–216, `_has_test_module` at lines 219–228):
   - **What it checks:** `_code_writes` excludes `tools/llmtool/tests/`. `_has_test_module` checks whether `reads` contains a flat `test_*.py` under `test_dirs = ['tools/llmtool/tests/']` (plus `'scripts/'` when all `code_writes` start with `'scripts/'`).
   - **What it needs to know:** (a) Which paths are test paths vs. code writes, and (b) which test directories satisfy the "spec reads at least one test module" check.
   - **Classification:** `[Reasoning]` **General project test property** (`TestProfile` / layout test classification and test directories); the `'scripts/'`-only conditional rule is a **repository-specific refinement** that can remain a repo-layout rule or default-layout behaviour.

4. **`tools/llmtool/scripts/spec_preflight.py`** — `[Read]` (`check_read_scope`, lines 436–519, specifically lines 463 and 468–479):
   - **What it checks:** Excludes `tools/llmtool/tests/` from `code_writes`; requires at least one flat `test_*.py` in `reads` under `["tools/llmtool/tests/"]` (plus `"scripts/"` when all `code_writes` start with `"scripts/"`).
   - **What it needs to know:** Same as `spec_template._has_test_module` above.
   - **Classification:** `[Reasoning]` **General project test property** for test classification/directories, with the `'scripts/'`-only conditional kept for default repo behaviour.

### 2.4 Other files in `read_paths` (already wired or auxiliary literals)

- `[Read]` `tools/llmtool/llmtool/task_completion.py` (`_test_profile_snapshot`, `_profile_kind`, `_classify_test_path`, `_eligible_registered_tests`): already wired to `test_profile.default_profile()`.
- `[Read]` `tools/llmtool/llmtool/executor_test_evidence.py` (`expected_remote_modules`): already wired to `default_profile()`. Still has `_TUI = re.compile(r'test_(chat_tui|tui_)[a-z0-9_]*')` (repo-specific TUI rule) and `_TEST_SHAPED = re.compile(r'test_[^/]*\.py')`.
- `[Read]` `tools/llmtool/llmtool/test_request_commands.py`: already wired to `default_profile()` for admission; `test_request_commands(task)` (lines 85–91) still hardcodes `cwd: 'tools/llmtool'` and `'-s', 'tests'` (and `_ENV_COMMANDS` installs `tools/llmtool/requirements-ci.txt` / `-e tools/llmtool`).
- `[Read]` `tools/llmtool/llmtool/remote_test_part5.py`: already wired to `default_profile()` for admission; `_DEFAULT_TESTS_PREFIX`, `_TESTS_DIR`, `_darwin_candidates`, and `_darwin_only_modules` handle this repo's Darwin-only `ci/mac-modules.txt` rule (repository-specific rule).
- `[Read]` `tools/llmtool/llmtool/read_scope_advice.py`: already wired to `default_profile()`, but `_test_search_paths` (lines 480–560+) parses regex metacharacters from `TestProfile.entries` to guess search directories, and `_is_test_path` retains legacy `'tests/'` / `'scripts/test_*.py'` behaviour when `_entries_are_default(entries)` is True.
- `[Read]` `tools/llmtool/llmtool/test_selection.py`: `_TEST_ROOT = "tools/llmtool/tests/"`, `_relative_path`, `_test_command` (`cwd = "tools/llmtool"`, `sys.path.insert(0, 'tests')`).

---

## 3. Options for what the profile or a sibling must answer

`[Reasoning]` Every general-project place in Section 2 needs some combination of three capabilities beyond `TestProfile.kind_for(path)`:
1. `search_dirs()` — ordered test directories in the repo.
2. `candidate_paths(module_name)` & `module_stem(path)` — bidirectional mapping between a bare module name (e.g. `test_foo`) and repository-relative paths.
3. `unittest_discovery()` — the discovery root (`-s <dir>`) and `cwd` for `python3 -m unittest discover`.

### Option A: Keep `TestProfile` as `(pattern, kind)` only and infer directories/paths by parsing regexes
- **What it changes:** No changes to `TestProfile` or `test_profile.py`. Callers reuse or extend `read_scope_advice._test_search_paths`-style regex parsing to extract directory prefixes and synthesize `<dir>/<module>.py`.
- **Risks:** Fragile and lossy. Regexes with alternations, character classes, flags, or nested paths cannot reliably invert to canonical `candidate_paths(module)` or `unittest discover -s <dir> -p <file>`. Non-trivial custom profiles either fail closed or silently miss files.

### Option B: Add a declarative `TestLayout` sibling alongside `TestProfile` (Recommended)
- **What it changes:**
  - Keep `TestProfile` (`entries`, `kind_for(relative_path)`) untouched as the immutable `(pattern, kind)` path classifier, preserving all existing contracts and pins.
  - Add an immutable, validated sibling `TestLayout` (with `default_layout()`, in `test_profile.py` or a new `test_layout.py`) holding explicit structural fields:
    - `search_dirs: tuple[str, ...]` — ordered test directories (default for this repo: `('tools/llmtool/tests', 'scripts')`).
    - `unittest_dirs: tuple[str, ...]` — ordered `unittest` directories (default: `('tools/llmtool/tests',)`) used for module → path resolution (`candidate_paths(stem, kind=...)`).
    - `unittest_discovery_root: str` and `unittest_discovery_cwd: str` — discovery `-s` argument and `cwd` (default: `'tools/llmtool/tests'` and `'.'`, or `'tests'` and `'tools/llmtool'` where legacy callers require it).
    - `module_stem(path, *, kind=None) -> str | None` — validated stem extraction for paths matching the profile.
  - Repository-specific rules (`_owner_acceptance_required`, `_CARRY_TEST_HELPERS`, `ci_failure_overlap` check names, `remote_test_part5` Darwin baseline, `MAC_CI_PR_PATHS`) stay outside `TestProfile`/`TestLayout` as explicit repository policy constants or settings.
- **Risks:** Adds a second configuration object alongside `TestProfile`, so project configuration must keep `TestProfile` and `TestLayout` consistent (mitigated by validating `TestLayout` directories against `TestProfile` at construction/load time, or deriving `default_layout()` alongside `default_profile()`).

### Option C: Eliminate bare module names and directory search; require full repository paths everywhere
- **What it changes:** Replace bare module names in `task_advance.py`, `remote_test`, `main_incident_store.py`, and `task_submission_cli.py` with full repository-relative paths, and remove directory-based discovery in `spec_template` / `spec_preflight`.
- **Risks:** High breaking-change cost across CLI flags (`--module`), persisted TaskStore records, incident store records, and existing tests. Not behaviour-neutral.

### Recommendation
`[Reasoning]` **Adopt Option B.** It cleanly separates:
- **Path classification** (`TestProfile.kind_for`),
- **Project test layout** (`TestLayout`: search dirs, module↔path resolution, discovery root), and
- **Repository-specific policy** (TUI acceptance, carry helpers, self-dev CI overlap, Darwin-only baseline).
Every step for this repository can be cut into small, behaviour-neutral pieces.

---

## 4. Behaviour-neutral implementation pieces (Option B)

`[Reasoning]` Each piece below preserves exact existing behaviour for `davidcattoolsproject` when `default_layout()` is active. Where a module's unit test file is outside `read_paths`, its name is marked `UNKNOWN`.

1. **Piece 1 — Introduce `TestLayout` and `default_layout()`**
   - **Files written:** `tools/llmtool/llmtool/test_profile.py` (or new `tools/llmtool/llmtool/test_layout.py`), plus new unit tests.
   - **Pinning tests:** `tools/llmtool/tests/test_test_profile.py`, `tools/llmtool/tests/test_a13_custom_test_profile.py` (pinning that `TestProfile` itself is unchanged).

2. **Piece 2 — Wire `read_scope_advice`, `spec_template`, and `spec_preflight` search dirs**
   - **Files written:** `tools/llmtool/llmtool/read_scope_advice.py`, `tools/llmtool/llmtool/spec_template.py`, `tools/llmtool/scripts/spec_preflight.py`.
   - **Pinning tests:** `tools/llmtool/tests/test_a13_read_scope_profile.py` (pins `read_scope_advice`); pinning tests for `spec_template.py` and `scripts/spec_preflight.py` are `UNKNOWN (not in read_paths)`.

3. **Piece 3 — Wire `task_advance.py` module search, candidate paths, and failing-test dependencies**
   - **Files written:** `tools/llmtool/llmtool/task_advance.py` (`_failing_test_dependencies`, `_resolve_admissible_test_modules`, `_TEST_MODULE_SEARCH_DIRS`, `_module_candidate_paths`, `_test_module_path`, `_carry_test_file`'s pattern check). Leave `_owner_acceptance_required`, `_CARRY_TEST_HELPERS`, `MAC_CI_PR_PATHS`, and `_PR_TEST_MODULE_PATH` unchanged as repo-specific / legacy constants.
   - **Pinning tests:** `UNKNOWN (not in read_paths)`.

4. **Piece 4 — Wire `task_submission_cli.py` remote Task test paths and Codex prompt**
   - **Files written:** `tools/llmtool/llmtool/task_submission_cli.py` (`_remote_task_test_paths`, `_codex_direct_prompt`).
   - **Pinning tests:** `UNKNOWN (not in read_paths)`.

5. **Piece 5 — Wire `main_incident_store.py` test path stem extraction**
   - **Files written:** `tools/llmtool/llmtool/main_incident_store.py` (`failing_test_module` / `_TEST_PATH`).
   - **Pinning tests:** `UNKNOWN (not in read_paths)`.

6. **Piece 6 — Leave or move repository-specific rules to repo policy (optional follow-up)**
   - **Files written (if moved to a repo setting):** `tools/llmtool/llmtool/ci_failure_overlap.py`, `tools/llmtool/llmtool/task_advance.py` (`_owner_acceptance_required`, `_CARRY_TEST_HELPERS`), `tools/llmtool/llmtool/remote_test_part5.py` (`_darwin_candidates`).
   - **Pinning tests:** `UNKNOWN (not in read_paths)`.

---

## 5. Open questions for the Advisor or Owner

1. **For the Advisor:** Should `TestLayout` live in `tools/llmtool/llmtool/test_profile.py` alongside `TestProfile` (or in a separate `test_layout.py`), and should `default_layout()` be validated at load time against `default_profile()` so custom project profiles cannot drift from their layout?
2. **For the Advisor:** For `task_advance._PR_TEST_MODULE_PATH`, are there any remaining importers outside `read_paths`, or can it be deprecated after Piece 3/5?
3. **For the Advisor / Owner:** Should repository-specific policy literals (`_owner_acceptance_required`, `_CARRY_TEST_HELPERS`, `ci_failure_overlap._reads_changed` check names) stay as explicit literals in llmtool or move into a per-repository policy file as part of multi-project support (#2793)?
