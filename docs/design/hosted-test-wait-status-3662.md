# Hosted test wait status (3662)

Design note: [hosted-run-never-appears-3662.md](hosted-run-never-appears-3662.md)
Addendum: [hosted-run-never-appears-3662-addendum.md](hosted-run-never-appears-3662-addendum.md)

The work follows the Owner's rule, relayed on the Issue: limits of the
time-bound kind are removed and replaced by finding the cause.

## Merged on main

- PR 4347 (H1) gives a hosted test run that was found and is still queued or
  running an outcome code of its own, which is not counted as the hosted place
  being unavailable. Advance keeps reading the same run and does not stop for
  the Owner on that ground.
- PR 4356 (H2) does the same for a run that is not listed yet after GitHub
  accepted the start request, and makes the lookup read the listing page by
  page so that a run cannot be missed for not being on the first page.
- PR 4358 is the design note for replacing the fixed give-up point by signals.
- PR 4365 is its addendum with what GitHub's documentation said on 2026-12-16.
- PR 4372 (P1) keeps, on the side that sends the start request, a small
  closed description of GitHub's answer: accepted with the new run's
  identity, accepted without one, refused with a reason from a short closed
  list, or no answer.
- P2a is done: a run identity in the answer is used only after that one run
  is read and passes the same checks a run found in the listing must pass,
  and a refusal because the workflow is disabled ends as the disabled
  workflow already does. GitHub's documentation does not confirm that the
  answer carries a run identity for the API version llmtool names, so that
  case may not occur in practice and is harmless when it does not.
- P2b is done for the named refusals only: a refusal GitHub gives for one of
  the short closed reasons (disabled workflow, workflow or ref not found,
  input refused) stops the head with its reason. A refusal for any other
  reason is not treated as a named stop on main: it keeps the unconfirmed
  answer and its count, then waits as below.
- P3 is done: the run listing is read page by page up to the page limit,
  and a run that matches by name but fails another check (branch, workflow
  path, actor or triggering actor) is reported as an untrusted match with
  result not known and its own code, never as absent, never given up by age
  and never read for a result. A run passing every check still wins.
- P4 is done: the fixed 1800-second give-up point is removed. A readable
  listing with no run of this request always answers that the run is not
  listed, however old the start is: that outcome is recorded once per
  dispatch, not counted toward the hosted stop, the start is kept and no new
  request is sent. This is the visible wait.
- The wait ends in four ways: a run of this request appears and is taken as
  before; the head moves and a new start is made for the new head; the
  workflow is found not active while the start waits, which ends the start
  with the existing disabled-workflow answer and stop; or the PM gives the
  start up with the `--abandon-start` option on `task remote-test` (valid
  only for the hosted place and only when a matching start is waiting). That
  option marks the waiting start abandoned, sends nothing itself, says so,
  and the next advance sends a new request. While the start waits, the
  advance answer for the not-listed outcome names that option.

## Still counted as unavailable on main, as before

- A listing that cannot be read, with its count and stop unchanged.
- A start request that GitHub did not accept, or whose answer was lost: its
  first answer and count stay as before, and later reads wait as above.

## Time bound not built

The advisor ruled that reading only runs created since the request is not
built. A run from before the request can never be taken because the request's
name is new for every start; and a bound by time would compare llmtool's
clock with GitHub's, so a clock that runs ahead could hide the right run for
good.

## Still to do

- Telling apart a refusal for an unnamed reason from a start request that
  got no answer is a later piece; both keep the unconfirmed answer, its
  count and then the wait.

## Related open item

PR 4383 (Issue #4374) recognises a Mac run in which both the select job and
the check job were cancelled with no runner as a capacity cancel, so advance
says so and does not only report that it waits.
