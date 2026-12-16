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
  list, or no answer. Nothing acts on it yet.

## Still counted as unavailable on main, as before

- A listing that cannot be read.
- A start request that GitHub did not accept, or that was given up.

## In flight, not merged

- Piece P2a, in which a run identity in the answer is used only after that
  one run is read and passes the same checks a run found in the listing must
  pass, and a refusal because the workflow is disabled ends as the disabled
  workflow already does. GitHub's documentation does not confirm that the
  answer carries a run identity for the API version llmtool names, so that
  case may not occur in practice and is harmless when it does not.

## Still to cut, in this order

1. P2b, a refusal for any other reason stops the head with its reason, which
   needs the advance step and so follows P2a.
2. P3, the rest of the corrected listing: only runs created since the request,
   and a run that matches by name but fails another check is reported as such
   and not as absent.
3. P4, removing the fixed give-up point.

Advisor's ruling of 2026-12-16 for P4: a start whose answer was lost waits in
plain view with no clock and no count, and ends when a run appears, the head
moves, the workflow is disabled or an explicit command gives it up.

## Related open item

PR 4383 (Issue #4374) recognises a Mac run in which both the select job and
the check job were cancelled with no runner as a capacity cancel, so advance
says so and does not only report that it waits.
