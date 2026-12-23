# A13.5 on main: user-owned providers and execution environment, and what is missing (#2793)

Gap note for row A13.5 of the [Roadmap](../../tools/llmtool/ROADMAP.md),
read at `3c236853a7af56f6eb42280976a654e00ab02a0c`. The Task named main
`a09fdc5c` for its starting facts; the difference between the two was not
examined. The older notes
[a13-5-provider-inventory.md](a13-5-provider-inventory.md) and
[a13-5-review-family-options.md](a13-5-review-family-options.md) were written
between 2026-11-30 and 2026-12-02 and describe older code. Where they differ,
this page describes the later code.

File names without a folder are in `tools/llmtool/llmtool/`. **UNKNOWN** means
the deciding code was not read. This page changes no code and decides nothing
for the Owner.

**In short.** Single-AI mode, the user-level place catalogue and deployment
settings, remote host execution with multiple places and named stop outcomes,
and per-Task usage export are on main. Setup planning still omits several
providers and `reviewers.json`, `worker_dispatch.py` still carries hardcoded
repository references for `gw-agent`, `ci_profile.py` and
`test_place_selection.py` still carry fixed CI workflow and check names, and
`developer.run_place` covers only `claude` and `opencode`.

## 1. What does each A13.5 item on main

| Item | What does it | State |
| --- | --- | --- |
| GitHub sign-in | `github_identity.py`: `github_identity`, `ai_gh_config_dir` and `ai_github_env` isolate the AI `gh` directory and Git environment, reading logins from `load_owner_anchors`. `github_identity_readiness.py`: `github_identity_readiness` checks anchors and directory ownership without reading secrets. `doctor.py`: `_check_github_identity` reports readiness. `user_config_plan.py` does not create anchors or sign-in state. | partly |
| AI CLIs and providers | `role_config.py`: `resolve_role` and `validate_role_config` resolve accounts and models for `ROUTE_ROLES` and `REGISTRY_ROLES`. `doctor.py`: `_check_agent_clis` and `_check_developer_routes` check CLI presence and route config. `user_config_plan.py` (`_plan_routes`) plans only `agy` and existing `gw-agent`, and `validate_role_config` only admits `claude` and `codex` account kinds. Route adapters (`agy.py`, `claude.py`, `opencode_direct_developer.py`) are UNKNOWN. | partly |
| Roles and routes from settings, all paused | `policy_template.py`: `build_all_paused_policy` builds an all-`PAUSED` policy. `worker_dispatch.py`: `_parse_policy` and `evaluate_for` read per-user `worker-dispatch.json` in installed mode. `roles_cli.py`: `role_lines` and `run_roles` list resolved roles; `doctor.py` (`_roles_report_json`) and `setup` include it. `worker_dispatch.py` still requires `decided_by` Owner and hardcodes `gw-agent` refs (`_GW_AGENT_PAUSED_REF`, `_GW_AGENT_OWNER_REF`). | partly |
| Single-AI mode | `single_ai_mode.py`: `enabled` reads the policy and `~/.config/llmtool/single-ai-mode.json` (`user_setting_enabled`, `setting_path`), and `same_family_allowed` answers same-family admission. `user_config_plan.py` (`_check_document`, `_plan_single_ai_mode`) plans `single-ai-mode.json`. | done |
| One source for Reviewer setting | `reviewer_setting.py`: `reviewers` reads `~/.config/llmtool/reviewers.json` for `security` and `formal` kinds. `reviewer_families.py`: `REVIEWER_FAMILIES`, `head_writer_families` and `reviewer_allowed_for_families` check writer families. `user_config_plan.py` does not plan `reviewers.json`, and `review_dispatch.py` / `repair_policy.py` wiring is UNKNOWN. | partly |
| Developer execution place (hosts and places) | `place_catalogue.py`: `_checked_route` and `check_planned_catalogue` validate `places.json` (`local`, `ssh`, `ci`, `capacity`). `developer_place_selection.py`: `select` and `_deployment_selection` select places and hosts from `places.json` and `deployment.json`; `remote_route_setting.py` (`read_route_setting`) retires old route files. `user_config_places_plan.py`: `plan_extra_files` plans both files. `place_run.py` (`run`) and `remote_developer_run.py` (`run_remote_developer`) run locally or on hosts. Wiring across all Developer routes in `task_submission_cli.py` is UNKNOWN. | partly |
| Test back end chosen separately | `test_place_selection.py`: `read` and `Selection` read `tests.exact_head` from the settings pair separately from Developer places. `developer_place_selection.py`: `Selection.in_run_tests` and `Selection.test_place` decide in-run vs test-request routing. `test_place_selection.py` (`read`) still refuses any `ci` place whose workflow differs from `migration.WORKFLOW`. | partly |
| Named outcomes (full host, unreachable host, cut link) | `remote_developer_run.py`: `_admit_host_place` and `run_remote_developer` return `REMOTE_HOST_BUSY` or `REMOTE_HOST_HELD` (`NOT_LAUNCHED`) when full, `prep.get('code')` (`HOST_FAILED` fallback) when unreachable, and `REMOTE_PROCESS_CLEANUP_UNCONFIRMED` or `REMOTE_REMOVAL_UNCONFIRMED` with a persisted per-place hold when the link cuts. `place_run.py` (`run`) never retries an `UNCERTAIN` run. | done |
| Record of where each run ran | `developer_run_place.py`: `mac`, `host`, `host_named` and `opencode` record `developer.run_place` (`MAC` or `HOST` with alias or 1-based position, never addresses or paths), but `PROFILES` only covers `claude` and `opencode`. `place_run.py` (`_record`) records `executor` (`local` or `prepared`) and `launch_state`, not the place name or alias. `developer_place_selection.py` (`record`) writes `command-ability-<assignment_id>.json` with the place name. | partly |
| Usage readable from records | `usage_export.py`: `record_rows`, `build_rows` and `main` export per-Task UTC-window CSV rows for PM, Developer, Reviewer and High Debug roles from `TaskStore.scan_records`, reporting `REPORTED` or `UNKNOWN` token counts. `worker_availability.py` (`worker_key`, `FRESH_FOR`) tracks quota/route observations; `worker_availability_quota` details are UNKNOWN. | partly |
| No Owner host, company model or fixed CI template | `ci_profile.py` (`default_profile`, `HOSTED_TEST_WORKFLOW_PATH`, `HOSTED_TEST_RUNNER_LABEL`) hardcodes Owner CI check names and workflow files, and `test_place_selection.py` (`read`) enforces `migration.WORKFLOW` on `ci` places. `worker_dispatch.py` hardcodes `_GW_AGENT_PAUSED_REF` and `_GW_AGENT_OWNER_REF` and keeps `company-gw` in `WORKERS`. No real machine host name was found in the read modules. | partly |

## 2. Would the present code show the exit evidence?

### Independent identity completes the loop in single-AI mode and with several AIs

**Not shown yet; setup planning, policy references and `reviewers.json` leave
gaps.** Single-AI mode (`single_ai_mode.py`: `enabled`,
`user_setting_enabled`) can be turned on from `~/.config/llmtool/single-ai-mode.json`
and planned by `user_config_plan.py` (`_plan_single_ai_mode`). Role resolution
(`role_config.py`: `resolve_role`), `roles_cli.py` (`run_roles`), and
`github_identity_readiness.py` (`github_identity_readiness`) work without
Owner paths.

Three places stop a smooth independent-user setup and loop in the read modules:

- `user_config_plan.py` (`_plan_routes`) only creates `agy` and updates an
  already-present `gw-agent` entry; it does not plan `claude`,
  `codex-developer` or `opencode` routes, nor `reviewers.json`
  (`reviewer_setting.py`), nor `owner-anchors.json` (`github_identity.py`).
- `role_config.py` (`validate_role_config`) only admits `claude` and `codex`
  account kinds; account and credential isolation for `agy` and `opencode` is
  not modelled there.
- `worker_dispatch.py` (`_parse_policy`) requires `decided_by` to be `Owner`
  (except a hardcoded `PM` pause for `gw-agent`) and validates `evidence`
  against `repository_config()` (`_dispatch_repository` reads
  `_own_repository_config` when a project is selected).

### Remote Developer run with more than one place and a second host

**Mechanism is on main; route-wide wiring is partly UNKNOWN.**
`place_catalogue.py` (`_checked_route`) validates `capacity` per `ssh` place,
and `remote_developer_run.py` (`_admit_host_place`, `run_remote_developer`)
admits concurrent runs up to `places` using per-place locks and holds
(`_acquire_host_lock`, `_persist_host_hold`). `developer_place_selection.py`
(`_deployment_selection`) builds ordered `entries` across multiple hosts
(`several=True`) and optional local `overflow`. `doctor.py`
(`_remote_probe_line`, `_remote_opencode_probe_line`) probes remote `claude`
and `opencode` CLIs. Whether `task_submission_cli.py` and the `agy` or
`codex-developer` routes wire `developer_place_selection.select` and
`place_run.run` end-to-end is UNKNOWN in the read files.

### Host outcomes, diversion, place record and hardcoded defaults

- **Full host:** `remote_developer_run.py` (`_admit_host_place`,
  `run_remote_developer`) returns `ok=False`, `launch_state='NOT_LAUNCHED'` and
  code `REMOTE_HOST_BUSY` (all places locked) or `REMOTE_HOST_HELD` (an
  unconfirmed prior cleanup hold remains). `place_run.py` (`run`) never
  retries. Diversion to another host or local overflow happens only where the
  user configured multiple places or `overflow` in `deployment.json`
  (`developer_place_selection.py`: `_deployment_selection`;
  `developer_run_place.py`: `AttemptCounter`, `opencode`).
- **Unreachable host:** `remote_developer_run.py` (`run_remote_developer`)
  stops in `remote_run_dir.prepare`, returning `ok=False`,
  `launch_state='NOT_LAUNCHED'` and `prep.get('code')` (defaulting to
  `remote_run_dir.HOST_FAILED`; exact `remote_run_dir` codes are UNKNOWN). In
  `doctor.py` (`_execute_remote_probe`), SSH exit `255` returns
  `REMOTE_HOST_UNAVAILABLE` and timeout returns `REMOTE_DOCTOR_TIMEOUT`. Whether
  a Developer route diverts on an unreachable host is UNKNOWN in the read
  modules; for tests, `test_place_selection.py` (`Selection.next_host`) diverts
  only on an already-authorized repeat after `TIMEOUT` or `UNAVAILABLE` with
  `SSH_FAILED` or `SSH_UNAVAILABLE`.
- **Cut link during a run:** `remote_developer_run.py` (`run_remote_developer`,
  `_attempt_cancel_claim`, `_persist_host_hold`) and `place_run.py`
  (`PreparedExecutor.start`, `PreparedExecutor.clean`) mark `launch_state` as
  `LAUNCH_STATE_UNCERTAIN` (or `LAUNCH_STATE_LAUNCHED` if proven started),
  attempt `_attempt_cancel_claim` against `launch_record_path`, persist a
  per-place hold if cleanup or cancellation is unconfirmed, and return `ok=False`
  with `REMOTE_PROCESS_CLEANUP_UNCONFIRMED` (or `REMOTE_REMOVAL_UNCONFIRMED`)
  and `process_cleanup_confirmed=False`. `place_run.py` (`run`) never repeats
  an `UNCERTAIN` run.
- **Where a run records its place:** `developer_run_place.py` (`mac`, `host`,
  `host_named`, `opencode`, `valid`) records `developer.run_place` as `MAC` or
  `HOST` (with `alias` or 1-based `position`, never an address, user or path),
  for `PROFILES` `('claude', 'opencode')` only. `place_run.py` (`_record`)
  records `executor` (`local` or `prepared`) and `launch_state`, without the
  place `id` or `alias`. `developer_place_selection.py` (`record`) writes
  `command-ability-<assignment_id>.json` with `Decision.evidence.place`.
- **Remaining Owner/company/fixed defaults in read modules:** `ci_profile.py`
  (`HOSTED_TEST_WORKFLOW_PATH`, `HOSTED_TEST_RUNNER_LABEL`, `_DEFAULT_MAC_LABEL`,
  `default_profile`) names fixed workflow files and CI check names;
  `test_place_selection.py` (`read`) rejects any `ci` place whose `workflow`
  differs from `migration.WORKFLOW`; `worker_dispatch.py` hardcodes
  `_GW_AGENT_PAUSED_REF` and `_GW_AGENT_OWNER_REF` to the Owner repository
  issue and keeps `company-gw` in `WORKERS`. No real machine host name was
  found in the read modules.

## 3. The missing part, smallest first

File lists cover the modules read; each code piece also writes its own tests.

| # | Outcome | Files written | Waits for |
| --- | --- | --- | --- |
| 1 | `test_place_selection.read` accepts any valid `ci` workflow configured in `places.json`, and `ci_profile.py` no longer forces Owner check or workflow names as the product default. | `ci_profile.py`, `test_place_selection.py` | Nothing |
| 2 | `worker_dispatch._parse_policy` validates `gw-agent` against `_build_reference_patterns()` like every other worker, removing `_GW_AGENT_PAUSED_REF` and `_GW_AGENT_OWNER_REF` from product code. | `worker_dispatch.py` | Nothing |
| 3 | `user_config_plan.py` plans optional `~/.config/llmtool/reviewers.json` (`reviewer_setting.py`) so setup configures the one Reviewer source without hand edits. | `user_config_plan.py` | Confirming `review_dispatch.py` and `repair_policy.py` read `reviewer_setting.reviewers` |
| 4 | `user_config_plan.py` and `role_config.py` support planning and validating user-owned `claude`, `codex-developer`, `opencode` and `agy` configurations cleanly. | `user_config_plan.py`, `role_config.py` | Owner questions 2 and 3 |
| 5 | `developer.run_place` (`developer_run_place.py`) and `place_run._record` record the run's place for every Developer route, not only `claude` and `opencode`. | `developer_run_place.py`, `place_run.py` | Confirming `task_submission_cli.py` route wiring |
| 6 | The real A13.5 exit-evidence run: independent identity, single-AI and multi-AI loops in an external project, remote Developer run with >1 place and a second host, full/unreachable/cut-link outcomes and usage export. | Run record; no code | Pieces 1 to 5; Owner questions 1 to 4 |

## Advisor rulings, 2026-12-22

1. Piece 1 is not an A13.5 piece: the hosted test workflow and the check
   names in `ci_profile.py` serve llmtool's own exact-head test and its own
   CI. A registered project does not use them; its checks are the ones it
   declares, by the A13.2 work. It is left as it is.
2. Piece 2 is narrowed: a home LLM entry that is allowed needs one exact
   reference to llmtool's own repository, in `worker_dispatch.py`, so a user
   of another repository can never allow that Worker. For llmtool's own
   repository the exact reference stays, because it records one Owner
   decision; for another repository the entry follows the same rule as every
   other Worker. It waits for the Owner's answer whether the home LLM is in
   scope for other users.
3. Piece 3 can go: `review_dispatch.py` reads the Reviewer setting through
   `reviewer_setting.py` for the security and the formal review.
4. Piece 5 can go after the pieces that change `task_submission_cli.py`
   now: the Codex, AGY and home LLM routes run on the user's own machine and
   record no place.

These points are rulings and readings on main `f2959fdf`; none of the
pieces is merged as of 2026-12-22.

## State on main, 2026-12-22

1. Piece 3 is merged by pull request 4806, merge 2a1aebcc: the plan and the
   apply step of the user configuration can set the user's choice of
   Reviewers in `reviewers.json`.
2. Piece 1 is not done, by ruling 1 above.
3. Piece 5 is not started: it follows after pull request 4810, because both
   change the same module.
4. Pieces 2 and 4 wait for the answers of the Owner to the questions below,
   and piece 6, the run for the exit evidence, comes last.

Where it differs from the text above, this section applies.

## Answers of the Owner, 2026-12-23

On 2026-12-23 the Owner answered the questions in one sentence, all as
recommended (recorded on issue 2793, comment 7958670100):

1. **Question 1 — Answered:** a user with one AI may let the same AI do the
   security review of rule files in an own project, marked as same-AI, while
   llmtool's own repository keeps a different AI.
2. **Question 2 — Answered:** other users may allow their own Workers in local
   settings without a link, and all starts paused.
3. **Question 3 — Partly answered, partly open:** the home LLM (`gw-agent`) is
   not offered to others in version 1 and stays paused. **Still open:** the
   source of the sign-in settings for `opencode` and `agy`, which is a
   technical point of the Advisor; this part is settled now, see point 6 of
   the section State on main, 2026-12-23.
4. **Question 4 — Settled without a new answer:** remote hosts are shown for
   one CLI, by the A13.5 row of the Roadmap.

## State on main, 2026-12-23

1. Piece 2 is done in another form than the table says: pull request 4857,
   merge 8c2738d5, lets a user of an installed llmtool allow or pause an own
   Worker in the local settings without a link to GitHub, while a source
   checkout refuses such a row; in an installed copy the home LLM can only be
   paused. The two fixed references for the home LLM stay in the code, because
   they serve llmtool's own repository. This does not work yet for a user who
   has only an installed copy: the dispatch check reads llmtool's own trust
   file first, and only a source checkout has it, so every Worker is refused
   there. The change that removes this is in work under issue 2793 and is not
   merged on the main that this section describes.
2. Of piece 4, the setup part is merged by pull request 4853, merge
   e6cf242d: the setup input can write the routes `agy`, `claude` and
   `opencode` and the model and the time limit of the three Reviewer roles and
   the two Debug roles. Setup has no input for a `codex-developer` route.
3. Piece 5 is merged by pull request 4854, merge 4eb88d65: the record of a
   Codex, AGY or home LLM run says that it ran on the user's own machine once
   the provider's program was started, and a run refused before the start has
   no record. For these three routes the named host is refused, because they
   always run on the user's machine; the records of Claude and OpenCode are as
   they were, and an older record without the place is still valid.
4. Piece 6, the run for the exit evidence, is not made; it comes last.
5. Automatic tests show points 1 and 2; no real run of an allowed Worker in an
   installed copy is recorded.
6. The open part of question 3 (the source of the sign-in settings for `opencode`
   and `agy`) is settled by the Advisor; see
   [a13-5-signin-sources-2793.md](a13-5-signin-sources-2793.md).
7. The answer to question 1 is in the code by pull request 4894, merge
   96c0c547: in single-AI mode the security review of a user's own registered
   project may be done by the AI that wrote the change, when no allowed
   Reviewer of another family exists, and the verdict carries the
   same-family label. For llmtool's own repository a different AI stays
   necessary, also when that repository is registered as a project. A missing
   label, or any point that cannot be read, refuses as before. The question
   is answered in `same_family_verdict.py`. Not done yet: project advance
   does not start such a security review by itself. Automatic tests show this
   point; no real run is recorded.

Where it differs from the text above, this section applies.

## Questions only the Owner can answer

All four questions are answered — the answers of the Owner, 2026-12-23, record
each one — and this text is kept as the record of what was asked.

1. In single-AI mode, may a same-family Reviewer also perform the security
   review of rule files, or must rule-file security review remain cross-family?
   **Note:** answered by the Owner on 2026-12-23, yes in a user's own
   project, marked as same-AI; in llmtool's own repository a different AI
   stays necessary.
2. Should `worker_dispatch._parse_policy` continue to require `decided_by`
   Owner and repository issue/PR evidence URLs for an independent user's local
   `worker-dispatch.json`, or should a user-owned dispatch format be accepted?
   **Note:** answered by the Owner on 2026-12-23, users may allow their own
   Workers in their local settings without a link, and all starts paused.
3. Which configuration source is authoritative for a new user's `opencode` and
   `agy` credentials (`config.yaml` vs `places.json`), and is `gw-agent`
   in scope for independent users or `PAUSED` by default?
   **Note:** the home LLM is not offered to others in version 1 and stays
   paused, answered by the Owner on 2026-12-23; the source of the sign-in for
   `opencode` and `agy` is settled by the Advisor in the page
   [a13-5-signin-sources-2793.md](a13-5-signin-sources-2793.md) in the same
   folder, linked there.
4. For A13.5 exit evidence, must a remote-host run with more than one place and
   a second host be shown for every Developer CLI, or is showing it for one CLI
   enough?
   **Note:** settled without a new answer, remote hosts are shown for one CLI.
