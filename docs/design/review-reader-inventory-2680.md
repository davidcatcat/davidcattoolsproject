# Review reader inventory (#2680 revision 3, P1 package 1)

Status: documentation only. No code changed. Written for the Owner release
relayed on #2680 (comment 7353753955). Sections 11 and 12 were added with the
#2680 P1-3 guard test (`test_review_classify_guard_2680`); they are the
baseline and the exception list that test reads.

Source state read: the D6 worktree at the Task's `source_sha` (short form
`e4cc3af4`, the head of `main` when the Task was dispatched). This file did
not check that against Git: UNKNOWN beyond what the Task states.

Everything below was found by reading the files and searching them with the
file tools. No test, run or Git command was used. Claims about behaviour are
read from the code, not observed at run time.

## 1. What this file lists

Every reader in `tools/llmtool/llmtool` of:

- review dispatch claim items (the `review_dispatch_claim` field of a Task
  record, a dict or a list of dicts);
- Reviewer completion events (events whose `source` is `REVIEWER`);
- stored verdict words (a claim's `review_result.verdict`, a claim's
  `comment_result.verdict`, a comment's marker status and status line, and the
  derived event outcomes `REVIEW_PASS`, `REVIEW_FAIL`, `REVIEW_BLOCKED`).

For each reader the file records the item kinds it accepts, the verdict words
it accepts, and what it does with an unrecognised kind or word. Readers that
are not fail-closed are collected in section 7. Differences that #2680
revision 2 recorded as intentional are marked in section 8.

## 2. Search method (repeat it to check this file)

Scope: the 34 modules of the Task read list, all under
`tools/llmtool/llmtool`:
`active_pm_inbox`, `arbiter_recovery`, `authorization_ledger`,
`board_check_part2`, `board_check_part3`, `chat_tui_events`,
`chat_tui_status`, `dispute_arbiter`, `github_events`, `lineage_counts`,
`merge_train_eligibility`, `opencode_foreground_host`,
`opencode_result_delivery`, `opencode_result_receipt`, `opencode_worker`,
`repair_policy`, `repair_policy_lineage`, `review_dispatch`, `review_exchange`,
`review_handoff`, `review_repair`, `review_result`, `review_transcript`,
`start_failure`,
`task_advance`, `task_brief`, `task_completion`, `task_completion_part1`,
`task_review`, `task_review_part2`, `task_status`, `task_store`,
`task_submission_cli`, `task_verification`.

Searches (a text search with the Grep file tool; each pattern was searched
over `tools/llmtool/llmtool/*.py` first, then every hit was classified only
when its module is in the read list):

| Pattern searched | Modules with hits (all in the read list unless noted) |
| --- | --- |
| `review_dispatch_claim` | `active_pm_inbox`, `arbiter_recovery`, `board_check_part2`, `chat_tui_events`, `chat_tui_status`, `dispute_arbiter`, `github_events`, `lineage_counts`, `review_dispatch`, `review_repair`, `review_result`, `task_advance`, `task_completion`, `task_completion_part1`, `task_status`, `task_store`, `task_submission_cli` |
| `review_kind` | `active_pm_inbox`, `review_dispatch`, `review_result`, `task_advance`, `task_completion`, `task_store`, `task_submission_cli` |
| `purpose` | `active_pm_inbox`, `arbiter_recovery`, `board_check_part3`, `chat_tui_events`, `chat_tui_status`, `dispute_arbiter`, `merge_train_eligibility`, `review_dispatch`, `review_repair`, `review_result`, `review_transcript`, `task_advance`, `task_status`, `task_store`, `task_submission_cli`; also `chat_tui` (outside the read list, see section 10) |
| `ruling` (case-insensitive) | `arbiter_recovery`, `chat_tui_status`, `dispute_arbiter`, `review_dispatch`, `review_repair`, `review_transcript`, `task_advance`, `task_status`, `task_store`, `task_submission_cli`; also `external_write_consent_store` and `skill_gate` (outside the read list; both are about other rulings, see section 10) |
| ruling-claim helper names: `_is_ruling_claim`, `_non_ruling_claims`, `_formal_claim`, `_higher_formal_claim`, `_is_ruling_comment`, `_dispute_ruling_claim`, `_find_posted_ruling` | `task_advance`, `task_submission_cli`, `chat_tui_status`, `active_pm_inbox`, `review_dispatch` |
| `\bPASS\b` | `chat_tui_status`, `merge_train_eligibility`, `repair_policy`, `review_dispatch`, `review_handoff`, `review_result`, `review_transcript`, `task_advance`, `task_completion`, `task_completion_part1`, `task_status`, `task_store`, `task_submission_cli`, `task_verification` |
| `\bFAIL\b` | `chat_tui_status`, `lineage_counts`, `repair_policy`, `review_dispatch`, `review_handoff`, `review_repair`, `review_result`, `review_transcript`, `task_advance`, `task_completion`, `task_completion_part1`, `task_store`, `task_submission_cli`, `task_verification` |
| `\bFIX\b` | `review_dispatch`, `review_result`, `task_advance`, `task_completion`, `task_store`, `task_submission_cli` |
| `\bBLOCKED\b` | `active_pm_inbox`, `authorization_ledger`, `board_check_part3`, `chat_tui_status`, `dispute_arbiter`, `opencode_foreground_host`, `opencode_result_delivery`, `opencode_result_receipt`, `opencode_worker`, `review_dispatch`, `review_exchange`, `review_handoff`, `review_repair`, `review_result`, `review_transcript`, `start_failure`, `task_advance`, `task_brief`, `task_completion`, `task_completion_part1`, `task_review`, `task_review_part2`, `task_status`, `task_store`, `task_submission_cli` |
| quoted forms `'PASS'`, `'FAIL'`, `'FIX'`, `'BLOCKED'` over the whole directory (to find the modules outside the read list) | the 64-module list is not repeated here; modules outside the read list are named in section 10 |

Steps to repeat:

1. Search each pattern above over `tools/llmtool/llmtool`.
2. Drop modules that are not in the read list (section 10 names them).
3. For every remaining hit open the enclosing function. If it reads a claim
   item, an event or a verdict word it is a row in section 4 or 5. If it only
   writes the value, validates the stored shape, or uses the word in another
   vocabulary it is listed in section 6 or 9 with the reason.
4. Check the three kind and word sets in section 3 against the functions
   `review_kind` (module `review_result`), `_validate` (module `task_store`)
   and `_comment_verdict` (module `review_result`).

## 3. Vocabulary the readers are measured against

Item kinds of a claim item:

- `formal`: `review_kind` is `formal`, or the key is absent and `version` is an
  int (not bool) below 91, or `version` is not an int.
- `security`: `review_kind` is `security`. Versions 91 to 9999.
- `ruling`: any dict that has a `purpose` key, whatever its value. The only
  stored value today is `dispute_ruling` (with `dispute` and `reviewer` keys).
  A ruling claim has no `review_kind` key.
- `unknown or missing kind`: `review_result.review_kind` returns `None` for a
  non-dict item, a `review_kind` value other than `formal` and `security`, and
  an unkinded item whose int `version` is 91 or above.

Note: `review_result.review_kind` does not look at `purpose`. A ruling claim,
or a claim with any other `purpose` value, that has no `review_kind` key and a
version below 91 therefore reads as `formal` there (it is not refused). This is
not fail-closed and is listed in section 7. Readers that must exclude rulings
test `purpose` themselves; section 4 says which do.

Item version (`review_classify.classify_item_version`): returns the item's
`version` only when `review_classify.classify_item_kind` recognises the item's
kind (`formal`, `security` or `ruling`) and `version` is an int (not bool) from
1 to 9999; otherwise returns `unknown`.

Verdict words by place:

| Place | Words |
| --- | --- |
| Stored formal claim `review_result.verdict` (validated in `task_store._validate`) | `PASS`, `FIX`, `FAIL`, `BLOCKED` |
| Stored ruling claim `review_result.verdict` | `RULING` (with `outcome` `UPHELD` or `WITHDRAWN`), or `BLOCKED` with empty text |
| Stored `comment_result.verdict` of a DISPATCHED claim | `FAIL`, `FIX` |
| Comment marker line `status=` (module `task_completion`, `_VERDICT_MARKER`) | `PASS`, `FIX`, `FAIL` |
| Comment status line `Verdict:` in `review_result._VERDICT_VERSION_HEAD` | `PASS`, `FIX`, `FAIL`, `BLOCKED` |
| Comment status line `Verdict:` in `task_completion._VERDICT_STATUS` | `PASS`, `FIX`, `FAIL` |
| Derived event outcome (`_review_outcomes` and `_comment_verdict`) | `REVIEW_PASS`, `REVIEW_FAIL`, `REVIEW_BLOCKED` |
| Ruling comment `Ruling:` and `status=` | `UPHELD`, `WITHDRAWN` |

A stored Reviewer completion event keeps no outcome. It keeps an `event_id`
that hashes the Task, run, head, version, outcome and comment ID, and an
optional `review_kind` (`formal` or `security`) and `review_text_sha256`.
The outcome is recovered by reproducing the hash or by reading the comment.

Other vocabularies that look similar and are not read as review claim items
are listed in section 9.

## 4. Readers

Column key. Kinds: F formal, S security, R ruling, X unknown or missing kind.
Handling words: refuses, skips, treats as formal, treats as a pass, UNKNOWN.
Mark: fail-closed, NOT fail-closed (also listed in section 7), intentional
(also listed in section 8).

### 4.1 `review_result`

| Function | Kinds accepted | Verdict words accepted | Unrecognised kind or word | Mark |
| --- | --- | --- | --- | --- |
| `review_kind` | Classifier. Returns F or S; X returns `None`. It never reads `purpose`: a ruling claim, or a claim with any unrecognised `purpose` value, that has no `review_kind` key and a version below 91 (or a version that is not an int) returns `formal` | none | A `review_kind` value other than `formal` or `security`, a non-dict item, or an unkinded item at version 91 or above returns `None`; the caller decides. An unrecognised `purpose` is not looked at and is treated as formal | NOT fail-closed for `purpose` (also listed in section 7); fail-closed for `review_kind` values |
| `_comment_verdict` | None (a comment carries no kind; it binds by head, version, Task and run) | Classified by `review_classify`: marker word at `PLACE_MARKER_STATUS` (`PASS`, `FIX`, `FAIL`); status-line word at `PLACE_STATUS_LINE_VERSION_HEAD` (`PASS`, `FIX`, `FAIL`, `BLOCKED`); only the `PASS` category with a matching marker can pass | Skipped (returns `None`, no outcome): a body over 64 KiB or under two non-blank lines; no status line on the second line; a status line for another head or version; a status-line word `review_classify` answers `unknown` for; a Claude-marker comment when the Developer is Claude family; a Codex or AGY marker comment when the Developer family is unknown or the same family as the actor; a Codex or AGY marker comment with no binding line or a binding line that names another Task, run, contract digest or head; a Claude-marker comment whose binding line names another Task or run; and a structured Codex or AGY comment whose marker word and status word are both `PASS` but that lacks the exact `FORMAL SECURITY/FUNCTIONAL/QA ACCEPT` line or the exact header or status line shape. These skipped cases are never `REVIEW_FAIL`. Classified `REVIEW_FAIL`: every other bound comment that is not a strict formal `PASS` (any `FIX`, `FAIL` or `BLOCKED` status line, a marker and status word mismatch, a Claude `PASS` that fails `task_completion.is_formal_claude_pass`, a comment edited after posting). Classified `REVIEW_PASS`: only a strict formal `PASS`. A bad comment ID or timestamp refuses (`REVIEW_RESULT_INVALID`) | migrated (fail-closed: an unbound or malformed structured `PASS` is skipped, so it yields no outcome). No visible change on the comment regex inputs; any word `review_classify` answers `unknown` for is skipped (returns `None`) |
| `record_review_result` | Classified by `review_classify`: the `kind` argument must equal `KIND_FORMAL` (any other refuses `REVIEW_KIND_UNSUPPORTED`); the one claim `_claim_for` returns must be `formal` by `classify_item_kind`, and a `ruling` claim refuses `REVIEW_RESULT_CLAIM_INVALID`. When the formal claim is missing, a stored claim `classify_item_kind` answers `ruling` for, whose `classify_item_version` equals the requested version at the same executor and PR, turns the missing-claim refusal into the same `REVIEW_RESULT_CLAIM_INVALID` | Through `_comment_verdict` and `_completed_claim_result` | Refuses. A claim `review_classify` answers `unknown` for (an unrecognised `purpose`, a broken ruling shape, or a missing, bool, non-int or out-of-range version) is not recorded; with no other match it refuses `REVIEW_RESULT_CLAIM_MISSING` | migrated (fail-closed). A `review_dispatch_claim` field that is itself a dictionary subclass (a single claim, not a list) is unwrapped and read as the shared classifier reads the same content as a plain dictionary; on main the exact `type(...) is dict` checks treated it as neither a dict nor a list and refused `REVIEW_RESULT_CLAIM_MISSING`. Stored records always decode to plain dictionaries, so the case is reachable only from in-process callers and tests. Visible change: a stored claim with an unrecognised `purpose` value, or a broken ruling shape, at the same executor and PR and the requested raw version was refused `REVIEW_RESULT_CLAIM_INVALID` by the old fallback, which treated any stored `purpose` key as a ruling claim, and now refuses `REVIEW_RESULT_CLAIM_MISSING`; only a stored `ruling` claim still becomes `REVIEW_RESULT_CLAIM_INVALID`. A stored claim without a `purpose` key that `review_classify` answers `unknown` for by version (a missing, bool, non-int or out-of-range version) or by an unrecognised `review_kind` already refused `REVIEW_RESULT_CLAIM_MISSING` on main: `_claim_for` already used `classify_item_version`, the kind lookup did not accept an unrecognised `review_kind`, and the old fallback read only a `purpose` key, so the claim matched neither. A claim with a `purpose` key and a missing or non-matching raw version also already refused `REVIEW_RESULT_CLAIM_MISSING`, because the old fallback also required the raw `version` to equal the requested version. A formal claim that is a dictionary subclass was skipped by the old `type(claim) is dict` shape check (refused `REVIEW_RESULT_CLAIM_MISSING`) and now records as the same content in a plain dictionary; a ruling claim that is a dictionary subclass in the missing-claim search was skipped by the old raw shape test (refused `REVIEW_RESULT_CLAIM_MISSING`) and now refuses `REVIEW_RESULT_CLAIM_INVALID`. Stored records always decode to plain dictionaries, so the subclass case is reachable only from in-process callers and tests. The reader adds no claim shape check of its own |
| `_claim_for` | Classified by `review_classify`: the `kind` argument is compared with `classify_item_kind`; the version with `classify_item_version`. A `ruling` claim in the formal version space still matches a `formal` lookup (its old `review_kind` value), so the callers' purpose refusal still runs; a `ruling` claim in the security space does not | none | A claim `review_classify` answers `unknown` for (kind or version) is skipped by itself and does not stop a recognised claim; zero or several matches refuse (`REVIEW_RESULT_CLAIM_MISSING`); a bad head refuses (`REVIEW_RESULT_CLAIM_INVALID`) | migrated. Visible change: a claim below version 91 that `review_classify` answers `unknown` for by kind (an unrecognised `purpose` value, a broken ruling shape, or a `review_kind` str subclass) was looked up as formal on main and now refuses `REVIEW_RESULT_CLAIM_MISSING`; a claim with a version `review_classify` answers `unknown` for (a missing, bool, non-int or out-of-range version) was already skipped by the old `classify_item_version` lookup and already refused `REVIEW_RESULT_CLAIM_MISSING`, so its result is unchanged. A claim that is a dictionary subclass was skipped by the old `type(claim) is dict` shape check and now gives the result the shared classifier gives for the same content as a plain dictionary; stored records always decode to plain dictionaries, so the case is reachable only from in-process callers and tests. The reader adds no shape check of its own |
| `_completed_claim_result` | Classified by `review_classify`: the claim's kind and version, and its stored `review_result.verdict` at `PLACE_STORED_FORMAL_RESULT` (the formal word set whatever the claim's kind) | Stored `PASS`, `FIX`, `FAIL`, `BLOCKED`. Eligibility is only PASS versus not-PASS: the stored word is `PASS` exactly when `_comment_verdict` classifies the stored text `REVIEW_PASS` | A claim `review_classify` answers `unknown` for (kind or version), or a stored word it answers `unknown` for, refuses (`REVIEW_RESULT_INVALID`); a Task, run, contract digest or head that differs from the Task, a text that `_comment_verdict` skips, or a `PASS` versus not-`PASS` disagreement refuses the same | migrated. Visible change: a claim `review_classify` answers `unknown` for (kind or version) or a stored word it answers `unknown` for now refuses `REVIEW_RESULT_INVALID`; on main an unknown claim's stored four-word verdict was read. A claim that is a dictionary subclass is read as the shared classifier reads the same content as a plain dictionary; a stored result held in a dictionary subclass was refused by the old `type(result) is dict` shape check and now gives the result the shared classifier gives for the same content as a plain dictionary. Stored records always decode to plain dictionaries, so the case is reachable only from in-process callers and tests. The reader adds no shape check of its own |
| `_settle_candidate`, `_settle_unknown_claim` | Classified by `review_classify`: `_settle_candidate` reads the claim kind and version; `_settle_unknown_claim` delegates to it. A `ruling` claim, and a claim `review_classify` answers `unknown` for (kind or version), never settles. No raw kind test of its own; reached only from F | Accepts only one bound formal `PASS` comment posted after the claim; the comment outcome is classified at `PLACE_EVENT_OUTCOME` | Anything else leaves the claim UNKNOWN (skips); a `ruling` claim and a claim `review_classify` answers `unknown` for are skipped by themselves | migrated. Visible change: a claim `review_classify` answers `unknown` for (kind or version) never settles; on main a claim with no `purpose` key was settled whatever its kind or version. A claim that is a dictionary subclass gives the same result as a plain dictionary (the reader adds no shape check of its own); stored records always decode to plain dictionaries, so the case is reachable only from in-process callers and tests |
| `_comment_result_text` | Classified by `review_classify`: a DISPATCHED claim that `classify_item_kind` answers `formal` or `security` for, with a version `classify_item_version` returns (that version is hashed into the event ID); a `ruling` claim holds no text | `comment_result.verdict` classified by `classify_held_verdict` at `PLACE_COMMENT_RESULT`: the `FAIL` and `FIX` categories | A claim `review_classify` answers `unknown` for (kind or version), or a held word it answers `unknown` for, returns `None` | migrated |
| `_claude_fail_result`, `_hold_claude_fail` | Classified by `review_classify`: `formal` or `security` claims with a version `classify_item_version` returns (callers pass DISPATCHED, non-ruling F claims chosen by `_claim_for`; `task_store` refuses the field on S); `ruling` claims are skipped | Classified by `review_classify`: comment outcome at `PLACE_EVENT_OUTCOME` (`FAIL` category), marker word at `PLACE_MARKER_STATUS` (`FIX` category), and status-line word at `PLACE_STATUS_LINE_VERSION_HEAD` (`FAIL` category) | A claim `review_classify` answers `unknown` for (kind or version), a `ruling` claim, or a comment word it answers `unknown` for returns `None` or drops the held text; a screen refusal raises (`REVIEW_RESULT_TEXT_REFUSED`) | migrated (intentional: diagnosis uses `FAIL`, `FIX`; fail-closed). Visible change: a claim `review_classify` answers `unknown` for (kind or version) or a `ruling` claim passed directly to `_claude_fail_result` now returns `None` (on main `_claude_fail_result` read no claim kind or version, so a direct call built a result from an `unknown` or `ruling` claim; its callers `_hold_claude_fail` and `record_review_result` already skipped or refused rulings). A claim that is a dictionary subclass gives the same result as the same content as a plain dictionary (neither reader adds a shape check of its own); stored records always decode to plain dictionaries, so the case is reachable only from in-process callers and tests |
| `diagnosis_review_body`, `diagnosis_findings` | Classified by `review_classify`: a claim (exactly a dict) that `classify_item_kind` answers `formal` for, or `ruling` for with `classify_version_space` `formal` (versions 1 to 90), and a version `classify_item_version` returns; `security` claims and rulings in the security space are skipped | `FAIL`, `FIX`: a COMPLETED claim's `review_result.verdict` classified by `classify_held_verdict` at `PLACE_STORED_FORMAL_RESULT` (whatever the claim's kind), or `comment_result` through `_comment_result_text` | A claim `review_classify` answers `unknown` for (kind or version) is skipped by itself and does not change the choice among the other claims; a stored word it answers `unknown` for returns `None` | migrated |
| `_record_claude_claim_usage` | Classified by `review_classify`: the one claim `_claim_for` returns. `formal` or `security` is handled as before; a `ruling` claim is skipped as before. The reader reads no claim `purpose`, kind or version itself: the kind is `classify_item_kind` and the version is `classify_item_version` | none | A claim `review_classify` answers `unknown` for (kind or version), and a `ruling` claim, is skipped and gets no usage written; a DISPATCHED recognised claim with no usage, no `usage_unknown`, not CODEX_CLI and not codex-reviewer gets its transcript usage (or `usage_unknown` when the Reviewer session is done) attached once | migrated. Visible change for a direct reader call: a claim `review_classify` answers `unknown` for its kind or version (an invalid `review_kind`, a `review_kind` `str` subclass, or a missing, bool, non-int or out-of-range version, including an unkinded claim at version 91 or above) was attached usage on main when it was DISPATCHED and had none; now it is skipped and gets no usage written. No visible change for a claim with an unrecognised `purpose` (a `purpose` value that is not the valid stored `dispute_ruling` shape): the old reader skipped any claim that had a `purpose` key, whatever its value, so that claim was skipped on main too and is still skipped. In the store path `_claim_for` already skips such a claim, so this skip is reached only from an in-process caller or a test that supplies the claim. A claim that is a dictionary subclass gives the result the shared classifier gives for the same content as a plain dictionary; because the old reader read the claim's `purpose` and the other fields through the mapping with no shape check, that result is the old result for the same content, so the subclass adds no visible change beyond the unknown case above. Stored records always decode to plain dictionaries, so the case is reachable only from in-process callers and tests. The reader adds no shape check of its own |
| `comment_text_recorded`, `verdict_event_id` | Reads REVIEWER events by `event_id` and `review_text_sha256` | none | Returns `False` | fail-closed |

### 4.2 `review_dispatch`

| Function | Kinds accepted | Verdict words accepted | Unrecognised kind or word | Mark |
| --- | --- | --- | --- | --- |
| `_parse_codex_review_inner`, `_parse_codex_review` | Reply of the Codex Reviewer (formal) | Reply `verdict`: `PASS`, `FIX`, `FAIL`, `BLOCKED` (`PASS` maps to marker `PASS`, any other word to marker `FIX` and `Verdict: FAIL`). Re-classified with `review_result._comment_verdict` | Another word refuses (`VERDICT_STATUS_INVALID`); a classifier mismatch refuses (`REVIEW_CLASSIFIER_REJECTED`) | fail-closed |
| `_parse_agy_review` | Reply of the AGY Reviewer (formal) | Same four words and same mapping | Same refusals | fail-closed |
| `_preflight` | Kind argument: F needs version 1 to 90, S needs 91 to 9999 | none | Any other kind refuses (`REVIEW_VERSION_RANGE_INVALID`) | fail-closed |
| `dispatch_review` | F only. Another `kind` refuses (`REVIEW_KIND_UNSUPPORTED`). For a stored claim with the same PR, head and version: a ruling claim refuses (`REVIEW_DISPATCH_VERSION_USED`); another executor or kind refuses (`REVIEW_DISPATCH_CLAIM_MISMATCH`) | Reads the stored `review_result.review_text` of a COMPLETED claim and replays it; the word is passed to `_review_return` | Refuses on mismatch; a CLAIMED claim becomes UNKNOWN; other states are returned as stored | fail-closed |
| `_refuse_version_used` | Ruling claims (any `purpose` key) hold the version for the whole PR; other claims count for the same executor and `review_kind(claim) == kind` | none | A claim of kind X is not counted (skips). The function always refuses | fail-closed |
| `_replays_bound_verdict` | Classified by `review_classify`: a COMPLETED claim that `classify_item_kind` answers `formal` or `security` for, at the version `classify_item_version` returns; a `ruling` claim is skipped | The stored `review_result.verdict` classified by `classify_stored_verdict`: `PASS`, `FIX`, `FAIL`, `BLOCKED` all count (replay eligibility, not PASS eligibility) | A claim `review_classify` answers `unknown` for (kind, version, or stored word, including a missing, empty or non-dict result) is skipped by itself and does not change the answer from the other claims; with no counting claim the test gate applies | migrated |
| `_review_return` | Classified by `review_classify`: the claim passed in (the replayed COMPLETED claim, or the fresh claim with its stored result) | The stored `review_result.verdict` classified by `classify_stored_verdict` and returned as that category; `BLOCKED` with empty text and a screen refusal both give `BLOCKED` plus `REVIEW_TEXT_WITHHELD` | A claim or stored word `review_classify` answers `unknown` for gives `BLOCKED` plus `REVIEW_TEXT_WITHHELD` with no text, so nothing is posted | migrated |
| `_claim_reviewer_key` | Any claim | Reads the marker actor in the stored text | Returns `None` | fail-closed |
| `_comment_verdict_version`, `_find_posted_verdict` | Comments of the posting login for one claim | Marker type `review_verdict` (any status text); status line `PASS`, `FIX`, `FAIL`, `BLOCKED` for the version | A comment that does not parse is ignored (skips); a differing body of the same version is a conflict | fail-closed |
| `_match_posted` | Classified by `review_classify`: a claim `classify_item_kind` answers `ruling` for goes to the ruling path (its dispute identity); `formal` or `security` goes to the verdict path at the version `classify_item_version` returns | Ruling: `UPHELD`, `WITHDRAWN`. Verdict: as above | A claim `review_classify` answers `unknown` for (kind or version) matches nothing and is reported as a conflict, so it is never already posted and nothing is posted | migrated |
| `_receipt_identity` | `purpose` equal to `dispute_ruling` goes to the ruling path; every other claim goes to the verdict path | Ruling: `UPHELD`, `WITHDRAWN`. Verdict: as above | A claim with another `purpose` value is treated as formal | NOT fail-closed |
| `_find_posted_ruling` | Ruling comments | `Ruling:` header `UPHELD`, `WITHDRAWN`; marker type `dispute_ruling` | Other comments are ignored; a malformed ruling is a conflict or duplicate | fail-closed |
| `dispatch_arbiter` | Reads every claim of the PR for its int version; re-reads claims whose `purpose` equals `dispute_ruling` | Writes `RULING` or `BLOCKED` | A missing claim refuses (`DISPUTE_RULING_CLAIM_INVALID`) | fail-closed |

### 4.3 `task_advance`

| Function | Kinds accepted | Verdict words accepted | Unrecognised kind or word | Mark |
| --- | --- | --- | --- | --- |
| `_claims` | Any claim | none | A missing or malformed field gives an empty list | NOT fail-closed (store-validated) |
| `_is_ruling_claim`, `_non_ruling_claims` | Classified by `review_classify`: `_is_ruling_claim` takes the kind of the one claim it is given from `classify_item_kind` and reads no `purpose`, kind or version of its own; `_non_ruling_claims` leaves out every claim `_is_ruling_claim` answers True for. A `formal` or `security` claim is not a ruling claim and passes through, as before; a `ruling` claim is one and is left out, as before | none | A claim `review_classify` answers `unknown` for is treated as a ruling claim and left out, so it never becomes a claim a step may choose from (fail-closed); this includes any `purpose` value or ruling shape other than the stored `dispute_ruling` shape, as before | migrated (fail-closed). Visible changes, old result then new result of `_is_ruling_claim`: a dict without a `purpose` key that `review_classify` answers `unknown` for (an unkinded claim at version 91 or above; a missing, bool or non-int version; a `review_kind` other than `formal` or `security`, or a `review_kind` `str` subclass) was False (offered to a step) and is now True (left out); a value that is not a dict was False and is now True. As a result `_head_review_claim`, `decide` and the other callers of `_non_ruling_claims` no longer choose such a claim and choose among the recognised claims at the head; `_pr_number` no longer returns `None` for a trailing non-dict claim. The task store rejects every one of these claims except an unkinded claim at version 91 or above without a `purpose` key, which no dispatch path writes (formal dispatch needs version 1 to 90); the merge-side readers read `_claims` and still veto on any newer claim. A claim that is a dictionary subclass gives the result the shared classifier gives for the same content as a plain dictionary: a subclass with a `purpose` key was False under the old `type(claim) is dict` test and is now True; a subclass of a `formal` or `security` claim stays False. Stored records always decode to plain dictionaries, so the subclass case is reachable only from in-process callers and tests. The reader adds no shape check of its own |
| `_head_review_claim` | Non-ruling claims; no kind test | none | Treats F, S and X as formal | NOT fail-closed |
| `decide` | Non-ruling claims; no kind test; takes the highest version at the PR and head | Event outcomes `REVIEW_BLOCKED`, `REVIEW_FAIL`, `REVIEW_PASS`. Claim states CLAIMED and UNKNOWN stop | Another outcome gives `REVIEW_OUTCOME_UNKNOWN`. Kind X and S are treated as formal | NOT fail-closed for kind, fail-closed for words |
| `_events_for_claim` | REVIEWER events at the head; versioned events only for the same version; a versionless event only for the sole version 1 claim | none | Skips | fail-closed |
| `_record_completed_codex_result` | No kind or `purpose` test of its own. Its single caller (the `RECORD_REVIEW_RESULT` step of `advance`) passes a claim only after `_head_record_claim` (non-ruling) and `_completed_codex_claim` (F by `review_kind`, COMPLETED, stored text with marker actor `Codex` or `AGY`) accept it. S and X do not reach it through that caller; a ruling claim is dropped before it | Through `review_result._completed_claim_result`: stored `PASS`, `FIX`, `FAIL`, `BLOCKED`. It takes the classified outcome (`REVIEW_PASS` or `REVIEW_FAIL`, never `REVIEW_BLOCKED`) and writes a REVIEWER event with that outcome in its `event_id` and `review_kind` `formal` | Any exception from `_completed_claim_result` (another word, a text that `_comment_verdict` skips, a Task, run, contract digest or head mismatch, a `PASS` versus not-`PASS` disagreement) propagates; the caller records the refusal code and writes no event. A `FIX`, `FAIL` or `BLOCKED` stored word whose text classifies `REVIEW_FAIL` records a `REVIEW_FAIL` event (the words are interchangeable here) | fail-closed for words; kind guarded by the caller only |
| `_review_outcomes` | F only (`review_kind(claim) == 'formal'`); S, X skipped | Through `_completed_claim_result` and `_comment_verdict`: `PASS` gives `REVIEW_PASS`, other bound words `REVIEW_FAIL`; no comment with an event gives `REVIEW_BLOCKED` | A failing COMPLETED claim is skipped | fail-closed |
| `_completed_codex_claim`, `_completed_codex_pass_claim` | F only, COMPLETED | `PASS` plus marker actor `Codex` or `AGY` with status `PASS` | Skips | fail-closed |
| `_verified_posted_verdict_id`, `_claim_version_comments`, `_verdict_text_version` | The claim passed in | Status line words through `review_result._VERDICT_VERSION_HEAD` | A missing or ambiguous version keeps the comment (doubt refuses) | fail-closed |
| `_merge_pass_claim` | F only for candidates and for the newer-claim veto; ruling claims without a `review_kind` and below version 91 count as formal in the veto and so veto; S and X are skipped here (X and S are refused by `_merge_security_claim`) | Counts `PASS` with `REVIEW_PASS` only. Candidates in COMPLETED or DISPATCHED | Any other word gives `MERGE_REVIEW_NOT_PASS`; a newer claim or one without an int version gives `MERGE_NEWER_REVIEW_EXISTS` | fail-closed |
| `_merge_once` (claim checks) | Every claim at the head, any kind | none | A claim for another PR at the same head refuses (`MERGE_CONFLICTING_PR`) | fail-closed |
| `_merge_security_claim` | Ruling claims are skipped (not a verdict). X refuses. F is skipped. S: not COMPLETED gives not-pass | Claim words `PASS` passes; `FIX`, `FAIL`, `BLOCKED` not-pass. Event outcomes `REVIEW_PASS` passes; `REVIEW_FAIL`, `REVIEW_BLOCKED` not-pass | Any other word, a malformed field, a head mismatch, or a `secreview-` session with a non-security kind gives UNKNOWN (`MERGE_SECURITY_REVIEW_UNKNOWN`) | intentional, fail-closed |
| `_security_comment_code` | Comments with a status line at version 91 or above (the security version space); lower versions are skipped; a well-formed unedited ruling comment is skipped | `FIX`, `FAIL`, `BLOCKED` not-pass; `PASS` passes | Another word, a bad head, a bad ID or timestamp gives UNKNOWN; an edited comment is not-pass | intentional, fail-closed |
| `_is_ruling_comment` | Ruling comments only | `UPHELD`, `WITHDRAWN` | Anything not strictly well formed is not a ruling and is judged as a possible security verdict | fail-closed |
| `_review_event_claim` | REVIEWER events with `review_kind(event) == 'formal'` (an event with no kind is formal); non-ruling formal claims | Reproduces `REVIEW_PASS`, `REVIEW_FAIL`, `REVIEW_BLOCKED` from the event ID | Zero or several matches, or a malformed claim at the head, give `None` (skips the acknowledgement) | fail-closed |
| `_review_pass_bound`, `_review_blocked_replaced`, `_review_fail_repaired` | Non-ruling formal claims | Outcome picked by the caller | Any doubt is `False` or raises | fail-closed |
| `_ack_reviewer_events` | REVIEWER events | Outcome `REVIEW_PASS`, `REVIEW_BLOCKED`, else treated as a fail | Any other outcome is handled as the `REVIEW_FAIL` branch, which still requires a published repair, so it only acknowledges on proof | fail-closed |
| `_formal_claim_on` | Non-ruling formal claims in DISPATCHED or COMPLETED | none | Skips | fail-closed |
| `_merged_review_target` | Every claim in DISPATCHED or COMPLETED, no kind test | Needs a REVIEWER event of the same version with outcome `REVIEW_PASS`; any newer claim vetoes | A claim of another kind has no matching event (events come from F claims), so it is skipped | NOT fail-closed (kind blind, safe by construction) |
| `_review_refusal_rerun`, `_reviewer_process_live`, `_review_verdict_absent`, `_may_be_review_verdict` | The refused claim; every claim at the PR and head (ruling claims included) for liveness; every claim for the next version | Anything that looks like a verdict (`Verdict:`, `type=review_verdict`, the binding line) for the head and version counts as posted | Doubt refuses | fail-closed |
| `_blocked_fallback_reviewer`, `_pr_number`, the `RUN_TASK_COMPLETE` and `REVIEWER_ATTENTION` steps of `advance` | Non-ruling claims, no kind test | none | Treats F, S and X as formal | NOT fail-closed |
| `_pre_review_action` and the other callers of `_head_review_claim` | Same as `_head_review_claim` | none | Same | NOT fail-closed |

### 4.4 `task_store`

| Function | Kinds accepted | Verdict words accepted | Unrecognised kind or word | Mark |
| --- | --- | --- | --- | --- |
| `_validate` (the `review_dispatch_claim` block) | `review_kind` absent, `formal` or `security`. A ruling claim must carry `purpose`, `dispute` and `reviewer` together, `purpose` must equal `dispute_ruling`, and the `reviewer` must be known | Formal COMPLETED claim: `PASS`, `FIX`, `FAIL`, `BLOCKED`. Ruling COMPLETED claim: `RULING`, or `BLOCKED` with empty text | Refuses (`REVIEW_DISPATCH_CLAIM_INVALID`) | fail-closed |
| `_valid_review_comment_result` | Formal, non-ruling, non-Codex, DISPATCHED claims; S refused | `FAIL`, `FIX` | Refuses | intentional, fail-closed |
| `_review_comment_result_transition`, `_review_comment_result_changes` | Claims without `purpose` and not S | `FAIL`, `FIX` (through the REVIEWER event digest) | Refuses (`REVIEW_DISPATCH_CLAIM_TRANSITION_INVALID`) | intentional, fail-closed |
| `_validate_completion_events` | REVIEWER events may carry `review_kind` `formal` or `security` and `review_text_sha256` | none | Another `review_kind` refuses (`COMPLETION_EVENT_INVALID`) | fail-closed |
| `record_completion_event` | `review_kind` `formal` only on write; replay compares kinds (a missing kind equals formal) | none | Another kind refuses (`COMPLETION_EVENT_INVALID`); a kind conflict refuses (`COMPLETION_EVENT_CONFLICT`) | fail-closed |
| `create` | Refuses any record that holds an S claim | none | Refuses (`REVIEW_DISPATCH_CLAIM_INVALID`) | fail-closed |
| `_update`, `compare_and_update` (the `review_dispatch_claim` transition block) | New claims must be CLAIMED and not S; a change may only move CLAIMED to UNKNOWN, DISPATCHED or COMPLETED, settle UNKNOWN to DISPATCHED, add usage, or set or drop `comment_result`; S on either side refuses; a ruling claim moves only by its own rules | none | Refuses (`REVIEW_DISPATCH_CLAIM_TRANSITION_INVALID`) | fail-closed |
| `_matching_arbiter_claims`, `_valid_arbitrate_ruling_binding`, `_arbiter_claim_transition_matches`, `_check_review_disputes_transition` | `purpose` equal to `dispute_ruling` | `RULING` (COMPLETED), `BLOCKED` (withheld) | Refuses or returns `False` | fail-closed |

### 4.5 `task_submission_cli`

| Function | Kinds accepted | Verdict words accepted | Unrecognised kind or word | Mark |
| --- | --- | --- | --- | --- |
| `_is_ruling_claim` (this module's own) | R: a `purpose` key, or a first text line that matches the ruling marker | none | Anything else is not a ruling | fail-closed (and differs from the `task_advance` helper, which tests `purpose` only) |
| `_dispute_review_claims`, `_dispute_fail_verdict`, `_check_newer_formal_outcome` | Claims of the PR (and head); `_dispute_fail_verdict` and the dispute path skip rulings; no kind test | `FAIL`, `FIX` (a `BLOCKED` or `PASS` word is not a disputable FAIL). A newer claim of any version, or a non-int version, refuses | A claim of kind S or X is treated as formal | intentional (words), NOT fail-closed (kind) |
| `_dispute_ruling_claim`, `_replay_arbiter_claim`, `dispute_arbitrate`, `dispute_rule` and its helpers | `purpose` equal to `dispute_ruling` | `RULING`; `BLOCKED` gives `DISPUTE_RULING_WITHHELD` | Refuses (`DISPUTE_RULING_CLAIM_INVALID` and related codes) | fail-closed |
| `_formal_pass_at_repair_head` | Non-ruling claims with `review_kind(claim) == 'formal'`, this executor, an int version; any other claim at the head returns `False` | `PASS` (the one top-version claim, COMPLETED, bound to the head and Task) | Returns `False` | fail-closed |
| `_formal_reviewed_heads` | Claims with no `purpose` and `review_kind` read as `claim.get('review_kind', 'formal') == 'formal'`; events likewise | none (state DISPATCHED or COMPLETED, or any REVIEWER event) | A missing kind is treated as formal even at version 91 or above; a kind that is not `formal` is skipped; a malformed record returns `None` | NOT fail-closed (differs from `review_kind`) |
| `_claude_review_claim_matches` | Non-ruling claims; no kind test | none (it does not read the word) | Treats the claim as matching if it is bound; the PASS is decided elsewhere | NOT fail-closed (word and kind blind, gate only) |
| `_post_caller_verdict` | COMPLETED claims chosen by PR, head, version and Reviewer Task; no kind or `purpose` test | The stored text is posted as it is | Another match is not possible by the unique version rule | NOT fail-closed |
| the repair-count and diagnosis callers of `review_result.diagnosis_findings` | Through `diagnosis_findings` | `FAIL`, `FIX` | Returns `None`, and the caller refuses (`DELEGATE_HIGH_DEBUG_CAUSE_UNVERIFIED`) | intentional, fail-closed |
| `run_task_review_result` and the truncated-FAIL repost command | Through `review_result._claim_for` (F) and `review_transcript.truncated_fail_repost` | Through `review_result` | Refuses | fail-closed |

### 4.6 Comment, transcript and handoff readers

| Function | Kinds accepted | Verdict words accepted | Unrecognised kind or word | Mark |
| --- | --- | --- | --- | --- |
| `task_completion.collect_github_evidence` | Classified by `review_classify`: comments of the Reviewer login; the structured Codex and AGY `PASS` is accepted only when exactly one COMPLETED claim is `formal` by `classify_item_kind`, has the comment version by `classify_item_version`, the Reviewer Task, the head and binding, and a stored verdict of the `PASS` category by `classify_stored_verdict` | Marker word classified at `PLACE_MARKER_STATUS`, status-line word at `PLACE_STATUS_LINE_COMPLETION` (the two must be the same known category), the comment classifier outcome at `PLACE_EVENT_OUTCOME`; only the `PASS` category passes | Any word other than an exact, unedited standard `PASS` is a disposition that cannot accept; an unrecognised line is skipped; a `security`, `ruling` or `unknown` claim (or an `unknown` version or stored word) does not match and is skipped without changing the match of other claims; with no other match completion refuses `FORMAL_REVIEW_MISSING` | migrated |
| `task_completion_part1._newer_claim_pending`, `is_formal_claude_pass` | Classified by `review_classify`: `_newer_claim_pending` counts every claim at the PR and head whose version `classify_item_version` returns (`formal`, `security` or `ruling`); `is_formal_claude_pass` reads no claim | Status-line word classified at `PLACE_STATUS_LINE_COMPLETION` and the marker word at `PLACE_MARKER_STATUS`; only the `PASS` category passes; open states CLAIMED, DISPATCHED, UNKNOWN | A newer open recognised claim blocks an older `PASS`; a claim `review_classify` answers `unknown` for (or a version outside 1 to 9999) is skipped; a status line that does not parse returns `False` | migrated |
| `review_transcript.unposted_verdict`, `truncated_fail_repost`, `select_verdict`, `claim_usage` | Classified by `review_classify` (`formal` or `security` for `unposted_verdict` and `truncated_fail_repost`; `formal`, `security` or Claude `dispute_ruling` for `claim_usage`); `unknown` and invalid versions are refused or skipped | Status line `PASS`, `FIX`, `FAIL`, `BLOCKED` through `_comment_verdict`; `select_verdict` and `truncated_fail_repost` classify the status-line word through `review_classify.classify_verdict_word` (`FAIL` only for the repost) | Refuses with a fixed code (`REPOST_ONLY_FAIL`, `REVIEWER_VERDICT_NOT_EXACT` and others) or returns `None` | migrated |
| `review_repair._failed_event` | Classified by `review_classify`: REVIEWER events in PENDING; only claims that `classify_item_kind` answers `formal` for and `classify_item_version` returns a version for (`security`, `ruling` and `unknown` claims are skipped; the event kind is not read) | Outcome classified by `classify_verdict_word` at `PLACE_EVENT_OUTCOME`: `WORD_FAIL` (`REVIEW_FAIL` from `_comment_verdict`) | A `security`, `ruling` or `unknown` claim (kind or version) is skipped by itself and does not stop a separate recognised `formal` claim on the same head from being returned; a non-FAIL or `unknown` outcome refuses (`REVIEW_FAIL_EVENT_MISSING`) | migrated. Visible change: a `security` claim or an `unknown` claim (an unkinded claim at version 91 or above, a `review_kind` other than `formal` or `security`, or a `review_kind` `str` subclass) was treated as formal on main and now is skipped (refuses `REVIEW_FAIL_EVENT_MISSING` when no other formal claim matches). A claim that is a dictionary subclass was skipped by the reader's old shape check (refused `REVIEW_FAIL_EVENT_MISSING`) and now gives the result the shared classifier gives for the same content as a plain dictionary (returns its packet when formal with a valid version, or skips otherwise); stored records always decode to plain dictionaries, so the case is reachable only from in-process callers and tests. The reader adds no shape check of its own |
| `review_repair._no_code_finding` | Classified by `review_classify`: COMPLETED claims that `classify_item_kind` answers `formal` or `security` for, whose `classify_item_version` equals the packet's review version from `classify_repair_packet_version`; `ruling` items are not counted | none | A claim `review_classify` answers `unknown` for (kind or version) is skipped without changing the match of other claims; a packet version that is `unknown` matches no claim (returns `False`) | migrated. Visible change: a claim that is a dictionary subclass was skipped by the reader's old shape check (result `False`) and now gives the result the shared classifier gives for the same content as a plain dictionary (result `True` or `False` as for that dictionary). Stored records always decode to plain dictionaries, so the case is reachable only from in-process callers and tests. The reader adds no shape check of its own |
| `review_repair._claim_bound_packet` | Classified by `review_classify`: the repair claim's version from `classify_item_version`, compared with the rebuilt packet's review version from `classify_repair_packet_version` | none | A claim whose version is `unknown` refuses `REPAIR_HEAD_ALREADY_CLAIMED` before any comment is read; an `unknown` or differing packet version refuses the same | migrated |
| `review_repair._stale_retry_head_claim` | Classified by `review_classify`: live repair claims of the PR and head with a version `classify_item_version` returns; the one DISPATCHED claim must be older than the newer verdict | none | A claim `review_classify` answers `unknown` for is skipped by itself: it is not returned and does not stop a separate recognised claim of the head from being returned | migrated. Visible change: a claim that is a dictionary subclass was skipped by the reader's old shape check (result `None`) and now gives the result the shared classifier gives for the same content as a plain dictionary (`None` or the claim, as for that dictionary). Stored records always decode to plain dictionaries, so the case is reachable only from in-process callers and tests. The reader adds no shape check of its own |
| `review_repair._record_repair_task` | Classified by `review_classify`: one repair packet (not a claim collection). `is_test_failure_repair_packet` identifies test-failure packets (`version` and `verdict_comment_id` both int `0`), which keep their result from `main`; otherwise `classify_repair_packet_version` supplies the review version (`1` to `9999`) | none | A packet that is not a test-failure packet and for which `classify_repair_packet_version` returns `unknown` (including a non-dict packet, a missing, bool or non-int version, a version outside `1` to `9999`, or version `0` with a non-zero `verdict_comment_id`) refuses `REPAIR_PACKET_INVALID` before `record_pm` and builds no repair-task result | migrated. Visible change: on `main`, a packet with an `unknown` version (such as `0` with a non-zero `verdict_comment_id`, `-1`, `10000`, `True`, `'1'`, `None`, or `False` with `verdict_comment_id` `0`) built a bounded acceptance string from that version (or a remote-test acceptance for `False`) and called `record_pm`, or raised `KeyError`/`AttributeError` on a missing version or non-dict; now every such packet refuses `REPAIR_PACKET_INVALID` and builds no repair-task result. A packet that is a dictionary subclass gives the result the shared classifier gives for the same content as a plain dictionary (the reader adds no shape check of its own); stored records always decode to plain dictionaries, so the case is reachable only from in-process callers and tests |
| `review_repair._review_gate` | Through `review_result.diagnosis_findings` (F) and `review_result.blocking_findings` on the packet text | Writes the constant `FAIL` for each head it counts; reads no stored word | A text with no blocking finding refuses (`REPAIR_NO_BLOCKING_FINDING`); an UNKNOWN count is read as the limit | intentional (diagnosis words), fail-closed |
| `review_repair.withdrawn_findings`, `_withdrawal_in_version` | Dispute entries in the state `RULED` (not claim items) | Ruling outcome `WITHDRAWN` for the same head and review version | A version that is not an int withdraws nothing | fail-closed |
| `start_failure.inherited_rca` | Through `review_result.diagnosis_findings` | `FAIL`, `FIX` | Returns `None` | intentional, fail-closed |
| `dispute_arbiter.collect_claude_ruling`, `parse_ruling`, `parse_codex_ruling`, `select_ruling` | Classified by `review_classify`: `collect_claude_ruling` accepts only a claim that `classify_item_kind` answers `ruling` for, with the version `classify_item_version` returns, and reviewer `claude-reviewer`; the stored claim item it updates is matched the same way. It adds no shape check of its own | Ruling `UPHELD`, `WITHDRAWN` from the ruling text (`parse_ruling`, the words section 3 lists for the ruling comment); writes `RULING` or `BLOCKED`; compares no stored verdict word | A claim `review_classify` answers `unknown` for (kind or version) returns `DISPUTE_RULING_CLAIM_INVALID` before any account, session, transcript or store access; an `unknown` stored item is not matched, which also returns `DISPUTE_RULING_CLAIM_INVALID` and writes nothing | migrated |
| `arbiter_recovery.recover` | Classified by `review_classify` (`ruling` with valid version, matching the pointer); must be UNKNOWN with no native session | none | Refuses (`ARBITER_RECOVERY_CLAIM_INVALID`) | migrated |
| `merge_train_eligibility._review_version`, `_codex_verdict_code` | None of its own; delegates to `task_advance._review_outcomes`, `_claims`, `_merge_pass_claim`, `_completed_codex_pass_claim`, `_verified_posted_verdict_id` | `PASS` only | An exception or a non-int result gives `TRAIN_MEMBER_REVIEW_NOT_PASS`; a Codex `PASS` without a verified posted comment refuses | fail-closed |
| `repair_policy_lineage.review_fail_count` | Two inputs, both classified by `review_classify`: the derived `heads` map its callers build (head to a derived outcome word, from repair claims, not from stored verdicts), where each word is read through `classify_fail_count_outcome`; and a non-empty sequence of review claim items, where the kind is `classify_item_kind`, the version is `classify_item_version` and the stored word is `classify_stored_verdict`. The reader reads no claim `purpose`, `review_kind`, `version` or verdict word itself and compares no word itself | Outcome words `PASS`, `FAIL`, `FAIL_NO_BLOCKING` as `classify_fail_count_outcome` classifies them; claim stored words as `classify_stored_verdict` classifies them | A claim `review_classify` answers `unknown` for (kind, version or word) is skipped by itself: it does not change the result built from other recognised claims and does not stop a recognised claim on the same head from being counted; a head counts at most once. In a `heads` map an outcome `review_classify` answers `unknown` for is skipped too; with no recognised claim or outcome the count is UNKNOWN, and an empty `heads` map counts 0 | migrated. Visible change: an input that is not a `heads` map, including a claim sequence and a claim that is a dictionary subclass, returned UNKNOWN from the old heads-map-only reader and now gives the result the shared classifiers give for that content (for example 1 for a recognised FAIL claim); stored records always decode to plain dictionaries, so the claim-subclass case is reachable only from in-process callers and tests. Visible change: a `heads` map with one recognised FAIL outcome and one `unknown` outcome returned UNKNOWN before and now counts the recognised FAIL. Visible change: a `heads` map that is a dictionary subclass was rejected by the old `type(heads) is not dict` shape check (result UNKNOWN) and now reads as the same content in a plain dictionary; the map is built in process, not decoded from a stored record, so the case is reachable only from in-process callers and tests |
| `start_failure.repair_packet_shape_ok`, `_matches` | A repair packet (not a claim item): the shape check tests that the packet `version` is an int; the match compares the packet `version` with the repair claim's `version` (0 for a test claim) | none | A malformed packet or a mismatch returns `False` | exception, section 12 |

### 4.7 Display and monitoring readers

These read claims only to show or schedule. They never grant authority.

| Function | Kinds accepted | Verdict words | Unrecognised kind or word | Mark |
| --- | --- | --- | --- | --- |
| `chat_tui_status._formal_claim`, `reviewer`, `background_items`, `_reviewer_evidence` | `_formal_claim` is classified by `review_classify`: the last claim whose kind is `formal` or `security` and whose version `classify_item_version` returns; a `ruling` claim is not chosen. `reviewer` and `background_items` show the claim it returns; `_reviewer_evidence` shows the latest item with `_latest` | none read (the text `PASS` shown comes from the completion evidence field `formal_review_state`, not from a claim) | A claim `review_classify` answers `unknown` for (kind or version) is skipped by `_formal_claim` and builds no claim; a claim without a kind at version 91 or above, shown before as a formal claim, now contributes no claim; a recognised kind with an unknown version is skipped too | migrated for `_formal_claim`; NOT fail-closed (display) for the other functions. Visible change: a claim that is a dictionary subclass was skipped by the reader's old shape check (result `None`) and now gives the result the shared classifier gives for the same content as a plain dictionary (the claim, or `None` when no recognised claim remains). Stored records always decode to plain dictionaries, so the case is reachable only from in-process callers and tests |
| `chat_tui_status._repairing` | Classified by `review_classify`: review claims whose kind is `formal` or `security` and whose version `classify_item_version` returns, compared with the repair claim's version from `classify_repair_packet_version` | none | A claim `review_classify` answers `unknown` for (kind or version) is skipped by itself and does not clear the repair claim; a claim without a kind at version 91 or above, counted before as a newer review, no longer clears REPAIRING; an unknown repair version clears nothing | migrated. Visible change: a review claim that is a dictionary subclass was skipped by the reader's old shape check (the repair claim was returned) and now gives the result the shared classifier gives for the same content as a plain dictionary (`None` when newer, the repair claim otherwise). Stored records always decode to plain dictionaries, so the case is reachable only from in-process callers and tests |
| `chat_tui_status._pr_sources`, `detail_extra` | Every claim (reads only `pr`, or dumps the field) | none | Shows all | NOT fail-closed (display) |
| `chat_tui_events._other_events` | Classified by `review_classify`: `ruling` with the version `classify_item_version` returns gives a `DISPUTE` row (its dispute entry is found with that version by `_dispute_entry_state`); `formal` or `security` with such a version gives a `REVIEW` row. It adds no shape check of its own | none | A claim `review_classify` answers `unknown` for (kind or version) gets an `UNKNOWN` row that shows no kind or version; a claim without a kind at version 91 or above, shown before as a `REVIEW` row, is now `UNKNOWN` | migrated |
| `task_status._summary` | Classified by `review_classify`: drops `ruling` items; requires `formal` with valid version on the chosen item | Event outcome classified by `review_classify` (`PLACE_EVENT_OUTCOME`); `REVIEW_FAIL` copied; `PASS` only from the completion evidence `formal_review_state` equal to `ACCEPTED` | A non-dict, `security`, or `unknown` last item or invalid version gives UNKNOWN | migrated |
| `board_check_part2._claims`, `_pr_number` | Every claim, rulings included, last claim's `pr` | none | Skips non-dicts | NOT fail-closed (monitor) |
| `board_check_part3._classify_task` (the `RECORD_REVIEW_RESULT` branch) and its call of `task_advance._review_outcomes` | Classified by `review_classify`: claims at the PR and head that are `formal` or `security` with a version `classify_item_version` returns; `ruling` items are dropped; the highest such version. The call of `task_advance._review_outcomes` is that reader's own row (section 4.3) | Claim state only | A claim `review_classify` answers `unknown` for (kind or version) is skipped and builds no result | migrated |
| `active_pm_inbox._review_claims`, `_review_digest`, `_terminal_bindings`, `_terminal_event_answered`, `_terminal_summary` | Every claim dict, rulings included; an UNKNOWN claim raises a terminal event unless a higher formal claim exists. `_review_digest` takes the claim version from `review_classify.classify_item_version`; a claim it answers `unknown` for hashes the constant `unknown`, never its own version | Claim state only (UNKNOWN, DISPATCHED, COMPLETED) | A ruling claim, or a claim of `unknown` kind or version, in UNKNOWN also raises the event (fail-closed direction) | migrated |
| `active_pm_inbox._higher_formal_claim` | Classified by `review_classify`: the claim needs a known version; another claim counts only when it is `formal` with a known version | none | A claim with an `unknown` version has no higher claim; an `unknown` other claim is skipped | migrated |
| `github_events.poll` | Every claim, rulings included, for `pr` and `head_sha` only | none (Owner comment markers are stored as text) | Treats every kind as a binding | NOT fail-closed (binding only) |
| `lineage_counts._empty_successor` | The field must be absent, `None` or an empty list | none | Any content makes the Task not empty | fail-closed |

## 5. Result: readers by what they do with the Task's words

The same table in short form, for the review described in the Task: which
readers decide on which word.

- Decide a merge or acceptance and accept only `PASS`: `_merge_pass_claim`,
  `_completed_codex_pass_claim`, `task_completion.collect_github_evidence`,
  `_formal_pass_at_repair_head`, `_settle_candidate`, `is_formal_claude_pass`.
- Decide that a verdict is a FAIL and read `FAIL` and `FIX` (and not
  `BLOCKED`): the diagnosis readers and the dispute readers (section 8).
- Decide that a security verdict is not a pass and read `FIX`, `FAIL`,
  `BLOCKED`: the merge security readers (section 8).
- Read `PASS`, `FIX`, `FAIL`, `BLOCKED` as a closed set and refuse any other
  word: the Reviewer reply parsers, `task_store._validate`,
  `_completed_claim_result`.
- No reader in the read list was found that treats an unrecognised kind or
  word as a pass. The handling words used in section 4 are refuses, skips,
  treats as formal, and UNKNOWN. "Treats as formal" is the only handling that
  is not fail-closed. It applies to an unrecognised kind and, in
  `review_result.review_kind`, to an unrecognised or ruling `purpose` on an
  unkinded claim below version 91 (section 7). UNKNOWN as a claim about
  modules outside the read list (section 10).

## 6. Writers and validators that are not readers

These hit one of the searches but do not read an existing item for a decision.
They create or validate the stored shape.

| File and function | Why it is not a reader |
| --- | --- |
| `review_dispatch.dispatch_review` (the new CLAIMED claim, the COMPLETED update, the UNKNOWN update) | Writes the claim and its `review_result` verdict word. Its reads are rows in section 4.2 |
| `review_dispatch._dispatch_codex`, `_dispatch_agy`, `_write_refusal_receipt`, `read_refusal_receipt`, `mark_refusal_rerun` | Run a Reviewer or keep a refusal receipt; they carry the claim but make no kind or word decision |
| `review_result.record_review_result` (the event it writes) | Writes `REVIEWER` events with `review_kind` `formal` |
| `task_advance._ensure_completed_codex_posted` | Posts the stored text and returns the comment ID; it reads only the stored `review_text`, makes no kind or word decision. (`_record_completed_codex_result` is a reader: row in section 4.3) |
| `task_completion_part1.review_dispatch_blocked` | Builds a no-launch receipt with `BLOCKED`; the receipt vocabulary is in section 9 |
| `lineage_counts.lineage_counts` | The `'FAIL'` it stores per head is a constant it writes for every review repair claim; it reads repair claims, not verdicts |
| `dispute_arbiter` constants `_RULING_OUTCOMES`, `_RULING_ACTORS` | Words for the ruling parser (section 4.6) |

## 7. Readers that are not fail-closed

Each of these treats an unrecognised kind or word in a way that is not a
refusal. The right-hand column gives the current exposure as read from the
code.

| Reader | Behaviour | Exposure |
| --- | --- | --- |
| `task_advance._head_review_claim`, `decide`, `_pre_review_action`, `_pr_number`, `_blocked_fallback_reviewer`, the `RUN_TASK_COMPLETE` and `REVIEWER_ATTENTION` steps | Drops rulings by `purpose` only. Treats S and X as formal and picks the highest version | Latent. No writer creates an S claim today (`dispatch_review` and `record_review_result` refuse non-formal kinds; `task_store.create` and the claim transition check refuse S). An unkinded claim at version 91 or above would be picked as formal |
| `review_result.review_kind` | Ignores `purpose`. A ruling claim or a claim with an unrecognised `purpose` value, with no `review_kind` key and a version below 91 (or a non-int version), is returned as `formal` | `task_store._validate` limits a stored `purpose` to `dispute_ruling`, so an unrecognised `purpose` value cannot be written today; a ruling claim carries no `review_kind`. Callers that use `review_kind` alone for F (`_merge_pass_claim`, `_review_outcomes`, `_completed_codex_claim`, `_completed_codex_pass_claim`, `_claim_for`) have no `purpose` test in that check; some are reached only after a caller drops rulings. A ruling claim counts as formal in the `_merge_pass_claim` newer-claim veto (section 4.3). UNKNOWN: whether a ruling claim can reach each of those callers |
| `task_advance._record_completed_codex_result` | No kind or `purpose` test of its own; relies on its caller (`_head_record_claim`, `_completed_codex_claim`) | Words are fail-closed through `_completed_claim_result`. A kind or `purpose` guard exists only in the caller |
| `task_advance._claims` | A missing or malformed field becomes an empty list, which `decide` reads as "no review yet" | `task_store._validate` rejects a malformed field on write; a hand-edited record is the only way in |
| `task_advance._merged_review_target` | No kind test. A claim counts if a REVIEWER event with its version and `REVIEW_PASS` exists | Safe by construction: those events come from formal claims only |
| `task_submission_cli._formal_reviewed_heads` and `active_pm_inbox._higher_formal_claim` | `.get('review_kind', 'formal')`: a missing kind is formal even at version 91 or above, and the classifier `review_result.review_kind` would return `None` there. An unrecognised kind value is skipped | Counting only (repair-limit evidence and terminal events). Differs from `review_kind` on one input class: an unkinded claim at version 91 or above |
| `task_submission_cli._dispute_fail_verdict`, `_check_newer_formal_outcome`, `_dispute_review_claims` | Rulings excluded; S and X treated as formal | Latent, as above; the word set (`FAIL`, `FIX`) is intentional |
| `task_submission_cli._claude_review_claim_matches`, `_post_caller_verdict` | No kind test; the first does not read the verdict word | Gate and replay helpers; acceptance is decided by the comment classifier |
| `review_repair._failed_event`, `_no_code_finding` | Rulings excluded; S and X treated as formal; the event's `review_kind` is not read | Latent, as above. A `FAIL` outcome is still required |
| `review_dispatch._match_posted`, `_receipt_identity` | `purpose` is compared with `dispute_ruling`; any other `purpose` value is treated as a formal verdict | A future `purpose` value would take the verdict path |
| `review_dispatch._replays_bound_verdict` | Any kind and any word counts as a bound verdict | Replay only. It cannot create a claim, a Reviewer D6 or a session |
| `review_dispatch._review_return` | Passes the stored verdict word through unchanged | The store accepts only the four words on write |
| `task_status._summary`, `chat_tui_status` readers, `chat_tui_events._other_events`, `board_check_part2`, `board_check_part3._classify_task`, `github_events.poll` | Display, monitor and binding code; S and X are treated as formal, or every claim counts | No authority. A wrong label is possible, a wrong merge is not |

## 8. Intentional differences (recorded in #2680 revision 2)

The Task states these as the differences #2680 revision 2 recorded. This file
did not re-read #2680; it marks them as the Task names them and found the code
agrees.

| Area | Words | Where in the code |
| --- | --- | --- |
| Diagnosis (High Debug cause check) | `FAIL`, `FIX` (not `BLOCKED`, not `PASS`) | `review_result.diagnosis_review_body`, `diagnosis_findings`, `_comment_result_text`; `task_store._valid_review_comment_result`; the callers in `start_failure.inherited_rca` and `task_submission_cli` |
| Dispute (a finding of a recorded FAIL) | `FAIL`, `FIX` (not `BLOCKED`, not `PASS`) | `task_submission_cli._dispute_fail_verdict`, `_check_newer_formal_outcome` |
| Merge security not-pass | `FIX`, `FAIL`, `BLOCKED` (a `PASS` continues; another word is UNKNOWN) | `task_advance._merge_security_claim`, `_security_comment_code` |

Words that differ between readers and are not recorded as intentional (listed
so a reviewer sees them, not as a finding):

- `review_result._VERDICT_VERSION_HEAD` allows `BLOCKED` on the status line;
  `task_completion._VERDICT_STATUS` and the marker regex do not.
- `_comment_verdict` turns a bound `BLOCKED` status line into `REVIEW_FAIL`;
  `REVIEW_BLOCKED` arises only when a Reviewer session ended and no verdict
  comment exists.

## 9. Verdict-token literal hits that are not readers

### 9.1 Modules that never read a review verdict (listed together)

Found by the search for the quoted or bare words `PASS`, `FAIL`, `FIX`,
`BLOCKED` over the read list. None of these modules reads a review dispatch
claim, a REVIEWER event or a stored review verdict; the word is a state or
status of something else. No per-function row is kept.

| Module | What the word is |
| --- | --- |
| `opencode_foreground_host`, `opencode_result_delivery`, `opencode_result_receipt`, `opencode_worker` | OpenCode Worker result receipt verdicts `SUCCESS`, `FAILED`, `BLOCKED`, `UNKNOWN` and a Worker result status `BLOCKED` |
| `task_verification` | The `VerificationStatus` enumeration (`PASS`, `FAIL`, and others) of acceptance verification against the pinned contract |
| `task_brief` | Task state tuples (`BLOCKED`, `FAILED`, `UNAVAILABLE`, and others) and a label text |
| `task_review_part2` | A `status` value `BLOCKED` in a refusal result |
| `start_failure` (its `BLOCKED` hits) | The Developer state `BLOCKED`. Its review use is the delegated row `inherited_rca` in section 4.6; its repair packet readers are exceptions (section 4.6 and section 12) |
| `board_check_part3` (its `BLOCKED` hits) | The board classification `BLOCKED` and the Task state test `RUNNING` or `BLOCKED` |
| `active_pm_inbox` (its `BLOCKED` hits) | The terminal Developer state tuple and an inbox entry kind `BLOCKED`. Its review use is in section 4.7 |
| `chat_tui_status` (its token hits) | Stage labels `BLOCKED`, `UNAVAILABLE`, `FAILED` and display strings that contain `PASS`; the strings are written, never parsed |
| `review_transcript` (its `BLOCKED` hit in the session state helper) | Session state `BLOCKED` of a Reviewer session (waiting on a tool approval), not a verdict. Its review use is in section 4.6 |
| `task_completion` (the `_REVIEW_VERDICTS` set) | `PASS`, `FAIL`, `BLOCKED` of the review dispatch receipt (see 9.2) |
| `merge_train_eligibility` (its `purpose` hit) | The English phrase "on purpose" in a comment; not a claim key. Its review reads are the delegated row in section 4.6 |
| `lineage_counts` (its `review_dispatch_claim` hit) | A name in the tuple of fields that must be empty for an empty successor Task (section 4.7) |

### 9.2 Other review vocabularies (not claim items)

These are verdict words of the review exchange, review handoff and dispatch
receipt records, and of the authorization ledger. They are separate records
from `review_dispatch_claim`. They carry no `review_kind`. Each closes its set
and refuses another word.

| File and function | Words | Unrecognised word |
| --- | --- | --- |
| `task_completion_part1.validate_review_dispatch_receipt` | Receipt `verdict`, `security`, `functional`: `PASS`, `FAIL`, `BLOCKED` (`_REVIEW_VERDICTS`); `execution_status` values | Refuses (`REVIEW_RECEIPT_BINDING_MISMATCH`, `REVIEW_RECEIPT_INVALID`) |
| `task_completion_part1.review_handoff_record`, `review_return_decision_allowed` | `PASS`, `FAIL`, `BLOCKED` | The record gives `WAIT_FOR_REVIEWER` for any word that is not `PASS` or `FAIL`; the decision check returns `False` for an unknown word |
| `review_handoff` (the receipt class and its builder) | `PASS`, `FAIL`, `BLOCKED` for `verdict`; `APPROVE`, `CHANGES_REQUIRED`, `BLOCKED` for `security` and `functional` | Refuses (`REVIEW_HANDOFF_RECEIPT_INVALID`); an invalid verdict is downgraded to `BLOCKED` |
| `review_exchange.validate_report` and `_decision_projection` | `APPROVE`, `CHANGES_REQUIRED`, `BLOCKED` | Refuses (`EXCHANGE_VERDICT_INVALID`) |
| `task_review` (the verdict parser) | `APPROVE`, `CHANGES_REQUIRED`, `BLOCKED` | Refuses (`REVIEW_VERDICT_INVALID`) |
| `authorization_ledger.finalize_notification`, `finish_notification_turn` | Column `review_status`: `APPROVE`, `CHANGES_REQUIRED`, `BLOCKED` | Refuses (`NOT_ALLOWED`) |
| `repair_policy_lineage.review_fail_count` | See section 4.6 (it reads a derived map; migrated onto `review_classify`, no longer in the section 11 baseline) | UNKNOWN |

### 9.3 Token hits in reader modules that are not review verdicts

The large reader modules also use the four words for other records. These are
not review verdicts and no row is kept for them; the search that finds them is
the `\bPASS\b`, `\bFAIL\b` and `\bBLOCKED\b` search of section 2.

| Module | Non-review use of the words |
| --- | --- |
| `task_advance` | Result of the PR re-check after creation (`PASS`, or `FAIL:<field>`); remote-test receipt `result` (`PASS`, `FAIL`, `TIMEOUT`, `SHA_MISMATCH`) and the derived remote status; the unittest log line `FAIL:` and `ERROR:` regexes; the carry-check map; the Developer and repair states `BLOCKED`, `UNAVAILABLE`, `OUTPUT_REJECTED`; the Mac check after a review `PASS` (it routes on the check, not on the verdict) |
| `task_submission_cli` | Quota observation status `FAIL` and `PASS`; connection probe results; the ENV-2 registry `PASS` marker; Developer and execution state `BLOCKED` of Claude and AGY runs; the AGY reply that starts with `BLOCKED`; the review handoff receipt `verdict` of a dispatched review exchange (section 9.2); the prompt text that tells a Reviewer which words to write |
| `task_store` | Worker observation statuses (`PASS`, `FAIL`, `UNKNOWN`); remote-test receipt `result`; High Debug final statuses; dispatch audit `decision` (`ALLOWED`, `BLOCKED`); Developer state `BLOCKED`; the dispute ruling blocks of section 4.4 |
| `task_completion_part1` | The review dispatch receipt and handoff words of section 9.2 |
| `task_completion` | `_REVIEW_VERDICTS` (section 9.2) and the comment regexes (section 4.6) |
| `task_status` | The Task state map (`BLOCKED`) and the claim-state label `PASS` derived from accepted completion evidence (section 4.7) |
| `review_repair` | EC2 remote-test receipt `FAIL`; High Debug status `BLOCKED`; the manual retry states `BLOCKED`, `UNAVAILABLE`, `OUTPUT_REJECTED` |
| `review_dispatch` | The remote-test status `FAIL` and `NOT_EXECUTED` in a test-gate check; the claim word handling of section 4.2 |
| `review_transcript` | The Reviewer session state `BLOCKED` (section 9.1) |
| `merge_train_eligibility` | The EC2 remote-test receipt status `PASS` required for a train member |
| `chat_tui_status` | Stage labels and display strings (section 9.1) |
| `lineage_counts` | The constant `FAIL` written per head (section 6) |
| `dispute_arbiter` | The stored `BLOCKED` of a withheld ruling (section 4.6) |

## 10. Limits

- Only this file changed. Code references name a file and a function and use
  no line anchors (the check (docs) refuses them).
- Modules outside the read list were not opened, so any hit there is
  unclassified:
  - `chat_tui` has one `purpose` hit.
  - `external_write_consent_store` and `skill_gate` match `ruling` in text
    that is about other rulings.
  - Verdict-token hits exist in many other modules that the search listed by
    name only (for example `doctor`, `worker_availability`, `high_debug`,
    `remote_test_part1`, `remote_test_part2`, `github_check_gate`,
    `task_completion_part2`, `task_lifecycle`, `board_check`). Their use was not
    read. If the Owner wants them classified, the read list needs those files.
- The `intentional` marks in section 8 come from the Task text. #2680 itself
  was not read (no network).
- Call-site limits (for example a caller that passes only formal kinds) are
  named where they change a result. A caller not named was not traced.
- No test was run, so no row is checked at run time. UNKNOWN: whether every
  call path to a "latent" reader in section 7 is unreachable for a security
  claim in practice; the reading shows no writer that creates one.

## 11. Guard baseline: readers not yet migrated

The guard test `tools/llmtool/tests/test_review_classify_guard_2680.py` parses
every module of this file's scope (all 34 module names listed in section 2)
and finds every function that reads a
claim's purpose, kind or version, or a verdict token, directly. A function
found that is not in the table below and is not an exception in section 12
fails the test. A row whose function the test no longer finds fails it too.

What the test counts as a direct read (one AST node each):

- the key `purpose` or `review_kind` read as `x['k']`, `x.get('k')` or
  `'k' in x`;
- the key `version` read the same way, whatever the value is compared with
  afterwards (a claim version compared with another version is a read, not
  only a comparison with the boundary);
- the key `verdict` read the same way, also when the word is assigned to a
  variable first (`status = reply.get('verdict')`) and compared later. No
  variable name is exempt: a claim's `review_result` assigned to a variable
  named `receipt` and read there is found like any other read. A function that
  reads the key `verdict` of another vocabulary (the review dispatch receipt or
  the review handoff receipt, section 9.2) has a row in section 12;
- a comparison (`==`, `!=`, `in`, `not in`) with the plain word `PASS`, `FIX`,
  `FAIL` or `BLOCKED`, alone or inside a literal tuple, list or set, when the
  other operand reads a verdict: it holds a name, an attribute or a constant
  mapping key that contains `verdict` or `outcome` (`outcome == 'FAIL'`), a
  regular expression group call (`match.group(2) == 'PASS'`), or a variable the
  same function assigned from a regular expression group call. A literal
  collection that also holds another word (`('PASS', 'FAIL', 'TIMEOUT')`,
  `('RUNNING', 'BLOCKED')`) is another vocabulary and is not read;
- a comparison with the string `formal`, `security` or `dispute_ruling`;
- a comparison with the version boundary: the integer 90 or 91, or the names
  `_SECURITY_VERSION_MIN`, `_FIRST_SECURITY_VERSION` and
  `FORMAL_REVIEW_MAX_VERSION`;
- a comparison with the string `REVIEW_PASS`, `REVIEW_FAIL`,
  `REVIEW_BLOCKED`, `RULING` or `UPHELD`.

A write (a dict literal, a keyword argument, an item assignment), a
comparison with a module constant, and a comparison with a module-level set of
words are not reads. Limit of the test, not a licence: a plain word compared
with a name that carries none of the marks above (`state == 'BLOCKED'`,
`receipt.get('result') == 'PASS'`) is not found, because `PASS`, `FAIL` and
`BLOCKED` are also remote-test, observation and Task state words; nor is a word
that reaches a comparison through a function argument or an attribute read by
`getattr`. Readers the test cannot find stay listed in section 4 and section
7.

The table is the unmigrated readers at the time the guard merged. Every row has
a function the test found at the time of writing, found by reading the code and
not by a run: UNKNOWN until the PM runs the test. The last column names the
section 4 row that covers the function, or `none` where section 4 does not
name it (the test found it; this table is then the first record of it).

The table may only shrink. The test keeps the merge-time list as
`MERGE_TIME_BASELINE` and compares both the baseline and this table with it, so
a reader added to the baseline and to this table together still fails.

Every merge-time entry is in exactly one of three recorded states: still in
the baseline (a row here), migrated (`MIGRATED` in the test), or reclassified
as another vocabulary (`RECLASSIFIED` in the test, and a row in section 12).
The baseline, the migrated entries and the reclassified entries together equal
the merge-time list; an exception that is on the merge-time list is allowed
only if it is reclassified.

To remove a row when a slice migrates a reader onto `review_classify`: make the
reader stop reading directly, then in the same change add its entry to
`MIGRATED` in the test and delete its row here. A row leaves as reclassified
only by an Advisor ruling recorded on #2680 that the reader reads no stored
verdict and no claim's kind: in the same change add its entry to
`RECLASSIFIED` and `EXCEPTIONS` in the test, delete its row here and add its
row to section 12. Never edit `MERGE_TIME_BASELINE`, and never add a row to
pass the test. A new reader does not get a row here: it classifies through
`review_classify`, or, when it reads another vocabulary, it gets an exception
in section 12.

| Module | Function | Section 4 row |
| --- | --- | --- |
| `review_dispatch` | `_parse_agy_review` | 4.2 `_parse_agy_review` (the test finds the read of the key `verdict` into `status`) |
| `review_dispatch` | `_parse_codex_review_inner` | 4.2 `_parse_codex_review_inner`, `_parse_codex_review` |
| `review_dispatch` | `_preflight` | 4.2 `_preflight` |
| `review_dispatch` | `_receipt_identity` | 4.2 `_match_posted`, `_receipt_identity` |
| `review_dispatch` | `_refusal_receipt_path` | none (section 6 lists the refusal receipt helpers as carrying the claim without a kind or word decision; the test finds the read of the claim `version`) |
| `review_dispatch` | `_refuse_version_used` | 4.2 `_refuse_version_used` |
| `review_dispatch` | `dispatch_arbiter` | 4.2 `dispatch_arbiter` |
| `review_dispatch` | `dispatch_review` | 4.2 `dispatch_review` |
| `review_dispatch` | `mark_refusal_rerun` | none (section 6 lists it as carrying the claim; the test finds the read of the claim `version`) |
| `review_dispatch` | `read_refusal_receipt` | none (section 6 lists it as carrying the claim; the test finds the read of the claim `version`) |
| `review_repair` | `_review_gate` | 4.6 `review_repair._review_gate` |
| `review_repair` | `repair_review` | none (not named in section 4; it reads the packet and claim `version` to number a repair claim) |
| `review_result` | `review_kind` | 4.1 `review_kind` |
| `start_failure` | `inherited_rca` | 4.6 `start_failure.inherited_rca` (the test finds the packet `version` it passes as an argument to `review_result.diagnosis_findings`; it moves with the `review_result` work) |
| `task_advance` | `_ack_reviewer_events` | 4.3 `_ack_reviewer_events` |
| `task_advance` | `_advance_step` | none (4.3 names the `RUN_TASK_COMPLETE` and `REVIEWER_ATTENTION` steps of `advance`; the test finds the reads of `REVIEW_BLOCKED` in `_advance_step`) |
| `task_advance` | `_claim_version` | none (not named in section 4; it reads the claim `version`) |
| `task_advance` | `_claim_version_comments` | 4.3 `_verified_posted_verdict_id`, `_claim_version_comments`, `_verdict_text_version` |
| `task_advance` | `_completed_codex_claim` | 4.3 `_completed_codex_claim`, `_completed_codex_pass_claim` |
| `task_advance` | `_completed_codex_pass_claim` | 4.3 `_completed_codex_claim`, `_completed_codex_pass_claim` |
| `task_advance` | `_completed_result_unrecordable` | none (not named in section 4) |
| `task_advance` | `_events_for_claim` | 4.3 `_events_for_claim` |
| `task_advance` | `_formal_claim_on` | 4.3 `_formal_claim_on` |
| `task_advance` | `_head_review_claim` | 4.3 `_head_review_claim` (the test finds the read of the claim `version` that picks the highest version) |
| `task_advance` | `_is_ruling_comment` | 4.3 `_is_ruling_comment` |
| `task_advance` | `_merge_pass_claim` | 4.3 `_merge_pass_claim` |
| `task_advance` | `_merge_security_claim` | 4.3 `_merge_security_claim` |
| `task_advance` | `_merged_review_target` | 4.3 `_merged_review_target` |
| `task_advance` | `_named_next_review_dispatch` | none (not named in section 4) |
| `task_advance` | `_record_completed_codex_result` | 4.3 `_record_completed_codex_result` |
| `task_advance` | `_review_blocked_replaced` | 4.3 `_review_pass_bound`, `_review_blocked_replaced`, `_review_fail_repaired` |
| `task_advance` | `_review_event_claim` | 4.3 `_review_event_claim` |
| `task_advance` | `_review_event_claim.matches` | 4.3 `_review_event_claim` (the nested function `matches` reads the claim `version`) |
| `task_advance` | `_review_event_id` | none (not named in section 4; it hashes the claim `version` into the event ID) |
| `task_advance` | `_review_fail_repaired` | 4.3 `_review_pass_bound`, `_review_blocked_replaced`, `_review_fail_repaired` |
| `task_advance` | `_review_outcomes` | 4.3 `_review_outcomes` |
| `task_advance` | `_review_pass_bound` | 4.3 `_review_pass_bound`, `_review_blocked_replaced`, `_review_fail_repaired` |
| `task_advance` | `_review_refusal_rerun` | 4.3 `_review_refusal_rerun`, `_reviewer_process_live`, `_review_verdict_absent`, `_may_be_review_verdict` |
| `task_advance` | `_review_verdict_absent` | 4.3 `_review_refusal_rerun`, `_reviewer_process_live`, `_review_verdict_absent`, `_may_be_review_verdict` |
| `task_advance` | `_security_comment_code` | 4.3 `_security_comment_code` |
| `task_advance` | `_stop_for_unrecordable` | none (not named in section 4; it reads the claim `version` for the named next dispatch) |
| `task_advance` | `_unknown_claim_next_dispatch` | none (not named in section 4) |
| `task_advance` | `_verdict_post_wait_result` | none (not named in section 4; it reads the claim `version` into a wait result) |
| `task_advance` | `decide` | 4.3 `decide` |
| `task_store` | `TaskStore._update_record` | 4.4 `_update`, `compare_and_update` (the transition block) |
| `task_store` | `TaskStore.create` | 4.4 `create` |
| `task_store` | `TaskStore.record_completion_event` | 4.4 `record_completion_event` |
| `task_store` | `_arbiter_claim_transition_matches` | 4.4 `_arbiter_claim_transition_matches` |
| `task_store` | `_matching_arbiter_claims` | 4.4 `_matching_arbiter_claims` |
| `task_store` | `_review_comment_result_changes` | 4.4 `_review_comment_result_transition`, `_review_comment_result_changes` |
| `task_store` | `_review_comment_result_transition` | 4.4 `_review_comment_result_transition`, `_review_comment_result_changes` |
| `task_store` | `_valid_arbitrate_ruling_binding` | 4.4 `_valid_arbitrate_ruling_binding` |
| `task_store` | `_valid_review_comment_result` | 4.4 `_valid_review_comment_result` |
| `task_store` | `_validate` | 4.4 `_validate` |
| `task_store` | `_validate_completion_events` | 4.4 `_validate_completion_events` |
| `task_store` | `_validate_review_disputes` | none (not named in section 4; it reads the arbiter claim `version`) |
| `task_submission_cli` | `_arbitrate_step_12` | 4.5 `dispute_arbitrate` and its helpers |
| `task_submission_cli` | `_check_newer_formal_outcome` | 4.5 `_check_newer_formal_outcome` |
| `task_submission_cli` | `_dispute_append` | none (not named in section 4; it reads the claim `version` into a new dispute entry) |
| `task_submission_cli` | `_dispute_fail_verdict` | 4.5 `_dispute_fail_verdict` |
| `task_submission_cli` | `_dispute_rule_verified` | 4.5 `dispute_rule` and its helpers |
| `task_submission_cli` | `_dispute_ruling_claim` | 4.5 `_dispute_ruling_claim` |
| `task_submission_cli` | `_formal_pass_at_repair_head` | 4.5 `_formal_pass_at_repair_head` |
| `task_submission_cli` | `_formal_reviewed_heads` | 4.5 `_formal_reviewed_heads` |
| `task_submission_cli` | `_is_ruling_claim` | 4.5 `_is_ruling_claim` |
| `task_submission_cli` | `_post_caller_verdict` | 4.5 `_post_caller_verdict` |
| `task_submission_cli` | `_replay_arbiter_claim` | 4.5 `_replay_arbiter_claim` |
| `task_submission_cli` | `_repost_truncated_fail` | 4.5 `run_task_review_result` and the truncated-FAIL repost command |
| `task_submission_cli` | `_ruling_check` | 4.5 `dispute_arbitrate` and its helpers |
| `task_submission_cli` | `_validate_repair_packet` | none (not named in section 4; it checks the packet `version` is an int) |
| `task_submission_cli` | `dispute_arbitrate` | 4.5 `dispute_arbitrate` |

Readers named in section 4 that this table does not list are not found by the
test (for example `task_advance._non_ruling_claims`, which reads no key or word
of its own and calls `_is_ruling_claim`). They are not migrated either, unless
their section 4 row says so (`task_advance._non_ruling_claims` is migrated with
`_is_ruling_claim`, section 4.3); section 4 and section 7 stay the record for
them.

## 12. Guard exceptions

An exception to the guard needs all four of: a reason, a location, a test and
a revisit condition. The test checks that every cell below is filled, that the
location names a section of this file, that the test cell names a test of the
guard, and that the rows equal the function exceptions in the test file.

No module is exempt as a whole: the test scans all 34 modules of this file's
scope. Six of the former whole-module exemptions (`authorization_ledger`,
`opencode_foreground_host`, `opencode_worker`, `review_exchange`, `task_brief`,
`task_verification`) are scanned and the test finds nothing in them, so they
need no row. Eight other modules hold eighteen functions that read another
vocabulary by the key `verdict`, a plain verdict word or the key `version`.
Each of those is an exception below, narrowly: a new function in the same
module that reads a claim item or a verdict fails the test. No variable name
exempts a read: the review dispatch receipt and review handoff receipt readers
below are rows here because their variable is named `receipt`, not because of
the name.

Two of the eighteen were on the merge-time baseline of section 11 and are
reclassified as another vocabulary by an Advisor ruling recorded on #2680
(`RECLASSIFIED` in the test): `start_failure.repair_packet_shape_ok` and
`start_failure._matches`. A merge-time entry is an exception only in that
third state; an addition to it needs an Advisor ruling recorded on #2680.
`start_failure.inherited_rca` is not reclassified: it stays in the baseline and
moves with the `review_result` work. `repair_policy_lineage.review_fail_count`
(#2793 moved it from `repair_policy`) is migrated: it classifies through
`review_classify`, its section 11 row is deleted, and it is listed in `MIGRATED`
in the test; it is not an exception.

| Module | Function | Reason | Location | Test | Revisit when |
| --- | --- | --- | --- | --- | --- |
| `opencode_result_delivery` | `_locked` | Reads the key `verdict` of the persisted OpenCode Worker result receipt (`SUCCESS`, `FAILED`, `BLOCKED`, `UNKNOWN`), not of a claim | section 9.1 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `opencode_result_receipt` | `_validate_store_payload` | Checks the key `verdict` of each stored OpenCode Worker result receipt against that vocabulary | section 9.1 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `opencode_result_receipt` | `reserve_host_launch._reserve` | Reads the key `verdict` of an existing OpenCode Worker result receipt to refuse a duplicate launch | section 9.1 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `opencode_result_receipt` | `record_host_receipt._record` | Reads the key `verdict` of an existing OpenCode Worker result receipt so a terminal receipt is never overwritten | section 9.1 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `opencode_result_receipt` | `record_preflight_receipt._record` | Reads the key `verdict` of an existing OpenCode Worker result receipt so a reservation is never replaced | section 9.1 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `review_handoff` | `ReviewHandoffReceipt.__post_init__` | Compares the attribute `verdict` of the review handoff receipt with `PASS`, `FAIL` and `BLOCKED` to check it against the security, functional and execution status fields; a separate record with no `review_kind` | section 9.2 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `review_handoff` | `_dispatch_review_handoff` | Reads the key `verdict` of the raw review handoff result (`PASS`, `FAIL`, `BLOCKED` of a handoff record), a separate record with no `review_kind` | section 9.2 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `review_handoff` | `task_completion_adapter.adapt` | Reads the key `verdict` of the raw review handoff result to attach its findings, a separate record with no `review_kind` | section 9.2 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `task_review` | `run_review` | Reads `route['version']`, the version of a Reviewer route registry entry, not a claim version | section 9.2 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `task_completion_part1` | `review_handoff_record` | Reads the key `verdict` of the review dispatch receipt (`PASS`, `FAIL`, `BLOCKED`) to choose the next PM step, a separate record with no `review_kind` | section 9.2 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `task_completion_part1` | `review_repair_intent` | Reads the key `verdict` of the review dispatch receipt to bind the one allowed repair to a receipt `FAIL`, a separate record with no `review_kind` | section 9.2 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `task_completion_part1` | `review_return_decision_allowed` | Compares a review dispatch receipt verdict passed in as an argument with `PASS`, `FAIL` and `BLOCKED` to list the allowed PM decisions, a separate record with no `review_kind` | section 9.2 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `task_completion_part1` | `review_return_record` | Reads the key `verdict` of the review dispatch receipt to check the PM decision of a returned receipt, a separate record with no `review_kind` | section 9.2 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `task_completion_part1` | `validate_review_dispatch_receipt` | Checks the key `verdict` of the review dispatch receipt against `_REVIEW_VERDICTS` and the security and functional fields, a separate record with no `review_kind` | section 9.2 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `task_review_part2` | `HostServices.__post_init__` | Validates the key set of a Reviewer route and reads `route['version']`, a route version, not a claim version | section 9.1 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `task_submission_cli` | `_resume_review_result_return` | Reads the key `verdict` of the review handoff receipt to choose the exit code and to report a returned review exchange, a separate record with no `review_kind` | section 9.2 | `test_no_new_reader_and_no_stale_baseline_entry` | The function reads a `review_dispatch_claim` item, a REVIEWER event or a stored review verdict |
| `start_failure` | `repair_packet_shape_ok` | Another vocabulary by the version key (reclassified, Advisor ruling on #2680): checks that the `version` key of a repair packet is an int; a repair packet, not a claim item, and no kind or verdict word | section 4.6 | `test_reclassified_readers_are_the_ruled_three` | A repair packet carries a kind or a verdict word |
| `start_failure` | `_matches` | Another vocabulary by the version key (reclassified, Advisor ruling on #2680): compares the `version` key of a repair packet with the repair claim's `version` (0 for a test claim) to bind the packet to the claim; no kind or verdict word | section 4.6 | `test_reclassified_readers_are_the_ruled_three` | A repair packet carries a kind or a verdict word |
