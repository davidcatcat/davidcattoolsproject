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
settle was not done and the worktree is left as the run left it. A Claude run has no
settle step.

Take the answer, with the files it names, to the Advisor. The Advisor judges whether
the spec was short. When it was, it gives a spec correction: the same Task continues
with the files added to the read list and the write list, with a limit saying how far
each file may change, and with the correction written in the goal, so the Developer
receives it.

The correction continues on the same worktree when the record shows the edits were
saved or the worktree is clean, and on a fresh worktree when the record shows
`CODEX_BLOCKED_D6_DIRTY` or a Claude run left uncommitted edits. The correction never
widens the scope beyond what the goal needs: it gives the files the answer names and
the correction it asks for, and nothing more.

The source is the Developer packet builders in tools/llmtool/llmtool/task_submission_cli.py
(`_codex_direct_prompt`, `run_task_agy_delegate`, `run_task_claude_delegate`) and the
settle step and its cause codes in tools/llmtool/llmtool/gw_agent_partial_restore.py
(`settle_codex_blocked`, `CODEX_BLOCKED_EDITS_SAVED`, `CODEX_BLOCKED_D6_DIRTY`).
