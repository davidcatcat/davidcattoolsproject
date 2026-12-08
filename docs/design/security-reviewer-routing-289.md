# Security reviewer routing for any formal Reviewer (#289)

Status: design only. No code, test, policy or rule file is changed by this
note. It is input for the PM to dispatch the Tasks in section 9.

Owner decisions this note serves (relayed on #289):

- c7505501223: security reviews of OpenCode Developer work go to the Claude
  Reviewer.
- c7505596682: 「不要用程式綁死用哪個ai和model,程式要能通用」 (do not
  hard-wire in code which AI or model is used; the code must be general).

Source state read: the D6 worktree at the Task's `source_sha` `3c090b49`
(the head of `main` named by the Task). Git was not used, so "verified against
main" means: read at that SHA as the Task states it; anything beyond is
UNKNOWN. Line numbers below are at that SHA. Behaviour is read from the code,
not observed at run time. No test was run.

Read limits: this note read only the Task `read_paths`. Where a needed fact
lives outside them (`task_store.py`, `task_submission_cli.py`,
`task_review.py`, `worker_availability_quota.py`, `review_session_stop.py`,
role and route configuration), the note says UNKNOWN and puts the file in the
read list of the Task that needs it. Test files are named only from a file-name
search; their contents were not read.

## 1. Principle: no reviewer or model fixed in code

After the Tasks in section 9:

- **Which Reviewer** reviews security for a Task comes from configuration only
  (`tools/llmtool/policy.json`, section 4). Code holds no rule of the form
  "security means codex-reviewer". An explicit PM request may name any formal
  Reviewer key that passes the same checks.
- **Which model** a Reviewer runs already comes from the roles registry, not
  from code: `review_dispatch._review_default_model` and `_review_model`
  (`review_dispatch.py:280-300`) read the role's configured default and admit
  it through `role_config.check_registry_model`; there is no fallback model.
  This note changes nothing there.
- **Family separation stays enforced** for every author route and review
  kind: the Reviewer's family must differ from every family that wrote the
  reviewed head (`reviewer_families.head_writer_families`,
  `reviewer_families.py:152-179`; `reviewer_allowed_for_families`,
  `reviewer_families.py:182-194`). A same-family choice refuses
  `SECURITY_REVIEWER_SAME_FAMILY` (kept, `review_dispatch.py:392-393`).
- What code still holds are **closed lists that describe routes**, not
  choices: the known Reviewer keys (`repair_policy.FORMAL_REVIEWER_KEYS`,
  `repair_policy.py:40`), the family of each key
  (`reviewer_families.REVIEWER_FAMILIES`, `reviewer_families.py:6-11`), the
  marker actor of each key (`review_dispatch._REVIEWER_ACTORS`,
  `review_dispatch.py:316-318`) and whether a route's adapter can return a
  security verdict (section 6). Adding a Reviewer route means adding it to
  those lists; choosing it for security is configuration.

## 2. Today: every place that names one Reviewer for security

Every place in `main` (within the read list) where the security path assumes
the Codex Reviewer or its synchronous COMPLETED result:

| # | Place | What it assumes |
| --- | --- | --- |
| S1 | `review_dispatch._select_reviewer`, `review_dispatch.py:384-398` | For `kind == KIND_SECURITY` an explicit request other than `codex-reviewer` refuses `REVIEWER_NOT_ALLOWED` (388-389), and the chosen key is the literal `'codex-reviewer'` (390). |
| S2 | `review_result._SECURITY_VERDICT_MARKER`, `review_result.py:20-22` | The security marker regex accepts only `actor=Codex`. |
| S3 | `review_result._codex_security_pass`, `review_result.py:74-85` | A security PASS header must be the literal `actor=Codex` marker. |
| S4 | `review_result._security_verdict`, `review_result.py:103-105` | Eligibility is "no writer family is `codex`", the Codex family named directly, instead of the family of the verdict's own Reviewer. |
| S5 | `task_advance._verdict_marker_status`, `task_advance.py:3792-3805`, used by `_security_comment_code` (`task_advance.py:3808-3885`) | Reads the security marker through S2, so a security comment with another actor has no marker; at 3866-3869 a `PASS` then gives `MERGE_SECURITY_REVIEW_UNKNOWN` and `FIX`/`FAIL`/`BLOCKED` give `MERGE_SECURITY_REVIEW_NOT_PASS`. |
| S6 | `review_result.record_review_result`, `review_result.py:1082-1102` | Only a COMPLETED claim (the Codex shape) or a formal claim (comment read, 1085) yields a verdict. A DISPATCHED security claim reads nothing: `NOT_READY`, or `REVIEW_BLOCKED` once `reviewer_session_done` is true. |
| S7 | `review_dispatch.dispatch_review`, `review_dispatch.py:3328-3335` | The Claude Reviewer path ends `DISPATCHED`; only structured routes (Codex, AGY) end `COMPLETED` with `review_result` (3336-3351). Nothing later turns a DISPATCHED security claim into COMPLETED. |
| S8 | `review_transcript.select_verdict` and `_exact_header`, `review_transcript.py:250-298` | `unposted_verdict` admits security claims (305) but the block selection requires the formal marker (`task_completion._VERDICT_MARKER`) and the formal `LLMTOOL-REVIEW-BINDING` line, so a Claude security block is never selected. |
| S9 | `review_dispatch._dispatch_agy` and `_parse_agy_review`, `review_dispatch.py:1745-1830`, `1833` | No `kind` parameter; the AGY reply must carry the formal marker and formal binding (1808-1812). The AGY route cannot return a security verdict. (Route capability, not a choice; see section 6.) |
| S10 | `task_advance` DISPATCH step, `task_advance.py:10368-10378` | Selects the Reviewer with `review_dispatch._select_reviewer(record)`, i.e. the formal kind, and passes it as `reviewer=` whatever the version. For a security version (91+) a formal choice of `claude-reviewer` hits S1. |
| S11 | `review_dispatch._parse_codex_review_inner`, `review_dispatch.py:775-809` | Writes `actor=Codex` into the security marker. This is the Codex adapter writing its own actor and stays; listed for completeness. |
| S12 | `.claude/skills/ai-team-delivery/formal-verdict.md:63-65` | Rule text still says security verdicts are not dispatchable (stale since #3628). Rule file; changed only in Task 4 with approval. |
| S13 | `AGENTS.md:60`, `AGENTS.md:64` | Name `codex-reviewer` as the usual formal Reviewer for non-Claude work. General formal rule, not security-specific; no change proposed here. |

Places that are already reviewer-neutral and stay as they are:
`task_advance._merge_security_claim` (`task_advance.py:3892-3982`, reads
claim state and stored verdict only), `review_result._completed_claim_result`
(`review_result.py:750-801`, delegates to S4), `review_repair._failed_security_event`
(`review_repair.py:701-769`, reads the COMPLETED claim), `review_result.is_lost_security_attempt`
(`review_result.py:169-205`), `review_result.security_required`
(`review_result.py:208-282`), and the security binding line
`review_result._SECURITY_BINDING` (`review_result.py:23-25`).

Outside the read list: whether `task_store.py`, `task_submission_cli.py`
(`run_task_review_prompt`, the `task review-result` command at the call sites
a file search showed near lines 3741 and 3781) or `task_review.py` name a
Reviewer for security is UNKNOWN. Task 2 and Task 4 read them.

## 3. Why only changing the choice would loop (#3821)

This note did not read #3821 and does not restate its trace. The code
conditions that let a security dispatch repeat while a Claude claim is still
open are:

1. **No step waits on a security claim.** Since #3801, `decide` and
   `_head_review_claim` drop every security claim (`task_advance.py:5410-5428`,
   `6895-6898`). A DISPATCHED Claude security claim therefore picks no step.
2. **`dispatch_review` holds nothing.** Its security branch
   (`review_dispatch.py:3104-3117`) checks only "no formal claim at this head"
   and `security_required`. The prior-claim check (3043-3087) matches only the
   same version. A call with the next version while v91 is DISPATCHED writes a
   new claim (3199-3208).
3. **Versions keep climbing in the security space.** `_next_version`
   (`task_advance.py:5518-5533`) returns one above every version unless the
   head has a COMPLETED security PASS (`_security_pass_at_head`, 5505-5515).
   An open DISPATCHED claim is never a PASS, so each new attempt is 92, 93, ...
4. **The open claim is never collected** (S6, S7, S8), so it never becomes
   the PASS that would end condition 3.
5. **The stop advance shows is misleading.** At DISPATCH_REVIEW the merge-gate
   reader runs (`task_advance.py:10196-10212`); a non-COMPLETED security claim
   gives `MERGE_SECURITY_REVIEW_NOT_PASS` (3934-3935), i.e. "fix the security
   findings", for a review that is merely still running. A formal dispatch
   meanwhile refuses `SECURITY_REVIEW_REQUIRED` (`review_dispatch.py:3150-3151`).
   Both invite another security dispatch by hand or by any other caller.

The design removes conditions 1, 2 and 4 (sections 5 and 8) and keeps 3 and 5
harmless: no new security version can be written at a head while one is open.

## 4. (b) Selection rule and where it is configured

**Recommendation: one new optional policy key**
`security_reviewer_by_author_route` in `tools/llmtool/policy.json`, a map from
Developer route to Reviewer key, validated exactly like
`formal_reviewer_by_author_route`: known routes only
(`repair_policy.AUTHOR_ROUTE_NAMES`, `repair_policy.py:47`), known Reviewer
keys only, and every static same-family pair refused
(`repair_policy.SAME_FAMILY_ROUTE_REVIEWERS`, `repair_policy.py:48-50`;
`repair_policy_limits._author_route_map_ok`, `repair_policy_limits.py:42-48`).
`load_policy` adds the key to its allowed set (`repair_policy_limits.py:61-64`)
and a getter `security_reviewer_by_author_route()` mirrors
`formal_reviewer_by_author_route()` (`repair_policy_limits.py:98-105`).

Value that implements c7505501223: `{"opencode": "claude-reviewer"}`.
`policy.json` is a rule file, so this value lands only in Task 4, as an
approved rule change recorded by the PM; until then the key is absent.

Why not reuse an existing key: `formal_reviewer_by_author_route` would also
move OpenCode's formal (functional/QA) review, and AGENTS.md keeps security and
general review as distinct gates (`AGENTS.md:66`). `formal_reviewer_order` is a
preference list, not a per-route decision.

Selection for `kind == KIND_SECURITY` (replaces `review_dispatch.py:384-398`):

1. Writer families: `task_completion._head_writer_families`
   (`task_completion.py:1230-1237`); `None` refuses
   `REVIEWER_FAMILY_UNSUPPORTED` (unchanged, `review_dispatch.py:380-383`).
2. Explicit request: the key must be in `_FORMAL_REVIEWERS`, cross-family
   (`SECURITY_REVIEWER_SAME_FAMILY`), allowed by `worker_dispatch.evaluate`
   (`REVIEWER_NOT_ALLOWED`), not quota-blocked (`WORKER_QUOTA_UNAVAILABLE`),
   and its route must return security verdicts (section 6,
   `SECURITY_REVIEWER_ROUTE_UNSUPPORTED`). No key is refused for its name.
3. Implicit: the mapped key for the Task's Developer route
   (`worker_dispatch.stored_worker_id`, as `_mapped_reviewer` does at
   `review_dispatch.py:363`). If it is cross-family, allowed, not quota-blocked
   and security-capable, it is chosen. Unlike the formal path, there is **no**
   "eligible codex-reviewer takes precedence over a mapped claude-reviewer"
   override (`review_dispatch.py:404-412`, #3572 formal only): that override
   would undo c7505501223.
4. Otherwise (no mapping, or the mapped key is not eligible): the candidates
   are `formal_reviewer_order` (`policy.json:19`) in order, minus
   `agy-reviewer` (explicit only, as today) and minus same-family and
   non-capable keys; the first allowed, not quota-blocked key is chosen; all
   quota-blocked refuses `WORKER_QUOTA_UNAVAILABLE`, else `REVIEWER_NOT_ALLOWED`.
5. No order and no mapping: refuse `SECURITY_REVIEWER_UNCONFIGURED`. There is
   no code default list for security (the formal path's code default at
   `review_dispatch.py:417` is not copied).

Effect with today's `policy.json` plus the Task 4 value: Claude-authored work
gets `codex-reviewer` (Claude excluded by family), as today; OpenCode work gets
`claude-reviewer`, or `codex-reviewer` from the order when Claude is not
allowed, quota-blocked or same family with the recorded run model; `gw-agent`
work gets `codex-reviewer` from the order, as today.

The same family check also applies at reading time (section 7), so a wrong
configuration can never yield an accepted verdict.

`task_advance` must stop passing a formal choice into a security dispatch
(S10): it selects with `kind` derived from the version it is about to use
(`review_classify.classify_version_space`, the rule `dispatch_review` uses at
`review_dispatch.py:3020-3024`).

## 5. (a) Collecting a finished dispatched security claim, and the hold

### 5.1 The collector

New module `tools/llmtool/llmtool/review_security_collect.py` (Task 2), one
public function `collect_security_claim(store, task_id, *, executor_task,
pr_number, version)`. It turns one finished DISPATCHED security claim of a
route that ends DISPATCHED (today the Claude Reviewer) into **the same
COMPLETED claim shape the Codex path writes** in `dispatch_review`
(`review_dispatch.py:3333-3359`):

```
state: COMPLETED
review_result: {task_id, run_id, contract_digest, head, verdict, review_text}
usage | usage_unknown
```

so every later reader keeps one form: `_completed_claim_result`, the merge gate
`_merge_security_claim`, `_security_pass_at_head`, `_next_version`,
`is_lost_security_attempt` and `review_repair._failed_security_event` read it
exactly as they read a Codex security claim today.

Steps (all reads through `review_classify`, so the #2680 guard needs no new
baseline row):

1. Find the one claim with `_claim_for(..., kind=KIND_SECURITY)`
   (`review_result.py:611-647`). It must be `DISPATCHED`, have a string
   `native_session_id` and `reviewer_task`, and its Reviewer D6 registration
   must bind that session (`review_result._reviewer_session_bound`,
   `review_result.py:713-729`) and name a Reviewer key whose route ends
   DISPATCHED. Anything else: `NOT_APPLICABLE`, nothing written.
2. Read the session state through `review_transcript.unposted_verdict`
   (`review_transcript.py:301-339`) after Task 1 makes its block selection
   kind-aware (section 6.2). Not ENDED: return `NOT_READY` (the hold in 5.2
   continues). BLOCKED waiting on approval: return the existing
   `REVIEWER_WAITING_APPROVAL` code, nothing written.
3. ENDED with exactly one bound security block: classify it with the
   generalised `_security_verdict` (section 7). Screen the text with the same
   screen `dispatch_review` uses (`task_submission_cli._screen_text`,
   `review_dispatch.py:3339-3346`); a screen refusal stores `BLOCKED` with
   empty text, the existing withheld form. Store the verdict word the block's
   status line carries (`PASS`, `FIX`, `FAIL`, `BLOCKED`) and require the
   stored word and the classifier to agree on PASS versus not-PASS, the check
   `_completed_claim_result` applies later (`review_result.py:789-794`).
4. ENDED with no bound block or several: write `UNKNOWN` with a fixed
   `failure_reason` from the existing closed set
   (`review_dispatch.REVIEW_FAILURE_REASONS`, `review_dispatch.py:66-76`:
   `NO_FINAL_MESSAGE` for none, `VERDICT_AMBIGUOUS` for several,
   `REVIEW_BINDING_LINE_MISSING` for a block that names the binding but is not
   exact). Never write a verdict the transcript does not hold.
5. Write with `compare_and_update` against the record's
   `review_dispatch_claim` (the pattern at `review_dispatch.py:3360-3362`); a
   lost race re-reads and returns the stored state, so the write happens at
   most once. Attach transcript usage or `usage_unknown` as
   `_record_claude_claim_usage` does (`review_result.py:837-894`).
6. After the write, stop the Reviewer background session as
   `record_review_result` does (`review_result.py:1169-1177`).

The store must accept `DISPATCHED -> COMPLETED` (with the `review_result`
shape above) and `DISPATCHED -> UNKNOWN` (with a fixed `failure_reason`) for a
security claim. The #2680 inventory (section 4.4, at an older SHA) lists
neither transition; current `task_store.py` is outside this note's read list,
so whether they are refused today is UNKNOWN. Task 2 owns `task_store.py`.

### 5.2 The step that collects, and the hold

The step is in `task_advance.decide` (Task 3), **ahead of** the formal
matching at `task_advance.py:6895-6898`. It reads security claims at
`(pr, head)` through `review_classify.classify_item_kind == KIND_SECURITY` and
never returns a formal step for them, so the #3801 rule (a security claim never
picks the formal step) is kept.

Open security claim (the hold rule, one function shared by advance and
dispatch):

| Claim state | Open? |
| --- | --- |
| `CLAIMED` | open (may be running) |
| `DISPATCHED` | open until collected |
| `UNKNOWN` with no `failure_reason`, and a `native_session_id` or a `bind_failure_reason` | open (the session may live on; the rule of `_older_attempt_may_be_live`, `task_advance.py:5537-5552`) |
| `UNKNOWN` with a fixed `failure_reason` | ended (written only after the run ended, by `dispatch_review` or the collector) |
| `UNKNOWN` with no session, no bind failure and no `failure_reason` | ended (process lost or quota before start) |
| `COMPLETED` | ended |
| a lost attempt by `is_lost_security_attempt` | ignored, as in the merge gate (`task_advance.py:3926-3928`) |

Steps chosen from security claims at the head:

- an open `DISPATCHED` claim: `COLLECT_SECURITY_RESULT`, which calls the
  collector. `NOT_READY` becomes `SECURITY_REVIEW_PENDING` (a stop that
  dispatches nothing);
- any other open claim: `SECURITY_REVIEW_PENDING`;
- a `COMPLETED` security claim whose REVIEWER event is not stored:
  `RECORD_SECURITY_RESULT`. It posts the stored text once through the existing
  receipt path (`review_dispatch._ensure_verdict_posted`,
  `review_dispatch.py:2679`, the replay path at 3066-3071; the security binding
  and marker are already handled at 2489-2490 and 2503-2504), then calls
  `record_review_result(kind=KIND_SECURITY, version=N)`, whose COMPLETED branch
  records the `secreview-` event (`review_result.py:1082-1084`, `1141-1147`).
  "Stored" means the event id from `_completed_claim_result` is among the
  head's events. This also records Codex security results that today need the
  manual `task review-result --version 9N` (see `_is_security_claim`
  docstring, `task_advance.py:5413-5415`);
- a quota-stopped claim: section 8;
- nothing open and every result recorded: fall through to today's logic
  unchanged (formal matching, `_pre_review_action`, the merge-gate check at
  DISPATCH_REVIEW).

**Hold at the single writer** (Task 4): in `dispatch_review`'s security branch
(`review_dispatch.py:3104`), before the claim is written (3199-3210), refuse
the new code `SECURITY_REVIEW_IN_PROGRESS` when another security claim at the
same PR and head is open by the table above. The same-version branch
(3043-3087) runs first and is unchanged, so a call for the open claim's own
version still turns a stale `CLAIMED` into `UNKNOWN` (3073-3086) and never
deadlocks. The refusal writes nothing, so no version is used up.

`dispatch_review` is the only writer of review claims in the read list (the
claim is built at `review_dispatch.py:3199-3203`); its callers are advance
(`task_advance.py:10359-10400`), the repair auto-review
(`review_repair.py:2127-2138`, a new head only) and the CLI. The hold therefore
covers every caller.

### 5.3 Why this cannot loop

1. At most one security claim per head is open: the hold refuses a second one
   at the only writer, before it writes.
2. An open claim only moves forward: `DISPATCHED` to `COMPLETED` or `UNKNOWN`
   by the collector, `CLAIMED` to `UNKNOWN` by the same-version dispatch. No
   path moves a claim back to open.
3. The collector writes once (compare-and-update on the claim list); the event
   id is deterministic (`review_result.py:795-800`) and
   `record_completion_event` replays an existing id without creating one, so
   `RECORD_SECURITY_RESULT` is chosen at most until the event exists. This is
   the guard #3801 lacked when the formal step re-recorded a security claim.
4. Advance never dispatches a security version itself in this design. After a
   PASS, `_security_pass_at_head` is true and the next dispatch is formal
   (#3795, `task_advance.py:5527-5532`). After a non-PASS (COMPLETED FIX, FAIL,
   BLOCKED, or an ended UNKNOWN), the merge gate keeps refusing at that head
   (unchanged, `task_advance.py:3934-3947`) and the work moves to a new head
   through repair, bounded by the existing repair limits.
5. A pending review is a stop (`SECURITY_REVIEW_PENDING`), not a refusal that
   names "fix the findings" (condition 5 of section 3).

## 6. (c) Security prompt and verdict format for any Reviewer

### 6.1 Format

The same four lines as the Codex security verdict, with the actor of the
Reviewer that wrote it:

| Line | Form | Code today |
| --- | --- | --- |
| Marker (first non-blank line) | `<!-- activity: type=security_review_verdict actor=<Actor> target=PM status=(PASS\|FIX\|FAIL) -->` where `<Actor>` is the value `_REVIEWER_ACTORS` gives the Reviewer's key (`Claude`, `Codex`, `AGY`) | S2, Codex only |
| Status (second line) | `Verdict: (PASS\|FIX\|FAIL\|BLOCKED) \| Version: vN \| HEAD: <40 hex>`, N from 91 to 9999 | `review_result._VERDICT_VERSION_HEAD`, `review_result.py:15-16`, unchanged |
| Binding (whole line, anywhere after the marker) | `LLMTOOL-SECURITY-REVIEW-BINDING v1 task=<32 hex> run=<32 hex> contract=<64 hex> head=<40 hex>` | `review_result._SECURITY_BINDING`, unchanged |
| Accept (PASS only) | `SECURITY ACCEPT` | `review_result.py:82`, unchanged |

A PASS needs marker status `PASS`, status line `PASS`, the exact accept line
and the exact binding line; anything else bound is a non-PASS; anything
unbound is ignored. This is the Codex rule (`review_result.py:121-138`) with
the actor taken from the marker.

The marker regex keeps the status as its first group (the actor group is
non-capturing; a separate helper returns the actor), so
`task_advance._verdict_marker_status` (`task_advance.py:3802-3804`, reads
`group(1)`) keeps working without an edit to `task_advance.py` in Task 1.

### 6.2 Prompt and delivery

- The prompt is already built for any route: `_render_review_prompt`
  (`review_dispatch.py:2972-3000`) rewrites the formal prompt into the
  security markers, binding and accept line and adds the security focus.
  Whether the rendered marker template names the dispatched Reviewer's actor
  depends on `task_submission_cli.run_task_review_prompt`, which is outside
  the read list: UNKNOWN. Task 4 checks it and makes the template name that
  Reviewer's actor.
- Codex: unchanged (JSON reply, `_parse_codex_review_inner`).
- Claude: no JSON envelope. The Reviewer is read-only and cannot post; its
  verdict is the one block in its transcript. Task 1 makes
  `review_transcript.select_verdict` and `_exact_header` kind-aware: for a
  security claim they require the security marker and the security binding
  line (instead of the formal ones at `review_transcript.py:253-256`,
  `278-288`) and classify with the generalised `_security_verdict`. The
  "FAIL needs findings" rule (`review_transcript.py:294-297`) applies to
  security too.
- AGY: no security support (S9). Section 4 refuses an AGY key for security
  with `SECURITY_REVIEWER_ROUTE_UNSUPPORTED` until an AGY security adapter
  exists. That is a capability statement about the adapter, not a choice;
  adding the adapter is outside these Tasks.

## 7. (d) Reader eligibility by family, in general terms

`review_result._security_verdict` (S4) decides eligibility from the verdict's
own Reviewer:

1. Read the actor from the marker (the closed actor list of section 6.1).
2. Map it to the Reviewer key with `review_dispatch._ACTOR_REVIEWERS`
   (`review_dispatch.py:318`), then to its family with
   `reviewer_families.REVIEWER_FAMILIES`.
3. Accept only when `reviewer_families.reviewer_allowed_for_families(writer
   families, key)` is true, where the writer families come from
   `task_completion._head_writer_families(task, store)` as today
   (`review_result.py:103`). Unknown actor, unknown family or unknown writer
   families return `None` (skipped, never PASS), as today.

This is the same rule the formal comment reader applies to structured actors
(`review_result.py:304-310`), written once for any actor. The Codex adapter's
own check (`_parse_codex_review_inner`, `review_dispatch.py:794-799`, with a
synthetic Claude-family task) stays valid under it.

When the collector reads a claim's transcript it also binds the Reviewer: the
marker actor must be the actor of the Reviewer key named by the claim's
Reviewer D6 registration (step 1 of 5.1). A Claude-marker block in a session
registered to another Reviewer is refused.

The merge gate's comment reader (S5) inherits the actor-neutral marker through
the regex; its PASS versus not-PASS logic is unchanged.

Family tables: the same three-key family map exists in
`reviewer_families.py:6-11`, `review_dispatch.py:40-41` and inline in
`task_completion._review_family_compatible` (`task_completion.py:1198-1203`).
Task 4 makes `review_dispatch` read `reviewer_families.REVIEWER_FAMILIES`.
The `task_completion` copy is in no Task's write list here; it is a follow-up.

## 8. (e) Quota stop and unknown outcome

Consistent with #3825: a lost duplicate attempt after a bound PASS is ignored
(`review_result.is_lost_security_attempt`, `review_result.py:169-205`), and
nothing else non-PASS is ever ignored. This design does not change that rule;
a claim with a `failure_reason`, a session id or a result stays a verdict-
bearing attempt.

| Case | What happens | Code relied on |
| --- | --- | --- |
| Reviewer quota-blocked before the claim | Selection skips it (implicit) or refuses `WORKER_QUOTA_UNAVAILABLE` (explicit, or every candidate blocked). No claim. | `worker_availability.fresh_quota_fail`, `REFUSAL_CODE` (`worker_availability.py:53`, `138`); `review_dispatch.py:3038-3039`, `3226-3227`, `3269-3270` |
| Quota during the run, no session recorded | Claim `UNKNOWN`, `unknown_reason` `QUOTA_OR_USAGE_LIMIT`, observation written for the Claude Reviewer. Ended, so the hold releases. Advance: `REVIEW_QUOTA_WAITING` while the availability record blocks (generalise `_head_quota_review_claim`, today formal only at `task_advance.py:7036`), then a stop that names the next security version. No automatic dispatch. If a later version at the head PASSes, this claim is a lost attempt and the merge gate skips it. | `review_dispatch.py:3368-3412`; `task_advance.py:7016-7082`, `10070-10088` |
| Quota during the run, session recorded | Open by the table in 5.2 until the collector sees the session ENDED; then UNKNOWN with `failure_reason` (no verdict block) or COMPLETED (a block). Not a lost attempt (#3825 requires no session), so a non-PASS result blocks that head until a new head is published. | `review_result.py:182-188` |
| `CLAIMED` left by a crash | Open; advance stops `SECURITY_REVIEW_PENDING` and names the same version. A same-version dispatch turns it `UNKNOWN` with `CAUSE_NOT_ESTABLISHED`. | `review_dispatch.py:3073-3086` |
| `UNKNOWN` without session, failure or result, and no PASS at the head | Ended. Advance stops with the existing security-unknown step and names the next security version; the PM dispatches. `_unknown_claim_next_dispatch` keeps excluding security (`task_advance.py:5572`), so advance never auto-dispatches it. | `task_advance.py:5555-5604` |
| Session ended with no verdict, or an ambiguous one | Collector writes `UNKNOWN` with a fixed `failure_reason`. Ended; non-PASS at that head (merge gate unchanged). | section 5.1 step 4 |
| Session state cannot be read | Collector returns the existing `REVIEWER_SESSION_UNKNOWN` (`review_transcript.py:326-327`); the claim stays open; advance stops `SECURITY_REVIEW_PENDING`. A stall that is reported, never a re-dispatch. | |

Recommendation on a quota-blocked mapped Reviewer: follow step 4 of section 4
(fall through to the order) so security review is not stalled for a whole
quota window. If the Owner wants c7505501223 to wait for Claude instead, Task
4 changes only that step; the rest of the design is unaffected.

## 9. Ordered Tasks

Four Tasks, in this order. Write lists do not overlap. Each Task also follows
the test data rule (Owner #763 A) and adds its own new test file. An existing
test listed under "pins" is read for behaviour that must not change; only the
existing tests named in a Task's write list may be edited, and only where they
pin the Codex-only behaviour that Task replaces. If a Task finds another test
it must edit, it returns BLOCKED instead of widening its list.

The Claude security path becomes reachable only in Task 4, after the reader
(Task 1), collector (Task 2) and advance steps (Task 3) exist, and Task 4
lands the dispatch hold together with the selection change. No intermediate
state can create a DISPATCHED security claim without the hold.

### Task 1: actor-neutral security verdict reader and transcript selection

- Goal: sections 6.1, 6.2 (transcript part) and 7.
- Observable acceptance:
  1. A bound security text with `actor=Claude` for an OpenCode-authored Task
     classifies `REVIEW_PASS` through `_security_verdict` exactly when it has
     marker `PASS`, status `PASS`, `SECURITY ACCEPT` and the exact binding;
     otherwise bound means `REVIEW_FAIL`, unbound means `None`.
  2. A security text whose actor shares a family with any head writer returns
     `None` (a Claude marker on a Claude-authored Task; a Codex marker on a
     Codex-authored Task); unknown writer families return `None`.
  3. Existing Codex security results classify exactly as before.
  4. `task_advance._security_comment_code` reads a Claude security PASS
     comment as PASS and a Claude security FIX as NOT_PASS, with no edit to
     `task_advance.py`.
  5. `review_transcript.unposted_verdict` on a security claim selects the one
     security block; a formal block in a security session is not selected.
- Read: `tools/llmtool/llmtool/review_result.py`,
  `tools/llmtool/llmtool/review_transcript.py`,
  `tools/llmtool/llmtool/review_classify.py`,
  `tools/llmtool/llmtool/reviewer_families.py`,
  `tools/llmtool/llmtool/review_dispatch.py`,
  `tools/llmtool/llmtool/task_completion.py`,
  `tools/llmtool/llmtool/task_advance.py` (lines 3680-3990 only),
  `.claude/skills/ai-team-delivery/formal-verdict.md`,
  `docs/design/review-reader-inventory-2680.md`, this note, and the pinning
  tests below.
- Write: `tools/llmtool/llmtool/review_result.py`,
  `tools/llmtool/llmtool/review_transcript.py`,
  `tools/llmtool/tests/test_security_verdict_any_reviewer_289.py` (new),
  `tools/llmtool/tests/test_security_comment_marker_3806.py`,
  `tools/llmtool/tests/test_review_transcript.py`.
- Pins current behaviour: `test_security_comment_marker_3806.py`,
  `test_security_merge_gate_comments_2199.py`, `test_review_result.py`,
  `test_review_result_classify_2680.py`, `test_review_transcript.py`,
  `test_review_classify_guard_2680.py` (new code reads kinds and words only
  through `review_classify`).

### Task 2: collector and store transitions

- Goal: section 5.1.
- Observable acceptance:
  1. For an injected DISPATCHED security claim whose (mocked) transcript holds
     one bound Claude security PASS, `collect_security_claim` writes COMPLETED
     with exactly the `review_result` keys of the Codex path, and
     `_completed_claim_result` on the stored claim returns `REVIEW_PASS`.
  2. A bound FIX gives COMPLETED with a non-PASS word; a screened text gives
     `BLOCKED` with empty text; no block or several give UNKNOWN with the named
     fixed `failure_reason`.
  3. A session not ENDED returns `NOT_READY` and writes nothing; a second call
     after the write writes nothing.
  4. A claim whose Reviewer registration names another Reviewer, or a formal,
     ruling or unknown-kind claim, is refused with nothing written.
  5. The store accepts exactly these two security transitions and still
     refuses every other new security transition.
- Read: `tools/llmtool/llmtool/task_store.py`,
  `tools/llmtool/llmtool/review_result.py`,
  `tools/llmtool/llmtool/review_transcript.py`,
  `tools/llmtool/llmtool/review_dispatch.py`,
  `tools/llmtool/llmtool/review_classify.py`,
  `tools/llmtool/llmtool/review_session_stop.py`,
  `tools/llmtool/llmtool/task_completion.py`,
  `tools/llmtool/llmtool/task_submission_cli.py` (`_screen_text` only),
  `docs/design/review-reader-inventory-2680.md`, this note, and the pinning
  tests below.
- Write: `tools/llmtool/llmtool/review_security_collect.py` (new),
  `tools/llmtool/llmtool/task_store.py`,
  `tools/llmtool/tests/test_security_collect_289.py` (new),
  `tools/llmtool/tests/test_task_store.py`.
- Pins current behaviour: `test_task_store.py`, `test_lost_security_attempt.py`,
  `test_review_result_usage_classify_2680.py`, `test_review_result.py`.

### Task 3: advance steps, hold and quota wait

- Goal: section 5.2 (advance side), 5.3, section 8 (advance side), and S10.
- Observable acceptance:
  1. With a DISPATCHED security claim at the head, `advance` calls the
     collector (injected) and, on `NOT_READY`, stops `SECURITY_REVIEW_PENDING`
     with no `dispatch_review` call; repeated advances never call
     `dispatch_review`.
  2. With a COMPLETED security claim and no stored event, `advance` posts once
     and records one `secreview-` event; the next advance does not choose
     `RECORD_SECURITY_RESULT` again.
  3. After a recorded security PASS the next dispatch is the formal version
     (the #3795 result is unchanged); after a non-PASS the step is the
     existing `REVIEW_SECURITY_NOT_PASS`.
  4. A quota-stopped security claim waits on the Reviewer's availability
     record and then names the next security version without dispatching it.
  5. The DISPATCH step selects the Reviewer with the kind of the version it
     dispatches.
  6. A security claim still never picks a formal step (#3801 tests pass
     unchanged).
- Read: `tools/llmtool/llmtool/task_advance.py`,
  `tools/llmtool/llmtool/review_security_collect.py` (from Task 2),
  `tools/llmtool/llmtool/review_result.py`,
  `tools/llmtool/llmtool/review_dispatch.py`,
  `tools/llmtool/llmtool/review_classify.py`,
  `tools/llmtool/llmtool/review_repair.py`,
  `tools/llmtool/llmtool/worker_availability.py`,
  `tools/llmtool/llmtool/worker_availability_quota.py`,
  `docs/design/review-reader-inventory-2680.md`, this note, and the pinning
  tests below.
- Write: `tools/llmtool/llmtool/task_advance.py`,
  `tools/llmtool/tests/test_advance_security_hold_289.py` (new),
  `tools/llmtool/tests/test_advance_skips_security_claim_3801.py`,
  `tools/llmtool/tests/test_task_advance_security_dispatch_2602.py`,
  `docs/design/review-reader-inventory-2680.md` (only if the #2680 guard needs
  a row; new code should read through `review_classify` so none is needed).
- Pins current behaviour: `test_advance_skips_security_claim_3801.py`,
  `test_next_version_after_security_3795.py`,
  `test_security_gate_inbox_event_3795.py`,
  `test_task_advance_security_dispatch_2602.py`,
  `test_security_merge_gate_2199.py`, `test_lost_security_attempt.py`,
  `test_review_claim_unknown_next_3253.py`, `test_task_advance.py`,
  `test_review_classify_guard_2680.py`.

### Task 4: dispatch hold and configured security Reviewer

- Goal: section 4, the dispatch hold of 5.2, the prompt actor of 6.2, and
  S12. Rule-file parts (`policy.json`, `formal-verdict.md`) need the approval
  the PM records for rule changes; without it the Task delivers the code with
  the key absent, and the rule-file edits wait.
- Observable acceptance:
  1. `dispatch_review(kind=security)` refuses `SECURITY_REVIEW_IN_PROGRESS`,
     writing nothing, while another security claim at the PR and head is open;
     a same-version call still turns a stale CLAIMED claim UNKNOWN.
  2. With `security_reviewer_by_author_route` `{"opencode":
     "claude-reviewer"}`, an OpenCode Task's implicit security Reviewer is
     `claude-reviewer`; a Claude Task's is `codex-reviewer`; an explicit
     same-family request refuses `SECURITY_REVIEWER_SAME_FAMILY`; an explicit
     `agy-reviewer` refuses `SECURITY_REVIEWER_ROUTE_UNSUPPORTED`; with no
     mapping and no order it refuses `SECURITY_REVIEWER_UNCONFIGURED`.
  3. `load_policy` accepts the new key and refuses an unknown route, an
     unknown key and a static same-family pair with `POLICY_INVALID`.
  4. No literal Reviewer key remains in the security branch of
     `_select_reviewer`; `review_dispatch` reads families from
     `reviewer_families.REVIEWER_FAMILIES`.
  5. The security prompt sent to a Claude Reviewer names `actor=Claude` in its
     marker template.
- Read: `tools/llmtool/llmtool/review_dispatch.py`,
  `tools/llmtool/llmtool/repair_policy.py`,
  `tools/llmtool/llmtool/repair_policy_limits.py`,
  `tools/llmtool/policy.json`, `tools/llmtool/worker-dispatch.json`,
  `tools/llmtool/llmtool/reviewer_families.py`,
  `tools/llmtool/llmtool/task_completion.py`,
  `tools/llmtool/llmtool/worker_dispatch.py`,
  `tools/llmtool/llmtool/worker_availability.py`,
  `tools/llmtool/llmtool/task_submission_cli.py` (`run_task_review_prompt`),
  `AGENTS.md`, `.claude/skills/ai-team-delivery/formal-verdict.md`, this
  note, and the pinning tests below.
- Write: `tools/llmtool/llmtool/review_dispatch.py`,
  `tools/llmtool/llmtool/repair_policy.py`,
  `tools/llmtool/llmtool/repair_policy_limits.py`,
  `tools/llmtool/policy.json`,
  `.claude/skills/ai-team-delivery/formal-verdict.md`,
  `tools/llmtool/tests/test_security_reviewer_selection_289.py` (new),
  `tools/llmtool/tests/test_security_review_bound_dispatch_3628.py`,
  `tools/llmtool/tests/test_review_dispatch.py`.
- Pins current behaviour: `test_security_review_bound_dispatch_3628.py`,
  `test_review_dispatch.py`, `test_review_dispatch_classify_2680.py`,
  `test_review_authority.py`, `test_reviewer_families_adopt_3678.py`,
  `test_reviewer_families_lineage_3678.py`. The tests that lock the
  `load_policy` key set were not found by this note's search (UNKNOWN); the
  PM finds them before dispatch and adds them to this Task's read list, or to
  its write list if they must accept the new key.

## 10. Files over 512 KiB a later Task must read

Byte sizes could not be measured with the tools allowed here (no shell). Line
counts from a file search:

| File | Lines | Needed by | Expected size |
| --- | --- | --- | --- |
| `tools/llmtool/llmtool/task_submission_cli.py` | 15,335 | Task 2 (`_screen_text`), Task 4 (`run_task_review_prompt`) | above 512 KiB (estimate from lines) |
| `tools/llmtool/llmtool/task_advance.py` | 10,938 | Task 1 (one range), Task 3 (read and write) | above 512 KiB (estimate from lines) |
| `tools/llmtool/llmtool/task_store.py` | 7,888 | Task 2 (read and write) | near 512 KiB; UNKNOWN |

The PM measures the three files on `main` before dispatch.

Which Developer routes can read them: the Claude Developer route reads them
in line ranges. This run read `task_advance.py` that way, by offset and limit.
For AGY, OpenCode and `gw-agent`, the per-file read limits are in route code
and configuration outside this note's read list: UNKNOWN. Recommendation:
dispatch Task 2 and Task 3, which write a large file, to the Claude
Developer, and use a cross-family formal Reviewer as usual. If a route with a
file read limit is chosen, the PM checks the limit first.

## 11. Self-check against the Task acceptance

- (a) to (e): sections 5, 4, 6, 7 and 8, each with code locations.
- No reviewer or model fixed in code, family separation kept, and every place
  in `main` that names one security Reviewer: sections 1 and 2.
- Collecting a dispatched claim, the hold, and why it cannot loop: sections 5.1
  to 5.3 (with the loop conditions in section 3).
- Ordered Tasks with goal, acceptance, read and write lists, pinning tests,
  and no overlap between write lists: section 9.
- Files over 512 KiB and routes: section 10. Sizes are estimates, so they are
  marked UNKNOWN until measured.
- Only this note is written.
