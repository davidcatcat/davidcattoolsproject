# Store scan re-validation cost and options (#4380)

Status: design note, no code change. Source revision read: `main` 5766e3c0.
Scope: issue #4380 follow-up after pieces 1, 2, 3a and 3b. The note covers
what one full `TaskStore.scan_records` spends per record, what the
read-time re-validation protects against, four options, and a
recommendation with the later code pieces it implies.

Code references name a file and a function. Values this note could not
settle from the code it read are marked UNKNOWN.

## 1. Measured baseline (given, not re-measured here)

On 2026-12-20 the Advisor ran a read-only measurement of one full
`TaskStore.scan_records` over the Mac store (about 8,360 records, 316 MB)
on `main` 5766e3c0. These figures come from the Task brief. This note did
not reproduce them.

| Part | Time per full scan |
|---|---|
| Whole scan | 80 to 125 s, depending on machine load (231 s before piece 1) |
| Record validation (`task_store._validate` and what it calls) | about 85 % of the scan |
| Emitted-text screen (`test_output_excerpts._emitted_sensitive`) | about 30 to 42 s, about 181,000 calls over about 130 MB of text |
| JSON decoding and encoding | about 16 s |
| Timestamp parsing | about 9 s |

Of the screened strings, 80,600 were distinct. Repeated calls cost only
about 2 s, so a memo keyed on each string would save little. The cost comes
from long, distinct texts that are screened again on every read.

## 2. Where a record read spends its time

### 2.1 Read path

`TaskStore.scan_records` (in `tools/llmtool/llmtool/task_store.py`) lists
names with `TaskStore._all_task_ids`. For each ID it then:

1. calls `TaskStore._read_raw_at`, which opens the file without following
   symlinks. It checks for a regular file owned by the caller, mode 0600,
   one link and no more than `MAX_RECORD_BYTES` (48 MiB). It reads the bytes
   twice and compares them, checks that the inode and its metadata did not
   change, and parses the JSON strictly (`json.loads` with
   `TaskStore._unique_pairs` refusing repeated keys and `parse_constant`
   refusing NaN and Infinity). It returns `(value, raw)`;
2. calls `TaskStore._matches_project` (project binding filter);
3. calls `TaskStore._validated_read`. That calls `_read_current_worker_ids`
   (legacy route-id alias; it runs `_digest` only when an alias applies),
   then `_repository_read_input` (the repository-config token and pattern,
   needed only for a record with `developer.owner_assignment_ref`). It then
   checks the per-instance memo `TaskStore._validated_reads`. On a miss it
   runs `_validate(record, strict=False, ...)`;
4. copies the result with `dict(...)`.

`TaskStore.get` uses the same `_read_at` → `_validated_read` path, so
`get` and `scan_records` share every cost below.

The memo `_validated_reads` (#2602 item r, bound `TASK_READ_MEMO_MAX` =
50,000) is keyed by `(sha256(raw), repository token)`. It lives in memory,
in one `TaskStore` instance, and is never persisted. It helps only a second
read of the same bytes by the same instance. A new llmtool call starts empty
and validates every record again.

### 2.2 The validator's text checks and the fields they cover

`_validate` and its helpers call the emitted-text screen
`test_output_excerpts._emitted_sensitive`, imported by `task_store`, on
these fields. `_emitted_sensitive` runs `_sensitive`: a literal pre-check
for ASCII text, the `_SENSITIVE` regex, `_sensitive_jwt` and
`_sensitive_url`. Non-ASCII text gets a second pass over its
backslash-escaped form.

| Field | Where (function in `task_store.py`) | Size bound in the check |
|---|---|---|
| `request`, `response` | `_validate` | 5 MiB each |
| `pm_assignment.goal`, each `pm_assignment.acceptance` item | `_validate` | 5 MiB each, up to 16 items |
| `pm_provenance`: the `summary` parsed out of `response` (a second `json.loads` of `response`) | `_validate` | inside the `response` bound |
| `developer.artifact`, its added diff lines (`_added_diff_content`) when no `artifact_admission` is recorded | `_validate` | `MAX_ARTIFACT_BYTES` (5 MiB) |
| `developer.egress_basis` | `_validate` | 512 bytes |
| `developer.stderr_excerpt`, `developer.reported.summary`, `.self_review`, each `.tests` item | `_valid_reported_text` | 8 KiB / 8 KiB / 1 KiB, `DEVELOPER_STDERR_EXCERPT_MAX_BYTES` |
| Callback `evidence`, as `_json_bytes(evidence)` | `_validate` | `MAX_EVIDENCE_BYTES` (1 MiB) |
| `completion.evidence`, as `_json_bytes(evidence)` | `_validate` | `MAX_EVIDENCE_BYTES` |
| `completion.pm_response` | `_validate` | 64 KiB |
| `completion.pm_recommendation.summary` (also the callback recommendation summary and response) | `_validate` | 2 KiB |
| `high_debug[].report` | `_validate` | 16 KiB |
| `abandonment.reason` | `_validate_abandonment` | (helper bound) |
| `waiting` resume condition | `_validate_waiting` | (helper bound) |
| `read_scope_advice` reason, paths, notes | `_scope_advice_text` via `_validate_read_scope_advice` | 500 / 256 / 300 |
| Review dispute refs and sessions | `_review_dispute_ref_match`, `valid_review_dispute_session` | (helper bound) |
| Direct handoff `pm_reason` | `_valid_direct_handoffs` | (helper bound) |
| `outside_reads` items, recorded commands | `valid_outside_reads`, `valid_gw_agent_commands` | (helper bound) |
| `no_changes_diagnosis.reason` | `_valid_no_changes_diagnosis` | 200 characters |

The large texts are `request`, `response`, the artifact's added lines, the
two evidence encodings, the goal and acceptance text, and reported
summaries. They match the brief's list of the costly distinct texts (diff
artifacts, reports, evidence, reported summaries). Which fields carry the
most bytes in the Mac store is UNKNOWN: the measurement gave totals, not a
per-field split.

Other text work in `_validate`: `_valid_reported_text` scans each character
of non-ASCII text (`unicodedata.category`). The read and write path checks
of `developer.read_paths` and `write_paths` run per character. The artifact
digest is computed again (`hashlib.sha256(artifact)`), and so is the
`high_debug` report digest.

### 2.3 JSON round trip

Per record read:

- decode: `json.loads` in `TaskStore._read_raw_at` with the Python-level
  `_unique_pairs` hook called once per JSON object (piece 1 made it one
  C-level `dict` build plus a size check);
- re-encode of the whole record: `_digest` (via `_json_bytes`,
  `sort_keys=True`) checks `record_sha256` at the end of `_validate`;
- re-encode of parts: `parse_task_contract(json.dumps(task_contract))`,
  `_json_bytes(evidence)` for completion evidence, `_json_bytes(evidence)`
  twice for callback evidence (once for the size, once for the screen),
  `json.dumps(reported)` for the reported-size bound;
- second decode: `json.loads(record['response'])` when `pm_provenance` is
  present.

How the about 16 s splits between decode and the encodes is UNKNOWN. The
split matters below: option 1 saves the encodes but not the decode.

### 2.4 Timestamp parsing

`_validate` and its helpers parse every stored timestamp with
`datetime.strptime` and then format it back with `strftime` to require the
exact canonical form: `_valid_utc_seconds`, `_completion_timestamp`
(completion events and tombstones), `developer.created_at`,
`pm_session_adoptions[].at`, `published_pr.recorded_at`, dispatch audit
`at`, assignments, review dispute rulings, waiting, file ops, start
failures and others. Records with long `completion_events`, audits or
dispute histories carry many of these. `strptime` is slow in CPython, and
the measurement gives about 9 s.

From the code read here, `_validate` itself uses no wall-clock "now" check
(the `datetime.now` calls in `task_store.py` are in writers and in the
worker-availability sidecar). Whether a helper `_validate` calls in another
module (for example `task_completion.validate_host_worker_receipt` or
`developer_stopped_run.valid`) depends on the current time or on other
outside state is UNKNOWN: those modules are not in this Task's read paths.

## 3. What read-time re-validation protects against

Every write runs `_validate(value, strict=True)` in `TaskStore._encoded`
before the atomic replace in `TaskStore._write`. Read-time `_validate`
(`strict=False`) adds the following protections on top:

1. **A record file changed outside the store.** `_read_raw_at` checks owner,
   mode, links and stability, but any process running as the owner can
   replace the file's contents. `record_sha256` is a plain SHA-256 of the
   canonical JSON (`_digest`), not a keyed MAC, so a writer outside the
   store can compute a matching digest. Today only the read-time shape and
   text checks stop such a record from reaching callers: wrong types, wrong
   states, unknown fields, sensitive text that a command would later print.
2. **Records written by older code under older rules.** A rule that was
   tightened later applies again on every read. One example is a new
   pattern in `_SENSITIVE`. Another is a narrower shape (such as a
   `run_budget`-derived `REPAIR_CLAIMS_PER_FAMILY_MAX`). An old record that
   the current rules refuse is reported as unreadable rather than used.
   `strict=False` keeps the few deliberate legacy allowances (for example
   `_docs_only_test_valid` in `_validate`).
3. **Outside state the verdict depends on.** A record with
   `developer.owner_assignment_ref` is checked against the repository-config
   pattern from `worker_dispatch.owner_comment_ref`. A change in that config
   changes the verdict. The in-memory memo already keys on this through
   `_repository_read_input`.
4. **Partial or damaged writes not caught by the file checks.** Strict JSON
   and the digest check also catch these. They are cheap compared with the
   text screen.
5. **The output boundary.** Callers print or forward record text (for
   example PM inbox packets in `active_pm_inbox`). Read-time screening is
   the last check before that text leaves the store. Whether every caller
   that prints record text also screens it again is UNKNOWN from the files
   read here.

The read path also relies on validation for its own safety. Callers index
fields such as `record['completion_events']` and `event['state']` in
`active_pm_inbox._reconcile_terminal` without type checks of their own,
because `get` already validated the record.

Precedents for reading without full validation already exist. Each is
followed by a validated `get` before the record is used:
`TaskStore._read_at(validate=False)`, `TaskStore.completion_d6_task_ids`,
`TaskStore.repair_root_id` (it validates only `review_repair_claims` and
the digest, then fully validates the match), and
`active_pm_inbox._terminal_scan`.

## 4. Options

Saving estimates apply the brief's percentages to the 80 to 125 s scan.
They are estimates, not measurements.

### Option 1: persistent cache of validated records

**What.** Persist what `TaskStore._validated_reads` holds today. Each entry
records that bytes with digest D passed `_validate(strict=False)` under
validator V and repository token T. On a read, `_validated_read` looks up
`(sha256(raw), V, T)`. A hit returns the parsed record without running
`_validate`. A miss validates, and only a successful validation adds an
entry. Failures are never cached, so every refusal keeps its exact error
code and refusal place.

**Validator digest V.** V must change whenever any input to the verdict
could change:

- the source of every module `_validate` reaches. This includes
  `task_store`, `test_output_excerpts`, `task_verification`,
  `action_contract`, `task_completion`, `worker_dispatch`,
  `developer_stopped_run`, `developer_run_place`,
  `remote_sandbox_evidence`, `claude_run_commands`, `start_failure`,
  `diagnostics`, `role_config`, `opencode_direct_developer`,
  `remote_log_path`, `developer_stderr`, `ci_profile`, `run_budget`,
  `repair_policy`, `review_classify`, `file_ops`, `project_key`, `trust`,
  `task_project_binding` and `developer_routes`. The full transitive set is
  UNKNOWN from the read paths. The safe rule is a digest over every `.py`
  file of the installed `llmtool` package, not over a hand-kept list;
- data files read at import that shape the rules (for example the policy
  file behind `run_budget.MAX_REPAIR_ATTEMPTS`). The full list is UNKNOWN;
- the interpreter facts the checks depend on: the Python version and
  `unicodedata.unidata_version` (`unicodedata.category`, `str.isprintable`,
  `re` `IGNORECASE` folding and `strptime` behaviour);
- a cache schema version.

Computing V once per process means hashing the package source (a few MB).
The cost is expected in milliseconds but is UNKNOWN until measured.

**Where it lives and how it is trusted.** It is one sidecar in the store
root, for example `.validated-reads`. It is read with
`TaskStore._read_sidecar_at` (O_NOFOLLOW, owner, 0600, one link, size
bound, stable identity, strict JSON) and written with
`TaskStore._write_sidecar_at` (temp file, fsync, rename, directory fsync)
under a `_lock_sidecar` lock. Its name does not end in `.json`, so
`_all_task_ids` never lists it. Any check failure, parse failure or V
mismatch makes the cache empty for this read, and every record is then
validated in full. A bad cache must never cause a refusal and never a
skip. A failed cache write is ignored, and the read result stays the
validated one.

**Bound.** At most one entry per record digest. The cap is a fixed count
(for example `TASK_READ_MEMO_MAX`, 50,000). Each entry holds about 100
bytes of hex digest, so the file stays near 1 to 5 MB. Entries whose
digest no longer matches any listed record are dropped when the cache is
rewritten. On overflow the cache is cleared, as the in-memory memo does
today. One store-wide V also means an upgrade drops the whole cache at
once.

**Cost effect.** With a warm cache, a scan skips `_validate`: the text
screen, the timestamp parsing, the shape checks and the `_digest`
re-encode. That is about 85 % of the scan, or roughly 68 to 106 s. What
remains is the file checks, `sha256(raw)`, the JSON decode, the `dict`
copy and the cache read: roughly 12 to 19 s by subtraction, plus the
decode share of the 16 s, which is UNKNOWN. With a cold cache (first scan
after an upgrade or a validator change) the scan costs the same as today
plus one sidecar write. Only records whose bytes changed are validated
again.

**Security effect.**

- A record file changed outside the store gets a new digest and is
  validated in full. This keeps protection 1 against ordinary out-of-store
  edits.
- A changed validator, repository config or interpreter changes the key.
  This keeps protections 2 and 3.
- **New exposure.** A writer running as the owner can add a cache entry for
  bytes that `_validate` would refuse, and so bypass every read-time check
  for that record, including the text screen. Today that writer must still
  produce a record that passes `_validate`. A keyed MAC does not close the
  gap, because the key would sit where the same user can read it. Whether a
  same-user writer is inside the store's threat model is UNKNOWN from the
  code. The evidence points to "outside": `record_sha256` is unkeyed, and
  the file checks refuse other users, wrong modes and extra links, not the
  owner. Whether the installed package source is owner-writable, which
  would make this exposure moot, is UNKNOWN. This needs an explicit Owner
  decision before the option ships.
- The write-time strict validation in `TaskStore._encoded` and the
  artifact admission in `_admit_developer_artifact` are unchanged.

### Option 2: skip only the text screen for records screened before

**What.** Keep a persisted set of `(sha256(raw), S)` pairs, where S is a
digest of the screen (the `test_output_excerpts` source, the Python
version and `unicodedata.unidata_version`). When a record's raw digest is
in the set, `_validate` runs every shape, digest and timestamp check but
passes a no-op in place of `_emitted_sensitive` for the record's fields.
Otherwise it screens as today and records the pair on success. Storage,
trust and bound are as in option 1.

**Implementation note.** `_emitted_sensitive` is called directly in about 25
places in `_validate` and its helpers (section 2.2). Every call site would
have to take the screen as a parameter. A missed site keeps screening,
which is the safe direction but saves less. The `_added_diff_content`
extraction for the artifact would be skipped together with its screen.

**Cost effect.** It saves roughly the 30 to 42 s of the screen and leaves
about 50 to 85 s (shape checks, timestamps, JSON round trip, `_digest`).

**Security effect.** It is narrower than option 1. A forged entry can only
admit text the screen would refuse. It cannot admit a malformed shape, so
callers keep their type and state guarantees. It has the same same-user
writer question as option 1, limited to sensitive text, which is the more
serious content of the two (protection 5). A changed screen changes S, so
every record is screened again.

### Option 3: lighter reads for callers that need only a few fields

**What.** Add a projection read to `TaskStore` (or widen
`_read_at(validate=False)`). It runs the file checks, the strict JSON
parse, the project filter and the `record_sha256` check. Then it validates
and returns only the named fields, using the existing field validators
(`_validate_lineage`, `_validate_review_repair_claims`,
`_validate_waiting`, `_validate_completion_events`). A caller that will act
on a record reads it again with `get`. This is the pattern
`TaskStore.repair_root_id` and `active_pm_inbox._terminal_scan` already
use.

**Fit with the callers.**

- `lineage_counts.store_records` returns whole records to many readers in
  `lineage_counts`. They use `lineage`, `continues`, `abandonment`,
  `completion`, `developer`, `high_debug`, `review_repair_claims` and
  `repair_packet`. `completion` and `developer` hold most of the costly
  text, so a projection saves little there unless each reader is narrowed
  first.
- `active_pm_inbox._session_records` filters on `pm_session_id` and
  `task_submission_cli._active_pm_runtime`, then returns whole records. It
  could filter on a projection and then `get` only the matches. Which
  fields `_active_pm_runtime` reads is UNKNOWN (`task_submission_cli` is
  not in the read paths). When the task index is enabled, this path already
  avoids full scans through `TaskStatusIndex.scan_inbox` (`task_index` not
  read; how often it is enabled is UNKNOWN).
- `idle_route_reminder`, `merge_train_cli`, `merge_train_eligibility` and
  `task_end_worktrees` were not read. Which fields they need is UNKNOWN.

**Cost effect.** For a caller that fits, it saves most of the validation of
non-matching records, but not the JSON decode. It is per caller, so the
total saving is UNKNOWN.

**Security effect.** Unvalidated fields never leave the projection read,
and acting callers still `get`. The risk is that a later change starts
using an unvalidated field or skips the `get`. Each converted caller needs
its own review and tests. A scan that counts unreadable records (as
`_session_records` counts `unreadable`) would no longer count records whose
unprojected fields are invalid. That changes reported counts and needs an
explicit decision.

### Option 4: no change

The cost stays at 80 to 125 s of one CPU core per full scan on the current
Mac store. It grows about linearly with the record count and the stored
text bytes, because every read validates every record. How many full scans
one llmtool call makes, and so the per-call cost, is UNKNOWN from the read
code. `active_pm_inbox` scans in `_session_records` (when the index is
disabled) and lists every record in `_terminal_scan`, and `lineage_counts`
scans in `store_records`. Security is unchanged.

## 5. Recommendation

Recommend **option 1**, gated on one Owner decision: that a writer running
as the store owner is outside the store's threat model. Reasons:

- It removes the largest share (about 85 %) for every caller at once. Both
  `get` and `scan_records` go through `TaskStore._validated_read`, so no
  caller changes.
- It persists a mechanism that already exists and is already reviewed: the
  in-memory memo of #2602 item (r), with the same key meaning (exact bytes
  plus repository token), extended by the validator digest. Changed files,
  changed rules and changed config are validated again, as today.
- It caches only successes, so every refusal path, error code and refusal
  place stays as it is.
- Its one new exposure, a same-user forged entry, is the same class of
  attacker the unkeyed `record_sha256` already does not stop.

If the Owner decides that a same-user writer is in scope, fall back to
**option 4** for the text screen. Option 2 has the same exposure for the
most sensitive check, so it is not a safe fallback. Option 3 can then be
used caller by caller. Option 3 can also follow option 1 later for callers
where the remaining JSON decode still matters.

### Later code pieces implied (option 1)

**Piece 4a: validator digest.** A function in `task_store` (for example
`validator_digest()`, computed once per process) over the installed
`llmtool` package's `.py` files, the policy data files, the Python version,
`unicodedata.unidata_version` and a cache schema version. Tests pin:

- equal inputs give equal digests;
- changing one byte of any package source file (through an injected file
  list or root) changes the digest;
- changing the injected Unicode data version or Python version changes the
  digest.

**Piece 4b: persistent validated-read cache.** Load the sidecar at the
first `_validated_read` of a `TaskStore` instance. Consult it after the
in-memory memo, add success entries, and write it once per scan or instance
(at the end of `scan_records`, or when the instance is done) under the
sidecar lock, best effort. Tests pin, with `_validate` monkeypatched to
count calls:

- a warm entry skips `_validate`, and the returned record equals what `get`
  returned on the cold read;
- one changed record byte makes the read run `_validate` again;
- a changed validator digest (injected) makes every record run
  `_validate`;
- a changed repository token makes a record with `owner_assignment_ref` run
  `_validate`;
- a failed validation adds no entry, and the next read raises the same
  error code. The refusal is produced by monkeypatching the screen or
  `_validate` to refuse, so the test text holds no credential-shaped
  strings (Owner #763 A);
- a cache sidecar with the wrong mode, another link, oversize content,
  malformed JSON or a wrong V is ignored: every record is validated, and no
  read fails because of the cache;
- an unwritable cache does not change read results;
- the entry count never exceeds the cap, and overflow clears the cache;
- the sidecar is not listed by `task_ids` or `scan_records`.

**Piece 4c: measurement (not a test).** Repeat the Advisor's read-only
scan measurement on the Mac store, cold and warm, and record the remaining
split between JSON decode and the rest. This settles the decode share left
UNKNOWN in section 2.3 and decides whether option 3 is worth a later
piece.

## 6. UNKNOWN summary

- Per-field split of the about 130 MB of screened text.
- Split of the about 16 s between JSON decode and the re-encodes.
- Whether helpers `_validate` calls in other modules depend on time or
  outside state.
- The full transitive module and data-file set the validator reaches.
- Whether a same-user writer is in the store's threat model, and whether
  the installed package source is owner-writable (Owner decision).
- Whether every caller that prints record text screens it again.
- The fields `task_submission_cli._active_pm_runtime` and the unread
  callers (`idle_route_reminder`, `merge_train_cli`,
  `merge_train_eligibility`, `task_end_worktrees`) need.
- How often `TaskStatusIndex` is enabled, and how many full scans one
  llmtool call makes.
- The cost of computing the validator digest per process.
