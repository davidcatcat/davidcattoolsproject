# A13.1 O7 options: update, re-validate, unregister, rollback

Status: **open options note. It makes no choice and proposes no code.** Docs
only; this note grants no authority.
Tracking: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793).

Facts below were read from the files named in each row at Task source
`3bfdabf48da81124bedd749addf68899f10c11dc`. Where the read files do not
establish a fact it is marked `UNKNOWN`. "Proposed" means the proposed A13.1
design in `docs/design/a13-1-registration-trust-design.md`; it is not
implemented.

## 1. Scope and current refusal

The four operations still open under O7 are:

1. update a project's trust values;
2. re-validate a project;
3. unregister a project;
4. roll back a committed legacy migration.

`check_project_operation` in
`tools/llmtool/llmtool/project_operation_checks.py` refuses every one of the
four names in `_UNSUPPORTED_OPERATIONS` with `PROJECT_OPERATION_UNSUPPORTED`
(case N20 of the design). The same function refuses any name outside that
set. No other module read for this note changes or removes an existing
registry record, changes its `trust_sha256`, or clears `legacy_migration`.

`update_registry` in `tools/llmtool/llmtool/project_registry_update.py` only
adds a project record for given trust bytes: it copies every existing project
record and any existing `legacy_migration` marker unchanged, and sets a marker
only when the call represents migration. Its imported helpers
`check_registry` and `check_key_collision` (in `project_key.py`) and
`require_migration_allowed` and `validate_migration_marker` (in
`project_migration_marker.py`) are called; beyond the empty-`projects`
acceptance of `check_registry`, their own rules are `UNKNOWN` beyond what
`update_registry` shows.

## 2. Shared state surfaces and primitives

| Surface | File and function | What the read files establish |
|---|---|---|
| Registry document `registry.json` | `project_registry_update.update_registry`; `project_key.check_registry`, `check_key_collision` (called) | Document has exactly `schema_version`, `projects`, `legacy_migration` (design section 2.2). An update adds one project; existing records and marker are copied unchanged. |
| Migration marker `legacy_migration` | `project_registry_update.update_registry`; `project_migration_marker.require_migration_allowed`, `validate_migration_marker` (called) | Both marker keys are required and no others are allowed (design section 5.2). A second migration while a marker is set is refused with `PROJECT_LEGACY_ALREADY_MIGRATED`. |
| Registry lock `registry.lock` | `project_registry_lock.acquire_registry_lock` | Exclusive for a writer, shared for a legacy reader; owner-only `0600` file in a `0700` directory, no-follow, `flock`; bounded wait `DEFAULT_LOCK_TIMEOUT` of 1.0 second; every failure is `PROJECT_REGISTRY_LOCKED`. |
| Project trust file `projects/<key>/trust.json` | `project_paths.registry_paths` | Returns the four registry paths; validates the key first; performs no filesystem access. |
| New project directory | `project_atomic_write.create_project_directory` | Exclusive `mkdir` with mode `0700`; an existing entry, including an orphan or symlink, is left untouched and refused with `PROJECT_DIRECTORY_EXISTS`. |
| Atomic file write | `project_atomic_write.write_project_file` | Exclusive `0600` temporary file in the destination directory, sync, rename into place, directory sync. On failure the call attempts to remove the temporary file it created; the destination is unchanged unless the failure comes from opening or syncing the destination directory after the rename. |
| External-write consent record | `external_write_authorization.check_external_write`, `REQUIRED_KEYS`, `ALLOWED_OPERATIONS` | Pure, no I/O. Exactly `project_id`, `trust_sha256`, `operations`, `confirmed`; operations are drawn from `branch_push`, `pull_request_write`, `issue_write`, `merge`; a digest difference returns `REFUSE_TRUST_MISMATCH`, a project difference `REFUSE_PROJECT_MISMATCH`, an unlisted operation `REFUSE_OPERATION_NOT_LISTED`. Storage location is `UNKNOWN`. |
| Operation refusal and digest check | `project_operation_checks.check_project_operation`, `check_trust_digest_unchanged` | All four operations are refused. Byte digests that differ, or are not bytes, raise `TRUST_CHANGED_DURING_RUN` (N31). |
| Legacy trust file `trust.json` | `project_paths.registry_paths`; design sections 5.2, 5.3 | The legacy file is not edited, renamed or deleted by migration; the marker lives only in the registry. |
| Acceptance records | Design sections 4.3 and O6 | A separate record per project and head; never a check entry. File and function are `UNKNOWN`. |
| D6 and Task records | `docs/design/a13-3-state-inventory.md` (`TaskStore._d6_commit`, `_read_d6_journal_at`, `.d6-binding-journal.json`, `<store.root>/<task_id>.json`); design section 5.3 (N34) | One live writer per D6 within one `TaskStore` root. A record without a project binding is bound to the migrated legacy project only when the marker names it and the record's digest equals the recorded legacy digest; otherwise `PROJECT_RECORD_UNBOUND`. |

### Shared invariants

These apply to all four operations and are restated per operation only where
the operation changes them.

- **No cross-project effect.** Every path, repository, Task, worktree record
  and evidence item used must belong to the selected project; equal issue or
  branch numbers must not collide (design N11; A13.3 invariants). A registry
  write must leave every other project record byte-identical, as
  `update_registry` does today.
- **Consent lapses on a trust digest change.** `check_external_write` returns
  `REFUSE_TRUST_MISMATCH` whenever the record's `trust_sha256` differs from
  the digest passed as current. Any operation that changes the project trust
  bytes therefore lapses every consent record made against the old bytes.
- **No deletion of user data by default.** The design leaves an unreferenced
  `projects/<key>/` directory as an orphan that llmtool neither adopts nor
  deletes (section 2.3), and migration never edits, renames or deletes the
  legacy file (section 5.2). Deletion is therefore an explicit, separately
  confirmed act, or is not done at all. Replacing a file's content is not a
  deletion of the file, but `os.replace` keeps no copy of the prior bytes;
  whether those bytes must be retained is raised in the update section and
  left to the Advisor.
- **Registry lock behaviour.** A writer holds the exclusive lock from reading
  the registry until its commit; a legacy operation holds a shared lock for
  its whole run. A timeout or unsafe lock file refuses with
  `PROJECT_REGISTRY_LOCKED` and no path or value.
- **Single commit point.** Replacing `registry.json` is the commit point for
  a new project (design section 2.3); the marker and the project record of a
  migration are committed by the same replacement (section 5.2).
- **Fail closed and stay checked.** Missing, unsafe, malformed or changing
  state refuses rather than falls back; a digest that changes during a run is
  refused by `check_trust_digest_unchanged`.

## 3. Operation: update a project's trust values

### State touched

| State | Where | Read-file fact |
|---|---|---|
| Project trust file | `projects/<key>/trust.json` per `project_paths.registry_paths` | The path is defined by `registry_paths`; replacing its content would use `project_atomic_write.write_project_file`. No update flow exists. |
| Registry record digest | `registry.json` `projects.<key>.trust_sha256` per `project_registry_update.update_registry` | The digest is SHA-256 of the raw trust bytes. `update_registry` has no path that changes an existing digest. |
| Consent records | Record shape per `external_write_authorization.check_external_write` | Old-digest records would return `REFUSE_TRUST_MISMATCH`; where they are stored is `UNKNOWN`. |
| Acceptance records | Design sections 4.3 and O6 | Whether a trust change invalidates them is `UNKNOWN`; storage is `UNKNOWN`. |
| D6 and Task records | A13.3; design section 5.3 | Whether an update re-binds or re-validates them is `UNKNOWN`. |
| Registry lock and temporary file | `project_registry_lock.acquire_registry_lock`; `project_atomic_write.write_project_file` | Exclusive lock; temporary file in the destination directory, removed on failure before the rename. |

### Invariants

- Only the named project key's record and file change; every other record is
  copied unchanged (the current `update_registry` behaviour).
- The registry document remains valid under `check_registry` after the change
  and keeps exactly its three top-level keys.
- The stored `trust_sha256` must equal the SHA-256 of the bytes actually
  written (`update_registry` computes it with `hashlib.sha256`).
- Consent lapses on the digest change. The operation must not present the new
  digest to an old consent record as if consent continued.
- Identity and root checks of design section 3.2 are proposed as required
  before each mutating operation. Whether an update re-runs them, and whether
  a root or repository identity may change in an update, is `UNKNOWN`.
- Retention of prior trust bytes is unresolved. Option B writes through
  `project_atomic_write.write_project_file`, whose `os.replace` removes the old
  bytes at `projects/<key>/trust.json` and keeps no copy; the loss of those
  bytes is option B's risk. Whether replacing a file's content is compatible
  with "no deletion of user data by default" (replacement is not deletion of
  the file), and whether the prior bytes must be retained, and where, is
  `UNKNOWN`: the design defines no history file and its orphan rule addresses
  only an unreferenced project directory.
- Runs under the exclusive registry lock; legacy readers wait and otherwise
  refuse `PROJECT_REGISTRY_LOCKED` after the timeout.

### Options

| Option | What changes | Risk | Cost |
|---|---|---|---|
| A. Keep the operation refused | Nothing; stays `PROJECT_OPERATION_UNSUPPORTED` | Real users cannot correct trust values; the O7 gap remains | No runtime cost; goal unmet |
| B. Replace the trust file, then update the registry digest in one writer session, registry last | One project file plus one registry replacement | Consent lapses by design; the old trust bytes are not retained (`os.replace` keeps no copy); acceptance and D6/Task effects `UNKNOWN`; if the registry replacement fails the new file and old digest remain, which is the N10 mismatch and needs repair | One exclusive lock, identity re-checks if required, one file write, one registry replacement; no implementing transform exists |
| C. Unregister the project, then register it again under the same key with the new values | Two registry replacements, file replacement in the second | The project is absent between commits; the key collides with its own orphan under N2; consent lapses; D6/Task records may refuse while unbound; two commits are not atomic | Two lock sessions, two explicit confirmations, possible orphan handling |
| D. Adopt the current file by rewriting only the registry digest | One registry replacement | Silently re-anchors trust to bytes nobody reviewed; consent made against the old bytes lapses anyway; blurs the line between update and re-validation | One registry replacement; no implementing transform exists |

### Interrupted-run state

`write_project_file` commits a trust-file replacement at its rename. An
interruption therefore leaves either the old file with at most a temporary
file that the call attempts to remove, or the new file already in place; after
the rename the old bytes are not recoverable from that path because
`os.replace` keeps no copy. If the registry is not yet replaced, the new file
and the old digest disagree and the next selection must refuse
`PROJECT_TRUST_DIGEST_MISMATCH` (N10). The design's statement that an
interrupted write may leave only an orphan or a temporary file (section 6)
describes a new-project write; it does not cover replacing an existing
project's trust file. The exact acceptable intermediate state is `UNKNOWN`.

### Unknowns

- Which fields an update may change (policy, roots, identity, key) and
  whether O7 covers anything beyond trust values.
- Whether prior trust bytes must be retained, and where.
- Whether acceptance records lapse with the digest, and where they live.
- Whether D6 and Task records must be revalidated or rebound.
- Who confirms an update and whether external-write consent must be reissued
  (O5 authorization record form is open).

## 4. Operation: re-validate a project

### State touched

| State | Where | Read-file fact |
|---|---|---|
| Project trust file | `projects/<key>/trust.json` per `project_paths.registry_paths` | Read to recompute the digest; writing it would be a separate act. |
| Registry digest | `registry.json` per `project_registry_update.update_registry` | Comparison source; no read helper for a single record is exported by this module. |
| Repository and root identity | Design section 3.2 (`verify_repository` in `trust.py`); device and inode checks | Proposed checks; not implemented in the read modules. |
| Consent and acceptance records | `external_write_authorization.check_external_write`; design O6 | Re-validation itself is not an external write, so it has no class in `ALLOWED_OPERATIONS`. Whether it records a result is `UNKNOWN`. |
| Registry lock | `project_registry_lock.acquire_registry_lock` | A read-only legacy operation takes a shared lock (design section 5.1); the mode for re-validation is `UNKNOWN`. |

### Invariants

- A re-validation that writes nothing leaves registry, trust file, consent,
  acceptance and D6/Task state unchanged.
- The compared values are the current trust bytes and the stored registry
  digest; a difference refuses `PROJECT_TRUST_DIGEST_MISMATCH` (N10) and the
  bytes must not change during the run (`check_trust_digest_unchanged`, N31).
- Identity checks, where run, follow design section 3.2 and refuse
  `PROJECT_ROOT_STALE`, `PROJECT_IDENTITY_STALE`, `PROJECT_IDENTITY_UNVERIFIED`
  or `PROJECT_GITHUB_IDENTITY_MISMATCH` (proposed).
- Design section 7 (O3) settles the caching point: identity results are not
  cached and no local mutation runs offline, so each re-validation queries
  identity afresh. The interval between an identity check and any later remote
  write remains an unclosed risk that section 7 leaves to be decided before
  external writes are enabled.
- No cross-project effect and no fallback to the legacy file or another
  project.

### Options

| Option | What changes | Risk | Cost |
|---|---|---|---|
| A. Keep the operation refused | Nothing | Users cannot check a project's standing; the O7 gap remains | No runtime cost; goal unmet |
| B. Read-only check with a reported result and no persistent record | Nothing persisted | Not auditable; each run repeats identity queries; a transient failure is indistinguishable from a stale project later | One shared or exclusive lock; one GitHub identity query per run; no writes |
| C. Read-only check that persists a result record | A new result store, location and lifetime `UNKNOWN` | Stale results can be mistaken for current evidence; overlaps the acceptance record; retention and pruning are `UNKNOWN` | New store and lock, write per run, retention policy |
| D. Check and, on a mismatch, adopt the current file by updating the registry digest | One registry replacement | A manual edit becomes trusted without review; consent lapses because the digest changes; this is effectively an update | One registry replacement, no trust-file write; no implementing transform exists |

### Interrupted-run state

Option B writes nothing, so an interruption leaves the old registry and any
pre-existing digest mismatch unchanged. Option C's storage is `UNKNOWN`; with
`write_project_file` it would leave either the old or the new record plus at
most a temporary file that the call attempts to remove. Option D replaces only
the registry digest and never the trust file: an interruption before the
registry replacement leaves the pre-existing `PROJECT_TRUST_DIGEST_MISMATCH`
(N10), and one after it leaves the current file adopted with the registry
digest rewritten. Update option B's trust-file replacement window does not
apply to option D.

### Unknowns

- Whether re-validation is required to be read-only.
- Whether it may adopt a changed file, or must refuse until an explicit
  update.
- What a persisted result record is, where it lives, and how long it lasts.
- Which lock mode a read-only re-validation takes and whether the identity
  query is required when only the digest is checked.

## 5. Operation: unregister a project

### State touched

| State | Where | Read-file fact |
|---|---|---|
| Registry record | `registry.json` `projects.<key>` per `project_registry_update.update_registry` | `update_registry` cannot remove a record; no removal transform exists. |
| Project directory and trust file | `projects/<key>/` per `project_paths.registry_paths`; design section 2.3 | After removal the directory is an orphan; llmtool neither adopts nor deletes it; the user removes it manually. |
| Consent records | `external_write_authorization.check_external_write` | The check takes no registry input, so a stored record that matches the key and digest and lists the operation would still return `allowed` after unregistration; storage is `UNKNOWN`. |
| Acceptance records | Design O6 | Whether unregistration removes them is `UNKNOWN`; no removal function is in the read files. |
| D6 and Task records | A13.3; design section 5.3 | Whether they block unregistration or must be unbound is `UNKNOWN`; no unbind function is in the read files. |
| Registry empty state | Design section 2.2 | The registry is absent only before the first successful registration or migration, when `projects/` is also absent or empty. Whether the last removal deletes `registry.json` or leaves an empty `projects` map is `UNKNOWN`. |
| Registry lock | `project_registry_lock.acquire_registry_lock` | Exclusive for the writer; one registry replacement is the commit point. |

### Invariants

- Only the named key is removed; other project records are unchanged.
- The registry remains valid under `check_registry` after removal;
  `check_registry` accepts an empty `projects` map. Whether the last removal
  deletes `registry.json` or leaves that empty map is a separate choice
  (`UNKNOWN`).
- No deletion of user data by default: leaving the directory as an orphan
  follows design section 2.3. Deleting it is a separate confirmed act.
- A removed key cannot be reused while its `projects/` entry remains: a new
  key that equals an entry after case folding, including an orphan, refuses
  `PROJECT_KEY_COLLISION` (N2).
- Unregistration alone does not lapse stored consent: `check_external_write`
  compares only its arguments. Whether consent must be revoked separately is
  a question below.
- Runs under the exclusive registry lock; the commit is the registry
  replacement.

### Options

| Option | What changes | Risk | Cost |
|---|---|---|---|
| A. Keep the operation refused | Nothing | Users cannot retire a project or release a key; the O7 gap remains | No runtime cost; goal unmet |
| B. Remove the registry record only, leaving directory, trust file and all records | One registry replacement | Orphan blocks key reuse (N2); stale consent still permits external writes if its matching digest is supplied; disk is not reclaimed | One exclusive lock and one registry replacement; manual cleanup left to the user |
| C. Remove the record, then delete the project directory and trust file with explicit confirmation | Registry replacement plus deletion after the commit | Irreversible deletion of user data, against the no-deletion default; consent, acceptance and D6/Task records are still untouched; an interruption after the commit leaves a removed record with files partially deleted or an orphan | Extra confirmation and a destructive step; no atomicity across the registry and the directory |
| D. Remove the record and also clear consent, acceptance and D6/Task bindings | One registry replacement plus changes to stores outside the read files | Destructive to evidence and leases; may strand live D6 work; required functions and formats are `UNKNOWN` | `UNKNOWN` number of stores and locks; irreversible |

### Interrupted-run state

Option B: before the registry replacement the project is still registered and
usable; after it the directory and trust file are an orphan, with at most a
temporary file that a failed write attempts to remove. Option C: if deletion runs
before the registry replacement, an interruption leaves the registry pointing
at a missing trust file, which must refuse `TRUST_MISSING` (N9); if deletion
runs after, an interruption leaves a removed record with files partly deleted
or an orphan. Option D is `UNKNOWN` beyond the registry commit. Whether
removing the last record also removes `registry.json` atomically is `UNKNOWN`.

### Unknowns

- Whether the project directory must be deleted, and by whom.
- Whether consent, acceptance and D6/Task records block or survive
  unregistration, and where consent is stored.
- Whether the last unregistration deletes the registry or leaves an empty
  map.
- Whether key reuse while an orphan remains is intended (O7 lists key reuse;
  N2 currently refuses).

## 6. Operation: roll back a committed migration

### State touched

| State | Where | Read-file fact |
|---|---|---|
| Migration marker | `registry.json` `legacy_migration` per `project_registry_update.update_registry`; design section 5.2 | Marker has exactly `project_id` and `legacy_trust_sha256`; `update_registry` copies an existing marker unchanged when called without a migration digest, so no transform clears it. |
| Migrated project record | `registry.json` `projects.<key>` | Removal or retention is the choice under test; no removal transform exists. |
| Project directory and trust file | `projects/<key>/trust.json` per `project_paths.registry_paths` | Retention leaves a registered or orphan record; deletion is a separate destructive act. |
| Legacy trust file | `trust.json`; design sections 5.2, 5.3 | Migration does not edit, rename or delete it; `legacy_trust_sha256` records the bytes migrated. |
| D6 and Task records | A13.3; design section 5.3 (N34) | With the marker cleared, a record without `project_id` no longer qualifies for the marker-plus-digest binding and refuses `PROJECT_RECORD_UNBOUND`. Records created after migration carry `project_id` explicitly. |
| Consent and acceptance records | `external_write_authorization.check_external_write`; design O6 | Whether rollback removes or re-anchors them is `UNKNOWN`. |
| Registry lock | `project_registry_lock.acquire_registry_lock` | Exclusive; the marker and project record are committed by the same registry replacement (design section 5.2). |

### Invariants

- The marker and the project record change in one registry replacement; the
  registry must still satisfy `check_registry` and `validate_migration_marker`
  (the marker may be `null`, design section 2.2).
- The legacy file is untouched, and no operation claims the legacy bytes are
  the migrated bytes unless their digest equals `legacy_trust_sha256`.
- No cross-project effect; records created after migration with explicit
  `project_id` are not made bound or unbound by the marker.
- After the marker is cleared, a legacy entry point may proceed only when the
  registry has `legacy_migration` equal to `null` and the per-operation legacy
  separation check passes (design section 5.1). If the migrated project
  remains registered with the same repository or overlapping roots, that
  check refuses `PROJECT_IDENTITY_COLLISION` (N26), or
  `PROJECT_UNIQUENESS_UNVERIFIED` (N27) when a required value cannot be
  checked.
- No deletion of user data by default; the legacy file stays, and the project
  directory follows the orphan rule unless explicitly deleted.
- Runs under the exclusive registry lock. N31 binds a migration's legacy
  bytes from load to commit, and the design defines no rollback read of the
  legacy bytes. Whether rollback re-reads them and compares them with the
  recorded digest, and whether a digest that changes during rollback is
  refused, is `UNKNOWN`.

### Options

| Option | What changes | Risk | Cost |
|---|---|---|---|
| A. Keep the operation refused | Nothing | A mistaken or unwanted migration cannot be reversed; the O7 gap remains | No runtime cost; goal unmet |
| B. Clear the marker only, keep the project record and files | One registry replacement | Legacy entry points may resume, but the still-registered project makes the legacy separation check refuse; legacy-bound records become unbound and refuse N34; consent is unchanged | One exclusive lock and one registry replacement; no implementing clear-marker transform exists |
| C. Clear the marker and remove the migrated project record, leaving its directory as an orphan and the legacy file untouched | One registry replacement | The orphan blocks key reuse (N2); unbound legacy records refuse; stored consent remains; the project disappears from the registry | One registry replacement plus manual cleanup; destructive to registry state only |
| D. Clear the marker, remove the record, and delete the project directory, trust file and project-bound records with explicit confirmation | One registry replacement plus deletion across several stores | Irreversible loss of trust, D6/Task and evidence data; against the no-deletion default; an interruption can leave a half-removed project; required functions and formats are `UNKNOWN` | Multiple confirmations and steps; no atomicity across stores |
| E. Keep the marker but revert the project record to the legacy values | One registry replacement | Does not undo the registration; the project digest changes, so consent lapses; the meaning of a marker whose project no longer holds the migrated values is `UNKNOWN` | One registry replacement plus revalidation; semantics `UNKNOWN` |

### Interrupted-run state

Options B to E commit at one registry replacement: before it the marker is
still set and the project still migrated; after it the new marker and record
state is in place, with at most a temporary file that a failed write attempts
to remove. Option D can leave
a registered project with a missing trust file (`TRUST_MISSING`) if deletion
runs before the registry replacement, or a removed project with files partly
deleted if it runs after. Whether rollback must refuse when the legacy bytes
no longer match the recorded digest is `UNKNOWN`, so the resulting legacy
entry-point state in that case is `UNKNOWN`.

### Unknowns

- Whether rollback must verify that the legacy bytes still equal
  `legacy_trust_sha256`, and what it refuses if they do not.
- Whether rollback may run when records created after migration carry an
  explicit `project_id`, or whether they must first be dealt with.
- Whether the project record, directory, trust file, consent and acceptance
  records are kept or removed.
- Whether the key may be reused after rollback, and who confirms rollback.
- Whether rollback can be performed more than once or replayed.

## 7. Questions an Advisor ruling must settle

1. For update, which fields may change (trust values, policy, roots, identity
   or key), and must the repository and root identity checks of design
   section 3.2 be rerun and re-recorded as part of the update?
2. Is replacing an existing project's trust file compatible with "no deletion
   of user data by default", or must the prior trust bytes be retained, and
   if so where and for how long?
3. Does a trust digest change invalidate acceptance records as it does
   external-write consent, and where are acceptance records stored and by
   which function?
4. Must an update be committed by a single registry replacement together
   with the new trust bytes, and if not, which intermediate
   `PROJECT_TRUST_DIGEST_MISMATCH` state is acceptable and how is it repaired?
5. Is re-validation required to be read-only, or may it persist a result;
   if persisted, where, with what lifetime, and may it adopt a manually
   changed file by rewriting the registry digest?
6. Which lock mode does a read-only re-validation take, and given that section 7
   (O3) forbids caching, does every re-validation require a fresh GitHub
   identity query or only a digest comparison?
7. Does unregistration remove only the registry record and leave the orphan
   directory per design section 2.3, or must the directory and trust file be
   deleted, and with what confirmation?
8. Does unregistration revoke stored external-write consent, and if so what
   clears or invalidates a record that `check_external_write` evaluates
   without any registry input?
9. May a key be reused after unregistration while its `projects/` entry
   remains, given that N2 currently refuses any key equal to an entry
   including an orphan; and is key reuse in scope for O7?
10. After the last project is unregistered, is `registry.json` removed or kept
    with an empty `projects` map (which `check_registry` accepts)?
11. Must rollback verify that the legacy bytes still equal the recorded
    `legacy_trust_sha256`, and what is refused if they do not?
12. Does rollback clear only the marker, also remove the migrated project
    record, or also delete the project directory, trust file, consent and
    acceptance records; and what happens to records created after migration
    with an explicit `project_id`?
13. After rollback, may legacy entry points resume while the migrated project
    remains registered, or must rollback require its removal so the legacy
    separation check can pass?
14. Who authorizes update, re-validation, unregistration and rollback, in
    what record, scope and expiry (O5), and does an update require
    external-write consent to be reissued?
15. What interrupted intermediate state is acceptable for each operation,
    given that design section 2.3 and section 6 describe only a new-project
    write and not the replacement or removal of existing state?
