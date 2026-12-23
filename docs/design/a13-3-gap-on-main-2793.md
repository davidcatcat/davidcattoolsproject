# A13.3 on main: what keeps two projects apart, and what is missing (#2793)

Gap note for row A13.3 of the [Roadmap](../../tools/llmtool/ROADMAP.md),
read at `8503bfab31c4be5144984100148253da5044fcd6`. The Task named main
`007e62e9` for its starting facts; the difference between the two was not
examined. The notes
[a13-3-state-inventory.md](a13-3-state-inventory.md) and
[a13-3-keying-options.md](a13-3-keying-options.md) are older than most of the
code below. Where they differ, this page describes the later code.

File names without a folder are in `tools/llmtool/llmtool/`. **UNKNOWN** means
the deciding code was not read. "The selected project" is the one named by
`LLMTOOL_PROJECT` for one process, so two projects are worked on at once by two
processes. This page changes no code and decides nothing for the Owner.

**In short.** One shared Task store with a project on each record already keeps
Tasks, evidence and publishing apart. One collision was found: a worktree name
used by one project cannot be used by another. The idle route reminder can also
call a busy Worker idle, and nothing read compares the GitHub sign-in with the
project.

## 1. What keeps two projects apart now

| Item | What does it | State |
| --- | --- | --- |
| Tasks | `task_store.py`, `TaskStore.create`, stamps the selected project on a new record, and `TaskStore._update_record` keeps it unchangeable. `TaskStore._read_at` refuses another project's record and `TaskStore.task_ids` leaves it out, through `TaskStore._matches_project` and `resolve_task_project_binding` in `task_project_binding.py`. | done |
| Leases | `task_store.py`: `TaskStore.advance_lease` and `TaskStore.direct_dispatch_lease` lock by Task ID, which is random. The worktree binding (`TaskStore._d6_commit`) goes by worktree name alone, across all projects (section 2). | partly |
| Worktrees | `task_submission_cli.py`, `_project_worktree`, needs the Task and the worktree record to name the same project. `task_advance.py`, `_project_registration_refusal`, also needs the project's own repository. `task_end_worktrees.py`, `_handle`, keeps a worktree of another project. The name collision remains. | partly |
| Policies | `project_active_selection.py`, `load_selected`, reads one project's registered trust and refuses changed bytes. `task_advance.py`, `_load_project`, takes permissions, target branch and checks from it. `review_dispatch.py`, `_refuse_unless_project_allows`, applies the allowed providers to Reviewers; no such check was found for Developers in `task_submission_cli.py`, and the Developer route modules are UNKNOWN. | partly |
| Credentials | `project_publish.py`, `project_publish_gh`, uses one sign-in and is given no project. `ProjectTrustConfig` (`project_active_selection.py`) and `ProjectMode` (`task_advance.py`) do not carry the registered GitHub identity. Any check inside `project_git_network.py` is UNKNOWN. | missing |
| Logs | `review_dispatch.py`, `_refusal_receipt_path`, names receipts by Task ID, head and version, so they do not collide, but they hold no project. PM session history is kept per PM session (inventory, `pm_runtime.py`; not read again). | partly |
| Evidence | `project_check_store.py`, `_parse_record`, refuses a record whose project, Task, head or trust digest differs. `task_advance.py`, `_ProjectReview`, ties a review to the project's own pull request. | done |
| Budgets | Repairs are counted from the selected project's Tasks only: `task_submission_cli.py`, `_check_delegate_repair_cap`, through `TaskStore.completion_d6_task_ids`. The repair limit itself is one setting for all (`run_budget`, imported by `review_repair.py`). No spending or token limit per project was found in the modules read. | partly |

Shared hosts do not arise yet: `_refuse_project_remote_claude` and
`_refuse_project_remote_opencode_at_delegate` in `task_submission_cli.py` refuse
a project Task on a remote host.

## 2. Would the present code show the exit evidence?

### Two authorized repositories, the second begun while the first is open

**Not shown yet; no block was found in the code read if worktree names
differ.** One project has run to a merge
([project-checks-status-2793.md](project-checks-status-2793.md)). A second needs
an authorized, registered repository. An open Task of the first project does not
appear in the second's lists.

### Equal issue and branch numbers do not collide

**Issue and branch: no collision in the Task store or in publishing.
Worktree name: it collides.**

- **Same Issue number.** The number is a plain field (`_record_pm_create` in
  `task_submission_cli.py`), and no store lookup by it was found in the modules
  read. Two Tasks may hold the same one. Which repository the number is looked up
  in is UNKNOWN for `task github-events` (`run_task_github_events` hands over to
  `github_events.py`) and for `task high-debug --issue`. The workflow-file grant
  takes the number together with the worktree's root and head
  (`task_submission_cli.py`); its check is UNKNOWN.
- **Same branch name.** Each project publishes to its own repository address
  (`project_publish.py`, `ProjectTarget` and `project_publish_runner`), and the
  pull request is looked up and matched in that repository
  (`task_advance.py`, `_project_publish_pr`). Equal pull request numbers are also
  safe, because every call names the repository. Branch creation is in the
  lifecycle script and is UNKNOWN.
- **Same worktree name.** The second Task is refused with
  `TASK_D6_BINDING_SCAN_FAILED`. In `task_store.py`, `_d6_scan_holders` looks at
  every project's records, finds the name, and then reads that record with
  `TaskStore.get`. That read refuses another project's record, and the scan
  reports it as a failed scan. This happens before it asks whether the first Task
  still holds the worktree, so **a finished Task blocks the name too**, for as
  long as its record names it. Tasks of llmtool's own repository block a project
  in the same way. A probe of this function with made-up records gave this result
  for a pending and a finished Task, and no refusal for a different name.
  `_d6_refuse_locked_holders` reads through `TaskStore.get` in the same way.
  Reviewer worktrees have random names (`dispatch_review` in
  `review_dispatch.py`), so they are not expected to meet this. The cleanup at
  Task end reads the registry of one repository
  (`task_end_worktrees.py`, `default_environment`), so it does not mix the two.

### Evidence and credentials of another project are rejected

**Evidence: yes, by the checks below. Credentials: no.** With one shared sign-in
there is no "other project's credential" to recognise, and no comparison with the
registered identity was found.

What a command answers when the Task is not of the selected project:

| Place | Answer |
| --- | --- |
| Any command that names the Task (`_command_store` in `task_submission_cli.py`, `TaskStore.check_command_project`), or reads it (`TaskStore.get`); also with no project selected | `PROJECT_CONTEXT_MISMATCH` |
| Advance, if reached (`_project_mode` in `task_advance.py`) | `PROJECT_MODE_MISMATCH` |
| Developer start in another project's worktree (`_project_worktree` in `task_submission_cli.py`) | `D6_PROJECT_TASK_MISMATCH` |
| Review dispatch (`_review_project_config` in `review_dispatch.py`) | `REVIEWER_D6_PROJECT_MISMATCH` |
| Check record (`_parse_record` in `project_check_store.py`) | `PROJECT_CHECK_MISMATCHED` |
| Worktree at Task end (`_handle` in `task_end_worktrees.py`) | kept, `PROJECT_MISMATCH` |

### Shared records: mixed or not, and is it harmful?

| Record | Now | Judgement |
| --- | --- | --- |
| PM inbox events (`active_pm_inbox.py`, `_session_records`) | Only the selected project's Tasks of this PM session. | Not mixed. A PM with two projects must read or wait once for each; the other project's events are not announced. |
| Developer assignments (`TaskStore.get_developer_assignments`) | All projects. A live one is compared by worktree name and repository together (`TaskStore.record_developer_assignment`). | No collision. Whether the inbox shows another project's assignments is UNKNOWN (`developer_assignment_inbox.py`). |
| Idle route reminder (`idle_route_reminder.py`, `_scan_pass` and `_route_view`) | Runs come from the selected project only; assignments, quota and pauses come from all. | **Harmful.** A Worker busy for the first project is shown as idle to the second, and the first's stale runs are hidden. Whether a later step stops a second start is UNKNOWN. |
| Tasks that need the PM (`idle_route_reminder.py`, `pm_needed`) | Selected project only. | Right. |
| Reminder times (`active_pm_inbox.py`, `_remind_pm_needed`) | Kept by route, with no project. | Minor: a reminder in one project can hold back the other's for its 30-minute limit, if both use one notes file (`idle_route_notes.py`, UNKNOWN). |
| Quota and pause (`TaskStore.record_worker_observation`) | One entry per Worker and layer, for all projects. | Right: the Workers and their accounts are shared. |

**One more risk to check.** After a closed Task, `run_task_advance`
(`task_submission_cli.py`) runs the gw-agent session cleanup with a store that
sees only the selected project. The inventory says the session folders are named
by worktree name under one shared folder. Whether the cleanup can treat another
project's folder as abandoned is UNKNOWN (`gw_agent_sessions.py`).

## 3. The missing part, smallest first

The single store with a project on each record stays. No fact read here requires
a store for each project; separate stores would also split the shared quota and
pause records. File lists cover the modules read; each code piece also writes its
own tests.

| # | Outcome | Files written | Waits for |
| --- | --- | --- | --- |
| 1 | The same worktree name in two projects binds in both. A readable record of another project is not a holder; an unreadable record still refuses, and one writer per worktree stays true inside a project. | `task_store.py` (`_d6_scan_holders`, `_d6_refuse_locked_holders`) | Confirming that two projects cannot register the same repository (`project_root_uniqueness.py`, not read) |
| 2 | The idle route reminder counts runs of every project as busy or stale, giving only route and Task ID. Tasks that need the PM stay per project. | `idle_route_reminder.py`, `task_store.py` (a narrow read across projects) | Piece 1, only because both write `task_store.py` |
| 3 | The gw-agent cleanup is shown to leave other projects' session folders alone, or is corrected; equal worktree names do not share a folder. | None if already safe; else `gw_agent_sessions.py` and perhaps the gw-agent route module | Reading those modules. Needed before gw-agent is used with equal names |
| 4 | A Developer start refuses a provider the project does not allow, by the rule Reviewers already follow. | `task_submission_cli.py` | Confirming the route modules do not already do it |
| 5 | Before a project's push, pull request, review comment or merge, the signed-in GitHub account must be the one registered for that project; otherwise a fixed refusal. | `project_active_selection.py`, `task_advance.py`, `project_publish.py`, perhaps `project_git_network.py` | Owner question 3; reading `project_git_network.py` |
| 6 | One test with two throwaway projects in one store: equal Issue, branch and worktree names, each evidence refusal once, the sign-in refusal once. The repository used by the Issue commands is settled here. | A new test module; `github_events.py` only if it reads the wrong repository | Pieces 1 to 5 |
| 7 | The real run: a Task in the second repository is begun while one in the first is open, and both finish. The result is recorded. | A record of the run; no code | Pieces 1 to 6; Owner questions 1 and 2 |

Piece 7 could run earlier with different worktree names, but it would then not
show the equal-name part. A project column in logs and a spending limit for each
project are left out: no exit evidence sentence asks for them (Owner question 4).

## Advisor rulings, 2026-12-22

1. **Piece 1 is narrowed.** A worktree name stays unique among the live Tasks
   of all projects, because the session folders and the other per-user state
   are named by it. Only an ended Task of another project no longer blocks the
   name. Two live Tasks sharing a name are not built. The test of piece 6 uses
   equal Issue numbers and equal branch names, not equal worktree names.
2. **Registration is already the guard.** `project_register_plan.py` refuses
   two projects with the same repository or with overlapping roots.
3. **Piece 3 is settled by reading `gw_agent_sessions.py`.** The cleanup of
   the home LLM sessions takes the session of an open Task of another project
   for an abandoned one and removes it after seven still days. It is a
   defect, and it gets its own correction.
4. **Piece 2 needs no change of the Task store**, because the store already
   has a listing and a raw read without the project rule.

These points are the rulings and the readings. None of the three pieces is
merged as of the date of this section.

## State on main, 2026-12-22

1. Piece 1 is merged by pull request 4794, merge `e4bb4310`: a worktree name
   held by a Task of another project blocks only while that Task still holds
   it.
2. Piece 2 is merged by pull request 4807, merge `21163e6b`: the idle route
   reminder counts the runs of every project.
3. Piece 3 is merged by pull request 4795, merge `69649c24`: the cleanup of
   the home LLM sessions keeps the session of another project's Task.
4. Piece 4 is merged by pull request 4810, merge `66462b87`, and the start
   of a Developer refuses an AI service that the selected project does not
   allow; Piece 6 is merged by pull request 4812, merge `f4651af5`, as one
   test with two projects in one store, without its sign-in part, which waits
   with piece 5.
5. Pieces 5 and 7 wait for the answers of the Owner to the questions below.

Where it differs from the text above, this section applies.

## Answers of the Owner, 2026-12-23

On 2026-12-23 the Owner answered the questions in one sentence, all as
recommended (recorded on issue 2793, comment 7958670100):

1. **Question 1 — Answered:** the second repository is a new small private one
   made only for this, and llmtool may register, publish to and merge in this
   one.
2. **Question 2 — Answered:** both are registered outside repositories;
   llmtool's own repository was not chosen for it.
3. **Question 3 — Answered:** both projects use the same GitHub account, and an
   account that is not the registered one is refused.
4. **Question 4 — Answered:** no money or token limit for each project in
   version 1; the present repair limits and usage on each Task are enough.

No question on this page remains open.

## State on main, 2026-12-23

1. Piece 5 is merged by pull request 4881: before a push, a pull request, a
   comment or a merge, `task_advance.py` compares the GitHub account the
   project is registered for with the AI account in the settings of this
   machine; another account is refused with `PROJECT_GITHUB_IDENTITY_MISMATCH`
   and an account that cannot be read with `PROJECT_IDENTITY_UNVERIFIED`.
2. The tests of this refusal are in `test_project_account_match_2793.py`, so
   the sign-in part that piece 6 left open is shown there; no real run has
   shown it.
3. Piece 7, the real run with two projects, is the only piece left; it is run
   R2 of the acceptance plan
   [a13-7-acceptance-plan-draft.md](a13-7-acceptance-plan-draft.md) in the same
   folder, linked there, and it comes after run R1.

Where it differs from the text above, this section applies.

## Questions only the Owner can answer

All four questions are answered, and the text is kept as the record of what
was asked.
