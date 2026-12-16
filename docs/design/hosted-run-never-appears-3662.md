# Design note: a positive signal instead of the 1800-second clock for a hosted run that never appears (#3662)

Status: design note only. It changes no code, no test and no rule.

Source commit: `9157eb0cbb383d85ad0af57160ec59a5ec6e7f01`

Written: 2026-12-16

## How this note separates code facts from reasoning

- **[Read]** marks a statement taken directly from a file read for this note at the source commit. Each one names the file and function.
- **[Reasoning]** marks the writer's analysis, inference or proposal. It is not a fact about the code or about GitHub.
- **UNKNOWN** marks something that was not read or could not be confirmed. Nothing in the recommendation relies on an UNKNOWN being true.

Files read for this note (Task `read_paths`):

- [remote_test_part1.py](../../tools/llmtool/llmtool/remote_test_part1.py)
- [remote_test_part3.py](../../tools/llmtool/llmtool/remote_test_part3.py)
- [remote_test_part4.py](../../tools/llmtool/llmtool/remote_test_part4.py)
- [selfdev_test_backend.py](../../tools/llmtool/llmtool/selfdev_test_backend.py)
- [task_advance.py](../../tools/llmtool/llmtool/task_advance.py) (only the parts named below)
- [test_hosted_run_in_progress_3662.py](../../tools/llmtool/tests/test_hosted_run_in_progress_3662.py)
- [test_remote_test_hosted.py](../../tools/llmtool/tests/test_remote_test_hosted.py)
- [test_remote_test_hosted_start.py](../../tools/llmtool/tests/test_remote_test_hosted_start.py)
- [test_task_store_dispatches.py](../../tools/llmtool/tests/test_task_store_dispatches.py)
- [oversized-command-result-4151.md](oversized-command-result-4151.md) (for the shape of a design note only)

Files read outside `read_paths` (the run had a command tool; each is named here):

- [.github/workflows/llmtool-remote-test.yml](../../.github/workflows/llmtool-remote-test.yml): the workflow's `run-name`, inputs and job condition.
- [tools/llmtool/scripts/docs_check.py](../../tools/llmtool/scripts/docs_check.py): to know what the documentation check tests.
- One search hit in `remote_test_part2.py`, showing only where `_record_outcome` is defined. Its body was not read.

Not read: `task_store.py`, `task_submission_cli.py`, the body of `remote_test_part2.py`, `remote_test_part5.py`. Anything that depends on them is marked UNKNOWN.

---

## 1. The facts on `main`

### 1.1 How the start request is sent, and what of GitHub's answer is kept

- **[Read]** `_hosted_start` (`remote_test_part4.py`) reuses a stored dispatch for the same `executor_task`, `sha` and `modules` whose state is `DISPATCHED` or `RUN_FOUND`. If there is none, it:
  1. reads the workflow's state with `_hosted_workflow_state`. Any state other than `active` returns `('OUTCOME', 'UNAVAILABLE', 'HOSTED_WORKFLOW_DISABLED', None)` without a request. An unreadable state (`None`) does not stop the request.
  2. makes a new 32-hex nonce (`_new_nonce`, `secrets.token_hex(16)`).
  3. takes `dispatched_at` from llmtool's own clock (`now`, to the second, UTC). This happens **before** the request is sent.
  4. stores the entry `{nonce, sha, executor_task, modules, dispatched_at, run_id: None, state: 'DISPATCHED'}` with `store.append_remote_test_dispatch`, **before** the request (pinned by `test_entry_stored_before_the_post`).
  5. calls `_hosted_dispatch`.
- **[Read]** `_hosted_dispatch` (`remote_test_part3.py`) checks `sha`, `ref`, `nonce` and `modules`, then sends one body: `{'ref': 'main', 'inputs': {'sha', 'ref', 'modules' (space-joined), 'nonce'}}` to `actions/workflows/llmtool-remote-test.yml/dispatches`. The workflow always runs from `main`. The candidate's `ref` is only an input. Both test bodies in `test_remote_test_hosted.py` pin this.
- **[Read]** `_hosted_post` runs `gh api --method POST -H 'Accept: application/vnd.github+json' -H 'X-GitHub-Api-Version: 2022-11-28' --input - repos/<slug>/<path>`, with a 10-second deadline and a 64 KiB cap on stdout and stderr.
- **[Read]** What is kept of the answer: **only whether `gh` exited 0.** Exit 0 returns `True`. Every other case raises an `LLMToolError`: a non-zero exit (`gh POST failed with code N`), a timeout, an `OSError` or output over the cap. The bytes collected on stdout (`raw_out`) and stderr (`raw_err`) are discarded. No HTTP status, response body or response header survives the function.
- **[Read]** `_hosted_dispatch` maps the result of the post as follows:
  - `False`, `'UNCONFIRMED'` or any exception → `'UNCONFIRMED'`.
  - An exception whose text starts with `GITHUB_AI_IDENTITY_REFUSED` → re-raised.
  - Anything else → `'DISPATCHED'`.
  So a refusal from GitHub (a non-zero `gh` exit) and a request whose fate is unknown (a timeout) both give the same `'UNCONFIRMED'`.
- **[Read]** On `'UNCONFIRMED'`, `_hosted_start` returns `('OUTCOME', 'UNAVAILABLE', 'HOSTED_DISPATCH_UNCONFIRMED', nonce)` and leaves the stored entry in `DISPATCHED` (pinned by `test_unconfirmed_dispatch`). So the next call looks for a run for that nonce, even when GitHub had refused the request.

### 1.2 How the run is matched

- **[Read]** `_hosted_find_run` (`remote_test_part3.py`) makes one GET of `actions/workflows/llmtool-remote-test.yml/runs?event=workflow_dispatch&branch=main`. The exact string is pinned by `test_find_run_success_owner_and_ai`. It has no `per_page`, no `page`, no `created`, no `actor` and no `status` parameter. Only the first page of the answer is read. `_HOSTED_PAGE_LIMIT = 10` is defined in `remote_test_part1.py`, but no file read here uses it.
- **[Read]** A run is kept only if **all** of these hold:
  - `display_title == 'llmtool remote-test ' + nonce`
  - `head_branch == 'main'`
  - `path == '.github/workflows/llmtool-remote-test.yml'`
  - `actor.login` and `triggering_actor.login` are both in `_HOSTED_ACTORS` (the Owner login and the AI login from `github_identity`).
- **[Read]** The function returns:
  - one kept run → that run (a dict);
  - none → `None`;
  - more than one → `'AMBIGUOUS'`;
  - a GET exception, a non-dict answer, a missing or non-list `workflow_runs`, or any non-dict element → `'UNREADABLE'`.
  A run whose title matches but which fails another filter is counted the same as no run at all.
- **[Read]** The workflow sets `run-name: llmtool remote-test ${{ inputs.nonce }}`. That is where the title the nonce match relies on comes from. Its job has an `if:` that needs `vars.HOSTED_CI_ENABLED == 'true'`, the repository name, `refs/heads/main`, a `workflow_dispatch` event, and the actor and triggering actor in the two named logins. If the condition is false the job is skipped, but the run itself still exists. Input checking (`Validate dispatch inputs`) is a step inside that job, so a bad value there fails a run that already exists.

### 1.3 Which states leave a request open, given up or ambiguous

**[Read]** `_hosted_start`, after the request or when reusing an entry:

| Listing result | Age check | Return | Stored entry |
|---|---|---|---|
| `'AMBIGUOUS'` | none | `OUTCOME UNKNOWN HOSTED_RUN_AMBIGUOUS` | stays `DISPATCHED` (pinned by `test_run_ambiguous`) |
| `'UNREADABLE'` | **none** (no clock) | `OUTCOME UNAVAILABLE HOSTED_PENDING` | stays `DISPATCHED` (pinned by `test_run_unreadable`) |
| `None`, and `now - dispatched_at < 1800` s | yes | `OUTCOME UNAVAILABLE HOSTED_PENDING` | stays `DISPATCHED` |
| `None`, and `now - dispatched_at >= 1800` s | yes | `OUTCOME UNAVAILABLE HOSTED_DISPATCH_UNCONFIRMED` | `ABANDONED` (pinned by `test_run_not_found_young_and_old_abandoned`, 10 and 30 minutes) |
| one run | none | `('RUN', run, nonce)` | `DISPATCHED` → `RUN_FOUND` with `run_id` |

- **[Read]** In `_hosted_start` the number `1800` is a bare literal. No comment, constant name or docstring gives a reason for it. (`remote_test_part1.py` also has `_SSH_TIMEOUT = 1800`, but that is the EC2 SSH timeout, and `_hosted_start` does not use it.) The age compares llmtool's clock at this call with llmtool's clock before the request. GitHub's clock is never used.
- **[Read]** Store states and moves, as pinned by `test_task_store_dispatches.py`:
  - States are `DISPATCHED`, `RUN_FOUND`, `RECORDED` and `ABANDONED`. An append must be `DISPATCHED` with `run_id: None`.
  - `DISPATCHED` may move to `RUN_FOUND` (needs a `run_id`) or to `ABANDONED` (no `run_id`). `RUN_FOUND` may move to `RECORDED` or `ABANDONED` (same `run_id`).
  - `RECORDED` and `ABANDONED` are final. There are at most 32 entries.
- **[Read]** After `ABANDONED`, the entry no longer matches the reuse filter (`DISPATCHED` or `RUN_FOUND`). The next `_hosted_start` for the same head therefore makes a new nonce and a new request.
- **[Read]** Once a run is found, `_hosted_finish` decides from that run's status, job, artifact and receipt. A run still `queued` or `in_progress` is recorded once as `HOSTED_RUN_IN_PROGRESS` (#3662 earlier work). That code is not in `HOSTED_UNAVAILABLE_CODES`, and `test_found_running_run_uses_own_code_and_advance_keeps_rereading` pins it. This note does not change anything after a run is found.

### 1.4 What each state leads to in `task advance`

- **[Read]** `_run_hosted` (`remote_test_part4.py`) turns every `OUTCOME` from `_hosted_start` into a stored outcome through `_record_outcome`. The body of `_record_outcome` is in `remote_test_part2.py` and was not read, so how it stores the outcome is UNKNOWN. The tests read here show that each call adds one entry to `remote_test_outcomes` with `result` and `code`.
- **[Read]** `selfdev_test_backend.HOSTED_UNAVAILABLE_CODES = {'HOSTED_DISPATCH_UNCONFIRMED', 'HOSTED_PENDING'}` and `HOSTED_UNAVAILABLE_LIMIT = 2`. The comment on them reads: "the first one is rerun on the same commit and the second waits with an Owner notice."
- **[Read]** `_remote_test_hosted_unavailable_count` (`task_advance.py`) counts the **trailing, consecutive** outcomes on the head whose result is `UNAVAILABLE` and whose code is in that set. Any other outcome on the head ends the count.
- **[Read]** `_pre_review_action` returns `WAITING_OWNER` when the selected backend is hosted and `_hosted_unavailable_wait` is true. That happens when the count is at least 2 and `remote_status` is `None`, `TIMEOUT` or `UNREACHABLE`. If a receipt exists, every counted outcome must be stamped after it. Otherwise the step is `RUN_REMOTE_TEST`.
- **[Read]** The `WAITING_OWNER` branch of advance builds `owner_notice` with reason `REMOTE_TEST_HOSTED_UNAVAILABLE` and the instruction from `switch_to_ec2_instruction` (`_remote_test_waiting_result`). Nothing switches backend by itself.
- **[Read]** `test_unreadable_and_invisible_runs_still_count_and_wait_at_limit` pins two calls 5 minutes apart, each with an empty or unreadable listing. Both record `HOSTED_PENDING`, there is one request, the entry stays `DISPATCHED`, and the second call gives `WAITING_OWNER`.
- **[Reasoning]** It follows from these read facts that **on `main` the Task usually stops for the Owner before the 1800-second clock matters.** Two advances that each find no listed run already reach the limit through `HOSTED_PENDING`, whatever the age. The clock changes only three things:
  1. which code the second outcome carries (`HOSTED_PENDING` or `HOSTED_DISPATCH_UNCONFIRMED`);
  2. whether the entry becomes `ABANDONED`;
  3. whether a later run on the same head sends a **new** request (after `ABANDONED`) or keeps looking for the old nonce (before it).
  So the clock decides whether llmtool forgets a request. A count of advances decides when the Owner is asked. Neither is a signal from GitHub.
- **[Read]** `HOSTED_RUN_AMBIGUOUS` has result `UNKNOWN`. In the advance code read (`task_advance.py`, the `RUN_REMOTE_TEST` branch), an `UNKNOWN` result sets `ack_context['failed']`. The code is not in `HOSTED_UNAVAILABLE_CODES`, so it ends the trailing count. Which step the next advance takes after it depends on `_remote_test_status` and the rest of `_pre_review_action`. Only the parts named above were read, so that step is **UNKNOWN** in this note.
- **[Read]** The path from advance to `_run_hosted` goes through `_run_remote_test` → `task_submission_cli.run_task_remote_test`. That module was not read, so any admission it adds is UNKNOWN.

---

## 2. Every cause of an accepted request with no listed run, and the signal that would show it

"Accepted" here means what llmtool calls accepted on `main`: `gh` exited 0. Section 1.1 also shows a second, unplanned case. A request GitHub **refused** is kept in `DISPATCHED` and looked for in the same way, so it is listed here too (cause B).

### 2.1 The request's own answer: does GitHub return the new run's identity?

- **Finding: could not be confirmed.** This run had no network access (Task rule: no network services), so GitHub's current REST documentation for "Create a workflow dispatch event" was **not read** on 2026-12-16. This note makes no claim about what that endpoint returns today, either in the default case or with any optional body field or API version.
- **[Reasoning]** The writer recalls, without having checked it, that GitHub may have added a way for this endpoint to return the created run's identity. That recollection is **not evidence**, and nothing below depends on it. Before piece P1 (section 4) is built, someone with network access must read the current GitHub documentation for that endpoint and record three things, with the date read:
  1. which status code and body a successful dispatch returns;
  2. whether a request field or API version makes it return a run id;
  3. which status codes a refusal returns: disabled workflow, unknown workflow, ref without the workflow or trigger, unknown or missing input.
- **[Read]** Whatever GitHub returns, `main` throws it away (section 1.1). It also pins `X-GitHub-Api-Version: 2022-11-28`, so any field added only in a later API version would not be asked for.
- **Signal [Reasoning]:** if the answer carries a run id, the run exists at once and no listing or clock is needed. If the answer is a refusal (a 4xx status), the run will never exist for this request.

### 2.2 The causes

| # | Cause | Run ever exists? | Signal that would show it |
|---|---|---|---|
| A | GitHub accepted, but creating the run is slow (queue backlog or a GitHub incident). | Yes, later | The run id in the request's answer (2.1, if offered). Otherwise the nonce listing finds it later. |
| B | GitHub **refused** the request. `gh` exits non-zero; on `main` this becomes `UNCONFIRMED` but the entry stays `DISPATCHED`. | No | The HTTP status of the answer. `main` discards it with stdout and stderr. **[Reasoning]** Keeping the status line (for example via `gh api --include`, if that flag behaves as expected; UNKNOWN, to be checked) separates "refused" from "no answer". |
| C | The request got no answer: the 10-second deadline, a killed `gh`, a broken network or a 5xx. The run may or may not exist. | Unknown | Nothing in the answer, by definition. Only the nonce listing can show that the run exists. Nothing can prove that it does not. |
| D | A listing limited to runs created since the request would show it, but `main`'s listing has no `created` filter or paging and reads only page one. Many newer runs of this workflow on `main` (other Tasks) can push this run off page one. GitHub's default page size is UNKNOWN in this note. | Yes | A listing with `created>=` (GitHub's own timestamps), `per_page=100` and paging up to `_HOSTED_PAGE_LIMIT`, stopping when `total_count` is covered. |
| E | The workflow is disabled, or became disabled between the state read and the request. The state read can also be unreadable (`None`), and the request is then sent anyway. | No | `_hosted_workflow_state` read **again** while waiting. `state != 'active'` means the request cannot produce a run. With B, the refusal status says the same at once. |
| F | Wrong ref. The body's `ref` is always `main`. If `main`'s copy of the workflow lacks `workflow_dispatch`, has been renamed, or does not declare one of the four inputs, GitHub refuses (UNKNOWN which status; see 2.1). A wrong **candidate** `ref` input is not a no-run cause: the run exists and fails in the `Check candidate ref on origin` step, which `_hosted_finish` handles. | No (wrong `main` ref); yes (wrong candidate ref) | The refusal status (B). Also, while waiting: the workflow file on `main` (`actions/workflows/llmtool-remote-test.yml`, its `path` and `state`) is unchanged. |
| G | An input the workflow refuses. GitHub refuses an unknown input key or a missing required one before any run exists (UNKNOWN which status; see 2.1). Values the workflow checks itself (`Validate dispatch inputs`) are not a no-run cause: the run exists and fails. | No (key-level); yes (value-level) | The refusal status (B). `_hosted_dispatch` already checks the values, so only a key mismatch between llmtool's four inputs and `main`'s workflow can cause this. |
| H | The run exists but does not match. `run-name` on `main` changed so the title no longer equals `llmtool remote-test <nonce>`; or `actor`/`triggering_actor` is not one of the two logins; or `path` or `head_branch` differs. | Yes | A listing that counts **near matches**: runs whose title carries the nonce but fail another filter. Today these look like "no run". Reported as their own code, they say "the run exists but is not trusted", not "absent". |
| I | The run was created and then deleted (by hand, or by retention) before it was read. | Existed | Nothing positive after deletion. **[Reasoning]** This is rare and is handled like C. |

**[Reasoning]** Only B, E, F and G (key-level) have a signal that proves "will never exist". A, D and H have a signal that proves "exists". C has no signal that can ever prove "will never exist": after a lost answer, a run that is slow to appear and a run that will never appear look the same. Section 3 shows that no option can do without either a bound or a person for case C. The options differ only in how case C ends.

---

## 3. Options

No option below raises, lowers or replaces the 1800-second number with another fixed wait.

### Option 1: keep the answer, and wait in plain view with no clock (no clock at all)

**[Reasoning]**

1. `_hosted_post` keeps the HTTP status class and, if GitHub offers it, the run id from the answer. It still never keeps the body text beyond those fields.
2. `_hosted_start` acts on the answer:
   - **Run id in the answer:** move `DISPATCHED` → `RUN_FOUND` at once, with no listing.
   - **4xx refusal:** move the entry to `ABANDONED` and record a new code such as `HOSTED_DISPATCH_REFUSED`, together with a short closed reason (`WORKFLOW_DISABLED`, `WORKFLOW_NOT_FOUND`, `INPUT_REFUSED`, `OTHER`). The code is **not** in `HOSTED_UNAVAILABLE_CODES`. It stops the head with an Owner notice naming the reason, because rerunning the same request would be refused again.
   - **2xx without a run id, or no answer (C):** keep `DISPATCHED` and look the run up by nonce on each advance, using the corrected listing from Option 2 step 1. There is no age check. Each step that does not find the run records a new code, `HOSTED_START_UNANSWERED`, recorded once per dispatch as `HOSTED_RUN_IN_PROGRESS` is now. It is not counted toward any stop. The advance answer shows the wait to the PM.
   - **While waiting, re-read the workflow state.** A state other than `active` turns the wait into the disabled-workflow stop that `main` already has.
3. **When no signal ever comes:** the Task waits on that head, visible as `HOSTED_START_UNANSWERED`. It waits until a run appears, the head moves (a new head makes a new dispatch), the workflow is disabled, or a person ends the wait with an explicit command that moves the entry to `ABANDONED` and allows a new request. Nothing ends it by time.

- **Cost:** about three small pieces (section 4), one new code, and one explicit "give up this start" command. The run-id part depends on 2.1. Without it, every accepted start goes through the listing.
- **Risk:**
  - A Task can sit in a visible wait with no end until a person acts.
  - If the abandon command is used while a run actually exists, a second run can start for the same head. `_hosted_finish`'s `HOSTED_STALE_PENDING` handling exists for a run that ends before a newer receipt, but the later run can still use Actions minutes.
  - Telling "refused" from "no answer" relies on how `gh` reports HTTP errors, which is UNKNOWN until checked.

### Option 2: a corrected listing plus a witness run, instead of llmtool's clock

**[Reasoning]**

1. Correct the lookup:
   - Add `created>=<the request's Date header from GitHub, or dispatched_at>`, `per_page=100`, and paging bounded by `_HOSTED_PAGE_LIMIT`, checking `total_count` as `_hosted_artifact` already does.
   - Report near matches (cause H) as `HOSTED_RUN_UNTRUSTED_MATCH`, never as absent.
2. Keep the answer's status (B), as in Option 1.
3. To give up a request in case C, use a positive sign from GitHub, not a clock: a **witness**. If a run of this same workflow appears that was created after this request was accepted, and this request's run is still missing, the request is taken to be lost. The witness can be another llmtool dispatch, or any run of the workflow on `main`. A lost request moves to `ABANDONED` with `HOSTED_DISPATCH_LOST`, and one new request is allowed.
4. **When no signal ever comes** (no later run of the workflow ever appears): the Task waits as in Option 1. There is no clock.

- **Cost:** everything in Option 1 except the run-id part, plus witness logic. The listing gets larger: up to 10 pages per advance.
- **Risk:** the witness rule assumes GitHub creates dispatched runs in the order it accepts them. That ordering is **not confirmed** (UNKNOWN; not read in any documentation). If GitHub reorders, a slow run (cause A) is wrongly given up and a second run starts. It also helps only when other runs happen. On a quiet repository it adds nothing, and the Task waits as in Option 1.

### Option 3: on `main` behaviour, with the reason made explicit (for comparison only)

**[Reasoning]** Keep the clock but keep the answer's status (B) and re-read the workflow state (E). This removes the false waits for refused and disabled requests. It does not answer the Task's question, because the clock still decides case C. It is listed only to show that pieces P1 and P2 below help whichever way case C is settled.

---

## 4. Recommendation

**[Reasoning]** Adopt **Option 1**, with Option 2's step 1 (the corrected listing and near-match reporting). Do not adopt the witness rule until GitHub documentation confirms that ordering. Reasons:

- Every case where a "never" signal exists (B, E, F, G) gets a definite, named stop at once, instead of a count of two pending reads.
- Every case where an "exists" signal exists (A, D, H) is found without waiting on a clock.
- Case C, where no signal can exist, is not hidden behind a number. It is shown as a wait, and only a person or a real event ends it.

### 4.1 Pieces, and the files each writes

| Piece | What it does | Files it writes |
|---|---|---|
| P0 (no code) | Someone with network access reads GitHub's current documentation for the workflow-dispatch endpoint and for `gh api` HTTP-error output, and records what each returns and the date read (2.1). P1's design depends on this. | a short addendum to this note |
| P1 | `_hosted_post` returns a small structured answer: status class (`ACCEPTED`, `REFUSED` with a closed reason, `NO_ANSWER`) and the run id when GitHub gives one. `_hosted_dispatch` maps it. No body text is kept. | `tools/llmtool/llmtool/remote_test_part3.py`; tests in `tools/llmtool/tests/test_remote_test_hosted.py` |
| P2 | `_hosted_start` acts on P1: run id → `RUN_FOUND`; refused → `ABANDONED` + `HOSTED_DISPATCH_REFUSED`; workflow state re-read while `DISPATCHED`. Advance stops with an Owner notice naming the refusal reason. | `tools/llmtool/llmtool/remote_test_part4.py`, `tools/llmtool/llmtool/task_advance.py`, `tools/llmtool/llmtool/selfdev_test_backend.py` (code sets); tests in `tools/llmtool/tests/test_remote_test_hosted_start.py` and `tools/llmtool/tests/test_hosted_run_in_progress_3662.py` |
| P3 | Corrected listing: `created>=`, `per_page=100`, paging to `_HOSTED_PAGE_LIMIT` with `total_count`, and near matches reported as `HOSTED_RUN_UNTRUSTED_MATCH`. | `tools/llmtool/llmtool/remote_test_part3.py`; tests in `tools/llmtool/tests/test_remote_test_hosted.py` |
| P4 | Remove the 1800-second check. Add `HOSTED_START_UNANSWERED`, recorded once per dispatch and not counted. Add an explicit command that abandons one start. The shape of P4 depends on the Owner's answer in section 5. | `tools/llmtool/llmtool/remote_test_part4.py`, `tools/llmtool/llmtool/task_advance.py`, `tools/llmtool/llmtool/selfdev_test_backend.py`, the CLI module that hosts the command (UNKNOWN which; not read); tests in `tools/llmtool/tests/test_remote_test_hosted_start.py` and `tools/llmtool/tests/test_hosted_run_in_progress_3662.py` |

**[Reasoning]** No new store state is needed. `DISPATCHED → RUN_FOUND` and `DISPATCHED → ABANDONED` already exist, and `test_task_store_dispatches.py` pins them. `task_store.py` was not read, so this is to be checked in P2.

### 4.2 Tests that pin the behaviour on `main` (and which pieces change them)

**[Read]** These tests pin the current behaviour. Each line names the piece that would change it **[Reasoning]**:

- `test_remote_test_hosted_start.py`:
  - `test_run_not_found_young_and_old_abandoned`: 10 minutes → `HOSTED_PENDING`, 30 minutes → `ABANDONED` + `HOSTED_DISPATCH_UNCONFIRMED`. **Changed by P4** (no age, no abandon by time).
  - `test_unconfirmed_dispatch`: an unconfirmed post leaves `DISPATCHED`. **Changed by P2** for the refused case; kept for `NO_ANSWER`.
  - `test_entry_stored_before_the_post`, `test_pending_reuse_with_no_second_post`, `test_run_ambiguous`, `test_run_unreadable`, `test_run_found_moves_dispatched_to_run_found` and `test_records_nothing_else` stay as they are.
- `test_remote_test_hosted.py`:
  - `test_dispatch_unconfirmed_on_post_failure`: exception, `False` and `'UNCONFIRMED'` all give `UNCONFIRMED`. **Changed by P1** (refused separated from no answer).
  - `test_find_run_success_owner_and_ai`: the exact listing path. **Changed by P3**.
  - The filter tests, `test_ambiguous_when_multiple_matches` and `test_unreadable_on_errors` stay. P3 adds near-match cases.
  - `test_exact_dispatch_path_and_body_*` stay. If P0 shows that a body field is needed for the run id, **P1 changes the body**.
- `test_hosted_run_in_progress_3662.py`:
  - `test_unreadable_and_invisible_runs_still_count_and_wait_at_limit`: two pending reads → `WAITING_OWNER`. **Changed by P4** for the invisible case. The unreadable case is decided in P4 as well.
  - `test_found_running_run_uses_own_code_and_advance_keeps_rereading`, `test_repeated_running_reads_stay_inside_outcome_bound_and_completion_records` and `test_completed_run_recorded_as_on_main` stay. They are the model for "recorded once, not counted".
- `test_task_store_dispatches.py`: unchanged. Each piece keeps it passing.

**[Reasoning]** New tests per piece, with GitHub calls injected and synthetic values only (Owner #763 A):

- P1: one test per answer class (accepted with id, accepted without id, refused, no answer).
- P2: refused → `ABANDONED` + no repeat request + Owner notice; workflow state non-`active` while `DISPATCHED` → the existing disabled-workflow stop.
- P3: a run on page 2 is found; a title match with a wrong actor gives `HOSTED_RUN_UNTRUSTED_MATCH`.
- P4: many advances with no run give one `HOSTED_START_UNANSWERED` outcome, no `WAITING_OWNER`, and no second request; the abandon command moves the entry and allows one new request.

---

## 5. The question for the Owner

**[Reasoning]** One question is not technical. It is about what you want to happen, not what can be built.

> When llmtool has asked GitHub to start a test and GitHub's reply was lost, so nobody can know whether the test will ever start: should that Task **wait, shown as waiting, until someone says to give up**, or should it **stop and ask you** after a number of `task advance` calls that you choose?

The first choice keeps no clock and no counter, but a Task can wait for a long time if nobody looks. The second keeps a count, not a clock, but asks you about cases that may still resolve on their own. Everything else in this note can be built either way. Only piece P4 depends on the answer.
