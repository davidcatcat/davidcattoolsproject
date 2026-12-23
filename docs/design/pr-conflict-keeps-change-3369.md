# Design note: keep the change when a pull request conflicts with main (#3369)

Status: design note only. It decides nothing and changes no code, test, setting or rule. Every piece named below needs its own Task.

Source commit: `cced47ef9352dbca9741b0125cd0d6c0fd2b21af`. Code is named by file and function, without line anchors.

How facts are marked:

- No mark: read in the code or text at the source commit.
- **[Task]**: stated by the Task, not checked here.
- **[Reasoning]**: the writer's analysis, not a code fact. Nothing was run to prove it.
- **UNKNOWN**: not read, and not guessed.

## 1. The answer in short

- The change is lost because llmtool has one resolver for a conflict, and it accepts only the guidance digest file. For any other file the stop tells the PM to start again from main.
- A merge of main with a resolved conflict is not refused everywhere. The scope check of completion already accepts it when the conflicting files are in the write paths. The checks that refuse it are the ones that compare the head with the recorded result of the first Developer run.
- No way saves the exact-head tests, the CI or the review. A way can save only Developer work, and the risk that files are written differently the second time.
- Recommendation: way A, in the two-commit form of section 4. First piece: a read-only report that names the conflicting files at the stop. It is useful with way C too, so it is not lost if A is never built.

## 2. What happens now

### 2.1 Where the stop arises

All in [task_advance.py](../../tools/llmtool/llmtool/task_advance.py):

1. `_advance_step` reads the pull request. `_dirty_bound_pr` is true when the open pull request is at the clean head of the worktree, is the recorded one, and GitHub says `mergeable_state` is `dirty`. The step then becomes `STOPPED` with `MERGE_PR_CONFLICT`, before any label, test or review.
2. `_guidance_candidate` asks `can_resolve` in [guidance_conflict.py](../../tools/llmtool/llmtool/guidance_conflict.py). Its `_prepare` runs `git merge-tree` and gives an answer only when the list of conflicting files is exactly the digest file. Then `_resolve_guidance` can build, push and record the merge.
3. In every other case the stop carries the text of `_conflict_reapply_message`: reapply from current main in a new worktree, as a continuation of the Task, and close the old pull request.
4. With an explicit merge, `_merge_main_gate` returns the same code, and the same text is added.

`_prepare` already receives the names of the conflicting files from Git. It drops them, and the stop does not show them. The [guide for this case](../guides/pm-pr-conflicts-with-main.md) then asks for a package that holds the whole work.

### 2.2 Why a Developer cannot resolve it

- A Developer has no Git, and the worktree stays on the old base. Main's version of the file is not in it (guide, "What it means").
- The PM cannot put a half-finished merge there either. `bind_executor_task` in [task_completion.py](../../tools/llmtool/llmtool/task_completion.py) refuses an unclean tree with `D6_TREE_NOT_CLEAN`, and `run_route` in [developer_routes/base.py](../../tools/llmtool/llmtool/developer_routes/base.py) refuses it again.
- **[Reasoning]** An edit of the file on the old base normally does not help. Git still sees two different changes to the same lines since the common base.
- `task update-branch` ([task_update_branch.py](../../tools/llmtool/llmtool/task_update_branch.py)) asks GitHub to merge main. The guide says this works only without a conflict.

### 2.3 The recorded cases

- Pull request 4756 (guide): one conflicting test file, a useless continuation, then a new Task that merged as 4758 without a repair.
- Pull request 4997 **[Task]**: three of four files had no conflict, and the Developer still wrote two of them anew. Whether main had also changed one of the three files is UNKNOWN. This matters for way B (section 5).

How often this stop occurs, and what a reapply costs on average, is UNKNOWN.

## 3. Which checks a merge of main in the branch would meet

Names used below:

- **H**: the published head of the Task, before the merge.
- **P**: main at the time of the merge, read with `read_authenticated_main_sha`.
- **One-commit form**: a single merge of H and P that already holds the resolved files.
- **Two-commit form**: **M**, a merge of H and P made by llmtool alone with the conflict still open, then **R**, an ordinary commit with the Developer's resolution. `guidance_conflict.build` has this form: a merge, then a refresh commit.

| Step | Function | What it does with such a merge |
| --- | --- | --- |
| Start of the Developer | `bind_executor_task`, `run_route` | An open merge in the working tree refuses. M as a commit passes, once it is the registered head and the tree is clean. |
| Publish, uncommitted files | `_publish_task` | It compares the tree with `HEAD`. An open merge shows main's files as changed, so `PUBLISH_OUT_OF_SCOPE`. If all were in scope, the new commit would have two parents, and the test for exactly one parent refuses with `PUBLISH_COMMAND_FAILED`. |
| Publish, remote branch ahead | `_adopt_remote_main_merge` | Adopts only a merge without a conflict. A resolved one stays `PUBLISH_NON_FAST_FORWARD`. |
| Publish, added commits | `_publish_added_commits`, `_publish_commit_paths` | For a merge, only paths that differ from every parent count. For M these are conflicting files and files that both sides changed. They are normally inside the write paths. |
| Publish, known main | `_publish_base_commits` | P's history is left out only if a base contains it: main's present tip when it is local, or the recorded main pin. If main moved on and the pin is older than P, main's own commits count as added, so `PUBLISH_OUT_OF_SCOPE`. |
| Publish, sensitive screen | `_publish_commit_diff`, `_publish_screen_commits` | The paths of M are compared with H, so lines from main are screened too. A hit in main's text would stop the Task. |
| Record of the result | `record_result` in [d6_worktree_lifecycle.py](../../tools/llmtool/scripts/d6_worktree_lifecycle.py) | Needs a clean tree and a head that descends from the old one. M and R pass this. It then runs the environment check on the new head. |
| Environment check | `_validate_bootstrap_sources` in [d6_worktree_env.py](../../tools/llmtool/scripts/d6_worktree_env.py) | Compares the bootstrap files with the base of the worktree. If main changed one since then, `D6_BOOTSTRAP_SOURCE_MISMATCH`. The carried environment mode was not read to the end: UNKNOWN. |
| Completion, write paths | `_developer_changed_paths`, `_merge_resolution_paths` | Leaves out files that are the same as in main. Counts every conflicting file as Developer work. **Passes** when these are in the write paths, else `RESULT_SCOPE_MISMATCH`. |
| Completion, recorded result | `_developer_tip`, `verify_artifact_applied`, `collect_claude_result` | **Refuses.** `_developer_tip` removes only merges without a conflict, so the merge stays part of the Developer's result and the recorded artifact no longer matches: `DEVELOPER_ARTIFACT_RESULT_MISMATCH`, `DEVELOPER_ARTIFACT_RESULT_TREE_MISMATCH`, or `DEVELOPER_ARTIFACT_CHAIN_INVALID` with repairs. The Claude record route gives `CLAUDE_RESULT_BINDING_INVALID`. |
| Head allowed for test and review | `result_head_admitted`, `head_adds_only_main` | A head that is H plus a resolved merge is not admitted. A verified repair chain is the other way in, and it meets the row above. |
| Exact-head test | `_remote_test_status`, `_matching_remote_test_receipt` | A receipt counts only for its own commit and Task. H's PASS does not count for a new head. |
| Choice of pinned tests | `_pinned_test_modules_for_repo` | Already compares the head with the main it merged, so other people's work adds no tests. |
| Review evidence | `_head_review_claim`; `collect_github_evidence` with `_review_binding_line` | Bound to the exact head. H's PASS does not count for a new head. |
| Merge | `_merge_main_gate`, `_merge_once` | Reads the new state from GitHub. The merge is a squash with `--match-head-commit`, so M does not enter main's history as a commit. |

The completion helpers are in [task_completion.py](../../tools/llmtool/llmtool/task_completion.py), [task_completion_part3.py](../../tools/llmtool/llmtool/task_completion_part3.py) and [task_completion_part4.py](../../tools/llmtool/llmtool/task_completion_part4.py); the admission is in [task_submission_cli.py](../../tools/llmtool/llmtool/task_submission_cli.py).

Existing tests pin the two sides of this table:

- Accepted by the scope check: `test_in_scope_modify_delete_conflict_passes_scope_collection` in [test_task_completion.py](../../tools/llmtool/tests/test_task_completion.py).
- Refused: `test_main_conflict_resolved_by_hand_is_refused` and `test_head_adds_only_main_refuses_a_conflict_resolved_merge` in the same file, and `test_merge_with_resolution_path_is_refused` in [test_publish_adopt_main_merge_3284.py](../../tools/llmtool/tests/test_publish_adopt_main_merge_3284.py).

### 3.1 The same table when a continuation Task writes the resolution

A continuation on the same worktree has its own source commit. If that source is M, completion compares only M with R:

- The recorded result matches, because the Developer's diff is exactly M to R. `_stacked_chain` finds no link, since M is not the recorded result of the earlier Task, so the ordinary check of one Task applies.
- **[Reasoning]** So the two-commit form can pass completion without a change to `_developer_tip`. But completion then never looks at M. If M held something else than Git's own merge, only the scope check at publish, the tests and the Reviewer could notice. Way A must therefore prove M (section 4.2).

## 4. Way A: llmtool prepares the merge in the same worktree

### 4.1 How it would work

1. The PM gives one explicit command after the stop, as for the digest file today. llmtool checks the owner of the pull request and that no repair is in flight.
2. llmtool computes the merge of H and P in a private repository. It refuses, and way C stays, when a conflicting file is outside the write paths, is not an ordinary text conflict (delete, rename, binary, file mode), or is a bootstrap file.
3. llmtool writes M with the parents H and P. Its tree is exactly the tree that `git merge-tree` gives, so a conflicting file holds both versions between conflict markers. It moves the worktree to M and records M as head. It does **not** push M.
4. The PM dispatches a continuation Task with source M. The Developer sees both versions in the file and edits it. It uses no Git.
5. Publish commits R over M and pushes both as a fast-forward. The pull request stays the same. Tests, CI and review are made for R.

**[Reasoning]** Why markers, and not main's version as the digest merge uses: with main's version, a file that the Developer forgets looks finished but has lost the Task's change. With H's version it would undo main's change. A file with markers is visibly not finished, and "still the same as in M" can be checked exactly.

The write paths stay those of the Task. They must not be narrowed to the conflicting files either: publish also counts the files of M that both sides changed without a conflict, and would refuse them. The spec names the conflicting files as the work, and a change in any other file is shown to the Reviewer.

### 4.2 What must be new

- **Proof of M.** llmtool computes the merge again from the two parents and compares the whole tree, as `guidance_conflict.is_merge` does. The first parent must be the recorded head of the earlier Task, and the second must be in authenticated main. Any doubt refuses.
- **M is never a result.** `_developer_tip` and `head_adds_only_main` stay as they are, so M is not admitted for test or review. Publish must refuse a clean worktree whose head is M. No such check exists today, because no such commit exists.
- **No open file.** Every conflicting file must differ from its version in M and hold no conflict marker.
- **Main as a base.** Publish must know P as published main even when main moved on after the merge (row "known main" in section 3).
- **The guard for a retry.** `_advance_step` refuses `PUBLISH_D6_MISMATCH` when `--pr` is given, the recorded pull request is still in conflict and the worktree is no longer at its head. The new step must define which command follows the resolution.

### 4.3 The five questions

- **Reused:** `_private_git_repository` (with `persist_objects`), the private index and `commit-tree` steps of `guidance_conflict.build`, the idea of `is_merge`, the order push, fast-forward, record of `_resolve_guidance`, `scan_pr_tasks` and `in_flight_claims` of `task_update_branch`, and `_auto_merge` of [merge_train.py](../../tools/llmtool/llmtool/merge_train.py), which already returns the merged tree and all conflicting files.
- **What a Developer could do wrong or hide:** see section 7.
- **Counts:** no repair claim is needed. A continuation recorded with `--continues` and without a repair packet has its own original slot in `_check_repair_limits`, so it does not use up a repair. The runs before it still count, because the worktree and the chain are the same.
- **Old evidence:** receipts and verdicts for H stay in the record as history and match no new head.
- **A user's own project:** no, not without separate work (section 8).

### 4.4 Size

| Piece (one pull request) | Files | Tests that pin it |
| --- | --- | --- |
| A1 Report of the conflict, read only | new `pr_conflict.py`, `task_advance.py` | new `test_pr_conflict_3369.py`; `test_conflict_stop_names_reapply.py` |
| A2 Build M and prove M, without a caller | `pr_conflict.py` | same new module: exact tree, changed tree, wrong parent, refused kinds of conflict |
| A3 Proof at publish and completion, and main as a base | `task_advance.py`, `task_submission_cli.py`, `pr_conflict.py` | M alone is refused; an open file is refused; R passes; R passes after main moved on; H's receipt and verdict do not count |
| A4 The explicit step that moves the worktree to M | `task_advance.py`, `pr_conflict.py` | nothing is pushed; repair in flight refuses; an interrupted step is found again; plan mode writes nothing |
| A5 Review prompt names M and the resolved files; guide and quick reference | `review_dispatch.py`, the guide, `PM_QUICK_REFERENCE.md` | prompt test for a head with M and one without |

A3 comes before A4, so that no worktree can stand on M before publish refuses it. The exact line counts are UNKNOWN.

## 5. Way B: a new worktree in which llmtool places the files without a conflict

### 5.1 How it would work

llmtool makes a new worktree from P, writes the files without a conflict, and commits them as a seed commit **T**. A new Task with source T asks the Developer for the conflicting files only. A new pull request replaces the old one.

T must be a commit, because the start of a Developer refuses an unclean tree.

### 5.2 The trap in "a file without a conflict"

**[Reasoning]** Such a file can be one of two kinds:

1. Main did not change it since the common base. The version from the old head is right.
2. Main changed it too, in other lines. The version from the old head would silently undo main's change. The right content is the one from the merged tree.

So llmtool must take these files from the tree of `git merge-tree`, never from the old head. The tests of this way must hold a file of the second kind.

### 5.3 The five questions

- **Reused:** the same merge computation as way A, `create_worktree` and `record_result`, and the normal path of a new Task. `_publish_commit_paths` judges T like any commit with one parent, so its files must be in the new write paths.
- **What could be wrong or hidden:** the Developer's own diff is small and clear. But completion looks only at T to the result. The files of T are in none of its facts: not in the changed paths of the Developer and not in the artifact. T needs the same kind of proof as M, and the old head it came from must be recorded. The Reviewer still sees T in the pull request.
- **Who wrote it:** T holds work of the first Developer. `_head_writer_families` finds that writer only through `continues`, so the new Task must continue the old one. Without the link a Reviewer of the first writer's family could be accepted.
- **Counts:** the count of the worktree starts empty, but `_check_chain_repair_count` still counts the chain through `continues`.
- **Old evidence:** a new pull request, Task and head, so nothing old can match.
- **A user's own project:** nearer than A, because it needs no merge commit, but not ready (section 8).

An advantage over A: the base of the new worktree is current main, so the bootstrap check of section 3 cannot fail because main moved.

### 5.4 Size

| Piece (one pull request) | Files | Tests that pin it |
| --- | --- | --- |
| B1 Report of the conflict | same as A1 | same as A1 |
| B2 Build and prove T | `pr_conflict.py` | both kinds of file from section 5.2; new, deleted and executable files |
| B3 New worktree that starts with T, and its record | `d6_worktree_lifecycle.py`, `task_store.py`, perhaps `d6_worktree_env.py` | interrupted creation; T not equal to the proof is refused |
| B4 Completion, publish and writer family know T | `task_submission_cli.py`, `task_advance.py`, `reviewer_families.py` | files of T are in the evidence; first writer's family is refused as Reviewer |
| B5 Command, review prompt and guide | `task_advance.py`, `review_dispatch.py`, documents | the old pull request is named; nothing old counts |

## 6. Way C: as now

- **Reused:** everything; nothing is built.
- **What could be wrong or hidden:** the whole diff is new, and all normal checks see all of it. But a file that had passed review can come back different, and a correction from the first review can be lost. No check compares the new work with the old head. Only the Advisor's package and the Reviewer can notice.
- **Counts:** the new worktree starts empty; the chain still counts when the new Task continues the old one, as the stop text says.
- **Old evidence:** none counts.
- **A user's own project:** yes, as an ordinary new Task. That it works for a project after a conflict was not tried: UNKNOWN.
- **Size:** none. A1 would improve it, because the package could say which files conflict and which do not.

## 7. The ways compared

### 7.1 Mistakes and hidden changes in a resolution

| What a Developer could do | Way A finds it by | Way B finds it by | Way C finds it by |
| --- | --- | --- | --- |
| Leave a file open | New check against M and for markers | Tests and review: a file not written holds main's version | Tests and review |
| Drop main's change | The pull request shows it as removed lines against main; Reviewer; main's tests if they are selected | The same | The same |
| Drop the Task's own change | The Task's tests; Reviewer against the acceptance | The same | The same |
| Add something unrelated in a conflicting file | The diff M to R is only the resolution, so it is easy to see | The diff T to the result | Hidden in a large new diff |
| Change a file without a conflict | It is in M to R; the review prompt names it | It is in T to the result | No comparison with the old head |
| Write outside the write paths | `PUBLISH_OUT_OF_SCOPE`, `RESULT_SCOPE_MISMATCH` | The same | The same |

**No way proves that a resolution has the right meaning.** Two changes can merge without a conflict and still not work together. Only the tests on the new head and the Reviewer cover this. Which of main's tests run for a pull request beyond the selected modules was not read: UNKNOWN.

### 7.2 Overview

| | A | B | C |
| --- | --- | --- | --- |
| Developer work | Conflicting files | Conflicting files | All files |
| Main risk | A merge commit in the checks of trust: M must be proved and never count as a result | Old work enters without being in the completion evidence; a wrong copy undoes main's change | Finished files are written differently |
| Pull request and review history | Same pull request | New pull request | New pull request |
| Worktree | Same; can fail on changed bootstrap files | New | New |
| New exact-head tests, CI and review | Yes | Yes | Yes |
| Size | 5 pieces | 5 pieces, with the lifecycle and perhaps the Task record | None |

### 7.3 The borders

| Border | A | B | C |
| --- | --- | --- | --- |
| No force push | R descends from H: fast-forward | New branch | New branch |
| No Git write by a Developer | llmtool makes M and R | llmtool makes T and the result commit | llmtool makes the commit |
| Main's changes do not widen the write paths | Main's files are left out as inherited; a conflict outside the write paths refuses | Main is the base | Main is the base |
| Exact-head tests and CI are new | R is a new commit | New commit | New commit |
| Old evidence never counts | Evidence is bound to the commit; M is never admitted | The same, and a new Task | The same |

## 8. A user's own project

The conflict stop itself is not reached there. `_advance_step` gives a published project pull request to `_advance_project_merge` before it looks at a conflict. In the parts read, nothing asks whether the pull request conflicts. A merge that GitHub refuses is `PROJECT_MERGE_REFUSED` in [project_publish.py](../../tools/llmtool/llmtool/project_publish.py). What a user sees before that, for example from missing CI runs, is UNKNOWN.

Ways A and B both need more there:

- `read_authenticated_main_sha` reads llmtool's own repository, not the project's target branch.
- `LOCAL_SUBCOMMANDS` in [project_git_runner.py](../../tools/llmtool/llmtool/project_git_runner.py) has no `merge-tree` or `commit-tree`. The [note on project publish](project-publish-git-2793.md) leaves the digest resolver out of project mode.
- A project never adopts a merge from the remote branch, and its one repair must be exactly one commit over the failed head (`_project_repair_diff_matches`). This refuses A's two commits as a repair.
- `_project_repair_member` refuses a Task that has `continues`. This stands against the continuation in A and against the writer link in B.

So the first version should be for llmtool's own repository and refuse a project. The computation in A1 and A2 should take the root and the two commits as arguments and read no slug, so that a project version can use it later.

## 9. Recommendation

**Way A in the two-commit form, with way C as the fallback for every case that A refuses.**

- It keeps the files that had no conflict exactly as Git merges them, and it keeps the pull request.
- The Developer's diff is only the resolution, which is the easiest thing to review.
- Everything that llmtool adds can be computed again from two commits, and llmtool already does this for the digest file.
- The evidence rules stay as they are. The two functions that decide which head is admitted do not change.

Way B is a good second choice if the Advisor does not want an unfinished merge in a branch. Its cost lies in the lifecycle and in evidence for work that no run of the new Task made.

### First piece: A1, the report

A function in a new module `pr_conflict.py` takes a root, a head and a main commit, and returns three lists: conflicting files, files that both sides changed and that merge without a conflict, and files that only the branch changed. The stop with `MERGE_PR_CONFLICT` shows them, with a limit on their number, next to the present text.

- It writes no commit, moves no worktree and changes no decision. If it cannot read something, the stop is as today.
- Tests: one repository with one file of each kind; a conflict of the kind delete against change; a read failure keeps the present text; the digest-only case is unchanged.
- It helps way C at once. It also shows how often the stop occurs and how many files are concerned, which is UNKNOWN now. The Advisor can decide on A2 to A5 with these numbers.

## 10. Questions for the Advisor

1. Is a commit with open conflict markers acceptable in the history of a pull request branch, given that main gets a squash? If not: main's version in M with an exact "file unchanged" check, or way B?
2. Should the resolution be a continuation without a repair packet, which uses no repair? Or should there be a limit on resolutions for one pull request, since main can conflict again?
3. May the Developer change a file without a conflict when the merged code needs it, with a note to the Reviewer? Or must that refuse?
4. Is it right that delete, rename, binary and file mode conflicts always go to way C?
5. Is it right to leave a user's own project out of the first version?
6. After A1, how many cases should be seen before A2 is started?

## 11. What was read, and what is UNKNOWN

Read from the read list, in the parts that this page names: the guide, `guidance_conflict.py`, `project_publish.py`, `review_repair.py`, `task_advance.py`, `task_completion.py`, `task_completion_part3.py`, `task_store.py`, `task_submission_cli.py`, `test_direct_publish_pin_2367.py`, and the notes [count-source-2367.md](count-source-2367.md), [project-publish-git-2793.md](project-publish-git-2793.md) and [stacked-pr-scope-2084.md](stacked-pr-scope-2084.md). The two large modules were not read whole. Of `guidance_refresh.py` only the list of functions was seen, and of `review_dispatch.py` only the codes and `_preflight`, which asks `result_head_admitted` before a review.

Read outside the read list, in part: `task_completion_part2.py`, `task_completion_part4.py`, `task_completion_part5.py`, `lineage_counts.py`, `reviewer_families.py`, `merge_train.py`, `task_update_branch.py`, `project_git_runner.py`, `remote_developer_run.py`, `remote_run_dir.py`, `developer_routes/base.py`, `d6_worktree_lifecycle.py`, `d6_worktree_env.py`, `docs_check.py`, `PM_QUICK_REFERENCE.md`, and the tests `test_task_completion.py`, `test_publish_adopt_main_merge_3284.py`, `test_guidance_conflict_4147.py` and `test_conflict_stop_names_reapply.py`.

UNKNOWN:

- Pull request 4997 itself, its files and its cost. Pull requests were not read; there is no network.
- Whether the environment check that `record_result` starts does anything with Python files that hold conflict markers.
- Whether every Developer route passes a file with conflict markers to the model unchanged.
- Whether a Developer run on another host gets enough of main's history to see why main changed a file.
- How the review prompt describes a head with a merge today.
- Whether `git merge-tree` gives the same tree after an update of Git. If it does not, the proof of M refuses and way C remains.
