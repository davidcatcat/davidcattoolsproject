# Advance plan says publish

For the PM. A short note about one answer the advance plan can give.

## The situation

You run advance with the plan option on a Task whose pull request is open. You expect a waiting answer, or an answer about CI. The plan answers PUBLISH instead.

## What it means

The Task's worktree holds changes that are not committed. advance looks at that before it reads any review verdict or any check, so its next step is to publish them.

## Where such changes come from most often

A repair. When advance routes a failed test or a failed check to a repair, it records the repair and starts the Developer inside that same advance call. The Developer can have answered and ended before you look, so no process is visible and the answer of that advance only says that a repair was recorded. The repair Task's own state stays the PM state it was created with; whether the Developer answered is in the Developer part of its record.

## What you do, in order

1. Look at the worktree: which files changed, and when.
2. Read the repair Task's record and confirm that its Developer state is the responded one. The run is named at the top level of the repair Task's record; an empty run field inside the Developer part is no reason to stop.
3. If so, run advance without the plan option. It publishes the change to the same pull request as a new head.
4. Then follow the ordinary flow on that head: remote tests, the reviews that head needs, the checks.

## What you do not do

- Rerun a check of the old head.
- Abandon the repair Task.
- Clean the worktree.

## When there is no Developer answer

If the record shows no Developer answer for the change, you stop and ask the Advisor. The change then has no recorded owner.

## The repair counts

A repair that ran and answered counts as one of the allowed repairs of its kind.
