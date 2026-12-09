# Security reviewer routing for any formal Reviewer (#289)

Status: design only. No code, test, policy or rule file is changed by this
note. It is input for the PM to dispatch the Tasks in section 9.

Owner decisions this note serves (relayed on #289):

- c7505501223: security reviews of OpenCode Developer work go to the Claude
  Reviewer.
- c7505596682: 「不要用程式綁死用哪個ai和model,程式要能通用」 (do not
  hard-wire in code which AI or model is used; the code must be general).

Earlier Owner decisions this note keeps (from `tools/llmtool/worker-dispatch.json`):
`agy-reviewer` is a formal Reviewer that is "PM-selectable only and never the
implicit default" (2026-11-28, #289 comment 7238827457); `claude-reviewer` and
`codex-reviewer` are ALLOWED.

**Verified against: main commit `3c090b49f1a154fdfa538450571f5a0c61c49399`.**
Every code location in this note (file and line) is at that commit. The D6
worktree this note was repaired in is at `86c00491` (Task `source_sha`), whose
five commits above `3c090b49` (`4436a08f`, `ca09f06e`, `e413f7e0`, `02c3c3ea`,
`86c00491`) change only this note (per the Task statement and commit subjects),
so the code read is the code of `3c090b49`. Git was not used; the commit
identity comes from the Task statement. Behaviour is read from the code, not
observed at run time. No test was run.

Read limits: this note read only the Task `read_paths`. The one module it
relies on that is outside them is `tools/llmtool/llmtool/task_submission_cli.py`
(787,945 bytes, measured by the Reviewer on the PR; section 10); what it may
hold is named in section 2.2 and assigned to Task 4. Test files are named from
a file-name search only; their contents were not read.

Repair 1 (review v1, findings F1 to F5) changed: AGY gets a security adapter
and is no longer refused for security (sections 4, 6.2, Task 4); a mapped
security Reviewer is binding and never falls back to another Reviewer when it
is quota-blocked or not allowed (sections 4, 8); the inventory is split into a
verified part and a named, assigned remainder (section 2); file sizes are
measured where the read list allowed (section 10).

Repair 2 (findings F1 to F3) changed: the exact verified commit is stated
above (F1); section 2.3 now lists, module by module, every location in the
read list that names one Reviewer or one Reviewer shape for security, or
states that the module has none (F2), which found that `task_store.py` refuses
a DISPATCHED security claim today (S17, used in sections 3, 5.1 and Task 2)
and that `AGENTS.md:60` names `codex-reviewer` for OpenCode security (S16);
section 10 now gives every relied-on file over 512 KiB and, per Developer
route, whether it can read it, with no UNKNOWN (F3), which moved the
`.claude/` rule-file edit out of Task 4 (the Claude Developer route refuses
`.claude/` writes).

Repair 3 (finding F1: the advance Reviewer fallback) changed: the two
existing advance fallbacks, P1 (`_reviewer_fallback`) and P2
(`_blocked_fallback_reviewer`), are listed as S21; section 4.1 adds a
security-specific no-fallback rule for both, including the race in which the
selected security Reviewer becomes unavailable between advance's selection and
`dispatch_review`'s recheck; sections 5.3 and 8 and Task 3 (goal, acceptance
7 and 8, pinning tests) carry it.

Repair 4 (review v2, findings F1 and F2) changed:

- F1, transcript extraction. `review_transcript.verdict_blocks` splits the
  transcript only on the formal marker (`_MARKER`, `review_transcript.py:14`,
  split at 202), and `unposted_verdict` extracts before it selects (328-332),
  so changing the selector alone could never see a security block. S8 now
  covers `_MARKER`, `verdict_blocks`, `select_verdict`, `_exact_header`,
  `unposted_verdict` and `truncated_fail_repost`; section 6.2 defines
  kind-aware extraction and passes the claim kind from extraction through
  selection; Task 1 acceptance 5 checks it through real extraction from a
  transcript file, and Task 2 acceptance 1 checks that such a block reaches the
  collector.
- F2, withheld result. A screened result is stored as `verdict='BLOCKED'`,
  `review_text=''` (`review_dispatch.py:3342-3346`), but
  `_completed_claim_result` sends that empty text to `_security_verdict`, which
  returns `None` (`review_result.py:97-99`), so recording refuses
  `REVIEW_RESULT_INVALID` (787-788) and advance would pick the same step again.
  This is S22 (it already affects a withheld Codex security result). Section
  5.1 now handles the `REVIEWER_VERDICT_WITHHELD` code explicitly, section 5.4
  defines one terminal withheld path, and sections 5.2, 5.3 and 8 and Tasks 1
  to 3 carry it.

Repair 5 (review v3 at `86c00491`, finding F1, section 10) changed: the
`gw-agent` row of the route table said the route cannot read a file over
512 KiB. The gateway file tools say otherwise: `read_file` is a line-range
read of a file up to 4 MiB whose result is shrunk to the per-result cap, `grep`
scans files up to 1 MiB, and `apply_edit` handles files up to 4 MiB
(`tools/api-agent-gateway/api_agent_gateway/tools.py`, `confine.py`). The row
now says "Yes, in line ranges only" with those locations, and keeps the
32,768-token context cap as a practical limit, not a refusal. The route
recommendation in section 10 is unchanged and now says why.

## 1. Principle: no reviewer or model fixed in code

After the Tasks in section 9:

- **Which Reviewer** reviews security for a Task comes from configuration only
  (`tools/llmtool/policy.json`, section 4) or from an explicit PM request.
  Code holds no rule of the form "security means codex-reviewer", and every
  formal Reviewer route (`claude-reviewer`, `codex-reviewer`, `agy-reviewer`)
  can return a security verdict.
- **Which model** a Reviewer runs already comes from the roles registry, not
  from code: `review_dispatch._review_default_model` and `_review_model`
  (`review_dispatch.py:280-300`) read the role's configured default and admit
  it through `role_config.check_registry_model`; there is no fallback model.
  The AGY Reviewer uses the same path (`_dispatch_agy`, `review_dispatch.py:1842`;
  `dispatch_review`, `review_dispatch.py:3184`). This note changes nothing there.
- **Family separation stays enforced** for every author route and review
  kind: the Reviewer's family must differ from every family that wrote the
  reviewed head (`reviewer_families.head_writer_families`,
  `reviewer_families.py:152-179`; `reviewer_allowed_for_families`,
  `reviewer_families.py:182-194`). A same-family choice refuses
  `SECURITY_REVIEWER_SAME_FAMILY` (kept, `review_dispatch.py:392-393`), at
  selection and again at reading (section 7).
- What code still holds are **closed lists that describe routes**, not
  choices: the known Reviewer keys (`repair_policy.FORMAL_REVIEWER_KEYS`,
  `repair_policy.py:40`; `review_dispatch._FORMAL_REVIEWERS`,
  `review_dispatch.py:39`), the family of each key
  (`reviewer_families.REVIEWER_FAMILIES`, `reviewer_families.py:6-11`), the
  marker actor of each key (`review_dispatch._REVIEWER_ACTORS`,
  `review_dispatch.py:316-318`) and the adapter that runs each route
  (`dispatch_review`, `review_dispatch.py:3279-3332`). Adding a Reviewer route
  means adding it to those lists and giving it an adapter that takes `kind`;
  choosing it for security is configuration.
- The one route rule code keeps is the existing Owner decision that
  `agy-reviewer` is explicit-only (`review_dispatch._mapped_reviewer`,
  `review_dispatch.py:365`; `_select_reviewer`, `review_dispatch.py:424-426`).
  It applies to formal and security review alike and is not a security choice.

## 2. Today: every place that names one Reviewer for security

### 2.1 Verified in the read list

Method: every file in the read list was searched for `codex-reviewer`,
`'codex'`, `actor=Codex`, `Codex`, `CODEX_CLI`, `security_review_verdict`,
`SECURITY-REVIEW-BINDING`, `KIND_SECURITY` and `kind == 'security'`, and each
hit's function was read. Rows are the hits that assume one Reviewer, the Codex
reply shape, or a synchronous COMPLETED result for security.

| # | Place | What it assumes |
| --- | --- | --- |
| S1 | `review_dispatch._select_reviewer`, `review_dispatch.py:384-398` | For `kind == KIND_SECURITY` an explicit request other than `codex-reviewer` refuses `REVIEWER_NOT_ALLOWED` (388-389), and the chosen key is the literal `'codex-reviewer'` (390). |
| S2 | `review_result._SECURITY_VERDICT_MARKER`, `review_result.py:20-22` | The security marker regex accepts only `actor=Codex`. |
| S3 | `review_result._codex_security_pass`, `review_result.py:74-85` | A security PASS header must be the literal `actor=Codex` marker. |
| S4 | `review_result._security_verdict`, `review_result.py:103-105` | Eligibility is "no writer family is `codex`", the Codex family named directly, instead of the family of the verdict's own Reviewer. |
| S5 | `task_advance._verdict_marker_status`, `task_advance.py:3792-3805`, used by `_security_comment_code` (`task_advance.py:3808-3885`) | Reads the security marker through S2, so a security comment with another actor has no marker; at 3866-3869 a `PASS` then gives `MERGE_SECURITY_REVIEW_UNKNOWN` and `FIX`/`FAIL`/`BLOCKED` give `MERGE_SECURITY_REVIEW_NOT_PASS`. |
| S6 | `review_result.record_review_result`, `review_result.py:1082-1102` | Only a COMPLETED claim (the Codex and AGY shape) or a formal claim (comment read, 1085) yields a verdict. A DISPATCHED security claim reads nothing: `NOT_READY`, or `REVIEW_BLOCKED` once `reviewer_session_done` is true. |
| S7 | `review_dispatch.dispatch_review`, `review_dispatch.py:3328-3335` | The Claude Reviewer path ends `DISPATCHED`; only structured routes (Codex, AGY) end `COMPLETED` with `review_result` (3336-3359). Nothing later turns a DISPATCHED security claim into COMPLETED. |
| S8 | `review_transcript._MARKER` (`review_transcript.py:14`), `verdict_blocks` (186-205), `unposted_verdict` (301-339), `select_verdict` and `_exact_header` (250-298), `_ACCEPT` (15), `truncated_fail_repost` (353-413) | Formal-only at every stage. **Extraction:** `verdict_blocks` splits each assistant text only on `_MARKER` (`type=review_verdict`, split at 202-204), so a block that starts with the security marker is never extracted. `unposted_verdict` admits security claims (305) but calls `verdict_blocks` (328) before `select_verdict` (331) and passes no kind to either. **Selection:** `select_verdict` builds the formal binding (`task_completion._review_binding_line`, 278-279) and classifies with the formal `_comment_verdict` (286-288); `_exact_header` requires the formal marker (`task_completion._VERDICT_MARKER`, 253), the formal `LLMTOOL-REVIEW-BINDING` prefix (256) and the formal accept line `_ACCEPT` (257). `truncated_fail_repost` admits security claims too (369) and reads PR comments with the formal `_comment_verdict` (397). So a Claude security verdict cannot reach the collector whatever the selector does. `_MARKER`, `_verdict_lines` and `_opens_fence` are also imported by `dispute_arbiter.py:312-324` (found by a content search for `review_transcript.` over `tools/llmtool/llmtool/`; that module was not otherwise read), so `_MARKER` must keep its formal value. |
| S9 | `review_dispatch._parse_agy_review`, `review_dispatch.py:1745-1830` | No `kind` parameter; the AGY reply must carry the formal marker `type=review_verdict actor=AGY` (1808-1809) and the formal binding (1811-1812), and is classified with the formal `_comment_verdict` (1821-1825). |
| S10 | `review_dispatch._dispatch_agy`, `review_dispatch.py:1833-1835`, and its call in `dispatch_review`, `review_dispatch.py:3312-3320` | No `kind` is passed to the AGY adapter (the Codex call passes `kind=kind` at 3290), so an AGY security run is parsed as formal and refused `REVIEW_HEADER_MISMATCH`. The injected `agy_runner` call (3317-3320) takes no `kind` either. |
| S11 | `review_dispatch._reviewer_key_from_text`, `review_dispatch.py:321-335`, via `_claim_reviewer_key` (338-344), used by the post guard `allowed()` in `task_advance.py:3415-3422` | Reads only the formal marker (`task_completion._VERDICT_MARKER`). A security text gives no key, so the key comes from `account_mode` alone: `CODEX_CLI` gives `codex-reviewer`; every other mode (`ROLES`, `EXPLICIT` for AGY and Claude) gives `None`, and the post guard refuses. Posting a stored security result works today only for a Codex claim in `CODEX_CLI` mode. |
| S12 | `task_advance` DISPATCH step, `task_advance.py:10368-10378` | Selects the Reviewer with `review_dispatch._select_reviewer(record)`, i.e. the formal kind, and passes it as `reviewer=` whatever the version. For a security version (91+) a formal choice of `claude-reviewer` hits S1. |
| S13 | `review_dispatch._binding_diagnostic` and `_reply_diagnostic`, `review_dispatch.py:958-961`, `995`, `1057-1096` | The refusal diagnostics look only for the formal marker and the formal binding prefix. A refused security reply gets a diagnostic that reports no binding line. Diagnostics only; no verdict depends on them. |
| S14 | `review_dispatch._parse_codex_review_inner`, `review_dispatch.py:775-809` | Writes `actor=Codex` into the security marker and classifies with a synthetic Claude-family Task (794-799). This is the Codex adapter writing its own actor and stays; listed for completeness. |
| S15 | `.claude/skills/ai-team-delivery/formal-verdict.md:63-65` | Rule text still says security verdicts are not dispatchable (stale since #3628). Rule file; changed by the PM as an approved rule change (section 9, "Rule-file changes"), not by a Developer Task. |
| S16 | `AGENTS.md:60` | Names `codex-reviewer` as "the usual formal Security/Functional/QA Reviewer" for non-Claude Developer changes, OpenCode included, with Claude as fallback. This conflicts with c7505501223 for OpenCode security. `AGENTS.md:64` describes the bound Codex PASS evidence and says "Claude PASS handling is unchanged"; it names no security choice. Rule file; changed by the PM as an approved rule change (section 9), not by a Developer Task. |
| S17 | `task_store.TaskStore._update_record` claim transition check, `task_store.py:7602-7607` | A security claim may move from `CLAIMED` only to `UNKNOWN` or `COMPLETED`, never to `DISPATCHED` (7606-7607). This is the synchronous Codex shape written into the store: a Claude security dispatch reaches `send` (`review_dispatch.py:3330`) and then its `DISPATCHED` write (3361-3362) is refused `REVIEW_DISPATCH_CLAIM_TRANSITION_INVALID` (`task_store.py:7697`) after the Reviewer session has started. Today S1 keeps every Claude security dispatch from getting there. |
| S18 | `task_store.py:7631-7652`, `7653-7676`, `7677-7691` | The only `DISPATCHED -> COMPLETED` transition is for a `dispute_ruling` claim of `claude-reviewer` with source kind `CLAUDE_TRANSCRIPT` (7631-7652); none exists for a security claim. `UNKNOWN -> DISPATCHED` (7665-7666) and the `DISPATCHED` usage add (7686-7687) exclude security. So no store path can finish a DISPATCHED security claim. The ruling transition is the precedent Task 2 copies. |
| S19 | `review_session_stop.stop_reviewer_session`, `review_session_stop.py:87`, `97` | Stops only a `claude-reviewer` background session and skips `CODEX_CLI`. Not a security choice: it describes which route has a session to stop, reads no kind, and works for a Claude security claim unchanged (used by section 5.1 step 6). |
| S21 | `task_advance._reviewer_fallback` (P1, `task_advance.py:7106-7149`, called at 10385-10411) and `task_advance._blocked_fallback_reviewer` (P2, 7152-7189, used at 10125-10131) | Both pick an alternate Reviewer with the formal selection `review_dispatch._select_reviewer(record, alternate)` (7145, 7185) from `formal_reviewer_order` or the legacy other-family pair (7096-7103), whatever the version, and pass it to `dispatch_review` as an explicit `reviewer=` (10397-10400; P2 through `reviewer_kwargs`, 10369-10370). P1 runs when the first `dispatch_review` call refuses with a route-unavailable code (`_REVIEWER_ROUTE_UNAVAILABLE`, 6968-6969: `ROLE_MODEL_NOT_ALLOWED`, `REVIEWER_ACCOUNT_UNCONFIGURED`, `REVIEWER_NOT_ALLOWED`). So if advance selects a Reviewer at 10371-10378 and that Reviewer is paused or loses its account before `dispatch_review` rechecks it, advance dispatches the alternate in the same step. For a security version that would replace the configured security Reviewer (an OpenCode Task mapped to `claude-reviewer` would get `codex-reviewer`), and an explicit request passes section 4 step 2, so `dispatch_review` alone cannot stop it. Section 4.1 removes both fallbacks for security. |
| S22 | `review_result._completed_claim_result`, `review_result.py:750-801`, with `_security_verdict` (97-99) | Assumes every COMPLETED security claim holds verdict text. The structured routes store a screen-refused result as `verdict='BLOCKED'`, `review_text=''` ("its durable, non-PASS withheld representation", `review_dispatch.py:3342-3346`). For a security claim `_completed_claim_result` passes that empty text to `_security_verdict` (779-781), which returns `None` for fewer than three lines (97-99), so it refuses `REVIEW_RESULT_INVALID` (787-788). `record_review_result` therefore can never record a withheld security result (1082-1083). It is a Codex-shape assumption already reachable for a withheld Codex security result; a Claude result withheld by the transcript screen (`review_transcript.py:333-338`) would hit it the same way. Callers: `record_review_result` (1083); `review_dispatch.py:3142` (only for a stored PASS, so never for BLOCKED); `review_repair._failed_security_event` (`review_repair.py:738-741`, refusal becomes `REVIEW_FAIL_EVENT_MISSING`); `task_advance._record_completed_codex_result` (`task_advance.py:3607`, after a post); `_completed_result_unrecordable` (5653, formal lookup only, `_claim_for` default kind `review_result.py:611`); `_review_outcomes` (8276, formal only, 8268). Section 5.4 defines the terminal path. |
| S20 | `task_review_part1.REVIEWER_ROLES` and the `ReviewCallBinding` check, `task_review_part1.py:27`, `175`; `task_review.run_review`, `task_review.py:177` | The separate `task review` packet review (one combined `security` and `functional` decision, `task_review._parse_verdict`, `task_review.py:50-61`, and `run_review`, `255-262`) accepts only the provider `claude-cli`. It names one Reviewer provider for a review that includes a security decision. It is not the v91 security gate: no claim, no `KIND_SECURITY`, no merge-gate reader uses it. Not changed by the Tasks here; a follow-up for the PM if the Owner's c7505596682 is to cover it. |

Places in the read list that are already reviewer-neutral and stay as they are:
`task_advance._merge_security_claim` (`task_advance.py:3892-3982`, reads
claim state and stored verdict only), `review_repair._failed_security_event`
(`review_repair.py:701-769`, reads the COMPLETED claim), `review_result.is_lost_security_attempt`
(`review_result.py:169-205`), `review_result.security_required`
(`review_result.py:208-282`), the security binding line
`review_result._SECURITY_BINDING` (`review_result.py:23-25`),
`review_dispatch._render_review_prompt` (`review_dispatch.py:2972-3000`,
rewrites marker type, accept line and binding for any route), and
`review_result._record_claude_claim_usage` (`review_result.py:859-861`, skips
Codex claims by route, which describes the route's usage source).

### 2.2 Outside the read list: one module, assigned

`tools/llmtool/llmtool/task_submission_cli.py` is not in this note's read list
because of its size (787,945 bytes, section 10). From call sites inside the
read list it holds: `run_task_review_prompt` (the prompt and marker template
that `_render_review_prompt` rewrites; the actor it writes is not visible
here, `review_dispatch.py:2982`), `_screen_text` (`review_dispatch.py:3339`),
`result_head_admitted` (`review_dispatch.py:526`), and uses of
`review_repair.claim_reviewer` at `task_submission_cli.py:4087`, `4128`,
`4240-4242` (arbiter choice; found by a name search, not read). Task 4 reads
these functions in line ranges, records in its hand-back whether each assumes
one Reviewer for security, and edits only `run_task_review_prompt` if its
security template does not name the dispatched Reviewer's actor (Task 4
acceptance 8). A hit that needs any other edit makes Task 4 return BLOCKED
naming the function.

Repair 4 also ran content searches over `tools/llmtool/llmtool/` for the
callers of `review_transcript.verdict_blocks`, `unposted_verdict`,
`truncated_fail_repost` and `review_transcript.` and of
`_completed_claim_result`. Outside the read list they found only
`dispute_arbiter.py:243-522` (uses `_MARKER`, `_verdict_lines`,
`_opens_fence`, `_transcript_path`, `_REVIEWER`, `_UUID`, `session_state`,
`claim_usage`, formal and ruling only;
S8) and `task_submission_cli.py:3768` (`truncated_fail_repost`; section 6.2
item 5). Neither module was otherwise read.

Every other module of `tools/llmtool/llmtool/` that is in neither the read
list nor 2.2 is searched by the Task 1 Developer with the patterns of 2.1
(file tools, no Git). Task 1 reports each hit in its hand-back; a hit that
names one Reviewer for security in a file outside every write list of
section 9 makes Task 1 return BLOCKED naming the file. This note is not
edited by any Task.

### 2.3 Completed inventory of the read list

Every module and rule file in the read list, searched with the patterns of 2.1
plus `security`, `reviewer` and `review_kind`, with each hit's function read.
"Names one Reviewer for security" means: a literal Reviewer key, actor, route
or route shape (synchronous COMPLETED, Codex JSON) that decides a security
claim, verdict, selection or gate.

| Module or file | Names one Reviewer for security? | Locations |
| --- | --- | --- |
| `review_dispatch.py` | Yes | S1, S7, S9, S10, S11, S13, S14 (2.1). Also `_REVIEWER_FAMILIES` (`review_dispatch.py:40-41`), a second family table, route description only (section 7). |
| `review_result.py` | Yes | S2, S3, S4, S6, S22 (`_completed_claim_result` has no withheld path). Neutral: `is_lost_security_attempt`, `security_required`, `_SECURITY_BINDING`, `_record_claude_claim_usage`, `verdict_event_id` (426-434) (2.1). |
| `review_transcript.py` | Yes | S8: formal-only marker constant `_MARKER` (14) and accept line `_ACCEPT` (15), extraction `verdict_blocks` (186-205), selection `select_verdict` / `_exact_header` (250-298), `unposted_verdict` passing no kind (301-339), `truncated_fail_repost` (353-413). Neutral: `session_state`, `_turn_state`, `turn_complete`, `transcript_usage`, `claim_usage`, `_claim_config_dir`, `_verdict_lines`, `_opens_fence` (route and session reads, no marker). |
| `task_advance.py` | Yes | S5, S12, S21. Neutral: `_merge_security_claim` (3892-3982), `_review_claim_reviewer` (6981-7005, reads the Reviewer key from the D6 registration for any route; reused in section 8). |
| `task_store.py` | Yes | S17, S18. Neutral: kind validators `task_store.py:1356`, `3180-3182`, `5859` (`formal` or `security`, no Reviewer); `create` refuses any security claim on a new Task (`4973-4977`, no Reviewer); the #2970 comment result excludes security (`1755-1764`, `1786-1789`, `1824-1827`). Ruling only, not security: `REVIEW_DISPUTE_REVIEWERS` (`2035`), source kind per ruling Reviewer (`3264-3272`), Codex ruling completion (`7613-7620`). |
| `review_repair.py` | No | `_failed_security_event` (701-769) reads the COMPLETED claim and is Reviewer-neutral. `ARBITER_REVIEWERS` (188), `_REVIEW_ACCOUNT_MODES` (193-195), `_VERDICT_ACTOR` (196) and `claim_reviewer` (249-265) read only the formal marker and serve the dispute arbiter, not security. The security repair packet text (537-548) names no Reviewer. |
| `review_session_stop.py` | No (route description) | S19. |
| `review_classify.py` | No | `KIND_SECURITY` (107), item kind (228-229), version space (385) are Reviewer-neutral. `_RULING_REVIEWERS` (135) is for rulings only. |
| `reviewer_families.py` | No | Family table (6-11) and `reviewer_allowed_for_families` (182-194) are the general rule section 7 uses. |
| `repair_policy.py` | No | `FORMAL_REVIEWER_KEYS` (40), `AUTHOR_ROUTE_NAMES` (47), `SAME_FAMILY_ROUTE_REVIEWERS` (48-50): closed lists of routes, no security choice. |
| `repair_policy_limits.py` | No | No security key exists yet (section 4 adds one). |
| `task_completion.py` | No | `_review_family_compatible` (1198-1203, a third family table) and the structured actor check (1429-1435) read only the formal marker `type=review_verdict`; no security path. |
| `active_pm_inbox.py` | No | Hits are PM runtime names (`codex` at 256-257, 926-987) and the `-reviewer` worker key suffix (426); `_review_digest` (433-442) takes the version from `review_classify`. No `review_kind` test and no security Reviewer. (The #2680 inventory's `_higher_formal_claim` is not in this module at `3c090b49`.) |
| `task_review.py`, `task_review_part1.py`, `task_review_part2.py`, `task_review_cli.py`, `task_review_collector.py` | Yes, for the separate packet review only | S20. `task_review_part2.HostServices` route (89-113) and `task_review_cli.py:60` are route bindings of that packet review; no v91 security path. |
| `worker_dispatch.py` | No | Worker key list (29) and Developer route handling (572, 971, 1053); no security choice. |
| `worker_availability.py` | No | `observe_reviewer` (re-exported at 140), `fresh_quota_fail` and `REFUSAL_CODE` (53) take a Reviewer key and no kind. |
| `developer_routes/agy.py`, `base.py`, `claude.py`, `gw_agent.py`, `write_boundary.py`, `opencode_direct_developer.py` | No | Developer routes; no review kind or security Reviewer. |
| `tools/llmtool/policy.json` | No | `formal_reviewer_order` (19) and `formal_reviewer_by_author_route` (20) have no security key. |
| `tools/llmtool/worker-dispatch.json` | No | No security entry. |
| `tools/llmtool/developer-routes.json` | No | Reviewer role models (68-74) only. |
| `AGENTS.md` | Yes | S16. |
| `.claude/skills/ai-team-delivery/formal-verdict.md` | Yes (stale text) | S15. |
| `docs/design/review-reader-inventory-2680.md` | No | Design record; read for the #2680 guard, holds no rule. |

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
4. **The open claim is never collected** (S6, S7, S8, S22), so it never becomes
   the PASS that would end condition 3.
5. **The stop advance shows is misleading.** At DISPATCH_REVIEW the merge-gate
   reader runs (`task_advance.py:10196-10212`); a non-COMPLETED security claim
   gives `MERGE_SECURITY_REVIEW_NOT_PASS` (3934-3935), i.e. "fix the security
   findings", for a review that is merely still running. A formal dispatch
   meanwhile refuses `SECURITY_REVIEW_REQUIRED` (`review_dispatch.py:3150-3151`).
   Both invite another security dispatch by hand or by any other caller.

Condition 0 comes before all of these: the store refuses a security claim's
`CLAIMED -> DISPATCHED` write (S17, `task_store.py:7606-7607`), after the
Claude Reviewer session has already been sent the prompt
(`review_dispatch.py:3330`). So changing only the choice would not even reach
a DISPATCHED claim; it would start a Reviewer session whose claim write is
refused, and how that refusal leaves the claim is decided by the error path of
`dispatch_review`, which Task 4 must check against the hold table of 5.2.
Task 2 allows the write, and only Task 4, which also adds the hold, makes a
Claude security dispatch reachable.

The design removes conditions 0, 1, 2 and 4 (sections 5 and 8) and keeps 3 and 5
harmless: no new security version can be written at a head while one is open.
The AGY route does not hit conditions 1 and 4 because it ends COMPLETED in the
same call, like Codex.

## 4. (b) Selection rule and where it is configured

**Recommendation: one new optional policy key**
`security_reviewer_by_author_route` in `tools/llmtool/policy.json`, a map from
Developer route to Reviewer key, validated like
`formal_reviewer_by_author_route`: known routes only
(`repair_policy.AUTHOR_ROUTE_NAMES`, `repair_policy.py:47`), known Reviewer
keys only, and every static same-family pair refused
(`repair_policy.SAME_FAMILY_ROUTE_REVIEWERS`, `repair_policy.py:48-50`;
`repair_policy_limits._author_route_map_ok`, `repair_policy_limits.py:42-48`).
A value of `agy-reviewer` refuses `POLICY_INVALID`, because a mapping is an
implicit selection and the Owner made AGY explicit-only (section 1).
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
2. Explicit request (any of `_FORMAL_REVIEWERS`, including `agy-reviewer`):
   cross-family (`SECURITY_REVIEWER_SAME_FAMILY`), allowed by
   `worker_dispatch.evaluate` (`REVIEWER_NOT_ALLOWED`), not quota-blocked
   (`WORKER_QUOTA_UNAVAILABLE`). No key is refused for its name.
3. Mapped (the key the new map gives the Task's Developer route, read with
   `worker_dispatch.stored_worker_id` as `_mapped_reviewer` does at
   `review_dispatch.py:363`): **the mapping is binding**. If the mapped key is
   cross-family, allowed and not quota-blocked it is chosen. Otherwise the
   selection refuses with the reason (`SECURITY_REVIEWER_SAME_FAMILY`,
   `REVIEWER_NOT_ALLOWED` or `WORKER_QUOTA_UNAVAILABLE`) and **never falls
   through** to the order or to another key. So an OpenCode Task's security
   review goes to `claude-reviewer` or waits; it is never silently moved to
   Codex. Unlike the formal path there is no "eligible codex-reviewer takes
   precedence over a mapped claude-reviewer" override
   (`review_dispatch.py:404-412`, #3572 formal only).
4. No mapping for the route: the candidates are `formal_reviewer_order`
   (`policy.json:19`) in order, minus `agy-reviewer` (explicit-only) and minus
   same-family keys; the first allowed, not quota-blocked key is chosen; all
   quota-blocked refuses `WORKER_QUOTA_UNAVAILABLE`, else
   `REVIEWER_NOT_ALLOWED`.
5. No mapping and no order: refuse `SECURITY_REVIEWER_UNCONFIGURED`. There is
   no code default list for security (the formal path's code default at
   `review_dispatch.py:417` is not copied).

Leaving a mapped Reviewer (for example to Codex while Claude is quota-blocked
for a long time) is an explicit PM request under step 2. Because it departs
from c7505501223 it needs an Owner decision relayed by the PM first; code does
not decide it.

Effect with today's `policy.json` plus the Task 4 value: Claude-authored work
gets `codex-reviewer` (Claude excluded by family), as today; OpenCode work gets
`claude-reviewer`, or a stop that names the refusal; `gw-agent` work gets
`codex-reviewer` from the order, as today; AGY is used only when the PM names
it and the head has no Claude-family writer.

The same family check also applies at reading time (section 7), so a wrong
configuration can never yield an accepted verdict.

`task_advance` must stop passing a formal choice into a security dispatch
(S12): it selects with `kind` derived from the version it is about to use
(`review_classify.classify_version_space`, the rule `dispatch_review` uses at
`review_dispatch.py:3020-3024`).

### 4.1 No Reviewer fallback for a security dispatch

The "never falls through" rule of step 3 must also hold in advance, not only
in `_select_reviewer`. Advance has two fallbacks today (S21), and both would
otherwise replace the configured security Reviewer:

- **P1, the race.** Advance selects the Reviewer once (`task_advance.py:10371-10378`)
  and passes it explicitly; `dispatch_review` rechecks it against policy and
  availability. If the selected Reviewer is paused, loses its account or is no
  longer allowed in between, `dispatch_review` refuses with a route-unavailable
  code and advance calls `_reviewer_fallback` (10385-10388), which dispatches
  the other key from the order as an explicit request (10396-10400). For an
  OpenCode Task mapped to `claude-reviewer` that is `codex-reviewer`, against
  c7505501223 and against section 8.
- **P2, the blocked redispatch.** On `REVIEWER_ATTENTION`,
  `_blocked_fallback_reviewer` (10125-10131) picks the other eligible key for
  version N+1 with the formal selection.

Rule (Task 3): advance derives the kind of the version it is about to
dispatch first (`review_classify.classify_version_space`, the S12 change
above; for a refusal re-run, the kind of `rerun_version`). When that kind is
`KIND_SECURITY`:

1. P2 is not offered: `blocked_reviewer` stays `None`, so neither
   `REVIEW_BLOCKED`/`REVIEWER_FALLBACK` codes are added nor a key is passed
   from `_blocked_fallback_reviewer`. P2 is also not offered when the one claim
   it counts at the head (7160-7163) is a security claim.
2. P1 is not offered: on any refusal of the first `dispatch_review` call,
   `_reviewer_fallback` is not called. A route-unavailable refusal
   (`_REVIEWER_ROUTE_UNAVAILABLE`) ends the step `REVIEWER_UNAVAILABLE` with the
   refusal code and `REVIEWER_UNAVAILABLE` (the existing stop at 10409-10411),
   with no `REVIEWER_FALLBACK` code; `WORKER_QUOTA_UNAVAILABLE` takes the quota
   wait of section 8. Either way `dispatch_review` is called **once**, refused
   before it writes a claim, so no version is used and no other Reviewer is
   started.
3. The only key advance passes as `reviewer=` for a security version is the
   one the security selection of section 4 returned for that version. Advance
   never turns a formal alternate into an explicit security request.
4. The next advance runs the same security selection again, so it names the
   same mapped Reviewer or stops with its refusal again. Leaving the mapped
   Reviewer stays the explicit PM request of step 2, with the Owner decision
   that needs; no code path makes that choice.

Formal versions keep P1 and P2 unchanged (#1831, #289 order).

Other callers: the repair auto-review calls `dispatch_review`
(`review_repair.py:2127-2138`, `kind='security'` for a security packet at
2136-2137) without an explicit `reviewer=` and with no fallback, so it always
gets the section 4 selection and the writer hold of 5.2. `dispatch_review` itself has no fallback; it refuses.
The two functions of S21 are the only Reviewer fallbacks in the read list
(file search for `_reviewer_fallback`, `_blocked_fallback_reviewer` and
`REVIEWER_FALLBACK` over `tools/llmtool/llmtool/` finds only
`task_advance.py`). The CLI in `task_submission_cli.py` passes the PM's
explicit request; Task 4 records in its hand-back whether it adds any
fallback of its own (section 2.2).

## 5. (a) Collecting a finished dispatched security claim, and the hold

### 5.1 The collector

New module `tools/llmtool/llmtool/review_security_collect.py` (Task 2), one
public function `collect_security_claim(store, task_id, *, executor_task,
pr_number, version)`. It turns one finished DISPATCHED security claim of a
route that ends DISPATCHED (today only the Claude Reviewer; Codex and AGY end
COMPLETED and never reach it) into **the same COMPLETED claim shape the Codex
and AGY paths write** in `dispatch_review` (`review_dispatch.py:3333-3359`):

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
   (`review_result.py:611-647`). It must be `DISPATCHED` and have a string
   `native_session_id` and `reviewer_task`. Its Reviewer D6 registration must
   bind that session (`review_result._reviewer_session_bound`,
   `review_result.py:713-729`), and the registration's agent id (the Reviewer
   key `_create_d6` registers, `review_dispatch.py:570`) must name a route that
   ends DISPATCHED. Anything else: `NOT_APPLICABLE`, nothing written.
2. Call `review_transcript.unposted_verdict(claim, task)`
   (`review_transcript.py:301-339`) after Task 1 makes its extraction and
   selection kind-aware (section 6.2): for a security claim it extracts
   security-marker blocks from the transcript and selects the one bound
   security block. It returns `(state, code, block)` and already screens the
   selected block (333-338); the collector does not screen again and never
   reads the transcript itself. Each return is handled explicitly:

   | `unposted_verdict` returns | Collector | Claim after |
   | --- | --- | --- |
   | state not `ENDED`, not `BLOCKED`, code `None` (`RUNNING`) | `NOT_READY`, nothing written | open |
   | `BLOCKED`, `REVIEWER_WAITING_APPROVAL` (324) | that code, nothing written | open |
   | `UNKNOWN`, `REVIEWER_SESSION_UNKNOWN` (327), or an account code from `_claim_config_dir` (315, 318) | that code, nothing written | open |
   | `ENDED`, `REVIEWER_TRANSCRIPT_UNAVAILABLE` (330) | that code, nothing written | open |
   | `ENDED`, code `None`, one block | step 3 | COMPLETED |
   | `ENDED`, `REVIEWER_VERDICT_WITHHELD` (338), no block | step 3a | COMPLETED (withheld) |
   | `ENDED`, `REVIEWER_VERDICT_MISSING` / `_AMBIGUOUS` / `_NOT_EXACT` / `_BINDING_MISMATCH` / `_NO_FINDINGS` (277, 290-292, 297) | step 4 | UNKNOWN with `failure_reason` |
   | `NOT_APPLICABLE` (307, 311) | `NOT_APPLICABLE`, nothing written | unchanged |

3. ENDED with exactly one bound, screened security block: classify it with the
   generalised `_security_verdict` (section 7). Store the verdict word the
   block's status line carries (`PASS`, `FIX`, `FAIL`, `BLOCKED`) and the
   block unedited as `review_text`, and require the stored word and the
   classifier to agree on PASS versus not-PASS, the check
   `_completed_claim_result` applies later (`review_result.py:789-794`).

   Step 3a, `REVIEWER_VERDICT_WITHHELD`: store the existing withheld form,
   `verdict='BLOCKED'`, `review_text=''` (the representation
   `dispatch_review` writes, `review_dispatch.py:3342-3346`). The collector
   does not reread the transcript, retry the screen, rephrase or summarise
   the text, or store any replacement text; it reports the refusal as
   metadata only (code, Task, version). Section 5.4 makes this result
   terminal.
4. ENDED with no exact, bound block: write `UNKNOWN` with a fixed
   `failure_reason` from the existing closed set
   (`review_dispatch.REVIEW_FAILURE_REASONS`, `review_dispatch.py:66-76`):
   `REVIEWER_VERDICT_MISSING` gives `NO_FINAL_MESSAGE`,
   `REVIEWER_VERDICT_AMBIGUOUS` gives `VERDICT_AMBIGUOUS`,
   `REVIEWER_VERDICT_NOT_EXACT` gives `REVIEW_HEADER_MISMATCH`,
   `REVIEWER_VERDICT_BINDING_MISMATCH` gives `VERDICT_BINDING_MISMATCH`,
   `REVIEWER_VERDICT_NO_FINDINGS` gives `VERDICT_TEXT_INVALID`. Any other
   code writes nothing. Never write a verdict the transcript does not hold.
5. Write with `compare_and_update` against the record's
   `review_dispatch_claim` (the pattern at `review_dispatch.py:3360-3362`); a
   lost race re-reads and returns the stored state, so the write happens at
   most once. Attach transcript usage or `usage_unknown` as
   `_record_claude_claim_usage` does (`review_result.py:837-894`).
6. After the write, stop the Reviewer background session as
   `record_review_result` does (`review_result.py:1169-1177`).

The store refuses all three security transitions this needs today (S17, S18):
`CLAIMED -> DISPATCHED` (`task_store.py:7606-7607`), `DISPATCHED -> COMPLETED`
(only the `dispute_ruling` case at 7631-7652 exists) and `DISPATCHED ->
UNKNOWN` (no case). Task 2 adds, for a claim with `review_kind == 'security'`
and no `purpose`, and only for an account mode other than `CODEX_CLI` (the
DISPATCHED-ending route; Codex keeps its CLAIMED-to-COMPLETED-only rule):

- `CLAIMED -> DISPATCHED` with the same field rules as the formal case
  (7602-7630);
- `DISPATCHED -> COMPLETED`, copying the ruling rule at 7631-7652: every field
  of `before` kept, `native_session_id` a string, `review_result` added (the
  Codex shape above, which the COMPLETED validator at 3253-3263 checks), and
  `usage` or `usage_unknown` added at most once;
- `DISPATCHED -> UNKNOWN` with exactly a `failure_reason` from the closed set
  (validator 3150-3151) added, and nothing else changed.

Every other security transition stays refused.

### 5.2 The step that collects, and the hold

The step is in `task_advance.decide` (Task 3), **ahead of** the formal
matching at `task_advance.py:6895-6898`. It reads security claims at
`(pr, head)` through `review_classify.classify_item_kind == KIND_SECURITY` and
never returns a formal step for them, so the #3801 rule (a security claim never
picks the formal step) is kept.

Open security claim (the hold rule, one function shared by advance and
dispatch; it lives in `review_result.py` so both Task 3 and Task 4 import it
without sharing a write list):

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
- a `COMPLETED` security claim whose stored result `_completed_claim_result`
  (after Task 1, section 5.4) still refuses `REVIEW_RESULT_INVALID`: the
  existing #3270 stop `REVIEW_UNUSABLE_STOPPED` with
  `COMPLETED_REVIEW_RESULT_UNRECORDABLE` (`task_advance.py:5607-5610`), checked
  before `RECORD_SECURITY_RESULT` as `_completed_result_unrecordable`
  (5613-5656) does for formal claims, but looked up with
  `kind=KIND_SECURITY`. So a result that can never be recorded is a stop,
  never a step that repeats;
- a `COMPLETED` security claim holding the withheld form of 5.4 whose event
  is not stored: `RECORD_SECURITY_RESULT` **without any post** (there is no
  text to post, and no replacement text is posted); it calls only
  `record_review_result(kind=KIND_SECURITY, version=N)`;
- any other `COMPLETED` security claim whose REVIEWER event is not stored:
  `RECORD_SECURITY_RESULT`. It posts the stored text once through the existing
  receipt path (`review_dispatch._ensure_verdict_posted`,
  `review_dispatch.py:2679`, the replay path at 3066-3071; the security binding
  and marker are already handled at 2489-2490 and 2503-2504), then calls
  `record_review_result(kind=KIND_SECURITY, version=N)`, whose COMPLETED branch
  records the `secreview-` event (`review_result.py:1082-1084`, `1141-1147`).
  "Stored" means the event id from `_completed_claim_result` is among the
  head's events. The post guard needs the claim's Reviewer key (S11); Task 4
  makes `_reviewer_key_from_text` read the security marker, so until Task 4
  lands only Codex `CODEX_CLI` claims post. This also records Codex security
  results that today need the manual `task review-result --version 9N` (see
  `_is_security_claim` docstring, `task_advance.py:5413-5415`);
- a quota-stopped claim: section 8;
- nothing open and every result recorded: fall through to today's logic
  unchanged (formal matching, `_pre_review_action`, the merge-gate check at
  DISPATCH_REVIEW).

**Hold at the writer** (Task 4): in `dispatch_review`'s security branch
(`review_dispatch.py:3104`), before the claim is written (3199-3210), refuse
the new code `SECURITY_REVIEW_IN_PROGRESS` when another security claim at the
same PR and head is open by the table above. The same-version branch
(3043-3087) runs first and is unchanged, so a call for the open claim's own
version still turns a stale `CLAIMED` into `UNKNOWN` (3073-3086) and never
deadlocks. The refusal writes nothing, so no version is used up.

Writers of new claims: in the read list, new claims are appended only in
`dispatch_review` (`review_dispatch.py:3207-3208`, kind formal or security) and
`dispatch_arbiter` (`review_dispatch.py:3637`, ruling claims). The callers of
`dispatch_review` in the read list are advance (`task_advance.py:10359-10400`)
and the repair auto-review (`review_repair.py:2127-2138`, a new head only);
the CLI calls it from `task_submission_cli` (outside the read list). The store
accepts an appended claim only in state `CLAIMED` (`task_store.py:7569-7575`)
and refuses any security claim on a new Task (`4973-4977`), so every new
security claim is a store append that a writer must check first. Whether any
other module appends one is part of the Task 1 search (section 2.2); if one
does, it must call the same hold function, and Task 1 returns BLOCKED naming
the file.

### 5.3 Why this cannot loop

1. At most one security claim per head is open: the hold refuses a second one
   at the writer, before it writes.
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
6. A refused selection (mapped Reviewer quota-blocked or not allowed) writes no
   claim and uses no version, so waiting on it cannot climb versions either.
7. No fallback starts a second Reviewer (section 4.1): a security step calls
   `dispatch_review` at most once, so a refusal cannot be followed by a
   dispatch of another Reviewer in the same step, and the next step repeats
   the same selection.
8. Every COMPLETED security claim is either recordable or a stop. A withheld
   result is recordable by section 5.4, so its `RECORD_SECURITY_RESULT` step
   stores one event and is not chosen again; any other unrecordable stored
   result picks the #3270 stop instead of `RECORD_SECURITY_RESULT` (5.2), so
   no step re-runs a recording that must refuse (F2 of review v2).

### 5.4 The withheld result is terminal

The withheld form is a COMPLETED security claim whose `review_result` passes
the identity checks of `_completed_claim_result` (`review_result.py:764-773`:
task, run, contract, head, `review_text` a string), whose stored word is
exactly `BLOCKED` (`review_classify.classify_held_verdict` gives
`WORD_BLOCKED`, `review_classify.py:113`, `140`) and whose `review_text` is
exactly `''`. It is written by `dispatch_review` for a structured route
(`review_dispatch.py:3342-3346`) and by the collector for a Claude route
(5.1 step 3a).

Rule (Task 1, `review_result.py`): in `_completed_claim_result`, after the
identity checks and the claim stamp check (774-778), and only for
`KIND_SECURITY`, the withheld form returns
`latest = (claim_stamp, None, 'REVIEW_BLOCKED', 0)` without calling
`_security_verdict` and without reading any text. Its event id is the same
identity hash with `outcome='REVIEW_BLOCKED'`, `comment_id=None` and
`kind='security'` (the form of `verdict_event_id`, `review_result.py:426-434`,
and of the identity at 795-800), so it is deterministic and
`record_completion_event` replays it. Everything else is unchanged: empty
text with any other word (`PASS`, `FIX`, `FAIL`) still refuses
`REVIEW_RESULT_INVALID`; non-empty text is still classified; a formal claim's
withheld form keeps today's handling (#3270 stop); `REVIEW_BLOCKED` is never
PASS.

Effects on every caller (S22):

- `record_review_result` (1082-1084) records one `secreview-` REVIEWER event
  with outcome `REVIEW_BLOCKED`, `comment_id` `None`, `findings_count` 0. No
  text is posted, screened again or published.
- The merge gate (`task_advance._merge_security_claim`, 3892-3982) reads the
  stored word `BLOCKED` as non-PASS, unchanged: `MERGE_SECURITY_REVIEW_NOT_PASS`
  at that head. No security PASS is granted.
- `review_repair._failed_security_event` gets outcome `REVIEW_BLOCKED` and
  `comment_id` `None` and refuses `REVIEW_FAIL_EVENT_MISSING`
  (`review_repair.py:742-749`), unchanged: no repair packet is built from a
  withheld text, so nothing withheld reaches a Developer.
- `review_dispatch.py:3142` reads only a stored PASS; unchanged.
- Advance (Task 3) stops at the existing `REVIEW_SECURITY_NOT_PASS` step for
  that head; the PM handles it as a sensitive-screen refusal (BLOCKED,
  metadata only) and the work moves only through a new head. Advance never
  dispatches a new security version for the withheld head by itself.

This also gives the already reachable withheld Codex security result a
recordable, terminal form.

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

### 6.2 Prompt and delivery, per route

- Prompt: already built for any route. `_render_review_prompt`
  (`review_dispatch.py:2972-3000`) rewrites the formal prompt into the
  security marker type, binding and accept line and adds the security focus.
  The actor in the marker template comes from
  `task_submission_cli.run_task_review_prompt` (outside the read list,
  section 2.2). Task 4 reads it, reports which actor it writes, and makes the
  security template name the dispatched Reviewer's actor if it does not.
- Codex: unchanged (JSON reply, `_parse_codex_review_inner` with `kind`).
- AGY (Task 4): `_parse_agy_review` gains `kind` as
  `_parse_codex_review_inner` has it (`review_dispatch.py:705-706`,
  `775-783`). For `KIND_SECURITY` the expected marker is
  `type=security_review_verdict actor=AGY`, the expected binding is the
  security binding, and the classifier is the generalised `_security_verdict`
  (section 7) instead of `_comment_verdict`. The JSON envelope, field set,
  bounds and failure reasons are unchanged. `_dispatch_agy` gains `kind` and
  passes it to its parser; `dispatch_review` passes `kind=kind` to it
  (3312-3315) and to an injected `agy_runner` (3317-3320). The AGY run still
  ends `COMPLETED` in the same call, so it needs no collector and its claim
  has the Codex shape. The AGY prompt bound (`_AGY_REVIEW_MAX_PROMPT`,
  `review_dispatch.py:47`) applies unchanged; the security prompt is the
  formal prompt plus one line. The refusal diagnostics (S13) learn the
  security prefixes in the same Task.
- Claude (Task 1, Task 2): no JSON envelope. The Reviewer is read-only and
  cannot post; its verdict is the one block in its transcript. The claim kind
  is carried through every stage of `review_transcript` (S8), producer to
  consumer:
  1. **Extraction.** A new constant `_SECURITY_MARKER =
     '<!-- activity: type=security_review_verdict actor='` sits next to
     `_MARKER`, which keeps its formal value (it is imported by
     `dispute_arbiter.py`, S8). `verdict_blocks(session_id, config_dir,
     reviewer_task, *, kind=KIND_FORMAL)` splits on `_MARKER` for formal and
     on `_SECURITY_MARKER` for security, with the same `_verdict_lines` and
     `_opens_fence` handling (`review_transcript.py:203-222`): a block is the
     whole text from its marker, findings and evidence included, and a block
     opened in a code fence ends at the closing fence. The default keeps every
     existing caller formal.
  2. **Propagation.** `unposted_verdict` passes the kind it already reads
     (`review_transcript.py:303`) to `verdict_blocks` (328) and to
     `select_verdict` (331). So a security claim yields only security-marker
     blocks and a formal claim only formal ones.
  3. **Selection.** `select_verdict(blocks, *, task, head, version,
     kind=KIND_FORMAL)` and `_exact_header(block, binding, *, kind)`: for a
     security claim the binding is the exact
     `LLMTOOL-SECURITY-REVIEW-BINDING v1 task=... run=... contract=...
     head=...` line (the `_SECURITY_BINDING` form), the first line must match
     the generalised security marker (section 6.1), the counted binding prefix
     is `LLMTOOL-SECURITY-REVIEW-BINDING`, a formal binding line in the block
     refuses, the accept line is `SECURITY ACCEPT`, and the classifier is the
     generalised `_security_verdict` (section 7) instead of `_comment_verdict`.
     Exact binding, "exactly one bound block" (ambiguity refusal, 289-292),
     the actor check of section 7 and the "FAIL needs findings" rule
     (294-297) apply unchanged.
  4. **Screen.** Unchanged (333-338): the selected block is screened; a
     refusal returns `REVIEWER_VERDICT_WITHHELD` with no block, which the
     collector handles by 5.1 step 3a.
  5. **Repost.** `truncated_fail_repost` (353-413) refuses a security claim
     with `REPOST_NOT_CLAUDE_REVIEWER` before any account, transcript or
     comment read (its formal `_comment_verdict` comment read does not apply
     to security; no pre-#2536 truncated security relay exists). Its caller
     `task_submission_cli.py:3768` needs no change.
  The collector (5.1) stores the result.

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
(`review_result.py:304-310`), written once for any actor. With it an `AGY` or
`Claude` security verdict is refused for any head with a Claude-family writer,
and a `Codex` one for any head with a Codex-family writer. The Codex adapter's
own check (`_parse_codex_review_inner`, `review_dispatch.py:794-799`, with a
synthetic Claude-family task) stays valid under it; the AGY adapter classifies
with the real Task (`review_dispatch.py:1825`), as it does for formal review.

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
| Selected Reviewer quota-blocked before the claim | Mapped or explicit key: refuse `WORKER_QUOTA_UNAVAILABLE`, no claim, no version used; advance stops `REVIEW_QUOTA_WAITING` until the availability record clears, then names the same security version. **No fallback** to another Reviewer (section 4 step 3; in advance, section 4.1). Unmapped route: the order skips the blocked key, as the formal path does. | `worker_availability.fresh_quota_fail`, `REFUSAL_CODE` (`worker_availability.py:53`, `138`); `review_dispatch.py:3038-3039`, `3226-3227`, `3269-3270` |
| Selected Reviewer paused, unconfigured or no longer allowed between advance's selection and `dispatch_review`'s recheck | `dispatch_review` refuses with a route-unavailable code before writing a claim; advance offers no fallback (section 4.1) and stops `REVIEWER_UNAVAILABLE` naming that code. No claim, no version used, no other Reviewer started; the next advance selects again. | `task_advance.py:6968-6969`, `10371-10411`, `7106-7149` |
| Quota during the run, no session recorded | Claim `UNKNOWN`, `unknown_reason` `QUOTA_OR_USAGE_LIMIT`, observation written for the Reviewer. Ended, so the hold releases. Advance: `REVIEW_QUOTA_WAITING` while the availability record blocks (generalise `_head_quota_review_claim`, today formal only at `task_advance.py:7036`; the blocked Reviewer comes from the claim's D6 registration through `_review_claim_reviewer`, `task_advance.py:6981-7005`, which already works for any route), then a stop that names the next security version with the same selection (so the same mapped Reviewer). No automatic dispatch. If a later version at the head PASSes, this claim is a lost attempt and the merge gate skips it. | `review_dispatch.py:3368-3412`; `task_advance.py:7016-7082`, `10070-10088` |
| Quota during the run, session recorded (Claude) | Open by the table in 5.2 until the collector sees the session ENDED; then UNKNOWN with `failure_reason` (no verdict block) or COMPLETED (a block). Not a lost attempt (#3825 requires no session), so a non-PASS result blocks that head until a new head is published. | `review_result.py:182-188` |
| Quota during the run (Codex, AGY) | The adapter refuses in the same call; the claim is written `UNKNOWN` as today (no `review_result`), ended. Same advance handling as the row above it. | `review_dispatch.py:3368-3412`, `1881-1889` |
| `CLAIMED` left by a crash | Open; advance stops `SECURITY_REVIEW_PENDING` and names the same version. A same-version dispatch turns it `UNKNOWN` with `CAUSE_NOT_ESTABLISHED`. | `review_dispatch.py:3073-3086` |
| `UNKNOWN` without session, failure or result, and no PASS at the head | Ended. Advance stops with the existing security-unknown step and names the next security version; the PM dispatches. `_unknown_claim_next_dispatch` keeps excluding security (`task_advance.py:5572`), so advance never auto-dispatches it. | `task_advance.py:5555-5604` |
| Session ended with no verdict, or an ambiguous one | Collector writes `UNKNOWN` with a fixed `failure_reason`. Ended; non-PASS at that head (merge gate unchanged). | section 5.1 step 4 |
| Verdict withheld by the screen (any route) | COMPLETED `BLOCKED` with empty text; one `REVIEW_BLOCKED` event recorded without any post; ended, non-PASS at that head; advance stops `REVIEW_SECURITY_NOT_PASS`; the PM reports metadata only. Not a lost attempt (it holds `review_result`, `review_result.py:164-166`). Never retried or reworded. | section 5.4; `review_dispatch.py:3342-3346`; `review_transcript.py:333-338` |
| Stored COMPLETED result unrecordable for any other reason | #3270 stop `COMPLETED_REVIEW_RESULT_UNRECORDABLE`, never a repeated recording step | section 5.2; `task_advance.py:5607-5656` |
| Session state cannot be read | Collector returns the existing `REVIEWER_SESSION_UNKNOWN` (`review_transcript.py:326-327`); the claim stays open; advance stops `SECURITY_REVIEW_PENDING`. A stall that is reported, never a re-dispatch. | |

A long Claude quota window therefore stalls OpenCode security review rather
than moving it to Codex. That follows c7505501223; moving it needs an Owner
decision and an explicit PM request (section 4).

## 9. Ordered Tasks

Four Tasks, in this order. Write lists do not overlap (each file appears in
exactly one write list). Each Task also follows the test data rule (Owner #763
A) and adds its own new test file. An existing test listed under "pins" is
read for behaviour that must not change; only the existing tests named in a
Task's write list may be edited, and only where they pin the Codex-only
behaviour that Task replaces. If a Task finds another test or module it must
edit, it returns BLOCKED naming the file instead of widening its list.

The Claude and AGY security paths become reachable only in Task 4, after the
reader (Task 1), collector (Task 2) and advance steps (Task 3) exist, and Task
4 lands the dispatch hold together with the selection change. No intermediate
state can create a DISPATCHED security claim without the hold.

### Task 1: actor-neutral security verdict reader, transcript selection, package search

- Goal: sections 6.1, 6.2 (Claude transcript part: extraction, propagation,
  selection, repost refusal), 7, the withheld rule of 5.4, the shared
  open-claim function of 5.2, and the package search of section 2.2.
- Observable acceptance:
  1. A bound security text with `actor=Claude` for an OpenCode-authored Task
     classifies `REVIEW_PASS` through `_security_verdict` exactly when it has
     marker `PASS`, status `PASS`, `SECURITY ACCEPT` and the exact binding;
     otherwise bound means `REVIEW_FAIL`, unbound means `None`. The same holds
     for `actor=AGY`.
  2. A security text whose actor shares a family with any head writer returns
     `None` (a Claude or AGY marker on a Claude-authored Task; a Codex marker
     on a Codex-authored Task); unknown writer families return `None`.
  3. Existing Codex security results classify exactly as before.
  4. `task_advance._security_comment_code` reads a Claude security PASS
     comment as PASS and a Claude security FIX as NOT_PASS, with no edit to
     `task_advance.py`.
  5. Through real extraction, not pre-extracted blocks: with a transcript
     `.jsonl` fixture file in a temporary config directory, an injected
     session-state runner reporting the session ended, and the screen
     function monkeypatched (test data rule), `unposted_verdict` on a
     security claim returns `('ENDED', None, block)` where `block` is the
     whole Claude security block from its marker, findings included, and a
     fenced block ends at its fence. A transcript holding only a formal block
     gives `REVIEWER_VERDICT_MISSING` for a security claim; two bound security
     blocks give `REVIEWER_VERDICT_AMBIGUOUS`; a security block with the
     formal binding or the wrong actor for the claim is not selected. A formal
     claim on a transcript holding only a security block gives
     `REVIEWER_VERDICT_MISSING`, and existing formal extraction and selection
     results are unchanged (`test_review_transcript.py` passes, only extended).
     With the monkeypatched screen refusing, a security claim returns
     `REVIEWER_VERDICT_WITHHELD` with no block.
  6. `truncated_fail_repost` refuses a security claim with
     `REPOST_NOT_CLAUDE_REVIEWER` before any transcript or comment read.
  7. Withheld (5.4): `_completed_claim_result` on a COMPLETED security claim
     with `verdict='BLOCKED'`, `review_text=''` returns outcome
     `REVIEW_BLOCKED`, `comment_id` `None`, findings 0, and the event id of
     the identity of 5.4; `record_review_result(kind=security)` records one
     `secreview-` event and a second call creates none. Empty text with
     `PASS`, `FIX` or `FAIL`, an identity mismatch, and the formal withheld
     form still refuse `REVIEW_RESULT_INVALID`.
     `review_repair._failed_security_event` for that event still refuses
     `REVIEW_FAIL_EVENT_MISSING`.
  8. `review_result.security_claim_open(claims, claim)` returns the table of
     5.2 for each row.
  9. The hand-back lists every hit of the section 2.2 search outside the
     modules of section 2.3 and `task_submission_cli.py`, each with "names one
     Reviewer for security: yes/no"; none is UNKNOWN, and any yes outside
     every write list of section 9 is a BLOCKED naming the file.
- Read: `tools/llmtool/llmtool/review_result.py`,
  `tools/llmtool/llmtool/review_transcript.py`,
  `tools/llmtool/llmtool/review_classify.py`,
  `tools/llmtool/llmtool/reviewer_families.py`,
  `tools/llmtool/llmtool/review_dispatch.py`,
  `tools/llmtool/llmtool/task_completion.py`,
  `tools/llmtool/llmtool/task_advance.py` (lines 3680-3990 and 5400-5610),
  `tools/llmtool/llmtool/review_repair.py` (lines 700-770),
  `tools/llmtool/llmtool/dispute_arbiter.py` (its `review_transcript` uses,
  which must keep working unchanged),
  and for the search every module under `tools/llmtool/llmtool/` except
  `task_submission_cli.py` (Task 4 reads it);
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
  `test_lost_security_attempt.py`,
  `test_review_classify_guard_2680.py` (new code reads kinds and words only
  through `review_classify`), `test_empty_review_text_3270.py` (empty stored
  text; the formal case must stay refused; named from a file-name search,
  contents not read; if it pins the security case as refused, the Task
  returns BLOCKED naming it). Tests that use `dispute_arbiter`'s transcript
  reading must pass unchanged; if one must change, the Task returns BLOCKED
  naming it.

### Task 2: collector and store transitions

- Goal: section 5.1.
- Observable acceptance:
  1. End to end through the real `review_transcript.unposted_verdict` (not a
     mocked block): for a DISPATCHED security claim whose transcript `.jsonl`
     fixture holds one bound Claude security PASS (session state runner
     injected, screen monkeypatched to accept), `collect_security_claim`
     writes COMPLETED with exactly the `review_result` keys of the Codex path
     and the block unedited as `review_text`, and `_completed_claim_result`
     on the stored claim returns `REVIEW_PASS`.
  2. A bound FIX gives COMPLETED with a non-PASS word. With the monkeypatched
     screen refusing, the collector stores `verdict='BLOCKED'`,
     `review_text=''`, calls the screen once, does not read the transcript
     again, and `record_review_result(kind=security)` on the stored claim
     records one `REVIEW_BLOCKED` event (Task 1 acceptance 7). Each
     `REVIEWER_VERDICT_*` code of the 5.1 table gives UNKNOWN with its mapped
     `failure_reason`; each "nothing written" row writes nothing and leaves
     the claim DISPATCHED.
  3. A session not ENDED returns `NOT_READY` and writes nothing; a second call
     after the write writes nothing.
  4. A claim whose Reviewer registration names another Reviewer, a claim of a
     route that ends COMPLETED (Codex, AGY), or a formal, ruling or
     unknown-kind claim, is refused with nothing written.
  5. The store accepts exactly the three security transitions of 5.1
     (`CLAIMED -> DISPATCHED`, `DISPATCHED -> COMPLETED`, `DISPATCHED ->
     UNKNOWN` with a fixed `failure_reason`) for a non-`CODEX_CLI` security
     claim, and still refuses them for a `CODEX_CLI` security claim and every
     other security transition with `REVIEW_DISPATCH_CLAIM_TRANSITION_INVALID`.
     Before this Task all three were refused (S17, S18).
  6. Formal and ruling claim transitions are unchanged (the existing
     `test_task_store.py` cases pass unchanged).
- Read: `tools/llmtool/llmtool/task_store.py`,
  `tools/llmtool/llmtool/review_result.py`,
  `tools/llmtool/llmtool/review_transcript.py`,
  `tools/llmtool/llmtool/review_dispatch.py`,
  `tools/llmtool/llmtool/review_classify.py`,
  `tools/llmtool/llmtool/review_session_stop.py`,
  `tools/llmtool/llmtool/task_completion.py`,
  `tools/llmtool/llmtool/task_submission_cli.py` (`_screen_text` only, to
  know what the test monkeypatches; the collector does not call it),
  `docs/design/review-reader-inventory-2680.md`, this note, and the pinning
  tests below.
- Write: `tools/llmtool/llmtool/review_security_collect.py` (new),
  `tools/llmtool/llmtool/task_store.py`,
  `tools/llmtool/tests/test_security_collect_289.py` (new),
  `tools/llmtool/tests/test_task_store.py`.
- Pins current behaviour: `test_task_store.py`, `test_lost_security_attempt.py`,
  `test_review_result_usage_classify_2680.py`, `test_review_result.py`,
  `test_review_transcript.py` (as extended by Task 1).

### Task 3: advance steps, hold stop and quota wait

- Goal: section 4.1 (no Reviewer fallback for a security dispatch, S21),
  section 5.2 (advance side, including the withheld and unrecordable steps),
  5.3, 5.4 (advance side), section 8 (advance side), and S12.
- Observable acceptance:
  1. With a DISPATCHED security claim at the head, `advance` calls the
     collector (injected) and, on `NOT_READY`, stops `SECURITY_REVIEW_PENDING`
     with no `dispatch_review` call; repeated advances never call
     `dispatch_review`.
  2. With a COMPLETED Codex security claim and no stored event, `advance`
     posts once (injected poster) and records one `secreview-` event; the next
     advance does not choose `RECORD_SECURITY_RESULT` again.
  3. After a recorded security PASS the next dispatch is the formal version
     (the #3795 result is unchanged); after a non-PASS the step is the
     existing `REVIEW_SECURITY_NOT_PASS`.
  4. A security selection refused `WORKER_QUOTA_UNAVAILABLE`, and a
     quota-stopped security claim, wait on the selected Reviewer's
     availability record and then name a security version without
     dispatching it and without naming another Reviewer.
  5. The DISPATCH step selects the Reviewer with the kind of the version it
     dispatches.
  6. A security claim still never picks a formal step (#3801 tests pass
     unchanged).
  7. The race of section 4.1: for an OpenCode Task whose security selection
     (injected) returns `claude-reviewer`, an injected `dispatch_review` that
     refuses the first call with each code of `_REVIEWER_ROUTE_UNAVAILABLE`
     (`ROLE_MODEL_NOT_ALLOWED`, `REVIEWER_ACCOUNT_UNCONFIGURED`,
     `REVIEWER_NOT_ALLOWED`) for a security version is called exactly once,
     never with `reviewer='codex-reviewer'` (or any key other than the
     selected one); `_reviewer_fallback` is not called; the step is
     `REVIEWER_UNAVAILABLE` with the refusal code and no `REVIEWER_FALLBACK`
     code; no claim is written. The same holds with `formal_reviewer_order`
     present and absent (legacy branch).
  8. On `REVIEWER_ATTENTION`, no P2 alternate is offered when the version to
     dispatch is security kind or the one claim at the head is a security
     claim (`REVIEW_BLOCKED`/`REVIEWER_FALLBACK` not added, no explicit
     `reviewer=` from `_blocked_fallback_reviewer`). For a formal version P1
     and P2 behave exactly as before (existing fallback tests pass unchanged).
  9. Withheld (5.4): with a COMPLETED security claim `verdict='BLOCKED'`,
     `review_text=''` and no stored event, the first advance records one
     `REVIEW_BLOCKED` `secreview-` event and the injected poster is never
     called; the next advance does not choose `RECORD_SECURITY_RESULT`, stops
     `REVIEW_SECURITY_NOT_PASS` and calls neither the collector nor
     `dispatch_review`. Repeating advance changes nothing.
  10. A COMPLETED security claim whose stored result is otherwise unrecordable
     (for example a bound text for another head) stops
     `REVIEW_UNUSABLE_STOPPED` with `COMPLETED_REVIEW_RESULT_UNRECORDABLE`,
     never calls `record_review_result` or `dispatch_review`, and a repeated
     advance gives the same stop.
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
  `test_completed_unrecordable_next_3270.py` and
  `test_empty_review_text_3270.py` (the #3270 formal stop; named from a
  file-name search, contents not read; they pass unchanged),
  `test_review_classify_guard_2680.py`, and for the formal fallbacks
  `test_review_blocked_fallback.py` (P2) and `test_reviewer_order_289.py`
  (order-based P1/P2; named from a file-name search, contents not read). If
  a P1 or P2 pinning test must change for the security case, the Task returns
  BLOCKED naming it.

### Task 4: dispatch hold, configured security Reviewer, AGY security adapter

- Goal: section 4, the dispatch hold of 5.2, the AGY part of 6.2, S10, S11,
  S13, the prompt actor of 6.2, and the reading of `task_submission_cli.py`
  in section 2.2. The `policy.json` value needs the approval the PM records
  for rule changes; without it the Task delivers the code with the key
  absent, and the value waits.
- Observable acceptance:
  1. `dispatch_review(kind=security)` refuses `SECURITY_REVIEW_IN_PROGRESS`,
     writing nothing, while another security claim at the PR and head is open
     (by `review_result.security_claim_open`); a same-version call still turns
     a stale CLAIMED claim UNKNOWN.
  2. With `security_reviewer_by_author_route` `{"opencode":
     "claude-reviewer"}`, an OpenCode Task's implicit security Reviewer is
     `claude-reviewer`; with `claude-reviewer` quota-blocked or not allowed
     the selection refuses (`WORKER_QUOTA_UNAVAILABLE` /
     `REVIEWER_NOT_ALLOWED`) and never returns `codex-reviewer`; a Claude
     Task's is `codex-reviewer`; an explicit same-family request refuses
     `SECURITY_REVIEWER_SAME_FAMILY`; with no mapping and no order it refuses
     `SECURITY_REVIEWER_UNCONFIGURED`.
  3. An explicit `agy-reviewer` security request for an OpenCode Task is
     selected; for a Claude-authored Task it refuses
     `SECURITY_REVIEWER_SAME_FAMILY`; `agy-reviewer` is never selected
     implicitly.
  4. An injected AGY reply with a bound `actor=AGY` security PASS gives a
     COMPLETED claim with the Codex `review_result` keys that
     `_completed_claim_result` reads as `REVIEW_PASS`; a formal-marker reply
     to a security dispatch refuses `REVIEW_HEADER_MISMATCH`; AGY formal
     review is unchanged.
  5. `load_policy` accepts the new key and refuses an unknown route, an
     unknown key, `agy-reviewer` as a value, and a static same-family pair
     with `POLICY_INVALID`.
  6. No literal Reviewer key remains in the security branch of
     `_select_reviewer`; `review_dispatch` reads families from
     `reviewer_families.REVIEWER_FAMILIES`.
  7. `_claim_reviewer_key` returns the key of a Claude, Codex or AGY security
     claim from its marker, so the advance post guard allows it.
  8. The security prompt sent to a Claude or AGY Reviewer names that
     Reviewer's actor in its marker template.
  9. When the store refuses a security claim write after the Reviewer session
     started, the claim the error path leaves is open by the table of 5.2
     (so the hold applies), never ended without a session id.
  10. The hand-back states, for each `task_submission_cli.py` function named in
     section 2.2, whether it names one Reviewer for security.
- Read: `tools/llmtool/llmtool/review_dispatch.py`,
  `tools/llmtool/llmtool/review_result.py`,
  `tools/llmtool/llmtool/repair_policy.py`,
  `tools/llmtool/llmtool/repair_policy_limits.py`,
  `tools/llmtool/policy.json`, `tools/llmtool/worker-dispatch.json`,
  `tools/llmtool/llmtool/reviewer_families.py`,
  `tools/llmtool/llmtool/task_completion.py`,
  `tools/llmtool/llmtool/worker_dispatch.py`,
  `tools/llmtool/llmtool/worker_availability.py`,
  `tools/llmtool/llmtool/task_submission_cli.py` (the functions of section
  2.2, in line ranges),
  `tools/llmtool/llmtool/task_store.py` (lines 7560-7700, read only),
  `tools/llmtool/llmtool/task_advance.py` (lines 3395-3440 only),
  `AGENTS.md`, `.claude/skills/ai-team-delivery/formal-verdict.md`, this
  note, and the pinning tests below.
- Write: `tools/llmtool/llmtool/review_dispatch.py`,
  `tools/llmtool/llmtool/repair_policy.py`,
  `tools/llmtool/llmtool/repair_policy_limits.py`,
  `tools/llmtool/llmtool/task_submission_cli.py` (`run_task_review_prompt`
  only, and only if acceptance 8 needs it),
  `tools/llmtool/policy.json`,
  `tools/llmtool/tests/test_security_reviewer_selection_289.py` (new),
  `tools/llmtool/tests/test_security_review_bound_dispatch_3628.py`,
  `tools/llmtool/tests/test_review_dispatch.py`,
  `tools/llmtool/tests/test_agy_review_verdict_parse_3240.py`.
- Pins current behaviour: `test_security_review_bound_dispatch_3628.py`,
  `test_review_dispatch.py`, `test_review_dispatch_classify_2680.py`,
  `test_review_authority.py`, `test_reviewer_families_adopt_3678.py`,
  `test_reviewer_families_lineage_3678.py`, `test_reviewer_order_289.py`,
  `test_agy_review_verdict_parse_3240.py`, `test_agy_route_wiring.py`,
  `test_agy_usage_2602.py`, `test_repair_policy.py`,
  `test_policy_new_keys_2281.py`, `test_policy_limit_keys_2281.py`,
  `test_policy_template.py`. If one of the `test_policy_*` files locks the
  `load_policy` key set and must accept the new key, the Task returns BLOCKED
  naming it so the PM adds it to the write list (file contents were not read
  here).

### Rule-file changes (PM, not a Developer Task)

S15 (`.claude/skills/ai-team-delivery/formal-verdict.md:63-65`) and S16
(`AGENTS.md:60`, the "usual formal Security ... Reviewer" sentence for
OpenCode) are rule-file text. They are changed by the PM as an approved rule
change after Task 4 lands, not by a Developer Task: they need the approval
the PM records for rule changes, and the Claude Developer route refuses any
write under `.claude/` before it starts (`developer_routes/claude.py:83-89`,
`339-340`, `CLAUDE_PROTECTED_WRITE`, #3236). Neither file is in any write list
above.

## 10. Files over 512 KiB a later Task must read

Sizes: `task_submission_cli.py` was measured by the Reviewer on the PR. The
others were measured here with the Read tool, which refuses a whole-file read
over 256 KB and reports the size; a file it returns without that refusal is
under 256 KB. No shell was used.

| File | Size | Over 512 KiB (524,288 bytes)? | Needed by |
| --- | --- | --- | --- |
| `tools/llmtool/llmtool/task_submission_cli.py` | 787,945 bytes (Reviewer, on the PR) | **Yes** | Task 2 (`_screen_text`, range), Task 4 (section 2.2 functions, ranges; may edit `run_task_review_prompt`) |
| `tools/llmtool/llmtool/task_advance.py` | 505.9 KB (Read tool) | No: at most 518,042 bytes even if KB means KiB | Task 1 (ranges), Task 3 (read and write), Task 4 (range) |
| `tools/llmtool/llmtool/task_store.py` | 414.1 KB (Read tool) | No | Task 2 (read and write), Task 4 (range) |
| `tools/llmtool/llmtool/review_dispatch.py` | under 256 KB (returned by the Read tool without the size refusal; 3,953 lines) | No | Tasks 1 to 4 |
| Every other file in this note's read list | not measured in bytes; line counts by file search: code files at most 2,141 lines (`review_repair.py`), rule and JSON files at most 626 lines (`review-reader-inventory-2680.md`); over 512 KiB would need an average above 245 bytes per line, and no file was refused by the Read tool for size where it was read | No | Tasks 1 to 4 |

`task_advance.py` is between about 6,200 bytes (if KB means KiB) and 18,400
bytes (if KB means 1,000 bytes) below the bound; Task 3 adds code to
it, so after Task 3 it is likely over 512 KiB, and the table below then
applies to it too.

Which Developer routes can read `task_submission_cli.py` (and any file over
512 KiB):

| Route | Can read it? | Evidence |
| --- | --- | --- |
| Claude Developer | **Yes**, in line ranges | The route sets no per-file read size limit: `ClaudeRoute.validate_request` (`developer_routes/claude.py:334-358`) checks only the prompt size (`max_prompt_bytes` 5,242,880, `developer-routes.json:26`) and `.claude/` writes, and binds the read scope to `read_paths` (356-357). Its Read tool reads up to 256 KB per call by line range; this run read `task_store.py` (414.1 KB) and `task_advance.py` (505.9 KB) that way. |
| AGY | **Yes** as far as llmtool goes | `AgyRoute` checks only the prompt size (`developer_routes/agy.py:65-66`); `developer-routes.json:4-15` sets no per-file limit. The AGY CLI reads the file with its own tools in the worktree. |
| OpenCode | **Yes** as far as llmtool goes | `_screen_sources` reads every `read_paths` file whole with no size cap (`opencode_direct_developer.py:490-567`, 65,536-byte chunks to end of file), and the permission envelope allows `read` on each path (582-583). Auto compaction is off (610), so a whole-file read of this size stays in the model's context; prefer ranged reads or another route. |
| `gw-agent` | **Yes**, in line ranges only (not whole) | Gateway file tools (`tools/api-agent-gateway/api_agent_gateway/`): `read_file` takes `start_line` and `max_lines` (at most 2,000, default 400; `tools.py:17-22`, `132-137`). The file itself may be up to `MAX_FILE_BYTES` = 4 MiB (`confine.py:23`, checked in `read_text` at `256-258`), so 787,945 bytes is admitted. Each result is capped at the route's `max_tool_result_bytes` = 262,144 (`developer-routes.json:51`; allowed range 256 to 1,048,576 at `developer_routes/gw_agent.py:42`): `_read_file` halves the range until it fits (`tools.py:138-141`) and reports `truncated` and `total_lines` (143-144), and refuses `RESULT_TOO_LARGE` only for a single line over the cap (145-146). `grep` scans files up to 1 MiB (`confine.py:337-339`), so it searches this file. `apply_edit` reads files up to 4 MiB and writes results up to `MAX_WRITE_BYTES` = 2 MiB (`confine.py:24`, `408-409`, `428-444`), so an edit of `run_task_review_prompt` is possible. Practical limit: the model context cap is 32,768 tokens (`context_cap_tokens`, `developer-routes.json:38`), smaller than one full 262,144-byte result, so the Developer must ask for small ranges (by `grep` line numbers) and cannot hold the whole file at once. |

Recommendation: dispatch Task 2 and Task 4, which read
`task_submission_cli.py`, to the Claude Developer; Task 1 and Task 3 also to
the Claude Developer because of `review_dispatch.py` and `task_advance.py`
size and ranged reading. `gw-agent` can read and edit these files in ranges
(table above), but its 32,768-token context makes the cross-function reading
these Tasks need slow and error-prone, so it is not recommended for them;
that is a recommendation, not a route limit. None of the four Tasks writes under `.claude/`
(section 9, "Rule-file changes"), so the Claude route's protected-write
refusal does not apply. A cross-family formal Reviewer reviews each as usual.

## 11. Self-check against the Task acceptance

- (a) to (e): sections 5, 4, 6, 7 and 8, each with code locations. For (b),
  the configured security choice cannot be replaced by an advance fallback
  (section 4.1, S21, Task 3 acceptance 7 and 8).
- No reviewer or model fixed in code, family separation kept, every formal
  Reviewer route (Claude, Codex, AGY) can do security: sections 1, 4, 6.2.
- Every place that names one security Reviewer: sections 2.1 and 2.3 for every
  module and rule file in the read list (each either has locations or is
  stated to have none); section 2.2 names the one module outside it,
  `task_submission_cli.py`, and assigns it to Task 4.
- Verified commit: `3c090b49f1a154fdfa538450571f5a0c61c49399` (header).
- Collecting a dispatched claim, the hold, and why it cannot loop: sections 5.1
  to 5.4 (with the loop conditions, including the store refusal, in
  section 3). The collection path is specified at every boundary: transcript
  extraction, kind propagation and selection (6.2, S8), screen and withheld
  handling (5.1 step 3a, 5.4, S22), store transition (5.1), recording and
  advance step (5.2, 5.3 item 8).
- Ordered Tasks with goal, acceptance, read and write lists, pinning tests,
  and no overlap between write lists: section 9. This note is in no write
  list.
- Files over 512 KiB and routes: section 10, with no UNKNOWN.
- Only this note is written.
