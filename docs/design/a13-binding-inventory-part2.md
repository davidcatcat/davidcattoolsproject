# A13 Binding Inventory, Part 2: OSR-06 to OSR-15

Item-level binding list for OSR-06 through OSR-15. Docs only: no code, CI,
runtime, release, or external-repository change is claimed.

- Read at main commit `7202eff67d08da6f4091e5a3b58bc003d5505f4e`
  (the Task `source_sha`).
- Sources: the five crosswalk notes linked below, the
  [count reconciliation](a13-inventory-count-reconciliation.md), and the
  code files named in the rows. No line numbers are used. The source notes
  carry their own older pins; each row below names the code as read at
  `7202eff6`, or says the file was not in the read list.
- The historical totals of **43 binding points** (#396, comment 6552370022,
  at historical main `e1387d8`) and **40 recheck rows** (18 resolved,
  8 partial, 13 still hard-coded, 1 gone; #2793 issue body) are **not
  reproduced** here. They cannot be recovered as item lists: the cited
  sources give aggregate counts only, in different counting units
  (inventory entries for 43; recheck rows for 40), and the reconciliation
  note records that the aggregates do not establish a one-to-one row
  mapping. No ID or count is inferred from them.
- This part holds **33 rows**: resolved **0**, partial **20**, still
  hard-coded **7**, gone **1**, unverified **5**.
- Coverage by OSR item: OSR-06 4, OSR-07 5, OSR-08 3, OSR-09 7, OSR-10 1,
  OSR-11 3, OSR-12 3, OSR-13 1, OSR-14 4, OSR-15 2.
- Formal review v1: every binding it named from the read list now has a row
  below, read from its own file. The additions are the OSR-09 lsof binding
  (`LSOF_CANDIDATES`, `_resolve_lsof`), the OSR-11 missing-root D6 CLI
  refusal (`create_worktree`, `_main`), and the OSR-12 `trust.load_trust`
  ownership and file-check boundary. The OSR-06 consumer statement and the
  OSR-10, OSR-11, OSR-12 and OSR-13 evidence/consumer fields are corrected
  against those files, and the OSR-08 installed-data row links the row it
  repeats.

Source notes: [registration and packaging](a13-osr-registration-packaging-crosswalk.md),
[CI and remote](a13-osr-ci-remote-crosswalk.md),
[runtime](a13-osr-runtime-crosswalk.md),
[four-row crosswalk](a13-osr-crosswalk.md), and
[configuration](a13-osr-config-crosswalk.md); the two row indexes are
[index](a13-osr-index.md) and [index part 2](a13-osr-index-part2.md).

## Rows

| source_id | location (file · function/constant) | binds_to | evidence_at_pinned_sha | consumer | disposition (state) | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| OSR-06 | `tools/llmtool/llmtool/project_context.py` · `ProjectContext.from_trust` | per the crosswalk note: exact configured repository slug for GitHub SSH and HTTPS origins | crosswalk note only; `project_context.py` is not in the read list at `7202eff6` | registration and origin-gated review flows | unverified — file not in read list; the note's statement is not code-verified | A13.1 | unverified — cited evidence carries no duplicate identity |
| OSR-06 | `tools/llmtool/llmtool/review_origins.py` · `origin_allowed` | per the crosswalk note: exact trust membership for an origin | crosswalk note only; `review_origins.py` is not in the read list at `7202eff6`; consumers were read | `review_authority.RegisteredAgent.__post_init__`; `task_review_collector.collect_local_facts` | unverified — source file not in read list; consumer calls are visible but the binding cannot be decided | A13.1 | unverified — cited evidence carries no duplicate identity |
| OSR-06 | `tools/llmtool/llmtool/review_origin_check.py` · `verify_review_repository_origin`, `verify_registered_agent_origin` | the selected project's exact allowed origins through `origin_url_check.verify_origin_urls` | read: `review_origin_check.py` at `7202eff6` | no caller appears in the read files; the pure checks are not called by `review_authority` or `task_review_collector`, which consume `review_origins` | partial — pure checks read; callers are not in the read files, and project registration and trust proof remain A13.1 | A13.1 | unverified — not the same binding as the OSR-06 `review_origins.py` row |
| OSR-06 | `tools/llmtool/llmtool/trust.py` · `_validate_schema` (`allowed_origins`), `_binding`, `verify_repository` | exact slug-derived SSH and HTTPS origins, the repository binding digest, and the checkout origin | read: `trust.py` at `7202eff6` | `config.repository_config`; `worker_dispatch._build_reference_patterns`; `d6_worktree_lifecycle.create_worktree`; `task_completion._trusted_slug` | partial — trust schema and origin binding read; the one-repository baseline remains, and project registration and trust proof remain A13.1 | A13.1 | unverified — source-side row, not a duplicate of its consumers |
| OSR-07 | `tools/llmtool/llmtool/ci_profile.py` · `CiProfile`, `default_profile` | this repository's CI check names and workflow file names (`check (Linux 3.14)`, `check (docs)`, `gateway tests (Linux 3.14)`, `ai-loop helper tests (Python 3.14)`, `check (macOS 3.13)`, `llmtool-linux-ci.yml`, `llmtool-mac-ci.yml`) | read: `ci_profile.py` at `7202eff6` | `task_completion._MAC_CHECK`; other merge and task readers named in the exit evidence are not in the read list | partial — literal names read; external repo CI trust and full evidence validation remain A13.1 and A13.2 | A13.1 (external repo CI trust) and A13.2 (full evidence validation) | unverified — no direct mapping |
| OSR-07 | `tools/llmtool/llmtool/task_completion.py` · `collect_github_evidence` (calls `_resolve_ci_profile`) | completion CI evidence to the resolved CI profile | read: `task_completion.py` at `7202eff6`; `_resolve_ci_profile` and `_collect_ci_evidence` live in `task_completion_part4.py`, not in the read list | completion gate | partial — caller read; the profile resolver and CI collector are not in the read list | A13.1 (external repo CI trust) and A13.2 (full evidence validation) | unverified — no direct mapping |
| OSR-07 | `tools/llmtool/llmtool/task_completion.py` · `_ci_trust`, `_not_run_checks` | `trust.json` `ci_trust` value | read: `task_completion.py` at `7202eff6` | completion gate and not-run check display | partial — `ci_trust` is read at use time; remote wait/rerun and combined evidence remain open | A13.1 (external repo CI trust) and A13.2 (full evidence validation) | unverified — no direct mapping |
| OSR-07 | `tools/llmtool/llmtool/task_completion.py` · `_GITHUB_ACTIONS_APP_ID` | fixed GitHub Actions app id `15368` | read: `task_completion.py` at `7202eff6`; `trust.py` `_validate_schema` read at `7202eff6` pins the same value | completion CI evidence; the consuming CI-evidence function is in `task_completion_part4.py`, not in the read files | partial — fixed pin read in both places; external CI evidence validation remains | A13.1 (external repo CI trust) and A13.2 (full evidence validation) | unverified — no direct mapping |
| OSR-07 | `tools/llmtool/llmtool/trust.py` · `_validate_schema` (`ci_trust`), `TrustConfig.ci_trust` | `ci_trust` mode, app id, workflow file and check names, and not-run checks | read: `trust.py` at `7202eff6` | `task_completion._ci_trust`; `task_completion._not_run_checks`; `_collect_ci_evidence` in `task_completion_part4.py`, not in the read list | partial — trust-side CI schema read; external repo CI trust and full evidence validation remain A13.1 and A13.2 | A13.1 (external repo CI trust) and A13.2 (full evidence validation) | unverified — source-side row, not a duplicate of `_ci_trust` |
| OSR-08 | `tools/llmtool/pyproject.toml` · `[tool.setuptools.data-files]` | per the crosswalk note: `worker-dispatch.json` as installed data | crosswalk note only; `pyproject.toml` is not in the read list at `7202eff6` | installer data declaration | unverified — file not in read list; no wheel or npm installation was read | A13.4 | unverified — cited evidence carries no duplicate identity |
| OSR-08 | `tools/llmtool/llmtool/developer_routes/__init__.py` · `load_route_config` | per the crosswalk note: `developer-routes.json` from the source layout by default | crosswalk note only; `developer_routes/__init__.py` is not in the read list at `7202eff6` | route and dispatch config loading | unverified — file not in read list; installed layout and artifact verification remain A13.4 | A13.4 | unverified — cited evidence carries no duplicate identity |
| OSR-08 | `tools/llmtool/llmtool/worker_dispatch.py` · `_installed_layout`, `_policy_candidates` | installed `worker-dispatch.json` under the `sysconfig` data directory, alongside source, package and per-user candidates | read: `worker_dispatch.py` at `7202eff6` | `_policy_path`, `evaluate_for`; the installer declaration is the OSR-08 `pyproject.toml` row | partial — installed-location candidate and layout decision read; no wheel or installed artifact was read, so A13.4 artifact verification remains | A13.4 | OSR-08 `pyproject.toml` `[tool.setuptools.data-files]` row — same data file, consumer side; not collapsed |
| OSR-09 | `tools/llmtool/llmtool/source_freshness.py` · `_fetch_origin_main` | bare `git` resolved from the process `PATH`, and the `origin` `main` ref | read: `source_freshness.py` at `7202eff6` | `source_freshness.source_freshness`, `require_fresh_source` | still hard-coded — bare `git` lookup and `origin/main` remain; the lsof half is a separate OSR-09 row | A13.4/A13.5 (handoff retained) | unverified — no historical matching-row linkage |
| OSR-09 | `tools/llmtool/llmtool/task_review_collector.py` · `_LocalGit.read` | fixed `/usr/bin/git` executable | read: `task_review_collector.py` at `7202eff6` | review collector Git reads | still hard-coded — fixed path binds to this Mac's Git; the gh and lsof constraints are separate OSR-09 rows | A13.4/A13.5 (handoff retained) | unverified — no historical matching-row linkage |
| OSR-09 | `tools/llmtool/llmtool/task_completion.py` · `_github_get` | `gh` from the fixed `_GH_PATH`; the repository slug is then read from trust | read: `task_completion.py` at `7202eff6` | `collect_github_evidence` and other completion reads | still hard-coded — the fixed `gh` lookup path remains; the slug is not hard-coded | A13.4/A13.5 (handoff retained) | unverified — no historical matching-row linkage |
| OSR-09 | `tools/llmtool/llmtool/task_completion.py` · `_git` | fixed `/usr/bin/git` and the fixed Git environment | read: `task_completion.py` at `7202eff6` | `collect_git_snapshot`, `_developer_changed_paths` and other completion Git reads | still hard-coded — fixed executable and `PATH` remain; no configured Git is consulted in this helper | A13.4/A13.5 (handoff retained) | unverified — separate fixed-path binding from the other OSR-09 rows |
| OSR-09 | `tools/llmtool/llmtool/trust.py` · `verify_repository` | `trust.tools["git"]` or the fixed fallback `/usr/bin/git`, with `PATH=/usr/bin:/bin` | read: `trust.py` at `7202eff6` | `trust.verify_repository` callers, which are not in the read files | still hard-coded — a configured tool may replace the fallback, but the fixed fallback and `PATH` remain; callers are not read | A13.4/A13.5 (handoff retained) | unverified — separate fixed-path binding from the other OSR-09 rows |
| OSR-09 | `tools/llmtool/scripts/d6_worktree_lifecycle.py` · `_run_git`, `_trusted_dispatcher_git` | fixed `/usr/bin/git` | read: `d6_worktree_lifecycle.py` at `7202eff6` | `create_worktree`, `_trusted_dispatcher_git`, D6 bootstrap | still hard-coded — the fixed executable remains in both Git helpers | A13.4/A13.5 (handoff retained) | unverified — separate fixed-path binding from the other OSR-09 rows |
| OSR-09 | `tools/llmtool/scripts/d6_worktree_lifecycle.py` · `LSOF_CANDIDATES`, `_resolve_lsof` | fixed `/usr/sbin/lsof` and `/usr/bin/lsof` candidates: the first regular file owned by root or this user and not group- or world-writable | read: `d6_worktree_lifecycle.py` at `7202eff6` | `_process_cwds` (through `_live_pids`, used by `_retire_plan` and `_execute_retire`) and `_process_open_files` (through `_worktree_holders`, used by `release_expired_lease`) | still hard-coded — the two fixed lsof paths remain; no configured lsof is consulted | A13.4/A13.5 (handoff retained) | unverified — separate fixed-path binding from the other OSR-09 rows |
| OSR-10 | `tools/llmtool/llmtool/config.py` · `inspect_config` | configured provider readiness and credential presence only, with no model call | read: `config.py` and `doctor.py` at `7202eff6` | `doctor.doctor_output` and `doctor.readiness` call `inspect_config` | partial — the offline projection and its doctor consumer are read; `a13-doctor-readiness-boundary.md` and PR #2849 are not in the read list, so live per-route readiness and strict overall remain unverified | A13.4/A13.5 (handoff retained) | unverified — no historical matching-row linkage |
| OSR-11 | `tools/llmtool/llmtool/config.py` · `_validate_repository` | repository slug, dispatch issue, and dispatch evidence PR; fixed `REPOSITORY_ERROR` refusal | read: `config.py` at `7202eff6` | `_apply_user` repository-fragment validation; the CLI caller is not in the read files | partial — fixed repository refusal read; the missing-root CLI refusal is a separate row below, and its note and PR #2852 are not in the read list | A13.1 | unverified |
| OSR-11 | `tools/llmtool/llmtool/worker_dispatch.py` · `_build_reference_patterns`, `evaluate_for` | exact repository slug, dispatch issue and dispatch evidence PR from owner trust, turned into allowed evidence URL patterns | read: `worker_dispatch.py` at `7202eff6` | `owner_comment_ref`, `_parse_policy`, `authorize_dispatch` | partial — exact reference construction and its repository-config consumer read; no live dispatch is claimed | A13.1 | unverified — consumer side of the OSR-11 repository configuration, not a repeated row |
| OSR-11 | `tools/llmtool/scripts/d6_worktree_lifecycle.py` · `create_worktree`, `_main` | a missing canonical root: the strict `Path.resolve` in `create_worktree` raises `FileNotFoundError`, and `_main` turns it into the fixed CLI refusal `D6_REPOSITORY_INVALID` | read: `d6_worktree_lifecycle.py` at `7202eff6` | the D6 lifecycle CLI (`_main`), which prints the sanitized refusal; no other caller is read | partial — the fixed missing-root refusal is read and scoped to the CLI; A13.1 runtime verification remains | A13.1 | unverified — distinct from the OSR-11 repository-config and worker-policy rows, not a duplicate |
| OSR-12 | `tools/llmtool/llmtool/config.py` · `repository_config` | repository identity from owner trust only, never from `config.yaml`; a legacy `repository` block is refused with `TRUST_LEGACY_REPOSITORY_CONFIG` | read: `config.py` at `7202eff6` | `worker_dispatch._build_reference_patterns` and `evaluate_for`; CLI callers are not in the read files | partial — the owner-trust read is read; the worker-policy read side is now read, and project binding remains A13.1 | A13.1 | unverified |
| OSR-12 | `tools/llmtool/llmtool/worker_dispatch.py` · `_policy_candidates`, `_read_policy_file`, `evaluate_for` | per-user, source, package and installed `worker-dispatch.json`, plus trusted repository reference patterns | read: `worker_dispatch.py` at `7202eff6` | `doctor._check_dispatch_policy`, `authorize_dispatch` | partial — policy path selection, bounded read and repository-config use read; project binding and user-scoped policy isolation remain A13.1/A13.4 | A13.1 | unverified — worker-policy read side of the OSR-12 `config.repository_config` row; not collapsed |
| OSR-12 | `tools/llmtool/llmtool/trust.py` · `load_trust` (with `_read_trust_bytes`, `_validate_schema`, `_validate_roots`) | this owner's `~/.config/llmtool/trust.json` read boundary: owner-only file (`0600`, one link, matching uid), final directory private (`0700`), no symlinked ancestor or `.git` directory, bounded size, re-read identity, and schema/root validation | read: `trust.py` at `7202eff6` | the OSR-12 repository-config and worker-policy rows above consume the loaded trust; this loader's direct call sites are not all in the read files | partial — the owner-only read and its ownership and file checks are read; project registration and trust proof remain A13.1 | A13.1 | unverified — distinct owner-trust read boundary, not a duplicate of the worker-policy row |
| OSR-13 | `tools/llmtool/llmtool/role_config.py` · `resolve_role` (not in read list); consumers `tools/llmtool/llmtool/review_dispatch.py` (not in read list), `review_authority.admit_reviewer_model`, `doctor._resolve_remote_account`, `config._apply_user` (read) | per the crosswalk note: configurable role-model lookup | consumer calls read at `7202eff6`; `role_config.py` and `review_dispatch.py` are not in the read list | review dispatch, reviewer model admission, remote Claude account resolution, and role configuration validation | partial — lookup side resolved per the note; remaining provider evidence stays open; the named source files were not read | A13.5 | unverified (raw ID unavailable) |
| OSR-14 | `tools/llmtool/llmtool/review_exchange.py` · `_context` | fixed session equality (`dev.session_id == reviewer.session_id`) and membership in `expect.authored_by` | read: `review_exchange.py` at `7202eff6` | review request and wait binding | partial — fixed session comparisons remain, kept separate from formal review | A13.5 | unverified (raw ID unavailable) |
| OSR-14 | `tools/llmtool/llmtool/review_exchange.py` · `prepare_request` | `CODEX_THREAD_ID` or fallback `dev.session_id`, and exact root equality | read: `review_exchange.py` at `7202eff6` | review-request preparation | partial — the fixed environment/session comparison remains | A13.5 | unverified (raw ID unavailable) |
| OSR-14 | `tools/llmtool/llmtool/review_authority.py` · `forbidden_review_sessions` | forbidden Reviewer sessions taken from `expect.agents` and `expect.authored_by`; no fixed identifier is added | read: `review_authority.py` at `7202eff6` | `ProductionReviewerLauncher._worker_launch` | gone — the fixed-ID binding is gone at this location, replaced by the context-derived set; fixed comparisons remain in `review_exchange._context` and `prepare_request` | A13.5 | unverified (raw ID unavailable) |
| OSR-14 | `tools/llmtool/llmtool/task_completion.py` · `collect_github_evidence` | Reviewer session ref and native session must differ from the executor or PM session; the Reviewer D6 head must equal the result SHA | read: `task_completion.py` at `7202eff6` | completion formal-review gate | partial — session-independence comparisons read; native-session evidence remains unverified and fixed comparisons remain in `review_exchange` | A13.5 | unverified — completion-side check, not a duplicate of the exchange rows |
| OSR-15 | `tools/llmtool/llmtool/pm_runtime.py` · `create_dedicated_pm` | per the crosswalk note: dedicated PM runtime selected as Claude or Codex | crosswalk note only; `pm_runtime.py` is not in the read list at `7202eff6` | PM runtime binding | unverified — file not in read list; the note's Claude-or-Codex statement is not code-verified, and no live access is asserted | A13.4 / A13.5 / A13.7 | unverified (raw ID unavailable) |
| OSR-15 | `tools/llmtool/llmtool/config.py` · `pm_claude_config_dir`, `_validate_pm_runtime` | PM Claude account directory from trusted user config only | read: `config.py` at `7202eff6` | PM runtime (the `pm_runtime.py` consumer is not in the read list) | partial — trusted user-config binding read; clean-installed diagnostics and real user-owned runtime proof remain open | A13.4 / A13.5 / A13.7 | unverified (raw ID unavailable) |

## Limits

- Every OSR item from OSR-06 to OSR-15 has at least one row; none is
  omitted.
- OSR-09's lsof half is read from `d6_worktree_lifecycle.py`:
  `LSOF_CANDIDATES` and `_resolve_lsof` are consumed by `_process_cwds` and
  `_process_open_files`. The Git rows and the one `gh` row carry the rest
  of the OSR-09 part; the older `a13-tool-lookup-boundary.md` link and PR
  #2850 are not in the read list and are not relied on.
- The OSR-11 missing-root refusal is read from `d6_worktree_lifecycle.py`
  (`create_worktree`, `_main`), and the OSR-12 trust loader is read from
  `trust.py` (`load_trust` with its ownership and file checks). No row says
  a file is outside the read list when that file is in it.
- Rows marked unverified name the file that was needed and missing from the
  read list; nothing about those files' code is asserted.
- `duplicate_of` is unverified for rows whose source notes record no
  duplicate identity. The OSR-08 installed-data row links the pyproject row
  it repeats, and the related OSR-06, OSR-09, OSR-11, OSR-12 and OSR-14
  rows say why they are not duplicates; no row is collapsed into another.
- This list is not the 43 binding points and not the 40 recheck rows. It is
  the set of OSR-06 to OSR-15 bindings visible in the read files and in the
  five crosswalk notes; the historical totals stay unrecovered.
- No line numbers, runtime validation, test run, or A13 closure is claimed.

## Gates

- Exact-head hosted docs check.
- Formal review by codex-reviewer.
