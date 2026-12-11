# #3830: single-AI mode (design)

Status: design only, no code. Source: main at `2424b3ba`. Line numbers are from
that commit. File names without a folder are in `tools/llmtool/llmtool/`.

## 1. Result and stop-loss

**The stop-loss is exceeded on files: 11 code files against a limit of 6.**

| Measure | Limit | This design | Result |
|---|---|---|---|
| Code files written | 6 | 11 | **Exceeded** |
| Sites edited in the advance review flow | 2 | 2 | At the limit |

- The 11 files are 10 existing files and 1 new one (section 7). Tests are not counted.
- The two edited sites are the merge gate (`task_advance._merge_once`) and
  advance's final result (`task_advance.advance`).
- Six more places in that flow change behaviour without being edited, because
  they call code that changes (section 3.5). **If the Owner counts those too, the
  second limit is also exceeded: 8 against 2.**

What would be asked of the Owner: allow 11 files over six code Tasks of at most
three files each, or cut the scope. The possible cuts are:

| Cut | Files left | What a single-AI user loses |
|---|---|---|
| None | 11 | Nothing |
| Codex reassignment | 10 | A Codex-only install cannot reassign a Developer |
| Dispute arbiter | 10 | A disputed finding cannot get a ruling |
| Both, and Codex repair | 8 | All of the above, and Codex-only repair |

No cut reaches six files. With every cut made, the eight files left are the ones
that select, accept, label and merge a same-family verdict.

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
- **Where it is checked:** `repair_policy_limits.load_policy` accepts the new key and
  requires exactly JSON `true` or `false`.
- **Where it is read:** a new module `single_ai_mode.py` reads it through
  `repair_policy.load_policy()` at each use. It is never cached or stored on a Task.

**Malformed value.** `1`, `"true"`, `null`, a list or a misspelt key is refused as
`POLICY_INVALID`.

- It is never treated as on, so a same-family Reviewer is refused as today.
- Everything that already loads the policy refuses, as for any bad policy value
  today. That includes repairs.

**Turned off again later.** A same-family verdict already recorded stops counting
at the merge gate (section 4.4). The way forward is a cross-family review at
that head, or turning the mode on again.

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

| Function | Mode off (as on main) | Mode on |
|---|---|---|
| `_select_reviewer` 402, no Reviewer named | Same-family candidates are dropped; none left gives `REVIEWER_NOT_ALLOWED` | Cross-family candidates first; a same-family one only when no cross-family Reviewer is ALLOWED |
| `_select_reviewer`, Reviewer named by the caller or the user's setting | `REVIEWER_SAME_FAMILY` | Accepted |
| `_select_reviewer`, security | `SECURITY_REVIEWER_SAME_FAMILY` | Same two rules as the formal review |
| `_select_reviewer`, author family unknown | `REVIEWER_FAMILY_UNSUPPORTED` | Unchanged |
| `_mapped_reviewer` 361, `_first_usable_reviewer` 382 | A same-family result is skipped | Unchanged; the fallback is in `_select_reviewer` |
| `_preflight` 515, `dispatch_review` 3303 | Repeat the selection before starting | Inherit; a mode change between the two refuses |
| `dispatch_review` 3450 | `REVIEWER_ACCOUNT_UNCONFIGURED` when the Claude Reviewer has no account of its own | **Unchanged.** Not a family check, but it blocks an install with one account (section 9) |

A cross-family Reviewer that is ALLOWED but out of quota is waited for in both
states (section 9).

### 3.2 Reading and accepting a verdict

| File and function | Mode off (as on main) | Mode on |
|---|---|---|
| `review_dispatch._checked_verdict` 779 | Checks against a made-up author of the other family, so it never notices same family | Also needs the label on a same-family verdict |
| `review_dispatch._parse_agy_review` 1777 | Same family gives `REVIEW_CLASSIFIER_REJECTED` | Accepted with the label |
| `review_result._security_verdict` 91 | Same family gives no verdict | Accepted with the label |
| `review_result._comment_verdict` 289 | Same family gives no verdict (302, 313, 367) | Accepted with the label |
| `review_result._claude_fail_result` 954 | Same family gives no result | Accepted |
| `review_result._completed_claim_result` 800 | `REVIEW_RESULT_INVALID` | Accepted with the label |
| `task_completion._review_family_compatible` 1195, `_review_task_family_compatible` 1240 | False for same family | True for a known same family |
| `task_completion.collect_github_evidence` 1323 (1423, 1484, 1504, 1551) | `REVIEW_DEVELOPER_FAMILY_UNSUPPORTED` | Accepted with the label |

`task_completion._reviewer_author_family` 1175, `_recorded_run_family` 1156 and
`_head_writer_families` 1230 only say which families wrote the head. They do not
change.

### 3.3 The dispute arbiter

| File and function | Mode off (as on main) | Mode on |
|---|---|---|
| `review_repair.choose_arbiter` 270 | Picks a cross-family arbiter, even one that is not installed | Cross-family first; if not ALLOWED, the first Reviewer's key in a fresh session |
| `task_submission_cli._dispute_arbiter` 4560 | Calls `choose_arbiter` | Also passes the mode and which keys are ALLOWED |
| `task_submission_cli`, `dispute arbitrate` 5343 | `_select_reviewer` refuses same family | Inherits |
| `review_dispatch.dispatch_arbiter` 3827 | Maps a refusal to `DISPUTE_ARBITER_UNAVAILABLE` | Same-family arbiter starts |
| `task_submission_cli._dispute_rule_verified` 4619 | A different second choice gives `DISPUTE_ARBITER_MISMATCH` | Unchanged; a mode change during a dispute refuses here |
| `_dispute_arbiter_registration` 4326, freshness check | `DISPUTE_ARBITER_NOT_INDEPENDENT`, `DISPUTE_ARBITER_NOT_FRESH` | Unchanged |

`review_repair.developer_family` 218 reads only the Developer record, not every
writer of the head. That is so today and stays so.

### 3.4 The repair route

| File and function | Mode off and mode on |
|---|---|
| `review_repair.repair_review` 2011, `_record_repair_task` 619 | Refuse a Codex author with `REPAIR_CODEX_DEVELOPER_RETIRED`. This becomes a reading of the dispatch entry (section 6) |
| `review_repair._worker_key` 462 | Has no Codex key; gains one |

The repair route follows the dispatch entry, **not the mode**. A Claude author is
already repaired by Claude on main.

### 3.5 Advance (`task_advance.py`)

| Function | Mode off | Mode on | Edited? |
|---|---|---|---|
| `_merge_once` 4401 | As on main, plus section 4.4 | Accepts a labelled same-family PASS | **Yes (site 1)** |
| `advance`, final result 11647 | As on main | Adds `same_family_review` | **Yes (site 2)** |
| `advance`, Reviewer choice near 11069 | Cross-family only | Inherits 3.1 | No |
| `_security_dispatch_needed` 5730 and its dispatch near 11003 | Cross-family only | Inherits 3.1 | No |
| `_legacy_reviewer_default` 7589, `_legacy_reviewer_alternate` 7594 | Cross-family only | Inherit 3.1 | No |
| `_reviewer_fallback` 7599 | Cross-family only | Inherits 3.1 | No |
| `_blocked_fallback_reviewer` 7645 | Cross-family only | Inherits 3.1 | No |
| `_review_outcomes` 8755 | A same-family verdict gives no outcome | Inherits 3.2 | No |

## 4. The label

### 4.1 What it is

One line in the verdict text, directly after the `LLMTOOL-REVIEW-BINDING` line:

```text
LLMTOOL-SAME-FAMILY-REVIEW v1 author=claude reviewer=claude
```

In a ruling it is the fourth non-empty line. `dispute_arbiter.parse_ruling` 77
fixes only the first three. It cannot be on the first two lines of a verdict,
because `task_completion._VERDICT_MARKER` 81 and `_VERDICT_STATUS` 83 match those
whole lines. The wording is a question for the Owner (section 9).

### 4.2 Where it is written

- **The Reviewer writes it, because the prompt asks for it.** llmtool cannot add it
  afterwards: the stored text is posted byte for byte, and a Claude comment must
  equal the Reviewer's own transcript.
- `task_submission_cli.run_task_review_prompt` 2980 asks for it in formal and
  security reviews, for PASS and non-PASS. `review_dispatch._arbiter_output_contract`
  3804 asks for it in rulings.
- It is stored in `review_result.review_text` on the review claim and shown in the
  PR comment. There is no new claim field and no change to the event payload or
  its hashed id.

### 4.3 The rule for every reader

1. Family is always worked out again from the Task. The label is never proof of
   family, and its absence never means cross-family.
2. With the mode on, a same-family PASS or ruling without the label is refused: a
   structured verdict as `REVIEW_NOT_POSTED` with reason
   `REVIEW_SAME_FAMILY_LABEL_MISSING`, a Claude comment PASS as a malformed PASS.
3. A same-family FAIL without the label stays a FAIL.
4. One function reads the label: a new one in `review_classify.py`, as AGENTS.md
   requires for verdict tokens.
5. A report adds `same_family_review` only when it applies, so reports with the mode
   off are the same bytes as today.

### 4.4 The merge gate

Today `_merge_once` has no family check of its own. The formal PASS is covered
indirectly through `_review_outcomes`. **The security PASS is not covered:**
`_merge_security_claim` 4036 reads only the stored word, so a same-family security
PASS would still count after the mode was turned off.

One check is added after the formal and security gates. It looks at the claims of
the formal PASS and the security PASS that counted:

| State | Counted PASS | Result |
|---|---|---|
| Off or malformed | Carries the label | Refused, `MERGE_SAME_FAMILY_MODE_OFF` |
| Off or malformed | No label | As on main; no new family check runs |
| On | Same family, with label | Accepted; merge result and provenance comment say so |
| On | Same family, no label | Refused, `MERGE_SAME_FAMILY_LABEL_MISSING` |
| On | Cross family | As on main |

Keying the "off" row on the label is safe because no same-family PASS can be
stored without it, and it keeps this repository's merges as they are.

`--owner-exception` already skips the formal review check. The new check covers
only PASSes that counted, so there it covers the security PASS.

### 4.5 Every reader of a verdict

**Must check or show the label:**

| File and function | What it does |
|---|---|
| `task_advance._merge_once` 4401 | The merge gate, section 4.4 |
| `task_advance.advance` 11647 | Shows it in the result |
| `task_advance._merge_success` 4734 | Shows it in the merge result and provenance comment |
| `task_completion.collect_github_evidence` 1323 | Checks it; shows it in the evidence |
| `review_result._comment_verdict`, `_security_verdict`, `_completed_claim_result` | Check it |
| `review_result.record_review_result` 1297 | Shows it in the output |
| `review_dispatch._checked_verdict`, `_parse_agy_review` | Check it before the claim is stored |
| `review_dispatch._head_has_security_pass` 3263 | Inherits the check, so a formal review cannot start on an unlabelled one |
| `dispute_arbiter.parse_codex_ruling` 124, `collect_claude_ruling` 349 | Check it in a ruling |
| `task_submission_cli._arbitrate_step_12` 4961, `_recorded_ruled_result` 4850 | Check it before `RULED`; show it |
| `task_submission_cli` review-result relay near 4065, task view | Show it |

**Read a verdict and need no edit**, because they take a word already checked
above, act on a FAIL only, or pass the whole text on with the label inside:

- `task_advance`: `_merge_pass_claim` 3764, `_merge_security_claim` 4036,
  `_security_comment_code` 3950 (can only refuse, never grant),
  `_completed_codex_claim` 3401, `_completed_codex_pass_claim` 3417,
  `_verified_posted_verdict_id` 3495, `_record_completed_codex_result` 3738,
  `_security_pass_at_head` 5669, `_unrecorded_security_fix_claim` 5692,
  `_completed_result_unrecordable` 5862, `decide` 7358, `_review_event_claim` 8003,
  `_review_pass_bound` 8055, `_review_outcomes` 8755, `_merged_review_target` 8947.
- `review_repair`: `_failed_event` 726, `_has_later_security_pass` 814,
  `_failed_security_event` 843, `_review_gate` 1569.
- `review_result`: `is_lost_security_attempt` 173, `diagnosis_review_body` 503,
  `_claude_fail_result` 954.
- `review_dispatch`: `_review_return` 1304, `_find_posted_verdict` 2685,
  `_ensure_verdict_posted` 2857.
- `task_submission_cli`: `_post_caller_verdict` 3365, `_dispute_ruling_claim` 4378,
  `_dispute_ruling_comment` 4448, `_dispute_fail_verdict` 4524,
  `_check_newer_formal_outcome` 4736, `_ruling_check` 4867.
- `review_classify.classify_stored_verdict` 438.

Readers in files outside this Task's read list are not known (section 8).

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
| Repair: record | `_record_repair_task` 687 always writes PM runtime `claude-code` | Take it from the Task being repaired |
| Repair: start | `_delegate_repair` 588 already starts Codex in direct mode | Nothing |
| Reassign: refusal | `run_task_delegate` 13630 gives `DIRECT_REASSIGN_ROUTE_REFUSED` | Accept Codex when the entry is ALLOWED |
| Reassign: choice | `_auto_direct_replacement` 13414 takes "the other" of two routes | Choose by dispatch entry; with one route left, a new assignment on it |
| Reassign: run | `run_task_codex_delegate` 11812 ignores a reassignment plan | Handle it as OpenCode and AGY do |

**In this repository the entry is PAUSED, so each of these still refuses as today.**
Codex also keeps `TIMEOUT_ROUTE_UNSUPPORTED` for `--timeout`, as on main.

## 7. Code Tasks

| Task | Files written | Content | After |
|---|---|---|---|
| T1 | `repair_policy_limits.py`, `single_ai_mode.py` (new), `review_classify.py` | The value, its check and reader; the label reader | none |
| T2 | `review_result.py`, `task_completion.py` | Accept a labelled verdict; evidence shows it | T1 |
| T3 | `task_advance.py` | Merge gate; advance result | T1 |
| T4 | `review_repair.py`, `dispute_arbiter.py` | Arbiter choice and ruling label; Codex repair | T1 |
| T5 | `task_submission_cli.py`, `direct_reassignment.py` | Prompt, dispute commands, reports; Codex reassignment | T1, T4 |
| T6 | `review_dispatch.py` | Selection, parsing, arbiter prompt | T2, T3, T4, T5 |

- **No file is in two Tasks.** T2, T3 and T4 can run together. T5 can run beside T2
  and T3.
- Each Task also writes its own tests. Every Task tests that mode-off output is
  unchanged. Tests set the mode by replacing the reader, never by editing
  `policy.json`.
- Not written here: `policy.json`, `worker-dispatch.json`, `AGENTS.md`,
  `worker_dispatch.py`, `repair_policy.py`.

## 8. Not known

These files were outside the read list. What they contain is UNKNOWN. A code Task
must read them first, and a needed change there raises the file count.

| File | Why it matters |
|---|---|
| `reviewer_families.py` | Works out the writer families; the design assumes its answer can be used as it is |
| `reviewer_setting.py` | May itself refuse a same-family choice |
| `direct_reassignment.py` | T5 writes it; its route table was seen only through callers |
| `task_store.py` | May reject a same-family claim or a Codex repair record |
| `review_transcript.py` | May drop a verdict with the extra line |
| `arbiter_recovery.py`, `merge_train_store.py`, `scripts/llmtool_monitor.py` | May read verdicts |
| `lineage_counts.py`, `skill_gate.py`, `worker_availability.py`, `role_config.py` | Used by the Codex Developer route |
| `sensitive-paths.json` | Whether a change to `policy.json` needs a security review |
| The existing tests | Which ones pin the refusals that change |

## 9. Questions for the Owner

Not answered here.

1. May the work exceed the stop-loss (11 files against 6), or what should be cut?
   Does the two-site limit count only edited places, or also the six that inherit?
2. Is a same-family **security** review enough for changes to rule and credential files?
3. When a second AI is installed but out of quota, should the Task wait for it or
   use the same-family Reviewer?
4. Must a same-family Reviewer use a separate account? Today the Claude Reviewer
   must, so a user with one account would still be blocked.
5. What should the label say to the people who read it?
6. Does the release ship with the Codex Developer entry open or closed?
7. Which rules text ships to release users, given that AGENTS.md requires
   cross-family review and says Codex writes no code?
