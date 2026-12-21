# A Developer run ended BLOCKED and names files outside its lists

A Developer run comes back with a BLOCKED result and an answer. When the answer names
files the Developer needs that are outside the spec's
read list or write list, the spec is probably short: the Developer was not given those
files, so the work has to continue from a corrected spec, not by asking again.

The Developer receives the spec's goal, acceptance criteria, read list and write list,
and that is all of the spec it receives: the spec's request field is not sent to it.
So every requirement, ruling or correction the Developer is to act on has to be in the
goal or in the acceptance, never only in the request.

Read the Task record, not the dispatch line, to see that a run ended and what it left
behind. For a Codex run, the settle step then records its outcome as one of two fixed
cause codes in the Task record: `CODEX_BLOCKED_EDITS_SAVED` when the uncommitted edits
were saved and the worktree was put back clean, or `CODEX_BLOCKED_D6_DIRTY` when the
settle was not done and the worktree is left as the run left it. For a Claude, AGY or
OpenCode run, the marker settle step records the outcome the same way: a run whose
final reply begins with the stop marker, the word BLOCKED or SPEC_MISMATCH followed by
a colon, is recorded as stopped and the record's error code is CLAUDE_BLOCKED_RESULT
for a Claude run, AGY_BLOCKED_RESULT for an AGY run and OPENCODE_BLOCKED_RESULT for an
OpenCode run. When such a run left edits, all inside its write list, and its process
is confirmed ended, the settle step saves the edits to a private file beside the Task
store, in the folder claude-blocked-diffs, agy-blocked-diffs or opencode-blocked-diffs
by route, puts the worktree back to the commit the run started from, and the record's
error cause is CLAUDE_BLOCKED_EDITS_SAVED, AGY_BLOCKED_EDITS_SAVED or
OPENCODE_BLOCKED_EDITS_SAVED. Otherwise the worktree is left as the run left it and
the error cause is CLAUDE_BLOCKED_D6_DIRTY, AGY_BLOCKED_D6_DIRTY or
OPENCODE_BLOCKED_D6_DIRTY.

Take the answer, with the files it names, to the Advisor. The Advisor judges whether
the spec was short. When it was, it gives a spec correction: the same Task continues
with the files added to the read list and the write list, with a limit saying how far
each file may change, and with the correction written in the goal, so the Developer
receives it.

The correction continues on the same worktree when the record shows the EDITS_SAVED
cause of any route or the worktree is clean, and on a fresh worktree when the record
shows a D6_DIRTY cause of any route. The correction never
widens the scope beyond what the goal needs: it gives the files the answer names and
the correction it asks for, and nothing more.

A finished run recorded as stopped: since pull request 4739 (issue 4728), a reply
that begins with the stop marker and whose stated reason is the single word none is
handled as a normal result for the Claude, AGY and OpenCode routes, so the recorded
case no longer loses a run; every other reply that begins with a marker still counts
as stopped. The limit did not help: a spec's limits are not sent to the Developer,
so the report form belongs in the goal; a second finished run was lost the same day
with the limit in place, and what worked was a sentence in the goal that says how
the final reply begins. What stays true for another reason: the saved file the
settle step left beside the Task store is a record only; no llmtool command gives
the saved edits back to a run; nobody applies them to a worktree by hand; the
Advisor rules the case; and the work is dispatched again as a spec correction of the
same Task.

The source is the Developer packet builders in tools/llmtool/llmtool/task_submission_cli.py
(`_codex_direct_prompt`, `run_task_agy_delegate`, `run_task_claude_delegate`) and the
settle step and its cause codes in tools/llmtool/llmtool/gw_agent_partial_restore.py
(`settle_codex_blocked`, `CODEX_BLOCKED_EDITS_SAVED`, `CODEX_BLOCKED_D6_DIRTY`,
`settle_marker_blocked`, `CLAUDE_BLOCKED_EDITS_SAVED`, `AGY_BLOCKED_EDITS_SAVED`,
`OPENCODE_BLOCKED_EDITS_SAVED`, `CLAUDE_BLOCKED_D6_DIRTY`, `AGY_BLOCKED_D6_DIRTY`,
`OPENCODE_BLOCKED_D6_DIRTY`).
