# A CI flake before a counted repair (#4045)

Status: design note for a decision. No code or workflow change is made here.
Source commit read: `340ac5ac9b252f06227769d575ab59a810ee6333`.
Workflow files were not read, and no change to them is proposed.

Figures follow the labels in [the CI knowledge base](../ci/README.md):
`OBSERVED` means read from a named record, `NOT MEASURED` means no record was
read for it, and `PROPOSED` means a threshold that this note suggests and that
has not been measured.

## Problem

When an exact-head required check fails, the `task advance` call that sees the
failure also starts a counted CI repair. If the runner failed and the change did
not, that repair uses one test-failure count and one Developer run for nothing.
The PM gets no chance to judge the failure first. The Owner wants test and check
failures to keep repairing themselves, so stopping for a person on every failure
is not an answer.

## Present routing

All references are to
[task_advance.py](../../tools/llmtool/llmtool/task_advance.py) unless another
file is named.

1. **Gate.** `_advance_step` calls `_review_ci_gate` before a formal review is
   dispatched. `_review_ci_gate` reads `commits/{head}/check-runs` and the PR
   file list, then takes the required Linux checks from
   `_required_linux_checks`. For each required check it keeps the run with the
   highest id. The first one whose conclusion is not `success` becomes
   `latest_out`, and the gate returns `('CI_FAILED', 'LINUX_CI_FAILED')`.
2. **Selection.** For the Linux code, docs, gateway and ai-loop checks, when the
   conclusion is `failure`, `timed_out`, `cancelled` or `startup_failure`,
   `_advance_step` rereads the run by id with `_read_check_run`. It then calls
   `_route_ci_failure` with `fail_code='LINUX_CI_FAILED'`. On the merge path
   after a review PASS, `_advance_step` sends the newest Mac run, read by
   `_newest_check_run`, through the same function with `fail_code='MAC_CI_FAILED'`.
3. **Routing in `_route_ci_failure`, in order:**
   - A Mac `cancelled` or `failure` that `_mac_capacity_cancel` classifies as
     capacity ends as `WAITING_ENV` with `CI_ENV_MAC_CAPACITY_CANCELLED`. Nothing
     is counted.
   - `cancelled` or `startup_failure` (`_CI_ENV_CONCLUSIONS`) ends as
     `WAITING_ENV` with `CI_ENV_<CONCLUSION>`. Nothing is counted. The comment on
     `_CI_ENV_CONCLUSIONS` says CI is never re-run or re-requested (main PM
     open-item 1).
   - Any conclusion other than `failure` or `timed_out` returns `None`, and the
     step stays `CI_FAILED`.
   - `_remote_fail_action` reads the newest repair claim on the head. It returns
     `WAITING_REPAIR`, `REPAIR_OUTCOME_UNKNOWN`, `DEVELOPER_START_FAILED`,
     `PUBLISH` (shown as `REPAIR_RESULT_NOT_PUBLISHED`), or
     `TEST_REPAIR_NO_CHANGE_STOP` (#3268). Otherwise it returns `REPAIR_RETRY`
     or `REPAIR_REVIEW`.
   - For a new repair (`REPAIR_REVIEW`), `_failed_linux_shard_job_ids` lists the
     failed `linux shard N/3` jobs. `_ci_failure_overlap_status` then compares
     the failing modules with the PR's changed paths and declared modules,
     including test-source dependencies (#3251). `NO_OVERLAP` ends as
     `WAITING_ENV` with `CI_FAILURE_OUTSIDE_PR_SCOPE` ("Wait or rerun CI"), and
     nothing is counted.
   - `_ci_test_repair_scope_precheck` stops a failing module that is outside
     both read and write (#3775). `_same_out_of_write_failure` stops when the
     out-of-write failing set is the same one seen after the last counted repair
     (#3319). `_test_family_used_up` stops with `TEST_FAIL_LIMIT_REACHED`.
   - `_ci_failure_details` builds the packet. It reads the failed shard logs
     first, then the check output, then the check's own job log (#2761). If none
     of these names a failing test, it uses the first failed non-test step
     (`_ci_step_failure_details`, #3549).
   - `review_repair.repair_review(..., ci_failure=..., auto=True)` is called in
     the same advance call. On success, advance returns `CI_FAILED` with no
     codes. `task_drive` treats that as not terminal and polls `WAITING_REPAIR`
     ([task_drive.py](../../tools/llmtool/llmtool/task_drive.py), the comment
     above `_TERMINAL`).
4. **PM-explicit path.**
   [hosted_ci_repair.py](../../tools/llmtool/llmtool/hosted_ci_repair.py)
   `failure_for_task` builds the same `ci_failure` input for a PM-run Linux
   repair after a repeated EC2 timeout (`_remote_test_timeout_count` >= 2). It
   requires `OVERLAP` for every failing module. It reads the jobs of the run's
   own `run_attempt` but never compares that attempt with earlier ones.

### What the record holds at that moment

What is known when `repair_review` is called:

- The check run: id, name, `head_sha`, `conclusion`, output, and `details_url`.
  `_ci_run_identity` takes the workflow run id and job id from `details_url`.
- The failed shard job ids from the run's job list. A 512 KiB tail of each job
  log is kept (`_CI_JOB_LOG_TAIL_BYTES`). A log larger than 4 MiB
  (`_CI_JOB_LOG_HARD_CAP_BYTES`) is treated as unavailable.
- Failing test names (at most 20, `_failing_test_names`), failing modules, a
  screened excerpt, and `details_unavailable`.
- Whether the first failed step runs tests, from `_ci_log_failed_step`
  `runs_tests`. This value only chooses the excerpt; it is not stored as a
  classification.
- The overlap status against the PR's changed paths and the Task's declared
  modules.
- The repair claims on this head, and the chain-wide `test_fails` count.

What is **not** known:

- Whether the same check passed on another attempt of the same head. The main
  path never reads `run_attempt`, and no attempt is ever re-requested.
- Whether the failing test also fails on `main` or on the PR's base.
- Any flake history for a test, runner or step. llmtool keeps none.
- Why the run failed. A `failure` conclusion looks the same for a runner fault
  and for a fault in the change.

### What a repair costs in counts

- The CI repair claim is stored in family `pr-<N>-ec2`
  ([review_repair.py](../../tools/llmtool/llmtool/review_repair.py)
  `EC2_FAMILY_SUFFIX`, `repair_review`). It shares one test-failure count with
  EC2 remote-test repairs.
- `repair_review` refuses `REPAIR_LIMIT_REACHED` once `test_fails >=
  test_fail_max`. `test_fail_max` is **5** (`OBSERVED`,
  [policy.json](../../tools/llmtool/policy.json)).
- `test_fails` covers the whole chain: predecessors and successors, on any PR
  ([lineage_counts.py](../../tools/llmtool/llmtool/lineage_counts.py)
  `lineage_counts`). One flake repair therefore reduces the budget of every Task
  in the chain.
- A claim does not count if its repair Task proves a BLOCKED run with no change
  (`_test_repair_no_change`), or a run recorded unavailable before launch with
  nothing changed (`_test_repair_no_free_place`).
- In practice, a flake ends in one of two ways:
  - **The Developer finds nothing and returns no change.** The count is not
    used, but one Developer run is spent. Advance then stops with
    `TEST_REPAIR_NO_CHANGE_STOP` (`_remote_fail_action`), which is a PM stop.
  - **The Developer makes a speculative change.** One count is used, and a new
    head needs CI again, the EC2 gate again and a formal review again.
- Time and cost figures:
  - Developer run time and cost per CI repair: `NOT MEASURED`.
  - Hosted CI time and runner minutes per run or per shard: `NOT MEASURED`. The
    CI knowledge base requires Actions or billing data before such a figure is
    stated ([CI knowledge base](../ci/README.md)).
  - How often a CI repair was caused by a flake: `NOT MEASURED`. No record kind
    tells a flake repair apart today.

## Options

### Option A: keep the present behaviour

- **Needs from the code:** nothing.
- **Cost:** for each flake, one Developer run. Then either a PM stop
  (`TEST_REPAIR_NO_CHANGE_STOP`) or one of the 5 chain-wide counts plus a new
  head's CI and review. Frequency: `NOT MEASURED`.
- **How it fails:** a speculative "fix" may weaken or skip a test, and only the
  formal review guards against that. Flakes use up the chain budget and push
  real failures into `TEST_FAIL_LIMIT_REACHED` early.
- **Owner decision:** none.

### Option B: re-run the failed jobs once before any repair

The first time a head reaches `REPAIR_REVIEW` for a Linux code check with
conclusion `failure`, advance asks GitHub to re-run only the failed jobs of that
workflow run. It records the request first, then returns `WAITING_CI`, which
`task_drive` already polls. The next advance reads the newer check run on the
same head:

- `success`: the review continues, and the first attempt is recorded as a flake.
- failure again: the repair is routed exactly as today, with no second re-run.

- **Needs from the code:**
  - A durable per-head re-run marker on the Task, written before the request.
    This follows the record-then-act pattern of the one bounded review re-run
    (`_review_refusal_rerun`, #2486).
  - One GitHub write (re-run failed jobs of the workflow run).
  - A `plan_advance` branch that reports the re-run without making it.
  - Code that reads `run_attempt` so both attempts are known.
- **Cost:** one extra run of the failed shard and its aggregate, and one CI
  cycle of waiting before any repair (`NOT MEASURED`). If it was a flake, this
  saves a Developer run and possibly a count and a review cycle.
- **How it fails:**
  - A test that the change made flaky passes on the second try and is merged.
    Guard: skip the re-run when a failing module is a test module the PR adds
    or changes (`_pr_changed_test_modules`).
  - The token may not be allowed to re-run jobs: `UNKNOWN`. In that case the
    re-run must fail closed to today's repair.
  - It is `UNKNOWN`, without reading the workflow, whether a failed-job re-run
    also re-runs the aggregate Linux check. The first work package must confirm
    this on a hosted run.
  - Re-running without a limit. Guard: one re-run per head and check, recorded
    first.
- **Owner decision:** yes. It reverses the recorded rule "never re-run or
  re-request CI" (main PM open-item 1, the comment on `_CI_ENV_CONCLUSIONS` and
  the docstring of `_route_ci_failure`). It also adds an Actions write and
  runner use.

### Option C: recognise a failure that the change cannot have caused

Extend the uncounted `WAITING_ENV` classes, which today are `CI_ENV_*`,
`CI_ENV_MAC_CAPACITY_CANCELLED` and `CI_FAILURE_OUTSIDE_PR_SCOPE`, with narrow
new classes. For example: no failing test is named, every failed step is a
non-test step (`_ci_log_failed_step` `runs_tests` is false), and the PR changes
no dependency or CI file.

- **Needs from the code:**
  - Store the `runs_tests` result as a classification instead of only using it
    to choose the excerpt.
  - A list of the PR paths that can break a setup step. Because workflow files
    are not read here, this list must come from a later Task that may read them.
  - A new `WAITING_ENV` code.
- **Cost:** no runner use and no Developer run. Each match is a PM stop, and
  `WAITING_ENV` is in `task_drive` `_PM_STOPS`.
- **How it fails:**
  - A real fault in the change that breaks setup (a dependency or import
    change) is wrongly treated as the environment, and nothing repairs it.
  - It does nothing for the most common flake shape, a test that fails at
    random. The frequency of each shape is `NOT MEASURED`.
  - It adds a person stop, which goes against the Owner's direction unless the
    class is very narrow.
- **Owner decision:** not for one narrow class that follows the existing
  `NO_OVERLAP` precedent. A wider class that stops often would need one.

### Option D: let the repair Developer say "not caused by the change"

Add a packet line that lets the Developer answer BLOCKED with no change when the
failure is not in the change. The present path already leaves that answer
uncounted (`_test_repair_no_change`).

- **Needs from the code:** packet text in `review_repair._ci_failure`.
- **Cost:** one Developer run per flake remains. It only makes the no-change
  answer, and so the PM stop `TEST_REPAIR_NO_CHANGE_STOP`, more likely.
- **How it fails:** a model can call a real fault a flake. The stop then becomes
  a person stop each time.
- **Owner decision:** no. It also does not remove the wasted run.

## Comparison

| Option | Code needed | Runner use | Developer run per flake | Count per flake | Person stop | Owner decision |
| --- | --- | --- | --- | --- | --- | --- |
| A keep | none | none | 1 | 0 or 1 | sometimes | no |
| B re-run once | marker, one GitHub write, plan branch | one failed-job re-run (`NOT MEASURED`) | 0 if the re-run passes | 0 if the re-run passes | no | **yes** |
| C recognise | classification, path list, new code | none | 0 on a match | 0 on a match | yes, on a match | no, if narrow |
| D Developer judges | packet text | none | 1 | 0 | yes | no |

## Recommendation

Take **Option B**: one bounded re-run of the failed jobs before the first CI
repair on a head, for the Linux code check only. It is the only option that
separates a flake from a fault with evidence on the same head rather than by
inference. It keeps failures repairing themselves with no person stop, and it
spends runner time instead of a count and a Developer run. It needs an Owner
decision first, because it reverses main PM open-item 1. Until that decision is
made, Option A stays.

### First work package

Goal: an off-by-default, one-per-head re-run before a CI repair, plus the
records needed to judge it.

- [task_advance.py](../../tools/llmtool/llmtool/task_advance.py):
  - In `_route_ci_failure`, after `_test_family_used_up` and before
    `_ci_failure_details`, add the re-run. It applies only when the action is
    `REPAIR_REVIEW`, the conclusion is `failure`, the check is
    `linux_code_check`, no re-run marker exists for this head and check, and no
    failing module is a PR-changed test module.
  - Record the marker, then request the re-run, then return `WAITING_CI` with
    `CI_RERUN_REQUESTED`.
  - If the marker cannot be recorded or the request is refused, fall through to
    today's repair.
  - With `plan=True`, report the re-run without making it.
  - Record the outcome on the next read: `CI_RERUN_PASSED` or `CI_RERUN_FAILED`.
- [review_repair.py](../../tools/llmtool/llmtool/review_repair.py) `_ci_failure`:
  accept optional `rerun_attempt` evidence, so a repair after a failed re-run
  carries both attempts' failing tests.
- [policy.json](../../tools/llmtool/policy.json): a new key,
  `ci_rerun_before_repair_max`, defaulting to `0` (off). The Owner's decision
  sets it to `1`. Its loader in `repair_policy.py` is not in this Task's read
  paths and must be added to the work package's read paths.
- [task_drive.py](../../tools/llmtool/llmtool/task_drive.py): no change is
  expected, because `WAITING_CI` is already polled. The work package confirms
  this. It must also confirm how the new `WAITING_CI` interacts with the #2491
  block in `_advance_step`, which can turn a `WAITING_CI` step into
  `RUN_REMOTE_TEST`.
- Tests: one existing `task_advance` test module, to be named by the PM. Inject
  `github_get`, the job-log fetch and the re-run request. Pin these cases: one
  re-run per head, off by default, record before request, fall-through on
  refusal, no re-run for a PR-changed test module, and repair after a failed
  re-run. No credential-shaped data is used (Owner #763 A).
- Out of scope: workflow files, Mac checks, docs, gateway and ai-loop checks,
  and `hosted_ci_repair.py`.

### Stop-loss measure

The judgement uses the re-run markers and their outcomes on Task records, and
the CI repair claims in `-ec2` families. Thresholds are `PROPOSED`, not
measured.

- **Judge** once 20 re-runs have been recorded. The figure is the share of
  re-runs that end with `CI_RERUN_PASSED`. Each one is a repair that was not
  spent.
- **Lower volume.** If fewer than 20 re-runs are recorded after 30 days, no
  judgement on the pass share is made. The period runs on until 20 re-runs are
  recorded, and the PM reports the count reached at day 30. The other two stop
  conditions below still apply during the whole period, at any volume.
- **Stop** by setting `ci_rerun_before_repair_max` back to `0` if any of these
  happens:
  - fewer than 2 of the first 20 re-runs pass;
  - a masked change fault is shown, as defined below;
  - a re-run request is refused or left unrecorded more than once.
- **Baseline:** the share of CI repairs that ended no-change or were later
  reverted is `NOT MEASURED` today. The work package's first report states it
  from the same records before the switch is turned on.

#### When a later failure counts against the re-run

A later failure of the same test counts against the re-run only when the
records tie it to the change whose check was re-run. Both must hold:

- **Not before.** No record shows the same test failing before that change's
  first failed attempt: not on `main`, not on the PR's base, and not on the
  first attempt of any other head.
- **After.** The same test fails after that change merged, on `main` or on a
  later head that does not change that test.

A failure that the test already showed before the change counts **for** the
re-run: it is the pre-existing flaky test this option is meant to handle. A
failure for which "not before" cannot be shown counts neither way.

Today the records cannot tell the two cases apart. llmtool keeps no flake
history and no record of CI results on `main` or on a PR's base (see
[What the record holds at that moment](#what-the-record-holds-at-that-moment)).
The failing test names reach the repair packet (`review_repair._ci_failure`,
field `failing_tests`), but whether a stored repair claim keeps them in a form
that can be searched later is `UNKNOWN` from the code read here. Until the
following are recorded, this condition is not used, and the stop rests on the
other two conditions only:

- for every first failed attempt on a head, whether or not a re-run follows:
  head, check, time and failing test names;
- for every re-run: the same fields for both attempts, and the outcome;
- the merge time of the change, so that "before" and "after" can be ordered.

The first work package adds the first two records to the re-run marker and its
outcome. Failures on `main` and on the base stay outside llmtool records; a
later failure there is used only if a named record shows it.
