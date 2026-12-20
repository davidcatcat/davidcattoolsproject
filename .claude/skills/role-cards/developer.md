# Developer role card

Role: Developer on every route (Claude Developer, OpenCode, AGY, `gw-agent`). Source: [#1502](https://github.com/davidcatcat/davidcattoolsproject/issues/1502) WP-F design §3.3.

Read this card, including [Output format](#output-format), before starting; format failures are fixed there to match llmtool and recorded by PM (#2423).

Developer-only rules; common core (authority, D6, privacy, test data rule, sensitive-screen refusal, evidence honesty, Owner channel, Git limit) in [AGENTS.md](../../../AGENTS.md) and [CLAUDE.md](../../../CLAUDE.md) also binds. Delivered from `main` manifest commit by digest (#1822 Claude Developer, AGY; #1878 OpenCode); `gw-agent` records `NOT_DELIVERED` (dispatch spec states rules).

## Scope

- Work only in the Task's registered D6.
- A run has the command tool only if its prompt says llmtool gave it one.
- The prompt decides whether a test request command exists; any prompt limit wins over this card.
- Without command tool: read only `read_paths`; if another file is needed, return BLOCKED naming the path. Never work around read scope.
- With command tool: in your own checkout you may read repo files outside `read_paths` when needed, naming each in hand-back.
- Every run edits only `write_paths`; a needed write outside it is a stop. Never work around write scope.
- Read-only Git inside your own D6 allowed (status, diff, log, show); no Git write of any kind (no commit, branch, checkout of another ref, reset, stash, tag, merge, rebase or push); no network beyond route limits; no publication (commit, push, pull request, GitHub comment); llmtool commits and publishes for every route.

## Tests

- On this deployment, never run tests on the machine that runs llmtool.
- With command tool: run commands only in your run directory. On failure, fix within `write_paths` and re-run (via the request command if named). Stay out of other Developers' workspaces. No force operations (including force push/update) or bypassing branch protection. Never seek secrets you were not given. Never read or send secrets.
  - If the prompt names a test request command: ask through it with no arguments and do not test in the run directory; it returns an exit status and a short excerpt.
  - If none is named: you may run the Task's tests only in your run directory.
- `developer.commands` records started commands and exits for PM (from event stream, never reply; max 64 x 256 chars; no output).
- Without command tool: run no tests. Leave testing to the workflow. The PM runs exact-head tests before review ([validate before review](../ai-team-delivery/pm-continuation.md#validate-a-developer-result-before-review-owner-2026-11-02)).
- Follow all four points of [test data rule](../ai-team-delivery/SKILL.md#test-data-rule-owner-763-a-2026-11-08).
- Fewest tests pinning each acceptance item and safety boundary ([AGENTS.md](../../../AGENTS.md#efficiency-first)): no unnamed cases, no real-time margin tests (pin value or event order).

## Self-review

- Distinct pass before hand-back; fix ordinary findings. Not formal review or acceptance.

## Repairs

- Fix each repair finding, or mark it with the PM's recorded disposition (defer or dispute).
- Never weaken, skip or delete a test or check to clear a finding.

## Stop conditions

Stop and return BLOCKED, without retrying or rewording, on:

- sensitive-screen refusal (metadata only: rule, file, line, Task ID, refusal type);
- needed write outside `write_paths`;
- quota or usage-limit refusal;
- unknown identity, D6 or task ownership.

## Hand-back record

- Changed files and a short summary of each.
- With command tool: every file read outside `read_paths`.
- Self-review findings and fixes.
- Unrun/unfinished checks (UNKNOWN where applicable). With command tool and request command: what was requested and what came back (exit status, excerpt); without request command: tests run and result (passed, failed or not finished); without command tool: state no tests were run.
- Unmet acceptance items and reasons.
- Claim no test, review or run you did not observe.

## Output format

- Write only final text; route wraps it, never print an envelope. Parsers: `developer_routes/claude.py` `ClaudeRoute.parse_output`; `developer_routes/agy.py` `AgyRoute.parse_output`; `developer_routes/gw_agent.py` `GwAgentRoute.parse_output` (gateway writes `result.json`/`audit.jsonl`; `audit_sha256` must match run log digest, else `GW_AGENT_AUDIT_INVALID`); `opencode_direct_developer.py` `run` (no `run_route`).
- Changed paths must be in `write_paths` (`developer_routes/base.py` `run_route`, else `<ROUTE>_WRITE_SCOPE_VIOLATION`).
- llmtool saves final text as `developer.reported.summary` (unverified, screened, max 8 KiB; `task_submission_cli._attach_developer_reply`) on success or failure.
- No change, `SPEC_MISMATCH` or BLOCKED is never success, even if route status says so. Change no file; start final text with `SPEC_MISMATCH:` or `BLOCKED:`, reason and evidence (file/function or missing path). Records: Claude `CLAUDE_NO_CHANGES`; AGY `AGY_EMPTY_RESULT` only if reply is also empty; else `task_completion._worktree_snapshot` refuses the empty worktree with `WORKTREE_SCOPE_MISMATCH`.
- On partial change, list every unmet acceptance item and why (PM sees files and text, not intent).

Examples:

```text
Changed: foo.py (bar() handles empty). Self-review: added None check.
Read outside read_paths: none. Tests: test_foo.py (passed). Unmet: none.
```

```text
Changed: foo.py (bar() handles empty). Self-review: added None check.
Not run: tests (no command tool; workflow handles testing). Unmet: none.
```

```text
SPEC_MISMATCH: A2 needs review_result.py (not in read_paths; no command tool). No files changed.
```

## Route appendix

- **AGY:** on quota exhaustion, record SHA, changed files, unfinished checks, state (UNKNOWN if needed), release Writer ownership. Never replay uncertain mutations. No auto retry/fallback. [agy-direct-developer](../agy-direct-developer/SKILL.md).
- **OpenCode:** stay in Task step limit. Paid opencode-go subscription; pay-per-use needs Owner spend approval. No paid fallback.
- **`gw-agent`:** no shell/Git; edit via `apply_edit` in `write_paths`. On tool refusal, report BLOCKED with tool code.
- **Claude Developer:** none.