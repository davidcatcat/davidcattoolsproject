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

This answer starts no run and opens no repair.

## Which Mac run counts

For the head of a pull request, completion takes its Mac evidence from the one Mac
workflow run with the highest run number, and the capacity check reads the newest Mac
check run. A run started by a label is always newer than the runs before it.

So a rerun of an older Mac run is not read: while it runs, advance keeps answering
from the newest run, and the PM's stepper stops on that answer. A rerun of the newest
run is seen as in progress, and advance answers that it waits for CI with the code
**MAC_CI_RERUN_PENDING**.

## What you do

- Rerun the failed jobs of the newest Mac run, one rerun at a time, then advance
  again. A rerun keeps the run on the same kind of runner.
- After a second capacity cancel on the same head, add the `mac-ci-intel` label so
  the new run goes to an Intel runner. Adding the label starts a new run and is not a
  rerun, so add it only when no Mac run is in progress on the pull request, and
  remove it after that run has ended.
- To go back from an Intel run to an ordinary runner, do not rerun the earlier run:
  with no Mac run in progress on the pull request, remove the `mac-ci` label and add
  it again, which starts a fresh run with the newest number.

## What cancels a Mac run by accident

The Mac workflow starts when a pull request is opened, reopened, pushed to, or given a
label — any label. It allows one run per pull request and cancels the one in progress
when a new one starts. So adding any label, or pushing, while a Mac run is in progress
cancels that run. Removing a label starts nothing.

## A shape advance does not recognise

The select job succeeded, some shard jobs succeeded, and another was cancelled with no
runner. Advance treats that shape as a failure.

## Known open defect, Issue #4396

An advance that reads the Mac run in the moment it completes can find the job listing
not settled, get no capacity answer, and open a counted repair that a Developer then
answers. If that happens and the worktree holds the Developer's change, the way on is
the ordinary publish of that change by advance, not a rerun of the old run.

## Related

Issue #4374, for the shape with both jobs cancelled.
