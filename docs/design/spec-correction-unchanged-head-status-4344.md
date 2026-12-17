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

Piece 2, pull request 4424, gives the AGY and home LLM routes the same carried result. On these two routes the carried result is recorded only when the Task is an established spec correction; a repair Task that changes nothing is recorded as before.

Piece 3a, pull request 4451, gives the OpenCode route the same carried result, on the same conditions; a run on that route that changes nothing and gives no reply is rejected as an invalid answer, as before.

## 3. What stays refused on every route

A result with an empty change.

A repair Task that changes nothing.

Any continuation that is not an established spec correction.

## 4. The other routes

On the Codex Developer route a run that changes nothing is rejected as an invalid answer.

That happens in the route's delegate after the run ended, before the rule is reached, and the rejection is recorded.

So on this route a spec correction at an unchanged head has no way forward on main yet.

## 5. Still to do

The last piece gives the Codex Developer route the carried result. On this route the carried result has to take the place of the rejection before it is recorded. It is in work.

## 6. What a PM does meanwhile on the Codex Developer route without the carried result

Do not send a spec correction whose only change is acceptance text and expect it to pass.

Ask the Advisor.
