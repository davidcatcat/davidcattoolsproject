# Design note: commits made by a Developer (#4139)

Status: earlier proposal (see [§8](#8-state-on-main) for the state on main). It changes no code, no rule file and no setting, and it decides nothing for the Owner. [worker-dispatch.json](../../tools/llmtool/worker-dispatch.json) stays the sole source of dispatch authority.

Source commit: `46abf7455180b3c80b53ddf483cb44a08bdd2011`.

## Short answer

- **Today a Developer's commit is never taken over from a run.** On the user's machine a moved head stops the run's result. On a remote host there is no repository in the run directory, and one made there is refused when the files come back.
- **Recommended: way 3 in a narrow form.** On a remote host, the Developer gets a throwaway practice repository inside its own run directory. It may commit there as it likes. llmtool takes only the finished files, exactly as today, and makes its own single commit.
- **Why:** the user's main branch never shows a Developer's separate commits, because llmtool merges each pull request as one squashed commit. Taking those commits over (way 2) would cost the most and open the most dangers, for a history that disappears at the merge.
- **The gain is modest.** It helps the Developer work (compare, step back, save a state). It does not give the user a better published result by itself. If even the small cost in §5 is unwanted, way 1 is a sound choice. Way 2 is not worth its cost.
- Push, pull request and merge stay with llmtool in every way.

## Words and evidence

- **Worktree**: the registered folder and branch of one Task on the user's machine (called D6 in the code). Its Git data lies partly in a **shared Git directory** that all worktrees and the main checkout use.
- **Head**: the commit a branch currently points to. A new commit moves it.
- **Write list**: the Task's `write_paths`, the only files a Developer may change.
- **Run directory**: the fresh folder on a remote host in which one run works.
- **Practice repository**: the new thing proposed in §4. It exists only in a run directory and is deleted with it.

Statements about present behaviour were read in the code at the source commit. Statements about gain, cost and danger are the writer's reasoning. What the code did not answer is marked UNKNOWN and collected in §6. No behaviour was tried out by a test.

The Owner decisions of 2026-12-12 and 2026-12-20 are given here as the Task states them. The original records were not read.

## 1. What happens now

### 1.1 Before a run, in both places

`bind_executor_task` in [task_completion.py](../../tools/llmtool/llmtool/task_completion.py) compares the worktree's head with the registered one. A different head refuses with `D6_SOURCE_BINDING_MISMATCH`, and uncommitted changes refuse with `D6_TREE_NOT_CLEAN`. So a worktree with an unregistered commit cannot start another run.

### 1.2 A run on the user's machine

**Can a commit happen at all?**

- For a run under the macOS write boundary, writes to the worktree's Git data and to the shared Git directory are denied. See `SandboxExecBoundary._policy` and `_profile` in [write_boundary.py](../../tools/llmtool/llmtool/developer_routes/write_boundary.py). A `git commit` inside such a run should therefore fail, and the head stays.
- A Codex run uses Codex's own sandbox (`_argv` in [codex_direct_developer.py](../../tools/llmtool/llmtool/codex_direct_developer.py)). Whether that sandbox lets a commit through is UNKNOWN.

**If the head moved anyway**, these checks stand in its way, in this order. The first one reached ends the result:

| Step | File and function | Result with a moved head |
|---|---|---|
| Right after the run, for routes that go through `run_route` (Claude, AGY, home LLM) | [base.py](../../tools/llmtool/llmtool/developer_routes/base.py) `run_route`, with `capture_snapshot` and `_git_state_difference` | Refused as `<ROUTE>_GIT_STATE_CHANGED_HEAD`. A changed branch, index, stash or setting is refused the same way under its own label. |
| Second check in the delegate | [task_submission_cli.py](../../tools/llmtool/llmtool/task_submission_cli.py) `_claude_d6_post_apply_check`, and the same comparison in `run_task_agy_delegate`, `run_task_gw_agent_delegate`, `run_task_opencode_delegate` and `run_task_codex_delegate` | Refused. Claude, AGY and home LLM use `<ROUTE>_D6_BINDING_CHANGED`. OpenCode and Codex raise an "identity changed" error. |
| Collecting the result | [task_completion.py](../../tools/llmtool/llmtool/task_completion.py) `collect_executor_worktree_result`, `_worktree_snapshot` | `WORKTREE_SOURCE_HEAD_MISMATCH`. |
| Choosing the next step | [task_advance.py](../../tools/llmtool/llmtool/task_advance.py) `decide` | The Claude refusal is stored as `BLOCKED` (`_claude_route_refusal_record`). Every state other than `DEVELOPER_RESPONDED` gives `DEVELOPER_ATTENTION`, so nothing is published. |

The commit is not deleted. It stays on the Task's branch, and the next run is refused as in §1.1 until someone settles the worktree.

**One case is already accepted.** If the Developer's result was accepted first and a commit appears on the branch afterwards, `decide` sees that the registered head differs and chooses `PUBLISH`. `_publish_task` in [task_advance.py](../../tools/llmtool/llmtool/task_advance.py) then does this:

1. `_publish_added_commits` lists every commit not yet published. It refuses old graft files and ignores replacement refs, both of which could falsify the history.
2. `_publish_commit_paths` judges each commit alone. A file outside the write list that was added in one commit and removed in the next is still found, and publishing stops with `PUBLISH_OUT_OF_SCOPE`.
3. `_publish_screen_commits` screens the added lines of each commit. A hit stops with `DEVELOPER_OUTPUT_SENSITIVE`.
4. Uncommitted changes are committed by llmtool. `record_result` in [d6_worktree_lifecycle.py](../../tools/llmtool/scripts/d6_worktree_lifecycle.py) then registers the new head. It requires a clean worktree and a head that descends from the old one.
5. llmtool pushes the branch, with **all** its commits.

So part of way 2 already exists in the publish step. Missing in the parts read are:

- a check of a commit's author or signature; none was found in a search of the llmtool package and scripts;
- a screen of commit messages and author fields: `_publish_screen_commits` reads the changed lines only.

### 1.3 A run on a remote host

- **There is no repository.** `prepare` in [remote_run_dir.py](../../tools/llmtool/llmtool/remote_run_dir.py) writes the files of one commit, without Git data. `git status`, `git diff` and `git commit` have nothing to work on.
- **A Git-free directory is part of the safety proof.** The probe `SANDBOX_PROBE_STEP` in [remote_sandbox_evidence.py](../../tools/llmtool/llmtool/remote_sandbox_evidence.py) reports its `git` point as proved only when it finds no `.git`. `Selection.required_points` in [developer_place_selection.py](../../tools/llmtool/llmtool/developer_place_selection.py) always demands that point where a host must prove its boundary before commands are given. A repository placed there today would stop the run with `REMOTE_BOUNDARY_UNPROVED`.
- **If the Developer creates a repository itself**, `collect` (same file as `prepare`) returns its files as added files, and ignore rules cannot hide them. `check_returned_set` in [remote_run_result.py](../../tools/llmtool/llmtool/remote_run_result.py) refuses the whole result with `REMOTE_RESULT_PATH_GIT_METADATA`, unless a size or count limit refuses it first. Good file changes are then lost too.
- **The worktree's head does not move.** `run_remote_developer` in [remote_developer_run.py](../../tools/llmtool/llmtool/remote_developer_run.py) writes only screened files into the worktree (`_apply_entries_to_d6`). It carries no commit. The checks of §1.2 then run on the user's machine and see an unchanged head.

### 1.4 The first part has little effect yet

The Developer card allows reading with Git (`status`, `diff`, `log`, `show`). Two things stand in the way:

- The Claude prompt says "Do not use Git" (`_CLAUDE_COMMAND_TOOL_LIMITS` in [task_submission_cli.py](../../tools/llmtool/llmtool/task_submission_cli.py)), and so does the OpenCode prompt (`_opencode_developer_prompt`). By the card's own rule the prompt wins.
- On a host there is no repository to read. A history extract exists (`make_extract` in [place_run_history.py](../../tools/llmtool/llmtool/place_run_history.py)), but no caller that asks for it was found.

### 1.5 What the PM learns now

For Claude runs, `collect_commands` in [claude_run_commands.py](../../tools/llmtool/llmtool/claude_run_commands.py) keeps the first 64 started commands and how each ended, in `developer.commands`. The list comes from the program's event stream, not from the Developer's own report. A sensitive command is shown as `[withheld]`. Commands after the 64th are dropped without a note.

## 2. Dangers that decide the comparison

1. **Changes hidden in the history.** A file outside the write list, or a private text, can be committed and removed again. The final files look clean, but a push sends the older commit too. Checks that compare only start and end do not see it; `_claude_d6_post_apply_check` is one of these. The publish step does look at each commit.
2. **Hooks and settings of Git.** A hook is a program that Git starts by itself, for example at a commit. Some settings also name programs. If a Developer can write these, the next Git command by llmtool may run the Developer's program **outside** the Developer's boundary.
   - For this repository, `_publish_run_git` in [task_advance.py](../../tools/llmtool/llmtool/task_advance.py) starts plain `git` and does not switch hooks off. By contrast, `_git` in `task_completion.py` and `_run_git` in `d6_worktree_lifecycle.py` do.
   - `capture_snapshot` notices changed settings, but does not look at the hooks folder.
   - Today the write boundary keeps this closed. Any way that opens the shared Git directory opens it.
   - For other projects, [project_publish.py](../../tools/llmtool/llmtool/project_publish.py) uses a protected runner that checks the settings first.
3. **The shared Git directory.** A commit in a worktree must write there. The same place holds the branches of all other Tasks and of the main checkout.
4. **Content that must not leave the machine.** Besides file content, a commit carries a message, names, mail addresses and times. These would go to GitHub with a push.
5. **False authorship.** Anyone can write any author name into a commit. Only a signature proves origin, and a signing key inside a Developer's run would be a credential that the run could misuse.

## 3. The three ways

| | Way 1: Git writes stay with llmtool | Way 2: llmtool takes the commits over | Way 3: llmtool makes one own commit |
|---|---|---|---|
| **What the user gains** | Nothing new. Nothing new can break. | The pull request shows the steps of the work. This ends at the merge: `_merge_once` in `task_advance.py` merges with `--squash`, so main gets one commit. | The Developer can compare with the start, save a good state and go back. Fewer spoiled runs can be hoped for; how many is UNKNOWN. A repository made on a host no longer spoils a good result. |
| **What has to change** | Only wording: say plainly that a Developer does not commit. | All head checks of §1 for five routes; a way to bring commits from a host; checks of author, signature, message, merges and settings; repairs and result records that expect uncommitted changes. | In the narrow form of §4: preparing, probing and collecting the run directory, the prompt, the card and the PM's record. The head checks and the publish step stay as they are. |
| **Hidden changes outside the write list** | Not possible through a run's history: no history is taken. | Possible. Every commit must be checked alone, at every step and not only at publishing. | Not carried over. Only final files are compared with the write list, and the practice history is deleted. |
| **Hooks and settings** | Closed, as today. | Open on the user's machine, because the shared Git directory must become writable. Every Git call by llmtool would need protection first. | Hooks run only inside the run's own boundary, where the Developer may start commands anyway. llmtool must never start Git in that directory after the run began. |
| **Content that must not leave** | Screened as today. | Messages and names need a new screen. A miss reaches GitHub. | Messages and names never leave the run directory. Final files are screened as today. |
| **Author and signature** | llmtool commits. | A name proves nothing. A signature needs a key in the run, which is a new danger. | Not needed. llmtool is the author of the only commit. |
| **How the PM learns it** | Command list, as today. | Command list, plus a list of commits taken over with their files. | Command list, plus a fixed line: the run had a practice repository, its commits were not published, and llmtool's own commit is the result. |
| **Cost** | Very small | Large | Small to medium |

**Way 3 has two forms.** In the wide form the Developer commits on the real Task branch and llmtool replaces those commits by one. That opens the shared Git directory and makes llmtool rewrite a branch, so it has most dangers of way 2. Only the narrow form with a practice repository is recommended. The column above describes the narrow form.

## 4. Recommendation: way 3 with a practice repository, on a remote host only

In everyday words: the Developer gets a scratch pad. It may write, cross out and turn back pages. At the end llmtool takes the finished sheet, checks it and files it under its own name. The scratch pad is thrown away. Nobody has to search it for hidden notes, because it is never sent anywhere.

The gain is not worth way 2. The user would pay for new checks in the most delicate part of llmtool and then lose the separate commits at the merge.

**How it works**

1. `prepare` creates the practice repository inside the run directory. It has one starting commit made of the files already there, a branch with the Task branch's name, no remote address, no link to another repository, no hooks, and a neutral author. The run gets no earlier history and no key.
2. The probe still proves that no **other** Git data can be reached. It accepts only the practice repository at the top of the run directory.
3. The Developer may use Git there: read, commit, make a branch, go back. It cannot publish: there is no remote address, and the prompt and card forbid it.
4. `collect` leaves out exactly that one `.git` directory. A `.git` anywhere else is refused as today. All other files, committed or not, are compared with the starting commit in the host's own repository, never with the practice repository.
5. Screening, applying the files, the head checks, tests and publishing stay as today.
6. The directory is deleted with the run. If deletion cannot be confirmed, today's handling applies.

**Two rules that must hold**

- After the Developer's program has started, llmtool never runs Git inside the run directory outside the sandbox. `collect` keeps this today: it runs Git on the host's own repository and on a fresh temporary directory for ignore rules.
- A failed creation of the practice repository stops the run before launch. It never falls back silently.

**What stays closed.** On the user's machine a Developer still cannot commit. A practice repository there would need its own design, because the run works directly in the real worktree. This means the Owner's decision of 2026-12-12 would be met on remote hosts only. Whether that is enough is a question for the Owner.

## 5. Pieces

Each piece is one pull request, in this order. Nothing changes for a run until piece 4. All pieces touch files listed in [sensitive-paths.json](../../tools/llmtool/sensitive-paths.json), or matched by it, so **a security review runs for every piece**. Test files are in `tools/llmtool/tests/`.

| # | What it does | Files | Tests | Security review |
|---|---|---|---|---|
| 1 | `prepare` can create the practice repository, off unless asked for. `collect` and the change count leave out exactly that directory when the run was prepared with it. | `llmtool/remote_run_dir.py` | `test_remote_run_dir_3718.py`: one starting commit, no remote, no hook; a committed and an uncommitted change both come back; a file outside the write list that was committed still comes back and so can be refused; a `.git` deeper down is still returned for refusal; a hook or setting written by the run is not started by `collect`; without the option all is as before. | Yes. Main question: can `collect` run something the Developer wrote? |
| 2 | The probe accepts the practice repository and nothing else. | `llmtool/remote_sandbox_evidence.py`, `llmtool/remote_run_process.py` | `test_remote_sandbox_evidence_4139.py`, `test_remote_run_process_3718.py`: the clean practice repository passes; one with a remote address or a link to another repository fails; a second `.git` fails; any `.git` fails when none was asked for. | Yes. It changes what the `git` proof means. |
| 3 | The PM's record: a field saying that a practice repository was given, the fixed line of §3, and the number of started commands beyond the 64 kept. | `llmtool/claude_run_commands.py`, `llmtool/task_store.py`, `llmtool/task_submission_cli.py` | `test_claude_host_commands_4139.py`, `test_task_store.py`: the field is stored and shown; a wrong shape is refused; 65 commands give 64 kept and 1 more counted; no message or author text is stored. | Yes |
| 4 | Turns it on for Claude runs on a host that have the command tool. The prompt and the card allow Git inside the run directory, and forbid push and any other publication. | `llmtool/remote_developer_run.py`, `llmtool/place_run.py`, `llmtool/developer_routes/claude.py`, `llmtool/task_submission_cli.py`, `.claude/skills/role-cards/developer.md` | `test_remote_developer_run_3718.py`, `test_place_run.py`, `test_remote_claude_route_wiring_3718.py`, `test_in_run_prompt_4199.py`: a run that commits delivers its files and the worktree head does not move; a run without the command tool gets no repository and the old prompt; a failed creation starts nothing. | Yes. It is also a rule-file change. |
| 5 | The same for OpenCode runs on a host. | `llmtool/opencode_direct_developer.py`, `llmtool/task_submission_cli.py` | `test_opencode_host_commands_4139.py`, `test_opencode_remote_run_3987.py`: the same three cases as piece 4. | Yes for `task_submission_cli.py` |

Files in the table without a leading dot are under `tools/llmtool/`.

After piece 4, a few real runs should show whether Developers use the practice repository and whether it helps. If not, piece 5 should not be built.

**Not part of these pieces.** The publish step's plain Git calls (§2, point 2) are a weakness in depth that exists today and does not depend on this design. Whether to switch hooks off there deserves its own Task. It would be required before way 2 or the wide form of way 3.

## 6. UNKNOWN, and questions for the Owner

UNKNOWN from the code:

- how often a Developer would use commits, and how much time or how many failed runs they would save;
- whether Codex's own sandbox lets a commit in the worktree through;
- whether every named host has a Git program that the run can start inside the sandbox;
- whether the Claude or OpenCode program behaves differently once it finds a repository in its directory;
- how much time and disk space the starting commit takes on a host;
- whether this repository's owner relies on own Git hooks during publishing.

Questions for the Owner. This page answers none of them:

1. Is a practice repository on remote hosts, with llmtool's single commit as the result, what "use Git in its own work area and branch" was meant to give?
2. May commits on the user's machine stay closed for now?
3. If the gain looks too small, should way 1 be written down as the final rule instead?

## 7. How this page was read

Read in the Task's list, in whole or in the parts named above: `place-ability-test-place-4139.md`, `claude_run_commands.py`, `place_run.py`, `project_publish.py`, `remote_developer_run.py`, `task_advance.py`, `task_completion.py`, `task_submission_cli.py` and `d6_worktree_lifecycle.py`. Of `AGENTS.md`, `project-publish-git-2793.md` and `developer_diff_screen.py`, only extracts were read.

Read in part outside the list, all in the run's own checkout: `remote_run_dir.py`, `remote_run_process.py`, `remote_run_result.py`, `remote_run_test_request.py`, `remote_sandbox_evidence.py`, `developer_place_selection.py`, `place_run_history.py`, `developer_routes/base.py`, `developer_routes/claude.py`, `developer_routes/write_boundary.py`, `codex_direct_developer.py`, `project_git_runner.py`, `merge_train.py`, `start_failure.py`, `docs_check.py`, `sensitive-paths.json`, the Developer card, and the first lines of `session-runs-in-one-run-mechanism-4203.md`. Other files were only searched for names. Test files were not read; the table in §5 chooses them by name and by a text search.

## 8. State on main

### Owner decision

On 2026-12-24, the Owner agreed to the practice repository on remote hosts only, as relayed in [issue #4950](https://github.com/davidcatcat/davidcattoolsproject/issues/4950#issuecomment-8007132779). Commits on the user's machine stay closed.

### Merged pieces and remaining work

- **Piece 1 (PR #5028):** `prepare`, `collect`, and `changed_counts` in [remote_run_dir.py](../../tools/llmtool/llmtool/remote_run_dir.py) take the `practice` option, off unless asked for.
- **Piece 2 (PR #5031):** `SANDBOX_PRACTICE_PROBE_STEP` and `_practice_ok` in [remote_sandbox_evidence.py](../../tools/llmtool/llmtool/remote_sandbox_evidence.py) accept the clean practice repository at the top of the run directory and nothing else.
- **Piece 3 (PR #5035 and PR #5037):** [claude_run_commands.py](../../tools/llmtool/llmtool/claude_run_commands.py) defines `PRACTICE_FIELD` (`practice_repository`) and `NOT_LISTED_FIELD` (`commands_not_listed`) for the PM's record.
- **Developer card (PR #5038):** [developer.md](../../.claude/skills/role-cards/developer.md) allows Git writes only inside a practice repository when the prompt says the run directory holds one, while forbidding push and any other publication.
- **Piece 4, first half (PR #5041):** `run_remote_developer` in [remote_developer_run.py](../../tools/llmtool/llmtool/remote_developer_run.py) and `PreparedExecutor` in [place_run.py](../../tools/llmtool/llmtool/place_run.py) lead the `practice` option through the remote run and turn it on for no run by default.
- **Piece 4, second half (still to come):** turning `practice` on for Claude runs on a host that have the command tool (for example in `run_remote_claude` in [claude.py](../../tools/llmtool/llmtool/developer_routes/claude.py), which does not pass `practice` yet) and changing the prompt.
- **Piece 5 (still to come):** OpenCode support on a host will be built only when real runs show use.

### What the note missed: test requests

A test request during a run reads the run directory too, through `run_test_request` and `_snapshot` in [test_request_run.py](../../tools/llmtool/llmtool/test_request_run.py). Since PR #5041, `run_test_request` takes the same `practice` option so the top-level `.git` of the run directory is left out when reading entries, while the fresh directory in which the tests run never gets a practice repository.

### Hooks during publishing

Regarding the question on hooks during publishing (§2, point 2), PR #5034 lets the Git commands of llmtool's own publish step start no hook: `_publish_run_git` in [task_advance.py](../../tools/llmtool/llmtool/task_advance.py) now passes `-c core.hooksPath=/dev/null` and `-c core.fsmonitor=false`.

### Questions for the Owner (§6)

- **Questions 1 and 2:** answered by the 2026-12-24 Owner decision above (practice repository on remote hosts only; commits on the user's machine stay closed).
- **Question 3:** settled with Questions 1 and 2; piece 5 is built only when real runs show use.

### Remaining UNKNOWN

What the listed files do not show stays `UNKNOWN`, including the remaining runtime and cost items in §6 (how often Developers use commits and how much they save, whether Codex's sandbox lets a commit through, host `git` availability in the sandbox, Claude or OpenCode behaviour changes, starting-commit time and disk cost, and whether the Owner relies on own Git hooks during publishing), as well as any behaviour in files outside the Task's read list.
