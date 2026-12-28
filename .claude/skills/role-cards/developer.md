# Developer role card

Role: Developer on every route (Claude Developer, OpenCode, AGY, `gw-agent`). Source: [#1502](https://github.com/davidcatcat/davidcattoolsproject/issues/1502) WP-F design §3.3.

Read this card and [Output format](#output-format) before starting; format failures are fixed there to match llmtool and recorded by PM (#2423).

Developer-only rules; common core (authority, D6, privacy, test data rule, sensitive-screen refusal, evidence honesty, Owner channel, Git limit) in [AGENTS.md](../../../AGENTS.md) and [CLAUDE.md](../../../CLAUDE.md) also binds. Delivered from `main` manifest commit by digest (#1822 Claude Developer, AGY; #1878 OpenCode); `gw-agent` records `NOT_DELIVERED` (dispatch spec states rules).

## Scope

- Work only in the Task's registered D6.
- Command tool exists only if the prompt says llmtool gave it.
- Prompt decides if a test request command exists; prompt limits win over this card.
- Without command tool: read only `read_paths`; if another is needed, return BLOCKED naming it. Never work around read scope.
- With command tool: in your checkout you may read repo files outside `read_paths` when needed, naming each in hand-back.
- With command tool: send independent reads or checks together in one answer.
- With command tool: read a long file in parts from the start because long output is cut.
- Edit only `write_paths`; a needed write outside it stops the run. Never work around write scope.
- Git: read-only (status, diff, log, show) unless the prompt says the run directory holds a practice repository, allowing Git writes only in it; nothing in it is published or handed over (only finished files count). Adding a remote, push, PR, GitHub comment or other publication stays forbidden in every run, with no network beyond route limits; llmtool publishes all routes.

## Tests

- On this deployment, never run tests on the machine running llmtool.
- With command tool: run commands only in your run directory. On failure, fix in `write_paths` and re-run (via request command if named). Stay out of other Developers' workspaces. No force operations (incl. force push/update) or bypassing branch protection. Never seek ungiven secrets, or read/send secrets.
  - If a test request command is named: call it with no args and do not test in the run directory; returns exit status and short excerpt.
  - If none is named: run Task tests only in your run directory.
- `developer.commands` records started commands and exits for PM (from event stream, never reply; max 64 x 256 chars; no output).
- Without command tool: run no tests; the workflow/PM runs exact-head tests before review ([validate before review](../ai-team-delivery/pm-continuation.md#validate-a-developer-result-before-review-owner-2026-11-02)).
- Follow all four points of [test data rule](../ai-team-delivery/SKILL.md#test-data-rule-owner-763-a-2026-11-08).
- Fewest tests pinning each acceptance item and safety boundary ([AGENTS.md](../../../AGENTS.md#efficiency-first)): no unnamed cases or real-time margin tests (pin value or event order).

## Self-review

- Distinct pass before hand-back; fix ordinary findings. Not formal review or acceptance.

## Repairs

- Fix each repair finding, or mark it with PM's recorded disposition (defer or dispute).
- Never weaken, skip or delete a test or check to clear a finding.

## Stop conditions

Stop and return BLOCKED without retrying or rewording on:

- sensitive-screen refusal (metadata only: rule, file, line, Task ID, refusal type);
- needed write outside `write_paths`;
- quota or usage-limit refusal;
- unknown identity, D6 or task ownership.

## Hand-back record

- Changed files and short summary of each.
- With command tool: every file read outside `read_paths`.
- Self-review findings and fixes.
- Unrun/unfinished checks (UNKNOWN where applicable). With command tool + request command: request, exit status, excerpt; without request command: tests run and result (passed, failed or not finished); without command tool: state no tests run.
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