# CI Failure Outside the Pull Request Scope

## The situation

Advance answers `WAITING_ENV` with the code `CI_FAILURE_OUTSIDE_PR_SCOPE` when a required check failed in a test module that the pull request does not change. On that answer Advance opens no repair and counts nothing.

This answer has two different causes, and the PM tells them apart with one question: **does the same test fail in the newest run of that check on main?**

## Case 1: the same test fails on main (main is red)

If the same test fails in the newest run of that check on main, main is red and the pull request is not at fault. Every open pull request gets the same answer until main is fixed.

What the PM does:

- Holds nothing and spends no repair on it.
- Reports it to the Advisor.
- The fix is a small Task whose own pull request changes the failing file, so that its own check is in scope and can pass.
- After that fix merges, the PM updates the branch of those pull requests whose check actually answered with the outside-scope code `CI_FAILURE_OUTSIDE_PR_SCOPE`; a pull request whose check ran after the fix merged was already tested together with the fixed main and needs nothing. A rerun of the failed check is not enough, because a rerun tests the same merge with the old main again; only a new head on the branch is tested with the fixed main. Updating a branch makes a new head, which needs its tests again and, where the pull request needs one, a new security review, which is why it is done only where the failure is real.

How a red main can arise: two pull requests each pass alone and merge close together, one changing a behaviour that a test of the other pins.

## Case 2: the same test passes on main (the pull request causes the failure)

If the same test passes in the newest run of that check on main, the pull request causes the failure in a file outside what it may write. For example, a test of another module that pins behaviour the pull request changes on purpose.

What the PM does:

- Advance opens no repair on this answer, and a repair cannot widen what the Task may read or write.
- The PM brings it to the Advisor, who rules whether the product or that test's expectation changes.
- The fix goes as a spec correction that continues the same Task with that file added.

## What the PM does not do

In both cases, the PM does not rerun the check in the hope of a different result, and does not close or replace the pull request.
