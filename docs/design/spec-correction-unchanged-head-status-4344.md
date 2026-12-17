# Spec correction at an unchanged head: status (4344)

## 1. The problem

A spec correction is a Task that continues another with corrected acceptance text.

When the code already meets the corrected text, its Developer rightly changes nothing.

llmtool refused such a continuation with the code CONTINUATION_RESULT_EMPTY. So the corrected text could never be reviewed again at the same head.

The case that showed it was pull request 4293, an AGY Task.

## 2. What is merged

Piece 1, pull request 4354, works on the Claude route.

A run that changes nothing on a worktree whose head already holds the committed result of its line of Tasks records that result as carried. Carried means the whole change from the worktree's base to its head, with a note that the run itself changed nothing.

An established spec correction with such a carried result is no longer refused. This holds at both places the rule is checked: advance and the result event.

The tests run again over the whole change. A new review binds the corrected contract at the same head. No gate is skipped.

## 3. What stays refused on every route

A result with an empty change.

A repair Task that changes nothing.

Any continuation that is not an established spec correction.

## 4. The other routes

On the AGY, home LLM and OpenCode routes a run that changes nothing records an answer with an empty change. That is refused with CONTINUATION_RESULT_EMPTY.

On the Codex Developer route such a run is rejected inside the route as an invalid answer. That happens before the rule is reached.

So on these four routes a spec correction at an unchanged head has no way forward on main yet.

## 5. Still to do

Piece 2 gives the AGY and home LLM routes the same carried result. It is in work as pull request 4424 and is not merged.

A later piece does the same for the OpenCode and Codex Developer routes. Their results have another shape.

## 6. What a PM does meanwhile on a route without the carried result

Do not send a spec correction whose only change is acceptance text and expect it to pass.

Ask the Advisor.
