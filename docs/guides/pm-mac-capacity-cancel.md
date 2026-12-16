# The Mac check ends without a result: no Mac runner

The Mac check on a pull request ends without a result because GitHub had no Mac runner
for one of its jobs. Nothing in the pull request is wrong.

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

## What you do

- Rerun the failed jobs of that Mac run, one rerun at a time, then advance again.
- After a second capacity cancel on the same head, add the `mac-ci-intel` label once so
  the run goes to an Intel runner.
- If the Intel run is also cancelled for capacity, the pull request waits for capacity
  and is retried later.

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
