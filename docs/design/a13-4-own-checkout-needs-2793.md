# A13.4 Own-Checkout Needs for a Project Task (#2793)

Status: design note for Advisor piece-cutting. Docs only; nothing here is implemented or decided beyond the Advisor ruling.
Source inspection basis: Task source SHA `b471c753d4fe524f6928a981ae8fb254de85a988`; tracking #2793.
Related: [A13.4 Packaging Resources Design](a13-4-packaging-resources-design.md).
Update (2026-12-23): see [State on main, 2026-12-23](#state-on-main-2026-12-23) at the end of this page.

## 1. Own-checkout, Git, GitHub, and trust reads in one project Task

This section traces one project Task (`LLMTOOL_PROJECT` set) in order. Every read of llmtool's own checkout, its Git history, its GitHub repository, or its own trust file (`<home>/.config/llmtool/trust.json`) is listed with file, function, what is read, refusal code when missing/unusable, and whether the step can continue. Reads that run only for llmtool's own Tasks (no `LLMTOOL_PROJECT` / no `--project`) are noted as own-Task-only and omitted from the project list. Items not in the inspected files are marked `UNKNOWN`.

(Note: `source_freshness.py` · `require_fresh_source()` already has an installed-artifact gate via `_artifact_status()` reading `install-metadata.json`, `package.json`, and `artifact-manifest.json`; whether a top-level CLI dispatcher calls it before each subcommand is `UNKNOWN` from the inspected files.)

### 1.1 Record (`task record-pm`)

- `task_submission_cli.py` · `run_task_record_pm()`: **none**. Reads only the TaskStore, PM session transcript (when `--pm-session-id` is given), and stdin JSON.

### 1.2 Worktree (`scripts/d6_worktree_lifecycle.py --project KEY`)

- `scripts/d6_worktree_lifecycle.py` · `_selected_project()` → `_refuse_own_repository()` → `_load_trust()`:
  - **What is read**: `<home>/.config/llmtool/trust.json` (used to verify the selected project does not overlap llmtool's own repository/checkout).
  - **When missing/unusable**: raises `TrustError` (`TRUST_MISSING`, `TRUST_DIRECTORY_NOT_PRIVATE`, `TRUST_FILE_NOT_PRIVATE`, `TRUST_MALFORMED`, `TRUST_SCHEMA_INVALID`, etc.).
  - **Can step go on?**: No; stops.
- `scripts/d6_worktree_lifecycle.py` · `_treeguard_create()` → `_own_treeguard_root()` and `_treeguard_run(..., treeguard_root=...)`:
  - **What is read**: `OWN_TREEGUARD_ROOT / "treeguard" / "__main__.py"` (`tools/treeguard/treeguard/__main__.py` in llmtool's own checkout), executed with `PYTHONPATH=OWN_TREEGUARD_ROOT`.
  - **When missing/unusable**: stops with `D6_TREEGUARD_CREATE_UNAVAILABLE` (or `D6_TREEGUARD_CREATE_REFUSED` / `D6_TREEGUARD_CREATE_UNTRUSTED`).
  - **Can step go on?**: No; stops.
- `scripts/d6_worktree_lifecycle.py` · `_treeguard_modules()` → `_llmtool_modules()`:
  - **What is read**: imports `llmtool.treeguard_command` and `llmtool.treeguard_answer` (installed `llmtool` first, then `tools/llmtool` beside the script).
  - **When missing/unusable**: stops with `D6_TREEGUARD_CREATE_UNAVAILABLE`.
  - **Can step go on?**: No; stops.
- *Own-Task-only (omitted)*: `_treeguard_environment()` using `canonical_root / "tools" / "treeguard"` and ENV-2 bootstrap (`d6_worktree_env.py`).

### 1.3 Start of the Developer (`claude`, `opencode`, `agy`)

Common reads across `run_task_delegate_checked` / `run_task_delegate` and all three routes (`run_task_claude_delegate`, `run_task_opencode_delegate`, `run_task_agy_delegate`):

1. **Dispatch policy gate** — `worker_dispatch.py` · `evaluate()` → `evaluate_for()` → `_dispatch_repository()` → `_own_repository_config()` → `own_repository_trust.py` · `load_own_repository_trust()`:
   - **What is read**: `<home>/.config/llmtool/trust.json` (for llmtool's own repository slug and approval refs).
   - **When missing/unusable**: `_own_repository_config()` raises `RepositoryConfigError`; `evaluate_for()` returns `PolicyDecision(..., False, 'WORKER_REPOSITORY_CONFIG_INVALID', None)`; caller refuses (`WorkerDispatchDenied` / route gate denial).
   - **Can step go on?**: No; stops.
   - *(Also in `worker_dispatch.py` · `evaluate_for()`: `_installed_layout()` checks `purelib`/`platlib` or `artifact-manifest.json`; when not positively an installed layout, `_checkout_policy_path()` requires `tools/llmtool/worker-dispatch.json` and refuses `WORKER_POLICY_MISSING` if absent.)*
2. **Start-binding fallback** — `task_submission_cli.py` · `_project_start_check()`:
   - **What is read**: when `task_project` is known on the Task, `trust.json` is not read. Only if `task_project is _PROJECT_FROM_RECORD` and reading the D6 registration fails does `_root_in_own_repository()` call `load_own_repository_trust().canonical_root`.
   - **When missing/unusable**: `_root_in_own_repository()` returns `False`, and `_project_start_check()` refuses `D6_SOURCE_BINDING_MISMATCH`.
   - **Can step go on?**: No; stops.
3. **Developer role-card pin** — `task_submission_cli.py` · `_developer_card_prefix()` → `skill_ledger.py` · `pin_dispatch()` → `own_repository_cards.py` · `read_card_main_sha()`:
   - **What is read**:
     - `own_repository_cards.py` · `_verified_own_trust()` reads `<home>/.config/llmtool/trust.json` (`load_own_repository_trust()`) and verifies llmtool's own checkout (`trust.verify_repository()`).
     - `own_repository_rules.py` · `_read_own_main_sha()` calls `task_completion._github_get('git/ref/heads/main', _slug=...)` on llmtool's own GitHub repository.
   - **When missing/unusable**: `pin_dispatch()` raises `SkillLedgerError('MAIN_REF_PIN_INVALID')`; `_developer_card_prefix()` raises `<PROVIDER>_SKILL_PIN_FAILED` (`CLAUDE_SKILL_PIN_FAILED`, `OPENCODE_SKILL_PIN_FAILED`, `AGY_SKILL_PIN_FAILED`).
   - **Can step go on?**: No; stops.
4. **Developer role-card checkout & Git reads** — `task_submission_cli.py` · `_developer_card_prefix()` → `own_repository_cards.py` · `resolve_card_root()`, `task_completion.ensure_main_commit()`, `skill_manifest.py` · `build_role_cards()`, `source_freshness.py` · `_fetch_origin_main()`:
   - **What is read**:
     - `resolve_card_root()` calls `_verified_own_trust()` (`trust.json` + `trust.verify_repository()` on llmtool's own checkout).
     - `ensure_main_commit()` and `_fetch_origin_main()` check/fetch `origin/main` in llmtool's own checkout from llmtool's GitHub repository.
     - `build_role_cards()` reads `.claude/skills/role-cards/common-core.md` and `.claude/skills/role-cards/developer.md` from Git objects at the pinned commit in llmtool's own checkout, and checks ancestry against `refs/remotes/origin/main`.
   - **When missing/unusable**:
     - `resolve_card_root()` raises `TrustError` (`TRUST_MISSING`, `TRUST_CANONICAL_ROOT_INVALID`, etc.) uncaught.
     - `build_role_cards()` / `_developer_card_prefix()` refuses: `<PROVIDER>_ROLE_CARD_MISSING` (for `SKILL_MANIFEST_PATH_MISSING`), `SKILL_MANIFEST_FETCH_FAILED` (when fetch fails and commit stays unconfirmed), `SKILL_MANIFEST_COMMIT_NOT_ON_MAIN`, or the underlying `SKILL_MANIFEST_*` code (`SKILL_MANIFEST_COMMIT_INVALID`, `SKILL_MANIFEST_MAIN_REF_INVALID`, `SKILL_MANIFEST_NOT_FILE`, `SKILL_MANIFEST_NOT_UTF8`, `SKILL_MANIFEST_TOO_LARGE`, `SKILL_MANIFEST_PREFIX_TOO_LARGE`).
   - **Can step go on?**: No; stops.
5. **Skill-delivery receipt** — `task_submission_cli.py` · `_record_skill_delivery()` → `own_repository_cards.resolve_card_root()` and `skill_ledger.py` · `record_card_delivery()`:
   - **What is read**: `<home>/.config/llmtool/trust.json`, llmtool's own checkout verification, and Git objects + `refs/remotes/origin/main` in llmtool's own checkout via `skill_manifest.build_role_cards()`.
   - **When missing/unusable**: `_record_skill_delivery()` catches `Exception` and logs `<PROVIDER>_SKILL_LEDGER_OUTCOME_UNKNOWN: <code>` to stderr.
   - **Can step go on?**: The delegate continues to persist the run result; however, whether the downstream completion gate (`skill_gate.check_completion` in `run_task_direct_result_event`) blocks without a `CONTROLLER_DELIVERED` receipt is `UNKNOWN` (not in `read_paths`).

Route-specific notes:

- **`claude`** (`run_task_claude_delegate`): no additional own-checkout/Git/GitHub/trust reads beyond items 1–5.
- **`opencode`** (`run_task_opencode_delegate`):
  - `_bootstrap_registered_d6()` is skipped when `project_worktree` is `True`.
  - After a `DEVELOPER_RESPONDED` run with a valid session ID, `_bind_direct_native_session()` calls `_bind_codex_native_session()` (see below). If binding fails, `_bind_direct_native_session()` raises `_D6SessionRefused(bind_code)`, recording `DEVELOPER_OUTCOME_UNKNOWN` / `OPENCODE_D6_SESSION_REFUSED` (cannot go on).
- **`agy`** (`run_task_agy_delegate`) and **`opencode`** (native-session bind):
  - `task_submission_cli.py` · `_bind_codex_native_session()` → `_trusted_d6_helper_source(registration, source_rel='tools/llmtool/scripts/d6_worktree_lifecycle.py')` → `_dispatcher_trust_anchor()`:
    - **What is read**:
      - `<home>/.config/llmtool/trust.json` via `load_own_repository_trust()`.
      - Checks `Path(__file__).resolve() == dispatcher_root / 'tools/llmtool/llmtool/task_submission_cli.py'`.
      - Runs `git -C <dispatcher_root>` (`rev-parse --show-toplevel`, `remote get-url origin`, `status --porcelain=v1`, `rev-parse HEAD`, `show HEAD:tools/llmtool/scripts/d6_worktree_env.py`, `show HEAD:tools/llmtool/llmtool/task_submission_cli.py`, `show HEAD:tools/llmtool/scripts/d6_worktree_lifecycle.py`) and compares on-disk bytes against `HEAD`.
      - Executes `<dispatcher_root>/tools/llmtool/scripts/d6_worktree_lifecycle.py --project <project> --bind-native-session-task-id ...` (which also runs `_load_trust()`).
    - **When missing/unusable**:
      - `TrustError` returns `exc.code` (e.g. `TRUST_MISSING`).
      - Missing/dirty/mismatched checkout or `git` failure returns `'D6_BIND_NATIVE_SESSION_HELPER_UNTRUSTED'`.
      - `OSError` / `TimeoutExpired` returns `'D6_BIND_NATIVE_SESSION_HELPER_UNAVAILABLE'`.
    - **Can step go on?**: For `agy`, yes (native session stays `UNKNOWN`, run result is still recorded). For `opencode`, no (`OPENCODE_D6_SESSION_REFUSED`).
- *Own-Task-only (omitted)*: `_bootstrap_registered_d6()` calling `_trusted_d6_helper_source()` for `d6_worktree_env.py` and `_load_bootstrap_trust_sha256()`.

### 1.4 Publish (`task advance` → `_publish_task(..., project=project)`)

- `task_advance.py` · `_advance_step()` / `_publish_task()`: **none**.
  - When `project is not None`, `_find_published_pr()`, `_adopt_remote_main_merge()`, and `task_completion.ensure_main_commit()` are skipped; `_repair_chain_refusal(..., project=project)` does not call `read_authenticated_main_sha()`.
- *Own-Task-only (omitted)*: `_find_published_pr()`, `_adopt_remote_main_merge()`, and `ensure_main_commit()` on `recorded_main`.

### 1.5 Formal Review (`task advance` → `_advance_project_review()` → `review_dispatch.dispatch_review()`)

1. **Reviewer rules** — `review_dispatch.py` · `_review_rules()` → `own_repository_rules.py` · `resolve_rules_main()` + `skill_manifest.py` · `build_review_cards()`:
   - **What is read**:
     - `<home>/.config/llmtool/trust.json` (`load_own_repository_trust()`) and llmtool's own checkout (`trust.verify_repository()`).
     - `git/ref/heads/main` from llmtool's GitHub repository (`_read_own_main_sha()`).
     - `task_completion.ensure_main_commit(own_root, main_sha)` in llmtool's own checkout (fetches `origin/main` from llmtool's GitHub repository if needed).
     - Git objects in llmtool's own checkout at `main_sha` for `.claude/skills/role-cards/common-core.md`, `.claude/skills/role-cards/reviewer.md`, `.claude/skills/review-change/SKILL.md`, and `.claude/skills/ai-team-delivery/formal-verdict.md`, plus `refs/remotes/origin/main` ancestry check.
   - **When missing/unusable**: refuses `REVIEW_RULES_MAIN_UNREADABLE`, `REVIEW_RULES_CARD_MISSING`, `REVIEW_RULES_NOT_UTF8`, or `REVIEW_RULES_TOO_LARGE`.
   - **Can step go on?**: No; stops.
2. **Reviewer dispatch policy** — `review_dispatch.py` · `_policy()` → `worker_dispatch.evaluate()`:
   - **What is read**: `<home>/.config/llmtool/trust.json` via `load_own_repository_trust()`.
   - **When missing/unusable**: `PolicyDecision(..., False, 'WORKER_REPOSITORY_CONFIG_INVALID', None)` → `_select_reviewer()` refuses `REVIEWER_NOT_ALLOWED`.
   - **Can step go on?**: No; stops.
3. **Reviewer D6 creation (and Claude Reviewer dispatch)** — `review_dispatch.py` · `_create_d6()` (and `_dispatch()` for `claude-reviewer`):
   - **What is read**:
     - `_helper_script('d6_worktree_lifecycle.py', 'REVIEWER_D6_CREATE_FAILED')` via `resource_locator.locate_resource()` (`script_candidate_dirs()`: source `scripts/` first, package data `llmtool/scripts/` second).
     - Running `d6_worktree_lifecycle.py --project <project>` reads `<home>/.config/llmtool/trust.json` (`_load_trust()`) and `OWN_TREEGUARD_ROOT` (`tools/treeguard`).
     - `_dispatch()` (for `claude-reviewer`) locates `claude_bg_dispatch.py` via `_helper_script()` (exact refusal code in `_dispatch()` is `UNKNOWN` beyond `review_dispatch.py` line 800).
   - **When missing/unusable**: `REVIEWER_D6_CREATE_FAILED` (or `RESOURCE_AMBIGUOUS` / `D6_TREEGUARD_CREATE_UNAVAILABLE` / `TRUST_*`).
   - **Can step go on?**: No; stops.

### 1.6 Repair (`task advance` → `_advance_project_repair()`, plus `high_debug.py` when Debug runs)

- **Review repair dispatch**: `task_advance.py` · `_advance_project_repair()` / `_project_repair_step()` do not read llmtool's own checkout or `trust.json` directly (`review_repair.py` is outside `read_paths`, so its internal reads are `UNKNOWN`). When `review_repair` delegates the repair Developer run through `task_submission_cli.run_task_delegate`, all Developer-start reads in §1.3 apply.
- **AI Debug (`high_debug.py`)**, when invoked:
  1. `high_debug.py` · `_debug_rules()` → `own_repository_rules.resolve_rules_main()` + `skill_manifest.build_debug_cards()`:
     - **What is read**: `<home>/.config/llmtool/trust.json`, llmtool's own checkout (`trust.verify_repository()`), `git/ref/heads/main` on llmtool's GitHub repository, `ensure_main_commit()`, and Git objects at `main_sha` for `.claude/skills/role-cards/common-core.md`, `.claude/skills/role-cards/debug.md`, and `.claude/skills/ai-team-delivery/high-debug-report.md` (+ `refs/remotes/origin/main` ancestry).
     - **When missing/unusable**: refuses `HIGH_DEBUG_RULES_MAIN_UNREADABLE`, `HIGH_DEBUG_RULES_CARD_MISSING`, `HIGH_DEBUG_RULES_NOT_UTF8`, or `HIGH_DEBUG_RULES_TOO_LARGE`.
     - **Can step go on?**: No; stops.
  2. `high_debug.py` · `worker_dispatch.evaluate()`: reads `<home>/.config/llmtool/trust.json` (`WORKER_REPOSITORY_CONFIG_INVALID`). Stops.
  3. `high_debug.py` · `_create_d6()`: locates `d6_worktree_lifecycle.py` via `locate_resource()` (`script_candidate_dirs()`) and runs it with `--project`, which reads `<home>/.config/llmtool/trust.json` and `OWN_TREEGUARD_ROOT`. Stops on failure.

### 1.7 Merge (`task advance` → `_advance_project_merge()`)

- `task_advance.py` · `_advance_project_merge()`: **none** directly.
  - Project merge skips `_fast_forward_after_merge()` and returns before `_ended_task_worktrees()`. (If `_advance_project_merge()` triggers `_advance_project_review()` or `_advance_project_repair()`, those sub-steps have the reads in §1.5 and §1.6.)

### 1.8 End of the Task with its worktree (`task_end_worktrees.py` / `d6_worktree_lifecycle.py`)

- `task_end_worktrees.py` · `_lifecycle_remove(..., project=project)`:
  - **What is read**: locates `d6_worktree_lifecycle.py` via `locate_resource(LIFECYCLE_SCRIPT, script_candidate_dirs(...), 'D6_LIFECYCLE_UNAVAILABLE')` (source `scripts/` first, package data `llmtool/scripts/` second).
  - **When missing/unusable**: returns `{}` (or `LIFECYCLE_MISSING_CODE` on `OSError`); `_handle()` records `WorktreeOutcome(..., KEPT, REASON_REMOVE_REJECTED)`.
  - **Can step go on?**: The Task end stands; the worktree is kept.
- `scripts/d6_worktree_lifecycle.py` (retire mode with `--project`):
  - **What is read**: `<home>/.config/llmtool/trust.json` (`_selected_project()` → `_load_trust()`) and `OWN_TREEGUARD_ROOT` (`_own_treeguard_root()` / `_treeguard_modules()`).
  - **When missing/unusable**: `TRUST_*` or `D6_TREEGUARD_RETIRE_UNAVAILABLE` (`_lifecycle_remove` gets non-zero / no REMOVED result); worktree is kept (`KEPT`).
  - **Can step go on?**: The Task end stands; the worktree is kept.

---

## 2. Proposed pieces (smallest first)

All pieces follow the Advisor ruling:
- In an installed copy, the source of cards, rules, and helper scripts is the installed package itself, after its manifest (`artifact-manifest.json`) is checked.
- The delivery receipt names the version and digest of the package where a checkout names a commit.
- Nothing is fetched from llmtool's GitHub repository.
- A source checkout keeps its present way, and any copy that is not surely an installed one counts as a checkout.
- A missing card or script refuses and is never skipped.

| Order | Piece & outcome | Files written | Waits for | In `sensitive-paths.json`? |
| --- | --- | --- | --- | --- |
| 1 | **Pack role cards, Reviewer/Debug skill files, and helper scripts into the installed tree.** Add `.claude/skills/role-cards/*.md`, `.claude/skills/review-change/SKILL.md`, `.claude/skills/ai-team-delivery/formal-verdict.md`, and `.claude/skills/ai-team-delivery/high-debug-report.md` to the packed tree (alongside `scripts/d6_worktree_lifecycle.py`, `scripts/claude_bg_dispatch.py`, and `treeguard/`), and require them in `_REQUIRED_FILES`. | `tools/llmtool/npm/build_tree.py` *(and `tools/llmtool/pyproject.toml` if wheel data is also updated; `pyproject.toml` is not in `read_paths`)* | Nothing | No (`build_tree.py` is not in `sensitive-paths.json`) |
| 2 | **Shared installed-package detector and manifest-verified identity helper.** Expose a single fail-closed check that positively identifies an installed copy only after verifying `artifact-manifest.json` (and `install-metadata.json` / `package.json`), returning `(package_root, version, package_digest)`, or `None` (treat as source checkout) on any doubt. | New small helper module (e.g. `tools/llmtool/llmtool/installed_package.py`) or `tools/llmtool/llmtool/resource_locator.py` | Piece 1 | No (`resource_locator.py` and a new non-sensitive helper are not in `sensitive-paths.json`) |
| 3 | **Installed-package Developer role cards.** In a verified installed copy, `own_repository_cards` and `skill_manifest` read `common-core.md` and `developer.md` from the installed package without reading `trust.json`, a checkout, or GitHub; missing cards refuse (`SKILL_MANIFEST_PATH_MISSING` / `<PROVIDER>_ROLE_CARD_MISSING`). Source checkouts keep their present path. | `tools/llmtool/llmtool/own_repository_cards.py`, `tools/llmtool/llmtool/skill_manifest.py` | Pieces 1, 2 | No (neither file is in `sensitive-paths.json`) |
| 4 | **Installed-package delivery pin and receipt.** In a verified installed copy, `skill_ledger.pin_dispatch` and `skill_ledger.record_card_delivery` (and `task_submission_cli._developer_card_prefix` / `_record_skill_delivery`) pin and record the installed package's version and package digest instead of a Git `main` commit SHA, without calling `ensure_main_commit` or `_fetch_origin_main`. | `tools/llmtool/llmtool/skill_ledger.py`, `tools/llmtool/llmtool/task_submission_cli.py` | Pieces 2, 3 | Partial: `skill_ledger.py` No; `task_submission_cli.py` **Yes** (exact) |
| 5 | **Installed-package Reviewer and Debug rule cards.** In a verified installed copy, `own_repository_rules` + `skill_manifest.build_review_cards` / `build_debug_cards` read the Reviewer/Debug cards and skills from the verified installed package without `trust.json`, GitHub `git/ref/heads/main`, or `ensure_main_commit`. Missing cards refuse (`REVIEW_RULES_CARD_MISSING` / `HIGH_DEBUG_RULES_CARD_MISSING`). | `tools/llmtool/llmtool/own_repository_rules.py`, `tools/llmtool/llmtool/skill_manifest.py`, `tools/llmtool/llmtool/review_dispatch.py`, `tools/llmtool/llmtool/high_debug.py` | Pieces 1, 2 | Partial: `own_repository_rules.py`, `skill_manifest.py` No; `review_dispatch.py`, `high_debug.py` **Yes** (exact) |
| 6 | **Installed-package native-session bind and lifecycle/TreeGuard lookup.** In a verified installed copy: (a) `task_submission_cli._bind_codex_native_session` locates `d6_worktree_lifecycle.py` from the manifest-verified installed package via `resource_locator` instead of `_trusted_d6_helper_source()` (`trust.json` + `git show HEAD:...`); (b) `d6_worktree_lifecycle.py` uses the installed `treeguard` module instead of `OWN_TREEGUARD_ROOT`, and skips reading `<home>/.config/llmtool/trust.json` when checking `--project` in an installed copy (refusing missing script/module). | `tools/llmtool/llmtool/task_submission_cli.py`, `tools/llmtool/scripts/d6_worktree_lifecycle.py` | Pieces 1, 2 (and any in-flight worktree script package) | **Yes**: both `task_submission_cli.py` and `d6_worktree_lifecycle.py` are in `sensitive-paths.json` (exact) |

---

## 3. Card text that does not fit another user's project

The following text in the four role cards speaks of this repository (`davidcattoolsproject`), its Owner, or its specific routes/infrastructure and does not fit another user's project:

1. **`.claude/skills/role-cards/common-core.md`**
   - Header: links `AGENTS.md`, `CLAUDE.md`, and repo issues `#1502`, `#1822`, `#1878`.
   - `1. Authority`: names `Owner → ChatGPT Coordinator → Claude Integrator/PM → sub-agent PMs, Developers and Reviewers` and `AGENTS.md`.
   - `2. D6`: names `EC2` (`including on EC2`) and `AGENTS.md`.
   - `4. Test data rule (Owner #763 A)`: names `Owner #763 A`, `#763/#981`, and `ai-team-delivery/SKILL.md`.
   - `5. Sensitive-screen refusal`: cites `Owner 2026-11-05 #981`.
   - `6. Evidence honesty`: names `Owner notification` and `AGENTS.md`.
   - `7. Owner channel`: `Never ask the Owner to act on GitHub. Owner decisions come in PM chat; the PM records them as a relayed comment (actor=PM), never as an Owner-authored event.`
   - `8. Git`: cites `Owner S4, #1019` and `AGENTS.md`.
   - `9. Precedence`: `If this card differs from the rule file on main, the rule file wins: CLAUDE.md for Claude, AGENTS.md for other routes.` (Assumes `main` and this repository's `CLAUDE.md`/`AGENTS.md`.)

2. **`.claude/skills/role-cards/developer.md`**
   - Header: cites `#1502`, `#2423`, `#1822`, `#1878`, `AGENTS.md`, `CLAUDE.md`, and this repo's routes (`Claude Developer, OpenCode, AGY, gw-agent`).
   - `Tests`: `On this deployment, never run tests on the machine that runs llmtool.` (Specific to the Owner's Mac deployment.)
   - `Output format`: names internal `llmtool` modules (`developer_routes/claude.py`, `developer_routes/agy.py`, `developer_routes/gw_agent.py`, `opencode_direct_developer.py`, `task_submission_cli._attach_developer_reply`, `task_completion._worktree_snapshot`).
   - `Route appendix`: `OpenCode` references `Paid opencode-go subscription; pay-per-use needs Owner spend approval. No paid fallback.`; `AGY`, `gw-agent`, and `Claude Developer` name repo-specific routes and skills.

3. **`.claude/skills/role-cards/reviewer.md`**
   - Header: cites `#1502`, `#2423`, `#1877`, `AGENTS.md`, `CLAUDE.md`, and `claude-reviewer`, `codex-reviewer`, `agy-reviewer`.
   - `Context and scope`: `no local test runs on the Mac`; `This card and the common core from main win over them.`
   - `Inputs`: `Test evidence is only EC2 remote-test receipts and exact-head CI.`
   - `Output`: `Exact-head Mac CI starts only after a formal PASS, when the PM adds mac-ci`.
   - `Severity`: cites `Owner 2026-12-10` (`AGENTS.md#efficiency-first`).
   - `Consultation reports`: cites `#1943 D rules` and `O3/E10 arbiter`.
   - `AGY Reviewer appendix`: names `agy-reviewer`, `formal_reviewer_order (#2938)`, `claude-sonnet-5-5-medium`, `actor=AGY`, and `DISPUTE_ARBITER_UNAVAILABLE`.
   - `Codex Reviewer appendix`: names `Codex Reviewer` and `COMPLETED` review dispatch claim.

4. **`.claude/skills/role-cards/debug.md`**
   - Header: cites `#1502`, `#1877`, `AGENTS.md`, `CLAUDE.md`, and `Codex Debug and Claude Debug`.
   - `Mode`: `test evidence comes only from EC2 remote-test or hosted CI records in the evidence block (Owner 2026-11-15).`
   - `Working tree`: `This card and the common core from main win over them.`
   - `Consultation`: cites `#1943 D rules`, `Owner O6`, `codex-debug`, `claude-debug`, `Owner route`, `O6` weekly cap (`at most 10 per week`), and `arbiter`.

---

## State on main, 2026-12-23

Checked against this Task's source (`b4305813a3655eb73df94b30538a40271aaeb57d`).

### Status of the six pieces

1. **Piece 1 — Pack role cards, Reviewer/Debug skill files, and helper scripts into the installed tree.**
   - **On `main` now** (PR #4890, merge `318be0e6`, added role cards for any user's project and packs them with llmtool): in `tools/llmtool/npm/build_tree.py`, `ALLOWLIST_PATTERNS` includes `'llmtool/project_cards/*.md'`, `'llmtool/skills/*/SKILL.md'`, `'scripts/claude_bg_dispatch.py'`, `'scripts/d6_worktree_lifecycle.py'`, and `'treeguard/treeguard/**/*.py'`, and `_REQUIRED_FILES` requires `'llmtool/project_cards/common-core.md'`, `'llmtool/project_cards/developer.md'`, `'scripts/claude_bg_dispatch.py'`, `'scripts/d6_worktree_lifecycle.py'`, `'treeguard/treeguard/__init__.py'`, and `'treeguard/treeguard/__main__.py'` (used by `build_tree()`, `_collect_tree_files()`, and `_collect_commit_files()`).
   - **Still missing**: Reviewer and Debug cards and skill files (`reviewer.md`, `debug.md`, `formal-verdict.md`, `high-debug-report.md` are not in `_REQUIRED_FILES`, and `formal-verdict.md` and `high-debug-report.md` are not matched by `'llmtool/skills/*/SKILL.md'` or `'llmtool/project_cards/*.md'`). Whether `tools/llmtool/pyproject.toml` packs them for wheel installs is `UNKNOWN` (`pyproject.toml` is not in `read_paths`).

2. **Piece 2 — Shared installed-package detector and manifest-verified identity helper.**
   - **On `main` now**: `tools/llmtool/llmtool/source_freshness.py` has `install_state()`, `_artifact_status()`, and `_observed_identity()`, which check `install-metadata.json`, `package.json`, and `artifact-manifest.json` and return `None` (source checkout), `'FRESH'`, or `LLMTOOL_ARTIFACT_*`. `tools/llmtool/llmtool/resource_locator.py` has only `script_candidate_dirs()` and `locate_resource()`.
   - **Still missing**: the shared installed-package identity helper returning `(package_root, version, package_digest)` (`card_source.py` / `running_source()`) is **not on main**.

3. **Piece 3 — Installed-package Developer role cards.**
   - **On `main` now**: `tools/llmtool/llmtool/own_repository_cards.py` (`resolve_card_root()`, `read_card_main_sha()`, `_verified_own_trust()`) still reads `trust.json`, verifies llmtool's own checkout, and reads GitHub `main`; `tools/llmtool/llmtool/skill_manifest.py` (`build_role_cards()`) still reads `.claude/skills/role-cards/common-core.md` and `.claude/skills/role-cards/developer.md` only from Git objects via `_verify_commit_object()`, `_verify_on_main()`, and `_read_blob()`.
   - **Still missing**: reading Developer role cards from the installed package is **not on main**.

4. **Piece 4 — Installed-package delivery pin and receipt.**
   - **Design on `main`**: PR #4903 (merge `d6137f4b`) added the design for the pin and receipt in an installed copy ([A13.4 Installed-Copy Card Pin and Receipt](a13-4-installed-receipt-design-2793.md)), which the Advisor adopted on 2026-12-23 and which cuts Piece 4 into four smaller pieces, **A** to **D**.
   - **On `main` now**: `tools/llmtool/llmtool/skill_ledger.py` (`_find_pin()`, `pin_dispatch()`, `record_card_delivery()`, `_card_receipt_pinned()`, `_pin_current()`, `_derive_pinned_cards()`, `run_delivery_status()`) and `tools/llmtool/llmtool/task_submission_cli.py` (`_developer_card_prefix()`, `_record_skill_delivery()`) still require a 40-hex `base_commit` and a Git checkout.
   - **Still missing**: Pieces A, B, C, and D (`_row_source()`, `package_version` / `package_digest` pin and receipt rows, `card_source.py`, and the installed-package branches in `_developer_card_prefix()` and `_record_skill_delivery()`) are **not on main**.

5. **Piece 5 — Installed-package Reviewer and Debug rule cards.**
   - **On `main` now**: `tools/llmtool/llmtool/review_dispatch.py` (`_review_rules()`) calls `own_repository_rules.resolve_rules_main()` and `skill_manifest.build_review_cards()`; `tools/llmtool/llmtool/high_debug.py` (`_debug_rules()`) calls `own_repository_rules.resolve_rules_main()` and `skill_manifest.build_debug_cards()`. Both `build_review_cards()` and `build_debug_cards()` call `skill_manifest._build_fixed_cards()`, which reads only from Git objects at `base_commit` on `origin/main`. (`own_repository_rules.py` is not in `read_paths`, so its internal state is `UNKNOWN`.)
   - **Still missing**: reading Reviewer and Debug cards from the installed package without `trust.json`, GitHub `main`, or Git objects is **not on main**.

6. **Piece 6 — Installed-package native-session bind and lifecycle/TreeGuard lookup.**
   - **On `main` now**: `tools/llmtool/llmtool/task_submission_cli.py` (`_bind_codex_native_session()`) still calls `_trusted_d6_helper_source(..., source_rel='tools/llmtool/scripts/d6_worktree_lifecycle.py')` → `_dispatcher_trust_anchor()` (`load_own_repository_trust()` and `git -C <dispatcher_root>` checks against `HEAD`). `tools/llmtool/scripts/d6_worktree_lifecycle.py` still uses `OWN_TREEGUARD_ROOT` in `_own_treeguard_root()` (for `_treeguard_create()` / `_treeguard_run()`), `_llmtool_modules()` in `_treeguard_modules()`, and `_load_trust()` in `_selected_project()` → `_refuse_own_repository()` to check `--project` against `<home>/.config/llmtool/trust.json`.
   - **Still missing**: locating `d6_worktree_lifecycle.py` from the manifest-verified installed package in `_bind_codex_native_session()` and skipping `trust.json` / `OWN_TREEGUARD_ROOT` in `d6_worktree_lifecycle.py` for an installed copy are **not on main**.

### First refusal now in an installed copy with no checkout

No real run in an installed copy has shown these refusals; they are traced from the read source files (`worker_dispatch.py` and `own_repository_rules.py` are not in `read_paths`, so their internal behaviour is `UNKNOWN`).

1. **Start of a Developer (`claude`, `opencode`, `agy`)**:
   - In `tools/llmtool/llmtool/task_submission_cli.py`, `run_task_claude_delegate()` and `run_task_agy_delegate()` (and `run_task_delegate()` with `--background` for `opencode`) first call `worker_dispatch.evaluate(...)`, whose exact refusal on `main` is `UNKNOWN` from the read files (see §1.3 item 1 above).
   - Reaching card setup (including `run_task_opencode_delegate()` without `--background` and without reassignment), the first refusal in `task_submission_cli.py` · `_developer_card_prefix()` is:
     - With `LLMTOOL_PROJECT` set: `tools/llmtool/llmtool/own_repository_cards.py` · `resolve_card_root()` → `_verified_own_trust()` raises `TrustError` (`TRUST_MISSING` when `trust.json` is absent, or `TRUST_CANONICAL_ROOT_INVALID` when llmtool's checkout is absent), uncaught.
     - With `LLMTOOL_PROJECT` unset (or if `resolve_card_root()` returned): `tools/llmtool/llmtool/skill_ledger.py` · `pin_dispatch()` → `own_repository_cards.py` · `read_card_main_sha()` catches any failure and raises `SkillLedgerError('MAIN_REF_PIN_INVALID')`, which `_developer_card_prefix()` raises as `<PROVIDER>_SKILL_PIN_FAILED` (`CLAUDE_SKILL_PIN_FAILED`, `OPENCODE_SKILL_PIN_FAILED`, or `AGY_SKILL_PIN_FAILED`).
2. **Record of the delivery**:
   - In `tools/llmtool/llmtool/task_submission_cli.py` · `_record_skill_delivery()`:
     - With `LLMTOOL_PROJECT` set: `own_repository_cards.py` · `resolve_card_root()` → `_verified_own_trust()` raises `TrustError` (`TRUST_MISSING` / `TRUST_CANONICAL_ROOT_INVALID`), which `_record_skill_delivery()` catches and prints `<PROVIDER>_SKILL_LEDGER_OUTCOME_UNKNOWN: LEDGER_UNREADABLE` to stderr (continuing the run).
     - With `LLMTOOL_PROJECT` unset (or if `resolve_card_root()` returned): `skill_ledger.py` · `record_card_delivery()` refuses `DISPATCH_PIN_MISSING` (if no pin exists) or `SKILL_MANIFEST_COMMIT_INVALID` / `SKILL_MANIFEST_COMMIT_NOT_LOCAL` / `SKILL_MANIFEST_COMMIT_NOT_ON_MAIN` via `skill_manifest.build_role_cards()`; `_record_skill_delivery()` prints `<PROVIDER>_SKILL_LEDGER_OUTCOME_UNKNOWN: <code>` to stderr and continues.
3. **Start of a Reviewer**:
   - In `tools/llmtool/llmtool/review_dispatch.py`, `dispatch_review()` → `_preflight()` → `_select_reviewer()` → `_policy()` first calls `worker_dispatch.evaluate(...)`, whose exact refusal on `main` is `UNKNOWN` from the read files (see §1.5 item 2 above).
   - Reaching rule-card setup in `dispatch_review()`, `review_dispatch.py` · `_review_rules()` calls `own_repository_rules.resolve_rules_main()` (`UNKNOWN` internally, not in `read_paths`) and `skill_manifest.build_review_cards()`. `_review_rules()` catches any failure in `resolve_rules_main()` and refuses `REVIEW_RULES_MAIN_UNREADABLE`, and maps `SkillManifestError` via `_REVIEW_RULES_CODES` to `REVIEW_RULES_CARD_MISSING`, `REVIEW_RULES_NOT_UTF8`, `REVIEW_RULES_TOO_LARGE`, or `REVIEW_RULES_MAIN_UNREADABLE`.

This section applies where it differs from the text above.

## Second state, 2026-12-23

Checked against this Task's source (`e64910351c734648848ffcfc80f7cb4ceafb3c23`).

### Status of the six pieces

1. **Piece 1 — Pack role cards, Reviewer/Debug skill files, and helper scripts into the installed tree.**
   - **On `main` now**: in `tools/llmtool/npm/build_tree.py`, `ALLOWLIST_PATTERNS` includes `'llmtool/project_cards/*.md'`, `'llmtool/skills/*/SKILL.md'`, `'scripts/claude_bg_dispatch.py'`, `'scripts/d6_worktree_lifecycle.py'`, and `'treeguard/treeguard/**/*.py'`, and `_REQUIRED_FILES` requires `'llmtool/project_cards/common-core.md'`, `'llmtool/project_cards/developer.md'`, `'scripts/claude_bg_dispatch.py'`, `'scripts/d6_worktree_lifecycle.py'`, `'treeguard/treeguard/__init__.py'`, and `'treeguard/treeguard/__main__.py'` (used by `build_tree()`, `_collect_tree_files()`, and `_collect_commit_files()`).
   - **Still missing** (**not on main**): requiring the Reviewer and Debug packaged cards (`llmtool/project_cards/reviewer.md`, `llmtool/project_cards/formal-verdict.md`, `llmtool/project_cards/debug.md`, and `llmtool/project_cards/debug-report.md`) in `_REQUIRED_FILES`.
   - **Piece-cutting**:
     - *Files to change*: `tools/llmtool/npm/build_tree.py` (and `tools/llmtool/pyproject.toml` if wheel data is updated; `pyproject.toml` is not in `read_paths`, so its state is `UNKNOWN`).
     - *Tests holding present behaviour*: `UNKNOWN` (build-tree tests are not in `read_paths`).

2. **Piece 2 — Shared installed-package detector and manifest-verified identity helper.**
   - **On `main` now** (PR #4893, merge `58a4cca3`): `tools/llmtool/llmtool/installed_package.py` provides `InstalledPackage`, `installed_package()`, and `read_packed_file()`. `installed_package()` calls `source_freshness.install_state()`, returns `None` for a source checkout, refuses with `LLMTOOL_ARTIFACT_*` (or `LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN`) when not `FRESH`, checks `install-metadata.json`, `package.json`, and `artifact-manifest.json` via `install_mode.decide_install_mode()`, `artifact_manifest.verify_manifest()`, and `artifact_identity.check_artifact_identity()`, and returns `InstalledPackage(folder, name, version, manifest_digest)`. `read_packed_file()` re-verifies `artifact-manifest.json` against `package.manifest_digest`, confirms the path is listed, and reads regular non-symlink bytes matching the listed size and SHA-256.
   - **Still missing**: Piece 2 itself is on `main`; the `card_source.py` (`running_source()`) wrapper planned for Piece 4B in [A13.4 Installed-Copy Card Pin and Receipt](a13-4-installed-receipt-design-2793.md) is **not on main**.

3. **Piece 3 — Installed-package Developer role cards.**
   - **On `main` now** (PR #4895, merge `d86c908d`): `tools/llmtool/llmtool/skill_manifest.py` provides `PACKAGED_CARD_ROOT = 'python/llmtool/project_cards'`, `_PACKAGED_CARD_TABLE`, `_PACKAGED_CARD_CAPS`, `_validated_package()`, `_read_packaged_card()`, and `build_packaged_cards(kind, route, package, read_file)` for `'developer'`, `'review'`, and `'debug'`.
   - **Still missing** (**not on main**): `tools/llmtool/llmtool/own_repository_cards.py` (`resolve_card_root()`, `read_card_main_sha()`, `_verified_own_trust()`) still reads `trust.json`, verifies llmtool's own checkout, and reads GitHub `main` when `LLMTOOL_PROJECT` is set; wiring `installed_package.installed_package()` + `read_packed_file()` + `skill_manifest.build_packaged_cards()` into the Developer card callers is **not on main**.
   - **Piece-cutting**:
     - *Files to change*: `tools/llmtool/llmtool/own_repository_cards.py` (or `card_source.py` alongside Piece 4B/4C in `skill_ledger.py` and `task_submission_cli.py`).
     - *Tests holding present behaviour*: `tools/llmtool/tests/test_own_repository_cards_2793.py`, `tools/llmtool/tests/test_skill_manifest.py` (named in [a13-4-installed-receipt-design-2793.md](a13-4-installed-receipt-design-2793.md#6-present-tests-that-pin-the-form)).

4. **Piece 4 — Installed-package delivery pin and receipt.**
   - **On `main` now** (PR #4908, Piece A of [a13-4-installed-receipt-design-2793.md](a13-4-installed-receipt-design-2793.md)): `tools/llmtool/llmtool/skill_ledger.py` implements `_source_form()`, `_refuse_package_pin()`, and `_same_pin()`, and `_find_pin()`, `_card_receipt_pinned()`, `_pin_current()`, `pin_dispatch()`, and `record_card_delivery()` now recognize both `_COMMIT_FORM` (`base_commit`) and `_PACKAGE_FORM` (`package_version`, `package_digest`).
   - **Still missing** (**not on main**): Pieces B, C, and D of [a13-4-installed-receipt-design-2793.md](a13-4-installed-receipt-design-2793.md). `skill_ledger.py` (`pin_dispatch()`, `record_card_delivery()`) and `tools/llmtool/llmtool/task_submission_cli.py` (`_developer_card_prefix()`, `_record_skill_delivery()`) still write only commit-form pins and receipts and still call `own_repository_cards.resolve_card_root()`, `own_repository_cards.read_card_main_sha()`, `task_completion.ensure_main_commit()`, `source_freshness._fetch_origin_main()`, and `skill_manifest.build_role_cards()`.
   - **Piece-cutting**:
     - *Files to change*: Piece B: new `tools/llmtool/llmtool/card_source.py` and `tools/llmtool/llmtool/skill_ledger.py`; Piece C: `tools/llmtool/llmtool/task_submission_cli.py`; Piece D: `AGENTS.md`.
     - *Tests holding present behaviour* (named in [a13-4-installed-receipt-design-2793.md](a13-4-installed-receipt-design-2793.md#6-present-tests-that-pin-the-form)): `test_skill_ledger.py`, `test_skill_ledger_card_gate.py`, `test_skill_delivery_status_pins.py`, `test_skill_gate_completion_1502.py`, `test_task_store_card_delivery.py`, `test_own_repository_cards_2793.py`, `test_skill_manifest.py`, `test_developer_card_prefix_fetch.py`, `test_card_pin_fetch_failure_3715.py`, `test_project_card_selection_4478.py`, `test_claude_route_wiring.py`, `test_agy_route_wiring.py`, `test_opencode_route_wiring.py`, `test_repair_dispatch_coded_refusal_2602v.py`.

5. **Piece 5 — Installed-package Reviewer and Debug rule cards.**
   - **On `main` now**: `skill_manifest.build_packaged_cards()` (PR #4895, merge `d86c908d`) supports `'review'` and `'debug'`, but `tools/llmtool/llmtool/own_repository_rules.py` (`resolve_rules_main()`, `_read_own_main_sha()`), `tools/llmtool/llmtool/review_dispatch.py` (`_review_rules()`), and `tools/llmtool/llmtool/high_debug.py` (`_debug_rules()`) still read `<home>/.config/llmtool/trust.json` (`load_own_repository_trust()`), verify llmtool's own checkout (`trust.verify_repository()`), read GitHub `main` (`_read_own_main_sha()`), call `task_completion.ensure_main_commit()`, and build cards from Git objects (`skill_manifest.build_review_cards()`, `skill_manifest.build_debug_cards()`).
   - **Still missing** (**not on main**): reading Reviewer and Debug rule cards from the verified installed package via `installed_package.installed_package()` and `skill_manifest.build_packaged_cards()` without `trust.json`, GitHub `main`, or Git objects (and packing those cards in Piece 1).
   - **Piece-cutting**:
     - *Files to change*: `tools/llmtool/llmtool/own_repository_rules.py`, `tools/llmtool/llmtool/review_dispatch.py` (`_review_rules()`), `tools/llmtool/llmtool/high_debug.py` (`_debug_rules()`), plus `tools/llmtool/npm/build_tree.py` (Piece 1).
     - *Tests holding present behaviour*: `UNKNOWN` (Reviewer and Debug rule-card test files are not in `read_paths`; `high_debug.py` comments cite `test_high_debug_not_started_2367` for prelaunch refusals).

6. **Piece 6 — Installed-package native-session bind and lifecycle/TreeGuard lookup.**
   - **On `main` now**:
     - PR #4882 (merge `eefe9ca4`): `tools/llmtool/llmtool/worker_dispatch.py` (`_installed_layout()`, `_is_packed_tree_layout()`, `_own_trust_file_missing()`, `_reference_patterns_for_layout()`, `_parse_policy()`, `_is_local_setting_row()`, `evaluate_for()`) admits an installed copy with `TRUST_MISSING` (or `TRUST_DIRECTORY_NOT_PRIVATE` when `_own_trust_file_missing()` is True) without `trust.json`, accepting local-setting rows (`decided_by: "User"`, `evidence: "local-setting"`) and `PAUSED` linked rows.
     - PR #4886 (merge `67f10819`): `tools/llmtool/llmtool/project_cli.py` (`add_project_parser()`, `run_project_worktree()`, `_project_worktree_script()`) adds `llmtool project worktree`, locating `d6_worktree_lifecycle.py` via `resource_locator.locate_resource()` and `script_candidate_dirs()`.
     - PR #4889 (merge `ac3c25f0`): `tools/llmtool/scripts/d6_worktree_lifecycle.py` (`_running_copy_is_installed()`, `_own_trust_for_project()`, `_refuse_own_repository()`) skips `TRUST_MISSING` when `worker_dispatch._installed_layout()` is `True` and checks the project against `OWN_CHECKOUT_ROOT`.
     - **TreeGuard in the packed tree**: in `tools/llmtool/scripts/d6_worktree_lifecycle.py`, `OWN_TREEGUARD_ROOT` is `Path(__file__).resolve().parents[2] / "treeguard"` (used by `_own_treeguard_root()` and `_treeguard_run()`). Because `build_tree.py` (`_dest_relative_path()`) places `d6_worktree_lifecycle.py` at `python/llmtool/scripts/d6_worktree_lifecycle.py` and TreeGuard at `python/treeguard`, `OWN_TREEGUARD_ROOT` in the packed script looks in `python/treeguard`, where TreeGuard lies in the packed tree—as seen by the Advisor in a tree packed from `main` `8b5830b8`. No installed copy has run it yet.
   - **Still missing** (**not on main**):
     - `tools/llmtool/llmtool/task_submission_cli.py` (`_bind_codex_native_session()` → `_trusted_d6_helper_source()` → `_dispatcher_trust_anchor()`) still calls `load_own_repository_trust()` and runs `git -C <dispatcher_root>` checks against `HEAD` instead of locating `d6_worktree_lifecycle.py` from the verified installed package.
     - Running and verifying `d6_worktree_lifecycle.py` (`OWN_TREEGUARD_ROOT` at `python/treeguard`) in a real installed copy.
   - **Piece-cutting**:
     - *Files to change*: `tools/llmtool/llmtool/task_submission_cli.py` (`_bind_codex_native_session()`).
     - *Tests holding present behaviour*: `UNKNOWN` for native-session bind tests (not in `read_paths`; `test_agy_route_wiring.py` and `test_opencode_route_wiring.py` are named in [a13-4-installed-receipt-design-2793.md](a13-4-installed-receipt-design-2793.md#6-present-tests-that-pin-the-form) for route wiring).

### First refusal now in an installed copy with no checkout

Traced from the read source files on `main` (`e6491035`), assuming `LLMTOOL_PROJECT` is set to a registered project that allows the route and `worker-dispatch.json` allows the worker (via a local-setting `ALLOWED` row; `worker_dispatch.evaluate()` no longer refuses `WORKER_REPOSITORY_CONFIG_INVALID` on `TRUST_MISSING` in an installed copy per PR #4882):

1. **Start of a Developer (`claude`, `opencode`, `agy`)**:
   - All three routes (`task_submission_cli.py` · `run_task_claude_delegate()`, `run_task_opencode_delegate()`, and `run_task_agy_delegate()`, as well as the `opencode --background` pre-fork path in `run_task_delegate()`) pass `worker_dispatch.evaluate(...)` and reach `task_submission_cli.py` · `_developer_card_prefix()`.
   - `_developer_card_prefix()` calls `own_repository_cards.resolve_card_root(registration.root)`.
   - With `LLMTOOL_PROJECT` set, `own_repository_cards.py` · `resolve_card_root()` → `_verified_own_trust()` → `own_repository_trust.py` · `load_own_repository_trust()` → `trust._read_trust_bytes()` raises `TrustError('TRUST_MISSING')` (uncaught).
   - *(If `LLMTOOL_PROJECT` were unset, `resolve_card_root()` would return `registration.root`, and `skill_ledger.pin_dispatch()` → `own_repository_cards.read_card_main_sha()` would fail and raise `SkillLedgerError('MAIN_REF_PIN_INVALID')`, which `_developer_card_prefix()` raises as `CLAUDE_SKILL_PIN_FAILED`, `OPENCODE_SKILL_PIN_FAILED`, or `AGY_SKILL_PIN_FAILED`.)*
2. **Record of the delivery**:
   - In `task_submission_cli.py` · `_record_skill_delivery()`:
     - Calls `own_repository_cards.resolve_card_root(registration.root)` → `_verified_own_trust()` → `load_own_repository_trust()`, which raises `TrustError('TRUST_MISSING')`.
     - `_record_skill_delivery()` catches `Exception` and prints `<PROVIDER>_SKILL_LEDGER_OUTCOME_UNKNOWN: LEDGER_UNREADABLE` (`CLAUDE_SKILL_LEDGER_OUTCOME_UNKNOWN: LEDGER_UNREADABLE`, `OPENCODE_SKILL_LEDGER_OUTCOME_UNKNOWN: LEDGER_UNREADABLE`, or `AGY_SKILL_LEDGER_OUTCOME_UNKNOWN: LEDGER_UNREADABLE`) to stderr and continues the run.
3. **Binding of the native session**:
   - In `task_submission_cli.py` · `_bind_direct_native_session()` (called by `run_task_opencode_delegate()`) and `run_task_agy_delegate()`:
     - Calls `_bind_codex_native_session()` → `_trusted_d6_helper_source(..., source_rel='tools/llmtool/scripts/d6_worktree_lifecycle.py')` → `_dispatcher_trust_anchor()`.
     - `_dispatcher_trust_anchor()` calls `load_own_repository_trust()`, which raises `TrustError('TRUST_MISSING')`, re-raised as `_DispatcherPreflightError('TRUST_MISSING')`.
     - `_bind_codex_native_session()` catches `_DispatcherPreflightError` (`code.startswith('TRUST_')`) and returns `'TRUST_MISSING'`.
     - For `opencode`, `_bind_direct_native_session()` raises `_D6SessionRefused('TRUST_MISSING')`, and `run_task_opencode_delegate()` sets `state='DEVELOPER_OUTCOME_UNKNOWN'` and `error_code='OPENCODE_D6_SESSION_REFUSED'` (exit code `1`).
     - For `agy`, `run_task_agy_delegate()` sees `binding != 'BOUND'`, leaves `executor_native_session` as `'UNKNOWN'`, and continues to record `DEVELOPER_RESPONDED`.
4. **Start of a Reviewer**:
   - In `review_dispatch.py` · `dispatch_review()`, `_preflight()` → `_select_reviewer()` → `_policy()` → `worker_dispatch.evaluate()` passes when `worker-dispatch.json` allows the Reviewer.
   - `dispatch_review()` then calls `_review_rules(repo_root)`, which calls `own_repository_rules.py` · `resolve_rules_main(repo_root)`.
   - With `LLMTOOL_PROJECT` set, `resolve_rules_main()` calls `load_own_repository_trust()` and raises `TrustError('TRUST_MISSING')`; `_review_rules()` catches `Exception` and refuses with `REVIEW_RULES_MAIN_UNREADABLE`.
5. **Debug run**:
   - In `high_debug.py` · `run_high_debug()`, `worker_dispatch.evaluate(worker_key, None, task_id)` passes when `worker-dispatch.json` allows the Debug worker.
   - With `LLMTOOL_PROJECT` set (`selected_project is not None`), `run_high_debug()` calls `_debug_rules(repo_root)`, which calls `own_repository_rules.py` · `resolve_rules_main(repo_root)` → `load_own_repository_trust()` → `TrustError('TRUST_MISSING')`.
   - `_debug_rules()` catches `Exception` and refuses with `HIGH_DEBUG_RULES_MAIN_UNREADABLE`.

This section applies where it differs from the text above.
