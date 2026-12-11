# A13 Binding Inventory, Part 2: OSR-06 to OSR-15

Item-level binding list for OSR-06 through OSR-15. Docs only: no code, CI,
runtime, release, or external-repository change is claimed.

- Read at main commit `340ac5ac9b252f06227769d575ab59a810ee6333`
  (the Task `source_sha`).
- Sources: the five crosswalk notes linked below, the
  [count reconciliation](a13-inventory-count-reconciliation.md), and the
  code files named in the rows. No line numbers are used. The source notes
  carry their own older pins; each row below names the code as read at
  `340ac5ac`, or says the file was not in the read list.
- The historical totals of **43 binding points** (#396, comment 6552370022,
  at historical main `e1387d8`) and **40 recheck rows** (18 resolved,
  8 partial, 13 still hard-coded, 1 gone; #2793 issue body) are **not
  reproduced** here. They cannot be recovered as item lists: the cited
  sources give aggregate counts only, in different counting units
  (inventory entries for 43; recheck rows for 40), and the reconciliation
  note records that the aggregates do not establish a one-to-one row
  mapping. No ID or count is inferred from them.
- This part holds **21 rows**: resolved **0**, partial **11**, still
  hard-coded **3**, gone **1**, unverified **6**.
- Coverage by OSR item: OSR-06 3, OSR-07 4, OSR-08 2, OSR-09 3, OSR-10 1,
  OSR-11 1, OSR-12 1, OSR-13 1, OSR-14 3, OSR-15 2.

Source notes: [registration and packaging](a13-osr-registration-packaging-crosswalk.md),
[CI and remote](a13-osr-ci-remote-crosswalk.md),
[runtime](a13-osr-runtime-crosswalk.md),
[four-row crosswalk](a13-osr-crosswalk.md), and
[configuration](a13-osr-config-crosswalk.md); the two row indexes are
[index](a13-osr-index.md) and [index part 2](a13-osr-index-part2.md).

## Rows

| source_id | location (file · function/constant) | binds_to | evidence_at_pinned_sha | consumer | disposition (state) | target_milestone | duplicate_of |
|---|---|---|---|---|---|---|---|
| OSR-06 | `tools/llmtool/llmtool/project_context.py` · `ProjectContext.from_trust` | per the crosswalk note: exact configured repository slug for GitHub SSH and HTTPS origins | crosswalk note only; `project_context.py` is not in the read list at `340ac5ac` | registration and origin-gated review flows | unverified — file not in read list; the note's statement is not code-verified | A13.1 | unverified — cited evidence carries no duplicate identity |
| OSR-06 | `tools/llmtool/llmtool/review_origins.py` · `origin_allowed` | per the crosswalk note: exact trust membership for an origin | crosswalk note only; `review_origins.py` is not in the read list at `340ac5ac`; consumers were read | `review_authority.RegisteredAgent.__post_init__`; `task_review_collector.collect_local_facts` | unverified — source file not in read list; consumer calls are visible but the binding cannot be decided | A13.1 | unverified — cited evidence carries no duplicate identity |
| OSR-06 | `tools/llmtool/llmtool/review_origin_check.py` · `verify_review_repository_origin`, `verify_registered_agent_origin` | the selected project's exact allowed origins through `origin_url_check.verify_origin_urls` | read: `review_origin_check.py` at `340ac5ac` | review worktree and registered-agent origin gates | partial — pure checks read; project registration and trust proof remain A13.1; callers are not in the read files | A13.1 | unverified — cited evidence carries no duplicate identity |
| OSR-07 | `tools/llmtool/llmtool/ci_profile.py` · `CiProfile`, `default_profile` | this repository's CI check names and workflow file names (`check (Linux 3.14)`, `check (docs)`, `gateway tests (Linux 3.14)`, `ai-loop helper tests (Python 3.14)`, `check (macOS 3.13)`, `llmtool-linux-ci.yml`, `llmtool-mac-ci.yml`) | read: `ci_profile.py` at `340ac5ac` | `task_completion._MAC_CHECK`; other merge and task readers named in the exit evidence are not in the read list | partial — literal names read; external repo CI trust and full evidence validation remain A13.1 and A13.2 | A13.1 (external repo CI trust) and A13.2 (full evidence validation) | unverified — no direct mapping |
| OSR-07 | `tools/llmtool/llmtool/task_completion.py` · `collect_github_evidence` (calls `_resolve_ci_profile`) | completion CI evidence to the resolved CI profile | read: `task_completion.py` at `340ac5ac`; `_resolve_ci_profile` and `_collect_ci_evidence` live in `task_completion_part4.py`, not in the read list | completion gate | partial — caller read; the profile resolver and CI collector are not in the read list | A13.1 (external repo CI trust) and A13.2 (full evidence validation) | unverified — no direct mapping |
| OSR-07 | `tools/llmtool/llmtool/task_completion.py` · `_ci_trust`, `_not_run_checks` | `trust.json` `ci_trust` value | read: `task_completion.py` at `340ac5ac` | completion gate and not-run check display | partial — `ci_trust` is read at use time; remote wait/rerun and combined evidence remain open | A13.1 (external repo CI trust) and A13.2 (full evidence validation) | unverified — no direct mapping |
| OSR-07 | `tools/llmtool/llmtool/task_completion.py` · `_GITHUB_ACTIONS_APP_ID` | fixed GitHub Actions app id `15368` | read: `task_completion.py` at `340ac5ac` | completion CI evidence; the consuming function is not in the read files | partial — fixed pin read; external CI evidence validation remains | A13.1 (external repo CI trust) and A13.2 (full evidence validation) | unverified — no direct mapping |
| OSR-08 | `tools/llmtool/pyproject.toml` · `[tool.setuptools.data-files]` | per the crosswalk note: `worker-dispatch.json` as installed data | crosswalk note only; `pyproject.toml` is not in the read list at `340ac5ac` | installer data declaration | unverified — file not in read list; no wheel or npm installation was read | A13.4 | unverified — cited evidence carries no duplicate identity |
| OSR-08 | `tools/llmtool/llmtool/developer_routes/__init__.py` · `load_route_config` | per the crosswalk note: `developer-routes.json` from the source layout by default | crosswalk note only; `developer_routes/__init__.py` is not in the read list at `340ac5ac` | route and dispatch config loading | unverified — file not in read list; installed layout and artifact verification remain A13.4 | A13.4 | unverified — cited evidence carries no duplicate identity |
| OSR-09 | `tools/llmtool/llmtool/source_freshness.py` · `_fetch_origin_main` | bare `git` resolved from the process `PATH`, and the `origin` `main` ref | read: `source_freshness.py` at `340ac5ac` | `source_freshness.source_freshness`, `require_fresh_source` | still hard-coded — bare `git` lookup and `origin/main` remain; the lsof half is not in the read list | A13.4/A13.5 (handoff retained) | unverified — no historical matching-row linkage |
| OSR-09 | `tools/llmtool/llmtool/task_review_collector.py` · `_LocalGit.read` | fixed `/usr/bin/git` executable | read: `task_review_collector.py` at `340ac5ac` | review collector Git reads | still hard-coded — fixed path binds to this Mac's Git; gh and lsof constraints are not in the read list | A13.4/A13.5 (handoff retained) | unverified — no historical matching-row linkage |
| OSR-09 | `tools/llmtool/llmtool/task_completion.py` · `_github_get` | `gh` from the fixed `_GH_PATH` and the repository slug from trust | read: `task_completion.py` at `340ac5ac` | `collect_github_evidence` and other completion reads | still hard-coded — fixed lookup path and trust slug remain | A13.4/A13.5 (handoff retained) | unverified — no historical matching-row linkage |
| OSR-10 | `tools/llmtool/llmtool/config.py` · `inspect_config` | configured provider readiness and credential presence only, with no model call | read: `config.py` at `340ac5ac` | readiness projection; the doctor consumer is not in the read files | unverified — `inspect_config` read, but no read file shows the doctor consuming it; `a13-doctor-readiness-boundary.md` and PR #2849 are not in the read list | A13.4/A13.5 (handoff retained) | unverified — no historical matching-row linkage |
| OSR-11 | `tools/llmtool/llmtool/config.py` · `_validate_repository` | repository slug, dispatch issue, and dispatch evidence PR; fixed `REPOSITORY_ERROR` refusal | read: `config.py` at `340ac5ac` | repository config validation; the CLI caller is not in the read files | partial — fixed repository refusal read; the missing-root CLI refusal note and PR #2852 are not in the read list | A13.1 | unverified |
| OSR-12 | `tools/llmtool/llmtool/config.py` · `repository_config` | repository identity from owner trust only, never from `config.yaml`; a legacy `repository` block is refused with `TRUST_LEGACY_REPOSITORY_CONFIG` | read: `config.py` at `340ac5ac` | repository identity consumers; callers are not in the read files | partial — the owner-trust read is read; the worker-policy read side is not in the read list | A13.1 | unverified |
| OSR-13 | `tools/llmtool/llmtool/role_config.py` · `resolve_role` (not in read list); consumer `tools/llmtool/llmtool/review_dispatch.py` (not in read list) and `review_authority.admit_reviewer_model` (read) | per the crosswalk note: configurable role-model lookup | consumer read at `340ac5ac`; `role_config.py` and `review_dispatch.py` are not in the read list | review dispatch and reviewer model admission | partial — lookup side resolved per the note; remaining provider evidence stays open; the named source files were not read | A13.5 | unverified (raw ID unavailable) |
| OSR-14 | `tools/llmtool/llmtool/review_exchange.py` · `_context` | fixed session equality (`dev.session_id == reviewer.session_id`) and membership in `expect.authored_by` | read: `review_exchange.py` at `340ac5ac` | review request and wait binding | partial — fixed session comparisons remain, kept separate from formal review | A13.5 | unverified (raw ID unavailable) |
| OSR-14 | `tools/llmtool/llmtool/review_exchange.py` · `prepare_request` | `CODEX_THREAD_ID` or fallback `dev.session_id`, and exact root equality | read: `review_exchange.py` at `340ac5ac` | review-request preparation | partial — the fixed environment/session comparison remains | A13.5 | unverified (raw ID unavailable) |
| OSR-14 | `tools/llmtool/llmtool/review_authority.py` · `forbidden_review_sessions` | forbidden Reviewer sessions taken from `expect.agents` and `expect.authored_by`; no fixed identifier is added | read: `review_authority.py` at `340ac5ac` | `ProductionReviewerLauncher._worker_launch` | gone — the fixed-ID binding is gone at this location, replaced by the context-derived set; fixed comparisons remain in `review_exchange._context` and `prepare_request` | A13.5 | unverified (raw ID unavailable) |
| OSR-15 | `tools/llmtool/llmtool/pm_runtime.py` · `create_dedicated_pm` | per the crosswalk note: dedicated PM runtime selected as Claude or Codex | crosswalk note only; `pm_runtime.py` is not in the read list at `340ac5ac` | PM runtime binding | unverified — file not in read list; the note's Claude-or-Codex statement is not code-verified, and no live access is asserted | A13.4 / A13.5 / A13.7 | unverified (raw ID unavailable) |
| OSR-15 | `tools/llmtool/llmtool/config.py` · `pm_claude_config_dir`, `_validate_pm_runtime` | PM Claude account directory from trusted user config only | read: `config.py` at `340ac5ac` | PM runtime (the `pm_runtime.py` consumer is not in the read list) | partial — trusted user-config binding read; clean-installed diagnostics and real user-owned runtime proof remain open | A13.4 / A13.5 / A13.7 | unverified (raw ID unavailable) |

## Limits

- Every OSR item from OSR-06 to OSR-15 has at least one row; none is
  omitted.
- OSR-09's lsof half has no code file in the read list. The crosswalk links
  `a13-tool-lookup-boundary.md` and PR #2850, neither of which is in the
  read list, so no lsof row is written; the two Git rows and the one `gh`
  row carry the OSR-09 part.
- Rows marked unverified name the file that was needed and missing from the
  read list; nothing about those files' code is asserted.
- `duplicate_of` is unverified for every row, as the source notes record;
  no row is collapsed into another here.
- This list is not the 43 binding points and not the 40 recheck rows. It is
  the set of OSR-06 to OSR-15 bindings visible in the read files and in the
  five crosswalk notes; the historical totals stay unrecovered.
- No line numbers, runtime validation, test run, or A13 closure is claimed.

## Gates

- Exact-head hosted docs check.
- Formal review by codex-reviewer.
