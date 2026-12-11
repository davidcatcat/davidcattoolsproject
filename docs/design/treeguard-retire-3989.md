# Design note: removing a worktree through TreeGuard (#3989)

Status: design only. Nothing here is built. Base: `ebfd8ca8`.

## Summary

| Fact | Decision |
|---|---|
| 1. Ignored setup content | Change TreeGuard: the caller may name ignored paths that can be rebuilt. TreeGuard counts them and lets the one `git worktree remove` take them. Nothing is deleted before that. |
| 2. Squash merge, no containing ref | Leave TreeGuard's rule alone. llmtool supplies a Python policy that says "published" for one exact HEAD, after llmtool's own gate has proved it. |
| 3. The caller stops waiting | llmtool writes `RETIRING` in its record before the removal. The TreeGuard process holds llmtool's lifecycle lock until it ends. A separate settle step then reads what happened. |
| 4. HEAD has moved (found while writing this note) | Change TreeGuard: the caller may name the HEAD it approved, which must descend from the recorded one. Without this every worktree with a commit is refused. |

Package A builds all four. Package B closes a gap in llmtool's own end-of-Task
gate, which keeps most squash-merged worktrees whoever created them.

## Names used

| Short name | File |
|---|---|
| lifecycle | `tools/llmtool/scripts/d6_worktree_lifecycle.py` |
| task-end | `tools/llmtool/llmtool/task_end_worktrees.py` |
| engine | `tools/treeguard/treeguard/engine.py` |
| cli | `tools/treeguard/treeguard/cli.py` |

"D6 record" is llmtool's record; "TreeGuard record" is TreeGuard's own. The two
are separate files and neither tool writes the other's.

## What must never happen

1. **A worktree removed while the D6 record says it is there.** The record says
   `RETIRING` before the first step that can remove anything.
2. **Setup content removed from a worktree that stays in use without saying so.**
   No setup content is deleted on its own. If a removal was cut short, or may
   have been, the record never comes back as `ACTIVE`: it comes back as `REPAIR`
   with a line saying why.
3. **Work lost that llmtool's own gate would have kept.** The whole llmtool gate
   runs first, unchanged. TreeGuard can only add refusals.

## Present behaviour the decisions rest on

- Today a worktree TreeGuard created is always kept, with
  `D6_TREEGUARD_RETIRE_UNAVAILABLE` (lifecycle, `_retire_plan`).
- llmtool's own removal leaves the registered setup paths in place and lets a
  plain `git worktree remove`, without force, delete them (lifecycle,
  `_execute_retire`). TreeGuard removes with the same plain command (engine,
  `TreeGuard.retire_execute`).
- Both keep the branch (lifecycle, `_execute_retire`; engine,
  `TreeGuard.retire_execute`). The commits stay under the local branch even
  after the worktree is gone.
- TreeGuard asks its policy about the HEAD it sees, not the recorded one (engine,
  `TreeGuard._plan`), and writes no backup when the policy proves that HEAD
  published (engine, `TreeGuard._retire_backup_scope` and
  `TreeGuard.retire_execute`).

## Fact 1: ignored setup content

**Now.** A normal creation runs the bootstrap (lifecycle, `create_worktree` and
`_bootstrap`). The setup paths it may leave are in the D6 record's
`retention_paths`, from `RETENTION_PATHS` (lifecycle, `create_worktree`).
TreeGuard adds `IGNORED_FILES_WOULD_BE_LOST` if there is any ignored file
(engine, `TreeGuard._plan`; `tools/treeguard/treeguard/ignored_guard.py`,
`evaluate`).

| Option | Judgement |
|---|---|
| a. llmtool deletes the content, then asks TreeGuard | Rejected. If TreeGuard refuses or the script is killed, the worktree stays without its setup. It also needs new recursive-delete code, which llmtool does not have in its removal today. |
| b. llmtool moves the content aside and moves it back on refusal | Rejected. A kill between the two moves leaves the same stripped worktree, plus a holding place to find and clean. |
| c. Build the setup outside the worktree | Rejected here. It changes the whole bootstrap and does not help worktrees that already exist. |
| d. TreeGuard accepts ignored paths the caller names | **Chosen.** Nothing is deleted before the removal itself, so every refusal leaves a whole worktree. |

**How it works.** Both retire commands gain a repeatable option,
`--regenerable PATH`. A path ending in `/` covers what is below it; any other
path is one exact file. In `TreeGuard._plan` the covered paths are taken out of
the ignored list, and `ignored_guard.evaluate` judges the rest as it does now.

- Without the option nothing changes.
- The named paths go into the plan's facts, so the approved digest covers them.
- An absolute path, or one with an empty, `.`, `..` or `.git` part, is refused.
- The `RETIRED` answer carries the number of ignored files removed, so they are
  not dropped silently.
- Tracked and unignored files are judged as now; the option cannot hide them.

llmtool names only what its own gate has already cleared (lifecycle,
`_retire_plan`): the checked `retention_paths`, the exact `__pycache__/*.pyc`
files, and the exact unknown paths a PM accepted by digest. For a TreeGuard
worktree it does not delete the `.pyc` files first, as `_execute_retire` does
for its own. An unignored one makes TreeGuard refuse as dirty; the worktree is
then kept.

This relaxes the rule quoted in `ignored_guard.py` from #2787 B1, "any operation
that would lose them refuses", for paths the caller names as rebuildable. The PM
should record that on #2787 when Package A is dispatched.

## Fact 2: squash-merged commits

**Now.** On the command line TreeGuard accepts only a ref that contains HEAD
(engine, `LocalPolicy.evaluate`); it can never answer "published". llmtool's own
gate does accept a squash merge: the PR head must be the worktree's HEAD, and the
squash commit must have one parent and be on `origin/main` (lifecycle,
`_publication` and `_check_merge_evidence`).

| Option | Judgement |
|---|---|
| a. `--integrated-into refs/remotes/origin/<branch>` | Rejected. It works only until the tracking ref is pruned, and it proves "integrated", not "published", so TreeGuard writes a full-history backup. |
| b. llmtool makes a local ref on HEAD and names it | Rejected. Any commit would pass. That is making evidence, not finding it. |
| c. Fetch the pull request's head ref, then use option a | Rejected. It puts network use inside a removal, leaves refs behind, and still writes the backup. |
| d. A TreeGuard option such as `--published-head` | Rejected. Any command-line caller could then claim publication. |
| e. A Python policy supplied by llmtool | **Chosen.** It is the way the TreeGuard README (`tools/treeguard/README.md`) names, and TreeGuard's rule stays as strict as it is. |

**How it works.** A new script, `tools/llmtool/scripts/d6_treeguard_retire.py`
("the runner"), runs as a child process. It reads one JSON request from standard
input and calls `cli.main` with the llmtool policy. `cli.main` gains an optional
`policy` argument; today `cli._run` always builds `LocalPolicy`. Arguments,
answer line, codes and exit statuses stay as they are.

### The evidence handed over

The request carries four values: the Git common directory, the worktree path,
the HEAD, and the name of llmtool's rule that proved it. The policy allows only
when all of these hold, and denies everything else:

- the action is `retire:published`;
- TreeGuard's repository, worktree and HEAD equal the three values;
- the rule is `origin_branch`, `origin_pr_head`, `origin_main`,
  `squash_evidence`, `train_squash_evidence`, `reviewed_pr_head` or
  `reviewed_pr_merged_descendant`.

`owner_approved_discard` is not handed over: those commits are not published. A
TreeGuard worktree that has only that proof is kept, with
`D6_TREEGUARD_RETIRE_EVIDENCE_UNSUPPORTED`.

### Where it comes from, and why the Task's Developer cannot forge it

| Value | Source |
|---|---|
| HEAD | Read from Git by lifecycle, `_retire_plan`. |
| PR head and squash commit | The PM's command line: `--squash-evidence` or `--train-evidence` (lifecycle, `_parse_squash_evidence`, `_parse_train_evidence`). |
| `origin/main` and other origin refs | Local tracking refs, which the PM fetches first (lifecycle, `_publication`). |
| The rule name | Computed by lifecycle, `_retire_plan`, under the lifecycle lock. |
| The code that decides | The lifecycle script that is running, and TreeGuard from the canonical checkout (lifecycle, `_treeguard_environment`). |

A Developer edits files in the worktree. No file in the worktree, no text the
Developer reports and no TreeGuard record is read as evidence, so nothing a
Developer may write can turn a "no" into a "yes". A new commit only changes HEAD,
and then the policy no longer matches.

Two limits, the same as for llmtool's own removal today:

- `_check_merge_evidence` does not prove that the squash commit came from that
  PR. That is the PM's statement.
- All of this runs as one user. A process that broke the Developer rules and ran
  Git in the shared repository could write a false tracking ref. The role rules
  forbid it; the operating system does not. The branch is kept in either case.

## Fact 3: the caller stops waiting

**Now.** Task-end, `_lifecycle_remove`, stops the script after
`GIT_TIMEOUT_SECONDS` (120) and reports `D6_LIFECYCLE_UNAVAILABLE`. The stop is
a kill of the script only, so a child it started may go on. The lifecycle lock is
held on a file descriptor of the script (lifecycle, `retire_worktrees`), so it is
released while the child still works. The D6 record changes only after the
removal (lifecycle, `_execute_retire`), so it would still say `ACTIVE`. Task-end
does not repair that: with the directory gone, its `_worktree_facts` cannot read
the Git facts, and `_handle` keeps the worktree as `FACT_UNKNOWN` without calling
the script. Only the separate reconcile verb (lifecycle, `reconcile_registry`)
would later mark the record `RETIRED_EXTERNALLY`.

| Option | Judgement |
|---|---|
| a. A longer wait, or none | Rejected as the answer. A longer wait only moves the moment; no wait can hang the end of a Task. |
| b. Run TreeGuard inside the script's process | Rejected. The kill then stops TreeGuard part-way and its Git child still goes on, with both locks released. |
| c. The script stops TreeGuard before the wait ends | Rejected. It stops a removal part-way on purpose. |
| d. Record first, keep the lock in the child, settle afterwards | **Chosen.** Stopping the script does not stop the removal, nothing else can act meanwhile, and the record never says the worktree is there. |

**How it works.**

1. **Record first.** After TreeGuard's plan allows and before execute, the script
   writes state `RETIRING`, with the previous state, HEAD, digest and rule name.
   No reader treats `RETIRING` as usable: `record_result`,
   `bind_native_session`, `release_expired_lease` and `_retire_plan` (all
   lifecycle) refuse a state they do not list. `reconcile_registry` (lifecycle)
   skips only listed states, so Package A adds `RETIRING` to them; settle alone
   ends that state.
2. **Keep the lock.** The runner inherits the lifecycle lock's descriptor. The
   lock belongs to the open file, so it stays held until the runner ends, even
   if the script is killed. For this, `retire_worktrees` must close the
   descriptor and no longer call `LOCK_UN`, which would free the lock for both.
   The runner starts in its own session, so an interrupt at the terminal does
   not reach it. The script sets no time limit on execute; TreeGuard's own
   limits still apply, see "Time limits" below.
3. **Settle afterwards.** A new verb, `--settle-retire-task-id NAME`, takes the
   lock, which means no runner is alive, and decides from the table below. It
   never starts a removal. The script calls the same code itself when execute
   fails while it is still there. An ordinary retire of a `RETIRING` record is
   refused with `D6_TREEGUARD_RETIRE_UNSETTLED`.
4. **The caller.** When a removal of a marked worktree did not succeed, `_handle`
   reads the D6 record again, and if it says `RETIRING` reports
   `REMOVAL_OUTCOME_UNKNOWN`. When `_handle` starts with a `RETIRING` record it
   calls the settle verb and skips the facts. This cannot bypass a gate, because
   the verb removes nothing.

| What settle finds | What it does |
|---|---|
| TreeGuard record `RETIRING` | Runs TreeGuard `repair` (engine, `TreeGuard.repair`, which never deletes), then uses the rows below. |
| TreeGuard `RETIRED`; path absent and not listed by Git | D6 record `REMOVED`. |
| TreeGuard `ACTIVE`; the script is alive and has itself read a trusted `RETIRE_REFUSED` from execute | D6 record back to its previous state. That code comes only from `TreeGuard._gate`, before anything is touched. |
| TreeGuard `ACTIVE`; no such answer. This is every such case for the separate verb. | A previous `ACTIVE` becomes `REPAIR`; any other previous state comes back. An evidence line says the removal may have been cut short and files may be missing. Reason `D6_TREEGUARD_RETIRE_INTERRUPTED`. |
| Anything else, such as a directory that is gone but still listed by Git | Stays `RETIRING`, reason `D6_TREEGUARD_RETIRE_UNSETTLED`, for the PM. |

`LEASE_RELEASED` comes back as itself, because `REPAIR` would let the old writer
record a result again (lifecycle, `record_result`).

**A refusal nobody read.** If the script is killed, the answer is lost, and
TreeGuard's `ACTIVE` can mean two things: execute refused and touched nothing, or
Git failed part-way and TreeGuard set `ACTIVE` again (engine,
`TreeGuard.retire_execute`). Settle cannot tell them apart and does not try: it
takes the worse one, so a whole worktree may be marked `REPAIR`. Nothing is lost
by that. `REPAIR` can still be used and retired (lifecycle, `record_result` and
`RETIRE_STATES`), and the line says "may". The other option was lasting evidence,
a mark in TreeGuard's record whenever a removal begins. It is rejected: it changes
TreeGuard's record for the rare case of a refusal right after an allowed plan
together with a killed script.

### Time limits

**Now.** TreeGuard runs `git worktree remove` through `run_git`
(`tools/treeguard/treeguard/git_run.py`), which takes no time limit from its
caller and always stops a Git call after its own `TIMEOUT_SECONDS`, 120. (That
file is outside this Task's `read_paths`; this is the reviewer's and the PM's
reading.) So a large removal can be cut short although the script waits. No new
state follows. If the stop is reported as `GitError`, TreeGuard locks what is
left and sets `ACTIVE`; if it is another error, TreeGuard's record stays
`RETIRING` and settle runs `repair`. The table covers both. But a part-removed
worktree counts as dirty and needs the PM, so a normal worktree must not reach
the limit.

**The change to `run_git`.** It gains an optional time limit in seconds. The
`git worktree remove` in `TreeGuard.retire_execute` (engine) is the only call
that passes one. Every other call, including the `git worktree unlock` just
before it, passes none and keeps the fixed 120 seconds. Arguments, results and
errors stay as they are for all calls.

**The value is not decided here.** Nobody has measured how long removing a
bootstrapped worktree takes.

| Question | Answer |
|---|---|
| Where does the value live? | In the user's TreeGuard setting file (lifecycle, `TREEGUARD_SETTING_PATH`), as a new optional key `retire_remove_seconds`, a whole number of at least 1. `operations` in `tools/llmtool/llmtool/treeguard_setting.py` refuses any extra key today, so that module learns this one; a malformed value is refused as `TREEGUARD_SETTING_INVALID`. llmtool passes it on as a new option of the second command, `--remove-seconds`. No code holds a number for it. |
| Who measures, and when? | The PM, on the first trial removals after Package A is installed: bootstrapped worktrees removed with the PM's command under "A normal retire", not by task-end, so task-end's wait does not stop the script. The script reports how long execute took. That includes TreeGuard's checks, so it is never less than Git's own time. |
| How is it set? | The PM records the times on #3989, asks for a value above the longest one, and the user's setting gets it. A later measurement changes the setting, not the code. |
| What holds until then? | No key, so no option, so `run_git`'s 120 seconds. The setting names `retire` only for the trials. If a trial reaches the limit, its worktree ends as the settle table says, with its branch kept. That gives no measurement, only that 120 is too short; the PM then has the key set to a larger trial value, recorded as one. |

The script's wait for the first command and for `repair` is no new value either:
it is the one creation has (lifecycle, `TREEGUARD_TIMEOUT_SECONDS`). It was not
measured for these commands; the trials show whether it fits. Being too short
removes nothing: neither command deletes, and a stopped `repair` leaves the D6
record `RETIRING`.

A normal retire writes no backup, because the commits are proved published.
Whether it ends inside the caller's 120 seconds was not measured; if it does not,
the state is the one above and the next settle ends it.

## Fact 4: HEAD has moved since creation

TreeGuard records the base commit as HEAD at creation (engine,
`TreeGuard.create`). Only its `record_result` moves it, and that needs a lease
token (engine, `TreeGuard.record_result`). llmtool takes no TreeGuard lease:
`tools/llmtool/llmtool/treeguard_command.py`, `build_arguments`, offers neither
command. A worktree with one Developer commit is therefore refused with
`HEAD_MISMATCH` (`tools/treeguard/treeguard/retire_plan.py`,
`evaluate_retire_plan`), whatever is done about facts 1 to 3.

| Option | Judgement |
|---|---|
| a. llmtool holds a TreeGuard lease for the Task's life | Rejected here. It is the fullest use of TreeGuard, but it adds a stored secret and a second lease to keep in step. |
| b. Take a short lease at retire, record the result, release it | Rejected. A kill in between leaves a lease that itself blocks the retire (`LEASE_CONFLICT`). |
| c. Drop the HEAD check when the policy says published | Rejected. The recorded HEAD would no longer mean anything. |
| d. The caller names the HEAD it approved | **Chosen.** |

**How it works.** Both retire commands gain `--expected-head SHA`.
`HEAD_MISMATCH` is lifted only when the worktree's HEAD equals that value and
descends from the recorded HEAD, by `TreeGuard.is_ancestor`. `TreeGuard.rebind`
already allows unrecorded commits in this way. Without the option nothing
changes. `retire_execute` saves the new HEAD together with `RETIRING`; otherwise
`TreeGuard.repair` would later refuse with the same mismatch.

## A normal retire, step by step

The case: TreeGuard created the worktree, the bootstrap ran, the Developer's
commits were squash-merged, and the source branch is gone. The user's setting
names `retire`. The PM runs the lifecycle script with `--retire-task-id`,
`--squash-evidence` and `--execute-approved-retire`.

| # | Step | Who decides | If it fails: D6 record | If it fails: disk |
|---|---|---|---|---|
| 1 | Take the lifecycle lock, read the record | llmtool | unchanged | whole |
| 2 | Choose the remover: TreeGuard when the record has `treeguard_created` and the setting names `retire`. A TreeGuard worktree without that setting is kept with today's code; llmtool never removes it itself. The setting is read only for a marked record. | llmtool | unchanged | whole |
| 3 | llmtool's gate: state, identity, branch, live process, Git locks, publication, tracked changes, unknown files | llmtool, `_retire_plan` | unchanged, or `RETAIN_BLOCKED` where it is written today | whole |
| 4 | TreeGuard plan: identity, lock, HEAD, lease, clean tree, ignored files, process holders; published, by llmtool's policy | TreeGuard; `treeguard_retire_step.py`, `decide`, reads the answer | unchanged | whole |
| 5 | Only with `--discard-uncommitted`: see below | llmtool | "Retire failed" line and the discarded paths, as today | the approved changes are gone, the rest is whole |
| 6 | Write `RETIRING` | llmtool | unchanged | whole |
| 7 | TreeGuard execute: the same checks again, twice | TreeGuard, `_gate` | previous state when the script read `RETIRE_REFUSED`; after any other failure or a killed script, by settle, `REPAIR` | whole |
| 8 | TreeGuard saves its own `RETIRING`, unlocks, runs `git worktree remove` | Git, under TreeGuard | by settle: `REPAIR`, `REMOVED`, or still `RETIRING` | whole and locked again, part removed, or gone |
| 9 | TreeGuard saves `RETIRED` and answers | TreeGuard | by settle: `REMOVED` | gone |
| 10 | Check the path is absent and unlisted, write `REMOVED` | llmtool | still `RETIRING` | gone |

TreeGuard's own record stays `ACTIVE` up to step 7, is `RETIRING` during step 8
and `RETIRED` from step 9. If Git fails in step 8 and the worktree is still
there, TreeGuard itself locks it and sets `ACTIVE` again (engine,
`TreeGuard.retire_execute`).

**Step 5.** A worktree with uncommitted changes fails step 4 as dirty. With the
discard option, step 4 may pass with `DIRTY_WORKTREE` as its only reason. llmtool
then discards as `_execute_retire` does now, and step 4 must pass fully. So
nothing is discarded while TreeGuard has another reason to refuse.

**If the script is killed:**

| When | D6 record | Disk |
|---|---|---|
| Before step 6 | unchanged | whole, apart from any step 5 discard |
| After step 6, before execute starts | `RETIRING`; settle gives `REPAIR` | whole |
| During steps 7 to 9 | `RETIRING`; the runner goes on. Settle then gives `REMOVED` if the worktree is gone, `REPAIR` if TreeGuard refused or Git was cut short, or leaves it for the PM | gone; whole if TreeGuard refused; part removed if Git failed or reached its time limit |
| The machine itself stops in step 8 | `RETIRING`; settle gives `REMOVED` or `REPAIR`, or leaves it for the PM | whole, part removed, or gone |

After a kill the runner's answer line has no reader. On success nothing is lost,
because TreeGuard has saved `RETIRED` by then (cli, `main`). On a refusal the
reasons are lost, which is why settle answers `REPAIR`.

A dry run does steps 2 to 4 and writes nothing. A setting other than valid is
refused as it is at creation (lifecycle, `_treeguard_operations`).

**Kept on purpose.** A detached reviewer worktree: TreeGuard sees a different
branch (engine, `TreeGuard._branch_of`). A worktree whose device number changed
after a restart and was not rebound in TreeGuard (engine, `TreeGuard.rebind`).

## Packages

### Package A: TreeGuard removes what TreeGuard created

| File | Change |
|---|---|
| `tools/treeguard/treeguard/engine.py` | `regenerable` and `expected_head` in plan and execute; save HEAD with `RETIRING`; pass the caller's time limit, if any, to `git worktree remove` |
| `tools/treeguard/treeguard/git_run.py` | `run_git` takes an optional time limit; a call without one keeps the 120 seconds |
| `tools/treeguard/treeguard/cli.py` | `--regenerable`, `--expected-head`; `--remove-seconds` for `retire-execute`; `policy` argument of `main`; the removed-files count |
| `tools/treeguard/README.md` | The three options; the "does not do" line on ignored files |
| `tools/llmtool/scripts/d6_treeguard_retire.py` (new) | The runner and its policy |
| `tools/llmtool/scripts/d6_worktree_lifecycle.py` | The TreeGuard branch of retire, `RETIRING`, lock handover, settle verb; pass the setting's time limit on; report how long execute took |
| `tools/llmtool/llmtool/treeguard_command.py` | The two new facts for the retire commands, and the time limit for the second |
| `tools/llmtool/llmtool/treeguard_setting.py` | The optional key `retire_remove_seconds` |
| `tools/llmtool/llmtool/task_end_worktrees.py` | `_handle` only: the reason for, and settling of, a `RETIRING` record |
| the existing test files of these modules | The PM adds their paths at dispatch |

`--backup-to` is still required by `build_arguments`. llmtool names a new path
under its backup root (lifecycle, `BACKUP_ROOT`); nothing is written there.

Suggested acceptance, one test each, beside the first attempt's seven items
below:

1. A bootstrapped, squash-merged worktree with a Developer commit and no
   containing ref is removed; its D6 record says `REMOVED` and no backup exists.
2. An ignored file that was not named still refuses, and everything stays.
3. Evidence for another HEAD, worktree or repository is denied.
4. A HEAD that does not descend from the recorded one still refuses.
5. At the moment Git removes the tree, the D6 record already says `RETIRING`.
6. With the script killed and the runner alive, the lock is still held; after the
   runner ends, settle writes `REMOVED`. Pinned by order of events, not by time.
7. Each row of the settle table gives the state named there. In particular, a
   refused execute gives the previous state when the script read the answer, and
   `REPAIR` when it was killed before that.
8. A TreeGuard worktree is never removed by llmtool's own `git worktree remove`.
9. A time limit in the setting reaches `git worktree remove` and no other Git
   call; without the key every call has `run_git`'s own. Pinned by the value
   passed, not by time.

### Package B: end-of-Task merge evidence (llmtool's own gate)

Task-end never reaches the script for a fully pruned squash merge. Its
`_unique_commits` finds no other ref holding HEAD, so `_handle` keeps the
worktree as `UNIQUE_COMMITS`; and `_lifecycle_remove` passes no
`--squash-evidence`. This holds for llmtool's own worktrees too. Until Package B,
task-end removes a squash-merged worktree only while a local tracking ref still
holds its commits; otherwise the PM's command above is the way.

Package B would let task-end take the PR head and squash commit from llmtool's
own merge record, count commits as not unique only when that PR head is the
worktree's HEAD, and pass the evidence to the script, which still decides. Files:
`tools/llmtool/llmtool/task_end_worktrees.py`, its tests, and possibly the module
that records the merge. It is separate because it changes when llmtool's own gate
keeps work, and should be reviewed as that.

## The first attempt's acceptance items

PR 4043 is bound to seven items, given by the PM and quoted here in order.
Package A takes them over with the changes named.

| # | Item, as written | Verdict |
|---|---|---|
| 1 | "A marked worktree whose Task has ended and whose work is published is removed by TreeGuard, its branch is kept as TreeGuard keeps it, and the lifecycle record ends in the same state as after a removal of an unmarked worktree; a test pins it with TreeGuard's real command line against a temporary repository, the way the create test does." | **Changes in the test only.** |
| 2 | "When TreeGuard refuses the plan, nothing is removed, the record is unchanged and the outcome names TreeGuard's reasons; a test pins it." | **Stands**, with one exception to name. |
| 3 | "An answer that is not trusted, a time-out or a missing TreeGuard removes nothing and is reported under its own code; nothing falls back to the removal of unmarked worktrees; a test pins each." | **Changes** for the second command. |
| 4 | "The digest handed to the second command is the one the first command gave, and the second command does not run after a refused or untrusted plan; a test pins it." | **Stands.** |
| 5 | "The protections of the unmarked removal still hold for a marked worktree: unpublished commits, uncommitted or unknown content, a process in the worktree, a record that does not match the disk; a test pins each that the script decides itself, and the note in the PR says which ones TreeGuard decides." | **Stands.** |
| 6 | "A dry run of a marked worktree changes nothing on disk and reports what would be done; a test pins it." | **Stands.** |
| 7 | "An unmarked worktree is planned and removed as on main, and with the setting off no TreeGuard command is run; the existing tests pass unchanged." | **Stands.** |

**Item 1.** The end state stands: `REMOVED`, branch kept. The test must start
TreeGuard through the runner, because the plain command line can never answer
"published" (fact 2). It is still TreeGuard's real parser and engine, through
`cli.main`. The temporary repository must also have what the first attempt met:
named ignored content, a commit since creation, and no ref that contains it.

**Item 2.** With `--discard-uncommitted` (step 5), the approved changes may
already be discarded when a second plan refuses, and the record then says so.
Today's removal of an unmarked worktree does the same (lifecycle,
`_execute_retire`). No worktree is removed in either case.

**Item 3.** For the first command it stands, with the codes
`D6_TREEGUARD_RETIRE_UNTRUSTED`, `D6_TREEGUARD_RETIRE_TIMEOUT` and, when the
canonical checkout has no TreeGuard package, `D6_TREEGUARD_RETIRE_MISSING`.
Today's `D6_TREEGUARD_RETIRE_UNAVAILABLE` keeps its meaning: marked, but not
handed over. For the second command "removes nothing" cannot be promised, because
the removal may have begun. New wording: "An untrusted answer or a missing
TreeGuard at the second command, or a script stopped during it, leaves the record
`RETIRING` or settled by the table of fact 3, never `ACTIVE`." The script has no
time-out of its own there. "Nothing falls back" stands for both.

**Item 4.** With step 5 the plan runs twice; the digest is the last plan's.

**Item 5.** Who decides each protection, for the note in the PR:

| Protection | The script (lifecycle), tested here | TreeGuard (engine) |
|---|---|---|
| Unpublished commits | Decides: `_publication`, or the reviewer rules in `_retire_plan` | Checks only that HEAD is still the approved one, through the policy |
| Uncommitted content | Decides: `_retire_plan` | Decides again: `_cleanliness` |
| Unknown ignored content | Decides: `_retire_plan` | Decides again for what was not named: `_plan` |
| A process in the worktree | Decides: `_live_pids` | Decides again: `holders` |
| The record does not match the disk | Decides for the D6 record: `_identity_reasons` | Decides for its own record: `_mismatches` |
| TreeGuard's lease, lock and recorded HEAD; repository settings that run programs | not checked | Decides alone: `_plan`, `_require_supported` |

**Item 6.** It includes the plan run, which only reads (engine,
`TreeGuard.retire_plan`), and takes no lifecycle lock, as now.

**Item 7.** Three points of this design touch shared code and must keep it true:
the setting is read only for a marked record; the lock is released by closing it,
which for an unmarked worktree is the same moment; and task-end's new reason is
given only for a record in state `RETIRING`, so a timeout on an unmarked worktree
keeps its code.

## Not verified

- Nothing was run. This note comes from reading the Task's `read_paths` only.
- The first attempt's code and test results. Its seven items are quoted from the
  PM's text, not from the PR.
- Whether an existing test pins something item 7 depends on; no test file was in
  `read_paths`.
- How long a normal removal takes, or TreeGuard's plan and `repair`. The first
  trial removals measure it ("Time limits").
- Who calls task-end. Its module text says nothing does yet; the goal says a
  caller exists. Whether that caller asks again after a timeout is unknown.
- What llmtool's merge record holds, which Package B needs.
- TreeGuard modules outside `read_paths`: `verify.py`, `lease.py`, `holders.py`,
  `backup_scope.py`, `git_run.py`, `cli_output.py`. Their behaviour is taken from
  how the engine uses them. The fixed 120 seconds of `run_git` in `git_run.py` is
  the reviewer's and the PM's reading; which error it raises at the limit must be
  read in Package A.
- Whether every path in `RETENTION_PATHS`, and every `.pyc` file, is ignored by
  Git. One that is not would make TreeGuard refuse as dirty.
- That the bootstrap, and the code that reads ENV-2 state, refuse `RETIRING`. A
  comment in lifecycle, `resume_worktree`, says only `ACTIVE` and `REPAIR` pass.
- How a new script reaches an installed llmtool, and whether a file list names
  the scripts.
- How Git leaves a worktree when its removal stops part-way, and the inherited
  lock on macOS and Linux. Both are general knowledge, not tested here.
- What each Developer route stops at system level.
