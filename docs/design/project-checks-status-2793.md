# Project checks status (#2793)

## The question

A registered project is another repository that llmtool works in. Before
llmtool pushes a project Task's branch, the project's own declared checks —
the commands the Owner registers with the project — should run on the exact
commit. On main, llmtool runs none of them, and a project Task's test step
refuses with a fixed code.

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
- None of these is called by advance yet.

## The pieces

1. Project mode carries the declared checks, validated, from the registered
   trust: in work.
2. advance runs the declared local checks on the exact commit before the
   push, and stops before the push if one fails, does not finish or is
   refused: not started.
3. Registering the test repository and one real Task on it: after piece 2.

[a13-project-tests-wiring-plan-2793.md](a13-project-tests-wiring-plan-2793.md)
holds the plan in this folder. This page is the short status and the plan
keeps the detail. The plan's open questions 2 and 3 (running on the llmtool
machine, network) are answered by the Owner's decision above.
