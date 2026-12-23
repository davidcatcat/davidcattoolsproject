# The Mac check ends without a result: no Mac runner

The Mac check on a pull request ends without a result because GitHub had no Mac runner
for one of its jobs. Nothing in the pull request is wrong. A pull request that changes
only documentation has no Mac check to wait for.

## What advance answers

For the Mac run on the exact head of the pull request, advance answers with the state
**WAITING_ENV** and the code **CI_ENV_MAC_CAPACITY_CANCELLED** when the run has one of
these shapes:

1. The check job was cancelled with no runner and no steps, while the select job
   succeeded — or was itself cancelled — and no job failed or timed out.
2. The select job was cancelled, and the check job failed only in the step named
   *Shard results*.
3. The select job succeeded, every shard job was cancelled or skipped with at least one
   cancelled, and the check job failed only in the step named *Shard results*.
4. The select job succeeded, at least one shard job was cancelled with no runner and no
   steps, every other shard job succeeded, was skipped, or was itself cancelled with no
   runner and no steps, no job failed or timed out, and the check job failed only in the
   step named *Shard results*. (A cancelled shard that was taken by a runner or ran a
   step in a run where other shards succeeded is still treated as a failure.)

This answer starts no run and opens no repair.

If the Mac run's job listing, workflow run, or pull request file list is unreadable,
unusable, or not yet settled, advance answers with the state **WAITING_CI** and the
code **MAC_CI_EVIDENCE_UNAVAILABLE** without opening a repair, and the next advance
reads the run again.

## Which Mac run counts

For the head of a pull request, completion takes its Mac evidence from the one Mac
workflow run with the highest run number, and the capacity check reads the newest Mac
check run. A run started by a label is always newer than the runs before it.

So a rerun of an older Mac run is not read: while it runs, advance keeps answering
from the newest run, and the PM's stepper stops on that answer. A rerun of the newest
run is seen as in progress, and advance answers that it waits for CI with the code
**MAC_CI_RERUN_PENDING**.

## While a job is still queued

A Mac run can stay unsettled for a long time. Its select job may end cancelled
after about fifteen minutes with no runner and no steps, while its check job stays
queued, waiting for the same kind of runner. That run is still alive: nothing on
our side cancelled it, because a cancel by a new run or by a label ends the whole
run. While any job of the newest Mac run is queued or running, advance answers
that it waits for CI, and the code may be CI_WORKFLOW_JOBS_INVALID. Then wait and
change nothing: add no label, push nothing and start no rerun, because a label or
a push cancels the queued run and a rerun is possible only after the run has
ended. A queued job is not a hung job, however long it waits. When the run has
ended, read the answer of advance again and follow the section What you do.

## What you do

- Rerun the failed jobs of the newest Mac run, one rerun at a time, then advance
  again. A rerun keeps the run on the same kind of runner.
- After a second capacity cancel on the same head, add the `mac-ci-intel` label so
  the new run goes to an Intel runner. Adding the label starts a new run and is not a
  rerun, so add it only when no Mac run is in progress on the pull request, and
  remove it after that run has ended. The section When no ordinary runner starts at
  all is the exception to the second cancel.
- To go back from an Intel run to an ordinary runner, do not rerun the earlier run:
  with no Mac run in progress on the pull request, remove the `mac-ci` label and add
  it again, which starts a fresh run with the newest number.

## When no ordinary runner starts at all

On 2026-12-23, many pull requests waited at once and no ordinary Mac runner started a
job for any of them. The second cancel is a practice and not a gate, because the same
Mac job runs at the same head on the other kind of runner. In that situation:

1. When several pull requests wait and no ordinary Mac runner has started a job for
   about fifteen minutes, the `mac-ci-intel` label may be added after the first
   cancel, and the rerun is left out.
2. This holds only when the older run has ended. A run whose select job was cancelled
   can no longer pass, but its check job may still be queued, and that job is made to
   run also after a cancel. When the select job of the older run was cancelled and its
   check job is still queued, the PM sends one ordinary cancel for that run, waits
   until the run reads as completed, and only then adds the label. On 2026-12-23,
   three such runs did end as cancelled after an ordinary cancel, but late — between
   about seven and about twenty minutes after it, which is what was seen on that day
   and no promise — and the new Intel run of each pull request then started by itself.
   During the wait the run still reads as queued; that is no sign that the cancel
   failed, and it is not sent again and again. A forced cancel is not used, because
   the repository's rules allow no force operations, and it was not needed. A label
   that was added too early does no harm beyond the wait: the new run stays pending
   until the older one has ended.
3. A run whose select job is still queued is left alone for the same reason.
4. Move two pull requests at a time, because Intel runners are few too and a job
   there can also be cancelled after about fifteen minutes; a pull request whose
   select job reports the mode full starts three Intel jobs, and then no further one
   is added until they run.
5. While the Intel run is going, add no other label and push nothing.
6. A test that fails on the Intel runner is a real failure and not a capacity
   matter.

## What cancels a Mac run by accident

The Mac workflow starts when a pull request is opened, reopened, pushed to, or given a
label — any label. It allows one run per pull request and cancels the one in progress
when a new one starts. So adding any label, or pushing, while a Mac run is in progress
cancels that run. Removing a label starts nothing.

## Related

- Issue #4374, for the shape with both jobs cancelled.
- Issue #4396, for the mixed-shard no-runner shape and waiting on an unsettled or
  unreadable listing.
