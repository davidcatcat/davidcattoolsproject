# A13.0 Exit Evidence Matrix

Closure matrix only. Maps the approved A13.0 exit checklist to existing
evidence and the exact remaining PM checks. No new policy, no new
requirements, no implementation; not a design note and not a rollout
runbook.

The page also holds the [closure check of A13.6 and A13.7 for llmtool
0.1.0](#closure-check-of-a136-and-a137-for-llmtool-010) and the
[closure check of A13.1 to A13.5 for llmtool
0.1.0](#closure-check-of-a131-to-a135-for-llmtool-010) at its end.

- Pinned main: `4ffd749a95b313591c383b13e1148d80c9704cca`.
- Authority: issue #2793, comment 7210501920; Roadmap A13.0 exit.
- Advisor-verified snapshot facts, recorded as supplied.
- Merge window: main's first-parent history read by the Advisor on
  2026-12-12; the complete 41-merge list is placed below.

## Outstanding rows (closure-blocking order)

Closure is pending. These rows are outstanding, in the order they block
closure; the Matrix gives each row's evidence and exact gap.

1. Traceable inventory — the item-level mapping of the 43 binding points and
   40 recheck rows is not done; only admitted aggregates are recorded.
2. Real profile wiring and non-default regression — combined remote R1+R2
   evidence and PM verification on a pinned main are pending; the 2026-12-04
   to 2026-12-09 window adds documentation only.
3. Migration / rollback — PM confirmation that both checklists are on main
   and that their four gaps stay recorded is pending.

The fourth row, Test mode interface handoff, is met (see the Matrix).

Later dated follow-ups supersede the Matrix text where they conflict:
#2837 closed unmerged and is replaced by #2950; the non-default CI name
workflow and test-path regression sub-item is mapped to merged test modules
in the 2026-11-28 third update; and the ProjectContext deferral is recorded
by #2914. Row status is checked against repository snapshot
`38a3176106c26964adcbf46c8201f3ad6f9b5baf`; the earlier pinned main
`4ffd749a95b313591c383b13e1148d80c9704cca` stays the historical source
snapshot.

Admitted source notes (linked; their tables are not copied here):
- [a13-inventory-count-reconciliation.md](./a13-inventory-count-reconciliation.md)
  — admitted aggregates and the outstanding item-level mapping.
- [a13-profile-wiring-evidence.md](./a13-profile-wiring-evidence.md) —
  recorded wiring subset by merged PR, with profile source
  `tools/llmtool/llmtool/ci_profile.py` (`CiProfile`, `default_profile`).

## Matrix

| Exit item | Existing evidence | Missing evidence | Next objective PM check |
|---|---|---|---|
| **Outstanding.** Traceable inventory | #2842 merged: inventory counts verified at the snapshot; admitted aggregates recorded in the linked reconciliation note. The two OSR row index notes, [a13-osr-index.md](./a13-osr-index.md) and [a13-osr-index-part2.md](./a13-osr-index-part2.md), give each of the 27 deduplicated OSR identifiers a row. | The 43 binding points and the 40 recheck rows are not mapped item by item; the full item-level row mapping stays outstanding, and no IDs or counts beyond the admitted aggregates are asserted. | PM completes the crosswalk rows using the admitted minimum fields; until a verified record exists, row-level mapping stays unverified. |
| **Outstanding.** Real profile wiring and non-default regression | #2838 merged: wiring subset recorded in the linked wiring index (named consumer modules and named regression test modules per merged PR). #2890 merged (merge SHA `9b5730a7`): the blank CI profile identifier regression, carried by the existing regression test [test_ci_profile_bounds.py](../../tools/llmtool/tests/test_ci_profile_bounds.py); its matrix shows constructor rejection coverage only: an empty or all-space identifier in any `CiProfile` field is refused with the fixed error code `CI_PROFILE_NAME_INVALID`, non-printable and 101-character names are refused, and 100-character names are accepted (name validation in `_validate_name`, profile source `tools/llmtool/llmtool/ci_profile.py`). No test run is claimed. | #2837: the dated 2026-11-29 follow-up note below supersedes the earlier statement in this row that #2837 was still open and records its replacement. #2843 is an interface note, not proof that EC2 wiring ran. Subsequently mapped in the dated follow-ups (no test run claimed): the non-default CI name workflow and test-path regression and the missing- or ambiguous-settings refusal cases in the 2026-11-28 third update, duplicate-check-name refusal in the CI repair path by #2932, and the ProjectContext deferral by #2914, which stays open. The remaining gap is combined remote R1+R2 evidence and PM verification on a pinned main. No runtime claim is made for unstated checks. | Remaining PM check: checks the combined remote R1+R2 evidence against the wiring index; until then wiring evidence stays the #2838 subset. Already mapped in the dated follow-ups, not re-opened here: the non-default CI name workflow and test-path regression, the missing- or ambiguous-settings refusal tests (invalid-name refusal is the #2890 matrix; profile source `tools/llmtool/llmtool/ci_profile.py`, name validation in `_validate_name`), and the recorded ProjectContext deferral (placed outside this wiring subset in the linked note). None of these is claimed to have run. |
| **Outstanding.** Migration / rollback | 2026-11-29: the #2836 obligation was handed to the independent line by the Owner (relayed on #2793) and is delivered as two checklists: [rollout and rollback](a13-profile-wiring-revision-rollback.md) and [verification](a13-profile-wiring-verification.md). They replace PR #2945. | No rollback drill was run or is demanded. The checklists record four procedure gaps (install pin writer, revert commit step, runtime profile loading, train slice isolation) as gaps, not as done. | PM checks that the two checklists are merged on main and that their gaps stay recorded; no further runbook Task is needed for this row. |
| **Met.** Test mode interface handoff | #2834 merged: test mode interface; requirement recorded in `docs/design/a13-test-execution-modes.md` (revised 2026-11-28 per [PR #2923](https://github.com/davidcatcat/davidcattoolsproject/pull/2923) and Owner record [#2793 comment 7236027900](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7236027900): supersedes only the one-mode-per-project exclusivity in favor of zero, one, or multiple explicitly selected checks with one mode per automated check and no fallback, separate manual acceptance, the no-test `NOT_TESTED` path, evidence binding, and mandatory independent review and merge gates; runner-kind boundary in `tools/llmtool/llmtool/test_profile.py` `TestProfile.kind_for`, `default_profile`, evidence binding, and historical evidence stay binding). Per [Issue #3560](https://github.com/davidcatcat/davidcattoolsproject/issues/3560), the delivery order is push and open PR, `pre-review exact-head` tests on the PR head (runs before a PR exists are outside the first version), independent formal review, then remaining gates and merge; for this repository, `pre-review exact-head` chooses `remote` (EC2 over SSH, staying the Owner-environment default) or optional `github` (hosted) by explicit configuration, and the 2026-11-30 ruling ([historical ruling: #1019 comment 7273924781](https://github.com/davidcatcat/davidcattoolsproject/issues/1019#issuecomment-7273924781), which closed the "GitHub pre-PR" option) is withdrawn for this design while historical evidence stays as recorded. | Full mode implementation is A13.2, outside the A13.0 exit. The 2026-11-28 revision takes effect for A13.2 implementation only after formal review. | PM records the A13.2 scope for full mode implementation and verifies formal review of the 2026-11-28 revised notes before any A13.2 implementation; A13.0 hands off at the merged interface and declares no runtime validation or exit closure. |

### Dated follow-up note (2026-11-28)

Follow-up to the "Real profile wiring and non-default regression" row: the
profile refusal coverage recorded for that row now also includes
(no runtime validation is claimed; closure remains pending):
- [PR #2911](https://github.com/davidcatcat/davidcattoolsproject/pull/2911),
  merged as `ee0c1bf0`: added `TestProfile` constructor refusal for
  non-iterable entry containers with the fixed error code
  `TEST_PROFILE_INVALID` (test profile source
  `tools/llmtool/llmtool/test_profile.py`).
- [PR #2919](https://github.com/davidcatcat/davidcattoolsproject/pull/2919),
  head `c1240594`, awaiting formal review: extends the `TestProfile`
  constructor refusal to compiled bytes regex patterns.

### Dated follow-up note (2026-11-28, update)

Update to the dated 2026-11-28 note above: the merged facts below are
recorded as supplied (no test run, runtime validation, or exit closure
is claimed; closure stays pending; #2836 and #2837 remain open and
unmerged; the pinned main
`4ffd749a95b313591c383b13e1148d80c9704cca` remains unchanged as the
source snapshot):
- [PR #2869](https://github.com/davidcatcat/davidcattoolsproject/pull/2869),
  merged as `6b473b4f`: inventory rows OSR-16, OSR-23, OSR-25 in
  `a13-osr-platform-crosswalk.md`.
- [PR #2870](https://github.com/davidcatcat/davidcattoolsproject/pull/2870),
  merged as `2268ba77`: the two dry-run findings in
  `a13-dry-run-acceptance-crosswalk.md`.
- [PR #2914](https://github.com/davidcatcat/davidcattoolsproject/pull/2914),
  merged as `54b6031d`: the deferred ProjectContext consumers in
  `a13-project-context-consumer-handoff.md`; the explicit deferral of
  unwired ProjectContext consumers is recorded there, correcting the
  prior statement that it was not recorded.
- [PR #2912](https://github.com/davidcatcat/davidcattoolsproject/pull/2912),
  merged as `d1427b5c`: production refusal of double-leading-slash
  project roots on POSIX, with tests.
- [PR #2919](https://github.com/davidcatcat/davidcattoolsproject/pull/2919),
  merged as `ad367ece`: production constructor refusal of compiled
  bytes patterns, with tests; correcting the statement in the dated
  note above (dated 2026-11-28) that #2919 (head `c1240594`) was
  awaiting formal review.

### Dated follow-up note (2026-11-28, second update)

Update to the dated 2026-11-28 notes above: the merged fact below is
recorded as supplied (no test run, runtime validation, or exit closure
is claimed; closure stays pending; the pinned main
`4ffd749a95b313591c383b13e1148d80c9704cca` remains unchanged as the
source snapshot):
- [PR #2926](https://github.com/davidcatcat/davidcattoolsproject/pull/2926),
  merged as `250d9212`: `test_hosted_ci_repair.py` now covers,
  through `failure_for_task`, refusal of a missing, raising or
  wrong-type CI profile and of a substituted Linux workflow file or
  check name the trust settings do not contain, each without a
  GitHub read. Test code only. Refusal of duplicate check names is
  not covered.

### Dated follow-up note (2026-11-28, third update)

Update to the dated 2026-11-28 notes above: this note maps only the
regression and refusal sub-requirements of the "Real profile wiring and
non-default regression" row to the merged test modules below, all in
`tools/llmtool/tests`, recorded as supplied (no test run, runtime
validation, or exit closure is claimed); the deferral of unwired
ProjectContext consumers is recorded in the earlier update above through
PR #2914.
- Non-default CI name workflow and test-path regression evidence:
  substituted CI profile coverage in
  `test_a13_ci_profile_wiring.py`
  ([PR #2824](https://github.com/davidcatcat/davidcattoolsproject/pull/2824)),
  `test_a13_ci_profile_wiring_merge.py` (PR #2827, restored lookup PR
  #2884) and `test_a13_ci_profile_wiring_train.py`
  ([PR #2930](https://github.com/davidcatcat/davidcattoolsproject/pull/2930),
  merged as `c0684d9e`); and substituted test directory execution in the
  group `NonDefaultDirectoryExecutionTests` of
  `test_a13_test_profile_wiring.py` (changed by
  [PR #2925](https://github.com/davidcatcat/davidcattoolsproject/pull/2925),
  merged as `495f20b6`).
- Missing- or ambiguous-settings refusal evidence: invalid or ambiguous CI
  profile refusal in `test_a13_ci_profile_wiring.py` (PR #2824, extended by
  PR #2872 for one workflow file in both roles),
  `test_a13_ci_profile_wiring_merge.py` (PR #2827, restored lookup PR
  #2884) and `test_a13_ci_profile_wiring_train.py` (PR #2930, merged as
  `c0684d9e`); the group `RefusalTests` of
  `test_a13_test_profile_wiring.py` (changed by
  [PR #2825](https://github.com/davidcatcat/davidcattoolsproject/pull/2825),
  merged as `d3594f48`, and
  [PR #2919](https://github.com/davidcatcat/davidcattoolsproject/pull/2919),
  merged as `ad367ece`; PR #2925 did not change it); and duplicate CI check
  name refusal in the CI repair path only
  ([PR #2932](https://github.com/davidcatcat/davidcattoolsproject/pull/2932),
  merged as `05e96294`), which refines the duplicate-check-name statement
  in the second update above for that CI repair path.

Outstanding for the row: PR #2837 is open and the combined remote
evidence follows it; PM verification on a pinned main is pending.

### Dated follow-up note (2026-11-29)

Update to the "Real profile wiring and non-default regression" row: the
facts below are recorded as supplied (no test run, runtime validation,
or exit closure is claimed; closure stays pending):
- [PR #2950](https://github.com/davidcatcat/davidcattoolsproject/pull/2950),
  merged as `499ca239c30aa3375490005553db8ca422d8e2ca`: delivers the task
  advance CI wait, rerun and failure routing slice that reads the CI
  profile, with a new wiring regression test module.
- PR #2837 is closed unmerged and replaced by PR #2950.

This note supersedes the earlier statements that PR #2837 is open and
that the row is outstanding on it. The combined remote evidence and PM
verification on a pinned main are still pending.

### Dated follow-up note (2026-11-29, update)

Update to the "Real profile wiring and non-default regression" row:
this note records only the two merged A13.0 slices below and nothing
else, each as supplied (no test run, runtime validation, or exit
closure is claimed; closure stays pending on R1 and R2):
- [PR #2955](https://github.com/davidcatcat/davidcattoolsproject/pull/2955),
  merged as `a2cf0ea3`, titled "Read scope advice searches the
  TestProfile test locations": the module
  `read_scope_advice.py`, function `referencing_tests`; the regression
  test module `test_a13_read_scope_profile.py`, function
  `test_non_default_profile_directory_is_searched`.
- [PR #2956](https://github.com/davidcatcat/davidcattoolsproject/pull/2956),
  merged as `b26a297e`, titled "Executor test evidence paths come from
  the TestProfile": the module
  `executor_test_evidence.py`, function `expected_remote_modules`; the
  regression test module `test_executor_test_evidence.py`, function
  `test_remote_paths_come_from_the_default_test_profile`.

### Dated follow-up note (2026-12-04)

Follow-up to the "Real profile wiring and non-default regression" row:
this note records the two merged wiring slices below, which merged on
2026-12-03, each as supplied, and claims default-profile evidence only:
non-default-profile evidence, runtime validation and exit closure are
not claimed (no test run is claimed; closure stays pending):
- [PR #3317](https://github.com/davidcatcat/davidcattoolsproject/pull/3317),
  merged as `ad66d34a`: the modules `merge_train_eligibility.py` and
  `task_completion.py` take their default CI check names from the CI
  profile; the regression test module `test_ci_check_names_3313.py`.
- [PR #3341](https://github.com/davidcatcat/davidcattoolsproject/pull/3341),
  merged as `f1d034d9`: the module `task_advance.py` takes its default CI
  check names and its default Mac workflow path from the CI profile; the
  regression test module `test_advance_ci_profile_defaults_2793.py`.

### Dated follow-up note (2026-12-04, update)

Follow-up to the "Real profile wiring and non-default regression" row:
this note records, from the dated follow-up (2026-12-04) of
`a13-project-context-consumer-handoff.md`, the present state of the
deferred ProjectContext consumers. That follow-up is pinned to main
`8077b12f3e250c0b4aa81562d807ef21da2bf764` and records the present
state of main at the pin named there. All statements below are taken
from that follow-up and are recorded as supplied (no test run, runtime
validation, or exit closure is claimed):

- The source search of main at the pin found five production importers
  of `tools/llmtool/llmtool/project_context.py`:
  `tools/llmtool/llmtool/d6_origin_binding.py`,
  `tools/llmtool/llmtool/project_bootstrap_gate.py`,
  `tools/llmtool/llmtool/project_context_adapter.py`,
  `tools/llmtool/llmtool/d6_tooling_override.py` and
  `tools/llmtool/llmtool/d6_project_context.py`, each described in
  that follow-up from its source at the pin as to what it imports and
  what it uses it for.
- No module under `tools/llmtool/llmtool`, `tools/llmtool/scripts` or
  `scripts` imports any of the five importers, so there is still no
  wired ProjectContext consumer in production code, and the deferral of
  unwired ProjectContext consumers recorded in the linked exit evidence
  and in the phase handoffs of the handoff note therefore stays open.
  The deferral is unchanged.

The merged facts below are recorded as supplied (no test run, runtime
validation, or exit closure is claimed):
- [PR #3464](https://github.com/davidcatcat/davidcattoolsproject/pull/3464),
  merged as `d9725298`: changed only
  `a13-project-context-consumer-handoff.md`.
- [PR #3466](https://github.com/davidcatcat/davidcattoolsproject/pull/3466),
  merged as `3ef61aef`: changed only
  `a13-project-context-consumer-handoff.md`.
- [PR #3469](https://github.com/davidcatcat/davidcattoolsproject/pull/3469),
  merged as `ebfaa5c4`, titled "the A13 profile wiring index agrees with
  the exit evidence note": changed only
  `a13-profile-wiring-evidence.md`.

## Merge window 2026-12-04 to 2026-12-09

The 41 merges below are the complete list the Advisor read from main's
first-parent history on 2026-12-12 (pull request, day, subject), recorded as
supplied. Each is placed under the exit row it serves or marked as serving
none; none is left unknown. A placement records the merge only: it changes no
decision and closes nothing. An ellipsis marks a supplied subject that is
truncated. `tools/llmtool/ROADMAP.md` still carries a 2026-12-04 status
snapshot.

### Real profile wiring and non-default regression — outstanding

Five merges, documentation only. The row stays outstanding on the combined
remote R1+R2 evidence and PM verification on a pinned main.

- [PR #3456](https://github.com/davidcatcat/davidcattoolsproject/pull/3456)
  (2026-12-04): recorded the two merged CI-name wiring slices in
  `docs/design/a13-exit-evidence.md`.
- [PR #3464](https://github.com/davidcatcat/davidcattoolsproject/pull/3464)
  (2026-12-04): dated follow-up on the present importers in
  `docs/design/a13-project-context-consumer-handoff.md`; the ProjectContext
  deferral stays open.
- [PR #3466](https://github.com/davidcatcat/davidcattoolsproject/pull/3466)
  (2026-12-04): that follow-up describes the two importers it had only named,
  in `docs/design/a13-project-context-consumer-handoff.md`.
- [PR #3469](https://github.com/davidcatcat/davidcattoolsproject/pull/3469)
  (2026-12-04): `docs/design/a13-profile-wiring-evidence.md` agrees with this
  note; documentation, not new wiring evidence.
- [PR #3473](https://github.com/davidcatcat/davidcattoolsproject/pull/3473)
  (2026-12-04): `docs/design/a13-exit-evidence.md` records the 2026-12-04
  handoff follow-up.

### Test mode interface handoff — met

Met, with evidence on main in `docs/design/a13-test-execution-modes.md`
(revised 2026-11-28 per [PR #2923](https://github.com/davidcatcat/davidcattoolsproject/pull/2923))
and the runner-kind boundary in `tools/llmtool/llmtool/test_profile.py`
(`TestProfile.kind_for`, `default_profile`). The twelve merges below are
#3560 delivery-order and exact-head check-flow slices; the matrix row already
cites #3560. They extend the merged interface and claim no runtime validation
or exit closure.

- [PR #3568](https://github.com/davidcatcat/davidcattoolsproject/pull/3568)
  (2026-12-05): #3560 S0 — five non-rule documents state the real order (PR,
  then exact-head tests, then review).
- [PR #3584](https://github.com/davidcatcat/davidcattoolsproject/pull/3584)
  (2026-12-05): #3560 S0 rule files — `AGENTS.md`, the ai-team-delivery skill
  and its PM continuation page.
- [PR #3600](https://github.com/davidcatcat/davidcattoolsproject/pull/3600)
  (2026-12-05): #3560 S1 part A — task advance chooses the exact-head test
  backend from an explicit self-development setting.
- [PR #3605](https://github.com/davidcatcat/davidcattoolsproject/pull/3605)
  (2026-12-06): #3560 S1 part B — an unreachable or persistently busy EC2
  test backend stops with the explicit …
- [PR #3613](https://github.com/davidcatcat/davidcattoolsproject/pull/3613)
  (2026-12-06): #3560 S2 part 1 — one local self-development check on an
  exact exported commit, as a standalone …
- [PR #3626](https://github.com/davidcatcat/davidcattoolsproject/pull/3626)
  (2026-12-06): #3560 S1 part C complete (split child of 8b872f77, Claude
  Developer).
- [PR #3641](https://github.com/davidcatcat/davidcattoolsproject/pull/3641)
  (2026-12-06): #3560 S2 part B — the local backend can be selected for
  self-development exact-head tests.
- [PR #3709](https://github.com/davidcatcat/davidcattoolsproject/pull/3709)
  (2026-12-07): #3560 S3 package 1 — one pure module decides whether a GitHub
  check run is bound to the exact commit.
- [PR #3720](https://github.com/davidcatcat/davidcattoolsproject/pull/3720)
  (2026-12-07): #3560 S3 package 2 — the GitHub-mode check gate requires the
  run binding before a check counts.
- [PR #3736](https://github.com/davidcatcat/davidcattoolsproject/pull/3736)
  (2026-12-07): #3560 S3 package 3b — one module turns validated project
  checks into gate and reader inputs.
- [PR #3739](https://github.com/davidcatcat/davidcattoolsproject/pull/3739)
  (2026-12-07): #3560 S3 package 3a — one reader fetches a check's result and
  its workflow-run binding from GitHub.
- [PR #3755](https://github.com/davidcatcat/davidcattoolsproject/pull/3755)
  (2026-12-07): #3560 S3 package 4 — one GitHub-mode check flow from
  validated checks to merge-gate evidence.

### Traceable inventory — outstanding

No merge in this window serves this row. The item-level mapping of the 43
binding points and 40 recheck rows is still not done; only the admitted
aggregates in `docs/design/a13-inventory-count-reconciliation.md` are
recorded.

### Migration / rollback — outstanding

No merge in this window serves this row.
`docs/design/a13-profile-wiring-revision-rollback.md` and
`docs/design/a13-profile-wiring-verification.md` stay the evidence, and their
four recorded gaps stay recorded; no rollback drill was run.

### Serving none of the four rows

Twenty-four merges, in the window record's order:

- [PR #3529](https://github.com/davidcatcat/davidcattoolsproject/pull/3529)
  (2026-12-05): `worker_availability.py` is split into modules of at most
  16,384 bytes with no behaviour change.
- [PR #3530](https://github.com/davidcatcat/davidcattoolsproject/pull/3530),
  [PR #3532](https://github.com/davidcatcat/davidcattoolsproject/pull/3532),
  [PR #3533](https://github.com/davidcatcat/davidcattoolsproject/pull/3533),
  [PR #3537](https://github.com/davidcatcat/davidcattoolsproject/pull/3537),
  [PR #3540](https://github.com/davidcatcat/davidcattoolsproject/pull/3540),
  [PR #3541](https://github.com/davidcatcat/davidcattoolsproject/pull/3541),
  [PR #3543](https://github.com/davidcatcat/davidcattoolsproject/pull/3543),
  [PR #3544](https://github.com/davidcatcat/davidcattoolsproject/pull/3544)
  (2026-12-05): #2793 H4 cumulative A13 contract-guard coverage — trust
  document adapter and D6; OAuth scope header, parser and den…; the shared
  target-branch rule; project selection, ownership and the c…; project
  policy gates and the boots…; root identity observation together wit…; the
  registry write chain (lock, update…); and the project key suggestion, the
  key ch…. Guard coverage, not the item-level inventory mapping.
- [PR #3536](https://github.com/davidcatcat/davidcattoolsproject/pull/3536)
  (2026-12-05): `repair_policy.py` is split into modules of at most 16,384
  bytes with no behaviour change.
- [PR #3545](https://github.com/davidcatcat/davidcattoolsproject/pull/3545)
  (2026-12-05): #3094 D-1 follow-up — the doctor reports the project registry
  and each registered project.
- [PR #3559](https://github.com/davidcatcat/davidcattoolsproject/pull/3559)
  (2026-12-05): review-request and review-wait no longer depend on two fixed
  session identifiers.
- [PR #3567](https://github.com/davidcatcat/davidcattoolsproject/pull/3567)
  (2026-12-05): #3094 D-1 follow-up — the doctor reports the operating system
  and architecture as a readiness check.
- [PR #3571](https://github.com/davidcatcat/davidcattoolsproject/pull/3571)
  (2026-12-05): #2793 A13.2 check-flow note hop table and hop sections; A13.2
  work, outside the A13.0 exit.
- [PR #3573](https://github.com/davidcatcat/davidcattoolsproject/pull/3573)
  (2026-12-05): `review_authority.py` and the llmtool README hold no fixed
  session identifier.
- [PR #3576](https://github.com/davidcatcat/davidcattoolsproject/pull/3576)
  (2026-12-05): #3094 P-1b — a planned project registration can be committed
  under the registry writer lock.
- [PR #3577](https://github.com/davidcatcat/davidcattoolsproject/pull/3577)
  (2026-12-05): #3094 D-1 — every `doctor --json` component states its
  requiredness and its remediation.
- [PR #3581](https://github.com/davidcatcat/davidcattoolsproject/pull/3581)
  (2026-12-05): #3094 P-1c — `llmtool project register --apply --config
  <file> --plan-digest <hex>` commits a con… (subject truncated).
- [PR #3630](https://github.com/davidcatcat/davidcattoolsproject/pull/3630)
  (2026-12-06): #3094 C-1a — per-user config plan (new ROOT on Claude
  Developer).
- [PR #3659](https://github.com/davidcatcat/davidcattoolsproject/pull/3659)
  (2026-12-06): #3094 C-1b — apply a per-user config plan.
- [PR #3668](https://github.com/davidcatcat/davidcattoolsproject/pull/3668)
  (2026-12-06): #3182 A13.6 R1 — inclusion definition for the public source;
  A13.6 work.
- [PR #3677](https://github.com/davidcatcat/davidcattoolsproject/pull/3677)
  (2026-12-06): #3094 C-1c — the per-user config plan and apply are reachable
  as a command.
- [PR #3796](https://github.com/davidcatcat/davidcattoolsproject/pull/3796)
  (2026-12-08): #2793 A13.0-OL step 1 — a hardened stdlib-only reader for the
  Owner anchors file and a read-onl… (subject truncated); owner-anchor
  portability tooling, which like
  `tools/llmtool/tests/test_owner_literal_guard.py` serves none of the four
  rows.
- [PR #3886](https://github.com/davidcatcat/davidcattoolsproject/pull/3886)
  (2026-12-09): #3094 split child 2 — project registration planning declares
  one public fixed set of its refusals.

Files on main read for this revision, and the row each serves:

- `tools/llmtool/ROADMAP.md` — serves none; it carries the 2026-12-04 status
  snapshot, not an exit-row evidence file.
- `tools/llmtool/llmtool/ci_profile.py` — Real profile wiring and
  non-default regression (`CiProfile`, `_validate_name`, `default_profile`).
- `tools/llmtool/llmtool/test_profile.py` — Test mode interface handoff
  (`TestProfile.kind_for`, `default_profile`).
- `tools/llmtool/tests/test_owner_literal_guard.py` — serves none of the
  four rows; it guards the portability boundary outside this matrix.

## Closure check (2026-12-19)

Advisor check against the [Roadmap](../../tools/llmtool/ROADMAP.md) A13.0 exit
text revised on 2026-12-12:

- **Traceable inventory — met.** That exit text names the item-level inventory
  as the evidence in place of the historical count; the evidence is the four
  merged parts:
  [a13-binding-inventory-part1.md](./a13-binding-inventory-part1.md),
  [a13-binding-inventory-part2.md](./a13-binding-inventory-part2.md),
  [a13-binding-inventory-part3.md](./a13-binding-inventory-part3.md) and
  [a13-binding-inventory-part4.md](./a13-binding-inventory-part4.md).
- **Real profile wiring and non-default regression — met.** Met by the merged
  regression tests this page already lists and by the real project Tasks of
  issue #2793, which ran a registered project's own declared checks with no
  fallback to the original repository, as recorded on issue #2793.
- **Migration and rollback — met.** Both checklists linked in this page are on
  main, their four recorded gaps stay recorded, and no rollback drill is
  demanded.
- **Test mode interface handoff — met.** Met, as already stated.

## Status

The A13.0 exit rows are **met** by the Advisor's closure check of 2026-12-19.
The Roadmap row's status is updated separately by its own change. Blocked work
stays blocked: nothing here waives a hold, declares runtime validation, or
creates new requirements.

## Gates

- Exact-head hosted docs check: this file is verified against the exact
  result HEAD it accompanies; the pinned main
  `4ffd749a95b313591c383b13e1148d80c9704cca` is kept solely as the source
  snapshot the supplied facts were verified against.
- Formal review by codex-reviewer.

Docs only: no code, CI, Task-state or external repository mutations.

## Closure check of A13.6 and A13.7 for llmtool 0.1.0

Closing check of A13.6 and A13.7 for llmtool 0.1.0, recorded in
[issue 2793, comment 8074714734](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8074714734),
with the closure ruling for A13.7 recorded at
[issue 2793, comment 8086289527](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8086289527).
A13.0 was closed on 2026-12-19 above; A13.1 to A13.5 were checked on
2026-12-26 in the
[closure check of A13.1 to A13.5](#closure-check-of-a131-to-a135-for-llmtool-010)
below, and nothing in the older sections of this page is changed by it.

A13.6 has no open condition. A13.7 is closed for `llmtool` `0.1.0` by the
closure ruling, with the limits recorded below.

### A13.6 — Release and lifecycle

Exit conditions in the words of the [Roadmap](../../tools/llmtool/ROADMAP.md):

| Exit condition | State | Record |
| --- | --- | --- |
| Verified artifact built from the published source revision | met | [issue 2793, comment 8074714734](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8074714734) |
| update, rollback and uninstall each shown once, including one interrupted upgrade | met | [issue 2793, comment 8074714734](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8074714734) |
| clean export and publication preflight | met | [issue 2793, comment 8074714734](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8074714734) |
| public publication requires explicit Owner release approval | met | [issue 2793, comment 8074714734](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8074714734) |

### A13.7 — Independent-user product acceptance

Exit conditions in the words of the [Roadmap](../../tools/llmtool/ROADMAP.md):

| Exit condition | State | Record |
| --- | --- | --- |
| Three real Issue-to-merge runs as laid out in the 2026-12-12 inventory (a fourth for a Codex-only loop only by Owner decision) | met | [issue 2793, comment 8074714734](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8074714734) |
| exact-head evidence | met | [issue 2793, comment 8074714734](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8074714734) |
| one independent security review of the release | met | [review result (issue 2793, comment 8085077619)](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8085077619); [Owner decision (issue 2793, comment 8085196411)](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8085196411); [closure ruling (issue 2793, comment 8086289527)](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8086289527) |
| a capability matrix that lists what was run as supported and everything else as not verified | met | [issue 2793, comment 8074714734](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8074714734); [a13-7-capability-matrix.md](./a13-7-capability-matrix.md) |
| documented support boundaries and Owner GO | met | [issue 2793, comment 8074714734](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8074714734) |

A13.7 is closed for `llmtool` `0.1.0` by the closure ruling at
[issue 2793, comment 8086289527](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8086289527).
The three findings of the independent security review
([issue 2793, comment 8085077619](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8085077619))
were handled as follows:

- The size limit is fixed in the program.
- The risk that a local check runs code written by an AI with the rights of
  the user is accepted by the Owner for `0.1.1`
  ([issue 2793, comment 8085196411](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8085196411))
  with a warning in the guides; containment is tracked as issue `#5117`.
- The guides say to name only a check host that one controls.

Limits: the fix and the warning are on `main` and are not in the published
`0.1.0`; they reach users with `0.1.1`, which needs its own approval of the
Owner, and the independent security review was not repeated after the fix.

## Closure check of A13.1 to A13.5 for llmtool 0.1.0

Row-by-row closure check of A13.1 to A13.5 for `llmtool` `0.1.0` on
2026-12-26, recorded in
[issue 2793, comment 8086352589](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8086352589)
and completed for A13.5 by the single-AI run on 2026-12-26 recorded in
[issue 2793, comment 8089823171](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8089823171).
A13.1 to A13.5 are **closed** for `llmtool` `0.1.0`. With every stage A13.0 to
A13.7 closed, **A13 is done for `llmtool` `0.1.0`** by that run and the
Owner's agreement on 2026-12-26, relayed in
[issue 2793, comment 8090568099](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8090568099)
(「同意，把 A13 標成 0.1.0 已完成」; this is no approval of a release
`0.1.1`).

### A13.1 — Project registration, trust and authorization

Closed for `llmtool` `0.1.0`.

| Exit condition | State | Record |
| --- | --- | --- |
| Register and validate one authorized external repository with the merged commands | met | Run R1 ([issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985)) |
| Negative case: unregistered target refused | met | Refused with `PROJECT_NOT_REGISTERED` ([issue 2793, comment 7846412463](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7846412463)) |
| Negative case: cross-project access refused | met | Refused with `PROJECT_CONTEXT_MISMATCH` in run R2 ([issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649)) |
| Negative cases: wrong origin, wrong root and wrong identity refused | met | Trial 1, 2026-12-26 ([issue 2793, comment 8086352589](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8086352589); details below) |

### A13.2 — External repository development closed loop

Closed for `llmtool` `0.1.0`.

| Exit condition | State | Record |
| --- | --- | --- |
| One real Issue to an authorized merge on local checks, with no EC2 and no GitHub Actions | met | Run R1 ([issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985)), and with formal review in run R2 ([issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649)) and the chat-only run ([issue 2793, comment 8031729355](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8031729355)) |
| Rejection of failed or missing required evidence and of a `NOT_TESTED` automatic merge | met | `PROJECT_CHECK_FAILED` and `NOT_TESTED_AUTO_MERGE_FORBIDDEN` in run R1 ([issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985)) |
| Rejection of an unauthorized target and of cross-project evidence | met (runs); stored-evidence refusals shown by automatic tests only | Refused in the runs named under A13.1 (`PROJECT_NOT_REGISTERED` in [issue 2793, comment 7846412463](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7846412463); `PROJECT_CONTEXT_MISMATCH` in run R2, [issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649)); the same refusals inside the stored evidence are **shown by automatic tests only** |
| One repair where the project's review setting requires it | not asked in Owner-named test repository | Not shown in a user's project; the [Roadmap](../../tools/llmtool/ROADMAP.md) row does not ask for it in the test repository that the Owner named |

### A13.3 — Multiple projects and isolation

Closed for `llmtool` `0.1.0`.

| Exit condition | State | Record |
| --- | --- | --- |
| Two distinct authorized repositories complete real work, the second while the first is open | met | Run R2 ([issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649)): two repositories had open Issues at the same time and both came to a merge |
| Identical Issue/branch numbers do not collide | met | Run R2 ([issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649)): both used Issue number `10` without a collision; also covered by `tools/llmtool/tests/test_two_projects_one_store_2793.py` (`TwoProjectsOneStoreTests`) |
| Cross-project evidence and credentials rejected | met | Another project's evidence refused in run R2 ([issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649)); wrong GitHub account refused in trial 1 ([issue 2793, comment 8086352589](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8086352589)) and covered by `tools/llmtool/tests/test_project_account_match_2793.py` (`ProjectAccountMatchTests.test_another_account_refuses_with_mismatch`) |

### A13.4 — npm packaging and onboarding

Closed for `llmtool` `0.1.0`.

| Exit condition | State | Record |
| --- | --- | --- |
| Install from a locally packed npm artifact on a clean supported machine; setup, preview/apply, registration and doctor work with no original repo, no Owner-specific path and no hand edit of an internal file | met | Run 5 on issue 3094 (Linux ARM64, [issue 3094, comment 7869952227](https://github.com/davidcatcat/davidcattoolsproject/issues/3094#issuecomment-7869952227)) and run R1 (macOS on Intel, [issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985)) |
| Human (with questions) and noninteractive (without questions) paths each shown once | met | Run 5 on issue 3094 ([issue 3094, comment 7869952227](https://github.com/davidcatcat/davidcattoolsproject/issues/3094#issuecomment-7869952227)) |
| Interruption recovery | met | Trial 2, 2026-12-26 ([issue 2793, comment 8086352589](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8086352589); details below) |
| Paused/blocked readiness where authorization or prerequisites are missing | met | Run 5 on issue 3094 ([issue 3094, comment 7869952227](https://github.com/davidcatcat/davidcattoolsproject/issues/3094#issuecomment-7869952227)) and run R1 ([issue 2793, comment 8007064985](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985)) |
| Public npm publication and package-name availability separately verified/authorized | met | Approved by the Owner ([issue 2793, comment 8070745567](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8070745567)) and verified ([issue 2793, comment 8073462031](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8073462031)) |

### A13.5 — User-owned providers and execution environment

Closed for `llmtool` `0.1.0`.

| Exit condition | State | Record |
| --- | --- | --- |
| Loop in an external project with several AIs | met | Run R2 ([issue 2793, comment 8020892649](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649)) |
| Unavailable route fails or diverts as configured, with no hidden paid fallback and no original credential access | met | Run R3 ([issue 2793, comment 8039142769](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8039142769)): unavailable route failed with `CLAUDE_AUTH_REFUSED` and no other route took over |
| One run with a Developer on a remote host with more than one place and a second host | out of version 1 | Owner agreed on 2026-12-24 that version 1 ships without remote development of a user's own project; that answer does not speak of remote checks ([issue 2793, comment 8021040241](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8021040241)) |
| Loop in an external project in single-AI mode (one AI only, with formal review required, so that the same AI reviews with its label) | met (with limits) | 2026-12-26 run ([issue 2793, comment 8089823171](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8089823171)): released npm package `0.1.0` on macOS on Intel in a separate user account, public practice repository `llmtool-dryrun-game`, Issue 19 to PR 20 merged by llmtool (head `594d8bde8da74acc9a9723aeac38c96af2acfc17`), single-AI mode on, formal review required, only `claude-developer` and `claude-reviewer` allowed (`codex-reviewer` check answered `OWNER_PAUSED`); llmtool chose the Reviewer itself and Claude gave the formal PASS at the exact head with the label naming `claude` as author and reviewer. Limits: a prepared script gave the llmtool commands (not a run by chat); the Reviewer ran no tests; the project has one local check without which llmtool refuses the merge and the run's log does not show the output of that check; no repair; the one AI was Claude (a loop with Codex only is not shown); macOS on Intel only. Earlier automatic tests: `tools/llmtool/tests/test_single_ai_mode_t6_dispatch.py`, `tools/llmtool/tests/test_single_ai_mode_t3_merge.py` |

### Supporting trials (2026-12-26)

Recorded in [issue 2793, comment 8086352589](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8086352589):

- **Trial 1 (2026-12-26):** macOS on Intel, source checkout of `main` at pull
  request `5119` (merge `426f8d00`) and not an installed copy; read-only
  preview of a project registration. With everything right, the plan was shown
  with exit `0`; another origin gave `TRUST_REPOSITORY_INVALID`, a root that is
  no Git checkout gave `PROJECT_IDENTITY_UNVERIFIED`, and another GitHub
  account number gave `PROJECT_GITHUB_IDENTITY_MISMATCH`, each with exit `1`.
- **Trial 2 (2026-12-26):** macOS on Intel, the release file of `0.1.0`,
  separate empty homes. The apply step of setup was ended with `SIGKILL` when
  one, two and three of its four settings files were there; each time the old
  plan was refused with `SETUP_CLI_PLAN_DIGEST_MISMATCH`, a new plan and apply
  gave exit `0`, and all four files were the same as after a setup without an
  interruption. Limits: trial 2 included no project registration and no power
  loss; macOS on ARM and Linux x86_64 stay not verified; an npm run that is
  interrupted stays not verified.
