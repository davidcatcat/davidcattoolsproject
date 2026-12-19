# An idle note was refused: the PM-needed check could not be read.

For the PM. A short note about one answer the idle note command can give.

## The situation

You run `llmtool task idle-note` for an idle Developer route. The command refuses with the code `IDLE_NOTE_PM_NEEDED_UNREADABLE` and records no note.

Before it records anything, the command checks which Tasks need the PM, so that a route still holding a Task the PM must act on does not get a false idle note. This refusal is that check itself: it could not be read, and a note is never recorded on doubt. The check is `pm_needed` in tools/llmtool/llmtool/idle_route_reminder.py. The refusal and the fixed cause are computed by `_refuse_pm_needed` and `_exception_cause` in tools/llmtool/llmtool/idle_route_notes.py, and the one-line JSON answer is printed by `run_idle_note` in the same file.

## The cause

Since pull request 4614 the answer carries a `cause` field with one fixed value:

- A Task store code such as `TASK_STORE_BUSY`, when the store raised one.
- The name of the error type that was raised, when the error carried no valid Task store code.
- `UNKNOWN_EXCEPTION`, when that name is not a plain name.
- `SCAN_IN_DOUBT`, when the check gave no answer because the store kept changing while it was read.

The cause is the only detail the answer carries: no message and no path is printed with it.

## What you do, by cause

`TASK_STORE_BUSY` or `SCAN_IN_DOUBT`: another llmtool command is writing the store. Wait for the running drives, advances or abandons to finish, and run the idle note once more.

Any other cause: do not retry in a loop. Record the code and the cause on issue 4380 and tell the Advisor.

## A line without a cause

Before this change the answer had no `cause` field. An older line without it says nothing about why the check could not be read.
