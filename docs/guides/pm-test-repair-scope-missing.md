# Test Repair Scope Missing

## The situation

Task advance stops with the code `TEST_REPAIR_SCOPE_MISSING` when the exact-head test run fails in a test file that is in neither the read list nor the write list of the Task, and it names the failing test files. It claims no repair and counts nothing, because a repair run reads only the Task's lists and so could not answer that failure.

The stop's own next step is a spec correction by the PM that adds those test files to the read list, and to the write list when the repair must edit them. The PM brings the stop to the Advisor, who reads the failing test name, what the change touches, and the other test evidence of the same head, and rules which of two cases it is.

## Case 1: the change causes the failure

The failing test pins something the change alters.

What the PM does:

- The Advisor gives a spec correction that continues the same Task with the test file added, in the read list only when the product must change, and in the write list when the test's expectation must change.
- A test module of the chat screen that would then sit in the write list beside other files needs Owner acceptance at merge, so the Advisor keeps it in the read list where that is enough.

## Case 2: the failure is not caused by the change

The real case of 2026-12-21: one test of the chat screen failed once on the test host for a pull request whose change was the name of one settings field and touched nothing that test uses; the hosted Linux check of the same head had passed with that module in it, and that test had failed in none of the 494 stored test receipts of the eight days before. The Advisor ruled it a one-off.

What the PM does:

- The pull request was behind main, so the PM ran the command `llmtool task update-branch` for it, which made a new head; task advance then ran the exact-head test on the new head, and it passed.
- No repair was spent and no spec correction was needed.

## What the PM does not do

The PM does not start a repair by hand, does not add the test file to the lists without the Advisor's ruling, and does not treat a failure as a one-off without the evidence of the same head. If the same test fails again on the new head it is not a one-off, and the case goes back to the Advisor as case 1.
