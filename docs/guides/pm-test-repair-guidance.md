# Guidance for a test repair

The `llmtool task advance` command takes the option `--test-repair-guidance` with a short
text. The text goes to the test repair that this advance opens or retries.

The option applies to three kinds of failure:

- a failed remote test,
- a failed required check of hosted CI (the Mac or Linux check), and
- a failed completion test.

When the plan of this advance is any other step, it refuses with
`ADVANCE_GUIDANCE_NOT_TEST_REPAIR` and writes nothing. Using the same option with `--plan`
shows which test repair would get the text.

The guidance is given only at the moment the repair is opened. Any plain `task advance` that
runs first, for example from a script that steps the Task in a loop, opens the repair without
the text. The PM stops such a script before running the advance with the guidance.

This includes an advance whose planned step is the completion step and not a repair: when the
completion step finds a failed completion test or a failed required check on the head, that
same advance opens or retries the test repair, and the repair gets the text. The answer says
under `test_repair_guidance` whether the text was used and for which kind of failure. When that
advance opens no repair, for example because the completion step passed, or because the machine
was missing and the check is run again, the answer carries `ADVANCE_GUIDANCE_NOT_TEST_REPAIR`
and says that the text was not used; the PM gives the text again on the advance that may open
the repair.

So while a test or check of the head may still fail, the PM runs each advance of that Task by
hand and gives the guidance on the advance that would open the repair, and runs no stepping
script on it.

`task repair --guidance` is for a review FAIL and does not apply to a test failure.

The source is the task advance option and its help text in tools/llmtool/llmtool/task_submission_cli.py and task_advance.py.
