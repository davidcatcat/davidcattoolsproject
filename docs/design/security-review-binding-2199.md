# #2199 Security review binding: design

Status: design only (docs). No code changes in this PR. As of the PM record
(2026-11-19): PR 1, #2247 (the design PR for this note, §4), is merged on
main; PR 2, PR 3 and PR 4 are not merged.
Source commit read: `0f1014f2` (`main`). Line numbers below are at that commit.
Repair 1 re-read the four modules at `1639658e`, a docs-only commit on top of
`0f1014f2`, so the line numbers are unchanged. Repair 2 re-read the cited lines
at `2d960ec1` (`task_advance.py:1180`, `:1482`–`:1724`, `:3516`;
`review_dispatch.py:1256`, `:1329`; `review_result.py:261`, `:399`;
`review_repair.py:177`, `:895`). They match, so the line numbers still hold.
Repair 3 (after formal review v4 F1) read `merge_train_ops.py` and
`tools/llmtool/sensitive-paths.json` at `b4bcb11e` for the first time, and
re-checked the `task_advance.py` definitions cited below (`:423`, `:499`,
`:572`, `:1180`, `:1291`, `:1482`, `:1639`, `:2385`, `:2620`, `:2736`, `:2801`,
`:2887`, `:3118`) at that commit. They match.
The D3 replan (root `4159a550`, after child #2211 stalled) re-read the six
files at `e2f2fc23`: `merge_train_ops.py` in full, `review_dispatch.py:1207`–
`:1344`, `task_advance.py:499`–`:572`, `:1180`–`:1224` and `:1600`–`:1659`, and
`sensitive-paths.json`. They match the citations below, with one correction:
the claim append at `review_dispatch.py:1329` expects the `record_sha256` of
the Task read at `:1218`, the first line of `dispatch_review`. It does not
re-read the Task just before the append (§2.5, §3.3). §7 maps the review
findings to the sections that resolve them.
Repair 1 of the replan (after formal review v2 of PR #2220) re-read
`merge_train_ops.py:31`, `:171`–`:191` and `:359`, and `task_advance.py:1291`–
`:1302`, at `a1544611`. They match. That repair moves train admission to the
modules that review reports run it (§2.6, §3.6) and gives a sensitive-path
matcher exception one classification throughout (§3.4, §3.6).

Read scope: `review_dispatch.py`, `review_result.py`, `review_repair.py`,
`task_advance.py`, `merge_train_ops.py` and `tools/llmtool/sensitive-paths.json`
only. Some facts below come from formal reviews v2 and v3 of PR #2205 and the
debug report on v3. They were **not read in this Task**: `AGENTS.md:113`,
`sensitive_paths.py`, `merge_train.py`, `merge_train_build.py` and
`merge_train_eligibility.py` (train build and admission; reported by review
v2 of PR #2220), `task_completion.py` (`:2215`, `:2681`), `task_store.py` and
`task_submission_cli._dispute_fail_verdict`. Each one is marked "(reported, not
read)" or "(not read)". The PR that changes such a file must add it to its read
and write paths and confirm the reported behaviour before relying on it.

## 1. Problem

The Codex security review is outside TaskStore. Its verdict exists only as a PR
comment posted by the PM helper `codex-sec-review-claude.sh`. As a result:

- A security FAIL creates no `REVIEWER` completion event. `llmtool task repair`
  therefore refuses `REVIEW_FAIL_EVENT_MISSING`, so the FAIL cannot drive a
  bounded repair (PRs #2194 and #2197).
- The merge decision cannot see the security verdict. Any "security PASS" gate
  that exists is a PM convention that reads a comment. Anyone who can post a
  comment of the right shape can forge it (#2202, Codex v91, CWE-345,
  insufficient verification of data authenticity).

Goal: make the security review a TaskStore-bound review like the formal review.
A security FAIL becomes a bound `REVIEW_FAIL` event that drives repair and
blocks merge. Only a bound security PASS at the same head clears it. No GitHub
comment text alone resolves anything.

## 2. Current flow (as read)

### 2.1 Security review today

- The PM runs `codex-sec-review-claude.sh`, which posts a comment. This design
  did not read the helper; it is outside this Task's read scope. Its path,
  prompt and comment shape are UNKNOWN here.
- None of the four modules below creates a claim, an event or a receipt for a
  security review. By convention the comments use version labels from v91 up
  (for example "Security v91 F1" in `review_dispatch.py:428` and "security v92"
  in `review_result.py:191`). No code reserves that range.

### 2.2 Formal review dispatch: `tools/llmtool/llmtool/review_dispatch.py`

- `dispatch_review` (`:1207`) is the single entry point. It does the following
  in order:
  - `_preflight` (`:222`) runs first. It calls `_select_reviewer` (`:169`), which
    enforces family separation and the `worker_dispatch` policy, and checks that
    the Task binding, executor D6 head, PR head and version (1–9999) all match.
  - A claim is keyed by `(pr, head_sha, version)`. A COMPLETED prior claim is
    replayed through `_ensure_verdict_posted` (`:1077`). A version that was
    already used on another head is refused `REVIEW_DISPATCH_VERSION_USED`
    (`:1263`).
  - `_review_rules` (`:109`) builds the rule-card prefix from authenticated
    `main`. The claim records `rules_sha256`.
  - The new claim is written to `review_dispatch_claim` with `state=CLAIMED` and
    `compare_and_update` (`:1321`).
  - Codex route: `_dispatch_codex` (`:644`) runs a read-only `codex exec`.
    `_parse_codex_review_inner` (`:318`) accepts only one exact JSON object with
    these properties:
    - The marker is `type=review_verdict actor=Codex`.
    - The status line is `Verdict: … | Version: vN | HEAD: …`.
    - The text contains the line
      `LLMTOOL-REVIEW-BINDING v1 task= run= contract= head=`.
    - `review_result._comment_verdict` agrees with the verdict.

    The claim becomes `COMPLETED` with a stored `review_result`
    (`task_id, run_id, contract_digest, head, verdict, review_text`, `:1420`).
  - Claude route: `_dispatch` (`:686`) starts a background session. The claim
    becomes `DISPATCHED`, and the verdict is later read from a PR comment.
  - Publication: `_reserve_caller_post` (`:1049`) and `_ensure_verdict_posted`
    (`:1077`, `_post_under_lock` `:1097`) post the stored text once, verbatim,
    under a per-claim lock and receipt (`_verdict_binding_line` `:997`,
    `_find_posted_verdict` `:1018`). The comment is a copy of the bound result.
    It is not its source.

### 2.3 Formal review result: `tools/llmtool/llmtool/review_result.py`

- `record_review_result` (`:332`) finds the claim with `_claim_for` (`:161`), by
  `(executor_task, pr, version)`.
  - COMPLETED claim: `_completed_claim_result` (`:268`) classifies the stored
    `review_text` with `_comment_verdict` (`:42`) using a synthetic comment id
    `0`. No GitHub read happens.
  - Other states: PR comments are read and classified by `_comment_verdict`.
    That function matches the marker, the binding line, the version and head
    line, and a strict formal PASS (`_codex_formal_pass` `:29`,
    `task_completion.is_formal_claude_pass`). It does not check the comment
    author.
- One event is recorded through
  `store.record_completion_event(source='REVIEWER', session_id='review-'+event_id, source_sha=head, payload_sha256=…)`
  (`:399`). The event id is a hash of `{task, run, head, version, outcome,
  comment_id}`. The stored event holds hashes only: it has no `version` and no
  `outcome` field.

### 2.4 Repair: `tools/llmtool/llmtool/review_repair.py`

- `repair_review` (`:632`) uses one of three sources: CI (`_ci_failure` `:428`),
  EC2 (`_remote_test_failure` `:383`) or review (`_failed_event` `:325`).
- `_failed_event` needs a PENDING `REVIEWER` event with
  `session_id == 'review-'+event_id` and a claim on the same head. It then
  re-reads PR comments with `_comment_verdict` and needs the latest bound
  verdict to be `REVIEW_FAIL`. If any of this is missing, it refuses
  `REVIEW_FAIL_EVENT_MISSING`. A comment-only security FAIL has no event and no
  claim, so repair refuses. This is the #2194 and #2197 failure.
- Admission rules:
  - `_review_gate` (`:508`) counts valid FAILs per head, requires blocking
    finding IDs (`review_result.blocking_findings`) and applies
    `repair_policy`.
  - `dispute_open_on` (`:72`) blocks a repair while a dispute is open.
  - The chain lock and the auto limit are applied in `_auto_replay_claim`
    (`:587`) and in the locked block (`:799`).
- With `auto_review`, the next review is dispatched as `dispatch_review(version=packet_version+1)`
  (`:936`). That call has no kind, so it is always a formal review.

### 2.5 Advance and merge: `tools/llmtool/llmtool/task_advance.py`

- `_advance_step` (`:3118`) builds `related` from
  `completion_events + _review_outcomes(...)` (`:3188`–`:3205`; `_review_outcomes`
  `:2620` re-derives `version` and `outcome` from claims and comments). It then
  calls `decide` (`:2385`).
- `decide` and `_pre_review_action` (`:2364`) choose the next step in this
  order:
  1. EC2 remote test.
  2. `DISPATCH_REVIEW`.
  3. `RECORD_REVIEW_RESULT`.
  4. A route based on the outcome:
     - `REVIEW_FAIL` → `REPAIR_REVIEW`
     - `REVIEW_PASS` → `RUN_TASK_COMPLETE`
     - `REVIEW_BLOCKED` → `REVIEWER_ATTENTION`

  The event filter (`:2438`) is `source == 'REVIEWER' and source_sha == head`,
  with `event.get('version', claim.version)`. A stored event has no version, so
  any REVIEWER event at the head matches the newest claim.
- The step bodies are:
  - `DISPATCH_REVIEW` (`:3355`): `version = max(all claims) + 1`.
  - `RECORD_REVIEW_RESULT` (`:3414`).
  - `REPAIR_REVIEW` (`:3464`): `auto=True`.
- Merge: `_merge_once` (`:1482`) calls `_merge_pass_claim` (`:1180`) unless an
  Owner exception applies. That function needs:
  - the newest claim at `(pr, head)` to be PASS with a matching REVIEWER
    outcome;
  - no newer claim of any kind;
  - no newer REVIEWER event.

  It then calls `_merge_checks` (`:572`), which reads the PR files through
  `_pr_files` (`:499`) and applies path rules (`_owner_acceptance_required`
  `:423`, `_required_linux_checks` `:549`).
- Merge claim and its window. After all gates pass, `_merge_once` writes
  `merge_attempt = {pr, head_sha, state: CLAIMED, claimed_at}` with
  `compare_and_update(expected={'record_sha256': …})` (`:1633`–`:1639`). A
  record change since `record` was read makes this write fail
  (`MERGE_CLAIM_CONFLICT`). The Task lock is held only for that one write. The
  `gh pr merge --match-head-commit` call (`:1652`–`:1654`) runs after the lock
  is released. The outcome is then written as `MERGED` or `UNKNOWN`
  (`:1670`–`:1717`). A prior `UNKNOWN` attempt may be retried at the same PR
  and head (`:1619`–`:1626`). A prior `CLAIMED` or `MERGED` attempt is refused
  `MERGE_ALREADY_CLAIMED`.
- Review writers do not check `merge_attempt`. Several review writes expect
  only the claim list, not the record digest:
  - `review_dispatch.py:1256` (CLAIMED → UNKNOWN)
  - `review_dispatch.py:1426` and `:1450` (claim transitions after the run)
  - `review_result.py:261` (UNKNOWN → DISPATCHED settle)
  - `review_result.py:399` (`record_completion_event`)

  The claim append at `review_dispatch.py:1329` expects the `record_sha256` of
  the Task that `dispatch_review` read at its start (`:1218`). It appends
  `claims + [claim]`, so the claim list keeps its order. A dispatch that starts
  after the merge claim is written reads the new digest and passes that check.
  So after the merge claim is written, a new review claim or REVIEWER event can
  still land before or during the merge call. Nothing in TaskStore forbids it.
- Other readers that treat every claim or REVIEWER event as formal:
  - `_head_review_claim` (`:2098`)
  - `_blocked_fallback_reviewer` (`:2511`, counts all claims at the head)
  - `_merged_review_target` (`:2801`)
  - the `REVIEWER_ATTENTION` missing-verdict check (`:3604`)
  - `_pr_number` (`:2532`)
  - the `RUN_TASK_COMPLETE` step (`:3515`–`:3521`). It takes the last appended
    claim at `(pr, result_head)`, with no kind filter, and passes that claim's
    `reviewer_task` to `run_task_complete`.
- Completion readers (reported, not read):
  - Formal Codex acceptance in `task_completion.py:2681` needs the supplied
    Reviewer D6 to match the formal PASS claim.
  - `task_completion._newer_claim_pending` (`:2215`) has no kind filter. It
    reports `REVIEW_NEWER_CLAIM_PENDING` for any newer claim in `CLAIMED` or
    `UNKNOWN` state.
- Sensitive paths: `task_advance.py` already imports `sensitive_paths` (`:20`).
  `_carry_test_file` (`:1291`) calls `sensitive_paths.is_sensitive(path)` and
  treats any answer other than `False`, including an exception, as sensitive
  (`:1298`–`:1302`). Per review v2 (reported, not read), `AGENTS.md:113` names
  `tools/llmtool/sensitive-paths.json` as the rule-file registry. That registry
  (read at `b4bcb11e`) has `exact`, `prefixes` and `globs` lists. The exact
  list includes `AGENTS.md`, `CLAUDE.md`, `tools/llmtool/worker-dispatch.json`,
  the registry itself, `task_advance.py`, `task_store.py`, `task_completion.py`,
  `task_submission_cli.py` and the three review modules. The prefixes are
  `.github/`, `tools/ec2-runner/`, `tools/mac-runner/` and
  `tools/api-agent-gateway/api_agent_gateway/`. The globs are
  `.claude/skills/**`, `tools/llmtool/llmtool/authorization_*.py`,
  `tools/llmtool/llmtool/merge_train*.py` and
  `tools/llmtool/llmtool/developer_routes/*.py`. How `sensitive_paths.py`
  matches these rules was not read.

### 2.6 Merge-train route

- Closure after a train merge is read in `task_advance.py`:
  `_merged_review_target` (`:2801`) with `_train_member_merged` (`:2736`), and
  `_closed_train_member_head` (`:2887`). Both only close a Task after the merge.
  They do not decide whether to merge.
- The train merge itself is in `merge_train_ops.py` (read at `b4bcb11e`):
  - `merge_train` (`:316`) takes the per-train operation lock
    (`_operation_lock_name` `:75`, `_acquire_operation_lock` `:84`) and calls
    `_merge_locked` (`:331`).
  - `_merge_locked` checks main, the train PR at its head and the train delta.
    Then, for each member (`:362`–`:364`), it calls `_member_unchanged` and
    refuses `TRAIN_MEMBER_CHANGED` on `False`.
  - `_member_unchanged` (`:171`) re-reads the member Task. It returns `False`
    when `merge_attempt` is set (`:177`), when the member PR is not open and
    unmerged at the recorded head (`_open_at`, `:179`), or when
    `_merge_pass_claim` does not return the recorded `review_version`
    (`:188`–`:191`). It is a formal check only and returns a bool, not a code.
  - `_merge_locked` then checks the train-head CI through
    `task_advance._merge_checks({}, train_pr, …)` (`:367`), writes the train
    claim (`merge_train_store.compare_and_update`, `:397`) and runs
    `gh pr merge --squash --match-head-commit <train_head>` (`:404`).

  It does not go through `_merge_once`, so no gate added only to `_merge_once`
  reaches it.
- Train build and admission (which PRs become members), reported by review v2
  of PR #2220 (not read): `merge_train_build.build_train` calls
  `merge_train_eligibility.member_check` for each candidate and excludes a
  refused candidate. Only the remaining candidates' heads reach
  `build_candidate` (`merge_train_build.py:204`–`:216`). So a refusal inside
  `member_check` drops one candidate; it does not refuse the build.
  `merge_train_ops.py` imports `merge_train` as `_train_build` (`:31`, read)
  and uses it only for `train_delta_verified` (`:359`, read). This design
  makes no change to `merge_train.py`.
- The operation lock excludes only other operations on the same train. Member
  review writes go through the member Task's own TaskStore lock
  (`review_dispatch.py:1329`). The train's compare-and-update (`:397`) checks
  the train record and no member digest. So holding the train lock does not
  stop a member review update.

### 2.7 Disputes

- `review_repair.py` keeps disputes in `task['review_disputes']`, keyed by
  `(pr, head_sha, finding_id)` with no kind:
  - `dispute_open_on` (`:72`) blocks every repair at that head while a dispute
    is OPEN.
  - `withdrawn_findings` (`:83`) returns the finding IDs that an arbiter ruling
    WITHDREW at that head. `_review_gate` (`:531`–`:535`) drops them from the
    blocking set of whichever verdict is being repaired.
  - `claim_reviewer` (`:125`) recognises only the formal
    `type=review_verdict` marker. Otherwise it falls back to `account_mode`
    (`CODEX_CLI` gives `codex-reviewer`).
- `task_submission_cli._dispute_fail_verdict` (reported, not read) picks the
  disputed verdict as the COMPLETED claim with the highest version, across all
  claims and with no kind filter.

### 2.8 Consequence

None of this code knows a review kind. If you simply wrote a security claim or
event into the existing fields, the formal readers above would take it as a
formal review:

- A security FAIL would look like a formal FAIL.
- A security PASS could satisfy `_merge_pass_claim`.
- A v91 security claim would push the next formal version to 92.
- `_dispute_fail_verdict` would always pick a security claim, because security
  versions are higher (§3.2). A formal dispute would then target the wrong
  verdict.
- An arbiter WITHDREW of formal finding `F1` would also drop a security `F1`
  at the same head from the blocking set, because finding IDs are not unique
  across kinds.
- A train merge would accept a member with a formal PASS whatever its security
  state.
- `RUN_TASK_COMPLETE` would pass the security Reviewer D6 to formal
  completion when a security claim was appended after the formal PASS. Formal
  acceptance would then never match, so completion would block although both
  reviews passed.
- A security claim in `CLAIMED` or `UNKNOWN` state would make formal
  completion report `REVIEW_NEWER_CLAIM_PENDING`.

Separately, a gate check alone is not enough on the direct route. A review
update can land after the final check and before the merge call (§2.5). The
train route has the same window for member records (§2.6), and making a train
merge wait on bound security verdicts of several Tasks at once would need its
own fence design.

So kind awareness must land before any security record can be written.
`_merge_once` needs a fence that review writers honour (§3.7). The train route
must not merge a PR that needs a security PASS at all (§3.6), so it never has
to read a security verdict. The train's final member check must also be
final: nothing after it may turn the member's merged head into one that needs
a security PASS. §3.4 defines `required` so that this holds without a train
fence.

## 3. Design

### 3.1 Review kind

- Each entry in `review_dispatch_claim` gets an optional field
  `review_kind: "formal" | "security"`. A missing field means `formal`, so
  existing records stay valid without any rewrite.
- Each `REVIEWER` completion event gets the same optional `review_kind`
  (missing means `formal`). Because stored events hold hashes only, the kind is
  also bound in three more places:
  - The **event identity**: the hashed identity dict gets `"kind": "security"`
    for security events only. Formal identities, and so all existing formal
    event ids, stay byte-identical.
  - The **session id**: `secreview-<event_id>` instead of `review-<event_id>`.
    `_failed_event`'s existing `session_id == 'review-'+event_id` check then
    already excludes security events from the formal path.
  - The **payload**: `payload` gets `"kind": "security"`, so `payload_sha256`
    differs as well.
- One helper, `review_kind(item)` in `review_result.py`, returns `formal`,
  `security` or `None` (a malformed value). Every reader uses it. A `None` kind
  counts as both kinds in every veto (newer-claim checks, merge) and as neither
  kind in every PASS. In other words, it fails closed.

### 3.2 Separate version ranges

- Formal versions are 1–90. Security versions are 91–9999. The 91 floor matches
  the labels the PM helper already uses.
- `dispatch_review` refuses `REVIEW_VERSION_RANGE_INVALID` when the version does
  not match the kind's range. It checks this in `_preflight` (`:281`), before
  any claim exists.
- Next-version arithmetic is per kind. The formal next version is
  `max(formal versions) + 1` (this fixes `task_advance.py:3357`). The security
  next version is `max(91 - 1, max(security versions)) + 1`. A next version
  outside its kind's range is refused `REVIEW_VERSION_RANGE_INVALID`; there is
  no wrap-around.
- Why ranges as well as a kind field: several code paths key on
  `(pr, head, version)` without a kind:
  - `_claim_for`
  - the prior-claim lookup in `dispatch_review` (`:1230`)
  - the refusal receipt name `{task}-{head}-{version}.json` (`:765`)
  - the event identity
  - the `Version: vN` line used by `_may_be_review_verdict` (`:2105`)

  Disjoint ranges keep every such key unique across kinds, including in code
  that has not learned the kind yet.
- Legacy check: a stored claim with no `review_kind` and `version >= 91` is
  ambiguous, and `review_kind` returns `None` for it, which fails closed. Whether
  any such claim exists in a live store is UNKNOWN. PR 1 makes such a claim
  fail closed and rewrites no record. The PM checks live stores for such
  claims before PR 3 lands. PR 3 is the first PR that writes security claims
  in production.

### 3.3 Security dispatch and result

- `dispatch_review(..., kind="security")`:
  - **Precondition (only where required):** before it writes a claim, the
    dispatch calls `security_required(task, pr, head, github_get)` (§3.4) on the
    Task snapshot it read at `:1218`. Any answer other than "required"
    refuses: not required gives `SECURITY_REVIEW_NOT_REQUIRED`, and unknown
    gives `SECURITY_REVIEW_REQUIRED_UNKNOWN`. No claim is written, no D6 is
    created and no Reviewer starts. The claim append (`:1329`) already expects
    that snapshot's `record_sha256`, so the sticky part of the answer and the
    append act on the same record. The rule-file part depends only on the
    exact head. `dispatch_review` is the only writer of security claims; PR 2
    adds a test that no other code path writes `review_kind: "security"`.
    This precondition is what lets the train route work without a fence
    (§3.6). It also means no one can start a security review on a head that
    does not need one; see §6.
  - **Route:** the Reviewer is always `codex-reviewer`. It passes the unchanged
    `_select_reviewer` family and policy check. If the Developer family is
    Codex, the dispatch is refused `SECURITY_REVIEWER_SAME_FAMILY`; there is no
    fallback (see §6). The Claude `DISPATCHED` route is never used for
    security, because that route takes its verdict from a PR comment.
  - **Claim:** the claim stores `review_kind: "security"` and the same
    `rules_sha256` (`_review_rules`). The Reviewer D6 is read-only, as for a
    formal review. Its lease text says "security review" instead of "formal
    review" (`_create_d6` `:289`).
  - **Prompt:** the security prompt is rendered by the CLI review-prompt path
    (`task_submission_cli.run_task_review_prompt` gains `kind`). The prompt
    template lives outside this Task's read scope, so its current text is
    UNKNOWN. PR 2 moves the helper's prompt into that path.
  - **Accepted shape:** `_parse_codex_review_inner` takes the kind. For
    security it expects:
    - the marker
      `<!-- activity: type=security_review_verdict actor=Codex target=PM status=PASS|FIX -->`;
    - the same status line;
    - the binding line
      `LLMTOOL-SECURITY-REVIEW-BINDING v1 task= run= contract= head=`;
    - for PASS, the line `SECURITY ACCEPT`.

    Findings use the existing `Finding: F<n> [Severity] …` form, so
    `blocking_findings` and `verdict_findings` parse them unchanged. The
    dispute code does not stay unchanged; it becomes kind-aware (§3.8). The
    formal
    `_VERDICT_MARKER` and `_CODEX_BINDING` patterns cannot match a security
    body, and the security classifier cannot match a formal body.
  - **Publication:** the result is stored as `review_result` on the COMPLETED
    claim, exactly as for formal Codex. `_verdict_binding_line` and
    `_find_posted_verdict` take the kind, so the publication copy is posted
    once under the existing lock and receipt.
- `record_review_result(..., kind="security")`:
  - It accepts only a `COMPLETED` claim of kind security, at that claim's head
    and version.
  - It classifies only the stored `review_result.review_text`, through a new
    `_security_verdict(text, head, version, task)`.
  - It never calls `github_get`. Any other claim state returns `NOT_READY` or
    `REVIEW_BLOCKED` as today, and never a PASS or a FAIL built from a comment.
  - The outcome is `REVIEW_PASS` only for a strict PASS shape (marker, status,
    binding line and accept line). Every other bound verdict is `REVIEW_FAIL`.

### 3.4 Advance routing (security before formal)

- `_advance_step` computes `related['security']`, which holds two values:
  - **`required`**: computed by one shared helper,
    `security_required(record, number, head, github_get)`, which returns
    `True`, `False` or `None` (unknown). For head `H` of PR `N` it is true when
    either of these holds:
    - **Rule file:** the PR files at `H` touch a rule file as defined in §3.6.
      Both `filename` and `previous_filename` are checked.
    - **Sticky:** the Task record holds a security claim for PR `N` that was
      appended to `review_dispatch_claim` before the first formal claim at
      `(N, H)`. If there is no formal claim at `(N, H)` yet, any security claim
      for PR `N`, at any head, counts. So a repair cannot escape a security
      FAIL by dropping the rule file: the repair head has no formal claim when
      advance reaches it, and the security stage comes before formal dispatch.
      Even if a formal claim is made first, the old security claim was
      appended before it and still counts.

    **Exact head.** `_pr_files` (`task_advance.py:499`) reads the PR's current
    file list, not the list at a given head. So the helper reads the PR, then
    the file list, then the PR again. Unless the sticky part is already true,
    it answers unknown (`None`) when either PR read does not show `H` as the
    head. An unreadable file list, `PR_FILES_TOO_MANY`, an unknown claim kind
    (§3.1), an unknown registry answer for a path (§3.6:
    `sensitive_paths.is_sensitive` raises or returns anything other than
    `True` or `False`) or any other exception also give `None`, in the order
    given below. Every caller treats `None` as a refusal for merge, train and
    dispatch, and routing stops on it (§3.4 table). All of these fail closed.

    **Combining the parts.** The helper answers in this order:
    1. The sticky part is true: `True`. It needs no GitHub read.
    2. An unknown claim kind, a failed exact-head read, or an unreadable or
       too-long file list: `None`.
    3. Some path of the list is a rule file (a review-rules floor match or
       `is_sensitive` is `True`): `True`.
    4. Some path has an unknown registry answer: `None`.
    5. Otherwise: `False`.

    So `True` comes only from the record or from a definite match. A matcher
    exception never gives `True`, and it never gives `False`.

    **Why order and not "any claim at any time".** Two properties follow
    because the claim list is append-only and keeps its order
    (`review_dispatch.py:1329` appends `claims + [claim]`). Whether TaskStore
    ever reorders or deletes claim entries was not read (`task_store.py`).
    PR 1 confirms it and adds a store test.
    - *Monotone:* `required(N, H)` never goes from true to false. The rule-file
      part is fixed for `H`. Before the first formal claim at `(N, H)` the
      sticky part counts every security claim. When that formal claim is
      appended, every security claim that existed is still ahead of it.
    - *Frozen once a formal claim exists:* after the first formal claim at
      `(N, H)`, later security claims are appended after it and do not count.
      So `required(N, H)` no longer changes. A security claim at `(N, H)` itself
      can only be created where `required(N, H)` is already true (the §3.3
      precondition).

    Every train member has a formal PASS claim at its recorded head
    (`_merge_pass_claim`, `merge_train_ops.py:188`). So a member's answer is
    frozen when the train checks it, and nothing after the check can change it
    (§3.6).

    The helper lives in `review_result.py`. It imports `sensitive_paths`, and
    reaches `task_advance._pr_files` through a function-level import, the
    pattern `review_dispatch.py:388` uses for `review_result`, so that
    `review_dispatch` can call it without a module import cycle
    (`task_advance` imports `review_dispatch` at `:19`). Security dispatch
    (§3.3), advance routing, the direct merge gate and the train refusal
    (§3.6) all call this one helper. So they cannot disagree about which heads
    need a security PASS.
  - **`latest`**: the newest security claim at `(pr, head)` and its bound
    outcome, built by a security-aware `_review_outcomes`.
- `decide` inserts a security stage after the EC2 PASS and before
  `DISPATCH_REVIEW`. The stage chooses the step as follows:

  | Security state at the current head | Next step |
  |---|---|
  | Required, and there is no security claim | `DISPATCH_SECURITY_REVIEW` |
  | `required` is unknown (`None`), and there is no security claim | `SECURITY_REVIEW_REQUIRED_UNKNOWN` (stop; the dispatch precondition would refuse it, and the formal flow is not entered) |
  | Security claim is `COMPLETED`, and there is no security event | `RECORD_SECURITY_REVIEW_RESULT` |
  | Security claim is `CLAIMED` or `UNKNOWN`, with or without a failure reason | `SECURITY_REVIEW_OUTCOME_UNKNOWN` (stop; no automatic security redispatch in this design) |
  | Security event is `REVIEW_FAIL` | Same repair-claim checks as formal (`REPAIR_RETRY`, `WAITING_REPAIR`, …), otherwise `REPAIR_SECURITY_REVIEW` |
  | Security event is `REVIEW_BLOCKED` | `SECURITY_REVIEWER_ATTENTION` (stop) |
  | Security event is `REVIEW_PASS`, or the review is not required and there is no claim | Fall through to the unchanged formal flow |

- An unresolved bound security FAIL means the newest security claim at the
  current head has a `REVIEW_FAIL` event. While one exists, advance never
  dispatches a formal review. A security claim at a head exists only where
  the head was required when the claim was made (§3.3), and `required` never
  turns false (§3.4). So a bound FAIL always sits on a required head.
- A formal claim that already exists at the head is left alone. A FAIL is
  routed to repair first anyway: when both kinds FAIL, `REPAIR_SECURITY_REVIEW`
  wins.
- Existing formal `decide` branches filter their claims and events with
  `review_kind == formal`.

### 3.5 Repair from a bound security FAIL

- `repair_review(..., kind="security")` gets its packet from a new
  `_failed_security_event`, which works as follows:
  - It needs a PENDING `REVIEWER` event with
    `session_id == 'secreview-'+event_id` and a COMPLETED security claim at the
    event's head.
  - It re-derives the outcome with `_completed_claim_result(kind=security)`,
    and the result must be `REVIEW_FAIL`.
  - The packet takes the claim's version, `verdict_comment_id: 0`,
    `findings_count`, `review_kind: "security"`, and an excerpt of the stored
    text. The excerpt is untrusted data, as today.

  This path reads no comment. A comment-only FAIL still refuses
  `REVIEW_FAIL_EVENT_MISSING`, which is intended.
- Counting: a security repair is a review repair in the base family `pr-N`.
  `_review_gate` already counts valid FAILs per head, so a head that both kinds
  FAIL counts once. The chain lock, the auto limit (`REVIEW_REPAIR_PM_REQUIRED`),
  RCA, the dispute block and `REPAIR_HEAD_MOVED` all apply unchanged.
- `_record_repair_task` gets acceptance text that names a "security review
  version". The `auto_review` re-dispatch passes `kind=packet.review_kind` with
  the next version of that kind. It no longer dispatches a formal review at
  `packet_version + 1`.

### 3.6 Merge gate

- `_merge_once` calls a new `_merge_security_claim(record, number, head, events)`
  right after `_merge_pass_claim`, on both the normal path and the Owner
  exception path. It evaluates `security_required` (§3.4) on the same record
  snapshot that the merge reservation expects (§3.7). From PR 4 it takes that
  answer from `related['security']`, which is computed on that snapshot. A
  true or unknown answer runs the checks below, which return one refusal code
  or `None`. It refuses in these cases:
  - **`MERGE_SECURITY_REVIEW_MISSING`**: there is no security claim at
    `(pr, head)`.
  - **`MERGE_SECURITY_REVIEW_NOT_PASS`**: the newest security claim at the head
    fails any of these conditions:
    - it is `COMPLETED`;
    - its stored `review_result.verdict` is `PASS`;
    - it has a matching kind-security `REVIEWER` event (by event id) whose
      outcome is `REVIEW_PASS`.
  - **`MERGE_SECURITY_NEWER_REVIEW_EXISTS`**: a newer security claim or event
    exists at that head, in any state. This mirrors `_merge_pass_claim`.
  - **`MERGE_SECURITY_REQUIRED_UNKNOWN`**: `security_required` answers
    unknown (file list unreadable or incomplete, head moved between its reads,
    unknown claim kind, unknown registry answer, exception).
- The gate reads TaskStore and the stored Codex output only. PR comments are
  never an input. That is the fix for the CWE-345 finding: posting a PASS-shaped
  comment changes no record, so it cannot open the gate.
- **Rule file set.** There is no new hand-written path list. Each path gets
  one of three answers: rule file, not a rule file, or unknown. A path is a
  rule file when either of these holds:
  - **The existing registry:** `sensitive_paths.is_sensitive(path)` returns
    exactly `True`. Exactly `False` means the registry does not list the
    path. Any other answer (`None`, a malformed value) and any exception make
    the path's answer **unknown**, unless the review-rules floor below matches
    it. An unknown path makes `security_required` answer unknown (§3.4
    step 4), so merge, train and dispatch all refuse with their
    `*_REQUIRED_UNKNOWN` code. This is the one classification of a matcher
    exception in this design. It is as fail-closed as `_carry_test_file`
    (`task_advance.py:1298`–`:1302`), which can only answer yes or no and so
    counts doubt as sensitive. Here doubt is reported as unknown, which every
    caller refuses. It does not count as a rule-file match, so it never admits
    a security dispatch and never makes the rule-file part of `required`
    true. The registry is
    `tools/llmtool/sensitive-paths.json` with its exact, prefix and glob rules,
    which `AGENTS.md:113` names as the rule-file registry (reported, not read).
    This includes `tools/llmtool/worker-dispatch.json`, `task_advance.py` and
    the review modules. Its contents at `b4bcb11e` are listed in §2.5. Its
    matcher semantics are UNKNOWN to this design (`sensitive_paths.py` not
    read). The PR that adds `security_required` (PR 2) reads
    `sensitive_paths.py` and the registry and confirms them.
  - **The review-rules set:** `AGENTS.md`, `CLAUDE.md`, or a path under
    `.claude/skills/`. This is the set `_REVIEW_RULES_HEADER`
    (`review_dispatch.py:102`) calls rule files. It is kept as a floor in case
    the registry does not list one of them. A floor match is a rule file
    whatever `is_sensitive` answers for that path, including an exception. It
    never narrows the registry.

  The PR author does not choose the set, and a prompt header is not the merge
  classification. Changes to the registry follow its existing process. Because
  a registry change is itself a rule-file change, it needs a bound security
  PASS.
- **Train route: refuse, do not gate.** A merge train never merges a PR that
  needs a security review. Such a PR merges only through single-PR
  `llmtool task advance` (`_merge_once`), which has the gate above and the
  merge reservation (§3.7). A bound security PASS does not admit a PR to a
  train. The train route therefore reads no security verdict, needs no
  member reservation and has no reservation recovery. Train-level security
  enforcement is a later design (§6).
  - **Admission (whole-build refusal before any exclusion).** Admission runs
    in `merge_train_build.build_train`, which excludes each candidate that
    `merge_train_eligibility.member_check` refuses before `build_candidate`
    receives the remaining heads (§2.6, reported, not read). A security
    refusal added only as one more `member_check` reason would just drop the
    candidate, and the build would go on with the others. So the change spans
    both modules:
    - `merge_train_eligibility.py` gains
      `security_admission(candidate, store, github_get)`. It re-reads the
      candidate's Task record and calls `security_required` on that record
      for the candidate's PR at the candidate's head. It returns
      `TRAIN_MEMBER_SECURITY_REVIEW_REQUIRED` for true, and
      `TRAIN_MEMBER_SECURITY_REQUIRED_UNKNOWN` for unknown, for an unreadable
      or mismatched Task record and for an exception. Otherwise it returns
      `None`. `member_check` and its exclusion rules are unchanged.
    - `merge_train_build.build_train` calls `security_admission` for every
      candidate, in candidate order, **before** its `member_check` loop and so
      before any candidate is excluded. The first code refuses the whole
      build with that code and the candidate's PR and Task ID. In that case
      `member_check` and `build_candidate` are not called and no train record
      is written. A candidate that `member_check` would also exclude for
      another reason is still refused for security first, so a candidate
      that needs a security review is never silently dropped from a train.
      The refusal uses `build_train`'s existing refusal shape (UNKNOWN here).

    The reason for a whole-build refusal and not an exclusion: the PM gets an
    explicit code and moves that PR to single-PR `task advance`, instead of a
    train that quietly leaves it out. PR 3 adds both modules to its read and
    write paths. It confirms the reported call path (`merge_train_build.py:204`–
    `:216`) before it changes them; if the code differs, PR 3 returns
    SPEC_MISMATCH. `merge_train.py` is not changed. Admission is an early
    refusal only. The merge decision does not rely on it; the final member
    check below is the decision.
  - **Final member check.** `_member_unchanged` returns a refusal code or
    `None` instead of a bool. It has one caller, `_merge_locked` (`:363`),
    which refuses the whole train with that code and the member's Task ID.
    After its existing checks (`merge_attempt` `:177`, `_open_at` `:179`,
    `_merge_pass_claim` `:188`–`:191`), which keep the code
    `TRAIN_MEMBER_CHANGED`, it calls
    `security_required(record, member['pr'], member['head'], github_get)` on
    the member record it has just re-read:
    - required: `TRAIN_MEMBER_SECURITY_REVIEW_REQUIRED`;
    - unknown, including a member head that moved between the helper's two
      PR reads: `TRAIN_MEMBER_SECURITY_REQUIRED_UNKNOWN`.

    It also refuses `TRAIN_MEMBER_CHANGED` when the member record has a
    `merge_reservation` in any state (fail closed). The check runs before the
    train claim (`:397`), so a refusal makes no claim and no merge call.
  - **Train PR delta.** Before the claim, `_merge_locked` also applies the
    §3.6 rule-file set to the train PR's own file list, read between two
    `_open_at(…, train_head)` reads. A rule file refuses
    `TRAIN_SECURITY_REVIEW_REQUIRED`, and an unreadable or too-long list, or a
    moved head, refuses `TRAIN_SECURITY_REQUIRED_UNKNOWN`. The merge call
    matches `train_head` (`:404`), so the content checked here is the content
    that merges. This is a second check of the rule-file part that does not
    depend on the member reads or on `train_delta_verified` (`:359`).
  - **Why no time window (no train fence needed).** The train merges, for
    each member, the content of its recorded head `H`. `train_delta_verified`
    (`:359`) checks that the train head is built from exactly those heads, and
    the merge call is pinned to `train_head` (`:404`). The final member check
    found `required(N, H)` false. Nothing after it can make it true:
    - The rule-file part is a function of `H` alone, and `H` is pinned. The
      train PR delta check confirms it on the merged content itself.
    - The member passed `_merge_pass_claim` at `H`, so a formal claim exists at
      `(N, H)`. By §3.4 `required(N, H)` is then frozen: a security claim
      appended later, at any head, is behind that formal claim and does not
      count.
    - A security claim at `(N, H)` itself cannot be created. The §3.3
      precondition refuses `SECURITY_REVIEW_NOT_REQUIRED`, because
      `required(N, H)` is false and stays false. This holds for advance, the
      CLI and any manual dispatch, because the precondition is in
      `dispatch_review`, the only writer of security claims.
    - A security claim at a newer head `H2` of the same PR (after a push) is
      about content the train does not merge. The member PR is then closed
      unmerged by `close_train` (`merge_train_ops.py:434`–`:465`). `H2` can
      only merge through its own advance, under the §3.6 gate.

    So the final member check is the merge decision, and it cannot go stale:
    there is no point between it and the merge call at which a PR whose
    merged head needs a security PASS could merge. The earlier draft's known
    gap (a manual security dispatch between the final member check and the
    train merge call) is closed by the precondition plus the frozen `required`
    rule, not by a fence.
  - The same PR (PR 3) adds the `_merge_once` gate, the direct merge
    reservation (§3.7), the train refusal and the security CLI entry points.
    No commit on `main` can write a security claim through a supported entry
    point without both merge routes refusing or gating it (§4).

### 3.7 Merge reservation on the direct route (fence between the final check and the merge)

Checking closer to the merge call does not close the window in §2.5.
`_merge_once` therefore takes a durable per-Task reservation, and TaskStore
makes review writers honour it. The train route takes no reservation: it never
merges a PR that needs a security review (§3.6).

- **Record.** A new Task field, `merge_reservation`:

  ```
  { operation_id, pr, head_sha, snapshot_sha256,
    evidence: { formal_version, formal_event_id, owner_exception_url,
                security_required, security_version, security_event_id },
    state: "RESERVED" | "UNKNOWN" | "MERGED" | "RELEASED",
    release_reason }
  ```

  `RESERVED` and `UNKNOWN` are active. `MERGED` is terminal and keeps the
  fence for that PR. `RELEASED` is inactive. `merge_attempt` keeps its current
  meaning and readers. `_merge_once` writes both fields in one write.
- **Acquisition.** One `compare_and_update` under the existing TaskStore
  per-Task lock. It expects the `record_sha256` of the exact snapshot on which
  `_merge_pass_claim`, `security_required` and `_merge_security_claim` were
  evaluated. `evidence` names the claim versions and event ids that were
  accepted. The write is refused in these cases:
  - **`MERGE_RESERVATION_CONFLICT`**: the snapshot changed (any review write
    since the check).
  - **`MERGE_RESERVED_BY_OTHER`**: an active reservation exists with a
    different `operation_id`. This excludes two direct attempts.

  It is UNKNOWN here whether REVIEWER completion events are stored inside the
  record covered by `record_sha256` (`task_store.py` not read). If they are
  not, the expected snapshot also carries a digest of the Task's REVIEWER
  events, checked under the same lock.
- **Fence (TaskStore, not callers).** While a reservation is active or
  `MERGED`, TaskStore refuses **`TASK_MERGE_RESERVED`**, inside its per-Task
  lock, for every write to that Task that could change a merge gate input:
  - appending a `review_dispatch_claim` entry for the reserved PR, at any
    head (the sticky `required` rule reads every head);
  - changing `state`, `version`, `head_sha`, `pr`, `review_kind`,
    `review_result` or `reviewer_task` of an existing claim entry for that
    PR. This covers the writers at `review_dispatch.py:1256`, `:1329`,
    `:1426` and `:1450` and `review_result.py:261`;
  - `record_completion_event` with `source == 'REVIEWER'`
    (`review_result.py:399`).

  The check compares old and new claim lists inside the store, so a caller
  that skips it cannot write past it. Other claim fields (for example a
  publication receipt) are allowed only when the PR that adds the fence shows
  that no merge gate reads them. The default is to refuse. The fence applies
  to formal and security writes alike.
- **Both orderings are defined:**
  - **A review write commits first.** The reservation write sees a changed
    snapshot and is refused `MERGE_RESERVATION_CONFLICT`. No merge call is
    made. The next advance re-reads the record and re-runs every gate.
  - **The reservation commits first.** Later gate-affecting review writes are
    refused `TASK_MERGE_RESERVED`. `dispatch_review` appends its claim
    (`:1329`) before any provider call, so no Reviewer starts. A review
    already running on an older claim cannot record its result. Its claim
    stays in its last state, and the gate stays closed.
- **Direct route (`_merge_once`, normal and Owner exception paths).** The
  reservation replaces the expected-digest write at `:1639`. It runs after all
  checks and before `gh pr merge`, in the same write as `merge_attempt`
  `CLAIMED`. `MERGED` and `UNKNOWN` outcomes update both fields.
- **Train route: no reservation.** `merge_train_ops.py` writes no
  `merge_reservation`, and this design adds no train phase and no train
  recovery state. The final member check (§3.6) refuses a Task whose record
  holds a `merge_reservation` in any state. The existing check already
  refuses a member with `merge_attempt` set (`merge_train_ops.py:177`), and
  the direct route writes both fields together. So the new check matters only
  for a record that has a reservation and no `merge_attempt`, which it treats
  as malformed and refuses (fail closed).
- **Lifetime.** A reservation lasts through the merge call and outcome
  reconciliation. A process crash, an ambiguous command result
  (`MERGE_OUTCOME_UNKNOWN`) or a failed result write
  (`MERGE_RESULT_RECORD_FAILED`) leaves it active. **A timeout alone never
  releases it.**
- **Recovery.** State moves only through one TaskStore transition that names
  the `operation_id` and one of these reasons:
  - **Confirmed merge:** a fresh exact read shows the PR merged at the
    reserved head. The state becomes `MERGED`.
  - **Confirmed no merge in flight:** a fresh read shows the PR closed
    unmerged, or open and unmerged with a current head other than the
    reserved head. A `--match-head-commit` merge of the reserved head can no
    longer succeed. The state becomes `RELEASED`.
  - **Anything else** (the PR open and unmerged at the reserved head after an
    ambiguous outcome) stays active. A direct retry from `UNKNOWN` follows the
    existing rule at `:1619`–`:1626`. It re-runs every gate on the current
    snapshot and replaces the reservation through a write that expects the
    old one. A stale `RESERVED` with no live process stays fenced until one of
    the reads above applies. Whether `merge_attempt` `CLAIMED` is reconciled
    today is UNKNOWN; PR 3 does not add a retry from `RESERVED`.

  Recovery never replays an uncertain merge to clear a reservation, and no
  comment releases one. A failed release write leaves the reservation active
  (fail closed), and the next advance repeats the reconciliation reads, which
  are idempotent.

### 3.8 Kind-aware disputes

- Every new entry in `review_disputes` stores `review_kind`. A missing field
  means `formal`, so existing disputes keep their meaning.
- `task_submission_cli._dispute_fail_verdict` (reported, not read) takes
  `kind` (default `formal`). It considers only COMPLETED claims whose
  `review_kind(claim)` equals that kind. It refuses when the newest one of
  that kind is not a FAIL. A claim with `review_kind` `None` makes it refuse
  `DISPUTE_TARGET_UNKNOWN` (fail closed), and it never falls back to another
  kind. A formal dispute therefore cannot pick a security claim with a higher
  version.
- `withdrawn_findings(task, pr, head, kind)` returns only rulings on disputes
  of that kind. `_review_gate` passes `packet.review_kind`. A formal `F1`
  ruling never withdraws a security `F1`, and the reverse also holds.
- `dispute_open_on` stays per head and kind-blind. An OPEN dispute of either
  kind blocks repair of both kinds at that head. This fails closed and
  matches the shared chain lock.
- Security disputes: `task dispute --kind security` is refused
  `DISPUTE_KIND_UNSUPPORTED` in this design. A security FAIL is resolved only
  by a repair and a new bound security review, or by a PM or Owner decision
  (§6). The kind-aware selection above exists so that the formal dispute path
  stays correct while security claims exist.

### 3.9 Invariants

- **I1:** a security claim, event or dispute is never read as formal, and a
  formal one is never read as security. This includes the `RUN_TASK_COMPLETE`
  claim selector and the completion readers.
- **I2:** formal behaviour, event ids and versions are unchanged for every record
  without a security claim. The one intended exception is the merge fence
  (I7), which also refuses formal review writes while a merge reservation is
  active.
- **I3:** a security verdict exists only as the stored output of a COMPLETED
  Codex claim. A PR comment is a publication copy and resolves nothing.
- **I4:** at any head with an unresolved bound security FAIL, no formal Reviewer
  starts, and repair is reachable through bound events.
- **I5:** a head `H` of PR `N` with `required(N, H)` true or unknown (§3.4:
  it touches a rule file from the sensitive-paths registry or the review-rules
  set, or it is sticky from an earlier security claim) merges through llmtool
  only through single-PR `task advance` (`_merge_once`, on the normal and
  Owner exception paths). It merges there only when the newest bound security
  verdict at `H` is PASS. On that route this holds at the merge call, not
  only at the check, because of I7. The train route refuses such a head
  (I5a).
- **I5a:** a merge train never merges a member head whose `required` answer
  at the final member check is true or unknown, whatever its security
  verdict. A rule file in the train PR's own delta refuses the train. Because
  `required(N, H)` is frozen once a formal claim exists at `(N, H)` (§3.4), and
  every member has one, the answer cannot change between the final member
  check and the merge call. There is no time window on this route (§3.6).
- **I5b:** a security claim is created only at a head where `required` is
  already true (§3.3), and `required` never turns from true to false (§3.4).
- **I6:** an unknown kind, file list, head, registry answer, dispute target,
  record state or reservation state fails closed.
- **I7:** from a successful direct-route reservation until it is `RELEASED`,
  the Task's merge gate inputs for that PR cannot change. A review write that
  commits before the reservation makes the reservation fail. TaskStore
  refuses one that comes after. A reservation leaves the active state only on
  a confirmed merge (`MERGED`, which keeps the fence) or a confirmed absence
  of an in-flight merge (`RELEASED`). It never leaves on a timeout, a comment
  or a replayed merge.

## 4. Ordered PRs

Each PR leaves `main` consistent, and no writer lands before its readers. The
order also leaves no time window, because no supported entry point can write
a security claim until both merge routes enforce or refuse it:

- PR 2 adds the security dispatch and result code, but no caller: no CLI
  option and no advance step. In production, nothing can write a security
  claim after PR 2.
- PR 3 adds the CLI entry points in the same PR as the direct gate, the
  reservation fence and the train refusal. The first commit on which a
  security claim can be written is therefore also the first commit on which
  a head that needs one cannot merge without a bound PASS, on either route.
- PR 4 adds advance automation (routing and repair) on top. It changes how
  quickly a PASS is reached, not whether merge needs one.

Before PR 3, rule-file PRs merge under the existing PM convention. That is
the starting state this design replaces, not a window it opens.

Tests follow the test data rule (Owner #763 A):

- Fixtures use the shared TaskStore helpers (`create_with_developer`, #2196),
  hex task, run and head ids, and injected `github_get`, `codex_runner`,
  `comment_poster` and `gh_runner`.
- No credential-shaped strings.
- `_screen_text` is never stubbed to pass. Withheld-text cases inject a
  screen function that refuses.

### PR 1: kind-aware readers and version ranges (no new writer)

- **Observable outcome:** no behaviour change for existing records. A
  hand-built security claim or event is ignored by every formal reader, and
  a dispatch at a version outside its kind's range is refused
  `REVIEW_VERSION_RANGE_INVALID`.
- **Files:**
  - `task_store.py`: optional `review_kind` on claims and REVIEWER events, with
    validation. The current event schema is outside this Task's scope
    (UNKNOWN).
  - `review_result.py`: `review_kind` helper; `_claim_for` filters by kind.
  - `review_dispatch.py`: version range check in `_preflight`; a prior claim
    with a different kind is refused `REVIEW_DISPATCH_CLAIM_MISMATCH`.
  - `review_repair.py`: `_failed_event` filters on formal;
    `withdrawn_findings` takes `kind` and `_review_gate` passes it (§3.8).
  - `task_submission_cli.py` (reported, not read): `_dispute_fail_verdict`
    filters by kind; new dispute entries store `review_kind`;
    `--kind security` is refused `DISPUTE_KIND_UNSUPPORTED`.
  - `task_advance.py`: kind filter in the following:
    - `decide`
    - `_merge_pass_claim`
    - `_review_outcomes`
    - `_merged_review_target`
    - `_blocked_fallback_reviewer`
    - `_head_review_claim`
    - the `REVIEWER_ATTENTION` check
    - the formal next version (`:3357`)
    - the `RUN_TASK_COMPLETE` claim selector (`:3516`). It takes the newest
      formal claim at the head, and the newest claim of kind `None` makes the
      step stop with `REVIEW_KIND_UNKNOWN` (fail closed). It never passes a
      security `reviewer_task` to formal completion.
  - `task_completion.py` (reported, not read):
    - `_newer_claim_pending` (`:2215`) considers formal claims only. A newer
      claim of kind `None` still counts as pending (fail closed).
    - Formal Codex acceptance (`:2681`) matches only formal PASS claims.
    - Any other claim reader in this module that the PR finds gets the same
      filter. The full list is UNKNOWN here.
- **Tests:**
  - A security claim and event built by hand are ignored by these formal paths:
    - `decide`, which gives the same step as without them;
    - `_merge_pass_claim`, so a security PASS does not satisfy a formal
      review, and a newer security claim does not veto a formal PASS;
    - `_failed_event`;
    - `_blocked_fallback_reviewer`.
  - Completion:
    - A formal PASS claim, then a COMPLETED security PASS claim at the same PR
      and head: the `RUN_TASK_COMPLETE` step passes the formal
      `reviewer_task` (asserted through an injected `run_task_complete_call`),
      and formal acceptance matches it.
    - A formal PASS followed by a security claim in `CLAIMED` state, and
      another in `UNKNOWN` state: `_newer_claim_pending` reports nothing.
    - A formal PASS followed by a newer formal `CLAIMED` claim still reports
      `REVIEW_NEWER_CLAIM_PENDING` (regression).
    - A newest claim of kind `None` stops the step with
      `REVIEW_KIND_UNKNOWN`.
  - With a v91 security claim present, the formal next version is the highest
    formal version + 1.
  - The range refusals behave as specified.
  - Formal event ids for unchanged records are byte-identical (regression).
  - A legacy unkinded claim at version ≥ 91 fails closed.
  - Claim order (store test for §3.4): after an append and after each claim
    state transition, `review_dispatch_claim` keeps every earlier entry at its
    position. If `task_store.py` can reorder or drop entries, the PR returns
    SPEC_MISMATCH instead of weakening §3.4.
  - Disputes:
    - With a formal FAIL at v2 and a COMPLETED security claim at v91 on the
      same head, a formal dispute targets v2.
    - With only a security FAIL at the head, a formal dispute is refused, and
      `--kind security` is refused `DISPUTE_KIND_UNSUPPORTED`.
    - An unkinded claim at version ≥ 91 makes the dispute refuse
      `DISPUTE_TARGET_UNKNOWN`.
    - A formal `F1` WITHDRAWN ruling does not remove security `F1` from the
      blocking set. `_review_gate`, called with a hand-built security packet
      whose only blocking finding shares its ID with a withdrawn formal
      finding, still admits it.
    - An existing dispute entry without `review_kind` still withdraws formal
      findings as before (regression).
- **Invariants kept:** I1, I2, I6.

### PR 2: `security_required`, bound security dispatch and result (no caller)

- **Observable outcome:** none in production, because nothing calls the new
  code. In tests, `dispatch_review(kind="security")` on a required head gives a
  COMPLETED security claim and one bound event. On a head that is not
  required it is refused `SECURITY_REVIEW_NOT_REQUIRED`.
- **Files:**
  - `review_result.py`: `security_required` (§3.4, §3.6), which uses
    `sensitive_paths.is_sensitive` (exactly `True` is a rule file, exactly
    `False` is not, anything else is unknown; §3.6) plus the review-rules set,
    the order-based sticky rule and the exact-head PR, files, PR reads.
    `sensitive_paths.py` and `tools/llmtool/sensitive-paths.json` are added
    to this PR's read paths only (no change to either). Also
    `_security_verdict`, `record_review_result(kind=…)` with no comment read,
    and the kind in the event identity, payload and `secreview-` session id.
  - `review_dispatch.py`: `kind` on `dispatch_review`; the §3.3 precondition
    (`SECURITY_REVIEW_NOT_REQUIRED`, `SECURITY_REVIEW_REQUIRED_UNKNOWN`); the
    Codex-only route; the security marker, binding line and accept line in
    `_parse_codex_review_inner`; `_verdict_binding_line` and
    `_find_posted_verdict` take the kind; claim `review_kind`.
  - No CLI option and no advance step. `task_submission_cli.py` and
    `task_advance.py` do not call the security paths in this PR.
- **Tests:**
  - A canned Codex JSONL PASS or FAIL gives a COMPLETED security claim and one
    kind-security event. Replaying it creates no second event.
  - A security-shaped comment injected through `github_get`, with no claim,
    gives no event.
  - A security FAIL comment that contradicts a stored PASS does not change the
    outcome.
  - A Claude Reviewer and a Codex-family Developer are both refused.
  - A security body is not classified by the formal `_comment_verdict`, and the
    reverse also holds.
  - A binding mismatch is refused `VERDICT_BINDING_MISMATCH`.
  - Single writer: a source scan of `tools/llmtool/llmtool/` finds the
    security `review_kind` value written only in `dispatch_review`.
  - Precondition: `dispatch_review(kind="security")` at a head that touches no
    rule file, on a Task with no security claim, is refused
    `SECURITY_REVIEW_NOT_REQUIRED`. The record is unchanged, and the injected
    `create_d6` and `codex_runner` are never called. An unreadable file list
    is refused `SECURITY_REVIEW_REQUIRED_UNKNOWN` the same way.
  - Frozen rule (§3.4): a Task with a formal claim at `(N, H)`, where `H`
    touches no rule file, then a security claim at another head `H2` that
    touches a rule file. `security_required` at `H` stays false, and a
    dispatch at `H` (PR head moved back to `H` through the injected
    `github_get`) is refused `SECURITY_REVIEW_NOT_REQUIRED`.
  - Sticky rule: a security claim at `H0`, then a repair head `H1` that touches
    no rule file, gives required at `H1`. This holds both with no formal claim
    at `H1` and with a formal claim at `H1` appended after the `H0` security
    claim.
  - Exact head: a PR read, a file read and a second PR read whose head
    differs give unknown.
  - Rule-file cases use the real registry, not a stub, and cover:
    - an exact rule: a PR that changes only
      `tools/llmtool/worker-dispatch.json`;
    - a module the registry lists: a PR that changes only
      `tools/llmtool/llmtool/task_advance.py`, and one that changes only
      `tools/llmtool/llmtool/review_dispatch.py`;
    - one case for each of the four prefix rules and four glob rules listed
      in §2.5, for example `.github/workflows/ci.yml` for the `.github/`
      prefix and `tools/llmtool/llmtool/merge_train_ops.py` for the
      `merge_train*.py` glob. The PR re-reads the registry and adds a case
      for any rule added since `b4bcb11e`;
    - a rename whose `previous_filename` alone is sensitive;
    - the review-rules floor: `AGENTS.md`, `CLAUDE.md` and a
      `.claude/skills/` file;
    - fail closed, with the §3.6 classification: on a Task with no security
      claim and a PR whose only path is outside the review-rules floor,
      `sensitive_paths.is_sensitive` monkeypatched to raise, and to return
      `None`, makes `security_required` answer unknown (`None`), never
      `True` or `False`. `dispatch_review(kind="security")` there is refused
      `SECURITY_REVIEW_REQUIRED_UNKNOWN`, with the record unchanged and the
      injected `create_d6` and `codex_runner` never called;
    - the same monkeypatch on a PR that also changes `AGENTS.md` (floor), and
      on a PR with a second path for which the real registry answers `True`,
      gives `True`; on a Task with a sticky security claim it gives `True`;
    - a path the registry does not match, and no security claim, gives not
      required.
- **Invariants kept:** I1, I3, I5b, I6. No production caller exists, so no
  security claim can be written on `main` after this PR.

### PR 3: direct merge gate and reservation, train refusal, CLI, and migration

- **Observable outcome:** a PR whose head needs a security PASS no longer
  merges through llmtool without a bound PASS at that exact head.
  `task advance` refuses `MERGE_SECURITY_REVIEW_*`, and a merge train refuses
  `TRAIN_MEMBER_SECURITY_*` or `TRAIN_SECURITY_*`. The PM can produce the
  bound PASS with `review-dispatch --kind security` and
  `review-result --kind security`.
- **Files:**
  - `task_submission_cli.py`: `review-dispatch --kind security`,
    `review-result --kind security`, and the security prompt rendering
    (§3.3). These are the first production callers of the PR 2 code, so they
    land with the gates below.
  - `task_store.py` (not read): the `merge_reservation` field and its
    validation; the acquisition refusals (`MERGE_RESERVATION_CONFLICT`,
    `MERGE_RESERVED_BY_OTHER`); the `TASK_MERGE_RESERVED` fence in
    `compare_and_update` and `record_completion_event`; the single state
    transition with its fixed set of reasons (§3.7).
  - `task_advance.py`: `_merge_security_claim`, and its call in `_merge_once`
    on both paths. It uses `review_result.security_required` from PR 2,
    evaluated on the same record snapshot the reservation expects. The
    reservation replaces the expected-digest write at `:1639`, and the outcome
    writes update it. Reconciliation reads for `RESERVED` and `UNKNOWN`
    reservations. `related['security']` is not added yet (PR 4); `_merge_once`
    computes the answer itself.
  - `merge_train_ops.py`: `_member_unchanged` returns a refusal code or
    `None`, and adds the `security_required` refusal (which includes the
    exact-head reads) and the `merge_reservation` refusal. `_merge_locked`
    refuses with the member's code and adds the train PR delta check before
    the claim (§3.6 train route). No train phase, reservation or recovery
    state is added.
  - `merge_train_eligibility.py` (reported, not read): the new
    `security_admission`; `member_check` unchanged (§3.6 admission).
  - `merge_train_build.py` (reported, not read): `build_train` calls
    `security_admission` for every candidate before its `member_check`
    exclusion loop and refuses the whole build on the first code (§3.6
    admission). The PR adds both modules to its read and write paths and
    confirms `merge_train_build.py:204`–`:216` first. `merge_train.py` is not
    changed.
  - `review_dispatch.py` and `review_result.py`: map `TASK_MERGE_RESERVED`
    from the store to a refusal with that code. There is no caller-side
    check; the store is the gate.
  - Retiring the comment-posting part of `codex-sec-review-claude.sh`, or
    turning it into a wrapper around `review-dispatch --kind security`. The
    helper's path is UNKNOWN to this design and must be added to that PR's
    write paths.
- **Tests:** each of these cases is refused with its code:
  - A rule-file PR with only a formal PASS.
  - A rule-file PR with a formal PASS and a PASS-shaped security comment but
    no claim (the forgery case).
  - A newer security claim that is FAIL or UNKNOWN.
  - A file list that cannot be read.
  - An Owner exception path with no security PASS.
  - A PR that changes only `tools/llmtool/worker-dispatch.json` (an exact
    registry rule, outside the review-rules set) with a formal PASS and no
    security claim.

  These cases are allowed:
  - A bound security PASS at the exact head (merges, with an injected
    `gh_runner`).
  - A non-rule PR with no security claim (unchanged).
  - A PASS at an older head only does not count (refused).

  Train refusal (real member TaskStore on a pytest `tmp_path` store, shared
  fixtures from #2196; injected train store, `github_get` and `gh_runner`).
  On every refusal the test asserts that no train claim is written and that
  `gh_runner` is never called with `pr merge`:
  - A member that changes only `tools/llmtool/worker-dispatch.json`, with a
    formal PASS and no security claim, refuses the train
    `TRAIN_MEMBER_SECURITY_REVIEW_REQUIRED` with that member's Task ID.
  - The same member with a bound security PASS at its exact head is still
    refused `TRAIN_MEMBER_SECURITY_REVIEW_REQUIRED`. A PASS does not admit a
    member to a train.
  - A member with a bound security FAIL at its head is refused the same way.
  - A member that touches no rule file at its recorded head, but whose Task
    holds a security claim at an older head, appended before the formal claim
    at the recorded head (the sticky rule), is refused the same way.
  - A rule-file member with a PASS-shaped security comment and no claim (the
    forgery case on the train) is refused the same way.
  - A member whose file list is unreadable, or `PR_FILES_TOO_MANY`, or whose
    only path is outside the review-rules floor while
    `sensitive_paths.is_sensitive` is monkeypatched to raise, is refused
    `TRAIN_MEMBER_SECURITY_REQUIRED_UNKNOWN`. This matches the PR 2
    expectation that the same exception makes `security_required` answer
    unknown (§3.6, one classification).
  - A member PR whose head moves between the file list read and the re-read
    (injected `github_get`) is refused
    `TRAIN_MEMBER_SECURITY_REQUIRED_UNKNOWN`.
  - **No window after the final member check.** For a member that touches no
    rule file and has no security claim, the injected `gh_runner`, when it
    receives `pr merge`, first calls `dispatch_review(kind="security")` for
    that member at its recorded head. The dispatch is refused
    `SECURITY_REVIEW_NOT_REQUIRED`, and the member record is unchanged. A
    second run does the same with a new member head `H2` that touches a rule
    file. That claim is written, `security_required` at the recorded head is
    still false afterwards, and the merged train content is the recorded head.
  - A member Task that holds a `merge_reservation` and no `merge_attempt` is
    refused `TRAIN_MEMBER_CHANGED`.
  - A train PR whose own file list contains a rule file, while every member
    read reports none (injected `github_get`), is refused
    `TRAIN_SECURITY_REVIEW_REQUIRED`. An unreadable train PR file list is
    refused `TRAIN_SECURITY_REQUIRED_UNKNOWN`.
  - Admission, through `merge_train_build.build_train` with real candidate
    Task records and a spy on `build_candidate` (injected or monkeypatched;
    the eligibility and security checks are not stubbed):
    - **Three candidates:** candidate A changes only
      `tools/llmtool/worker-dispatch.json` and has a formal PASS; candidates
      B and C touch no rule file and pass `member_check`. The build is
      refused `TRAIN_MEMBER_SECURITY_REVIEW_REQUIRED` with A's PR and Task
      ID. `build_candidate` is never called, no two-member train of B and C
      is built and no train record is written. The same holds with A placed
      second and third in candidate order.
    - A candidate that needs a security review and that `member_check`
      would also exclude for another reason, next to two eligible
      candidates, gives the same whole-build refusal and not an exclusion.
    - A candidate with an unreadable file list, next to two eligible
      candidates, is refused `TRAIN_MEMBER_SECURITY_REQUIRED_UNKNOWN` the
      same way.
    - Three candidates that touch no rule file and hold no security claim
      build as today, and `member_check` exclusions for other reasons keep
      their current behaviour (regression).
  - The member refused above as a train member merges through single-PR
    `task advance` once it has a bound security PASS at its exact head
    (`_merge_once`, injected `gh_runner`).

  Train cases that are allowed:
  - A train whose members touch no rule file and hold no security claim
    merges as today. The existing `TRAIN_MEMBER_CHANGED` cases keep their
    code (regression).
  - A non-rule-file member with only a PASS-shaped or FAIL-shaped security
    comment, and no claim, is not refused, because a comment is not a claim.

  Reservation on the direct route, both orderings (real TaskStore on a
  pytest `tmp_path` store, shared fixtures from #2196; injected `gh_runner`):
  - **Update before the reservation:** a security `CLAIMED` claim (v92) is
    appended after the gate read, so `_merge_once` gets the stale record.
    The reservation is refused `MERGE_RESERVATION_CONFLICT`, and `gh_runner`
    is never called.
  - **Update after the reservation, before the merge call:** the injected
    `gh_runner`, before it returns, tries each fenced write: a claim append
    (`dispatch_review`), a claim transition, a settle, and a REVIEWER
    `record_completion_event`, all formal and security. Each is refused
    `TASK_MERGE_RESERVED`, and the stored record is unchanged.
  - An unfenced write (for example a repair claim) is still accepted while
    reserved.
  - Exclusion: a second direct attempt with another `operation_id` is
    refused `MERGE_RESERVED_BY_OTHER`.
  - Lifetime: a `gh_runner` that raises, with the PR still open at the head,
    leaves the reservation `UNKNOWN`, and the fence holds. A failed result
    write after a merge leaves it active, and the next reconciliation sets
    `MERGED`. A crash simulated after the reservation write and before the
    merge call leaves it `RESERVED` and fenced. No path releases it on
    elapsed time.
  - Recovery: a merged read at the head gives `MERGED`. A moved head, or a
    closed unmerged PR, gives `RELEASED`, after which a review write is
    accepted again. An open unmerged PR at the head stays fenced. A release
    write that fails leaves the reservation active. No recovery path calls
    `gh_runner` with `pr merge`.
  - CLI: `review-dispatch --kind security` at a non-rule-file head with no
    security claim is refused `SECURITY_REVIEW_NOT_REQUIRED`.
- **Invariants kept:** I3, I5, I5a and I5b (both routes and the first
  production writer in one PR), I6, I7.

### PR 4: advance routing and repair

- **Observable outcome:** `task advance` dispatches, records and repairs
  security reviews by itself, before the formal review. A bound security FAIL
  (the #2194/#2197 shape) drives a bounded repair instead of refusing
  `REVIEW_FAIL_EVENT_MISSING`.
- **Files:**
  - `task_advance.py`:
    - `related['security']` (from `review_result.security_required`, with
      the latest security claim and its bound outcome);
    - the `decide` security stage (§3.4);
    - the step bodies `DISPATCH_SECURITY_REVIEW`,
      `RECORD_SECURITY_REVIEW_RESULT` and `REPAIR_SECURITY_REVIEW`;
    - the publication-copy post, using `_caller_posts_verdict` unchanged;
    - `_merge_once` takes `related['security']` instead of computing the
      answer itself. The gate is unchanged.
  - `review_repair.py`: `_failed_security_event`; `kind` on `repair_review`;
    the packet `review_kind`; the `auto_review` kind; the repair acceptance
    text.
- **Tests:** `decide` table tests cover every row of §3.4 and check the
  following:
  - No formal `DISPATCH_REVIEW` happens while a bound security FAIL is at the
    head.
  - A rule-file head with no security claim gives `DISPATCH_SECURITY_REVIEW`
    before `DISPATCH_REVIEW`. A repair head after a security FAIL that drops
    the rule file still gives `DISPATCH_SECURITY_REVIEW` (sticky).
  - A non-rule-file head with no security claim falls through to the formal
    flow unchanged.
  - A head whose `required` answer is unknown (for example
    `sensitive_paths.is_sensitive` monkeypatched to raise for its only path)
    stops with `SECURITY_REVIEW_REQUIRED_UNKNOWN`. Neither
    `DISPATCH_SECURITY_REVIEW` nor `DISPATCH_REVIEW` is chosen.
  - The #2194/#2197 shape works: a bound security FAIL now repairs.
  - A comment-only security FAIL still refuses `REVIEW_FAIL_EVENT_MISSING`.
  - A formal FAIL and a security FAIL on one head count as one valid FAIL.
  - The auto limit applies to security repairs.
  - The `auto_review` re-dispatch is a security review at the next security
    version.
  - End to end on one Task: a rule-file PR goes from security dispatch to
    bound PASS, then formal PASS, then `_merge_once` merges (injected
    `codex_runner` and `gh_runner`). The same Task with a bound security FAIL
    never reaches the `pr merge` call.
- **Invariants kept:** I1, I3, I4, I5, I6. The merge gates from PR 3 are
  unchanged.

## 5. Migration

- **No backfill, no record rewrite.** Claims and events without `review_kind`
  are formal. No comment-only verdict is ever imported into TaskStore, because
  importing one would let comment text resolve a gate (I3).
- **Open PRs with comment-only security verdicts (#2194, #2197 and any other
  open PR; the full list is UNKNOWN):**
  - Before PR 3 lands, the PM lists every open PR that carries a comment-only
    security verdict, with its current head and whether that head touches a
    rule file (§3.6).
  - A PR whose current head touches a rule file is `required` by the
    rule-file part, whatever its comments say. From PR 3, `_merge_once`
    refuses it `MERGE_SECURITY_REVIEW_MISSING`, and a train refuses it
    `TRAIN_MEMBER_SECURITY_REVIEW_REQUIRED`, until a bound security PASS
    exists at its exact head.
    - Between PR 3 and PR 4 the PM runs
      `review-dispatch --kind security` and `review-result --kind security` at
      that head. The precondition admits it, because the head is required.
    - From PR 4, the next `llmtool task advance` does this by itself
      (`DISPATCH_SECURITY_REVIEW`).
  - A bound FAIL between PR 3 and PR 4 cannot be auto-repaired yet:
    `repair_review(kind="security")` arrives in PR 4. The PR stays unmergeable
    (fail closed) until PR 4 lands or the PM pushes a fix that gets a bound
    PASS. From PR 4 the bound FAIL drives repair.
  - The earlier PM comment stays as history. It is not read, it is not
    repaired from, and it does not make a head `required`.
  - Manual `task repair` from the old comment still refuses
    `REVIEW_FAIL_EVENT_MISSING`. That is correct, not a regression.
  - A PR whose current head no longer touches a rule file, and which has no
    bound security claim, is not `required`. Its comment-only FAIL does not
    carry over, because importing a comment would break I3. The precondition
    also refuses a voluntary security review on that head. The PM reports
    each such PR in the list above, and the Owner decides in PM chat whether
    it may merge (§6).
- **Version label overlap:** older comments may already say `v91`. New bound
  security claims also number from 91. This is safe for two reasons:
  security classification never reads comments, and the bound publication copy
  carries the distinct security marker and binding line. The only reader of
  comment version labels, `_may_be_review_verdict`, checks formal versions
  (< 91) only.
- **Before PR 3:** PR 1 and PR 2 add no production writer of security
  records, so they change no merge outcome. Rule-file PRs merge under the
  existing PM convention until PR 3. That is the starting state, not a window
  this design opens (§4).
- **PR 3 rollout:** open rule-file PRs without a bound security PASS at their
  head are refused `MERGE_SECURITY_REVIEW_MISSING`. Until PR 4 the PM runs the
  bound review through the CLI. From PR 4, advance runs it.
  - Open or queued merge trains that hold a member needing a security review
    are refused `TRAIN_MEMBER_SECURITY_REVIEW_REQUIRED`, whatever that
    member's security state. The PM rebuilds the train without that member,
    and the member merges through its own single-PR `task advance` after a
    bound security PASS. Nothing is imported from comments.
  - The registry (§3.6) covers more than the review-rules set, for example
    llmtool modules. Open PRs that touch only registry paths need a bound
    security review too. Their number is UNKNOWN here. The PM lists them
    before PR 3 lands.
- **Existing merge attempts at PR 3 rollout:** a Task with `merge_attempt` in
  `CLAIMED` or `UNKNOWN` state and no `merge_reservation` is treated as
  holding an active direct reservation for that PR and head (fail closed).
  It is reconciled by the reads in §3.7. No record is rewritten in advance.
  Train records gain no new field, so existing train states need no
  migration. The PM deploys PR 3 when no merge or train operation is in
  flight. Whether one is in flight is checked at that time; it is UNKNOWN
  here.
- **Merged PRs:** no retroactive action.
- **Rollback:**
  - Reverting PR 4 removes only advance automation. The PR 3 gates still
    hold, and the PM runs the CLI again.
  - Reverting PR 3 removes the gates, the fence and the CLI together, so
    nothing can write a new security claim without a gate. A stored
    `merge_reservation` field must then be ignored, or the revert must wait
    until none is active. Which of the two applies depends on the TaskStore
    schema (UNKNOWN here).
  - PR 4 must be reverted before PR 3, and PR 3 before PR 2.
  - Stored security records that remain are ignored for formal purposes by
    the PR 1 readers, so PR 1 must be reverted last, if at all.

## 6. Out of scope

- A Claude, or any non-Codex, security Reviewer route. A Codex-family
  Developer (for example an OpenCode GPT model) is refused
  `SECURITY_REVIEWER_SAME_FAMILY`, and its rule-file PR stays unmergeable until
  the PM or Owner decides.
- Changes to formal review semantics, the Claude `DISPATCHED` relay
  (`review_transcript.unposted_verdict`), or `_comment_verdict`'s author check.
- Post-merge closure on the train path (`_merged_review_target`,
  `_train_member_merged`, `_closed_train_member_head`) stays formal-only. It
  closes Tasks after a merge and does not decide whether to merge. The train
  refusal itself is in scope (§3.6, PR 3).
- **Train-level security enforcement is a later design.** In this design a
  merge train never merges a PR that needs a security review, even with a
  bound security PASS. Such PRs merge only through single-PR `task advance`
  (§3.6). The refusal has no time window (§3.6, I5a), so the later design is
  a feature, not a fix. A later design may let a train merge members with a
  bound security PASS. That would need a fence across several member Tasks,
  because a required member's newest security verdict can still change after
  a check, and its own crash recovery. It would touch at least these
  `merge_train_ops.py` functions:
  - `merge_train` and `_acquire_operation_lock` (exclusion across trains and
    against direct merges of the same member);
  - `_merge_locked` (per-member security gate and member fencing before the
    train claim and merge call);
  - `_member_unchanged` (`_merge_security_claim` at the member head instead of
    the refusal);
  - `_recover_claimed`, `_resolve_unknown` and `_record_unknown` (releasing
    or settling member fences after an ambiguous train merge);
  - `_finish_merged` (marking member fences merged);
  - `_provenance` (recording each member's security version).

  It would also touch the admission in `merge_train_build.build_train` and
  `merge_train_eligibility` (reported, not read).
- Merges made outside llmtool (manual GitHub merges, branch protection).
- Completion gate semantics (`run_task_complete`, `PM_EVIDENCE_READY`). PR 1
  only filters their claim readers by kind (the `RUN_TASK_COMPLETE` selector,
  `_newer_claim_pending` and formal acceptance), so a security claim cannot
  block or misdirect formal completion. No security condition is added to
  completion.
- Timeout-based or PM-comment-based release of a merge reservation, and a
  retry from a stale `RESERVED` reservation (§3.7).
- Security disputes and a security-specific dispute arbiter. `task dispute
  --kind security` is refused `DISPUTE_KIND_UNSUPPORTED` (§3.8). The existing
  per-head dispute block applies to both kinds.
- Requiring security review for every PR, or changing the contents of the
  sensitive-paths registry. This design reads the registry as it is; changes
  to it follow its existing process and are Owner decisions.
- Whether an Owner exception may waive the security gate. This design keeps the
  gate on that path too (fail closed) until the Owner decides.
- Importing or backfilling historic comment-only verdicts.
- A voluntary security review of a head that is not `required`, and a PM
  marker that makes a head `required`. The §3.3 precondition refuses the
  first, and that refusal is what keeps the train route free of a time
  window. A later design that adds such a marker must also keep `required`
  frozen once a formal claim exists (§3.4). For example, it could allow the
  marker only before the first formal claim at that head. Until then, the
  Owner decides case by case in PM chat (§5).

## 7. Review findings and where they are resolved

Source limits. The texts of the codex-reviewer reviews (PR #2205 v2, v3 and
v4, and PR #2211 v1) are not in this Task's read scope. This table maps each
finding as this document's repair notes record it (the header, "per review
v2" in §2.5, "after formal review v4 F1"), together with the Task acceptance
items that restate the open #2211 v1 points. It also maps the findings of
review v2 of PR #2220, this replan's PR, as given in the repair dispatch;
that review named #2211 v1 F2. Other finding IDs are not recorded in the
readable sources, so the table names the topic instead of guessing an ID.
The PM checks the table against the review comments
before the formal review. Any finding the table does not cover is UNKNOWN
here and must be returned as a repair item.

| Review | Finding (as recorded) | Status | Resolved in |
|---|---|---|---|
| #2205 (issue #2202, CWE-345) | A comment-only security verdict can be forged and opens the gate | Resolved | §3.3 (verdict only from a COMPLETED Codex claim), §3.6 (gate reads TaskStore only), I3 |
| #2205 (#2194, #2197) | A security FAIL cannot drive bounded repair (`REVIEW_FAIL_EVENT_MISSING`) | Resolved | §3.5, PR 4 |
| #2205 v2 / v3 (reported facts) | Formal readers would treat security records as formal: completion selector, `_newer_claim_pending`, formal acceptance, next version, `_dispute_fail_verdict`, `withdrawn_findings` | Resolved | §2.8, §3.1, §3.2, §3.8, I1, PR 1 |
| #2205 v2 | The rule-file set must be the existing registry (`AGENTS.md:113`, `tools/llmtool/sensitive-paths.json`), not a hand list | Resolved | §3.6 (rule file set), PR 2 registry tests |
| #2205 (window) | A review write can land between the final merge check and `gh pr merge` on the direct route | Resolved | §3.7 (reservation and TaskStore fence), I7 |
| #2205 v4 F1 | Merge trains bypass any gate added only to `_merge_once` | Resolved | §2.6, §3.6 (train route: refuse, do not gate), I5a, PR 3 |
| #2211 v1 (Task acceptance 2) | A train could merge a member when a security claim is first created by a manual dispatch between the final member check and the merge call (the "known gap" of the #2211 revision) | Resolved | §3.3 (precondition), §3.4 (order-based, frozen `required`), §3.6 ("Why no time window"), I5a, I5b, PR 3 window test |
| #2211 v1 (Task acceptance 2) | Rollout window: the old PR order had an ungated period in which bound security claims could be written while no merge route enforced them | Resolved | §4 (order: PR 2 has no caller; PR 3 lands the CLI with both gates), §5 |
| #2211 v1 (Task acceptance 3) | Migration of PRs that already carry comment-only verdicts | Resolved | §5 (list before PR 3, CLI then advance, no import, the dropped-rule-file case to the Owner) |
| #2211 (exact head) | `_pr_files` reads the current file list, not the list at a head | Resolved | §3.4 (PR, files, PR reads in `security_required`), §3.6 train PR delta |
| #2211 v1 F2 | Train admission was planned in the wrong module. Admission runs in `merge_train_build.build_train` through `merge_train_eligibility.member_check`, which excludes refused candidates before `build_candidate` | Resolved | §2.6 (reported admission path), §3.6 admission (`security_admission` before any exclusion, whole-build refusal), PR 3 files (both modules) and the three-candidate tests |
| #2220 v2 F1 | The admission plan still named `merge_train.py`. With one security-required and two eligible candidates, changing only that module could not refuse the whole build. #2211 v1 F2 was missing from §7 | Resolved | §2.6, §3.6 admission, PR 3 files and admission tests (three candidates, in every order, `build_candidate` never called, no train record), §6, this table |
| #2220 v2 F2 | The plan classified a `sensitive_paths.is_sensitive` exception two ways: a rule-file match (§3.6, PR 2 test) and unknown (PR 3 train test) | Resolved | One classification: an exception or a non-boolean answer is unknown, outside the review-rules floor (§3.6 rule file set, §3.4 combining order and table row). The PR 2 test (unknown, dispatch refused `SECURITY_REVIEW_REQUIRED_UNKNOWN`), the PR 3 train test (`TRAIN_MEMBER_SECURITY_REQUIRED_UNKNOWN`) and the PR 4 routing test now agree |

## 8. Implementation notes (#3628)

- `#3628` enables bound security review dispatch, result recording, and bounded repair across `task_store.py`, `review_dispatch.py`, `review_result.py`, and `review_repair.py`:
  - `task_store.py`: `record_completion_event` accepts `review_kind='security'`, and `_update_record` allows `review_kind='security'` `CLAIMED` appends and `CLAIMED -> UNKNOWN | COMPLETED` transitions (without `DISPATCHED` or `comment_result`).
  - `review_dispatch.dispatch_review`: accepts `kind='security'` for versions `91..9999` (enforcing `codex-reviewer` and cross-family separation), validates the structured `security_review_verdict` and `LLMTOOL-SECURITY-REVIEW-BINDING v1` lines, and records a bound `COMPLETED` claim without changing `formal` behaviour.
  - `review_result.record_review_result`: accepts `kind='security'`, validates `COMPLETED` security claims with `_security_verdict` and `SECURITY ACCEPT`, records `REVIEW_PASS`/`REVIEW_FAIL` under `session_id='secreview-' + event_id` with `review_kind='security'`, never calls `github_get`, and preserves `REVIEW_RESULT_CLAIM_MISSING`, `REVIEW_RESULT_CLAIM_INVALID`, and `REVIEW_RESULT_INVALID` refusals.
  - `review_repair.repair_review`: accepts bound security `REVIEW_FAIL` events via `_failed_security_event` (supporting `kind=None | 'security' | 'formal'`) on `ROOT`, `CHILD`, and `REPLAN` Tasks, counting once toward the repair cap without reading GitHub comments.
