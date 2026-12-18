# A13.0 Owner anchors: where the owner-literal values live

Status: design note, proposal only. No code is changed by this note.
Tracking: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793), Owner direction in issue 2793 comment 7298571613 ("do not hard-code").
Scope: docs only. Code is named by file and function, never by line.

## 1. Purpose

The #369 owner-literal guard (`tools/llmtool/tests/test_owner_literal_guard.py`, the `ALLOWLIST` dict) lists the Owner-specific literals production Python is still allowed to hold. The Owner wants that list empty. It has three groups of entries:

| Label in the guard | Where (per the guard's keys) | What it holds |
| --- | --- | --- |
| `GITHUB_LOGINS` | `github_identity.py`, the `_GITHUB_LOGINS` tuple | the Owner login and the AI login |
| `GW_AGENT_POLICY_REFS`, `TRIAGE_AUTHORIZER` | `worker_dispatch.py`, `test_triage_worker.py` | the #120 issue anchor, one specific #120 comment anchor, and a repository URL prefix |
| `RETAIN_RELEASE_REFS` | `scripts/d6_worktree_lifecycle.py` | the #289 and #529 issue alternation |

The last two files are not in this Task's read paths. What the guard's allowlisted line text shows is all that is known about them here (see section 8).

This note decides, with options and one recommendation each:

* (a) where the logins and the #120, #289 and #529 anchors live;
* (b) how the Owner's existing trust file is migrated without a fail-closed outage, and who writes it;
* (c) what happens to every trust-digest consumer;
* (d) how the monitor gets the identity.

Facts come only from the files read for this Task. Anything else is marked UNKNOWN.

## 2. Facts

Each fact names its source.

### Trust schema and loader (`trust.py`)

* **F1. The schema is closed at every level.** `_validate_schema` calls `_exact` on the top level (`schema_version`, `canonical_root`, `workspace_root`, `tasks_root`, `repository`, `ci_trust`, `tools`). It also calls `_exact` on `repository` (`slug`, `allowed_origins`, `approval_refs`) and on `approval_refs`. Any extra key gives `TRUST_SCHEMA_INVALID`. `schema_version` must be the int 1, otherwise `TRUST_SCHEMA_VERSION_UNSUPPORTED`. Code that predates a new key therefore refuses the whole file, whether the key is optional or not.
* **F2. `approval_refs` holds only four fields.** They are `reviewer_host_policy_issue`, `worker_dispatch_issue`, `worker_dispatch_evidence_pr` (ints, 1 to 10^9) and `retain_release_issues` (a list of 1 to 8 ints). There is no field for GitHub logins or a comment id. `retain_release_issues` already exists.
* **F3. The digest covers the whole file.** `load_trust` sets `TrustConfig.sha256` to the SHA-256 of the raw file bytes, so any change to the file, even whitespace, changes it. `_binding` hashes only `canonical_root`, `workspace_root`, `tasks_root`, `slug` and `allowed_origins`. `TrustConfig` has a fixed field list and is built with a literal `schema_version` of 1. With `home=None` the result is cached for the process in `_TRUST_CACHE`.
* **F4. `load_trust` validates the whole file.** It runs `_validate_schema`, `_validate_roots` and `_validate_tools`, which touch the filesystem. It also refuses a non-POSIX platform, a root user, and a euid that differs from the uid. A login read through `load_trust` would therefore fail if any unrelated field failed.
* **F5. `trust.py` imports only the standard library:** `dataclasses`, `hashlib`, `json`, `os`, `pathlib`, `pwd`, `re`, `stat`, `subprocess`, `sys`, `types`.
* **F6. The reader is pinned to one file name.** `_read_trust_bytes` is hard-wired to `<home>/.config/llmtool/trust.json`. It requires private ancestors (the last directory 0700), refuses any ancestor containing `.git`, and requires the file to be 0600 with one link, at most 16 KiB, and unchanged during the read. The reader and the roots check sit between `BEGIN`/`END` markers named `llmtool-trust-reader v1` and `llmtool-trust-roots v1`. Whether another file holds a copy that a test compares is UNKNOWN, because only `trust.py` was read.

### The trust CLI (`trust_cli.py`)

* **F7. `_init` rebuilds the document from fixed keys.** It carries `schema_version` 1, the roots and repository identity inferred from the checkout, `approval_refs` and `ci_trust` from the draft, and `tools` from the draft or a default. Nothing else from the existing file is copied forward. A `--replace` therefore drops any top-level key that `_init` does not know.
* **F8. `--replace` has preconditions.** It needs `load_trust(home)` on the current file to succeed (otherwise `TRUST_ROTATION_UNCONFIRMED`). It needs `--confirm-rotation` to equal `current.sha256`. It needs the running checkout to equal `current.canonical_root`. Without `--replace`, an existing file gives `TRUST_EXISTS`. `_init` validates the new document, writes atomically, reloads with `load_trust` and `verify_repository`, and restores the previous bytes if that fails. It prints the new `trust_sha256` and `affected_active_records`.
* **F9. `_affected_active_records` ignores a digest-only change.** It counts D6 registry records in state `ACTIVE`, `REVIEW_PENDING` or `REPAIR` whose `trust_sha256` or `trust_binding_sha256` is absent, or whose binding differs from the new binding. A record whose digest is stale but whose binding matches is not counted. Who compares a record's stored `trust_sha256` is UNKNOWN (the D6 lifecycle script was not read).
* **F10. The CLI cannot tell a human from an AI session.** `_init` checks only a non-root uid, the trusted checkout, and the confirm digest. "The Owner writes the file" is a procedure, not something the code enforces.

### Consumers of the digest

* **F11. External-write authorization.** `check_external_write` requires `record['trust_sha256']` to equal `current_trust_sha256`. Otherwise it returns `REFUSE_TRUST_MISMATCH` ("the authorization lapsed"). The record's key set is exact (`REQUIRED_KEYS`). `gate_external_write` passes the result through. `prompt_external_write_consent` writes whatever digest it is given into a new record. Where callers get `current_trust_sha256` is UNKNOWN, because these functions are pure.
* **F12. Project registry.**
  * `update_registry` stores `sha256(trust_bytes)` for a project.
  * `check_project_selection` compares `sha256(trust_bytes)` with the registered digest (`PROJECT_TRUST_DIGEST_MISMATCH`).
  * `check_legacy_operation_separation` runs that check for every registered project and turns any `TrustError` into `PROJECT_UNIQUENESS_UNVERIFIED`.
  * `check_registry` and `validate_migration_marker` check only the format of the digests, including the marker field `legacy_trust_sha256`.
  * `check_trust_digest_unchanged` compares start and end byte digests (`TRUST_CHANGED_DURING_RUN`).
  * Which file the registry's `trust_bytes` are is not stated in these files; they are called "the trust file", "a project trust file" and "the legacy file". Whether any of them is the Owner's `trust.json` is UNKNOWN. Where the marker's `legacy_trust_sha256` is compared is UNKNOWN.
* **F13. `task_submission_cli.py` (stated by the Task, file too large to read).** Its bootstrap trust digest loader function and that function's one caller use the trust digest. What the callee does with it is UNKNOWN.

### GitHub identity and the monitor

* **F14. `github_identity.py` is stdlib-only and unvalidated at the accessors.** It imports `dataclasses`, `pathlib` and `re`. `owner_login()` and `ai_login()` return `_GITHUB_LOGINS` entries and cannot fail today. The pattern check and the "must differ" check run only inside `github_identity(home)`, which raises `GitHubIdentityError` with code `GITHUB_IDENTITY_INVALID`. The home path argument is used only for the AI gh config directory.
* **F15. The monitor loads that file by path.** `_load_github_logins` in `scripts/llmtool_monitor.py` uses `importlib.util.spec_from_file_location` on `tools/llmtool/llmtool/github_identity.py` under a private module name, "without importing llmtool". `_github_identity_state` catches every exception and returns an empty login set, an owner of `None`, and a status line saying marker trust is disabled. It runs once, at import time. A relative import inside `github_identity.py` would fail under that private name.
* **F16. The monitor already has a checkout-package loader.** `_resolve_main_incident_store` puts `tools/llmtool` on `sys.path`, drops a mismatching `llmtool` from `sys.modules`, imports the module, checks the loaded `__file__` against the expected file, and returns `None` on any failure. What running `llmtool/__init__.py` does in the monitor's interpreter is UNKNOWN. The content and landing state of the "monitor venv fix" are UNKNOWN (stated by the Task, not in the read files).
* **F17. The guard needs the real AI login.** `test_production_python_has_no_new_owner_literal` calls `github_identity.ai_login()` and asserts it is non-empty, because `find_hits` adds the AI login as a scan rule. Its docstring says the test reads no `trust.json`, starts no subprocess and uses no network. A stale allowlist entry fails the test, so each entry must be deleted in the same change that removes its line. The guard does not scan `tests/`.
* **F18. CI can be hosted.** `ci_trust.mode` may be `github-hosted`, in which case a CI job has no Owner home directory.

## 3. (a) Where the values live

### 3.1 Logins and #120

**Option A1. An optional top-level `github_logins` block in `trust.json` (the earlier run's Option A).** The schema version stays 1 and the validator accepts the key being absent.

* For: one Owner artifact, one hardened reader, and the logins fall under the trust digest, so changing a login would lapse consents.
* Against, from F1: once the Owner writes the key, every code version that does not know it refuses `trust.json` with `TRUST_SCHEMA_INVALID`. Every worktree and process reads the same per-user file at its own source SHA. From F7: a later `trust init --replace` silently drops the block unless `_init` is extended. From F4: login resolution depends on unrelated trust fields.

**Option A2. `schema_version` 2 with a required block.** The loader accepts 1 and 2 during the transition.

* For: an explicit marker of whether migration happened.
* Against: it has the same flag-day as A1 (old readers get `TRUST_SCHEMA_VERSION_UNSUPPORTED`). If the new code requires the block, F8 deadlocks the CLI path: `--replace` needs `load_trust` on the current file, which would now fail, so only a hand edit remains.

**Option A3. A separate Owner-controlled file next to `trust.json`.** The file name `owner-anchors.json` is a proposal. It is read from the same private directory with the same hardening as F6, by a new stdlib-only reader module.

* For: `trust.json` is untouched, so old code is unaffected (it does not read the file), the digest does not change, `trust init --replace` cannot drop the values, and a single code change is possible.
* Against: a second hardened reader, either by generalizing the file name in the `llmtool-trust-reader v1` block (see F6 on copies) or by copying it. The logins are not under the trust digest. That is the status quo: today they are code literals and are in no digest.
* Proposed content:
  * `schema_version` (int 1);
  * `github_logins` with `owner` and `ai`, each matching the pattern in F14 and the two being different;
  * `gw_agent_policy` with the #120 issue number and, only if the implementer confirms the specific comment anchor is still needed, its comment id.
  * The key set is exact, like `trust.json`. The loader fails closed with `GITHUB_IDENTITY_INVALID` for logins.

**Recommendation: A3.** It is the only option where writing the live value cannot break any existing reader (F1), and it avoids the `_init` trap (F7). A1 stays the fallback if the Owner prefers one file. Section 5.2 gives the extra steps it needs.

### 3.2 The #289 and #529 anchors

`approval_refs.retain_release_issues` (F2) already is a list of issue numbers for retain-release, so the schema needs no change. Whether the Owner's live file lists 289 and 529 in it is UNKNOWN, and the digest effect depends on the answer.

* UNKNOWN: whether `d6_worktree_lifecycle.py` already reads the field. One of its allowlisted lines builds its pattern from `trust["slug"]`, so it may read trust. The 289/529 literal line is separate, and the reason it remains is not visible.
* The field is required by the schema (1 to 8 ints, F2), so the live file has some value there. Only its content is UNKNOWN.

**Options.**

* **R1. The live field already lists 289 and 529.** Use it. `trust.json` bytes do not change, so no digest effect.
* **R2. The field lacks them; rotate `trust.json` with `trust init --replace`.** Per F7 and F8 the Owner supplies a full draft (all existing `approval_refs` values plus the added numbers), confirms the old digest and runs it from the trusted checkout. The raw bytes change, so the digest changes and every consumer in the second column of the section 6 table applies. The binding changes only if the roots, slug or origins change, which a rotation from the same checkout does not do (F7). Even a draft with unchanged content may change the bytes, because `_init` writes its own formatting (sorted keys, indent 2). Whether the live file already has that form is UNKNOWN.
* **R3. The field lacks them; hold them in the anchors file (A3).** An optional `retain_release_issues` list (1 to 8 ints) in `owner-anchors.json`, written by the Owner, read by the retain-release code as a supplement to the trust field. `trust.json` is untouched, so no digest effect. Cost: two homes for one kind of value, and the implementing Task must define how the lifecycle script combines them (UNKNOWN; it was not read). A union must not widen what the trust field permits for any other purpose.

**Recommendation: a preflight decides, and the default avoids a digest change.**

1. The Owner preflight (section 5.2, step 3) reports, with no values printed, whether the live field already covers 289 and 529. This needs a new status line, because `_show` prints no `approval_refs`.
2. If yes: R1. No digest effect, nothing to write.
3. If no: R3, so the "no consumer re-keys or lapses" result of section 6 stays true on every branch. R2 is the alternative only if the Owner wants one source of truth and accepts the re-consent cost in section 6.2.

### 3.3 The #120 anchors

The guard shows two uses. One is a reference to the #120 issue and a specific comment under it (`worker_dispatch.py`). The other is a pattern that accepts any comment under #120 (`test_triage_worker.py`). The repository URL prefix needs no new value, because `repository.slug` already exists.

* **Option 1: reuse `approval_refs.worker_dispatch_issue`.** This works only if its live value is 120. That is UNKNOWN.
* **Option 2: store the #120 number, and the comment id if still needed, in the anchors file** (the `gw_agent_policy` block in 3.1).

**Recommendation: Option 2**, unless the Owner confirms `worker_dispatch_issue` is the #120 anchor. A specific comment id has no home in `approval_refs` either way.

## 4. (d) How the monitor gets the identity

**Option d1. Import `llmtool` from the checkout, the way `_resolve_main_incident_store` does.** The monitor calls `github_identity`, which uses a normal relative import of the reader.

* For: one import path, no path-loading code in `github_identity.py`.
* Against: it depends on the monitor venv fix (UNKNOWN) and on what `llmtool/__init__.py` runs in the monitor (UNKNOWN).

**Option d2. Keep the by-path load, but load the reader module itself.**

* The reader is stdlib-only, as `trust.py` is (F5).
* `_load_github_logins` in the monitor loads it by path and calls it. This also keeps relative imports out of `github_identity.py`. That file keeps a normal import of the same reader when used as a package.
* The monitor's existing fail-closed handling (F15) still applies: any failure disables marker trust and shows the status line, and the monitor does not crash.
* A guard test that the reader imports only the standard library should accompany it (location UNKNOWN; proposal).

**Option d3. Give `github_identity.py` its own by-path fallback.** `github_identity` would load the sibling reader by path when it has no parent package. This keeps the monitor loader unchanged, but the module then has two import modes and, with `trust.py`, two copies of its process cache.

**Option d4. A derived public-safe file written by llmtool.** A new cross-process artifact, more surface, and no benefit over d2.

**Recommendation: d2 now; switch to d1 when the venv fix has landed.** Switching to d1 means deleting the by-path branch. This Task should not wait on the venv fix, whose timing is UNKNOWN, and d2 degrades safely if the file is absent. The monitor reads the logins once, at import, so an Owner edit needs a monitor restart. The same holds for the process cache in any llmtool process.

## 5. (b) Migration without an outage, and who writes

### 5.1 If the values go into `trust.json` (A1 or A2)

A single change cannot both accept and require the new key. Old readers refuse a file that has the key (F1). New code with no fallback refuses a file that lacks it. So the Owner can write the key only after every reader version accepts it, and the code can drop its literals only after the Owner has written it. That forces two merges with an Owner step between them:

1. Merge a loader that accepts the optional block and extends `_init` to carry it (F7). `github_identity` still uses its literal, so the allowlist entry stays.
2. Owner writes the block (see 5.3), after the PM confirms no active worktree runs code that predates step 1.
3. Merge the change that removes the literal and the allowlist entries.

The block must not be required by the loader at step 1. A required block would deadlock `--replace` (F8). Under this path, digest effects follow section 6.

### 5.2 If the values go into the anchors file (A3, recommended)

The live `trust.json` is not migrated at all.

1. Owner decision, relayed in PM chat and recorded by the PM as a relayed comment (`actor=PM`), approving the file name and values.
2. Owner creates the anchors file on every host that runs llmtool or the monitor. The host list is UNKNOWN. It includes at least the host running the monitor and the host where the PM runs tests.
3. A read-only preflight on each host reports OK or a code, and never prints the values. It also reports whether the live `retain_release_issues` already covers 289 and 529, which selects R1 or R3 (section 3.2). The check could be a new `trust` subcommand, or an extension of `_show`. The PM records its output in the PR.
4. Merge one change: the reader, `github_identity` using it, the removed literals, and the removed allowlist entries.

A fully mechanical pre-merge check against a private home file is not available. CI may run on hosted runners (F18), which have no Owner home. The guard on a missed preflight is therefore twofold:

* it is a PM merge precondition, with the evidence in the PR;
* the code fails closed. A missing or invalid file gives `GITHUB_IDENTITY_INVALID` for every login check, and the monitor disables marker trust. Nothing is trusted by mistake.

### 5.3 Who writes it

The Owner's `trust.json` is Owner authority, and the same holds for the anchors file. The CLI cannot enforce that (F10), so the rule is a procedure:

* The Owner decides in PM chat; the PM records it as a relayed comment.
* An Owner-run command does the write. It should follow `_atomic_create`: private directory, mode 0600, never overwrite silently, refuse root.
* The preflight output is the confirmation.
* No Developer or Reviewer session writes under the home directory.
* Whether an AI session may run the command on the Owner's behalf is a policy question for the Owner. UNKNOWN: whether AGENTS.md already says.

## 6. (c) Effect on every trust-digest consumer

**Options.**

* **c1. Re-key.** The digest changes and consumers pick up the new value.
* **c2. Lapse.** The digest changes and old records stop matching.
* **c3. Exclude the new block from the digest.** The digest would be computed over a canonical form without the block.
* **c4. Leave `trust.json` alone.** This is available only with A3.

**c3 is rejected.** Three places hash raw bytes independently: `load_trust`, the rotation double check in `_init`, and `check_project_selection` with `update_registry`. All would need one shared function. Defining the digest as "raw bytes when the block is absent, canonical form when present" is not stable. Excluding the logins would also mean an Owner edit lapses nothing, although they are trust anchors.

**Recommendation: c4, with A3, and with R1 or R3 for the #289 and #529 anchors (section 3.2).** On those paths `trust.json` bytes, `sha256` and `binding_sha256` do not change, so no consumer re-keys or lapses. The claim is conditional on that choice. It does not hold if the Owner picks A1, A2, or R2 (a rotation to add 289 and 529). In those cases c1 and c2 apply together and the third column shows the effect. The binding is not affected by a login-only change, because the logins are not among its inputs. A rotation from the same checkout (R2) keeps the binding too (F7).

### 6.1 Digest effects by branch

| Branch | `trust.json` bytes | `sha256` | `binding_sha256` | Handling |
| --- | --- | --- | --- | --- |
| A3 with R1 | unchanged | unchanged | unchanged | none |
| A3 with R3 | unchanged | unchanged | unchanged | none; the Owner writes only the anchors file |
| A3 with R2 | rewritten by `trust init --replace` | changes | unchanged (same checkout) | section 6.2 |
| A1 or A2 | rewritten | changes | unchanged | section 6.2, plus the two-merge order in section 5.1 |

### 6.2 Handling when the digest changes (R2, A1, A2)

* **Order.** The Owner rotates only when no run is active, because `check_trust_digest_unchanged` refuses a run that sees the file change. The rotation uses `--confirm-rotation` with the old digest (F8). The PM records the new `trust_sha256` and `affected_active_records` printed by `_init`.
* **Lapse (c2), with no code change.** Every stored external-write authorization gives `REFUSE_TRUST_MISMATCH` (F11). Each project needs a fresh consent through `prompt_external_write_consent`. The PM must tell the Owner this before the rotation, because it is the cost of R2, A1 and A2.
* **Re-key (c1), automatic.** `load_trust`, `_show`, new `update_registry` entries and new consent records take the new digest at their next call. Process caches (`_TRUST_CACHE`) need a restart to see it.
* **Not covered by this note (UNKNOWN).** Existing D6 registry records keep the old `trust_sha256`; `_affected_active_records` does not count them when the binding is unchanged (F9). Who compares that field is UNKNOWN. The registry digest checks (`check_project_selection`, `check_legacy_operation_separation`) and the migration marker `legacy_trust_sha256` are affected only if the registry's trust bytes are the Owner file (F12, UNKNOWN). The implementing Task must resolve both before choosing R2 or A1/A2.

| Consumer (file, function) | Under the recommendation (A3 with R1 or R3) | If the trust.json bytes change (A1, A2, or R2) |
| --- | --- | --- |
| `trust.py` `load_trust` (`sha256`, `binding_sha256`) | none | new `sha256`; `binding_sha256` unchanged |
| `trust_cli.py` `_init` (rotation confirm, printed digest) | none | the confirm digest must be the old one; the new one is printed. For A1 or A2, `_init` must carry or require the block (F7). For R2 the draft must carry every existing `approval_refs` value |
| `trust_cli.py` `_show` | none for the digest. Add a preflight status line (OK or code, no values) for the anchors file and for whether `retain_release_issues` covers 289 and 529 | prints the new digest |
| `trust_cli.py` `_affected_active_records` | none | counts by binding, so a login-only change adds nothing; stale stored digests in D6 records are not counted (F9) |
| `external_write_authorization.py` `check_external_write` | none | every stored authorization gives `REFUSE_TRUST_MISMATCH` until consent is given again |
| `external_write_gate.py` `gate_external_write` | none | same, passed through |
| `consent_prompt.py` `prompt_external_write_consent` | none | new records carry the new digest; each project must re-confirm with `yes <project key>`. The number of projects is UNKNOWN |
| `project_selection.py` `check_project_selection` | none | `PROJECT_TRUST_DIGEST_MISMATCH` only if the registered bytes are the Owner file; UNKNOWN (F12) |
| `project_registry_update.py` `update_registry` | none | new entries hash the new bytes; existing entries unchanged |
| `legacy_operation_separation.py` `check_legacy_operation_separation` | none | `PROJECT_UNIQUENESS_UNVERIFIED` for a mismatching project, under the same condition |
| `project_key.py` `check_registry` | none; format only | none; format only |
| `project_migration_marker.py` `validate_migration_marker` | none; format only | the marker's `legacy_trust_sha256` would pin the old digest if the legacy file is the Owner file; where it is compared is UNKNOWN |
| `project_operation_checks.py` `check_trust_digest_unchanged` | none | `TRUST_CHANGED_DURING_RUN` if the Owner writes the file during a run; write only when idle |
| `task_submission_cli.py` bootstrap trust digest loader and its one caller (stated) | none | follows the current digest at call time; what the callee compares it with is UNKNOWN |
| D6 registry records (`trust_sha256`, `trust_binding_sha256`, read by `_affected_active_records`) | none | digest field stale; the comparer is UNKNOWN |
| `llmtool_monitor.py` | not a digest consumer. It reads the logins only (section 4) | same |

Not enumerated, UNKNOWN: any digest consumer or `owner_login()`/`ai_login()` caller outside the read files. A caller that expects those accessors never to raise, including at import time, would break once they can fail. The implementer must search for callers before the change.

An extra digest for the anchors file does not fit the consent record. `REQUIRED_KEYS` is an exact key set, so a second digest would change the record format and lapse all records. It is not recommended.

## 7. Guard test consequences

These fall outside this Task's write scope and are for the implementing Task.

1. Each of the eight `ALLOWLIST` entries must be deleted in the same change that removes its line, or `stale_entries` fails the test (F17). The `GITHUB_LOGINS` entry goes with the literal tuple.
2. The guard's AI-login scan rule uses the real login through `github_identity.ai_login()` (F17). Once the login is private, the test can no longer know it without reading the home file, which its docstring says it never does. Hosted CI has no Owner home file (F18), so a scan that needs the file would stop detecting a hard-coded bare AI login on exactly the runs that gate a merge, while still passing. That is not acceptable; the scan must stay effective with no file.

   **Options.**

   * **G1. Require the identity source.** The test fails when the reader cannot supply the AI login. The scan is never weakened, but a hosted CI job that has no Owner home file goes red. This is workable only if CI can be given the file or the value. Whether it can, and how without storing the login in the repository, is UNKNOWN (F18; no CI file was read).
   * **G2. A committed fingerprint, plus a cross-check where the file exists.** The test fixture holds a SHA-256 digest of each login in lower case, and its string length, not the login. `find_hits` takes the fingerprints as a parameter. For each line and each stored length, it hashes every window of that length (lower-cased) and reports a hit on a match. This is a substring match, as the current `re.escape(ai_login)` rule is, and it needs no home file, so it runs the same on hosted CI and on the Owner's hosts.
     * A second, separate test method loads the real logins through the new reader and asserts that their digests equal the committed fingerprints. This catches a login change that left the fingerprint stale (a stale fingerprint would stop detecting the new login). Where the reader has no file, only this method is skipped, with a visible skip reason. The scan method is never skipped.
     * Against: a digest of a short public name can be recovered by guessing, so it is obfuscation, not secrecy. The Owner decides whether a committed digest is acceptable under "do not hard-code" (UNKNOWN). The fingerprint must be updated in the same change as a login change, and the stale case is caught only on a host where the cross-check runs. Which CI or EC2 hosts have the file is UNKNOWN.
     * The fixture is test code and is not scanned by the guard (F17). A hex digest is not a credential, but it is hex-shaped, so the implementing Task must expect the sensitive screen could flag it. On a refusal the Task returns BLOCKED with metadata only and does not reshape the value (common core rule 5).
   * **G3. A structural rule only.** Flag any string literal that is login-shaped (the pattern in F14) in a position that reads as an identity (for example compared with, or assigned to, a name containing `login`, `author` or `owner`). It needs no value, but it is a heuristic. It would miss a bare login in any other position and would flag generic code, so it cannot replace a scan of the real value.

   **Recommendation: G2.** It is the only option that is effective with no file, needs no CI provisioning and is mechanical. Use G1 in addition where a host does have the reader, as the cross-check above. Do not use G3 as the only rule; it may be added as an extra static rule after the implementer counts its hits on the current tree (UNKNOWN). The unit tests of `find_hits` keep a fake login and compute its digest at run time in the test, so no real login appears in them. One further test proves the scan is effective without a file: it runs `find_hits` with the fixture fingerprints on a line that holds a login whose digest the test builds itself, and expects a hit. The test docstring must be updated, because the cross-check method reads the anchors file through the reader; the scan method still reads no `trust.json`, starts no subprocess and uses no network. The same test must drop `self.assertTrue(login)` on `github_identity.ai_login()` once the accessor can fail (section 6, last paragraph).
   * Extending the fingerprint to the Owner login would also flag it in production Python, which the guard does not do today except through the repository URL rule. How many lines that adds is UNKNOWN; the implementer counts them first.
3. Unit tests must never contain a real login or credential-shaped string. They inject the reader (the same pattern as mocking a screen function) and still check the real validation: pattern, distinctness, `GITHUB_IDENTITY_INVALID`, and the strict key set. They do not weaken production checks.

## 8. UNKNOWN, to be resolved by the implementing Task

* The hosts that need the anchors file.
* Whether the live `trust.json` already lists 289 and 529 in `retain_release_issues` (this decides R1 against R2 or R3, and so whether the digest changes), and whether `worker_dispatch_issue` is the #120 anchor.
* Whether the live `trust.json` bytes already match the formatting `_init` writes (affects whether an R2 rotation with unchanged content still changes the digest).
* How the retain-release code should combine the trust field with an anchors-file supplement (R3).
* How `d6_worktree_lifecycle.py`, `worker_dispatch.py` and `test_triage_worker.py` use their allowlisted lines (not read).
* Where `current_trust_sha256` comes from for the external-write functions, and where the migration marker's `legacy_trust_sha256` and the D6 record digests are compared.
* Whether the registry's `trust_bytes` are ever the Owner's `trust.json`.
* Whether another file carries a copy of the `llmtool-trust-reader v1` block that a test compares.
* What `llmtool/__init__.py` runs in the monitor's interpreter, and the content and timing of the monitor venv fix.
* What `task_submission_cli.py` does with the bootstrap digest.
* Callers of `owner_login()` and `ai_login()`, including any that run at import time.
* Whether AGENTS.md lets an AI session run the Owner write command when the Owner has instructed it.
* Whether the Owner accepts a committed login digest as the guard's fingerprint (section 7, G2), and which CI and EC2 hosts have the anchors file for the cross-check.
* How many production lines the Owner login would add as a fingerprint rule (section 7).

## 9. Summary of recommendations

| Question | Recommendation |
| --- | --- |
| (a) logins and #120 | A3: a separate Owner-controlled `owner-anchors.json` next to `trust.json`, with the #120 values if `worker_dispatch_issue` is not that anchor |
| (a) #289 and #529 | preflight first. If the live `approval_refs.retain_release_issues` already lists them, reuse it (R1). If not, hold them in the anchors file (R3); a `trust init --replace` rotation (R2) is the costly alternative |
| (b) migration | `trust.json` is not migrated. Owner writes the new file on each host first; PM preflight evidence is a merge precondition; the code fails closed. If A1, A2 or R2 is chosen instead, the digest changes and section 6.2 applies; A1 and A2 also need two merges with the Owner write between them |
| (b) who writes | the Owner, after a relayed decision; no Developer or Reviewer session writes under the home directory |
| (c) digest | c4 with A3 and R1 or R3: `trust.json` and its digest unchanged, so no consumer re-keys or lapses. Conditional: under A1, A2 or R2 the digest changes, authorizations lapse and the section 6.2 handling applies |
| (d) monitor | d2 now (by-path load of the stdlib-only reader); d1 once the venv fix has landed |
| guard test (section 7) | G2: the AI-login scan uses a committed digest fingerprint, so it stays effective on hosted CI with no home file. A separate cross-check test compares the fingerprint with the real login where the reader works, and is skipped visibly elsewhere. The scan is never skipped |

## Addendum for step 2: logins in tests and on hosts with no file

This addendum decides how the test suite and any host with no `owner-anchors.json` file behave once `github_identity.owner_login` and `github_identity.ai_login` read the file via `owner_anchors.load_owner_anchors`.

### Facts

* **Current accessors (`github_identity.py`).** `owner_login` and `ai_login` return entries from the module-level `_GITHUB_LOGINS` tuple and cannot fail today. `github_identity` calls `owner_login` and `ai_login`, validates them against `_GITHUB_LOGIN_PATTERN` and distinctness (raising `GitHubIdentityError` with code `GITHUB_IDENTITY_INVALID`), and calls `ai_gh_config_dir`. `ai_gh_config_dir` and `ai_github_env` do not call `owner_login` or `ai_login`.
* **Owner-anchors loader (`owner_anchors.py`).** `load_owner_anchors` reads and validates `<home>/.config/llmtool/owner-anchors.json` via `_read_anchors_bytes` and `_validate_schema`, caches the result in `_ANCHORS_CACHE` when `home` is `None`, and fails closed with `OwnerAnchorsError` (such as `OWNER_ANCHORS_MISSING` when the file or directory is absent, or `GITHUB_IDENTITY_INVALID` for invalid logins). Importing `owner_anchors.py` performs no filesystem I/O. `preflight` and `main` expose a read-only check returning `(exit_code, status_code)` without printing values.
* **Import-time caller and remote test execution (`remote_test_part1.py`).** Module-level `_HOSTED_ACTORS` calls `github_identity.owner_login` and `github_identity.ai_login` at import time. `_ssh_transport` runs `_REMOTE_SCRIPT` on a remote host; `_REMOTE_SCRIPT` runs `python -m unittest discover` as `nobody` (via `nobody_run`) with `HOME` set to a fresh temporary `.home` directory (`nobody_cli` creating `work + "/.home"`), which has no `owner-anchors.json`.
* **Completion module (`task_completion.py`).** `_github_get` calls `github_identity.ai_gh_config_dir`, not `owner_login` or `ai_login`. `collect_github_evidence` uses `reviewer.github_login` from `read_d6_registration`. Whether `task_completion_part1` through `task_completion_part5` call `owner_login` or `ai_login` is UNKNOWN (those files were not read).
* **Identity unit tests (`test_github_identity.py`).** `GitHubIdentityTests.test_configured_values`, `test_logins_are_distinct`, and `test_identity_is_frozen` call `owner_login`, `ai_login`, and `github_identity` without an `owner-anchors.json` file. `test_invalid_or_duplicate_logins_raise_coded_error` patches `llmtool.github_identity._GITHUB_LOGINS`. `test_module_source_has_no_process_or_file_access` asserts that `github_identity.py` source contains none of `subprocess`, `os.environ`, or `open(`.
* **Owner-literal guard (`test_owner_literal_guard.py`).** `OwnerLiteralGuardTest.test_production_python_has_no_new_owner_literal` calls `github_identity.ai_login` and asserts it is truthy before passing it to `find_violations` and `find_hits`. `ALLOWLIST` still holds the `GITHUB_LOGINS` entry for `github_identity.py` `_GITHUB_LOGINS`.
* **Reaching test modules (stated by the Task).** Roughly 200 test modules reach `github_identity.owner_login` or `github_identity.ai_login` (for example, by importing `remote_test_part1.py`). Which specific modules those are and whether they call the accessors only at import time or also at test runtime is UNKNOWN from the read files.
* **No silent fallback (`ROADMAP.md`).** A13.0 exit evidence requires "no silent fallback to the original repository"; Alignment ("Where a run happens is not where tests run") and Execution contract state "nothing is inferred and there is no silent fallback" and "no silent fallback". Product outcome requires that an independent user on a clean Mac or Linux machine does not require the original Owner's paths, credentials, EC2, or GitHub account.

### Remote-host callers

From the read code only:

* **Controller/caller import time (`remote_test_part1.py`).** `_HOSTED_ACTORS` calls `github_identity.owner_login` and `github_identity.ai_login` at module import time on whichever host imports `remote_test_part1.py`.
* **Remote test runner (`remote_test_part1.py`).** `_REMOTE_SCRIPT` does not invoke `llmtool` CLI commands on the remote host; it runs `unittest discover` with `HOME` pointing to an empty temporary `.home` directory. Any discovered test module that imports `remote_test_part1.py` or calls `owner_login`/`ai_login` executes them on that remote host with no `owner-anchors.json`.
* **`task_completion.py`.** `_github_get` calls `github_identity.ai_gh_config_dir` only, not `owner_login` or `ai_login`.
* **Which `llmtool` CLI commands call `owner_login` or `ai_login` on a remote host:** UNKNOWN. Neither `llmtool.py` nor the CLI command modules were in `read_paths`.

### Behavior on hosts with no `owner-anchors.json`

In production (outside tests), `github_identity.owner_login` and `github_identity.ai_login` must **fail closed** when `owner_anchors.load_owner_anchors` raises `OwnerAnchorsError` (for example `OWNER_ANCHORS_MISSING` on a clean install, an unprovisioned remote host, or a hosted CI runner). They must never fall back to `_GITHUB_LOGINS` or infer an Owner identity.

### Options for the test suite

1. **Test-only injection seam in `github_identity` that production code never sets**
   * **Mechanism:** Add an explicit, in-process, test-only override seam in `github_identity.py` (such as a module-level `_TEST_LOGINS` variable with a test-only setter/context-manager helper) that production code never sets and that never reads environment variables or config files. When the seam is unset, `owner_login` and `ai_login` call `owner_anchors.load_owner_anchors()` and fail closed. Pair this with making `_HOSTED_ACTORS` in `remote_test_part1.py` lazy (or setting the seam in test-suite bootstrap before importing `remote_test_part1.py`) so module import does not read disk.
   * **Cost to the ~200 reaching test modules:** Low. If `_HOSTED_ACTORS` is made lazy (or the seam is installed once at test-runner startup), the ~200 reaching test modules that do not directly test `github_identity` need no per-module edits. Only `github_identity.py`, `remote_test_part1.py`, and the tests that directly exercise `github_identity` (`test_github_identity.py`, `test_owner_literal_guard.py`, and any test of `_HOSTED_ACTORS`) need updates.
   * **Security effect:** Production code never sets the seam, so any host without `owner-anchors.json` fails closed. The seam must stay unreachable from environment variables, CLI flags, or files, and a unit/static check should verify no production module calls the test setter. Tests use synthetic logins per the #763 A test data rule.

2. **Per-module `patch` in each reaching test**
   * **Mechanism:** Leave `github_identity.py` with no test seam and add `unittest.mock.patch` (patching `owner_login`/`ai_login` or `owner_anchors.load_owner_anchors`) in each of the ~200 reaching test modules.
   * **Cost to the ~200 reaching test modules:** Very high and brittle. Roughly 200 test modules must be modified and kept updated as new tests import `remote_test_part1.py`. Because `_HOSTED_ACTORS` in `remote_test_part1.py` calls the accessors at import time, `setUp`-level patches would run too late unless `_HOSTED_ACTORS` is also made lazy or every module patches before importing `remote_test_part1.py`.
   * **Security effect:** Strongest production surface (no test-only seam exists in `github_identity.py`), and production fails closed on hosts with no file. High churn across ~200 test files increases review burden and risk of skipped tests.

3. **Keep `_GITHUB_LOGINS` tuple as a fallback when `owner-anchors.json` is missing**
   * **Mechanism:** `owner_login` and `ai_login` try `owner_anchors.load_owner_anchors()` and fall back to `_GITHUB_LOGINS` when `OWNER_ANCHORS_MISSING` (or any `OwnerAnchorsError`) is raised.
   * **Cost to the ~200 reaching test modules:** Zero immediate edits; tests running with an empty `HOME` silently receive `_GITHUB_LOGINS`.
   * **Security effect and Roadmap verdict:** **Rejected.** It directly violates the `ROADMAP.md` rule of no silent fallback (A13.0 exit evidence, Alignment, and Execution contract). On any host with no `owner-anchors.json`, production would silently assume the original Owner's GitHub logins instead of failing closed, keeping `_GITHUB_LOGINS` in `test_owner_literal_guard.py`'s `ALLOWLIST` and breaking clean-user isolation.

### Recommendation and smallest first code piece

* **Recommendation:** Adopt **Option 1** (a test-only injection seam in `github_identity.py` that production code never sets, with fail-closed `owner_anchors.load_owner_anchors` in production) and **reject Option 3**. Hosts without `owner-anchors.json` fail closed in production, while tests use synthetic logins through the test-only seam without editing ~200 test modules.
* **Smallest first code piece:** In `github_identity.py`, add the test-only override seam (a module-level `_TEST_LOGINS = None` with a test-only setter/reset helper never called by production code) and update `owner_login` and `ai_login` to return from `_TEST_LOGINS` when set and otherwise call `owner_anchors.load_owner_anchors()` (keeping file I/O inside `owner_anchors.py` so `test_module_source_has_no_process_or_file_access` continues to pass), and in `remote_test_part1.py` replace the import-time `_HOSTED_ACTORS` tuple with a helper function called at use time so importing `remote_test_part1.py` performs no file read.
