# Design note: a Claude Developer on a remote host for a project Task (#4478)

Status: design note only. It changes no code, setting or rule and authorizes nothing. [worker-dispatch.json](../../tools/llmtool/worker-dispatch.json) remains the sole source of dispatch authority. Today a project Task is refused on the remote Claude route (`PROJECT_DEVELOPER_ROUTE_UNSUPPORTED`); this note describes what lifting that refusal would take. It does not lift it.

Source commit: `ade0e49b6bf1fecef8a096947d64f26d0da06039` (the Task's source commit on main).

This note follows [project-worktree-git-start-result-2793.md](project-worktree-git-start-result-2793.md) (called **the 2793 note** below) and its status page [project-worktree-git-start-result-status-2793.md](project-worktree-git-start-result-status-2793.md) (called **the status page**). The status page says that the remote Claude route "refuses a project Task before any Git until it gets the same check". This note sets out what "the same check" means for that route and what else stands between it and a project Task.

## How this note separates facts from reasoning

- **[Read]** read in code at the source commit. Each fact names the module and function it was read from. There are no line numbers.
- **[2793]** taken from the 2793 note and not read again here (for example `developer_routes/base.run_route`, which is outside this Task's read list).
- **[Reasoning]** the writer's analysis, options and recommendation.
- **UNKNOWN** not read for this note and not guessed.

Modules read: [developer_routes/claude.py](../../tools/llmtool/llmtool/developer_routes/claude.py), [remote_developer_run.py](../../tools/llmtool/llmtool/remote_developer_run.py), [remote_run_dir.py](../../tools/llmtool/llmtool/remote_run_dir.py), [remote_run_result.py](../../tools/llmtool/llmtool/remote_run_result.py) (module text and codes), [remote_route_setting.py](../../tools/llmtool/llmtool/remote_route_setting.py) (module text and keys), [project_git_runner.py](../../tools/llmtool/llmtool/project_git_runner.py), [project_trust_schema.py](../../tools/llmtool/llmtool/project_trust_schema.py), [task_submission_cli.py](../../tools/llmtool/llmtool/task_submission_cli.py) (the functions named below), and the two 2793 pages above.

Not read, so **UNKNOWN** where it matters: `place_run` (`run`, `PreparedExecutor`, `LocalExecutor`), `test_request_offer`, `remote_run_process` (how the CLI arguments reach the host, `build_remote_runner`), `developer_routes/base.run_route` (beyond what the 2793 note records), `developer_place_selection`, `own_repository_cards`, `skill_ledger`, `opencode_direct_developer`, `_persist_claude_route_refusal`, `_claude_route_refusal_record`, `_claude_post_result_execution`, and every test file.

Words used: **project Task**, **project worktree** and **the runner** (`project_git_runner.run_project_git`) as in the 2793 note. **The worktree check** is `project_git_runner.check_project_worktree`, reached in `task_submission_cli` through `_project_worktree_check` and `_project_check_refusal`: binding of root and common directory, `.gitmodules` and grafts, settings against the accepted list, and gitlinks in the index. **The Mac** is the machine that runs llmtool. **The host** is a named remote host entry.

## 1. How the content travels, and every Mac-side Git point

### 1.1 The run, in order

**[Read]** `task_submission_cli.run_task_claude_delegate` chooses the place with `developer_place_selection.select` and, for a named host, calls `developer_routes.claude.run_remote_claude` once per host in order. `run_remote_claude` builds a `place_run.PreparedExecutor` and calls `place_run.run`. That ends in `remote_developer_run.run_remote_developer` (the hand-over inside `place_run` is UNKNOWN, but `run_remote_developer`'s arguments match the `RunRequest` fields given). `run_remote_developer` then does these steps:

1. **Admission.** **[Read]** `remote_developer_run._admit_host_place` takes a host place (file locks on the Mac and an SSH hold check). No Git runs on the Mac.
2. **Prepare (worktree content to the host).** **[Read]** `remote_run_dir.prepare` sends one fixed host program over SSH with the words `repo_path`, `sha` (`head_sha` = the D6 head) and `ref`. The host does **not** receive files from the Mac. Its program (`fetch`, `tree`, `blobs`, `prepare` in `remote_run_dir._HOST_SCRIPT`) looks for the commit in **the host's own repository at the host entry's `repo_path`**. If the commit is missing, the program fetches exactly that commit from that repository's `origin`; only objects are added. It then writes **every file of the commit's tree** (not only the Task's read paths) into a fresh private directory `<base>/llmtool-run-dir.<hex>/files`, with no Git metadata.
3. **History (optional).** **[Read]** `remote_run_dir.write_history` writes a log and diff extract (at most 64 KiB, carried on SSH's standard input) only when `history_files` is given. `run_remote_claude` passes no `history_files` itself; whether `place_run` adds one is UNKNOWN.
4. **The CLI run.** **[Read]** `run_fn` in `run_remote_claude` calls `run_route` (or the injected runner) with the remote runner (`mapped_runner`), `RemoteRunBoundary` and `snapshot=capture_snapshot`. The CLI arguments (`ClaudeRoute.build_argv`, with the whole prompt after `--`) go to `remote_run_process.build_remote_runner`'s runner, which starts the host's `claude` executable in the run directory. How the arguments are carried is UNKNOWN. Host paths in the stream are mapped back to D6 paths (`claude.map_remote_stream`).
5. **Collect (result back).** **[Read]** `remote_run_dir.collect` has the host report every entry that differs from the commit, with the bytes of added and changed files. It skips added paths that the commit's own ignore rules cover. `remote_developer_run._to_screen_entries` and `remote_run_result.check_returned_set` then refuse the whole set if any path is not one of the Task's write paths, names `.git` at any depth, is absolute, has a parent step, is not a regular file or removal, or exceeds the bounds. The mapper (`_build_mapper`) and the write-path validation in `run_remote_developer` also refuse `.git`.
6. **Apply.** **[Read]** `remote_developer_run._apply_entries_to_d6` writes the accepted files into the D6 with plain file operations. It checks for symlinks and keeps an undo list. **No Git runs.**
7. **Remove.** **[Read]** `remote_run_dir.remove` deletes the host directory. The fetched objects stay in the host repository (`remote_run_dir` module text: "only objects may be added").

**[Read]** The order inside `run_remote_developer` matters: `run_fn`, and with it `run_route` and its after-run snapshots, **returns before** `collect` and `_apply_entries_to_d6`. On the Mac route the Developer's edits are already in the D6 when `run_route` takes its after-run snapshot. On the remote route they arrive only after `run_route` has finished.

### 1.2 Mac-side Git points

"Checked first" means that the worktree check runs before this point on this path, with no unchecked Git in between. Every point below runs in the D6 root on the Mac.

| # | Phase | Code | Git | Checked first? |
|---|---|---|---|---|
| R1 | before | `run_task_delegate` → `_check_delegate_repair_cap` (after `_refuse_project_remote_claude_at_delegate`) | Repair-cap probes bind through `_delegate_d6_binding` with `_store_binding_project` (**[Read]** `_store_binding_project` docstring). Further Git in the probe is UNKNOWN. | **Yes**: `_delegate_d6_binding` → `_project_start_check` runs the check before `collect_git_snapshot`. |
| R2 | before | `run_task_claude_delegate` → `_delegate_d6_binding` | `task_completion.collect_git_snapshot`, `task_completion.bind_executor_task` (helper Git, [2793] row S4) | **Yes**: `_project_start_check` (file reads, then `_project_check_refusal`) runs first. |
| R3 | before | `_developer_card_prefix` | With the matching selection, the card root is llmtool's own checkout ([2793] F9; the status page, piece 2). Not in the worktree. | Not applicable |
| R4 | before | `validate_binding` in `run_task_claude_delegate`, called once before the host loop and again through `route_gate` before every host | `task_completion.bind_executor_task` (helper Git) | **Only R2's start check**, with no fresh check. The Mac route has the same gap (it calls the same `validate_binding`). |
| R5 | during | `run_remote_claude` → `run_route` gate and `RemoteRunBoundary.verify` → `route_gate` | as R4 | As R4 |
| R6 | during, before the CLI | `run_route` before-run snapshots: `collect_git_snapshot`, `capture_snapshot`, `_git_status_paths` ([2793] rows S7, S8) | helper Git, including `for-each-ref`, `worktree list`, `config --file`, `symbolic-ref`, `status` | **No.** `run_remote_claude` passes no `worktree_check` to `run_route`. On the Mac route `_with_worktree_check` passes it, and `run_route` runs it here (comment in `run_task_claude_delegate`: "checks its worktree before and after the run"). |
| R7 | during, after the CLI, before apply | `run_route` after-run snapshots and checks ([2793] S7, S8) | as R6 | **No**, for the same reason. The D6 does not yet hold the remote edits (§1.1). |
| R8 | once the run ends, not accepted | `_claude_remote_d6_cause` → `_claude_d6_post_apply_check` | `task_completion.read_d6_registration` (file), `collect_git_snapshot`, `task_completion._worktree_diff` | **No**, and this point runs after files may have been applied. |
| R9 | once the run ends, known failure | `RouteError` handler: `_claude_route_refusal_record`, `_persist_claude_route_refusal` | UNKNOWN | UNKNOWN |
| R10 | once the run ends, accepted | `_record_skill_delivery` | Card root as R3. Git inside `skill_ledger` is UNKNOWN and not in the worktree. | Not applicable |
| R11 | once the run ends, accepted | `_claude_d6_post_apply_check` | as R8 | **No.** This is the first Git read of the applied files. |
| R12 | once the run ends, no change | `_claude_committed_carry` | `task_completion._git` `merge-base --is-ancestor`, `_committed_changed_paths`, `_worktree_diff` | **No** |
| R13 | once the run ends | `run_task_direct_result_event` (after R11 or R12) | result reads ([2793] T1 to T3) | **Yes**: `_result_project_gate` runs the check first. |
| R14 | during | `test_request_offer.options` and `request_tests` (with `dir_transport`) | UNKNOWN | UNKNOWN |

**[Read]** The remote run cannot change the D6's Git settings or index. Every returned path that names `.git` is refused (`remote_run_result.check_returned_set`, `remote_developer_run._build_mapper`, the write-path check in `run_remote_developer`). **[Reasoning]** It can still apply a write-path file that the check judges, such as `.gitmodules` when a Task names it. Other files, such as `.gitattributes`, are read by later Git only together with a setting that the check judges. So the applied set is new worktree content that no check has seen before R8, R11 and R12.

**[Read]** By comparison, `run_task_opencode_delegate`, which can also run on a named host (`host_entry` for `opencode_direct_developer.run`), runs `_project_check_refusal` after the run returns and before its first post-run Git read (`collect_git_snapshot`, `_worktree_diff`). What Git `opencode_direct_developer` itself runs is UNKNOWN.

## 2. What the host receives, and what the project's trust says

### 2.1 What the host receives

- **[Read]** The **whole tree** of the D6 head commit, obtained by the host from its own repository at `repo_path` or from that repository's `origin` (`remote_run_dir.prepare`, `fetch`, `tree`). The host keeps the fetched objects after the run.
- **[Read]** The **prompt** as a CLI argument (`ClaudeRoute.build_argv`), built in `run_task_claude_delegate`. It holds the instructions, the role cards, and `TASK_JSON` with the goal, acceptance, read and write paths, Task id and source commit.
- **[Read]** When the command tool is on, a CLI that may run commands in the run directory (`claude_run_commands.REQUEST_KEY` in `run_remote_claude`). The probe's `required_points` bind the sandbox (`remote_developer_run.run_remote_developer` docstring, #4202).
- **[Read]** The host's own Claude sign-in directory for the account (`config_dirs` in the host entry, `_validate_host_entry`). The CLI on the host then sends what it reads to the provider.
- UNKNOWN: a history extract (§1.1 step 3) and anything that test requests send.

**[Read]** A host entry has a fixed key set (`remote_developer_run._REQUIRED_HOST_KEYS`, `_ALLOWED_HOST_KEYS`: `host`, `user`, `repo_path`, `executable`, `config_dirs`, optional `port`, `base`, `ssh_config`, `opencode_data_dir`, `agy_data_dir`, `places`). It holds **one** `repo_path` and no project field. It is read from the user's route setting (`remote_route_setting` module text), not from a project's trust. **[Reasoning]** A project Task's head commit is in the project's repository, not in llmtool's. If the refusal were simply removed, `prepare` would look for it in whatever repository `repo_path` names. With llmtool's own clone there, the run would end `COMMIT_UNAVAILABLE`, not launched. With a project clone there, llmtool's own Tasks on that host would fail the same way. So no remote project run can work with today's host entry, whatever the Git checks.

### 2.2 What the registered trust says

- **[Read]** `project_trust_schema.validate_project_trust` accepts an optional declaration. When `data_class` is present, `allowed_providers` must be present too (`_DECLARED_KEYS`). `data_class` is one of `PUBLIC`, `INTERNAL`, `RESTRICTED`, `LOCAL_ONLY` (`_DATA_CLASSES`). `allowed_providers` is a non-empty list without repeats from `claude`, `codex`, `opencode`, `agy`, `gw-agent` (`PROJECT_PROVIDERS`, "project code routes", `_validate_declaration`). A record without `data_class` is valid and gets no default.
- **[Read]** The module text says that it does no "policy evaluation". No function in `task_submission_cli`, `developer_routes/claude.py` or the `remote_*` modules read here reads a project's `data_class` or `allowed_providers`. The `data_class` handled in `task_submission_cli` belongs to the gw-agent dispatch argument (`run_task_gw_agent_delegate`), not to the project trust. Whether another module evaluates the declaration is UNKNOWN.

What the trust does **not** settle (all **open**):

- **O1.** `allowed_providers` names routes (`claude`), not places. Whether `claude` covers the Claude CLI on a remote host of the user's, or only on the Mac, is not stated.
- **O2.** No class says whether project content may sit on a remote host. `LOCAL_ONLY` is not defined in the code read: "local" could mean the Mac only, or any machine of the user's.
- **O3.** A project with no declaration has no rule at all.
- **O4.** The host keeps fetched objects in its repository after the run (§2.1). The trust says nothing about a lasting copy, or about a credential on the host for the project's `origin`.
- **O5.** The OpenCode route already allows a project Task on a named host (§1.2, last paragraph). Whether a rule settled for Claude should also bind OpenCode is open.

## 3. Options

**[Reasoning]** Each option keeps own-repository Tasks exactly as on main.

| # | Option | What it changes | Cost | Risk |
|---|---|---|---|---|
| A | **Keep the refusal.** | Nothing. `_refuse_project_remote_claude`, `_refuse_project_remote_claude_at_delegate` and the second read after binding in `run_task_claude_delegate` stay. | None. A user whose Claude setting names any host cannot run a project Task on the Claude route until the setting changes. | None new. |
| B | **Worktree check at every Git point in §1.2.** | A fresh check before R4, R5, R6, R7, R8, R11, R12 (and R9 and R14 once read). | Many small call sites, partly inside `run_route` and `route_gate`. Each check starts about four runner Git processes. The UNKNOWN points must be read first. | Low for Git. It is still not enough to run: the §2.1 host repository gap and the open trust points remain. |
| C | **Mac-route parity plus one after-apply check** (narrower). | (1) `run_remote_claude` passes the existing `worktree_check` keyword to `run_route`, so R6 and R7 get exactly the Mac route's checks. (2) `run_task_claude_delegate` runs `_project_check_refusal` once `run_remote_claude` returns, before R8, R11 and R12, and records the code as the OpenCode route does. R1, R2 and R13 are already checked. R4 and R5 keep the Mac route's own state. | Two call sites and one keyword. It reuses `_with_worktree_check`'s check and `_project_check_refusal`. | R4 and R5 rest on the start check and the D6 one-writer rule, as on the Mac route (the known limit in `project_git_runner`'s module text). R9 and R14 stay UNKNOWN until read. |
| D | **After-apply check only** (narrowest). | C(2) without C(1). | One call site. | R6 and R7 run helper Git with only the start check behind them, unlike the Mac route. A long run widens the window. |
| E | **Project content from a per-project host repository.** A prerequisite for B, C or D, not a substitute. | The host entry gains an optional map from project id to a host repository path. `run_remote_claude` passes the Task's project path. A project with no path refuses before any connection, not launched, with a fixed code. | `_validate_host_entry`, `remote_route_setting` text, and the request in `run_remote_claude`. | It adds a lasting project clone on the host (O4). |
| F | **Run a project Task on the Mac when a host is named.** | Replace the refusal with a Mac run. | Small. | It overrides the user's place setting, which today never falls back to the Mac except with `full_to_mac` on a full host (`run_remote_claude` and `remote_no_free_place` docstrings). |

## 4. Recommendation and cut

**[Reasoning]** Keep option A in force until the Owner questions in §5 are answered. Meanwhile, land option C's checks and option E's host-repository piece behind the unchanged refusal, so that lifting it later is one small step. Option C is recommended over B because it gives the remote route exactly the checks the Mac route has, plus the one point the Mac route does not need (after apply), without new hooks in `route_gate`. Option D is not recommended because R6 and R7 would differ from the Mac route.

Each piece below is one pull request. Tests follow the 2793 note's marker style: a throwaway repository and linked worktree with real Git, and a test-owned marker program with a positive control. Fake transports stand in for SSH (`dir_transport`, `process_transport`). No test reaches the network, holds a credential-shaped string or decides by elapsed time (Owner #763 A). While the refusal stands, the pieces are tested at the function level (`run_remote_claude`, the post-run helper). No test disables the refusal.

| # | Piece | Files | Tests that pin it |
|---|---|---|---|
| 1 | **Read the UNKNOWN points.** A read-only trace of R9 and R14 and of `place_run`'s Git (if any). The result is an addendum to this note. | this note | none (docs) |
| 2 | **Checks on the remote path (option C).** `run_remote_claude` takes an optional `worktree_check` and passes it to `run_route` only when given. A small helper in `task_submission_cli` runs `_project_check_refusal` after `run_remote_claude` returns and before `_claude_remote_d6_cause`, `_claude_d6_post_apply_check` and `_claude_committed_carry`. A refusal records the check's code as `DEVELOPER_OUTCOME_UNKNOWN`, as the OpenCode route does. The refusal of option A is unchanged. | `tools/llmtool/llmtool/developer_routes/claude.py` (`run_remote_claude`), `tools/llmtool/llmtool/task_submission_cli.py` (the new helper; its call in `run_task_claude_delegate`, which stays unreachable for a project Task until piece 4) | A fake transport returns an applied `.gitmodules` in the write paths: the helper refuses `PROJECT_GIT_TREE_REFUSED` and `collect_git_snapshot` fails the test if called. A local `filter.m.clean` marker plus `.gitattributes`: refused, no marker, with a control that writes the marker through `task_completion._git`. `run_remote_claude` with `worktree_check` given passes it to an injected `run_route_fn`; without it the call equals main's. |
| 3 | **Per-project host repository (option E).** Optional host-entry key mapping project id to an absolute host path, validated like `repo_path`. `run_remote_claude` takes the project id and uses that path. With no path it refuses with a new fixed code, before admission. | `tools/llmtool/llmtool/remote_developer_run.py` (`_validate_host_entry`, `run_remote_developer`), `tools/llmtool/llmtool/remote_route_setting.py` (module text), `tools/llmtool/llmtool/developer_routes/claude.py` | The fake `dir_transport` records `prepare`'s words: a project run names the project path and an own run names `repo_path`. A missing project path refuses, not launched, and no transport is called. A malformed map refuses `REMOTE_HOST_ENTRY_INVALID`. |
| 4 | **Trust rule and lifting the refusal.** One function that answers, from the selected project's registered declaration, whether the remote Claude route may serve it. Its rule is the Owner's answer to Q1 to Q4 and is not chosen here. It replaces the three refusal points of option A. A project the rule refuses keeps a fixed code before any Git. | `tools/llmtool/llmtool/task_submission_cli.py` (`_refuse_project_remote_claude`, `_refuse_project_remote_claude_at_delegate`, the second read in `run_task_claude_delegate`), and a new small module for the rule if the file must not grow | One case per declaration shape the Owner rules on, plus no declaration. An allowed project runs end to end on fake transports with the checks of piece 2 observed in order. A refused one starts no Git and no transport. |

Kept out of this cut:

- Host-side Git. The host program's `fetch` runs in the host repository with the host user's settings. That repository is configured on the host, not by the project's worktree writer. Hardening it is a separate question.
- The OpenCode remote route (O5), the deferred piece 5 of the 2793 note (the main pin fetch), project test requests on a host (R14 and `PROJECT_TESTS_NOT_WIRED`), and option F.
- Any change to `full_to_mac`, host admission or the run directory format.

## 5. Owner questions

These need the Owner; this note answers none of them.

1. **Owner question:** Which `data_class` values, if any, allow a project's whole tree and prompt to be placed on a remote host of the user's (O2)? Does `LOCAL_ONLY` mean the Mac only?
2. **Owner question:** Does `claude` in `allowed_providers` allow the Claude CLI on a remote host, or should the place be declared separately (O1)?
3. **Owner question:** May a project with no declaration use a remote host (O3)?
4. **Owner question:** May a host keep a lasting clone of a project, with the credential it needs to fetch from the project's origin (O4, option E)?
5. **Owner question:** Should the remote Claude route serve project Tasks at all (options C and E, then piece 4), or should option A stay for good?
6. **Owner question:** When a project Task meets a Claude setting that names a host, should it be refused (today) or run on the Mac (option F)?
7. **Owner question:** Should the rule settled for Claude also bind the OpenCode remote route, which does not refuse project Tasks today (O5)?

Open for the Advisor or reviewer (not Owner questions): whether piece 2's helper should also run before R4 and R5 (option B in part), and whether pieces 2 and 3 may merge while piece 4 waits.
