# A13.7 Acceptance Evidence Plan — DRAFT

**Status: DRAFT. Plan only. No run is authorized by this note.** This note
does not authorize an install, a setup, a registration, a provider call, an
external repository write, a publication, or any test execution. It is a
scenario and evidence plan only.

Tracking: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793).
Docs only. No command was run and no code was written for this note.

## Basis and limits

Read for this note:

- [A13.1 registration and trust design](a13-1-registration-trust-design.md)
- [A13.4 packaging resources design](a13-4-packaging-resources-design.md)
- [A13 npm launcher design](a13-npm-launcher-design.md)
- [A13.0 test execution modes](a13-test-execution-modes.md)
- [llmtool ROADMAP](../../tools/llmtool/ROADMAP.md), A13.4 and A13.7 rows.

Limits:

- Every provider status below is **missing** unless a source says otherwise.
  No PR number for a providing behaviour appears in the read set, so no row
  is marked in flight. The design notes linked above state that their own
  proposals are not implemented, so a design is not evidence of a merged
  provider.
- The setup-wizard review named in the Task goal was not in the read set.
  Setup expectations below come only from the ROADMAP A13.4 onboarding text
  and the A13.1 registration confirmation rules. Wizard-specific behaviour
  is marked UNKNOWN.
- Platform devices and inodes, macOS ACLs and case behaviour are recorded as
  UNKNOWN in the A13.1 design. A row does not claim platform support until a
  run records it.
- "What is run" describes a scenario in prose, not a command. It grants no
  authorization and is not executable.
- Evidence keeps only non-secret values: artifact name, version, integrity
  and digest, platform, project key, exact commit, refusal code, and outputs
  after screening. Credential values are never captured.

## Platform set

Each row covers all four target platforms: **Linux x86_64**, **Linux ARM64**,
**macOS Intel**, and **macOS ARM**. A per-platform result is UNKNOWN until an
authorized run records it. The A13.1 design marks macOS filesystem and ACL
behaviour UNKNOWN, so macOS rows can only prove what they observe.

## Evidence matrix

| # | Scenario | Platform | What is run | Expected result and refusal codes | Evidence to keep | Provider (merged / in flight / missing) |
|---|---|---|---|---|---|---|
| 1 | Install from a locally packed artifact | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | On a clean user account with no original repository checkout and no Owner paths, install the locally packed npm artifact and start the installed CLI. | Install completes; the launcher finds a user Python 3.9 or newer; installed mode is selected only from the installation metadata record; the CLI starts. Refusals: `ARTIFACT_RECORD_MISSING`, `ARTIFACT_RECORD_UNREADABLE`, `ARTIFACT_IDENTITY_MISMATCH`; missing route data `ROUTE_CONFIG_UNAVAILABLE`; source-mode codes `LLMTOOL_SOURCE_STALE`, `LLMTOOL_SOURCE_UNAPPROVED`, `LLMTOOL_SOURCE_DIRTY`, `LLMTOOL_SOURCE_UNKNOWN`. Missing-Python and missing-runtime-dependency refusal names are UNKNOWN. Whether the observed artifact integrity can be checked is UNKNOWN; the launcher design records no source for it. | Artifact package name, version, npm integrity value and artifact digest; platform; install transcript with no secrets; every refusal code observed; whether installed mode or source mode was selected. | Missing. No PR number in the read set. A13.4 and the npm launcher design are proposals. `install_mode.py` `decide_install_mode()` and `artifact_identity.py` `check_artifact_identity()` are referenced as existing but are not the missing pack, install hook, or artifact record. |
| 2 | Interactive setup | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | Run interactive onboarding that discovers candidate providers, build/test commands, and CI checks in read-only mode, then presents the proposed configuration for explicit confirmation. | The user sees the proposed configuration and must confirm it; repository content cannot authorize a value. Discovery writes nothing before confirmation. An absent required value or confirmation refuses `PROJECT_INPUT_REQUIRED`. Wizard prompt order and any setup-specific refusal names are UNKNOWN. | Setup transcript with secrets removed; summary of prompts and confirmation; resulting configuration in non-secret form; refusal codes; artifact version and integrity; platform. | Missing. No PR number in the read set. ROADMAP A13.4 onboarding is direction only; the A13.1 registration confirmation is proposed. No setup-wizard review was in the read set. |
| 3 | Non-interactive setup | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | Run setup and registration with every required value supplied without interactive prompts, using an input mechanism that the read set does not define. | UNKNOWN. The read set does not define a non-interactive path. It must not bypass consent or validation; a missing required value or confirmation is expected to refuse `PROJECT_INPUT_REQUIRED`, and an unsupported path is expected to refuse `PROJECT_OPERATION_UNSUPPORTED`, but neither is confirmed. No silent default is acceptable. | Invocation description in prose; exit status; refusal code; confirmation or authorization record; artifact version and integrity; platform; no secrets. | Missing. No PR number in the read set. Non-interactive setup is not designed in any read file. |
| 4 | Doctor diagnostics | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | Run the installed product's doctor diagnostics after a clean install, both with a complete configuration and with a deliberately incomplete one. | Doctor reports product version, configuration, project registration state, and diagnostics without an original repository, owner-specific path, or source checkout. Broken or missing configuration fails closed. Doctor refusal codes are UNKNOWN; none is named in the read set. | Doctor output after screening, with artifact version and integrity, platform, configuration state, and refusal codes. | Missing. No PR number in the read set. ROADMAP A13.4 names version, configuration, project registration, and doctor diagnostics, but no read file names a doctor module or function. |
| 5 | Project registration | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | Register an authorized external repository with an explicit project key and user-supplied trust values, including repository identity, roots, target branch, identity, and permissions. | The key is checked before any path is derived: `PROJECT_KEY_INVALID`, `PROJECT_KEY_COLLISION`. Repository identity is verified: `TRUST_REPOSITORY_INVALID`, `PROJECT_IDENTITY_UNVERIFIED`, `PROJECT_GITHUB_IDENTITY_MISMATCH`, `PROJECT_IDENTITY_STALE`, `PROJECT_ROOT_STALE`, `PROJECT_IDENTITY_COLLISION`, `PROJECT_UNIQUENESS_UNVERIFIED`. Missing key `PROJECT_SELECTION_REQUIRED`; no record `PROJECT_NOT_REGISTERED`; missing registry `PROJECT_REGISTRY_MISSING`; bad registry `PROJECT_REGISTRY_INVALID`; lock failure `PROJECT_REGISTRY_LOCKED`; wrong project `PROJECT_CONTEXT_MISMATCH`. Registry and trust are committed atomically. macOS ACL and case behaviour is UNKNOWN. | Project key; artifact version and integrity; platform; confirmation record; repository identity and digests in non-secret form; refusal codes; registry and trust digest values. | Missing. No PR number in the read set. A13.1 is a proposed design. Existing foundations named there are `trust.py` `verify_repository` and `load_trust`, and `project_context.py` `_validate_project_id`; the registry, project loader, and registration command are missing. |
| 6 | Consent before write | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | At setup and registration, show the proposed trust file and require explicit confirmation; repeat with the user declining, and with confirmation supplied only after the values change. | Declining writes nothing and commits nothing. Changed values require the checks to repeat before write. An absent required value or confirmation refuses `PROJECT_INPUT_REQUIRED`. Repository content cannot approve or set a value. The exact consent record format is UNKNOWN. | Prompt and response classification; resulting presence or absence of state; refusal codes; digest of any written file; no secrets. | Missing. No PR number in the read set. A13.1 registration steps are proposed only. |
| 7 | No manual JSON editing | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | Complete install, setup, registration, and diagnostics using only the documented user-facing flow, with no hand editing of the registry, project trust file, route configuration, or worker policy. | The flow completes without hand editing. A deliberately malformed or manually changed file is detected and refused: `PROJECT_REGISTRY_INVALID`, `PROJECT_TRUST_DIGEST_MISMATCH`, `TRUST_SCHEMA_INVALID`, `TRUST_SCHEMA_VERSION_UNSUPPORTED`, `ROUTE_CONFIG_INVALID`, `ROUTE_CONFIG_UNAVAILABLE`, `WORKER_POLICY_AMBIGUOUS`. No refusal code is defined specifically for this scenario. | Full flow transcript; before-and-after file digests; refusal codes for the malformed-file sub-case; artifact version and integrity; platform; no secrets. | Missing. No PR number in the read set. The no-manual-editing property follows from proposed onboarding and parsing, not a merged provider. |
| 8 | Safe rerun after success and after failure | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | Repeat a completed registration, then repeat a registration after a failed or interrupted attempt. | A completed key cannot be registered again: `PROJECT_KEY_COLLISION`. Lock contention: `PROJECT_REGISTRY_LOCKED`. An interrupted write leaves only the orphan or temporary file the design permits; llmtool neither adopts nor deletes an orphan, and another key remains possible. Whether a rerun of the same key after interruption can ever complete is UNKNOWN. A malformed registry refuses `PROJECT_REGISTRY_INVALID`. | Registry state and directory entries before and after each attempt; refusal codes; orphan or temporary file presence; artifact version and integrity; platform. | Missing. No PR number in the read set. A13.1 writing rules are proposed. |
| 9 | Interruption recovery | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | Interrupt install, setup, registration, and legacy migration at points before the commit and during the write, then restart the product and inspect state. | No partial state is committed. Only the permitted orphan or temporary file remains. A partial or malformed registry refuses `PROJECT_REGISTRY_INVALID`; trust change during the run refuses `TRUST_CHANGED_DURING_RUN`. A migration interrupted before commit leaves the marker unset. A worktree or Task record without a binding is accepted only when `legacy_migration` names the project and the record digest equals the recorded legacy digest; otherwise it refuses `PROJECT_RECORD_UNBOUND`. The concrete interruption points and restart behaviour are UNKNOWN. | State snapshots before and after restart; marker value; registry and trust digests; refusal codes; artifact version and integrity; platform. | Missing. No PR number in the read set. A13.1 interruption rules and the A13.3 interruption/recovery exit evidence are proposed; no recovery implementation is in the read set. |
| 10 | NOT_TESTED behaviour | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | Configure a project with zero automated checks, run development, attempt automatic merge, then attempt manual merge with and without recorded authorized human acceptance and independent formal PASS. | The project records `NOT_TESTED` with scope and reason, never an automated PASS. Automatic merge is prohibited. Manual merge requires separately recorded explicit authorized human acceptance for that exact project and head, independent formal PASS, and all applicable mandatory checks, and is allowed only when no required automated check is outstanding. A different or missing head is refused. The refusal code for a prohibited automatic NOT_TESTED merge is UNKNOWN. | `NOT_TESTED` record with scope and reason; exact head; merge decision; authorization record; independent review record; refusal codes; artifact version and integrity; platform. | Missing. No PR number in the read set. The policy is in the A13.0 execution-modes note and the ROADMAP; A13.2 implementation is not present in the read set. |
| 11 | No credential leakage | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | Exercise install, setup, registration, doctor, the refusals in rows 1 to 9, and the NOT_TESTED case while capturing all output, logs, and evidence; confirm that no credential value appears. | Output, logs, packaged artifacts, and evidence contain no password, API-key, token, or other credential value. The launcher prints no interpreter path, environment dump, or raw launch diagnostics. Refusals report a code without paths or values. Evidence keeps only screened, non-secret values. The screening procedure and any detector-specific exception are UNKNOWN. | Screened outputs and logs; the screening result; artifact version and integrity; platform; refusal codes; confirmation that evidence fields are non-secret. | Missing. No PR number in the read set. Launcher and design constraints are proposed; no implementation is in the read set. |
| 12 | Second project | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | Register a second distinct authorized repository under a second key, select it explicitly, run isolated work, and attempt a cross-project path, repository, Task, and evidence access. | The second key is accepted without a default or inference from the current directory, origin URL, slug, or environment. Selecting without a key refuses `PROJECT_SELECTION_REQUIRED`; an unknown key refuses `PROJECT_NOT_REGISTERED`. Cross-project access refuses `PROJECT_CONTEXT_MISMATCH`, `PROJECT_IDENTITY_COLLISION`, `PROJECT_UNIQUENESS_UNVERIFIED`, or `PROJECT_PERMISSION_DENIED` as applicable. Identical issue and branch numbers do not collide. | Two project keys; registry and trust digests; isolation transcript; refusal codes; artifact version and integrity; platform; no secrets. | Missing. No PR number in the read set. A13.3 and A13.7 describe the requirement; no multi-project implementation is in the read set. |
| 13 | Update | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | Update an installed artifact to a new locally packed version, then check the artifact identity and state migration. | The new artifact identity is checked; compatible state migrates; an identity mismatch, missing record, or unreadable record fails closed. A trust update is refused `PROJECT_OPERATION_UNSUPPORTED` until designed. The update mechanism, state-migration rules, and unavailability refusal names are UNKNOWN. | Old and new artifact version, integrity, and digest; platform; migration result; state digests; refusal codes; no secrets. | Missing. No PR number in the read set. Only the A13.6 and A13.7 ROADMAP rows describe update and lifecycle; no implementation is in the read set. |
| 14 | Rollback | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | After an update, roll the installed artifact back to the previous packaged version and verify the state. | Project and user data are preserved by default. Incompatible state or a missing artifact record fails closed. Rollback of a committed legacy migration is refused `PROJECT_OPERATION_UNSUPPORTED`. The exact rollback behaviour and its refusal names are UNKNOWN. | Rolled-back version, integrity, and digest; platform; preserved-data inventory in non-secret form; refusal codes. | Missing. No PR number in the read set. A13.6 lists rollback in its exit evidence only; A13.1 leaves migration rollback open (`O7`). |
| 15 | Uninstall | Linux x86_64; Linux ARM64; macOS Intel; macOS ARM | Uninstall the artifact and inspect the remaining project, trust, and user state. | Project and user data are preserved by default. The exact behaviour, any partial-removal rule, and the refusal names are UNKNOWN. No credential or Owner-specific value is left in a shared or world-readable location. | Artifact version and integrity; platform; before-and-after inventory of preserved data in non-secret form; refusal codes. | Missing. No PR number in the read set. A13.6 lists uninstall in its exit evidence only; no implementation is in the read set. |

## Missing pieces before the plan can run

Until these pieces exist and a separate run is authorized, this matrix is a
planning artifact only and proves nothing about the product.

1. **Installable artifact provider.** No npm package, locally packed artifact,
   launcher, install hook, or installation metadata record exists in the read
   set. A13.4 and the npm launcher note are proposed only.
2. **Resolved artifact identity.** The source of the observed npm integrity
   value is open, so a verified artifact-identity match cannot yet be planned
   as a pass condition. Artifact version and integrity can be recorded, but
   the binding to the running artifact is UNKNOWN.
3. **Setup provider and wizard review.** No interactive setup implementation
   or setup-wizard review is in the read set. A non-interactive setup path is
   not defined at all.
4. **Doctor provider.** No doctor module, function, output contract, or
   refusal vocabulary is named in the read set.
5. **Registration and consent provider.** The registry, project loader,
   registration command, consent record, and migration command are proposed
   in A13.1 only. Existing `trust.py` and `project_context.py` foundations do
   not supply them.
6. **Interruption and rerun provider.** No implementation or concrete
   interruption-point list exists. Adoption of an orphan and rerun of the
   same key after interruption are undefined.
7. **NOT_TESTED enforcement.** No merge-gate implementation, record format,
   or refusal code for a prohibited automatic NOT_TESTED merge is in the read
   set.
8. **Second-project isolation provider.** No multi-project implementation or
   isolation evidence exists in the read set.
9. **Lifecycle provider.** Update, state migration, rollback, and uninstall
   have only ROADMAP exit-evidence text. Their command surface, refusal
   names, and data-preservation rules are missing.
10. **Credential-leak screening procedure.** The read set states constraints
    but names no screening method, detector, allowed exception, or evidence
    format.
11. **Platform evidence.** No observed result exists for Linux x86_64, Linux
    ARM64, macOS Intel, or macOS ARM. macOS ACL and case behaviour, and device
    and inode stability, remain UNKNOWN (`O2`, `O12`).
12. **Provider status records.** No providing PR number appears in the read
    set, so every behaviour row is missing rather than in flight. A PR number
    must be supplied by a source before any row can be marked in flight or
    merged.
