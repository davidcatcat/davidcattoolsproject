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
- P2b (PR 4404) is done: a start request that GitHub refuses stops the
  head with its reason in three cases: the workflow is disabled,
  the workflow or the ref is not found or is not accessible, or GitHub
  refuses an input of the request.
- This piece of P3 is done: a run that matches by name but fails another
  check (branch, workflow path, actor or triggering actor) is reported as an
  untrusted match with result not known and its own code, never as absent,
  never given up by age and never read for a result. A run passing every
  check still wins.
- P4 (PR 4429) is done: a start whose run is not listed waits with no
  clock and no count; llmtool no longer gives it up by age and sends no
  second request by itself; the wait ends when a run appears, the head
  moves, the workflow is found disabled, or the PM gives the start up
  with the option --abandon-start of the remote test command, which sends
  nothing and lets the next advance send one new request.
- P5 (PR 4439) is done: a start request that GitHub clearly refused for a
  cause llmtool does not name ends its start at once and no longer waits
  for a run that can never appear; such a refusal has an outcome code of
  its own, and a refusal because of a rate limit has a different one;
  advance says in fixed words which of the two it was; the next advance
  sends one new request; no text of GitHub's answer is kept, shown or
  recorded.

## Still counted as unavailable on main, as before

- A listing that cannot be read.
- A start request that GitHub did not accept.
- A start request that GitHub clearly refused for any other cause, or
  because of a rate limit: it is still counted, so a refusal that keeps
  coming still reaches the Owner, but its start is ended at once.
- A start request that got no answer: it is counted and its start is kept
  waiting, as before, because the run may exist.

## Time bound not built

The advisor ruled that reading only runs created since the request is not
built. A run from before the request can never be taken because the request's
name is new for every start; and a bound by time would compare llmtool's
clock with GitHub's, so a clock that runs ahead could hide the right run for
good.

## Still to cut

Nothing; the code line of this work is complete.

## Related merged item

PR 4383 (Issue #4374) was merged. It recognised a Mac run in which both the
select job and the check job were cancelled with no runner as a capacity
cancel, so advance said so and did not only report that it waited.

The PM guide for a waiting start is pm-hosted-test-start-waiting.md in docs/guides.
