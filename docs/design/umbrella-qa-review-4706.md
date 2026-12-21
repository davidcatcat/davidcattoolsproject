# Umbrella QA review on `main` (#4706)

Status: design note, no code change. Source revision read: `1a455e06467bde1176895fc0f4b01c38680546a5`.
Scope: issue #4706. On 2026-12-12 the Owner decided (#4139, `tools/llmtool/WORKFLOW.md`) that formal review does not run on every PR; instead, a QA review runs once per umbrella Issue before an integrated delivery stage. The first umbrella QA (issue #4597, 2026-12-21) ran as a read-only PM sub-agent applying `.claude/skills/qa-validation/SKILL.md` on `main` and posted a matrix as a PM record, making it Claude-family QA of work written by several families.

Code references name a file and a function, with no line anchors. Values this note cannot settle from the code it read are marked `UNKNOWN`.

## 1. What binds a formal or security review on `main` and why none fits an Issue plus a `main` SHA

The current review pipeline in `tools/llmtool/llmtool/review_classify.py`, `tools/llmtool/llmtool/review_dispatch.py`, `tools/llmtool/llmtool/review_result.py`, `tools/llmtool/llmtool/task_store.py`, and `tools/llmtool/llmtool/task_submission_cli.py` is built around a single Task, its Executor D6 worktree, and its pull request head. Five bindings prevent reusing it directly for an umbrella Issue and a `main` SHA:

1. **Closed review item kinds (`tools/llmtool/llmtool/review_classify.py`).**
   `classify_item_kind` and `classify_review_kind` recognize only `'formal'`, `'security'`, and `'ruling'`, returning `'unknown'` for anything else. `valid_recorded_kind` and `classify_kind_word` accept only `'formal'` and `'security'`, and `version_fits_kind` partitions versions into formal (`1..90`) and security (`91..9999`). `is_known`, `eligible_to_count`, and `eligible_to_pass` all reject `'unknown'`. Both `review_dispatch.dispatch_review` and `review_result.record_review_result` refuse any other kind with `REVIEW_KIND_UNSUPPORTED`.

2. **Task, contract, and Executor D6 binding (`tools/llmtool/llmtool/review_dispatch.py`, `tools/llmtool/llmtool/task_store.py`, `tools/llmtool/llmtool/task_submission_cli.py`).**
   `review_dispatch._preflight` requires a `TaskStore` record with a valid `task_binding` (`task_completion.validate_task_binding` checking `task_id`, `run_id`, and `contract_digest`), a `completion` block naming `executor_task_id` and `common_dir`, and a clean Executor D6 registration (`task_completion.read_d6_registration`, `task_completion.collect_git_snapshot`, and `task_submission_cli.result_head_admitted`). `task_submission_cli.run_task_review_prompt` (invoked by `review_dispatch._render_review_prompt`) additionally requires `pm_assignment` (`goal`, `acceptance`, `route`, `risk`), both Executor and Reviewer D6 registrations at the same `expected_head`, and optional sibling Tasks on that D6 (`_review_original_task`). While `task_store._validate` allows an optional integer `issue` field on a Task, an umbrella Issue has no single `TaskStore` record, no `run_id`, no `contract_digest`, and no single `executor_task` D6 worktree.

3. **Pull request and `base...head` diff binding (`tools/llmtool/llmtool/review_dispatch.py`, `tools/llmtool/llmtool/task_submission_cli.py`).**
   `review_dispatch._preflight` fetches `pulls/{pr_number}` from GitHub and requires `pull['number'] == pr_number`, `pull['head']['sha'] == head`, and a 40-hex `pull['base']['sha']`. `task_submission_cli.run_task_review_prompt` (and `review_dispatch._security_diff_section`) scopes the review to `git diff {base_sha}...{expected_head}` and attaches EC2 remote-test receipts (`_review_ec2_line`) and commit check-runs (`_review_ci_lines`) for that head. `review_dispatch.dispatch_review` posts the verdict to `issues/{pr_number}/comments` (`_create_issue_comment`, `_list_issue_comments`). An umbrella QA on `main` targets an Issue and a `main` SHA, not a PR or a `base...head` diff.

4. **Claim storage and uniqueness (`tools/llmtool/llmtool/task_store.py`, `tools/llmtool/llmtool/review_dispatch.py`).**
   `review_dispatch.dispatch_review` persists each claim in `task['review_dispatch_claim']`. `task_store._validate` requires every claim to carry `executor_task`, `pr` (`1..999999999`), `head_sha`, `version`, `state`, `reviewer_task`, `native_session_id`, `account_mode`, `claimed_at`, and `updated_at`, enforces `(pr, head_sha, version)` uniqueness per Task, and checks that `review_result` matches the Task's `task_id`, `run_id`, `contract_digest`, and `head`. There is no Issue-level claim store.

5. **Verdict marker, binding line, and single-Task family separation (`tools/llmtool/llmtool/review_dispatch.py`, `tools/llmtool/llmtool/review_result.py`, `tools/llmtool/llmtool/task_store.py`).**
   `review_dispatch._checked_verdict`, `review_dispatch._parse_agy_review`, `review_result._comment_verdict`, `review_result._security_verdict`, and `task_store._claude_formal_text_outcome` require:
   - a marker line (`<!-- activity: type=review_verdict actor=<Codex|Claude|AGY> target=PM status=<PASS|FIX> -->`, or `type=security_review_verdict`);
   - a status line (`Verdict: <PASS|FAIL> | Version: v<N> | HEAD: <40-hex>`);
   - an accept line (`FORMAL SECURITY/FUNCTIONAL/QA ACCEPT` or `SECURITY ACCEPT`);
   - a binding line (`LLMTOOL-REVIEW-BINDING v1 task=<task_id> run=<run_id> contract=<contract_digest> head=<head>`, or `LLMTOOL-SECURITY-REVIEW-BINDING v1`).
   For family separation, `review_dispatch._select_reviewer`, `review_result._comment_verdict`, and `review_result._security_verdict` call `task_completion._head_writer_families(task, store)` to inspect that single Task's writers. An umbrella on `main` spans multiple PRs and Tasks, not one Task's `developer` record.

6. **Read-only code review vs. product QA (`.claude/skills/qa-validation/SKILL.md`, `tools/llmtool/llmtool/review_dispatch.py`, `tools/llmtool/llmtool/task_submission_cli.py`).**
   `.claude/skills/qa-validation/SKILL.md` defines QA as exercising public CLI/API/UI seams and recording commands, inputs, outputs, and status, not another source-code review. By contrast, `task_submission_cli.run_task_review_prompt` instructs Reviewers not to run tests, and the Reviewer routes run restricted (`review_dispatch._dispatch_codex` with `-s read-only`, `review_dispatch._dispatch_agy` with `--sandbox --mode plan`, `review_dispatch._dispatch_claude_foreground` with `--restricted --tools Read,Glob,Grep`). Whether those sandboxes can run public CLI/API seams for live QA (especially `claude-reviewer`, which has no shell tool) is `UNKNOWN` from the read code.

## 2. Options

### Option A: A `qa` review kind bound to an Issue and a `main` SHA, dispatched through existing Reviewer routes, with its verdict recorded on the Issue

- **Design.** Add `KIND_QA = 'qa'` to `tools/llmtool/llmtool/review_classify.py` and a dedicated QA marker and binding format (for example `type=qa_review_verdict` and `LLMTOOL-QA-REVIEW-BINDING v1 issue=<N> head=<main_sha>`) in `tools/llmtool/llmtool/review_result.py` and `tools/llmtool/llmtool/review_dispatch.py`. Add an Issue-targeted dispatch function (for example `dispatch_qa_review`) that checks `tools/llmtool/worker-dispatch.json` (`_policy`) and `worker_availability.fresh_quota_fail`, creates a read-only Reviewer D6 at the `main` SHA (`_create_d6`), builds a QA prompt from `.claude/skills/qa-validation/SKILL.md`, the umbrella Issue's scope, and main-pinned rules (`_review_rules`), runs the chosen Reviewer route (`codex-reviewer`, `claude-reviewer`, or `agy-reviewer`), screens the reply (`_screen_text`), stores the claim/result, and posts the verdict comment on `issues/{issue_number}/comments`.
- **Cost effect.** One Reviewer CLI run and one D6 worktree lifecycle per umbrella Issue, with no dummy PR or EC2/PR CI round-trip. Implementation requires new code in `review_classify.py`, `review_dispatch.py`, `review_result.py`, `task_store.py` (or a new QA store module), and `task_submission_cli.py` (plus `task_advance.py` if gated there; `task_advance.py` impact is `UNKNOWN`).
- **Safety effect.** Preserves `worker-dispatch.json` authorization, quota holds, main-pinned rule cards (`rules_sha256`), read-only D6 isolation at the exact `main` SHA, `_screen_text` sensitive-content screening before storage or posting, and cryptographic/string binding of `(issue, main_sha, version)` on the Issue comment. Gap: `claude-reviewer` has only `Read,Glob,Grep` (`_claude_security_argv`), and `codex-reviewer`/`agy-reviewer` run in read-only sandboxes, so live command execution under `.claude/skills/qa-validation/SKILL.md` may be restricted (`UNKNOWN`). Multi-family author aggregation across the umbrella's PRs/Tasks must also be supplied or computed outside a single Task.

### Option B: A QA Task record created per umbrella Issue and reviewed through the existing per-Task path

- **Design.** Create a `TaskStore` record for the umbrella Issue (recording `issue` and `pm_assignment`) and route it through `review_dispatch.dispatch_review`, `task_submission_cli.run_task_review_prompt`, and `review_result.record_review_result`. Because those functions require `pr`, `executor_task`, `task_binding`, and a `base...head` PR diff, this option either requires creating a dummy/empty PR for the umbrella or relaxing `_preflight`, `run_task_review_prompt`, and `task_store._validate` to accept `pr=None` and `executor_task=None`.
- **Cost effect.** With dummy PRs, every umbrella QA incurs synthetic PR creation and CI noise. With relaxed invariants, the code changes span `task_store.py`, `review_dispatch.py`, `review_result.py`, and `task_submission_cli.py`—comparable in size to Option A while still running one Reviewer session per umbrella Issue.
- **Safety effect.** Weakening `task_store._validate`, `review_dispatch._preflight`, or `task_submission_cli.run_task_review_prompt` to accept missing `pr` or `executor_task` risks eroding fail-closed invariants for ordinary code-change Tasks. Furthermore, `task_completion._head_writer_families` on a synthetic QA Task would see only the QA Task's `developer` (or none), not the model families that wrote the PRs in the umbrella, so cross-family separation would be bypassed unless separate umbrella-family logic were added. Same read-only sandbox limitation as Option A.

### Option C: Keep the PM sub-agent workaround and only record the family limitation

- **Design.** Continue running umbrella QA as a read-only PM sub-agent applying `.claude/skills/qa-validation/SKILL.md` on `main` (as done for issue #4597 on 2026-12-21), posting the QA matrix as a PM comment on the umbrella Issue, and recording that it is Claude-family QA of multi-family work.
- **Cost effect.** Zero implementation cost and no changes to llmtool. Runtime cost is one PM sub-agent invocation per umbrella Issue, with no `review_dispatch_claim` or token usage recorded in `TaskStore`.
- **Safety effect.** Does not enforce cross-family separation when the umbrella includes Claude-authored changes, bypasses `worker-dispatch.json` Reviewer gating, has no `rules_sha256` main-pinned card delivery receipt, has no machine-checked `(issue, main_sha)` verdict binding in `review_result.py`, and provides no durable store state for an automated delivery gate to verify before integration.

## 3. Choosing the Reviewer family when the umbrella holds work of several families

In `tools/llmtool/worker-dispatch.json`, the three `ALLOWED` Reviewer routes belong to only two model families (`review_dispatch._REVIEWER_FAMILIES`):
- `codex-reviewer` (`codex` family);
- `claude-reviewer` (`claude` family);
- `agy-reviewer` (`claude` family, explicit selection only).

In the existing code (`review_dispatch._select_reviewer`, `review_dispatch._formal_candidate`), `task_completion._head_writer_families` returns the set of writer families for a Task, and `reviewer_families.reviewer_allowed_for_families` rejects any Reviewer whose family is in that set (refusing `REVIEWER_SAME_FAMILY` when no cross-family route exists, unless `single_ai_mode` allows it).

An umbrella Issue routinely combines PRs written by both `claude-developer` (`claude` family) and `codex-developer` (`codex` family), alongside `agy`, `opencode-developer`, or `gw-agent`. When both `claude` and `codex` appear in the umbrella's authoring families, **no** existing Reviewer route in `worker-dispatch.json` is outside all authoring families. Neither the read code (`review_classify.py`, `review_dispatch.py`, `review_result.py`, `task_store.py`, `task_submission_cli.py`) nor `tools/llmtool/WORKFLOW.md` settles how to choose the QA Reviewer family in that case.

**Owner question (unresolved by code and rules):** When an umbrella Issue holds work from both `claude` and `codex` families, how should the QA Reviewer family be chosen—for example, defaulting to `codex-reviewer` (or `claude-reviewer`) with an explicit same-family/multi-family label, choosing the minority/unrepresented family, splitting QA by authoring family, or adding a third-family Reviewer route?

## 4. Recommendation and implied later code pieces

**Recommendation:** Pursue **Option A** (a `qa` review kind bound to an Issue and a `main` SHA, dispatched through existing Reviewer routes, with its verdict recorded on the Issue), while keeping **Option C** as the temporary documented workaround until the Owner settles the multi-family Reviewer question (Section 3) and the read-only vs. command-execution scope for QA Reviewers. Option A avoids weakening per-Task/PR invariants in `TaskStore` (Option B's main risk) and closes the governance, binding, and dispatch-gate gaps of Option C.

If Option A is approved, it implies the following later code pieces:

1. **Piece 1: `qa` review kind and verdict/binding classifier.**
   - Files to write: `tools/llmtool/llmtool/review_classify.py`, `tools/llmtool/llmtool/review_result.py`, and their unit test files (`UNKNOWN` exact test paths).
   - Scope: add `KIND_QA = 'qa'`, `PLACE_STORED_QA_RESULT`, and parser/classifier support for `type=qa_review_verdict` and `LLMTOOL-QA-REVIEW-BINDING v1 issue=<N> head=<main_sha>`.

2. **Piece 2: Umbrella QA claim storage.**
   - Files to write: `tools/llmtool/llmtool/task_store.py` (or a new QA store module under `tools/llmtool/llmtool/`), plus its test file (`UNKNOWN`).
   - Scope: persist `(issue, main_sha, version)` QA claims (`CLAIMED`, `DISPATCHED`, `COMPLETED`, `UNKNOWN`), `rules_sha256`, `reviewer`, `reviewer_task`, `native_session_id`, usage fields, and screened `review_result` without requiring `pr` or `executor_task`.

3. **Piece 3: Issue + `main` SHA QA dispatch and prompt builder.**
   - Files to write: `tools/llmtool/llmtool/review_dispatch.py`, `tools/llmtool/llmtool/task_submission_cli.py`, and their test files (`UNKNOWN`).
   - Scope: add `dispatch_qa_review` and QA prompt rendering combining `.claude/skills/qa-validation/SKILL.md`, umbrella Issue metadata, `_review_rules`, `worker-dispatch.json` / `worker_availability` gating, read-only D6 creation at `main` SHA, `_screen_text` screening, and posting the verdict to `issues/{issue_number}/comments`.

4. **Piece 4: Delivery-stage gate integration (follow-up, if required).**
   - Files to write: `tools/llmtool/llmtool/task_advance.py` (or the delivery-stage CLI handler; exact files and functions `UNKNOWN` as `task_advance.py` was not in `read_paths`).

## 5. `UNKNOWN` summary

- Exact functions and gate logic in unread modules (`task_advance.py`, `reviewer_families.py`, `single_ai_mode.py`, `same_family_verdict.py`, `task_completion.py`, `formal_review_setting.py`).
- Whether `codex-reviewer` (`-s read-only`), `agy-reviewer` (`--sandbox --mode plan`), and `claude-reviewer` (`--tools Read,Glob,Grep`) can execute the public CLI/API seams required by `.claude/skills/qa-validation/SKILL.md` for live QA, or whether QA Reviewers would need a bounded command capability or be limited to static/log verification.
- How the QA Reviewer family should be chosen when an umbrella Issue contains work from both `claude` and `codex` families (Owner question in Section 3).
- Exact test module paths for the later code pieces in Section 4.
