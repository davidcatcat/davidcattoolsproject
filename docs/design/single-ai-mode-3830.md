# #3830: single-AI mode (design)

Status: design only, no code. Source: main. Line numbers were taken at `2149aaec`
and spot-checked unchanged at `b22d2bf9` (`review_dispatch`, `review_result`,
`review_transcript`, `review_repair`, `direct_reassignment`, `task_advance`,
`task_store` and the `task_submission_cli` functions named in 3.3 and 3.5). The
lines added for the `agy-reviewer` dispute in 3.3 (`review_repair` 190, 251-294;
`task_submission_cli` 4594-4607, 5341-5345) were read at `e7fcacbf`. File
names without a folder are in `tools/llmtool/llmtool/`.

**Scope.** This note designs single-AI review only: who may review, the security
Reviewer, the dispute arbiter, the repair route tables (with reassignment to the
same route), the label and its readers, the setting and the merge gate. The Codex
Developer route is not designed here; section 6 only lists what was found and
proposes nothing. The count below and the Task split in section 8 cover single-AI
review only and leave the Codex Developer route out.

## 1. Result and stop-loss

**Both limits of the stop-loss are exceeded: 12 code files against 6, and 3
places in the advance review flow against 2.** With tests the design writes at
least 18 files: the 12 code files and 6 new test files, one per code Task.

| Measure | Limit | This design | Result |
|---|---|---|---|
| Code files written | 6 | 12 | **Exceeded** |
| Test files written, apart from the code files | not limited | at least 6 (one new per Task) | Not compared |
| Places edited in the advance review flow | 2 | 3 | **Exceeded** |

- **The comparison with the stop-loss is on code files only, 12 against 6,** because
  12 code files without tests is the figure the Owner answered on. The test files
  are named apart from them, per Task, in section 8, and are not set against the
  limit.
- The 12 code files are 11 existing files and 1 new one (section 8). The Codex
  Developer route is not counted (section 6).
- The 6 test files are new ones, one per code Task (section 8). Existing tests that
  pin a refusal this design changes were outside the read list and were not read;
  if a Task must edit one, that file is added to the Task's test files and the
  test count rises. How many is UNKNOWN.
- A dispute of a finding by a same-family `agy-reviewer` gets no ruling in this
  design (section 3.3). That needs no file beyond the 12.
- A place is one function edited in `task_advance.py`. The three are the merge gate
  (`_merge_once`), the merge result and its comment (`_merge_success`), and
  advance's final result (`_advance_step`). Every section of this note that needs
  advance is in these three; the merge step is the first of them.
- Seven more places in that flow change behaviour without being edited, because
  they call code that changes (section 3.6). If the Owner counts those too, it is
  10 against 2.
- Requiring the label on every same-family verdict, PASS and non-PASS alike
  (section 4.3), adds no file and no edited place: the checks are in
  `review_result.py` and `review_dispatch.py`, which are already counted. It adds
  one inherited place, the stop for an unposted verdict in `_advance_step`, which is
  among the seven above.

**What would be asked of the Owner:** allow 12 files and 3 places, over six code
Tasks of at most three files each, or cut the scope. The possible cuts are:

| Cut | Files left | What a single-AI user loses |
|---|---|---|
| None | 12 | Nothing |
| Dispute arbiter | 10 | A disputed finding cannot get a ruling |
| Same-route reassignment | 10 | A stuck Developer on the only direct route cannot be handed to a fresh session |
| Both | 8 | Both of the above |

**No cut reaches six files.** With both cuts made, the eight files left are the
ones that select, accept, label and merge a same-family verdict. The places can be
cut to two by leaving out the edit to advance's final result: the recorded review
result inside it already shows the label.

**This repository's behaviour is unchanged with the mode off.** The mode is off
unless a configuration value turns it on, and this design does not set that
value here. Cross-family review stays the rule, a reassignment to the same route
stays refused, and the Codex Developer route stays paused by its dispatch entry.

**One correction to the Task's starting point.** The security review is no
longer tied to one named family on main: `review_dispatch._select_reviewer` 402
picks from `reviewer_setting.reviewers('security')`, or from the standard
security Reviewers when none is set (418-421). What still blocks a single-AI user
is that it must differ from every writer's family.

## 2. How the mode is turned on

- **Two sources:** either can turn the mode on.
  - `"single_ai_mode": true` in `tools/llmtool/policy.json`. Absent or
    `false` means off. This repository's `policy.json` does not have the key.
  - The user-level settings file of the machine that runs llmtool,
    `~/.config/llmtool/single-ai-mode.json`
    (`single_ai_mode.setting_path`), beside the formal review settings file
    (`formal_review_setting.setting_path`). It turns the mode on only when
    it is exactly `{"single_ai_mode": true}`. A file that is absent,
    unreadable, not a regular file owned by this user, too large, not JSON,
    of another shape or with another value leaves the answer to the policy
    value alone and never turns the mode on.
- **Nothing else turns it on.** There is no command option, environment variable,
  Task field, specification field, dispatch entry or label that does. In
  particular, no per-Task option can.
- **Where the policy is checked:** `repair_policy_limits.load_policy`. The key
  joins the allowed set and must be exactly JSON `true` or `false`.
- **Where it is read:** `single_ai_mode.enabled` reads the policy through
  `repair_policy.load_policy()` and the settings file through
  `single_ai_mode.user_setting_enabled()` at each use, and never caches either
  or stores it on a Task. The module also holds the one same-family test
  (section 3.1).

**Malformed value.** `1`, `"true"`, `null`, a list or a misspelt key is refused as
`POLICY_INVALID` by `load_policy` (81).

- It is never treated as on, so a same-family Reviewer is refused as today.
- Everything that already loads the policy refuses, as for any bad policy value
  today. That includes repairs.

**Turned off again later.** A same-family PASS already recorded stops counting
at the merge gate (section 4.4). The way forward is:

- For a formal PASS alone: a cross-family formal review at that head.
- For a security PASS: turning the mode on again, or a new commit reviewed afresh.
  `review_dispatch.dispatch_review` refuses a security review at a head that
  already has a formal one (`SECURITY_REVIEW_AFTER_FORMAL`, 3425), and this
  design keeps that.

**What the mode never changes:**

- The Reviewer runs in a separate session and a separate read-only D6. The checks
  `REVIEWER_D6_SESSION_NOT_INDEPENDENT` and `REVIEWER_NATIVE_SESSION_NOT_INDEPENDENT`
  in `task_completion.collect_github_evidence` (1570-1592) apply in both states.
- An unknown writer family is refused in both states.
- A same-family pair in `formal_reviewer_by_author_route` stays `POLICY_INVALID`
  (`repair_policy.SAME_FAMILY_ROUTE_REVIEWERS` 48,
  `repair_policy_limits._author_route_map_ok` 42).
- Dispatch entries, CI, EC2, quota, and repair and Debug counts.

## 3. Every place that decides or checks

"Same family" means the Reviewer's family is in the set of families that wrote
the head, as `reviewer_families.head_writer_families` 152 returns it: the root
author, every verified handoff successor, and the Developer of every earlier Task
in the same lineage that recorded a result. `None` (not known) refuses in both
states.

### 3.1 Choosing the Reviewer, formal and security

**The one same-family test.** `reviewer_families.reviewer_allowed_for_families` 182
answers "is this Reviewer of another family than every writer" and stays as it is:
it is a fact, not a policy. The new `single_ai_mode.same_family_allowed(families,
key)` is true only when the mode is on, `families` is known and not empty, the
key's family is known (`reviewer_families.REVIEWER_FAMILIES` 6) and it is in
`families`. Every caller below that accepts a same-family Reviewer uses it.

**The rule with the mode on:** a same-family Reviewer is accepted only when no
cross-family Reviewer is ALLOWED by its dispatch entry. The Reviewers looked at are
the user's own setting when there is one, else the standard formal or security
ones. `agy-reviewer` does not count, because it is never chosen by itself. It can
still be named by the caller, and then the named-Reviewer row below applies to it
as to any other key. A dispute of its findings gets no ruling (section 3.3).

The rule is the same whether or not a Reviewer is named. Advance always names the
one it wants, so without the rule it could move to the same family when the other
family's Reviewer is merely busy.

| File and function | Mode off (as on main) | Mode on |
|---|---|---|
| `review_dispatch._select_reviewer` 402, no Reviewer named, no setting | Same-family candidates are dropped (453); none left gives `REVIEWER_NOT_ALLOWED` (467) | Cross-family first; same family by the rule above |
| `_select_reviewer`, user's setting (425) | `_first_usable_reviewer` 382 gives `REVIEWER_SAME_FAMILY` (386-388) | By the rule above |
| `_select_reviewer`, Reviewer named by the caller (472) | `REVIEWER_SAME_FAMILY` (473) | Accepted by the rule above, else refused as with the mode off |
| `_select_reviewer`, security (418-421) | `SECURITY_REVIEWER_SAME_FAMILY` | As for the formal review |
| `_select_reviewer`, writer family unknown (412) | `REVIEWER_FAMILY_UNSUPPORTED` | Unchanged |
| `_mapped_reviewer` 361 | A same-family mapping gives None (375) | Unchanged; the fallback is in `_select_reviewer` |
| `_preflight` 515, `dispatch_review` 3303 (3333, 3342) | Repeat the selection before starting | Inherit; a mode change between the two refuses |
| `dispatch_review` 3452 | `REVIEWER_ACCOUNT_UNCONFIGURED` when the Claude Reviewer has no account of its own | **Unchanged.** Not a family check, but it blocks an install with one account (section 9) |
| `reviewer_families.reviewer_allowed_for_families` 182 | Cross-family test | **Unchanged** |

A cross-family Reviewer that is ALLOWED but out of quota is waited for in both
states (section 9).

### 3.2 Reading and accepting a verdict

| File and function | Mode off (as on main) | Mode on |
|---|---|---|
| `review_dispatch._checked_verdict` 779 | Checks against a made-up author of the other family (825-828), so it never notices same family | Also checks the real writer families; a same-family verdict of any word needs the label, else `REVIEW_NOT_POSTED` with reason `REVIEW_SAME_FAMILY_LABEL_MISSING` |
| `review_dispatch._parse_agy_review` 1777 | Same family gives `REVIEW_CLASSIFIER_REJECTED` (1866) | Accepted with the label, any word; without it the same refusal as `_checked_verdict` |
| `review_result._security_verdict` 91 | Same family gives no verdict (108) | Accepted with the label, any word; without it no verdict |
| `review_result._comment_verdict` 289 | Same family gives no verdict (302, 313) or no PASS (367) | Accepted with the label, any word; without it no verdict |
| `review_result._claude_fail_result` 954 | Same family gives no result (972) | Inherits: a FAIL is held only when `_comment_verdict` (975) accepts it, so only with the label. Not edited |
| `review_result._completed_claim_result` 800 | `REVIEW_RESULT_INVALID` | Accepted with the label, any word; without it `REVIEW_RESULT_INVALID` (844) |
| `review_transcript.select_verdict` 275 | Calls `_comment_verdict` (286); same family gives `REVIEWER_VERDICT_NOT_EXACT` | Inherits: an unlabelled same-family block of any word is still `REVIEWER_VERDICT_NOT_EXACT`. Not edited |
| `task_completion._review_family_compatible` 1195, `_review_task_family_compatible` 1240 | False for same family | True when `same_family_allowed` is |
| `task_completion.collect_github_evidence` 1323 (1498, 1547, 1552) | `REVIEW_DEVELOPER_FAMILY_UNSUPPORTED` | Accepted with the label, any word |

`task_completion._reviewer_author_family` 1175, `_recorded_run_family` 1156 and
`_head_writer_families` 1230 only say which families wrote the head. They do not
change.

`task_store.py` has no family check on a review claim, a Reviewer result or a
ruling, in either state.

### 3.3 The dispute arbiter

| File and function | Mode off (as on main) | Mode on |
|---|---|---|
| `review_repair.choose_arbiter` 270 | Picks a cross-family arbiter (283-292), even one that is not installed. A first Reviewer outside `ARBITER_REVIEWERS` 190 (Claude and Codex only) gives `DISPUTE_ARBITER_UNAVAILABLE` (280-282) | Cross-family first; if none is ALLOWED, the first Reviewer's key in a fresh session. The refusal at 280-282 stays as it is, so an `agy-reviewer` first Reviewer is still refused (below) |
| `task_submission_cli.dispute_open` 4594 | On a refusal from `choose_arbiter` the dispute is recorded `OPEN` with the refusal code instead of an arbiter (4602-4604) | Unchanged. No edit |
| `task_submission_cli._dispute_arbiter` 4560 | Calls `choose_arbiter` | Also passes the mode and which keys are ALLOWED |
| `task_submission_cli.dispute_arbitrate` 5264 (5343) | `_select_reviewer` refuses same family | Inherits 3.1 |
| `review_dispatch.dispatch_arbiter` 3827 | Maps a family refusal to `DISPUTE_ARBITER_UNAVAILABLE` (3850-3852) | Same-family arbiter starts |
| `task_submission_cli._dispute_rule_verified` 4619 | A different second choice gives `DISPUTE_ARBITER_MISMATCH` | Unchanged; a mode change during a dispute refuses here |
| `task_submission_cli._dispute_arbiter_registration` 4326, and the freshness check | `DISPUTE_ARBITER_NOT_INDEPENDENT`, `DISPUTE_ARBITER_NOT_FRESH` | Unchanged |
| `review_classify._RULING_REVIEWERS` 143 | Claude and Codex Reviewer keys | Unchanged; a same-family arbiter is still one of them |

`review_repair.developer_family` 218 reads only the Developer record, not every
writer of the head. That is so today and stays so.

**A dispute of a finding by a same-family `agy-reviewer` gets no ruling.** This
design takes the case that main's code already supports and adds no arbiter for it:

- `claim_reviewer` 251 names the first Reviewer `agy-reviewer` from its verdict
  marker (265-266). `choose_arbiter` refuses it at 280-282 because it is not in
  `ARBITER_REVIEWERS` 190. `dispute_open` records the dispute `OPEN` with
  `DISPUTE_ARBITER_UNAVAILABLE` (4602-4604), and `dispute_arbitrate` 5264 refuses
  at `_dispute_arbiter` (5341).
- So the dispute stays `OPEN` and the finding stays blocking. The way forward is to
  fix the finding in a repair, or to wait. Nothing rules it.
- This is what main already does for every dispute of an `agy-reviewer` finding,
  same family or not, so the mode changes nothing here.
- `agy-reviewer` stays offered in the mode, but only when it is named (section
  3.1). The note keeps it, because main's code already gives this case a definite
  outcome: blocked, not wrongly ruled.
- No file is added for this. T4's edit to `choose_arbiter` keeps the refusal at
  280-282 and tests it with the mode on (section 8).
- Whether a single-AI user should be offered a Reviewer whose findings cannot be
  disputed is a question for the Owner (section 9).

### 3.4 The repair route for a same-family author

| File and function | Mode off and mode on |
|---|---|
| `review_repair.repair_review` 1930 | Sends the repair to the author's own Developer route. It has no Reviewer-family check, so a same-family author is repaired the same way in both modes. No edit |
| `review_repair._delegate_repair` 552, `_record_repair_task` 608 | Start and record the repair on that route. No family check; no edit for single-AI review |
| `review_repair._worker_key` 462 | Maps the route to its dispatch entry; the entry decides, not the mode. No edit |

A Claude author is already repaired by Claude on main, and the formal review of
that repair is chosen again by 3.1. The Codex refusals in these functions belong to
section 6.

### 3.5 Reassignment to the same route

With one direct Developer route left, a stuck Task can only be handed to a fresh
session on that same route. On main a reassignment to the same route is refused in
three places. With the mode on it is allowed only when no other direct route is
ALLOWED by its dispatch entry. "Direct routes" is `direct_reassignment.AGENTS` 13:
OpenCode and AGY. This section adds no route to it.

| File and function | Mode off (as on main) | Mode on |
|---|---|---|
| `task_submission_cli.run_task_delegate` 13615 (13630-13636) | A route not in AGENTS gives `DIRECT_REASSIGN_ROUTE_REFUSED`; the same route is not checked here | Unchanged. No edit |
| `task_submission_cli._auto_direct_replacement` 13414 | Takes "the other" AGENTS route (13438); not ALLOWED gives `DIRECT_REASSIGN_NO_AUTHORIZED_ALTERNATE` (13443-13447); quota-blocked gives `DIRECT_REASSIGN_ALTERNATE_UNAVAILABLE` (13448-13453) | When the other route is not ALLOWED and the same route's entry is ALLOWED, takes the same route. A quota-blocked other route is refused as with the mode off |
| `direct_reassignment.inspect` 161 | **The same route** gives `DIRECT_REASSIGN_ASSIGNMENT_MISMATCH` (196-198) | Accepted only when no other AGENTS route is ALLOWED, checked here again, not taken from the caller |
| `direct_reassignment._install_successor` 240 | Skips when the new D6 record equals the old (243) | No edit; on the same route the successor still differs by its new `handoff-` session ref (226-227) |
| `direct_reassignment.replacement_candidate` 44, `_source_identity_matches` 78, `_replay_old_agent_matches` 94, `verified_repair_result` 337, `authoring_route` 438 | Check routes and agent ids through AGENTS | No edit; the same route is still an AGENTS route |
| `task_store._valid_direct_handoffs` 1320 | **old ≠ new** (1332); else the record is invalid | Old = new is valid at rest **in both modes**, so a record made with the mode on stays readable after it is turned off |
| `TaskStore._update_record` 8018 (8247-8273) | **old ≠ new** (8256) at the write; else `DIRECT_REASSIGN_EVIDENCE_INVALID` | Old = new at the write only while `single_ai_mode` is on; mode off refuses as on main |
| `worker_dispatch.task_store_attempts` 948 (1037) | A new assignment id is a `REASSIGN` on the new route's entry | **No edit.** The same route is also a `REASSIGN`, so the entry still decides |

### 3.6 Advance (`task_advance.py`)

| Function | Mode off | Mode on | Edited? |
|---|---|---|---|
| `_merge_once` 4401 | As on main, plus section 4.4 | Accepts a labelled same-family PASS | **Yes (1)** |
| `_merge_success` 4734 | As on main | Says so in the merge result and its comment | **Yes (2)** |
| `_advance_step` 10303, final result | As on main | Adds `same_family_review` | **Yes (3)** |
| `_advance_step`, Reviewer choice (11069) | Cross-family only | Inherits 3.1 | No |
| `_security_dispatch_needed` 5730 and its dispatch in `_advance_step` | Cross-family only | Inherits 3.1 | No |
| `_legacy_reviewer_default` 7589, `_legacy_reviewer_alternate` 7594 | Name candidates; `_select_reviewer` decides | Inherit 3.1 | No |
| `_reviewer_fallback` 7599 | Cross-family only (7625, 7638) | Inherits 3.1 | No |
| `_blocked_fallback_reviewer` 7645 | Cross-family only (7678) | Inherits 3.1 | No |
| `_review_outcomes` 8755 | A same-family verdict gives no outcome | Inherits 3.2 | No |
| `_advance_step`, unposted verdict stop (11158, 11196-11213, 11516, 11630) | A Claude block the transcript reader refuses is not posted: `REVIEW_NOT_POSTED`, "resume the reviewer to post its verdict" | An unlabelled same-family verdict of any word stops here, as any unposted verdict does on main (section 4.3) | No |

`derive_repair_state` 6656 is not touched by single-AI review; its Codex row is in
section 6.

## 4. The label

### 4.1 What it is and where it stands

One line in the verdict text:

```text
LLMTOOL-SAME-FAMILY-REVIEW v1 author=claude reviewer=claude
```

**In a verdict it is the first line after the whole header:**

| Line | PASS | Other verdict |
|---|---|---|
| 1 | Activity marker | Activity marker |
| 2 | `Verdict:` line | `Verdict:` line |
| 3 | ACCEPT line | Binding line |
| 4 | Binding line | **Label** |
| 5 | **Label** | Findings |
| 6 on | Evidence | |

**The transcript reader on main accepts this place.** `review_transcript._exact_header`
250 wants the binding line and any ACCEPT line together, straight after the
`Verdict:` line (260-264). It leaves the text after them free. A label inside the
header could be refused as `REVIEWER_VERDICT_NOT_EXACT`: between the ACCEPT and
binding lines, or after the binding line with the ACCEPT line still to come.

So the prompt must ask for the label after both lines, and
`review_transcript.py` is not among the files to change.

`review_result._codex_formal_pass` 61 and `_codex_security_pass` 76 look for the
ACCEPT and binding lines anywhere after line 2, so a later label passes them too.

The label must not start with `LLMTOOL-REVIEW-BINDING`, `LLMTOOL-SECURITY-REVIEW-BINDING`
or `Verdict:`, because the readers allow each of those once. It must not start with
`Finding` either (`select_verdict` 295).

**In a ruling it is the fourth non-empty line.** `dispute_arbiter.parse_ruling` 77 and
`task_submission_cli._dispute_ruling_comment` 4448 fix only the first three.

The wording is a question for the Owner (section 9).

### 4.2 Where it is written

- **The Reviewer writes it, because the prompt asks for it.** llmtool cannot add it
  afterwards: the stored text is posted byte for byte, and a Claude comment must
  equal the Reviewer's own transcript (`review_transcript.unposted_verdict` 301).
- `task_submission_cli.run_task_review_prompt` 2980 asks for it in formal and
  security reviews, for PASS and non-PASS. It has two output formats, and both need
  it. `review_dispatch._arbiter_output_contract` 3804 asks for it in rulings.
- It is shown in the PR comment and, where llmtool stores the text, kept in
  `review_result.review_text` on the review claim.
- There is no new claim field: `task_store._validate` 3707 allows a fixed set. The
  event payload and its hashed id do not change.

### 4.3 The rule for every reader

1. Family is always worked out again from the Task. The label is never proof of
   family, and its absence never means cross-family.
2. With the mode on, **every** same-family verdict needs the label: PASS, FAIL and
   any other non-PASS word, formal or security, and every ruling. Without it the
   verdict is refused, whatever its word. From Codex or AGY it is `REVIEW_NOT_POSTED`
   with reason `REVIEW_SAME_FAMILY_LABEL_MISSING` (`_checked_verdict`,
   `_parse_agy_review`), so nothing is stored as a result or posted. From Claude
   `_comment_verdict` gives no verdict, so the transcript reader gives
   `REVIEWER_VERDICT_NOT_EXACT`, nothing is posted and `_claude_fail_result` holds
   nothing on the claim. A comment of that shape already on the PR is no verdict to
   any reader.
3. **A refused non-PASS keeps its FAIL disposition.** The refusal never makes it a
   PASS, never lets the head count as reviewed, and llmtool never adds the label
   itself (section 4.2):
   - The head has no PASS at that version, so `_review_outcomes` gives no PASS and
     the merge gate refuses as for any unreviewed head (`MERGE_REVIEW_NOT_PASS`).
   - Advance stops as it does for any unposted verdict on main (section 3.6). For
     Claude the next step it names is "resume the reviewer to post its verdict"
     (`_advance_step` 11630). The Reviewer re-posts the same verdict with the label,
     and it then drives a repair as any FAIL does.
   - For Codex or AGY the refusal names the Reviewer's word next to the reason, so
     the PM sees it was a FAIL and not a PASS. Nothing else is recorded; a new
     review version is the PM's step, as after any `REVIEW_NOT_POSTED` on main.
   - With the mode off no same-family verdict is accepted at all (section 3.2), so
     this rule changes nothing there.
4. One function reads the label: a new one in `review_classify.py`, as AGENTS.md
   requires for verdict tokens.
5. A report adds `same_family_review` only when it applies, so reports with the mode
   off are the same bytes as today.

### 4.4 The merge gate

Today `_merge_once` has no family check of its own. The formal PASS is covered
indirectly: `_review_outcomes` reads every formal verdict again, so a PASS that no
longer counts gives `MERGE_REVIEW_NOT_PASS`. **The security PASS is not covered:**
`_merge_security_claim` 4036 reads only the stored word, so a same-family security
PASS would still count after the mode was turned off.

One check is added after the formal and security gates. It looks at the claims of
the formal PASS and the security PASS that counted:

| State | Counted PASS | Result |
|---|---|---|
| Off or malformed | Stored text carries the label | Refused, `MERGE_SAME_FAMILY_MODE_OFF` |
| Off or malformed | No label in the stored text | As on main; no new family check runs |
| On | Same family, with label | Accepted; merge result and comment say so |
| On | Same family, stored text has no label | Refused, `MERGE_SAME_FAMILY_LABEL_MISSING` |
| On | Cross family | As on main |

- Keying the "off" row on the label is safe because no same-family PASS can be
  accepted without it, and it keeps this repository's merges as they are.
- **A Claude claim may hold no stored text**, only a PR comment. For that one the
  label check is the one in `_review_outcomes`, which reads the comment.
- `--owner-exception` already skips the formal review check. The new check covers
  only PASSes that counted, so there it covers the security PASS.

### 4.5 Every reader of a verdict

**Must check or show the label (edited, or calls a reader that is):**

| File and function | What it does |
|---|---|
| `task_advance._merge_once` 4401 | The merge gate, section 4.4 |
| `task_advance._merge_success` 4734 | Shows it in the merge result and comment |
| `task_advance._advance_step` 10303 | Shows it in the result |
| `task_advance._review_outcomes` 8755 | Inherits the check |
| `task_completion.collect_github_evidence` 1323 | Checks it; shows it in the evidence |
| `review_result._comment_verdict` 289, `_security_verdict` 91, `_completed_claim_result` 800 | Check it on every same-family verdict, any word |
| `review_result._claude_fail_result` 954, `_hold_claude_fail` 1018 | Inherit the check from `_comment_verdict`, so an unlabelled same-family FAIL is never held on a claim |
| `review_result.record_review_result` 1297 | Shows it in the output |
| `review_transcript.select_verdict` 275 | Inherits the check from `_comment_verdict`, any word |
| `review_dispatch._checked_verdict` 779, `_parse_agy_review` 1777 | Check it on every same-family verdict, any word, before the claim is stored |
| `task_advance._advance_step`, unposted verdict stop (11196-11213, 11630) | Inherits: stops on an unlabelled same-family verdict, section 4.3 |
| `review_dispatch._head_has_security_pass` 3263 | Inherits the check, so a formal review cannot start on an unlabelled one |
| `dispute_arbiter.parse_codex_ruling` 124, `collect_claude_ruling` 349 | Check it in a ruling |
| `task_submission_cli._arbitrate_step_12` 4961, `_recorded_ruled_result` 4850 | Check it before `RULED`; show it |
| `task_submission_cli`, task view | Shows it |

**The transcript reader** (`review_transcript.py`, no edit). It accepts or refuses a
verdict block by its form, and the label's place passes every one of these:

| Function | Why the label passes |
|---|---|
| `verdict_blocks` 186, `_verdict_lines` 213 | Keep the whole text |
| `_exact_header` 250 | The label is after the header |
| `_status_line_verdict` 267 | Reads the second line only |
| `unposted_verdict` 301 | Returns the block unedited, so it is posted with its label |
| `_legacy_header` 342, `truncated_fail_repost` 353 | FAIL only; the header they compare ends before the label. The block reposted comes from `select_verdict` (387), so it is always a labelled one |

**The store** (`task_store.py`, no edit for verdicts). It checks form and digest,
never family:

| Function | Why the label passes |
|---|---|
| `_claude_reviewer_result_outcome` 394, `_claude_reviewer_completion_transition` 485 | Marker on line 1, status on line 2, exactly one binding line, digest of the exact text |
| `_valid_review_comment_result` 2500, `_review_comment_result_transition` 2525 | Exact digest of a FAIL comment |
| `_valid_review_dispute_ruling` 2843, `_valid_arbitrate_ruling_binding` 2937 | Digest of the ruling text |
| `_check_review_disputes_transition` 3072 | State and digests of a dispute; no text |
| `_validate` 3707, review claims | Fixed keys; the label is inside the text |
| `_validate`, completion evidence | Tests named keys only, so `same_family_review` is accepted |

A record made with the mode on stays readable after it is turned off.

**Other readers that need no edit**, because they take a word already checked
above, act on a FAIL only, check only which Task a verdict belongs to, or pass the
whole text on with the label inside:

- `task_advance`: `_completed_codex_claim` 3401, `_completed_codex_pass_claim` 3417,
  `_verdict_text_version` 3442, `_claim_version_comments` 3459,
  `_verified_posted_verdict_id` 3495, `_post_completed_codex` 3530,
  `_record_completed_codex_result` 3738, `_merge_pass_claim` 3764,
  `_is_ruling_comment` 3873, `_verdict_marker_status` 3934,
  `_security_comment_code` 3950 (can only refuse, never grant),
  `_merge_security_claim` 4036 (followed by the new check),
  `_security_pass_at_head` 5669, `_unrecorded_security_fix_claim` 5692,
  `_completed_result_unrecordable` 5862, `_may_be_review_verdict` 5946,
  `_review_verdict_absent` 5955, `decide` 7358, `_review_event_claim` 8003,
  `_review_pass_bound` 8055, `_merged_review_target` 8947.
- `review_repair`: `claim_reviewer` 251, `_has_later_security_pass` 814,
  `_review_gate` 1569.
- `review_result`: `is_lost_security_attempt` 173, `_comment_result_text` 465,
  `diagnosis_review_body` 503, `_diagnosis_choice` 531,
  `_every_blocking_finding_withdrawn` 596, `diagnosis_findings` 619,
  `_settle_candidate` 703, `_settle_unknown_claim` 782,
  `_claude_transcript_block` 1105 (calls `select_verdict`, 1134),
  `_complete_claude_claim` 1143.
- `review_repair._failed_event` 726 and `_failed_security_event` 843 build a repair
  only from a recorded FAIL event or a COMPLETED security claim, which exist only
  after a reader above accepted the verdict, so only a labelled one.
- `review_dispatch`: `_reviewer_key_from_text` 326, `_reply_diagnostic` 955,
  `_review_return` 1304, `_verdict_binding_line` 2620, `_comment_verdict_version` 2644,
  `_find_posted_verdict` 2685, `_find_posted_ruling` 2740, `_match_posted` 2796,
  `_ensure_verdict_posted` 2857, `_replays_bound_verdict` 3102.
- `dispute_arbiter`: `parse_ruling` 77, `select_ruling` 302.
- `task_submission_cli`: `_post_caller_verdict` 3365, `run_task_review_result` 4039,
  `_repost_truncated_fail` 4054, `_is_ruling_claim` 4366, `_dispute_ruling_claim` 4378,
  `_dispute_ruling_comment` 4448, `_dispute_fail_verdict` 4524,
  `_check_newer_formal_outcome` 4736, `_ruling_check` 4867,
  `_claude_review_claim_matches` 6416,
  `_formal_pass_at_repair_head` 12955 (decides only whether a Debug is needed).
- `review_classify.classify_stored_verdict` 438, which gives the stored word only.

**Code outside this Task's read list.** Its own lines were not read. What it does with
a verdict follows from its callers:

| Code | Part it plays |
|---|---|
| `task_completion_part1.is_formal_claude_pass`, re-exported by `task_completion` (1661-1665) and called from `task_completion` 1498, `task_store` 475 and `review_result` 369, 741 | Tests a Claude PASS body. The prompt on main already puts evidence after the header, so a label there is text of a kind it accepts now. T2 proves this with a test |
| `merge_train_store.find_by_pr`, called from `task_advance` 8958, 9083 | Returns train records; its callers take heads and members, no verdict |
| `arbiter_recovery.recover`, called from `task_submission_cli` 5317 | Recovers an arbiter that never started. `task_store._check_review_disputes_transition` 3105 leaves the dispute OPEN, so it can record no ruling |
| `reviewer_setting.py` | Not a verdict reader: the user's choice of Reviewer |
| `scripts/llmtool_monitor.py` | No code read imports it. It can grant nothing |

None of these can turn an unlabelled verdict, or one left from when the mode was
on, into a merge. Every PASS that counts passes the edited readers in
`review_result.py`, `review_dispatch.py` or `task_completion.py`, and the merge gate
checks again. **No reader of a verdict is left unknown.**

## 5. Order of release

Selection changes last (Task T6). Until then no same-family review can start, so
no merged step leaves a verdict that the merge gate does not yet understand. The
same-route reassignment (T5) reads the mode from T1, and lands with it off.

## 6. The Codex Developer route (not designed here)

The Codex Developer route is designed in a note of its own. This note proposes
nothing for it, and the Task split (section 8) and the stop-loss count (section 1)
leave it out. In this repository its dispatch entry `codex-developer` in
`worker-dispatch.json` stays PAUSED.

Checks found so far. **This list is open and does not claim to be complete:**

- `review_repair.repair_review` (2012) and `_record_repair_task` (620):
  `REPAIR_CODEX_DEVELOPER_RETIRED`.
- `review_repair._worker_key` 462 and the route allow-list in `_record_repair_task`
  (621): no Codex key. `_record_repair_task` (687) writes PM runtime `claude-code`.
- `review_repair._delegate_repair` 552 (588): starts Codex in direct mode.
- `direct_reassignment.AGENTS` 13: no Codex entry, so `inspect` 161 (166, 196, 230)
  refuses a Codex target or source.
- `task_submission_cli.run_task_delegate` 13615: `DIRECT_REASSIGN_ROUTE_REFUSED`
  (13630-13636) and `TIMEOUT_ROUTE_UNSUPPORTED` (13639-13643).
- `task_submission_cli._auto_direct_replacement` 13414 (13417, 13421).
- `task_submission_cli.run_task_codex_delegate` 11812: takes no reassignment plan
  and records no dispatch boundary.
- `task_store._DIRECT_DISPATCH_PROFILES` and `_DIRECT_DISPATCH_SOURCE_PROFILES`
  (1129-1130), read by `_valid_direct_handoffs` 1320, `TaskStore._update_record`
  8018 (8247-8283) and `_validate` (4430-4431).
- `task_advance.derive_repair_state` 6656 (6706).
- `worker_dispatch.evaluate` 311 and `task_store_attempts` 948: `OWNER_PAUSED` from
  the entry.
- `codex_direct_developer.run` (370, 412): authorizes `codex-developer` at launch.
- `worker_availability.NO_WRITE_WORKERS` 57 and
  `worker_availability_quota.fresh_quota_fail` 295: Codex quota is not recorded.

The Codex note's own Tasks write some of the files T5 writes here
(`task_submission_cli.py`, `direct_reassignment.py`, `task_store.py`) and
`review_repair.py` from T4. They must not run together with T4 or T5.

## 7. Every module of the read list

Each module that decides by AI family or by the Codex Developer route:

| Module | Covered in | Change |
|---|---|---|
| `review_dispatch.py` | 3.1, 3.2, 3.3, 4.5 | T6 |
| `review_result.py` | 3.2, 4.5 | T2 |
| `task_completion.py` | 3.2, 4.5 | T2 |
| `review_transcript.py` | 4.1, 4.5 | None |
| `task_store.py` | 3.5, 4.5 | T5 (same-route reassignment only) |
| `task_advance.py` | 3.6, 4.4, 4.5 | T3 |
| `task_submission_cli.py` | 3.3, 3.5, 4.2, 4.5 | T5 |
| `review_repair.py` | 3.3, 3.4 | T4 (arbiter choice only) |
| `dispute_arbiter.py` | 4.1, 4.5 | T4 |
| `direct_reassignment.py` | 3.5 | T5 |
| `review_classify.py` | 3.3, 4.3 | T1 (label reader) |
| `repair_policy_limits.py` | 2 | T1 |
| `reviewer_families.py` | 3, 3.1 | None: it states the writer families and the cross-family fact; the mode is applied by its callers |
| `repair_policy.py` | 2 | None: `SAME_FAMILY_ROUTE_REVIEWERS` 48 stays, and `load_policy` already serves the new key |
| `worker_dispatch.py` | 3.5 | None for single-AI review: `task_store_attempts` 948 already treats a same-route reassignment as a `REASSIGN` on the entry. Its Codex checks are in section 6 |
| `codex_direct_developer.py` | 6 | Codex Developer route only: in the open list of section 6 |
| `worker_availability.py`, `worker_availability_quota.py` | 6 | Codex Developer route only: in the open list of section 6 |
| `developer_routes/__init__.py` | — | None: `model_family` 85 and the role checks (202-211) only say a model's family; they never pair a Reviewer with an author |
| `owner_override.py` | — | None: it only refuses an override model that fails its route's family check (60-64) |
| `role_config.py` | — | None: it maps roles to providers and accounts (34-40, 132-164), never which family may review |
| `high_debug.py` | — | None: AI Debug moves from Codex to Claude by the `codex-debug` entry or a quota or login stop (`run_high_debug_with_fallback` 2545, 1220); it has no author-family check |
| `review_repair_recovery.py` | — | None: its "family" is a repair-claim family (22, 86-109), not an AI family; 354 only reads a process start time |

`policy.json`, `worker-dispatch.json` and `AGENTS.md` are not written (section 8).

## 8. Code Tasks (single-AI review only)

The Codex Developer route is not in this split (section 6).

| Task | Code files written | Test files written (new) | Content | After |
|---|---|---|---|---|
| T1 | `repair_policy_limits.py`, `single_ai_mode.py` (new), `review_classify.py` | `test_single_ai_mode_t1_setting.py` | The value, its check and reader; `same_family_allowed`; the label reader | none |
| T2 | `review_result.py`, `task_completion.py` | `test_single_ai_mode_t2_verdicts.py` | Accept a labelled verdict; evidence shows it | T1 |
| T3 | `task_advance.py` | `test_single_ai_mode_t3_merge.py` | Merge gate; merge and advance results | T1 |
| T4 | `review_repair.py`, `dispute_arbiter.py` | `test_single_ai_mode_t4_arbiter.py` | Arbiter choice and ruling label | T1 |
| T5 | `task_submission_cli.py`, `direct_reassignment.py`, `task_store.py` | `test_single_ai_mode_t5_cli_reassign.py` | Prompt, dispute commands, reports; same-route reassignment | T1, T4 |
| T6 | `review_dispatch.py` | `test_single_ai_mode_t6_dispatch.py` | Selection, parsing, the label check on every same-family verdict and its failure reason, arbiter prompt | T2, T3, T4, T5 |

- **No file is in two Tasks**, code or test. T2, T3 and T4 can run together. T5 can
  run beside T2 and T3.
- **Count:** 12 code files (set against the stop-loss, section 1) and 6 new test
  files, one per Task, in llmtool's existing tests folder. The test file names are
  proposals; the Task may rename its own file but not share it.
- If a Task must also edit an existing test that pins a refusal it changes, it
  names that file before coding, the file belongs to that Task only, and the test
  count in section 1 rises. Which existing tests do so is UNKNOWN (not read).
- Every Task tests that mode-off output is unchanged. Tests set the mode by
  replacing the reader, never by editing `policy.json`. Tests follow the test data
  rule (Owner #763 A): no credential-shaped strings.
- T4 tests that, with the mode on, `choose_arbiter` still refuses an
  `agy-reviewer` first Reviewer with `DISPUTE_ARBITER_UNAVAILABLE` (section 3.3).
- T2 tests a labelled PASS and a labelled FAIL through `review_transcript.select_verdict`
  and the store, so both are proved to accept the label's place. It also tests that,
  with the mode on, an unlabelled same-family FAIL is no verdict to
  `_comment_verdict`, `_security_verdict` and `select_verdict`, and is not held by
  `_claude_fail_result`.
- T6 tests that `_checked_verdict` and `_parse_agy_review` refuse an unlabelled
  same-family FAIL with `REVIEW_SAME_FAMILY_LABEL_MISSING` and the word FAIL, and
  store nothing.
- T5 tests a same-route reassignment refused with the mode off at
  `direct_reassignment.inspect` and at the store write, and a stored same-route
  history read back with the mode off.
- Not written here: `policy.json`, `worker-dispatch.json`, `AGENTS.md`,
  `worker_dispatch.py`, `repair_policy.py`, `review_transcript.py`,
  `reviewer_families.py`, `codex_direct_developer.py`, `worker_availability.py`,
  `worker_availability_quota.py`.

**To read before coding.** These were outside this Task's read list and were not
read. A needed change there would raise the file count.

- T2: `task_completion_part1.py`.
- T6: `reviewer_setting.py`, which may itself refuse a same-family choice.
- All: the tests that pin the refusals that change, and `sensitive-paths.json` for
  which files need a security review.

## 9. Questions for the Owner

Not answered here.

1. May the work exceed the stop-loss (12 files against 6, and 3 places against 2), or
   what should be cut? Does the limit on places count only edited ones, or also the
   seven that inherit?
2. Is a same-family **security** review enough for changes to rule and credential files?
3. When a second AI is installed but out of quota, should the Task wait for it or
   use the same-family Reviewer?
4. Must a same-family Reviewer use a separate account? Today the Claude Reviewer
   must, so a user with one account would still be blocked.
5. What should the label say to the people who read it?
6. Which rules text ships to release users, given that AGENTS.md requires
   cross-family review?
7. With one route left, should a stuck Task be handed to a fresh session of that
   same route, or should the user be told to wait?
8. Should a single-AI user be offered a named same-family `agy-reviewer`, whose
   disputed findings get no ruling and can only be fixed or waited out?
