# Addendum: hosted-run-never-appears-3662

This page records a few facts gathered around the design note [hosted-run-never-appears-3662.md](hosted-run-never-appears-3662.md) in this folder. It says only what is recorded below.

## Part 1. What GitHub's REST documentation says

The documentation page for Actions workflows was read on 2026-12-16. On that page:

- For the endpoint that creates a workflow dispatch event, the documented success answer is status 200 with a body that holds the identity of the created run in three fields: `workflow_run_id`, `run_url` and `html_url`.
- The only documented request body fields are `ref` and `inputs`.
- No error status is documented for the endpoint.
- The page does not say from which API version the body is returned. llmtool pins an API version header in its request, so whether the body comes back for llmtool's request is not confirmed by the documentation.
- For listing workflow runs, the documentation gives a default page size of 30 and a maximum of 100, and a `created` filter whose syntax the page leaves to GitHub's search syntax documentation.

Part 1 is what the documentation said on the date read, and it may change.

## Part 2. What follows for the pieces of the design note

Piece P1 must treat an accepted answer that holds a run identity and an accepted answer that holds none as two valid cases, and must not assume an error status that the documentation does not name.

## Part 3. The Advisor's rulings of 2026-12-16, recorded on the Issue

- Option 1 of the note is built together with the corrected listing of Option 2.
- The witness rule of Option 2 is not built.
- A start whose answer was lost waits in plain view with no clock and no count, and ends when a run appears, the head moves, the workflow is disabled, or an explicit command gives it up.

## Part 4. The order

Pieces P1 to P3 come after the piece that stops counting a run not listed after an accepted request (H2), because they change the same modules.
