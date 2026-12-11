# #3830: single-AI mode (design)

Status: design only, no code. Source: main at `2424b3ba`. Line numbers are from
that commit. File names without a folder are in `tools/llmtool/llmtool/`.

## 1. Result and stop-loss

**Both limits of the stop-loss are exceeded: 12 code files against 6, and 3
places in the advance review flow against 2.**

| Measure | Limit | This design | Result |
|---|---|---|---|
| Code files written | 6 | 12 | **Exceeded** |
| Places edited in the advance review flow | 2 | 3 | **Exceeded** |

- The 12 files are 11 existing files and 1 new one (section 7). Tests are not counted.
- A place is one function edited in `task_advance.py`. The three are the merge gate
  (`_merge_once`), the merge result and its comment (`_merge_success`), and
  advance's final result (`_advance_step`).
- Six more places in that flow change behaviour without being edited, because
  they call code that changes (section 3.5). If the Owner counts those too, it is
  9 against 2.

**What would be asked of the Owner:** allow 12 files and 3 places, over six code
Tasks of at most three files each, or cut the scope. The possible cuts are:

| Cut | Files left | What a single-AI user loses |
|---|---|---|
| None | 12 | Nothing |
| Dispute arbiter | 11 | A disputed finding cannot get a ruling |
| Codex reassignment | 10 | A Codex-only install cannot reassign a Developer |
| Both, and Codex repair | 8 | All of the above, and Codex-only repair |

**No cut reaches six files.** With every cut made, the eight files left are the ones
that select, accept, label and merge a same-family verdict. The places can be cut
to two by leaving out the edit to advance's final result: the recorded review
result inside it already shows the label.

**This repository's behaviour is unchanged with the mode off.** The mode is off
unless a configuration value turns it on, and this design does not set that
value here. Cross-family review stays the rule, and the Codex Developer route
stays paused by its dispatch entry.

**One correction to the Task's starting point.** The security review is no
longer tied to one named family on main: `review_dispatch._select_reviewer` picks
from `reviewer_setting.reviewers('security')`, or from Codex and Claude when none
is set. What still blocks a single-AI user is that it must differ from the
author's family.

## 2. How the mode is turned on

- **One value:** `"single_ai_mode": true` in `tools/llmtool/policy.json`. Absent or
  `false` means off.
- **Nothing else turns it on.** There is no command option, environment variable,
  Task field, specification field, dispatch entry or label that does. In
  particular, no per-Task option can.
- **Where it is checked:** `repair_policy_limits.load_policy` (51) accepts the new key
  and requires exactly JSON `true` or `false`.
- **Where it is read:** a new module `single_ai_mode.py` reads it through
  `repair_policy.load_policy()` at each use. It is never cached or stored on a Task.

**Malformed value.** `1`, `"true"`, `null`, a list or a misspelt key is refused as
`POLICY_INVALID`.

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
  in `task_completion.collect_github_evidence` (1567-1592) apply in both states.
- An unknown author family is refused in both states.
- A same-family pair in `formal_reviewer_by_author_route` stays `POLICY_INVALID`
  (`repair_policy.SAME_FAMILY_ROUTE_REVIEWERS` 48,
  `repair_policy_limits._author_route_map_ok` 42).
- CI, EC2, quota, dispatch entries, and repair and Debug counts.

## 3. Every place that decides or checks

"Same family" means the Reviewer's family is in the set of families that wrote
the head: the root author plus verified handoff successors.

### 3.1 Choosing the Reviewer (`review_dispatch.py`)

**The rule with the mode on:** a same-family Reviewer is accepted only when no
cross-family Reviewer is ALLOWED by its dispatch entry. The Reviewers looked at are
the user's own setting when there is one, else the standard formal or security
ones. `agy-reviewer` does not count, because it is never chosen by itself.

The rule is the same whether or not a Reviewer is named. Advance always names the
one it wants, so without the rule it could move to the same family when the other
family's Reviewer is merely busy.

| Function | Mode off (as on main) | Mode on |
|---|---|---|
| `_select_reviewer` 402, no Reviewer named | Same-family candidates are dropped; none left gives `REVIEWER_NOT_ALLOWED` | Cross-family first; same family by the rule above |
| `_select_reviewer`, Reviewer named by the caller or the user's setting | `REVIEWER_SAME_FAMILY` | Accepted by the rule above, else refused as with the mode off |
| `_select_reviewer`, security | `SECURITY_REVIEWER_SAME_FAMILY` | As for the formal review |
| `_select_reviewer`, author family unknown | `REVIEWER_FAMILY_UNSUPPORTED` | Unchanged |
| `_mapped_reviewer` 361, `_first_usable_reviewer` 382 | A same-family result is skipped | Unchanged; the fallback is in `_select_reviewer` |
| `_preflight` 515, `dispatch_review` 3303 | Repeat the selection before starting | Inherit; a mode change between the two refuses |
| `dispatch_review` 3450 | `REVIEWER_ACCOUNT_UNCONFIGURED` when the Claude Reviewer has no account of its own | **Unchanged.** Not a family check, but it blocks an install with one account (section 8) |

A cross-family Reviewer that is ALLOWED but out of quota is waited for in both
states (section 8).

### 3.2 Reading and accepting a verdict

| File and function | Mode off (as on main) | Mode on |
|---|---|---|
| `review_dispatch._checked_verdict` 779 | Checks against a made-up author of the other family, so it never notices same family | Also needs the label on a same-family PASS |
| `review_dispatch._parse_agy_review` 1777 | Same family gives `REVIEW_CLASSIFIER_REJECTED` | Accepted; a PASS needs the label |
| `review_result._security_verdict` 91 | Same family gives no verdict (108) | Accepted; a PASS needs the label |
| `review_result._comment_verdict` 289 | Same family gives no verdict (302, 313) or no PASS (367) | Accepted; a PASS needs the label |
| `review_result._claude_fail_result` 954 | Same family gives no result | Accepted |
| `review_result._completed_claim_result` 800 | `REVIEW_RESULT_INVALID` | Accepted; a PASS needs the label |
| `review_transcript.select_verdict` 275 | Calls `_comment_verdict`; same family gives `REVIEWER_VERDICT_NOT_EXACT` | Inherits; not edited |
| `task_completion._review_family_compatible` 1195, `_review_task_family_compatible` 1240 | False for same family | True for a known same family |
| `task_completion.collect_github_evidence` 1323 (1423, 1484, 1504, 1551) | `REVIEW_DEVELOPER_FAMILY_UNSUPPORTED` | Accepted with the label |

`task_completion._reviewer_author_family` 1175, `_recorded_run_family` 1156 and
`_head_writer_families` 1230 only say which families wrote the head. They do not
change.

`task_store.py` has no family check on a review claim, a Reviewer result or a
ruling, in either state.

### 3.3 The dispute arbiter

| File and function | Mode off (as on main) | Mode on |
|---|---|---|
| `review_repair.choose_arbiter` 270 | Picks a cross-family arbiter, even one that is not installed | Cross-family first; if not ALLOWED, the first Reviewer's key in a fresh session |
| `task_submission_cli._dispute_arbiter` 4560 | Calls `choose_arbiter` | Also passes the mode and which keys are ALLOWED |
| `task_submission_cli.dispute_arbitrate` 5264 (5343) | `_select_reviewer` refuses same family | Inherits 3.1 |
| `review_dispatch.dispatch_arbiter` 3827 | Maps a refusal to `DISPUTE_ARBITER_UNAVAILABLE` | Same-family arbiter starts |
| `task_submission_cli._dispute_rule_verified` 4619 | A different second choice gives `DISPUTE_ARBITER_MISMATCH` | Unchanged; a mode change during a dispute refuses here |
| `task_submission_cli._dispute_arbiter_registration` 4326, and the freshness check | `DISPUTE_ARBITER_NOT_INDEPENDENT`, `DISPUTE_ARBITER_NOT_FRESH` | Unchanged |

`review_repair.developer_family` 218 reads only the Developer record, not every
writer of the head. That is so today and stays so.

### 3.4 The repair route

| File and function | Mode off and mode on |
|---|---|
| `review_repair.repair_review` (2011), `_record_repair_task` (619) | Refuse a Codex author with `REPAIR_CODEX_DEVELOPER_RETIRED`. This becomes a reading of the dispatch entry (section 6) |
| `review_repair._worker_key` 462 | Has no Codex key; gains one |

The repair route follows the dispatch entry, **not the mode**. A Claude author is
already repaired by Claude on main.

### 3.5 Advance (`task_advance.py`)

| Function | Mode off | Mode on | Edited? |
|---|---|---|---|
| `_merge_once` 4401 | As on main, plus section 4.4 | Accepts a labelled same-family PASS | **Yes (1)** |
| `_merge_success` 4734 | As on main | Says so in the merge result and its comment | **Yes (2)** |
| `_advance_step` 10303, final result at 11647 | As on main | Adds `same_family_review` | **Yes (3)** |
| `_advance_step`, Reviewer choice near 11069 | Cross-family only | Inherits 3.1 | No |
| `_security_dispatch_needed` 5730 and its dispatch near 11003 | Cross-family only | Inherits 3.1 | No |
| `_legacy_reviewer_default` 7589, `_legacy_reviewer_alternate` 7594 | Cross-family only | Inherit 3.1 | No |
| `_reviewer_fallback` 7599 | Cross-family only | Inherits 3.1 | No |
| `_blocked_fallback_reviewer` 7645 | Cross-family only | Inherits 3.1 | No |
| `_review_outcomes` 8755 | A same-family verdict gives no outcome | Inherits 3.2 | No |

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
`Verdict:` line. It leaves the text after them free. A label inside the header
could be refused as `REVIEWER_VERDICT_NOT_EXACT`: between the ACCEPT and binding
lines, or after the binding line with the ACCEPT line still to come.

So the prompt must ask for the label after both lines, and
`review_transcript.py` is not among the files to change.

The label must not start with `LLMTOOL-REVIEW-BINDING` or `Verdict:`, because the
readers allow each of those once. It must not look like a finding either.

**In a ruling it is the fourth non-empty line.** `dispute_arbiter.parse_ruling` 77 and
`task_submission_cli._dispute_ruling_comment` 4448 fix only the first three.

The wording is a question for the Owner (section 8).

### 4.2 Where it is written

- **The Reviewer writes it, because the prompt asks for it.** llmtool cannot add it
  afterwards: the stored text is posted byte for byte, and a Claude comment must
  equal the Reviewer's own transcript.
- `task_submission_cli.run_task_review_prompt` 2980 asks for it in formal and
  security reviews, for PASS and non-PASS. It has two output formats, and both need
  it. `review_dispatch._arbiter_output_contract` 3804 asks for it in rulings.
- It is shown in the PR comment and, where llmtool stores the text, kept in
  `review_result.review_text` on the review claim.
- There is no new claim field: `task_store._validate` allows a fixed set. The event
  payload and its hashed id do not change.

### 4.3 The rule for every reader

1. Family is always worked out again from the Task. The label is never proof of
   family, and its absence never means cross-family.
2. With the mode on, a same-family PASS or ruling without the label is refused. From
   Codex or AGY it is `REVIEW_NOT_POSTED` with reason
   `REVIEW_SAME_FAMILY_LABEL_MISSING`. From Claude it is no verdict, so the
   transcript reader gives `REVIEWER_VERDICT_NOT_EXACT` and nothing is posted.
3. A same-family FAIL without the label stays a FAIL.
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
| `task_advance._advance_step` (11647) | Shows it in the result |
| `task_advance._review_outcomes` 8755 | Inherits the check |
| `task_completion.collect_github_evidence` 1323 | Checks it; shows it in the evidence |
| `review_result._comment_verdict`, `_security_verdict`, `_completed_claim_result` | Check it |
| `review_result.record_review_result` 1297 | Shows it in the output |
| `review_transcript.select_verdict` 275 | Inherits the check from `_comment_verdict` |
| `review_dispatch._checked_verdict`, `_parse_agy_review` | Check it before the claim is stored |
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
| `_legacy_header` 342, `truncated_fail_repost` 353 | FAIL only; the header they compare ends before the label |

**The store** (`task_store.py`, no edit for verdicts). It checks form and digest,
never family:

| Function | Why the label passes |
|---|---|
| `_claude_reviewer_result_outcome` 394, `_claude_reviewer_completion_transition` 485 | Marker on line 1, status on line 2, exactly one binding line, digest of the exact text |
| `_valid_review_comment_result` 2500, `_review_comment_result_transition` 2525 | Exact digest of a FAIL comment |
| `_valid_review_dispute_ruling` 2843, `_valid_arbitrate_ruling_binding` 2937 | Digest of the ruling text |
| `_check_review_disputes_transition` 3072 | State and digests of a dispute; no text |
| `_validate`, review claims (3902-4091) | Fixed keys; the label is inside the text |
| `_validate`, completion evidence (5327-5346) | Tests named keys only, so `same_family_review` is accepted |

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
- `review_repair`: `claim_reviewer` 251, `_failed_event` 726,
  `_has_later_security_pass` 814, `_failed_security_event` 843, `_review_gate` 1569.
- `review_result`: `is_lost_security_attempt` 173, `_comment_result_text` 465,
  `diagnosis_review_body` 503, `_diagnosis_choice` 531,
  `_every_blocking_finding_withdrawn` 596, `diagnosis_findings` 619,
  `_settle_candidate` 703, `_settle_unknown_claim` 782, `_hold_claude_fail` 1018,
  `_claude_transcript_block` 1105, `_complete_claude_claim` 1143.
- `review_dispatch`: `_reviewer_key_from_text` 326, `_reply_diagnostic` 955,
  `_review_return` 1304, `_verdict_binding_line` 2620, `_comment_verdict_version` 2644,
  `_find_posted_verdict` 2685, `_find_posted_ruling` 2740, `_match_posted` 2796,
  `_ensure_verdict_posted` 2857, `_replays_bound_verdict` 3102.
- `dispute_arbiter`: `parse_ruling` 77, `select_ruling` 302.
- `task_submission_cli`: `_post_caller_verdict` 3365, `run_task_review_result` 4039,
  `_repost_truncated_fail` 4054, `_is_ruling_claim` 4366, `_dispute_ruling_claim` 4378,
  `_dispute_ruling_comment` 4448, `_dispute_fail_verdict` 4524,
  `_check_newer_formal_outcome` 4736, `_ruling_check` 4867,
  `_replay_arbiter_claim` near 5215, `_claude_review_claim_matches` 6416,
  `_formal_pass_at_repair_head` 12955 (decides only whether a Debug is needed).
- `review_classify.classify_stored_verdict` 438, which gives the stored word only.

**Code outside this Task's read list.** Its own lines were not read. What it does with
a verdict follows from its callers:

| Code | Part it plays |
|---|---|
| `task_completion_part1.is_formal_claude_pass`, called from `task_store` 475 and `review_result` 369, 741 | Tests a Claude PASS body. The prompt on main already puts evidence after the header, so a label there is text of a kind it accepts now. T2 proves this with a test |
| `merge_train_store.find_by_pr`, called from `task_advance` 8958, 9083 | Returns train records; its callers take heads and members, no verdict |
| `arbiter_recovery.recover`, called from `task_submission_cli` 5317 | Recovers an arbiter that never started. `task_store._check_review_disputes_transition` 3105 leaves the dispute OPEN, so it can record no ruling |
| `reviewer_families.py`, `reviewer_setting.py` | Not verdict readers: the writer families and the user's choice of Reviewer |
| `scripts/llmtool_monitor.py` | No code read imports it. It can grant nothing |

None of these can turn an unlabelled verdict, or one left from when the mode was
on, into a merge. Every PASS that counts passes the edited readers in
`review_result.py`, `review_dispatch.py` or `task_completion.py`, and the merge gate
checks again.

## 5. Order of release

Selection changes last (Task T6). Until then no same-family review can start, so
no merged step leaves a verdict that the merge gate does not yet understand.

## 6. A Codex Developer route

This depends on the dispatch entry `codex-developer` in `worker-dispatch.json`, not
on the mode. A Codex-only install needs **both** the entry ALLOWED and the mode on.

| Step | On main | Needed |
|---|---|---|
| Develop | Works; `worker_dispatch.evaluate` 311 already reads the entry and refuses `OWNER_PAUSED` here | Nothing |
| Repair: refusal | Two fixed `REPAIR_CODEX_DEVELOPER_RETIRED` refusals (`review_repair` 2011, 619) | Read the entry instead: not ALLOWED gives the same code; ALLOWED goes on |
| Repair: route | `_worker_key` 462 and the allow-list at 621 lack Codex | Add it |
| Repair: record | `_record_repair_task` (687) always writes PM runtime `claude-code` | Take it from the Task being repaired |
| Repair: start | `_delegate_repair` 552 (588) already starts Codex in direct mode | Nothing |
| Reassign: refusal | `task_submission_cli.run_task_delegate` (13630) gives `DIRECT_REASSIGN_ROUTE_REFUSED` | Accept Codex when the entry is ALLOWED |
| Reassign: choice | `task_submission_cli._auto_direct_replacement` 13414 takes "the other" of two routes | Choose by dispatch entry |
| Reassign: run | `task_submission_cli.run_task_codex_delegate` 11812 ignores a reassignment plan | Handle it as OpenCode and AGY do |
| Reassign: store | `task_store._DIRECT_DISPATCH_PROFILES` 1129 and `_DIRECT_DISPATCH_SOURCE_PROFILES` 1130 lack Codex, so the record is refused (1320, 4430, 8247-8283) | Add it to both |
| Reassign: same route | The store wants a different route from the old one (1320, 8256) | With one route left, a reassignment becomes a new assignment on it; the store must allow that for Codex |

**In this repository the entry is PAUSED, so a Codex dispatch, repair or
reassignment is still refused, as today.** Codex also keeps
`TIMEOUT_ROUTE_UNSUPPORTED` for `--timeout`, as on main.

## 7. Code Tasks

| Task | Files written | Content | After |
|---|---|---|---|
| T1 | `repair_policy_limits.py`, `single_ai_mode.py` (new), `review_classify.py` | The value, its check and reader; the label reader | none |
| T2 | `review_result.py`, `task_completion.py` | Accept a labelled verdict; evidence shows it | T1 |
| T3 | `task_advance.py` | Merge gate; merge and advance results | T1 |
| T4 | `review_repair.py`, `dispute_arbiter.py` | Arbiter choice and ruling label; Codex repair | T1 |
| T5 | `task_submission_cli.py`, `direct_reassignment.py`, `task_store.py` | Prompt, dispute commands, reports; Codex reassignment | T1, T4 |
| T6 | `review_dispatch.py` | Selection, parsing, the new failure reason, arbiter prompt | T2, T3, T4, T5 |

- **No file is in two Tasks.** T2, T3 and T4 can run together. T5 can run beside T2
  and T3.
- Each Task also writes its own tests. Every Task tests that mode-off output is
  unchanged. Tests set the mode by replacing the reader, never by editing
  `policy.json`.
- T2 tests a labelled PASS and a labelled FAIL through `review_transcript.select_verdict`
  and the store, so both are proved to accept the label's place.
- Not written here: `policy.json`, `worker-dispatch.json`, `AGENTS.md`,
  `worker_dispatch.py`, `repair_policy.py`, `review_transcript.py`.

**To read before coding.** These were outside this Task's read list and were not
read. A needed change there would raise the file count.

- T2: `task_completion_part1.py`, `reviewer_families.py`.
- T5: `direct_reassignment.py`, `role_config.py`.
- T6: `reviewer_setting.py`, which may itself refuse a same-family choice.
- All: the tests that pin the refusals that change, and `sensitive-paths.json` for
  which files need a security review.

## 8. Questions for the Owner

Not answered here.

1. May the work exceed the stop-loss (12 files against 6, and 3 places against 2), or
   what should be cut? Does the limit on places count only edited ones, or also the
   six that inherit?
2. Is a same-family **security** review enough for changes to rule and credential files?
3. When a second AI is installed but out of quota, should the Task wait for it or
   use the same-family Reviewer?
4. Must a same-family Reviewer use a separate account? Today the Claude Reviewer
   must, so a user with one account would still be blocked.
5. What should the label say to the people who read it?
6. Does the release ship with the Codex Developer entry open or closed?
7. Which rules text ships to release users, given that AGENTS.md requires
   cross-family review and says Codex writes no code?
