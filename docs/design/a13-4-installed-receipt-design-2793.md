# A13.4 Installed-Copy Card Pin and Receipt (#2793)

Status: design note for piece-cutting. Docs only; it changes no code and no other page.
Source inspection basis: Task source SHA `de163dd8bea25321f60002274f78aedb832b3d0a`; tracking #2793.
Related: [A13.4 Own-Checkout Needs](a13-4-own-checkout-needs-2793.md) (its piece 4 is cut here), [A13.4 Installed-Mode Freshness Gate](a13-4-installed-freshness.md).

Words: a **pin** is the `DISPATCH_PIN` row written before a Developer run; a **receipt** is the `CONTROLLER_DELIVERED` row written after it. Both are lines of `<HOME>/.local/state/llmtool/skill-ledger.jsonl`. "Checkout" is a source checkout of llmtool; "package" is an installed copy.

## 1. The answers in short

| Question | Answer |
| --- | --- |
| Form of the record | The same rows as today, with `package_version` and `package_digest` in the place of `base_commit`. Same `entry_type`, same `schema_version`. |
| Which form is a row? | Decided by which keys it has, in one function. Both forms in one row, half a form, or no form is invalid and refuses. |
| Records that exist already | Never rewritten; read as today, with the same result. |
| Second run of the same Task after an update | Refused before launch with `CARD_PACKAGE_CHANGED`. A new Task, or the same package put back, goes on. |
| Repair after an update | A repair is a new Task with its own pin, so it pins the new package and runs. |
| Update while a run is going | No receipt is written; `task complete` then refuses with the present `SKILL_DELIVERY_RECEIPT_MISSING`. |
| Move between checkout and package | A Task with a receipt still passes the card gate on either side. A new start of a Task pinned on the other side is refused with `CARD_SOURCE_CHANGED`. |
| Missing, changed or doubtful package | Refused with a fixed code; no pin or receipt is written. |

## 2. Who writes and reads the pin and the receipt today

Found by a search of `tools/`, `scripts/` and `.github/` for the ledger functions, row types, field names and refusal codes. "Commit" says what the place takes for granted about a commit.

### 2.1 `skill_ledger.py`

| Function | What it does | Commit |
| --- | --- | --- |
| `pin_dispatch()` | Writes the pin, or returns the first pin of the same Task, run and route. | Reads `main` from GitHub through `read_card_main_sha()`; needs 40 hex characters; stores and returns `base_commit` as lower-case text. |
| `_find_pin()` | Finds the first pin for a Task, run and route. Every reader below uses it. | `base_commit` must be text of 40 lower-case hex characters, else `PIN_INVALID`. |
| `record_card_delivery()` | The only writer of receipts in use. Builds the cards again from the pin and compares the prefix digest. | Uses `pin['base_commit']`; reads the cards from Git at it; the commit must be on `refs/remotes/origin/main`; the built `commit` must equal the pin; checked again under the lock. |
| `_derive_pinned_cards()` | The same build for prepare and confirm. | As above. |
| `prepare_card_delivery()`, `confirm_card_delivery()`, `_confirmable()` | Write the `CARD_PREPARED` row and its receipt. **No caller in the product code.** | `base_commit` taken from the pin, stored, and compared again. |
| `_is_prepared_row()`, `_PREPARED_BINDING_KEYS` | Shape of a prepared row. | `base_commit` must be non-empty text. |
| `_card_receipt_pinned()`, `_pin_current()` | Is the receipt or prepared row bound to its own pin? | Compares `pin_id` and `base_commit` for equality. |
| `card_receipt_status()`, `card_preparation_status()`, `_STATUS_MISMATCH_ORDER` | Status of the prepare/confirm flow. **No caller in the product code.** | Argument `pin_commit` is compared with `base_commit`. |
| `run_delivery_status()` | The status the gate reads. | Only through `_find_pin()` and `_card_receipt_pinned()`. No Git read and no comparison with `main`. |
| `check()` | Exact check of one receipt. No caller in the product code; tests use it. | Only through `_card_receipt_pinned()`. |
| `record()` | Writes other evidence; refuses `CONTROLLER_DELIVERED`. | None. |
| `record_not_delivered()`, `not_delivered_status()` | The gw-agent exemption row. | None. |
| `revoke()`, `_revoked()` | `revoke()` copies the receipt into a revocation row; a pin cannot be revoked. | None; it copies whatever fields the receipt has. |
| `task_summary()` | Newest evidence level per role. No caller in the product code. | None. |
| `_CALLER_PIN_KEYS` | Fields a caller may never supply. | Names `base_commit` and `pin_id`. |
| `_chain()`, `_read()`, `_append()`, `verify_chain()` | Hash chain over every row. | None. But **every** row must have `schema_version` 1, or the whole ledger is unreadable. |

### 2.2 Other files

| File and function | What it does | Commit |
| --- | --- | --- |
| `own_repository_cards.py` · `read_card_main_sha()` | Gives `pin_dispatch()` its commit. | Reads GitHub `main` of llmtool's repository; with a project selected also `trust.json` and the own checkout. |
| `own_repository_cards.py` · `resolve_card_root()` | Gives the folder the cards are read from. | A Git checkout. |
| `skill_manifest.py` · `build_role_cards()` | Reads the cards for the start and again for the receipt. | 40 hex characters; the object is present in Git; equal to or an ancestor of `origin/main`. Its result has `commit`, and `cards_sha256` covers that commit. |
| `skill_manifest.py` · `role_card_prefix()` | Makes the prompt text from built cards. | None. It fits package cards as it is. |
| `skill_gate.py` · `check_completion()` | The gate. Passes a pinned run only with its receipt; passes a run without a pin as `NOT_PINNED`. | None. It reads the ledger only. |
| `task_submission_cli.py` · `_developer_card_prefix()` | Pins, builds the cards, screens them, returns the prefix. | Pin must be 40 lower-case hex; calls `ensure_main_commit()` and may call `_fetch_origin_main()`; compares the built `commit` with the pin. |
| `task_submission_cli.py` · `_record_skill_delivery()` | Calls `record_card_delivery()` after the run. A failure is printed as `<PROVIDER>_SKILL_LEDGER_OUTCOME_UNKNOWN: <code>` and the run result is kept. | Calls `resolve_card_root()`. Its `head` field is the commit of the Task's worktree, not of llmtool. |
| `task_submission_cli.py` · `run_task_claude_delegate()`, `run_task_opencode_delegate()`, `run_task_agy_delegate()` | Call the two functions above; OpenCode also records on a failure after the provider answered. | None of their own; they pass the prefix and its digest. |
| `task_submission_cli.py` · `_record_gw_agent_skill_not_delivered()` | Writes the gw-agent exemption. | None. |
| `task_submission_cli.py` · `run_task_complete()`, `run_task_direct_result_event()` | Call the gate; a refusal shows the `SKILL_DELIVERY_*` code. | None for the pin. |
| `task_completion.py` and `task_completion_part3.py` · `read_authenticated_main_sha()`, `ensure_main_commit()` | Read `main` from GitHub; fetch it if absent. They do not read the pin or the receipt. | Yes, this is where the commit comes from without a project. |
| `source_freshness.py` · `_fetch_origin_main()` | The fetch. Its own "pin" (`approved-install.json`) is another record and not in scope. | `origin/main`. |
| `task_store.py` · `_valid_card_delivery()`, `_new_assignment_card_delivery_allowed()`, `commit_card_delivery()`, the `card_delivery` part of `_update_record()` | Shape and one-way move of the optional Task field `developer.card_delivery`. **Nothing in the product code writes the field.** | `pin_commit` must be 40 lower-case hex characters. |
| `claude_skill_hook.py` · `_append_event()`, `_check()` | Shares the ledger file for `OBSERVED_READ` and `COMPACTION` rows. Never reads a pin or a receipt. | Its own manifest is built at the `HEAD` of the current folder. Not in scope. |
| `developer_routes/base.py`, `claude.py`, `agy.py`, `opencode_direct_developer.py` | No pin or receipt code. They get a finished prompt. | None. |
| `review_dispatch.py` · `_review_rules()`; `high_debug.py` · `_debug_rules()` | No pin and no receipt. They store only `rules_sha256`, the digest of the text sent. | Through `resolve_rules_main()`. This is piece 5 of the related note. |

## 3. The form of the record for a package

### 3.1 Fields

| Row | Fields that stay as they are | In place of `base_commit` |
| --- | --- | --- |
| Pin | `schema_version` 1, `entry_type` `DISPATCH_PIN`, `receipt_id`, `status`, `created_at`, `task_id`, `run_id`, `route` | `package_version`, `package_digest` |
| Receipt | all binding fields, `evidence_level`, the stamp fields, `route`, `pin_id`, `manifest_sha256`, `cards`, `cards_sha256`, `prefix_size` | `package_version`, `package_digest` |

- `package_digest`: 64 lower-case hex characters, the SHA-256 of `artifact-manifest.json`. This is the value `install-metadata.json` calls `artifact_digest`.
- `package_version`: text that fully matches `[0-9A-Za-z][0-9A-Za-z.+-]{0,127}`. It is for the reader; the digest is the identity. A version alone never makes a match.
- `cards[].path` keeps the present names (`.claude/skills/role-cards/...`), wherever the file lies in the package. The prompt text is then the same on both sides for the same cards.
- `cards_sha256` covers the version and digest where it covers the commit today.

### 3.2 One reader for both forms

A new `_row_source(row)` in `skill_ledger.py` is the only place that decides the form. It looks at which of the three keys are present, a key with the value null counting as present:

| Keys present | Result |
| --- | --- |
| `base_commit` only, 40 lower-case hex | `('commit', base_commit)` |
| `package_version` and `package_digest` only, both well formed | `('package', package_version, package_digest)` |
| Anything else: both forms, half a form, none, a bad value | `None` |

`_find_pin()` refuses `None` with the present `PIN_INVALID`. `_card_receipt_pinned()` and `_pin_current()` demand an equal `pin_id` **and** an equal `_row_source()` that is not `None`. So a package receipt never fits a commit pin, nor the other way round, and a row that claims both is never evidence. Each writer sets one form; the caller can supply neither (`package_version` and `package_digest` join `_CALLER_PIN_KEYS`).

No extra field such as `source_kind`: it could contradict the other fields, and old rows do not have it.

### 3.3 Why not a new row type or a new schema number

An older llmtool may read the same ledger. These rows were put in a scratch ledger and read with the code of the source SHA above:

| Package pin written as | What the present code answers | Meaning |
| --- | --- | --- |
| `DISPATCH_PIN`, schema 1, package fields | `SKILL_DELIVERY_LEDGER_UNREADABLE` for that run only; other runs still verify; a new pin gives `PIN_INVALID` | Refuses. **Chosen.** |
| A new `entry_type` | `NO_PIN` | The gate passes the run without evidence. Weaker; rejected. |
| `schema_version` 2 | `SKILL_DELIVERY_LEDGER_UNREADABLE` for **every** Task | Breaks the source checkout; rejected. |
| Both forms in one row | `VERIFIED` by `base_commit` | The reason a writer may never write both. |

## 4. Which copy is running

One new small module, `card_source.py`, answers this. It is the only file that touches the two modules now in work, so their final names matter in one place only. Those names are `UNKNOWN` here.

`running_source()`:

1. Ask the present `source_freshness.install_state()`. It starts no process and writes nothing.
2. `None`: a source checkout. Return `None`; do nothing more. The checkout goes its present way.
3. Any answer other than `FRESH`: refuse with that fixed `LLMTOOL_ARTIFACT_*` code, or with `LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN` if it is not one.
4. `FRESH`: ask the identity module for version and digest. Return `CardPackage(version, digest)`. No answer, or a badly formed one, refuses with `CARD_PACKAGE_UNVERIFIED`.

`build_package_cards(package, route)` calls the build module and returns the shape of `build_role_cards()` with `package_version` and `package_digest` and without `commit`.

What the two modules in work must give. If a merged module does not, it is corrected first; piece B does not work around it:

- Identity: the version and digest of the package on disk **now**, with every listed file checked, on each call; no value remembered from an earlier call.
- Build: each card is read once, and those same bytes are checked against the card's entry in the manifest whose digest is `package_digest`. A missing or unlisted card raises `SkillManifestError` with `SKILL_MANIFEST_PATH_MISSING`; the size and UTF-8 rules stay.
- Neither reads `trust.json`, Git or the network.

Two rules on doubt meet here. "Not surely installed counts as a checkout" applies when there is no install metadata, or metadata that says `source`. "A doubtful package refuses" applies when the metadata claims an installed copy, or cannot be read. `install_state()` already splits the cases this way.

`LLMTOOL_ALLOW_STALE_SOURCE` lets `require_fresh_source()` pass a doubtful package. `running_source()` must not read it, so cards from such a package are never pinned or recorded.

## 5. What happens in each case

### 5.1 The normal way in a package

1. `_developer_card_prefix()` keeps its project check first, then asks `running_source()`. For a package it skips `resolve_card_root()`, `ensure_main_commit()` and `_fetch_origin_main()`.
2. `pin_dispatch()` asks `running_source()` itself, writes the package pin and returns the `CardPackage`. In a checkout it still returns the 40-character text.
3. The cards are built. Route, version and digest must equal the pin, else `<PROVIDER>_ROLE_CARD_PIN_MISMATCH`. Screening, size limit and prefix are the present code.
4. After the run, `record_card_delivery()` asks `running_source()` again, demands the pinned package, builds the cards again and compares the prefix digest. Only then it writes the receipt. As for a commit, the caller supplies no version, digest or cards.
5. The gate reads the ledger as today.

### 5.2 Records that exist already

**Recommended: leave them.** No row is changed, moved or added for them. A commit pin and its receipt give the same result as before in both kinds of copy, because the gate reads only the ledger. Reason: the ledger is a hash chain, and a rewritten row would break it or hide what was delivered.

Rows without `route`, from before pinning, stay accepted by `_card_receipt_pinned()` as today; `_row_source()` is not asked for them.

### 5.3 A second run of the same Task after an update

`run_id` is made once, when the Task is recorded (`run_task_submit()`, and the `record-pm` path). `run_task_retry_start()` makes a new assignment, not a new `run_id`. So a second run on the same route meets the first pin. In a checkout this works, because Git still holds the old commit. The old package is gone.

**Recommended: refuse before launch with `CARD_PACKAGE_CHANGED`.** The message ends with: `next: record a new Task that continues this one, or put the pinned package version back`. The user sees `<PROVIDER>_SKILL_PIN_FAILED: CARD_PACKAGE_CHANGED`, in the present pattern.

- Reason: a pin never changes, and one Task, run and route then has one set of cards. A second pin would need a "newest pin" rule in every reader, and an older receipt could be taken for the newer run.
- Cost: a Task whose start failed before an update cannot be retried after it. That is the price of the rule, and the message names the way out.
- The same package installed again (equal version and digest) is no change; the run goes on.
- A hand-over to another Developer route has another pin key. It pins the package that runs now.

### 5.4 A repair after an update

**Recommended: nothing special.** `review_repair.py` makes a new repair Task id, and a Task record gets its own `run_id`. The repair pins the package that runs now. The first Task keeps its pin and receipt. The two may name different packages, as two Tasks may name different commits today.

### 5.5 An update while a run is going

**Recommended: no receipt.** `record_card_delivery()` finds another package on disk and refuses with `CARD_PACKAGE_CHANGED`, or with a `LLMTOOL_ARTIFACT_*` code if the update is half done. If the metadata is gone, the copy counts as a checkout and the code is `CARD_SOURCE_CHANGED`. The user sees `<PROVIDER>_SKILL_LEDGER_OUTCOME_UNKNOWN: <code>`, the result is kept, and `task complete` refuses it with `SKILL_DELIVERY_RECEIPT_MISSING`.

- Reason: the pinned text can no longer be proved from the package. Trusting the digest kept in memory would let the caller be its own witness.
- Way out: a new Task. The receipt cannot be written later, even when the old package is put back, because no command writes it.
- Whether an installer or updater waits for running Tasks is `UNKNOWN`. It should; that is work for the update command, not for this piece.

### 5.6 One Task, moved between checkout and package

The ledger path is the same for both kinds of copy under one home directory.

| State of the Task | Moves to | Start of a Developer | `task complete`, card gate |
| --- | --- | --- | --- |
| No pin yet | either | Works; pins what runs there | Not pinned; as today |
| Commit pin, no receipt | package | `CARD_SOURCE_CHANGED` | `SKILL_DELIVERY_RECEIPT_MISSING` |
| Commit pin and receipt | package | `CARD_SOURCE_CHANGED` | Passes |
| Package pin, no receipt | checkout | `CARD_SOURCE_CHANGED`, before `main` is read | `SKILL_DELIVERY_RECEIPT_MISSING` |
| Package pin and receipt | checkout with this change | `CARD_SOURCE_CHANGED` | Passes |
| Package pin, with or without receipt | checkout **older** than this change | `PIN_INVALID` | `SKILL_DELIVERY_LEDGER_UNREADABLE`; other Tasks are not touched |

**Recommended: refuse a new start, keep the finished evidence.** Reason: a receipt says what was delivered, and that stays true after a move. A new start would need cards the running copy cannot prove. The message names two ways: go back to the first copy, or record a new Task that continues this one. Whether the other steps of `task complete` work after a move is `UNKNOWN`; only the card gate was followed here.

### 5.7 Fixed codes

| Code | Raised when | Where |
| --- | --- | --- |
| `CARD_PACKAGE_CHANGED` | The pin names a package, and another verified package runs | `pin_dispatch()`, `record_card_delivery()` |
| `CARD_SOURCE_CHANGED` | The pin has one form and the running copy is the other kind | same |
| `CARD_PACKAGE_UNVERIFIED` | Installed and fresh, but version or digest is not given or badly formed | `running_source()` |
| `LLMTOOL_ARTIFACT_*` | The present install check refuses | passed on by `running_source()` |
| `CARD_PIN_UNSUPPORTED` | The unused prepare/confirm flow meets a package pin | `_derive_pinned_cards()` |
| `<PROVIDER>_ROLE_CARD_MISSING`, `SKILL_MANIFEST_*`, `PIN_INVALID`, `PIN_MISMATCH`, `MANIFEST_DIGEST_MISMATCH`, `SKILL_DELIVERY_*` | As today | unchanged |

In the ledger every code is the `skill_ledger_code` of a `SkillLedgerError`, so the two callers print it with no new handling.

### 5.8 What stays as it is, on purpose

- `skill_gate.py`: no change. It is about pins and receipts, not commits, and it gets no weaker.
- `task_store.py`: no change. The field `card_delivery` has no writer. If the prepare/confirm flow is ever used, its package form is a Task of its own.
- An existing limit: `run_delivery_status()` binds a receipt to the pin, not to the session. If a second run of the same Task gets no receipt, the receipt of its first run still passes the gate. This is so for a commit today. For a package both runs had the same pinned cards, because 5.3 refuses any other. It is not made wider here, and closing it would change the checkout way.

## 6. Present tests that pin the form

Under `tools/llmtool/tests/`. All of them must pass unchanged; that is the proof that the checkout way did not move.

| Test file | What it pins |
| --- | --- |
| `test_skill_ledger.py` | Pin and receipt fields with `base_commit` (`test_card_delivery_derives_digests_from_the_dispatch_pin`); the first pin stays (`test_run_pinned_to_a_stays_valid_after_main_advances`); 40 hex (`test_pin_dispatch_reads_authenticated_main_and_refuses_bad_input`); no caller-supplied commit (`test_no_ledger_api_takes_a_base_commit_or_digests`); on `main` (`test_card_delivery_refuses_a_pin_that_is_not_on_main`) |
| `test_skill_ledger_card_gate.py` | Prepared row and its receipt with `base_commit`; status argument `pin_commit` |
| `test_skill_delivery_status_pins.py` | Results of `run_delivery_status()`; another `base_commit` is a mismatch; a bad pin row is unreadable |
| `test_skill_gate_completion_1502.py` | The gate and its two callers |
| `test_task_store_card_delivery.py` | `pin_commit` as 40 lower-case hex in the Task record |
| `test_own_repository_cards_2793.py` | Pin, cards and receipt from llmtool's own checkout for a project Task |
| `test_skill_manifest.py` | `build_role_cards()`: `commit`, `cards_sha256`, `main` checks |
| `test_developer_card_prefix_fetch.py`, `test_card_pin_fetch_failure_3715.py`, `test_project_card_selection_4478.py` | Start: fetch, retry, refusal codes, project check first |
| `test_claude_route_wiring.py`, `test_agy_route_wiring.py`, `test_opencode_route_wiring.py` | Pin before the card read, the exact call of `record_card_delivery()` with `repo_root`, the row order, the printed codes |
| `test_repair_dispatch_coded_refusal_2602v.py` | Card refusals of a repair start |

## 7. Pieces

Order: A, B, C, D. Each lands alone. After A an installed copy behaves as today. After B and before C its start refuses, because `_developer_card_prefix()` still takes only a 40-character pin (`<PROVIDER>_SKILL_PIN_FAILED: PIN_INVALID`). So no half-built step records a delivery.

### Piece A: the ledger reads both forms

- **Outcome:** `_row_source()` exists as in 3.2, and `_find_pin()`, `_card_receipt_pinned()`, `_pin_current()` and the pin check under the lock in both writers use it. Nothing writes a package row yet. Until piece B, `pin_dispatch()` and `record_card_delivery()` refuse a package pin with `CARD_SOURCE_CHANGED`. `_derive_pinned_cards()` refuses one with `CARD_PIN_UNSUPPORTED`, now and later. No path ends in a `KeyError`.
- **Files written:** `tools/llmtool/llmtool/skill_ledger.py`; new `tools/llmtool/tests/test_skill_ledger_package_rows_2793.py`.
- **Waits for:** nothing.
- **In `sensitive-paths.json`:** no.
- **Tests to add** (rows put in with `_append_new()`, as `test_skill_delivery_status_pins.py` does):
  - a package pin with its receipt is `VERIFIED`;
  - a package pin alone is `SKILL_DELIVERY_RECEIPT_MISSING`;
  - a receipt with another version, another digest, or the commit form is `SKILL_DELIVERY_PIN_MISMATCH`;
  - a pin with both forms, half a form or a bad value is `SKILL_DELIVERY_LEDGER_UNREADABLE`;
  - the three commit-only writers refuse a package pin and leave the ledger bytes unchanged.

### Piece B: the ledger writes the package form

- **Outcome:** `card_source.py` exists as in section 4. `pin_dispatch()` and `record_card_delivery()` follow 5.1 to 5.6. With `running_source()` giving `None` and a commit pin, every call and result is the present one.
- **Files written:** new `tools/llmtool/llmtool/card_source.py`; `tools/llmtool/llmtool/skill_ledger.py`; new `tools/llmtool/tests/test_card_source_2793.py`; new `tools/llmtool/tests/test_skill_ledger_package_delivery_2793.py`.
- **Waits for:** piece A; the merged identity module; the merged card-build module.
- **In `sensitive-paths.json`:** no.
- **Note for the code:** `skill_ledger.py` imports `card_source` inside the functions, as it does `own_repository_cards`, so that the skill hook loads nothing more.
- **Tests to add:**
  - `running_source()`: `None`, `FRESH`, each other answer, no identity, and `LLMTOOL_ALLOW_STALE_SOURCE` set with a doubtful package, which still refuses;
  - pin and receipt of one package verify, and neither row has `base_commit`;
  - same package again returns the first pin and appends nothing;
  - another digest with the same version is `CARD_PACKAGE_CHANGED` at the pin and at the receipt, with the bytes unchanged;
  - both directions of `CARD_SOURCE_CHANGED`, with the `main` read not called;
  - a doubtful package writes no pin and no receipt;
  - `package_version` or `package_digest` from the caller is `CALLER_BASE_REFUSED`;
  - in the package way the GitHub read, the fetch, the Git card read and `trust.json` are mocks that fail when called.

### Piece C: the start and the receipt call use it

- **Outcome:** `_developer_card_prefix()` and `_record_skill_delivery()` take the package way of 5.1 in a verified installed copy, for all three card routes. For a package `_record_skill_delivery()` passes `registration.root` as `repo_root`, and the ledger does not use it. The messages of 5.3 and 5.6 name the next step. The checkout branch is the present code, line for line.
- **Files written:** `tools/llmtool/llmtool/task_submission_cli.py`; new `tools/llmtool/tests/test_installed_card_delivery_2793.py`.
- **Waits for:** piece B. For a real installed run also the packing of the role cards (piece 1 of the related note): `ALLOWLIST_PATTERNS` in `npm/build_tree.py` does not name them at this source SHA. Without them the start refuses with `<PROVIDER>_ROLE_CARD_MISSING`, which is safe.
- **In `sensitive-paths.json`:** **yes**, `task_submission_cli.py` (exact).
- **Tests to add:**
  - start, receipt and `check_completion()` in a package give `VERIFIED` for each of the three routes, with no Git, GitHub or `trust.json` call;
  - a package changed between start and receipt prints the code, keeps the run result, and the gate refuses;
  - a changed, doubtful or moved copy refuses before any Task write or provider call, with the code and the next step;
  - a missing card gives `<PROVIDER>_ROLE_CARD_MISSING`;
  - a project Task without its own project selected still refuses first.

### Piece D: the rule text

- **Outcome:** the "Harness skill delivery" paragraph says that an installed copy pins the verified package in place of a `main` commit, and that after a package update the way out is a new Task.
- **Files written:** `AGENTS.md`.
- **Waits for:** piece C.
- **In `sensitive-paths.json`:** **yes**, `AGENTS.md` (exact).
- **Tests to add:** none; the documentation check.

## 8. UNKNOWN

- The final names and exact answers of the two modules in work. Section 4 says what they must give.
- Whether the packing of the role cards is already in work.
- What an updater does to files under a running command, and whether it waits.
- The time of the full package check. It runs at the start, the pin, the card build and the receipt; it was not measured.
- Whether the steps of `task complete` after the card gate work for a Task moved between checkout and package.
- Whether a new test file must also be entered in a CI list. A search found no such entry for two present card test files, but the CI scripts were not read.
