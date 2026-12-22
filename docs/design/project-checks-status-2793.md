# Project checks status (#2793)

## The question

A registered project is another repository that llmtool works in. Before
llmtool pushes a project Task's branch, the project's own declared checks —
the commands the Owner registers with the project — should run on the exact
commit. Before this work, llmtool ran none of them, and a project Task's
test step refuses with a fixed code; publish now runs them.

## What the Owner decided

- The checks may run on the Owner's Mac, and they may use the network
  (relayed on issue 2793).
- Project registration no longer checks GitHub permissions (relayed on
  issue 4501, merged in pull request 4502).
- The test repository the Owner named for acceptance is to be registered
  once the checks can run (relayed on issue 2793).

## What exists on main

- A validator of the declared checks.
- A runner that exports a clean copy of the exact commit into a private
  folder and runs a command there with a private home folder, a private
  temporary folder and a short environment.
- A runner of the declared local checks over that copy. It records each
  result, and it records a run that hits its time limit as timed out,
  distinct from a failure.
- Publish calls them, in pull request 4529: in project mode, publish runs
  the declared local checks on the exact commit before the push and stops
  before the push when a check fails, does not finish or is refused, and a
  project with no declared check stops as not tested.
- Project mode carries the declared checks, validated, from the registered
  trust (pull request 4505).
- A design note for running them before the push (pull request 4515,
  [project-checks-run-before-push-2793.md](project-checks-run-before-push-2793.md)
  in this folder).
- A private export of the exact commit that starts no Git in the project or
  under its settings (pull request 4517).
- A private store of check decisions keyed by project, Task, commit and
  trust digest (pull request 4519).

## The pieces

1. Project mode carries the declared checks: merged.
2. Running them before the push, in four code pieces from the design note:
   the private export (merged), the run of one check in that copy with
   network allowed and no sign-in (merged, in pull request 4518), the store
   of decisions (merged), and the wiring into publish, which stops before
   the push if a check fails, does not finish or is refused (merged, in
   pull request 4529).
3. The test repository is registered, under the Owner's word relayed on
   issue 2793, and the first real Task on it ran its declared check on
   the exact commit before the push, which passed, and opened its pull
   request, as recorded on issue 2793.
4. The steps that follow publish (review, the merge decision at the exact
   head, the merge and one review repair) follow the design note
   [project-review-merge-after-publish-2793.md](project-review-merge-after-publish-2793.md)
   in this folder, merged in pull request 4533 (c768858c). All five of
   its code pieces are merged, and nothing of them is in work: the
   review dispatch (pull request 4546), the merge decision at the exact
   head (pull request 4536), the exact-head merge call (pull request
   4537), the wiring of advance to them (pull request 4540) and the one
   review repair (pull request 4550); the review dispatch and the one
   review repair act only when the formal review setting requires a
   review; the first two Tasks of the test repository were merged by
   advance at their published heads, as recorded on issue 2793.

[a13-project-tests-wiring-plan-2793.md](a13-project-tests-wiring-plan-2793.md)
holds the plan in this folder. This page is the short status and the plan
keeps the detail. The plan's open questions 2 and 3 (running on the llmtool
machine, network) are answered by the Owner's decision above.
