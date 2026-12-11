# Design note: Codex review and Codex Debug on a remote host (#4028)

Status: design note only. It changes no code and decides nothing about dispatch authority: `tools/llmtool/worker-dispatch.json` stays the only source of that authority, and the keys `codex-reviewer` and `codex-debug` keep their meaning.

Source commit: `ca9a43ed0d800b80b7f8ab9d6153a0f73d3baf60` (main at the time of writing). The note was completed on `4f55405130f30a6851362f0e320563b0d04928ce`, the branch commit that added it, and its account of the base was repaired on `b16d72c897cfc7628ffbd1e5cab1000f4434b160`.

Read for this note (and nothing else): `tools/llmtool/llmtool/review_dispatch.py`, `high_debug.py`, `review_classify.py`, `remote_developer_run.py`, `remote_run_dir.py`, `remote_run_process.py`, `remote_run_result.py`, `remote_route_setting.py`, `developer_routes/claude.py`, `opencode_direct_developer.py`, `providers/codex_cli.py`, `providers/cli_lifecycle.py`, `docs/design/a13-2-remote-mode-options.md`, and, in `task_submission_cli.py`, only `run_task_review_prompt` with its `_review_*` line helpers, `_screen_text` and `RESPONSE_LIMIT`. Every statement about current code names its file and function. Anything those files do not show is written as UNKNOWN. In particular, these files are named by the code but were not read: `codex_direct_developer.py`, `task_completion.py`, `review_result.py`, `developer_routes/base.py`, `d6_worktree_lifecycle.py` and `github_identity.py`.

## 1. How a Codex review starts on the Mac today

Entry: `review_dispatch.py` · `dispatch_review`.

1. **Checks before any claim** (`_preflight`):
   - The Reviewer is chosen across model families (`_select_reviewer`).
   - The Task binding is checked (`task_completion.validate_task_binding`).
   - The executor D6 is read (`task_completion.read_d6_registration`). Its `result_sha` is the head. The D6 must be clean, its Git snapshot must equal that head (`REVIEW_PROMPT_EXECUTOR_HEAD_MISMATCH`), and the head must be admitted for the repair chain (`task_submission_cli.result_head_admitted`).
   - The PR is read from GitHub (`task_completion._github_get('pulls/N')`). Its `head.sha` must equal the D6 head (`REVIEW_PROMPT_PR_HEAD_MISMATCH`), and `base.sha` must be a 40-hex commit. `_preflight` returns `(task, executor, head, base_sha, reviewer_key)`.
   - The version must fit the kind (`review_classify.version_fits_kind`; security versions start at `_FIRST_SECURITY_VERSION = 91`).
2. **Rules and claim.**
   - The rule prefix is built from authenticated main (`_review_rules`), and its SHA-256 goes into the claim.
   - A claim keyed by `(pr, head_sha, version)` is written with state `CLAIMED` (`store.compare_and_update`) before any D6 or session exists.
   - A replay finds the prior claim. A `CLAIMED` prior becomes `UNKNOWN` and is never re-run. A `COMPLETED` one is only re-posted.
3. **Reviewer D6.** `_create_d6` runs the helper `d6_worktree_lifecycle.py` (not read here) with `--base-sha head`, so the Reviewer checkout is at the PR head. The base commit is not checked out, but the checkout has Git: `run_task_review_prompt` requires the Reviewer D6's Git snapshot to be at the head, and reads both D6 registrations under one `common_dir`. So Codex can run the `git diff` the prompt names, if the Mac's repository holds the base commit. No read code fetches the base; a missing one is not noticed before the run.
4. **Prompt.** The text is `rules_prefix + _render_review_prompt(...)`. That calls `task_submission_cli.run_task_review_prompt` and takes what it prints; its content is in [§1.1](#11-what-the-codex-review-prompt-says). Before the run, `_preflight` is called again, and a moved head refuses `REVIEW_PROMPT_PR_HEAD_MISMATCH`. The base that second call returns is discarded. The dispatch policy and the quota gate are re-read just before each side effect.
5. **The Codex process.** `_dispatch_codex` → `subprocess.run(_codex_argv(...))`:
   - argv: `codex --no-daemon --ask-for-approval never exec --ignore-user-config --ignore-rules --ephemeral --strict-config --color never --json --model <admitted> -c model_reasoning_effort=<effort> -s read-only --cd <reviewer_root> -`.
   - The prompt goes on stdin, and `cwd` is the Reviewer D6.
   - The environment is `PATH`, `HOME`, `LC_ALL`, `NO_COLOR`, `CODEX_HOME` (when the role names a `config_dir`), passed through `github_identity.ai_github_env`.
   - The timeout is `developer_routes.role_timeout('codex-reviewer')`.
   - **What it may read:** whatever Codex's own `-s read-only` mode allows from `--cd <reviewer_root>`. The read files do not describe those limits (UNKNOWN). Unlike `providers/codex_cli.py` · `CodexCLIProvider._argv`, this argv sets no `:root = deny` permission profile.
6. **How the verdict is taken from the output.** `_parse_codex_review` → `_parse_codex_review_inner`:
   - The stdout must be JSONL within 16 MiB (`_CODEX_REVIEW_STREAM_CEILING`).
   - It must hold exactly one valid `thread.started` `thread_id` and a last `item.completed` `agent_message` text within 1 MiB.
   - That text must be one JSON object with exactly `task_id, run_id, head, verdict, review` (`contract_digest` tolerated).
   - Then `_checked_verdict` applies:
     - `task_id`, `run_id` and `head` must equal the expected values (`VERDICT_BINDING_MISMATCH`).
     - `review_classify.formal_result_word` must give a known word.
     - The review text must start with the exact activity marker and the line `Verdict: … | Version: vN | HEAD: <head>`.
     - It must contain the exact line `LLMTOOL-REVIEW-BINDING v1 task=… run=… contract=… head=…` (security: `LLMTOOL-SECURITY-REVIEW-BINDING v1`).
     - It must pass `review_result._comment_verdict` / `_security_verdict`.
   - Every refusal is one fixed `REVIEW_FAILURE_REASONS` word. Reply text is never stored.
7. **Binding to Task, PR and head.**
   - `dispatch_review` binds the thread id to the Reviewer D6 (`_bind_d6`).
   - The claim becomes `COMPLETED` with `review_result = {task_id, run_id, contract_digest, head, verdict, review_text}` (screened by `task_submission_cli._screen_text`) under compare-and-update on the claim list.
   - The post goes through a caller-owned post receipt (`_reserve_caller_post` / `_ensure_verdict_posted`).
   - A failure turns the claim into `UNKNOWN` with one closed-list reason (`failure_reason`, `bind_failure_reason` or `unknown_reason` from `UNKNOWN_CLAIM_REASONS`).
   - `_unknown_claim_reason` gives `REVIEWER_NOT_STARTED` only for a pre-start code, an `OSError`, or an exception that carries `launch_refusal`.
8. **Seam.** `dispatch_review(codex_runner=...)` already replaces `_dispatch_codex`. It is called with `reviewer_root, prompt, task, head, version, model, effort, config_dir` and must return `{'thread_id', 'review_text', 'verdict'}`. It is not given three things the built-in call has or needs: `base_sha`; `usage_out` (usage is then recorded as `STREAM_USAGE_ABSENT`); and `kind`, without which `_parse_codex_review` would check a security review as a formal one.

The security review by Claude gets the diff as data (`_security_diff_section`: `git diff base...head` from the Reviewer D6, bounded at `_SECURITY_DIFF_MAX = 1.5 MiB`, fenced with a random marker), because that run has no shell. The Codex route gets no diff: `dispatch_review` appends none, and the rendered prompt only names the command (§1.1).

### 1.1 What the Codex review prompt says

All from `task_submission_cli.py` · `run_task_review_prompt`, for a Reviewer D6 registered to `codex-reviewer`. In order:

1. `Review PR #<N> at exact HEAD <head>.`
2. `Scope: git diff <base_sha>...<head>`. `base_sha` is the PR's `base.sha`, read from GitHub in this function. This line is **all** the prompt says about the base: a command to run, not the diff itself. The list of changed files is not given either.
3. Review this scope only; read-only, with no edits, mutating commands, commit, push or publishing.
4. The model family of the author and of the Reviewer, or `UNKNOWN`.
5. Four Codex lines: run no tests (the session is read-only and has no writable temporary directory); a test not run is never by itself a FAIL; do not post to GitHub; end the session and leave no background process.
6. The Task contract, marked as data: goal, numbered acceptance items, and the authorized write paths (`_review_write_paths_line`).
7. When the Task has one, the stored Developer reply, marked unverified (`_review_developer_reply_lines`). When earlier Tasks used the same D6, their contracts and the repair delta (`_review_original_task`).
8. Test evidence: the EC2 receipt for this head (`_review_ec2_line`) and the CI results (`_review_ci_lines`).
9. The FAIL rule, and the form of a `Finding:` line.
10. The exact review-text lines for a PASS and for any other verdict: activity marker, `Verdict: … | Version: vN | HEAD: <head>`, and the binding line. The formal accept line is in the PASS form only.
11. The answer form: one JSON object with exactly `task_id, run_id, head, verdict, review`, with the first three values given. The contract digest is bound only by the binding line.

A security review uses the same text with the marker, accept and binding words replaced and a security focus line inserted (`review_dispatch._render_review_prompt`).

Before printing, the function repeats the head checks: the executor D6, the **local** Reviewer D6 and the PR must all be at the head. It refuses a prompt over `RESPONSE_LIMIT` (5 MiB).

Two consequences for a host:

- **The Mac Reviewer D6 stays.** The prompt cannot be rendered without it, and it supplies the Reviewer's identity.
- **The prompt cannot be used alone.** Line 2 names a Git command, and the host's run directory has no Git metadata (`remote_run_dir.py` · `prepare`). Without the diff, the run would see the head's files and not know what changed.

## 2. How a Codex Debug starts on the Mac today

Entry: `high_debug.py` · `run_high_debug` (with `run_high_debug_with_fallback` above it).

1. **Checks.**
   - Arguments, family and correction counts are checked (`lineage_counts`), and the screen must be cleared (`_require_screen_cleared`).
   - The evidence file is read up to `_EVIDENCE_LIMIT` and screened (`_emitted_sensitive`).
   - Dispatch is checked with `worker_dispatch.evaluate('codex-debug', ...)`, and the model is admitted (`_admit_debug_model`).
   - The executor D6 is read (`task_completion.read_d6_registration`). Its `result_sha` is the head, and the Git snapshot must equal it (`HIGH_DEBUG_HEAD_MISMATCH`).
   - No dispute may be open on the head (`dispute_open_on`), and a FAIL must be recorded at this exact head (`_require_head_fail`).
   - At most 8 entries are allowed (`HIGH_DEBUG_LIMIT`), and the rules come from main (`_debug_rules`).
   - `run_high_debug` itself reads no PR head or base from GitHub. The head is the executor D6 head; for an Issue with no completion it is that D6's current Git head, which may not be on `origin`.
2. **Reservation before any side effect.** A `RESERVED` entry is written (`_reserve_debug`). Then a Debug D6 is created at the head (`_create_d6(base_sha=head)`).
3. **Given.** The prompt is `rules_prefix` plus Task, PR or Issue, family, reason, `Examined SHA: <head>`, the screened evidence text, and the required report sections (`REPORT_SECTIONS`), ending with "Diagnose only; do not edit files." It names no base and no diff. On the Mac the run can look for the change in the Debug D6's Git history; on a host it cannot.
4. **The Codex process.** `_run_codex`:
   - argv: `codex exec --ignore-user-config --ignore-rules -m <model>`, then `-c` settings from `_CODEX_SETTINGS` (live web search, shell environment inherit none, features off), then `PATH` from `codex_direct_developer._command_path(cwd)`, then `-s read-only --json -o <output_path> -`.
   - There is no `--ephemeral`, so session rollouts stay. There is no `--cd`; `cwd` is the Debug D6.
   - The environment comes from `codex_direct_developer._environment(tmpdir)` (not read here: UNKNOWN), plus `CODEX_HOME` when given.
   - stdout is drained into bounded `_CodexEventFacts` (thread id, last usage, login and quota hints).
5. **How the diagnosis is taken.**
   - A non-zero exit is classified by `_codex_failure_code_from_facts`. Only `HIGH_DEBUG_QUOTA_EXHAUSTED` and `HIGH_DEBUG_AUTH_FAILED` (`DEBUG_FALLBACK_CODES`) may switch to the Claude Debug route.
   - The model and effort are read from local rollout files (`_session_observed`, under `CODEX_HOME/sessions`).
   - The report is the file written by `-o <output_path>`.
   - `git status --porcelain` in the Debug D6 must be empty (`HIGH_DEBUG_WROTE_FILES`).
   - The report must pass the size and sensitive screens and the section checks (`_outcome_status`, `_has_report_section`).
6. **Binding.** `store.finalize_high_debug` records `examined_sha=head`, `d6`, `report_sha256`, `rules_sha256` and the usage. Then `record_completion_event(source='HIGH_DEBUG', source_sha=head, ...)` runs, and the record is posted to the PR or Issue (`_post_record`).
7. **Seam.** `run_high_debug(runner=...)` replaces `_run_codex`. It is called as `runner(prompt=, cwd=, output_path=)` and must return an object with `returncode`, `stdout` and `stderr` (and optionally `high_debug_event_facts`). The report is then read from `output_path`.

## 3. Which parts of the remote Developer run fit a read-only run

| Part | Use for review or Debug | Why | Read from |
|---|---|---|---|
| Exact-commit directory | **As is** for the head | Fetches exactly `sha` from `origin` when missing, checks `rev-parse` equals `sha` (`COMMIT_MISMATCH`), writes that commit's tree with no Git metadata into a fresh 0700 directory | `remote_run_dir.py` · `prepare`, host `fetch` / `tree` |
| The same, for the base | **Not as is** | One prepare gives one commit. The sandbox binds one writable run directory and has no second read-only tree. Without Git metadata, the run cannot reach the base from the head tree | `remote_run_dir.py` · `prepare`; `remote_run_process.py` · `_sandbox_plan` |
| Change report | **As is**, used as proof that nothing was written | Reports every entry that differs from the commit, within bounds | `remote_run_dir.py` · `collect` |
| Returned-set screen | **As is** with `write_paths=()` | An empty set is accepted. Any entry is refused (`REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS`), so a run that wrote anything fails | `remote_run_result.py` · `check_returned_set` |
| Apply to D6 | **Not used** | A review or Debug returns no files. With `write_paths=()` nothing reaches it | `remote_developer_run.py` · `_apply_entries_to_d6` |
| Remove | **As is** | Removes only a marked directory made by prepare | `remote_run_dir.py` · `remove` |
| SSH call shape | **As is** | Constant host program; each value validated on both sides; `BatchMode`, no agent or X11 forwarding, `-F /dev/null` unless `ssh_config` | `remote_run_process.py` · `build_remote_runner`; `remote_run_dir.py` · `_call` |
| Sandbox | **Needs a Codex kind** | Binds the run directory writable, plus either a Claude `config_dir` (with `CLAUDE_CONFIG_DIR` and read-only behaviour paths) or an OpenCode sign-in directory. There is no `CODEX_HOME` kind, and `FIXED_HOST_ENV_NAMES` has no `CODEX_HOME`. Network is not unshared (`SANDBOX_FLAGS`), so the CLI can reach its provider | `remote_run_process.py` · `_sandbox_plan`, `SANDBOX_FLAGS`, `FIXED_HOST_ENV_NAMES` |
| Prompt on stdin | **Needs widening** | Only an OpenCode run gets input (`stdin_b64`). Every other run gets `DEVNULL`. Codex reads the prompt from stdin (`-`). The existing bound is `MAX_PROMPT_BYTES` (5 MiB, `_validate_prompt`) | `remote_run_process.py` · `build_remote_runner`, host `_main` |
| argv check | **As is** | `argv[0]` must equal the host entry's executable. `cwd` and `env` of the call are ignored, and the CLI runs with `--chdir` in the run directory. So `--cd <mac path>` must be dropped, as `high_debug._run_codex` already runs without `--cd`. The run directory is not a Git checkout: `providers/codex_cli.py` · `_argv`, which also runs outside one, passes `--skip-git-repo-check`, and the review and Debug argvs do not. The remote argvs should add it; whether Codex refuses without it is for P0 to observe | `remote_run_process.py` · `runner` |
| Output bound | **Needs a parameter** | `max_stdout_bytes` defaults to `developer_routes.base.MAX_STDOUT_BYTES` (value UNKNOWN here). `run_remote_developer` does not pass it, and the review parser accepts up to 16 MiB | `remote_run_process.py` · `build_remote_runner`; `review_dispatch.py` · `_CODEX_REVIEW_STREAM_CEILING` |
| Launch state, launch record, host hold, places | **As is** | `LAUNCHED` / `NOT_LAUNCHED` / `UNCERTAIN` come only from host frames. The exclusive launch record (`LAUNCH_DECISION_EXISTS`), the cancel claim and the host hold until confirmed cleanup or reboot carry over | `remote_run_process.py` · `_launch_state_from_progress`, `_exclusive_create_decision`; `remote_developer_run.py` · `_admit_host_place`, `_attempt_cancel_claim` |
| `run_remote_developer` entry | **Not as is** | `cli` must be `claude` or `opencode` (`REMOTE_ARGUMENT_INVALID`). The host entry has one `executable` and Claude-shaped `config_dirs`. A successful result is "files applied", not "stdout returned" | `remote_developer_run.py` · `run_remote_developer`, `_validate_host_entry` |
| Outcome mapping | **As a pattern** | `remote_outcome` gives ACCEPTED / FAILED / UNAVAILABLE / UNKNOWN from the remote result alone. It is Claude-route code | `developer_routes/claude.py` · `remote_outcome` |
| Route setting | **Not as is** | Reads one file for the Claude Developer route (`.config/llmtool/claude-route.json`) | `remote_route_setting.py` · `read_route_setting`; `developer_routes/claude.py` · `select_claude_route` |
| Path mapping of stream output | **Not needed** | Maps Claude stream-json read paths. The Codex verdict and report hold no paths that llmtool reads | `developer_routes/claude.py` · `map_remote_stream` |
| Text provider `codex-cli` | **Not usable** | Runs in an empty temp directory with no workspace. It is a chat provider, not a review | `providers/codex_cli.py` · `CodexCLIProvider._temporary_directory`, `_argv` |
| CLI lifecycle | **Not used** | Local signal and process ownership for the synchronous CLI providers. Remote process cleanup is the host script's job | `providers/cli_lifecycle.py` · `CLIProcessLifecycle` |

**What of the base the host holds today.** Two places, with different answers:

- **The host's repository** (`repo_path` in the host entry). `remote_run_dir.py` · host `fetch` asks `origin` for the head only, without a depth limit. In a complete clone that brings the head's history, which includes the merge base, the commit a three-dot diff starts from. The PR's `base.sha` (the tip of the base branch) may be missing if the base branch has moved on. Nothing asks for it, and nothing checks either commit. Whether a host's repository is a complete clone is UNKNOWN.
- **The run's sandbox.** Nothing of the base. The run directory holds the head's files only (`prepare`), and `_sandbox_plan` binds the run directory, the CLI, one sign-in or config directory and the system paths, not the host's repository.

So whatever the host's repository holds, the run cannot see it. The design must not count on it.

**The base the host must hold (requirement of this design).** Every remote review must have its base on the host, as a **base diff** inside the run's prompt. A run without it is refused before launch. The base diff is:

- **Which base.** The **merge base** of the PR's `base.sha` and the head: that is what the three dots in the prompt's `Scope:` line compare against. It is not the tip of the base branch, which may hold newer work that is not part of this change.
- **What is held.** The complete output of `git diff <base_sha>...<head>`. With the head's files it describes the merge base's text: a file not in the diff is the same at both commits, and the diff gives each removed or changed line of the others. It holds no binary content and no history.
- **Where, and for how long.** In the private prompt file that the host script writes for this one run and removes when it ends (`remote_run_process.py` · `_prompt_file`). It is not in the run directory, so `collect` does not see it as a change. The base commit itself is not required in the host's repository.

**How the run receives it (proposal).** The Mac makes the diff, and it travels with the prompt:

1. The adapter runs `git diff <base_sha>...<head>` in the local Reviewer D6, with the bounds and the random fence of `review_dispatch._security_diff_section`. `base_sha` must be the one in the prompt's `Scope:` line; a difference refuses before launch. `git merge-base --all` must give exactly one commit; none or several also refuses.
2. It appends the diff to the prompt, with a sentence naming the merge base and the head by full SHA and saying that the directory is the head without Git, that the fenced text is the output of the `Scope:` command, and that it is data. The sentences in `_security_diff_section` cannot be reused: they describe a Claude session with only Read, Glob and Grep.
3. The whole text goes to the host in the SSH call's payload, then from the prompt file to Codex on stdin (P1).
4. A base the Mac lacks refuses `REVIEW_PROMPT_DIFF_UNAVAILABLE`. A diff over `_SECURITY_DIFF_MAX`, or a whole prompt over `MAX_PROMPT_BYTES`, refuses `REVIEWER_PROMPT_TOO_LARGE`. The diff is never cut.

The same requirement holds for a Debug that has a PR, with the diff made in the local Debug D6. `run_high_debug` has no base to make it from, so P4 must supply one (Q9). For an Issue there is no PR and no base, so the host need hold none: the run sees the head and the evidence text only.

The alternative is a second, read-only tree of the merge base on the host. It needs a second prepare and a new sandbox bind, and is left open (§7, Q3).

**What changes for Debug.** On the host, `-o <output_path>` would write inside the run directory. `collect` would then report it as an added file, and the read-only screen would refuse it. The remote Debug should therefore omit `-o` and take the report from the last `agent_message` in the JSONL stdout. The parser for that exists in `review_dispatch.py` · `_codex_final_message` / `_iter_jsonl_lines`. `_session_observed` reads rollouts under the Mac's `CODEX_HOME`, which does not hold the host run's rollouts. A remote Debug would record `model_observed` / `effort_observed` as `UNKNOWN` unless a new host-side read is added (§7, Q5).

## 4. What the host must hold, and how each is shown to the run

| Item | How it reaches the run | What llmtool reads |
|---|---|---|
| Linux, `/usr/bin/bwrap`, `/usr/bin/python3` or `/bin/python3`, a non-root login | The host script refuses otherwise: `HOST_UNSUPPORTED`, `SANDBOX_UNAVAILABLE`, uid 0 refused (`remote_run_process.py` · host `_main`). The SSH user `root` is refused (`_validate_user`) | Fixed refusal words only |
| The Codex CLI | Host entry `executable` (absolute path). The sandbox ro-binds only the resolved executable file plus `SANDBOX_SYSTEM_PATHS` (`_sandbox_plan`), so a CLI that loads files outside those paths will not start. Whether the Codex CLI installed on a host meets this is UNKNOWN; package P0 checks it | `stat` of the path on the host only |
| The Codex sign-in | A host directory named by path in the host entry, bound into the sandbox, with `CODEX_HOME` set to the bound path (new; modelled on the OpenCode bind at a fixed sandbox path in `_sandbox_plan` and `SANDBOX_OPENCODE_SIGNIN_DIR`) | **Nothing.** The Mac sends only the path string. The host script only `lstat`s and `realpath`s the directory and refuses binds that expose the login home or `~/.ssh` (`_exposes_protected`). No file in it is opened, copied, logged or returned. The returned set comes only from the run directory (`remote_run_dir.collect`), which never contains the sign-in directory (`_sandbox_plan` refuses overlap). The sign-in is placed on the host by its user, outside llmtool |
| The commit under review | `remote_run_dir.prepare(sha=head)`, which fetches by exact SHA from the host repository's `origin` | The prepare answer `{directory, commit}`. The commit must equal `head` (`prepare` checks `value['commit'] != sha`) |
| The base of that commit: the **merge base** of the PR's `base.sha` and the head. **Required** for every review and for a Debug of a PR; a Debug of an Issue has none | The host must hold it as the complete, fenced base diff (`git diff <base_sha>...<head>`) in the run's private prompt file, next to the head's files in the run directory (§3). Codex gets it on stdin with the rest of the prompt. A run without it is refused before launch. The base commit in the host's repository is neither needed nor relied on: the sandbox does not show that repository to the run | Nothing on the host. The Mac makes the diff, from the local Reviewer D6 (for a Debug: the local Debug D6), and checks it before launch: the `base_sha` of the `Scope:` line, one merge base, not empty, within the bounds |
| Prompt | On the CLI's stdin through a private host file (`_prompt_file`), widened from OpenCode to Codex | — |

The remote environment is only `FIXED_HOST_ENV_NAMES` plus the CLI's own variables (`remote_run_process.py` · host `_main`). The Mac's `github_identity.ai_github_env` result therefore never reaches the host. The remote Codex run gets no GitHub identity. Posting stays on the Mac (`_reserve_caller_post`, `_post_record`).

Which files inside a Codex home steer the CLI's behaviour, and should be bound read-only like `SANDBOX_CONFIG_BEHAVIOUR_PATHS`, is UNKNOWN from the read files. The argv already passes `--ignore-user-config --ignore-rules` (`review_dispatch._codex_argv`, `high_debug._run_codex`). See §7, Q7.

## 5. Ways a remote review could give a wrong or unbound verdict

| Risk | What exists | What the design adds |
|---|---|---|
| **A commit other than the PR head** | `_preflight` before the claim and again just before the run (`REVIEW_PROMPT_PR_HEAD_MISMATCH`). `prepare` fetches by exact SHA and checks `COMMIT_MISMATCH`. `_checked_verdict` requires `head` in the JSON, the status line and the binding line. The claim is keyed by `(pr, head_sha, version)` | Pass the same `head` value into `prepare` and into the parser. Refuse when `prepare`'s `commit` is not `head`. Fold the prepared head into the binding the adapter returns, so a verdict is never stored for another tree. A commit `origin` cannot serve ends `COMMIT_UNAVAILABLE` (never a review of a nearby commit). Whether the host `origin` serves fork PR heads is UNKNOWN; it fails closed |
| **The wrong change, or none** (right head, but a different base or no diff) | The prompt names the scope as a Git command only (`run_task_review_prompt`), which cannot run on the host. The base is read from GitHub separately in `_preflight` and in `run_task_review_prompt`, and no verdict check names it: `_checked_verdict` binds the head only | The diff is made from the `base_sha` of the prompt's `Scope:` line, or the run is refused before launch. A missing, empty or too large diff also refuses (§3). No run starts with a `Scope:` line and no diff |
| **A cut-off answer** | The host frames end only with `X <code>` as the last frame. A stream cut mid-frame, or anything after `X`, is `REMOTE_CONNECTION_LOST` (`_parse_framed_output`). Overflow is the `L stdout` frame → `REMOTE_OUTPUT_TOO_LARGE`, never a partial stdout. The JSONL parser needs a whole final `agent_message` and a thread id (`NO_FINAL_MESSAGE`, `OUTPUT_NOT_JSONL`). An exit report after the caller's limit is a timeout (`runner`, `completion_deadline`) | Set `max_stdout_bytes` to the parser's 16 MiB ceiling, so a stream the parser would accept is never cut by a smaller host bound. Hand the parser only a complete `X 0` stdout; a non-zero `X` follows the existing non-zero path |
| **A lost connection** | `REMOTE_CONNECTION_FAILED` / `REMOTE_CONNECTION_LOST` with `result_known: False`. Cleanup unknown → host hold (`run_remote_developer`, `_persist_host_hold`) until confirmed termination or reboot (`_HOST_HOLD_CHECK_SCRIPT`) | Map to claim `UNKNOWN`. Use `REVIEWER_NOT_STARTED` (via `launch_refusal`) **only** when the result's `launch_state` is `NOT_LAUNCHED`; `UNCERTAIN` gives `CAUSE_NOT_ESTABLISHED`. The adapter must also let no `OSError` escape: the remote runner raises Python's `TimeoutError`, which is an `OSError`, and `_unknown_claim_reason` reads any `OSError` as "not started" (as `run_high_debug` does for the usage reason). For Debug, never map a remote failure to `DEBUG_FALLBACK_CODES`. Only the CLI's own stderr or `error` events (which arrive through `E` frames) may say quota or login |
| **A run that may have started twice** | The review claim (`CLAIMED` → `UNKNOWN` on replay, never re-run) and the Debug reservation (`RESERVED` before any D6) allow one attempt per identity. On the host, the launch record is created exclusively per run directory (`LAUNCH_DECISION_EXISTS`), with the cancel claim (`_attempt_cancel_claim`) and place locks and holds (`_admit_host_place`) | No automatic retry inside the adapter. A remote result of `UNCERTAIN` stays `UNKNOWN` and holds the host place. A second attempt needs a new review version or a new Debug entry, by the existing rules. A stray first run cannot post: it has no GitHub identity, and only the Mac stores and posts |
| **A run that wrote files** | Locally: `HIGH_DEBUG_WROTE_FILES` (Debug) and a clean D6 check (review preflight is on the executor D6 only) | `collect` + `check_returned_set(..., write_paths=())`: any changed entry refuses with a new fixed code (for example `REMOTE_READONLY_WROTE_FILES`), and no verdict or report is kept. `-s read-only` stays in the argv; the outer check does not replace it |

## 6. Packages in build order

No package writes a rule file (`AGENTS.md`, `CLAUDE.md`, `.claude/skills/`, `tools/llmtool/worker-dispatch.json`). Test file names below follow no checked pattern (the test tree was not read), so they are marked as proposed.

- **P0: host readiness check (Codex).** A read-only host check over SSH, using the `_run_host_check_script` pattern in `remote_developer_run.py`. It reports fixed words only:
  - Linux, bwrap and python present;
  - the Codex executable resolves under a system path;
  - the named Codex home directory exists and is not under `~/.ssh`;
  - a sandbox probe with that bind passes;
  - Codex starts in a directory that is not a Git checkout (the `--skip-git-repo-check` point in §3).

  It reads no file contents. Files: `tools/llmtool/llmtool/remote_codex_check.py` (new), its test (proposed). Rule files: no.
- **P1: Codex sandbox kind.** `build_remote_runner` takes `codex_home` (exclusive with `config_dir` and the OpenCode inputs). It binds the directory at a fixed sandbox path, sets `CODEX_HOME`, and gives the prompt on stdin through `_prompt_file`. `max_stdout_bytes` is passed through. Files: `tools/llmtool/llmtool/remote_run_process.py`, its test (proposed). Rule files: no.
- **P2: read-only remote run.** A new entry in `remote_developer_run.py` (for example `run_remote_readonly`):
  - prepare(head), run, then `collect` with `write_paths=()`;
  - a changed entry refuses `REMOTE_READONLY_WROTE_FILES`;
  - returns the runner's stdout and stderr and the same `launch_state` / removal / cleanup fields;
  - the host entry gains optional `codex_executable` and `codex_homes` (account → path), validated in `_validate_host_entry` and accepted by `remote_route_setting.py`.

  Files: `remote_developer_run.py`, `remote_route_setting.py`, tests (proposed). Rule files: no.
- **P3: remote Codex Reviewer adapter.** A `codex_runner` for `dispatch_review`:
  - builds the `_codex_argv` arguments without `--cd`;
  - appends the required base diff of §3, or refuses before launch (the Git call and bounds split out of `_security_diff_section`, with Codex wording);
  - runs P2 and parses with `_parse_codex_review`;
  - maps the remote outcome to claim reasons as in §5.

  `dispatch_review` must pass `base_sha`, `kind` and `usage_out` to `codex_runner`. Files: `tools/llmtool/llmtool/review_dispatch.py`, a new `remote_codex_review.py`, tests (proposed). Rule files: no.
- **P4: remote Codex Debug adapter.** A `runner` for `run_high_debug`:
  - argv as in `_run_codex`, without `-o` and without the Mac's command `PATH` setting;
  - for a PR, appends the same diff section as P3 (base: Q9);
  - runs P2, takes the last `agent_message` from stdout and writes it to the local `output_path`;
  - returns `returncode` / `stdout` / `stderr`;
  - `model_observed` / `effort_observed` stay `UNKNOWN` unless Q5 rules otherwise;
  - a remote outcome other than a completed run is `HIGH_DEBUG_RUN_FAILED` with a cause, never a fallback code.

  Files: `tools/llmtool/llmtool/high_debug.py`, a new `remote_codex_debug.py`, tests (proposed). Rule files: no.
- **P5: selection setting.** A user setting, like `claude-route.json`, that chooses the Mac or one host entry for `codex-reviewer` and `codex-debug`, read through `remote_route_setting.read_route_setting`. A refusal never falls back to the Mac. Files: `remote_route_setting.py`, the callers in `review_dispatch.py` and `high_debug.py`, tests (proposed). Rule files: no. Whether it is one file or one per role is Q8.

## 7. Open questions

For the Owner:

- **Q1.** Does a Codex review or Debug on a host run under the existing `codex-reviewer` / `codex-debug` keys in `worker-dispatch.json`, or does a remote place need its own entry? This note assumes no change.
- **Q2.** On which host and account may the Codex sign-in be held, and may it share a host with the Claude and OpenCode sign-ins of the Developer runs?
- **Q6.** Does a remote run that the host proves `NOT_LAUNCHED` use up the review version or the Debug entry (8 at most)?

For the Advisor:

- **Q3.** Base delivery: a fenced diff in the prompt (bounded, refused when too large; this note's proposal) or a second read-only tree of the merge base on the host?
- **Q4.** Does Codex's own `-s read-only` sandbox work inside the bwrap user namespace? If it does not, the run must refuse. Dropping `-s read-only` would weaken a check and is out of scope. P0 should observe this.
- **Q5.** For a remote Debug, is `model_observed = UNKNOWN` acceptable, or should a bounded host-side read of the rollout metadata be added?
- **Q7.** Which paths inside a Codex home must be read-only in the sandbox, in the way `SANDBOX_CONFIG_BEHAVIOUR_PATHS` protects a Claude config directory?
- **Q8.** One setting file for both roles, or one per role? And may review and Debug runs share host places with Developer runs (`places`, `_admit_host_place`)?
- **Q9.** For a remote Debug of a PR, which base makes the diff? `run_high_debug` reads none today. This note suggests the PR's `base.sha` from GitHub, as a review uses.
