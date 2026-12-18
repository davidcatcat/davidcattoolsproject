# Guidance for a test repair

The `llmtool task advance` command takes the option `--test-repair-guidance` with a short
text. The text goes to the test repair that this advance opens or retries.

The option applies to three kinds of failure:

- a failed remote test,
- a failed required check of hosted CI (the Mac or Linux check), and
- a failed completion test.

When this advance would take any other step, it refuses with `ADVANCE_GUIDANCE_NOT_TEST_REPAIR`
and writes nothing. Using the same option with `--plan` shows which test repair would get the
text.

The guidance is given only at the moment the repair is opened. Any plain `task advance` that
runs first, for example from a script that steps the Task in a loop, opens the repair without
the text. The PM stops such a script before running the advance with the guidance.

`task repair --guidance` is for a review FAIL and does not apply to a test failure.

The source is the task advance option and its help text in tools/llmtool/llmtool/task_submission_cli.py and task_advance.py.
