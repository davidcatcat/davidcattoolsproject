# Test user-directory isolation (#4629, #4630)

Status: design note, no code change. Source revision read:
`4b0029b16004b67d46a8f67eb3e2213f98cbef5c`.

Scope: why llmtool tests can create files in a real user home and the
options for containing them. This note is based on the listed source files
and Task brief; workflow files and other test modules were not read.

Code references name a file and a function. Values this note could not
settle from the code it read are marked UNKNOWN.

## 1. Observed leak and test layout

Issue #4630 records files and folders created in a real home on an EC2 test
host on 2026-12-19:

- `config.yaml` under the config folder;
- `arrival.lock`, `gw_probe_model.json` and `subpm-leases.json`;
- the `pm-runtime` and `merge-trains` folders.

Some test modules were fixed one by one after that run.

Many test modules set `HOME` to a temporary home but leave
`XDG_CONFIG_HOME` and `XDG_STATE_HOME` as the test runner has them. GitHub
hosted Ubuntu runners set `XDG_CONFIG_HOME` (Task brief), so a temporary
`HOME` alone does not contain code that resolves under that variable. A
temporary `HOME` also does not cover tests that write through an XDG path
even when the code also has a home fallback.

The suite has no shared test harness: there is no `tests/__init__.py` or
`conftest.py`, and the Linux and Mac workflows call `unittest discover`
directly (Task brief; workflow files not read). A guard that runs before
every test module would therefore need a workflow change, which needs an
Owner grant.

## 2. Where per-user folders are resolved

### 2.1 Config directory

`user_config_dir(env, home)` in
`tools/llmtool/llmtool/user_config_paths.py` is a pure function of an
explicit environment mapping and a home path. It reads only
`XDG_CONFIG_HOME` from `env`, not the process environment directly:

- unset: `<home>/.config/llmtool`;
- absolute string: `<XDG_CONFIG_HOME>/llmtool`;
- empty or relative string: raises `UserConfigDirError` with
  `CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE`.

Which callers pass the process environment to `user_config_dir` is UNKNOWN
from the files read.

### 2.2 State directory and D6 state

`user_state_dir(env, home)` in
`tools/llmtool/llmtool/user_state_paths.py` is likewise a pure function of
an explicit environment mapping and home path. It reads only
`XDG_STATE_HOME` from `env`:

- absent: `<home>/.local/state/llmtool`;
- absolute string: the value is returned unchanged (no `llmtool`
  subdirectory is appended);
- empty, relative or non-string value: raises `UserStateDirError` with
  `CODE_XDG_STATE_HOME_NOT_ABSOLUTE`.

`d6_state_paths(state_dir, project_key, task_id)` in the same module derives
the D6 report and retention paths under an explicitly supplied state
directory and reads no environment value. Which callers pass the process
environment to `user_state_dir` is UNKNOWN from the files read.

### 2.3 Folders beside the Task store root

`merge_train_store._directory_path(root)` and
`merge_train_store._open_directory(root)` in
`tools/llmtool/llmtool/merge_train_store.py` resolve the merge-train folder
to `<TaskStore root parent>/merge-trains`. When `root` is given they use it
directly. When `root` is None they call `task_store.default_root()` in
`tools/llmtool/llmtool/task_store.py`, which is not in the read paths, so
which environment values it reads is UNKNOWN.

`main_incident_store._directory_path(root)` and
`main_incident_store._open_directory(root)` in
`tools/llmtool/llmtool/main_incident_store.py` use the same shape and
resolve to `<TaskStore root parent>/main-incidents`, again using an explicit
`root` or `task_store.default_root()`. The environment read by
`task_store.default_root()` is UNKNOWN here.

### 2.4 PM runtime state

`tools/llmtool/llmtool/pm_runtime.py` falls back to
`Path.home() / '.local/state/llmtool/pm-runtime'` in:

- `current_binding`, `list_bindings`, `select_binding`,
  `create_dedicated_pm`, `PMRuntime.open` and `read_history`;
- `_session_state_root`, which is used by `transfer_lock`,
  `write_session_fence` and `read_session_fence`.

Each accepts an explicit `state_root` that overrides the fallback. The
fallback reads the process home through `Path.home()`; it does not read
`XDG_STATE_HOME` or `XDG_CONFIG_HOME`. Passing `environ` or `home` to
`current_binding`, `list_bindings`, `create_dedicated_pm` or `PMRuntime.open`
does not replace this fallback: without `state_root`, the process
`Path.home()` still applies.

`_deployment_setting_path(environ)` in the same module uses
`environ['HOME']` when `environ` is supplied and `HOME` is set, producing
`<home>/.config/llmtool/deployment.json`; otherwise it calls
`deployment_setting.default_path()` in `deployment_setting.py`, whose
environment inputs are UNKNOWN from the files read. `create_dedicated_pm`
and `PMRuntime.open` also pass `environ` and `HOME` to
`role_config.resolve_role` in `role_config.py` for account configuration;
the paths that function reads are outside the read paths and UNKNOWN.

### 2.5 What the read test modules show

`_PolicyMixin.setUp` in
`tools/llmtool/tests/test_remote_test_total_by_modules_3745.py` is the
complete pattern already used by one module: it creates one temporary root
with `state` and `config` subdirectories, patches `HOME`,
`XDG_STATE_HOME` and `XDG_CONFIG_HOME` with `mock.patch.dict`, and stops the
patch through `addCleanup`.

`SettingsTests.setUp` in
`tools/llmtool/tests/test_diagnostics_settings.py` gives weaker process
isolation: `patch.dict(os.environ, {})` adds no values and leaves existing
values in place, and it then removes only `XDG_CONFIG_HOME`; `HOME` and
`XDG_STATE_HOME` remain as the runner has them. Its tests mostly pass
explicit `home` and `environ` values to the functions under test, and one
test patches `Path.home`. `LocationTests` also passes explicit environment
mappings to `resolve_diagnostics_home`. The other test modules were not
read, so how many set `HOME` without setting the XDG values is UNKNOWN.

The functions that produced `arrival.lock`, `gw_probe_model.json` or
`subpm-leases.json` on the EC2 host are UNKNOWN from the files read; the
read paths do not include their modules. `pm-runtime` and `merge-trains`
match the folder names resolved in sections 2.3 and 2.4, but whether the
leaked instances came from those functions or from other callers is
UNKNOWN without the test run's trace.

## 3. Options

### Option 1: shared helper module, adopted module by module

**What.** Add a non-test helper module under `tools/llmtool/tests`, for
example `user_dir_isolation.py`. A test's `setUp` calls it to create one
temporary root with separate `home`, `config` and `state` subdirectories
and to point `HOME`, `XDG_CONFIG_HOME` and `XDG_STATE_HOME` at those
subdirectories for the test, restoring the previous values on cleanup. Give
the helper a filename that `unittest discover` will not collect as a test
module (the exact discover invocation is UNKNOWN because workflow files were
not read).

**Cost.** One new helper file, plus a small edit to each adopted module's
`setUp` and any import-path adjustment if the tests folder is not on the
module path. Adoption is incremental, so there is no big-bang change and no
production or workflow change. Modules not yet adopted remain exposed. Tests
that pass explicit `environ` and `home` arguments still need those
arguments to use the helper's paths if those arguments bypass the process
environment.

**Safety effect.** For an adopted module, code that reads `HOME`,
`XDG_CONFIG_HOME` or `XDG_STATE_HOME` from the process environment at test
time writes under the temporary root, and subprocesses that inherit the
patched environment do too. Restoring the environment prevents one module's
values from leaking into another test. Limits: the helper cannot stop writes
performed at module import before `setUp` runs, code that ignores these
variables, code that uses an explicit real path, or callers resolved through
`task_store.default_root()` whose environment inputs are UNKNOWN. A module
that forgets to call the helper is not protected. Production behavior is
unchanged.

### Option 2: source check test

**What.** Add a test that reads the source of every test module under
`tools/llmtool/tests` and fails when a module sets `HOME` without also
setting `XDG_CONFIG_HOME` and `XDG_STATE_HOME`. It would treat a call to the
shared helper as setting all three, so helper-adopted modules pass. Proposed
file: `tools/llmtool/tests/test_user_dir_isolation_guard.py`.

**Cost.** One new test module and a source scan over the test files on every
suite run; the scan time is UNKNOWN until measured. The matching rules need
maintenance as environment-setting patterns change, and can produce false
positives for safe wrappers or false negatives for dynamically built
environments. It needs no workflow change and no Owner grant, and changes
no production code. The check should only be added once remaining modules
are migrated, or it will fail on existing omissions.

**Safety effect.** This is a detective control, not a preventive one. It
does not stop a module from writing to the real home before the check runs.
In particular, `unittest discover` imports test modules before test bodies
run, so an import-time write has already happened before any test can fail.
It also catches only source patterns: a module that touches a user folder
without setting `HOME`, or sets only one XDG variable, may escape a simple
rule. Its value is preventing new regressions after module-by-module
migration.

### Option 3: workflow-started guard (needs Owner grant)

**What.** Start a guard from the Linux and Mac workflows before
`unittest discover` runs. The guard would create a temporary root, set
`HOME`, `XDG_CONFIG_HOME` and `XDG_STATE_HOME` under it, and fail closed if
the environment cannot be isolated. This needs a change under
`.github/workflows`, which requires an Owner grant. Exact workflow filenames
and steps are UNKNOWN because those files were not read. The guard could be
a small script under `tools/llmtool/tests` or workflow-level environment
setup.

**Cost.** Workflow edits in both the Linux and Mac workflows (filenames
UNKNOWN), possibly a new guard script, Owner approval, and cross-platform
review. It applies to all modules at once, so a setup mistake affects the
whole suite, and tests that expect runner-specific environment values may
need changes. Local `unittest discover` runs and other entry points would
not receive the guard. It changes CI/test configuration, not production
code.

**Safety effect.** This is the only option that acts before every test
module is imported and executed, including modules that never set `HOME`,
modules with import-time writes, and modules nobody has migrated. If both
workflows start it and it fails closed, it gives CI-wide containment. Limits:
local runs remain exposed, a test can overwrite the environment, and any
workflow or other runner path that bypasses the guard is unprotected.
Without the Owner grant it cannot be implemented in this Task's scope.

### Option 4: no shared change, fix modules as found

**What.** Keep module-local environment setup and fix test modules one at a
time as leaks are found, optionally copying the pattern from
`_PolicyMixin.setUp` in
`tools/llmtool/tests/test_remote_test_total_by_modules_3745.py`.

**Cost.** Lowest immediate cost: no new helper or check test, only edits to
individual test modules when a problem is reported. It has no Owner gate,
but repeats investigation and review for every module and does not establish
one pattern.

**Safety effect.** Each change is small and isolated, so the risk to
unrelated tests is low. It remains reactive: unknown leaking modules keep
writing to the real home until discovered, and new modules can repeat the
same omission. There is no enforcement or earlier warning; protection
depends on artifacts appearing on test hosts or CI logs.

## 4. Recommendation and later pieces

Recommend **option 1 now**, followed by **option 2 after migration**.
Option 1 is preventive for adopted modules, needs no Owner grant, and uses
the same all-three-variable pattern already proven in `_PolicyMixin.setUp`
in `tools/llmtool/tests/test_remote_test_total_by_modules_3745.py`.
Adopting it module by module keeps each change small
and testable. Add the source check test afterward to keep new modules from
reintroducing the gap. Treat **option 3** as a later, optional defense only
if the Owner grants workflow changes and wants protection before module
import; it is the only option that covers import-time writes and modules
that never set `HOME`. Do not rely on option 4 as the steady state.

### Piece 1: shared helper

Write a new helper, proposed path
`tools/llmtool/tests/user_dir_isolation.py`:

- create one temporary root with `home`, `config` and `state`
  subdirectories;
- patch `HOME`, `XDG_CONFIG_HOME` and `XDG_STATE_HOME` to those
  subdirectories and register cleanup that restores the original values;
- return the temporary paths so tests can pass the same paths as explicit
  arguments where an API does not read the process environment.

Keep the filename outside the `test_*.py` pattern so it is not collected as
a test module; whether the workflows' `unittest discover` invocation makes
this importable is UNKNOWN until those files are read. Add focused helper
tests (for example in the new test module below) that pin all three values
under the temporary root and their restoration after cleanup.

### Piece 2: migrate modules

Adopt the helper in test modules that set `HOME` without setting both XDG
values. Each migrated module writes only its own
`tools/llmtool/tests/test_*.py` file. The full list of files is UNKNOWN
because only two test modules were read. From the read set,
`test_diagnostics_settings.py` can adopt the helper to replace its partial
`XDG_CONFIG_HOME` removal; `test_remote_test_total_by_modules_3745.py`
already applies the equivalent setup and does not need to change unless it
is refactored to share the helper.

### Piece 3: source check test

Write a new test module, proposed path
`tools/llmtool/tests/test_user_dir_isolation_guard.py`. It reads the source
of every test module, treats a shared-helper call as setting all three
variables, and fails when a module sets `HOME` without setting
`XDG_CONFIG_HOME` and `XDG_STATE_HOME`. Add it after the migration so the
suite starts green, or use it to find remaining modules before enabling it.
It writes no production or workflow file.

### Piece 4 (conditional): workflow guard

Only with an Owner grant, write the Linux and Mac workflow files under
`.github/workflows` (exact filenames UNKNOWN; not read) to start the guard
before `unittest discover`, and write a guard script under
`tools/llmtool/tests` if the workflow cannot do the setup inline. This
piece is needed only if CI must isolate the environment before every module
import and for modules that do not set `HOME`; it writes no production
code.

## 5. UNKNOWN summary

- Which callers pass the process environment to `user_config_dir` and
  `user_state_dir`.
- Which environment values `task_store.default_root()` reads, so whether
  setting `HOME` and the XDG variables redirects `merge_train_store` and
  `main_incident_store` when no explicit root is passed.
- `deployment_setting.default_path()` behavior and the paths read by
  `role_config.resolve_role` for PM account configuration.
- Which functions wrote `arrival.lock`, `gw_probe_model.json` and
  `subpm-leases.json` on the EC2 host, and the exact writers of the leaked
  `config.yaml` and folder instances.
- The full list of test modules that set `HOME` without setting both XDG
  variables, and whether any module writes user files at import time.
- The workflow filenames, exact `unittest discover` invocation, and whether
  the tests folder is importable as a top-level module for a shared helper.
- What `XDG_CONFIG_HOME` and `XDG_STATE_HOME` values the Mac runner
  provides; only the GitHub hosted Ubuntu value is given in the Task brief.
- The cost of the source scan in option 2 and whether the Owner would grant
  a workflow change for option 3.
