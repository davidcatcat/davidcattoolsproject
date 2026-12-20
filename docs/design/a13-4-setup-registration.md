# A13.4 Setup Project Registration

Status: decision-options note for issue 4640 (`setup` project registration and `SETUP_PLAN_READER_NOT_SCOPED`). Option A was adopted (relayed on issue 4640) and implemented by pull request 4651 (merge `ae919230`): on main, `setup_plan` now builds the registration plan through readers scoped to the setup's home and environment, and no reader is made and no program started when no registration is requested; `SETUP_PLAN_READER_NOT_SCOPED` is no longer raised (the name stays exported for callers). The sections below keep the analysis as written against the older source SHA they name. The clean-machine registration run is still to be shown and needs a real GitHub repository and a signed-in `gh` on the test host, which the user does (signing in is never done by the guide or by setup). Source inspection basis: Task source SHA `4f978ab2a8cf227f963b3874cd07dfab9099890f`.

Read set: `docs/design/a13-4-providers-models-roles.md`, `docs/design/a13-4-setup-registration.md` (created by this Task), `docs/design/a13-4-setup-status.md`, `tools/llmtool/llmtool/project_observers.py`, `tools/llmtool/llmtool/project_register_plan.py`, `tools/llmtool/llmtool/setup_cli.py`, and `tools/llmtool/llmtool/setup_plan.py`. Code references name file and function only, without line anchors. Facts not shown by the read files are marked **UNKNOWN**.

## 1. Current behaviour

`tools/llmtool/llmtool/setup_cli.py` (`add_setup_parser`, `run_setup`) accepts `--project` and `--project-config` for `llmtool setup --plan` and `llmtool setup --apply --plan-digest`, builds `setup_plan.Registration(project, project_config)`, and passes it to `tools/llmtool/llmtool/setup_plan.py` (`build_setup_plan`).

`build_setup_plan` runs `doctor.readiness` and plans three steps in `STEPS` order (`data_directories`, `user_config`, `project_register`), computing `_combined_digest` as a SHA-256 over the compact, key-sorted JSON of each step's `name`, `digest`, and `refusal`. When `registration` is `None`, `_project_register_step` returns `SetupStep` with state `not_requested`. When `registration` is supplied, `_project_register_step` calls `tools/llmtool/llmtool/project_register_plan.py` (`build_register_plan`) with:

- `readers = _UnscopedReaders()`, whose `make_git_reader`, `make_origin_urls_reader`, `make_repository_reader`, and `make_github_user_reader` all point to `_UnscopedReaders.refuse`;
- `verify_legacy_repository = readers.refuse`;
- `check_ref_format = readers.refuse`.

`_UnscopedReaders.refuse` sets `self.reached = True` and raises `TrustError(SETUP_PLAN_READER_NOT_SCOPED)`. After `build_register_plan` returns or raises `_REGISTER_ERRORS`, `_project_register_step` checks `if readers.reached:` and sets `refusal = SETUP_PLAN_READER_NOT_SCOPED`. Because any valid project configuration reaches `_check_ref_format` (which calls `check_ref_format`) and then `make_repository_reader`, `make_git_reader`, `make_origin_urls_reader`, and `make_github_user_reader` inside `build_register_plan`, any valid project configuration refuses in `_project_register_step` with `SETUP_PLAN_READER_NOT_SCOPED`. Whenever any step has state `refused`, `SetupPlan.appliable` returns `False`, so `setup --plan` exits `1` and `setup_cli._apply_confirmed_plan` refuses with `SETUP_CLI_PLAN_NOT_APPLIABLE` before `_apply_step` can call `project_register_commit.commit_register_plan`.

By contrast, the separate command `llmtool project register --plan` calls `project_register_plan.build_register_plan` with its defaults (`readers=project_observers`, `check_ref_format=_git_check_ref_format`, `verify_legacy_repository=trust.verify_repository`). In `tools/llmtool/llmtool/project_register_plan.py`, `build_register_plan` checks the project key and collisions, reads and parses the explicit config file, reads the registry, validates the draft trust document (`validate_project_trust`, `_config_outside_roots`), runs `_check_ref_format` (`_git_check_ref_format`), observes root device/inode (`observe_root_identity`), observes repository identity (`_observed_repository_identity` via `make_repository_reader`), checks uniqueness and legacy separation (`_check_uniqueness`, `_legacy_checks`), and runs `verify_project_mutation_preflight` via `_recording_readers` (Git repository checks, origin fetch/push URLs, fresh repository observation, and authenticated GitHub user). `project_register_plan._digest` binds the command name, project key, config SHA-256, proposed trust document, registry SHA-256, and all observed values.

In `tools/llmtool/llmtool/project_observers.py`, the real readers are:

- `make_git_reader` and `make_origin_urls_reader`: run allowlisted read-only `git` queries (`rev-parse --show-toplevel`, `rev-parse --path-format=absolute --git-common-dir`, `rev-parse --absolute-git-dir`, `remote get-url --all origin`, `remote get-url --push --all origin`) via `_git_output` and `_run_text` with `_git_env()` (`HOME=/dev/null`, `PATH=/usr/bin:/bin`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_TERMINAL_PROMPT=0`), `shell=False`, `stdin=DEVNULL`, `stderr=DEVNULL`, and a 10-second timeout.
- `make_repository_reader` and `make_github_user_reader`: run read-only `gh api --hostname github.com --method GET` calls (`repos/<slug>` and `user`) via `_github_object`, `_trusted_gh` (resolving `gh` from `tools["gh_path"]` or `task_completion._GH_PATH`), and `_own_verified_env` (calling `ai_github_exec.verified_ai_env(base_env=base_env, home=home, runner=login_runner)` under `_VERIFY_LOCK` and clearing the helper cache before and after). Both `make_repository_reader` and `make_github_user_reader` already accept `base_env` and `home` keyword arguments, which default to `None` when `project_observers` is passed directly to `build_register_plan`.

Because `setup_plan._project_register_step` uses `_UnscopedReaders` and refuses with `SETUP_PLAN_READER_NOT_SCOPED`, the fourth clean-machine run (2026-12-19) recorded steps 4 and 6b of the clean-machine guide as not run. The exact wording of steps 4 and 6b of `docs/guides/a13-4-clean-machine-check.md`, the internals of `setup_guided.run_guided_setup`, `project_register_commit.commit_register_plan`, `ai_github_exec.verified_ai_env`, `trust.verify_repository`, `doctor.readiness`, and the exact CLI flags of `llmtool project register` apply are **UNKNOWN** from the read files. Real registration also requires a real GitHub repository and a signed-in `gh`, and signing in on a host is done only by the Owner.

## 2. Options

### Option A: `setup` passes home-scoped real readers to the registration plan

**Change:** Update `tools/llmtool/llmtool/setup_plan.py` (`build_setup_plan`, `_project_register_step`) to pass `environ` as well as `home` into `_project_register_step`, and replace `_UnscopedReaders` with real readers scoped to `(base_env=environ, home=home)`:

- `make_git_reader` and `make_origin_urls_reader` from `project_observers` (already isolated to `canonical_root` with `_git_env()`);
- `make_repository_reader` and `make_github_user_reader` wrapping `project_observers.make_repository_reader` and `project_observers.make_github_user_reader` with `base_env=environ, home=home`;
- `check_ref_format` using `project_register_plan._git_check_ref_format` (or `None` default) and `verify_legacy_repository` using `trust.verify_repository` (or `None` default).

When `--project` and `--project-config` are omitted (`registration is None`), `_project_register_step` remains `not_requested` and runs no readers.

**Cost:** Low to moderate. The change is localized to `setup_plan.py` and its tests; `project_observers.make_repository_reader` and `project_observers.make_github_user_reader` already accept `base_env` and `home`. At runtime, `setup --plan` and `setup --apply` with `--project` execute `git` and `gh` subprocesses and require a real GitHub repository and signed-in `gh` during planning.

**Security effect:**

- *Programs run:* Read-only `git` (`_git_check_ref_format`, `make_git_reader`, `make_origin_urls_reader`) with `-c core.hooksPath=/dev/null` and `_git_env()`; `gh` resolved only from trusted `tools["gh_path"]` or `task_completion._GH_PATH`, run with `shell=False`, `stdin=DEVNULL`, `stderr=DEVNULL`, bounded timeouts, and `ai_github_exec.verified_ai_env(base_env=environ, home=home)`. What `trust.verify_repository` and `ai_github_exec.verified_ai_env` run internally is **UNKNOWN** from the read files.
- *Network reads:* Read-only GitHub API `GET` requests (`repos/<slug>` and `user`) via `gh api --hostname github.com` when registration is requested; none when `registration is None`.
- *Digest binding:* `project_register_plan._digest` binds the command, project key, config SHA-256, proposed trust document, registry SHA-256, and all observed Git, origin URL, stat, repository, and GitHub user values; `setup_plan._combined_digest` binds that `plan_digest` into `SetupPlan.digest`.
- *Token and sign-in content:* `project_observers` readers do not read, print, persist, or include in errors any token or sign-in content; login verification stays inside `ai_github_exec.verified_ai_env` (whose internals are **UNKNOWN** here).

### Option B: `setup` drops its project step and the guide uses `llmtool project register`

**Change:** Remove `PROJECT_REGISTER_STEP`, `Registration`, `_UnscopedReaders`, `_project_register_step`, and `SETUP_PLAN_READER_NOT_SCOPED` from `tools/llmtool/llmtool/setup_plan.py` (`STEPS` becomes `(DATA_DIRECTORIES_STEP, USER_CONFIG_STEP)`), remove `--project`, `--project-config`, and the `PROJECT_REGISTER_STEP` branch from `tools/llmtool/llmtool/setup_cli.py` (`add_setup_parser`, `run_setup`, `_apply_step`), and update guided setup if it references registration (**UNKNOWN** from read files). Update the clean-machine check guide and install guide so `setup` handles data directories and user configuration only, and project registration is run via `llmtool project register --plan` and its apply command.

**Cost:** Moderate. Simplifies `setup_plan.py` and `setup_cli.py`, but removes an already-merged CLI interface (`--project`, `--project-config`), requires updating setup tests and guide documentation, and splits onboarding into two separate plan/apply commands (`llmtool setup` then `llmtool project register`).

**Security effect:**

- *Programs run:* `llmtool setup --plan` and `--apply` run no `git` and no `gh` (`doctor.readiness` internals are **UNKNOWN**). `llmtool project register --plan` runs `git` and `gh` via `project_register_plan.build_register_plan` and `project_observers` as in Option A.
- *Network reads:* Zero network reads in `setup`; read-only GitHub API `GET` (`repos/<slug>` and `user`) only when `llmtool project register --plan` runs.
- *Digest binding:* `setup_plan._combined_digest` binds only `data_directories` and `user_config`. `project_register_plan._digest` independently binds all registration observations; no single digest spans both setup and registration.
- *Token and sign-in content:* `setup` never invokes `gh` or touches GitHub auth; `llmtool project register --plan` uses `project_observers` and reads no token or sign-in content into output, errors, or digests.

### Option C: `setup` plans registration as a separate plan outside the combined digest

**Change:** Keep `--project` and `--project-config` in `tools/llmtool/llmtool/setup_cli.py`, but exclude `project_register` from `setup_plan._combined_digest` and `SetupPlan.appliable` (in `tools/llmtool/llmtool/setup_plan.py`), returning registration as a separate plan/digest alongside `SetupPlan` using home-scoped real readers as in Option A, and confirming its own digest before `setup_cli._apply_step` calls `project_register_commit.commit_register_plan`.

**Cost:** Highest. Requires changing `SetupPlan`, `_combined_digest`, `setup_cli._plan_json`, `setup_cli._format_text`, and `setup_cli._apply_confirmed_plan` (for example, adding a second digest confirmation flag or separate apply handling) in addition to wiring home-scoped real readers, plus updating tests.

**Security effect:**

- *Programs run:* Same read-only `git` and `gh` via `project_observers` as Option A when `--project` is supplied; none when omitted.
- *Network reads:* Same read-only GitHub API `GET` (`repos/<slug>` and `user`) as Option A when `--project` is supplied; none when omitted.
- *Digest binding:* `setup_plan._combined_digest` binds only `data_directories` and `user_config`; registration observations are bound in `project_register_plan._digest` separately. `setup --apply` must still require confirmation of the registration digest before calling `commit_register_plan`, or registration would apply without digest confirmation.
- *Token and sign-in content:* Same as Option A—`project_observers` reads no token or sign-in content into output, errors, or digests.

## 3. Recommendation

Recommend **Option A** (`setup_plan._project_register_step` passes home-scoped real readers bound to `environ` and `home`).

**Reason:** It is the smallest change, fixes `SETUP_PLAN_READER_NOT_SCOPED` directly by using the `base_env` and `home` parameters that `project_observers.make_repository_reader` and `project_observers.make_github_user_reader` already provide, keeps `setup_cli.py`'s existing `--project` / `--project-config` interface and combined digest intact, and still lets `setup --plan` / `--apply` run without `gh` or network access whenever `--project` is omitted (`registration is None`).

## 4. Clean-machine evidence needed

All three options require a real GitHub repository (with matching `origin` fetch and push URLs) and a signed-in `gh` on the clean machine; **signing in on a host is done only by the Owner**.

- **Option A:**
  1. Owner signs in `gh` on the clean machine for the target home/AI identity and prepares a real GitHub repository.
  2. Run `llmtool setup --plan` without `--project` to confirm `project_register` is `not_requested` and needs no `gh` or network access.
  3. Run `llmtool setup --plan` and `llmtool setup --apply --plan-digest <digest>` with `--project` and `--project-config` (steps 4 and 6b of the clean-machine guide, exact wording **UNKNOWN** here), recording that `project_register` reaches `planned` (no `SETUP_PLAN_READER_NOT_SCOPED`), `appliable=yes`, and `projects/<key>/trust.json` and `registry.json` are committed.
- **Option B:**
  1. Owner signs in `gh` on the clean machine and prepares a real GitHub repository.
  2. Run `llmtool setup --plan` and `llmtool setup --apply --plan-digest <digest>` for data directories and user config only, recording `appliable=yes` and `applied`.
  3. Run `llmtool project register --plan` and its apply command (exact apply flags **UNKNOWN** here), recording `projects/<key>/trust.json` and `registry.json` created, and update clean-machine guide steps 4 and 6b to the two-command sequence.
- **Option C:**
  1. Owner signs in `gh` on the clean machine and prepares a real GitHub repository.
  2. Run `llmtool setup --plan` and `--apply` without `--project` to confirm the combined digest covers `data_directories` and `user_config`.
  3. Run `llmtool setup --plan` and `--apply` with `--project` and `--project-config` (confirming both the combined digest and the separate registration digest), recording that `project_register` plans with home-scoped readers outside the combined digest and commits `projects/<key>/trust.json` and `registry.json`.
