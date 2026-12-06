# A13.0 Design Note: Test Execution Modes (#2793)

One-page note defining the A13.0 test-mode interface (revised 2026-11-28). It
records phase boundaries only. Per
[Issue #3560](https://github.com/davidcatcat/davidcattoolsproject/issues/3560),
the delivery order pushes the change and opens the PR, runs exact-head tests
on the PR head (the `pre-review exact-head` stage; a run before a PR exists is
outside the first version), then runs independent formal review, remaining
gates, and merge. For this repository, the `pre-review exact-head` stage
chooses `remote` (EC2 over SSH, which stays the default of the Owner
environment) or `github` (hosted, an optional backend and not mandatory) by
explicit configuration. The earlier 2026-11-30 Advisor ruling
([historical ruling: #1019 comment 7273924781](https://github.com/davidcatcat/davidcattoolsproject/issues/1019#issuecomment-7273924781),
which closed the "GitHub pre-PR" option) is withdrawn for this design, while
historical evidence stays as recorded
(issue [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793)).
All implementation remains with A13.2.

Sources: #2793 Owner decision, GitHub comment 7208490147; Coordinator review,
GitHub comment 7210501920; Roadmap amendment
[PR #2923](https://github.com/davidcatcat/davidcattoolsproject/pull/2923) and
formal PM-relayed Owner record
[#2793 comment 7236027900](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7236027900)
(2026-11-28); [Issue #3560](https://github.com/davidcatcat/davidcattoolsproject/issues/3560)
(source of the current `pre-review exact-head` stage and backend-choice
statement, withdrawing the 2026-11-30 ruling for this design while keeping
historical evidence as recorded).

## Phase boundaries

- A13.0 (this note): define the execution modes, the conceptual evidence
  binding, the runner-kind / execution-mode boundary, and the 2026-11-28
  validation/merge policy alignment.
- A13.2: implement the mode interface (`local`, `remote`, and `github`). For
  this repository's `pre-review exact-head` stage (after push and PR open,
  before independent formal review; a run before a PR exists is outside the
  first version), explicit configuration chooses `remote` (EC2 over SSH, which
  stays the default of the Owner environment) or `github` (hosted, an optional
  backend and not mandatory). Per
  [Issue #3560](https://github.com/davidcatcat/davidcattoolsproject/issues/3560),
  the earlier 2026-11-30 ruling
  ([historical ruling: #1019 comment 7273924781](https://github.com/davidcatcat/davidcattoolsproject/issues/1019#issuecomment-7273924781),
  which closed the "GitHub pre-PR" option) is withdrawn for this design, while
  historical evidence stays as recorded.
- Effective date: the 2026-11-28 revision takes effect for implementation only
  after formal review. Nothing here claims implementation, runtime validation,
  or exit closure, or introduces any new product decision, interface, or scope
  beyond the Roadmap section "External project validation and CI policy
  (2026-11-28 product direction)".

## Revision scope (2026-11-28): superseded vs. binding

- **Superseded (for implementation only after formal review):** only the
  earlier requirement of *exactly one automated execution mode per project* is
  superseded, per
  [PR #2923](https://github.com/davidcatcat/davidcattoolsproject/pull/2923) and
  Owner record
  [#2793 comment 7236027900](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7236027900).
- **Still binding:** the three automated execution modes (`local`, `github`,
  `remote`), no mode inference and no silent fallback, no cross-mode
  substitution, the runner-kind / execution-mode boundary, all evidence binding
  and failure rules, existing self-development gates and security policy,
  historical evidence, and (per
  [Issue #3560](https://github.com/davidcatcat/davidcattoolsproject/issues/3560))
  the `pre-review exact-head` stage placement (after push and PR open, before
  independent formal review; runs before a PR exists are outside the first
  version) with explicit configuration choosing `remote` (EC2, staying the
  Owner-environment default) or optional `github` (hosted). The earlier
  2026-11-30 ruling
  ([historical ruling: #1019 comment 7273924781](https://github.com/davidcatcat/davidcattoolsproject/issues/1019#issuecomment-7273924781),
  which closed the "GitHub pre-PR" option) is withdrawn for this design, while
  historical evidence stays as recorded.

## Execution modes (explicit per automated check)

A project may explicitly configure zero, one, or multiple required validation
checks, with **exactly one explicitly selected execution mode** (`local`,
`github`, or `remote`) per automated check. A mode is never inferred from
failure or environment, and there is no silent fallback. Multiple checks in
different modes are not fallback or substitutes for one another.

- `local` — default proposed for new users. The runner executes on the user's
  own machine, at the recorded commit of the working tree.
- `github` — hosted exact-head CI. Evidence comes from a hosted runner that
  checked out the exact commit being attested.
- `remote` — a configured user-owned host. Evidence comes from a runner on a
  host the user owns and has configured.

For this repository, the `pre-review exact-head` stage chooses `remote` (EC2
over SSH, which stays the default of the Owner environment) or `github`
(hosted, an optional backend and not mandatory) by explicit configuration per
[Issue #3560](https://github.com/davidcatcat/davidcattoolsproject/issues/3560);
existing self-development gates, security policy, and the Owner Mac policy apply
unchanged. If the selected mode cannot produce valid evidence for a requested
check (including when a required target toolchain is missing), the check fails
rather than falling back or skipping.

## Manual acceptance, no-test path, and merge gates

- **Separate manual acceptance:** manual acceptance is separately recorded and
  is not an automated execution mode or a substitute for a required automated
  check.
- **No-test path (`NOT_TESTED`):** a project explicitly configured with zero
  automated checks may proceed with development, but records `NOT_TESTED` (or
  equivalent) with scope and reason, never an automated PASS.
- **Mandatory independent review and merge gates:** independent formal review
  of the exact head, trust, worktree isolation, credential isolation, and
  mandatory repository checks cannot be disabled. Independent formal PASS and
  valid evidence for every configured required check are required before any
  llmtool-mediated merge (manual or automatic). Failed, pending, unavailable,
  stale, mismatched, or unknown required evidence blocks both. No manual
  acceptance, human confirmation, or preset overrides a required failed or
  missing check or branch protection.
- **Merging `NOT_TESTED`:** automatic merge of a `NOT_TESTED` revision is
  prohibited. A manual merge through llmtool requires separately recorded
  explicit authorized human acceptance for that exact project and head,
  independent formal PASS, and all applicable mandatory checks; it is allowed
  only when no required automated check is outstanding.

## Evidence binding (conceptual)

A piece of test evidence for each automated check is bound to, and accepted
only when it matches, all of:

1. Project or repository identity it was produced for.
2. The exact commit it covers (full, unambiguous identity).
3. The selected mode (`local`, `github`, `remote`) recorded at check time.
4. The configured test selection and outcome: which tests were selected and
   what result each produced.

Missing, mismatched, ambiguous, or unverified required evidence fails the
check; it is never downgraded to `NOT_TESTED`, substituted, or replaced by
manual acceptance. Unverified covers anything whose binding the accepting side
cannot check.

## Runner kind is not execution mode

Runner kind is a property of the test; execution mode is where the runner
happens. The current profile in `tools/llmtool/llmtool/test_profile.py`
(`TestProfile.kind_for`, `default_profile`) answers exactly one question: for
a relative path, which runner kind runs it (`unittest` or `script`). It
carries no mode and no evidence, and it must not acquire either. A
`unittest`-kind test may execute locally, on hosted CI, or on a remote host.
The mode/evidence boundary defined here is what A13.2 builds around the
existing profile.

## Pre-review exact-head stage and backend choice

- The delivery order of this repository is: push the change and open the PR,
  run exact-head tests on the PR head (`pre-review exact-head`), run the
  independent formal review, then run the remaining gates and merge.
- A run before a PR exists is outside the first version.
- The three test backends are `local`, `remote` (EC2 over SSH), and `github`
  (hosted). For this repository, the `pre-review exact-head` stage chooses
  `remote` (EC2, staying the default of the Owner environment) or `github`
  (hosted, an optional backend and not mandatory) by explicit configuration.

Per
[Issue #3560](https://github.com/davidcatcat/davidcattoolsproject/issues/3560),
the earlier 2026-11-30 Advisor ruling
([historical ruling: #1019 comment 7273924781](https://github.com/davidcatcat/davidcattoolsproject/issues/1019#issuecomment-7273924781),
issue [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793),
which called the "GitHub pre-PR" selection decided and closed) is withdrawn for
this design, while historical evidence stays as recorded. This note assumes no
workflow file, no hosted CI configuration, and no external repository operation.

## EC2 test line (#3657)

Owner decision on
[Issue #3657](https://github.com/davidcatcat/davidcattoolsproject/issues/3657):
a test that finds EC2 busy waits its turn instead of failing, and the next
waiting test starts by itself when EC2 is free. Every EC2 exact-head test call
(`remote_test.run_remote_test`) and every EC2 incident test call
(`remote_test.run_incident_remote_test`) made from this machine passes through
one first-come-first-served line (`llmtool/ec2_test_line.py`). The `local` and
`github` (hosted) backends do not use it. The EC2 host lock is unchanged.

- **Where.** `ec2-test-line` under the per-user llmtool state directory, shared
  by all of this user's processes. The directory is 0700 and its files are
  0600. A symlinked, foreign-owned or group/other-accessible directory is
  refused with `EC2_TEST_LINE_UNSAFE` (an admission denial) before any EC2 call.
- **Places.** A call takes a ticket in arrival order under `arrival.lock` and
  creates `place-<ticket>.json` holding the Task (or incident), head, process
  ID and arrival time, nothing else. It keeps an exclusive `flock` on that file
  while it is in the line, so who holds and who waits can be read
  (`ec2_test_line.places`). A waiting call blocks in its own process and goes
  ahead by itself; there is no waker process, daemon or PM action.
- **Invariants.** (1) At most one call from this machine is past the line at a
  time: a call goes ahead only when no place with a lower ticket is held, and
  each waiting call runs exactly once. (2) A place held by a process that died
  stops counting at once, without a cleanup command: the kernel drops its lock,
  and the next waiter removes the unlocked file. (3) No call waits on a place
  that arrived after it: a call waits only on lower tickets. (4) Leaving the
  line, normally or by any error or interrupt, releases the place.
- **At the turn.** The existing checks run again. A Task call whose D6 result
  head moved is denied (`RECEIPT_HEAD_MISMATCH` or `RECEIPT_HEAD_UNRECORDED`).
  A Task call for a PR that had to wait behind an earlier place also reads the
  PR head on GitHub again, even when the D6 result head has not moved: a PR
  head that is no longer the tested SHA is denied `RECEIPT_HEAD_MISMATCH`, and
  an unreadable one gets admission's code for it. A call that did not wait
  reads the PR head only at admission, as on main. A Task call whose head
  and module list now have a usable receipt returns that
  receipt, all without an EC2 call. An incident call whose incident is no
  longer open or whose SHA is no longer recorded is denied the same way. The
  checks fail closed: a Task or incident that can no longer be read gets the
  same refusal as at admission (`TASK_UNREADABLE`, `INCIDENT_UNKNOWN` or
  `INCIDENT_UNREADABLE`), without an EC2 call.
- **Bounds.** When the first call gets a busy answer from EC2 (exit 75, no
  output) it keeps its place and retries every 30 seconds for no longer than
  the SSH timeout of one remote test (the existing timeout value), measured
  from its first send and counting the time the busy answers took. Every
  retry starts strictly before that time ends: a retry whose 30-second wait
  would reach it is not made, and a wait that wakes at or after it sends
  nothing more. Each send keeps its own unchanged SSH timeout. After that
  the busy outcome is recorded exactly as before. Timeout, unreachable and
  unsafe-lock outcomes are never retried by the line. Receipt and outcome
  shapes, the command digest and the remote script are unchanged.
- **Later.** The per-head busy limit in `task advance` stays until a later
  package removes it.

## Gates for this note

- Exact-head hosted docs check: this file is verified against the exact
  commit it accompanies.
- Formal review by codex-reviewer.

Out of scope for A13.0: code, schema, gates, credentials, workflows, and
external repository changes.
