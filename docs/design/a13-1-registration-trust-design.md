# A13.1 design: project registration and trust

Status: **proposed design. Nothing marked "proposed" is implemented.**
Tracking: #2793. Docs only; this note grants no authority.

## 1. Scope and reading rules

Covered: the project registry, stable repository identity, the
project-scoped trust file and policy, explicit migration of legacy
self-development, and their negative cases. Other A13.1 or later work is
outside this note.

Linked sources, not repeated here:

- [ROADMAP](../../tools/llmtool/ROADMAP.md), section A13 (milestone
  A13.1, validation and merge policy, authorization boundaries).
- [Legacy trust.json design](./a13-trust-json-design-369.md): the
  single-repository file, its read algorithm, threat analysis and
  rotation. It lists multiple repositories as a non-goal, so everything
  project-scoped below is new.
- [ProjectContext consumer handoff](./a13-project-context-consumer-handoff.md).

Reading rules:

- "Existing" statements were read from `tools/llmtool/llmtool/trust.py`
  and `tools/llmtool/llmtool/project_context.py` at
  `30adfab962aae6a029c063ce872709444f46fcda`. They say what those two
  files do, not who calls them.
- "Proposed" marks new behaviour, file formats, command names and codes.
- Sections 2 to 5 state what an accepted action requires. What is refused,
  and with which code, is in [section 6](#6-negative-cases-and-refusal-codes).
- Open questions (`O1` to `O12`) are in [section 7](#7-open-questions).
- A real write to an external repository or to GitHub needs separate Owner
  or user authorization. Registration, migration, a trust file and a policy
  value never supply it. Under O5 (decided), that authorization is a
  per-user local authorization record, created only by an explicit
  interactive confirmation from the human user, bound to one project ID,
  the digest of that project trust record and named operation classes
  (branch push, PR write, issue write and merge as separate classes); it
  lapses when the project trust record changes or the user revokes it,
  with no fixed time limit; for this repository the PM-relayed Owner record
  stays the Owner channel.

## 2. Project registry

### 2.1 Project key

Existing: `_validate_project_id` in `project_context.py` accepts any
printable ASCII string of 1 to 100 characters. That includes `/`, `\`,
`.`, `..` and spaces, so passing it does not make a value safe as a path
component.

Proposed: a **project key** is the only value accepted as a `project_id`
for registration, selection and storage.

- The value is exactly a `str` and fully matches
  `[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?` (1 to 64 characters). The match
  covers the whole string (`fullmatch`), so a trailing newline is not
  accepted.
- The raw input is checked. It is never trimmed, case-folded,
  Unicode-normalized, escaped or otherwise rewritten into an accepted key.
- This syntax is narrower than the existing validator, so every key also
  passes it.

Order, for each command and each key read from a file:

1. Check the syntax of the key.
2. Check for collisions: against the keys in the registry and, during
   registration or migration, against the entry names listed in the fixed
   directory `projects/`. A new key must not equal any of them after ASCII
   case folding. An existing project's directory entry must equal its key
   byte for byte, with no other entry that case-folds to it.
3. Only then join the key to a path.

The case-folded comparison covers entries created outside llmtool on a
case-insensitive filesystem.

### 2.2 Storage

Proposed layout, under the account home that `load_trust` obtains from the
password database:

```text
<home>/.config/llmtool/
  trust.json                    legacy file, format unchanged
  registry.json                 proposed: project index and migration marker
  registry.lock                 proposed: registry lock
  projects/<key>/trust.json     proposed: project-scoped trust and policy
```

Proposed `registry.json`, with exactly these keys at each level:

```json
{
  "schema_version": 1,
  "projects": {"<key>": {"trust_sha256": "<hex>"}},
  "legacy_migration": null
}
```

- `trust_sha256` is the SHA-256 of the raw bytes of that project's trust
  file. All other project data lives only in the trust file.
- `legacy_migration` is defined in section 5.2.
- The registry is absent only before the first successful registration or
  migration, when `projects/` is also absent or empty.

Existing: `_read_trust_bytes` opens only the file `trust.json` in
`.config/llmtool`, and applies the owner-only mode `0700` rule to the last
directory only.

Proposed: one shared reader takes the directory components and file name.
It keeps the existing no-follow walk, `.git` ancestor check, file mode,
link count, size and change detection, and the parsing steps of
`load_trust` (BOM, strict UTF-8, nesting depth, duplicate keys, non-finite
constants). It applies the `0700` rule to `llmtool`, `projects` and
`<key>`. Both new files use the existing 16 KiB cap (O12).

### 2.3 Writing

Proposed:

- A writer holds an exclusive lock on `registry.lock` (owner-only regular
  file, opened without following links) from reading the registry until its
  commit.
- Files are written to a new exclusive temporary file with mode `0600` in
  the destination directory, synced, renamed into place, and the directory
  is synced.
- A new project's directory is created exclusively with mode `0700` and its
  trust file is written first. Replacing `registry.json` is the single
  commit point.
- An unreferenced `projects/<key>/` directory is an orphan. llmtool neither
  adopts nor deletes it. The user removes it manually; while a valid
  registry exists, choosing another key is also possible.
- A registration or migration write has exactly three results, which the
  caller can tell apart:
  1. **Refused** before `registry.json` is replaced: a refusal code from
     section 6, nothing committed; at most the orphan above or a temporary
     file remains.
  2. **Registered**: `registry.json` replaced and its directory synced.
  3. **Registered, durability UNKNOWN**: `registry.json` replaced but the
     directory sync not confirmed. This is a result, not a refusal and not
     a section 6 code. Nothing is replayed, rolled back or deleted after it.
- These rules protect against mistakes, races between llmtool writers and
  interruption. They do not protect against another program running as the
  same user, which can change these files directly; this is the residual
  risk stated in section 11 (first row) of the
  [legacy trust.json design](./a13-trust-json-design-369.md), and it applies to the registry and project files unchanged.

### 2.4 Registration

Proposed command name: `llmtool project register`.

1. Apply the key order of section 2.1 while holding the writer lock.
2. Take every trust file value from explicit user input. Read-only
   discovery may suggest a value; repository content cannot set or approve
   one.
3. Validate the content (section 4, including construction of a
   `ProjectContext`), the repository identity (section 3.2), uniqueness
   (section 3.3) and the legacy separation check (section 5.1).
4. Show the proposed file and require explicit confirmation.
5. Repeat the checks of step 3, then write as in section 2.3.

Registration writes only under `<home>/.config/llmtool`. The three roots
must already exist.

### 2.5 Selection

Proposed:

- Each project-scoped command names its project key explicitly. There is no
  default project and no inference from the current directory, origin URL,
  slug or environment, even when only one project is registered.
- Selection reads the registry, then the selected trust file. The file
  digest must equal the registry's `trust_sha256`, and the file's
  `project_id` must equal the selected key.
- Every path, repository, Task, worktree record and evidence item used by
  the operation must belong to that project.

## 3. Stable repository identity

### 3.1 What exists

`verify_repository` in `trust.py` requires that `canonical_root` is the Git
top level, that both Git directory queries equal `<canonical_root>/.git`,
and that the output of `remote get-url origin` is in `allowed_origins`. It
asks for one fetch URL only: it does not check push URLs or further URLs.
It does not check a GitHub repository ID or the identity of the filesystem
objects.

`_SLUG` accepts mixed case and `_validate_schema` restricts origins to two
`github.com` forms built from the slug.

### 3.2 Proposed identity

| Part | Role | Source at registration |
|---|---|---|
| Host (`github.com`) and numeric repository ID | The identity of the repository | Authenticated GitHub query |
| `slug`, `allowed_origins` | Locators that must still point to that identity | User input, confirmed against the same query |
| Device and inode of `canonical_root` and of its `.git` directory | Identity of the local checkout | `stat` without following links |

Each mutating operation, local or remote, checks immediately before acting:

1. the checks of `verify_repository`;
2. every URL from `remote get-url --all origin` and from
   `remote get-url --push --all origin` is in `allowed_origins`;
3. both recorded device and inode pairs match (O2);
4. a fresh GitHub query for the slug returns the recorded repository ID and
   the same slug, compared ignoring ASCII case;
5. the authenticated GitHub user matches `github_identity` (section 4.2).

No result is cached or inferred from an earlier operation (O3). These
checks do not establish how local Git configuration routes the transport
(O4).

### 3.3 Uniqueness across projects

Proposed, checked against every registered trust file at registration and
migration:

- no two projects share a repository ID, or a slug ignoring ASCII case;
- the `canonical_root` and `workspace_root` of one project are neither equal
  to, inside, nor containing those of another;
- the same relation is checked on device and inode along each root's
  ancestors, because a string comparison of resolved paths is not evidence
  that two spellings name different directories.

## 4. Project-scoped trust file and policy

### 4.1 Compatibility with existing code

- The project file is a separate format from the legacy file, whose key
  set is closed (section 5.2).
- `_validate_roots` in `trust.py` requires `canonical_root` not to overlap
  `workspace_root`, and `tasks_root` to be a strict child of `workspace_root`
  (the layout every existing D6 uses). Under O1 (decided), `ProjectContext`
  (`_validate_roots` in `project_context.py` / `ProjectContext.from_trust`)
  adopts this same root relation instead of requiring all three roots to be
  pairwise non-overlapping.
- `ProjectContext.from_trust` takes a mapping with exactly `canonical_root`,
  `workspace_root`, `tasks_root` and `repository`, and requires lists.
  `load_trust` returns a `TrustConfig` whose lists are tuples. A proposed
  adapter builds that four-key mapping with lists.
- `load_trust` keeps one process-wide cache, and its `home` argument is an
  internal test seam. The proposed project loader neither shares that cache
  nor redirects `home`; it reads the selected project's file for each
  operation.

### 4.2 Proposed format

Location: see section 2.2. Keys are exact at each level; only
`repository.approval_refs` may be omitted. Values below are placeholders.

```json
{
  "schema_version": 1,
  "project_id": "<key>",
  "repository_identity": {"host": "github.com", "repository_id": 1},
  "root_identity": {
    "canonical_root": {"device": 1, "inode": 1},
    "git_dir": {"device": 1, "inode": 2}
  },
  "canonical_root": "<CANONICAL_ROOT>",
  "workspace_root": "<WORKSPACE_ROOT>",
  "tasks_root": "<TASKS_ROOT>",
  "repository": {"slug": "<owner>/<name>", "allowed_origins": ["<origin>"]},
  "target_branch": "<branch>",
  "github_identity": {"login": "<login>", "user_id": 1},
  "permissions": {
    "worktree_write": false,
    "branch_push": false,
    "pull_request_write": false,
    "issue_write": false,
    "merge": false
  },
  "ci_trust": null,
  "checks": [],
  "tools": {"git": null, "gh_path": null, "lsof": null}
}
```

| Field | Proposed rule |
|---|---|
| Numeric IDs, devices, inodes | `int`, not `bool`; IDs are positive, devices and inodes non-negative |
| Three roots | Existing rules of `_validate_schema` and `_validate_roots` in `trust.py`: `canonical_root` does not overlap `workspace_root`, and `tasks_root` is a strict child of `workspace_root` (O1 decided) |
| `repository` | Existing slug and origin rules; `approval_refs`, when present, follows the existing rule. When absent, no approval reference is configured |
| `target_branch` | 1 to 200 characters matching `[A-Za-z0-9][A-Za-z0-9._/-]*` and accepted by `git check-ref-format --branch`. A pull request base or merge target must equal it. The record builder applies this full rule, and the resolver and guards keep the ref-format check as defence |
| `github_identity` | `login` matches `[A-Za-z0-9][A-Za-z0-9-]{0,38}`; both values match the authenticated user (O11). No credential is stored |
| `permissions` | Each value is a `bool`; only `true` permits that class of operation |
| `ci_trust` | `null`, or an object under the existing rules. Required only when a `github` check exists in `checks`, in which case it must name a trusted workflow for each such check; the rule of at least one code check and one docs check stays for the legacy self-development project only. `null` supplies no CI evidence (O6 decided) |
| `checks` | List of required check objects (may be empty). Each entry has a unique `name`, `mode` (`local`, `github` or `remote`) and exactly one of `command` (argument list, no shell, for `local` or `remote`) or a GitHub check-run name (for `github`). For a `github` check the test selection is exactly one unit, the check run itself, named by its check name; its single outcome is the run conclusion (`PASS` to passed, `FAIL` to failed; `PENDING` and `NOT_RUN` give no passed outcome); llmtool makes no claim about tests inside the run; any other selection refuses with the gate selection-mismatch state; `local` and `remote` checks keep per-test selections. An empty list yields `NOT_TESTED` per head and prohibits automatic merge; manual acceptance is a separate record (O6 decided: [issuecomment-7276861852](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7276861852), [issuecomment-7288972440](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7288972440)) |
| `tools` | Existing rules of `_validate_schema` and `_validate_tools` |

### 4.3 Policy

Proposed:

- `permissions` is an upper bound. An allowed operation also needs every
  other applicable gate and, for a real external write, the authorization
  in section 1.
- The mandatory merge floor is in the ROADMAP. The format has no key that
  disables or weakens it.
- Policy comes only from this file. Target repository content is untrusted.
- Required validation checks (O6 decided): each project has a `checks` list,
  which may be empty; every entry is required in v1 (no optional checks). Each
  entry has a unique `name`, a `mode` (`local`, `github`, or `remote`), and
  exactly one of a `command` (an argument list, no shell, for `local` or
  `remote`) or a GitHub check-run name (for `github`). `ci_trust` is required
  only when a `github` check exists and must name a trusted workflow for each
  such check; the rule of at least one code check and one docs check stays for
  the legacy self-development project only. For a `github` check the test
  selection is exactly one unit, the check run itself, named by its check name;
  its single outcome is the run conclusion (`PASS` to passed, `FAIL` to failed;
  `PENDING` and `NOT_RUN` give no passed outcome); llmtool makes no claim about
  tests inside the run; any other selection refuses with the gate
  selection-mismatch state; `local` and `remote` checks keep per-test
  selections (O6 decided: [issuecomment-7276861852](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7276861852), [issuecomment-7288972440](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7288972440)).
  Manual acceptance is never a check entry, but a separate record per project
  and head. An empty `checks` list means `NOT_TESTED` per head and automatic
  merge is prohibited.
- An existing project's file is changed only by the update of the
  [O7 ruling](./a13-1-o7-update-ruling.md), and in it only the checks, the
  declared kind of data (`data_class`) and the allowed providers (O7).

## 5. Legacy self-development migration

### 5.1 Before migration

Proposed:

- Existing legacy entry points keep their current gates and read the legacy
  file. Project-scoped commands never read it as a substitute for a project
  trust file.
- A legacy entry point proceeds only when either the registry is absent with
  `projects/` absent or empty, or a valid registry has `legacy_migration`
  equal to `null` and the per-operation check below passes.
- Each legacy operation, read-only ones included, takes a shared lock on
  `registry.lock` (file rules of section 2.3) before reading the registry and
  holds it until the operation ends, so no writer commits during it.

The **legacy separation check** compares the legacy file with a project:

1. Load the legacy file with every check of `load_trust`, then run
   `verify_repository`.
2. Resolve the legacy repository ID from the legacy slug with a fresh
   authenticated GitHub query. The returned slug must equal the legacy slug,
   compared ignoring ASCII case.
3. Require a different repository ID and slug (ignoring ASCII case), and
   roots separate under the root relations of section 3.3. A registered
   project's file is read and checked as in the second bullet of section 2.5.

It runs at these times:

- Ordinary registration runs it for the new project while a legacy file
  exists and is not migrated. The legacy repository enters the registry only
  through migration.
- Per operation: every legacy operation runs it against each registered
  project, because the legacy file may have changed since registration. No
  earlier result is reused. The operation acts only on the legacy values that
  were checked; values loaded again are checked again before use.

Inventory of legacy trust readers and built-in anchors (answering O8;
registration, migration and the per-operation check depend on each one
applying these rules):

- Callers of `trust.load_trust` in `tools/llmtool/llmtool/` (excluding
  tests):
  - `task_completion.py`: `_trust_config` (one site);
  - `review_origins.py`: `review_trust`;
  - `chat_tui_status.py`: `pr_url`;
  - `high_debug.py`: `_d6_trust_root`;
  - `config.py`: `repository_config`;
  - `task_submission_cli.py` (four sites): `_check_repair_rca` (reads `slug`),
    `_load_bootstrap_trust_sha256` (reads `sha256`), `_gw_agent_probe_call`
    (reads `canonical_root`), and `_dispatcher_trust_anchor` (reads the trust
    object);
  - `owner_exception.py`: `_trusted_slug`;
  - `trust_cli.py` (three sites): `_init` (two sites) and `_show` (one site);
  - `test_triage_worker.py` (production module, not a test):
    `_grant_outside_worktree`.
- Embedded copies of the reader (each a separate `_load_trust` that a shared
  reader would have to change):
  - `tools/safe-git/preflight.py`: `_load_trust`;
  - `tools/llmtool/scripts/d6_worktree_env.py`: `_load_trust`;
  - `tools/llmtool/scripts/d6_worktree_lifecycle.py`: `_load_trust` (about
    20 call sites).
- Built-in anchors (allowlisted in
  `tools/llmtool/tests/test_owner_literal_guard.py`, which scans
  `tools/llmtool/llmtool`, `tools/llmtool/scripts` and
  `tools/llmtool/llmtool.py` only; `tools/safe-git` is outside it, so
  `safe-git` anchors are not covered by that guard):
  - `tools/llmtool/scripts/d6_worktree_lifecycle.py` (retain and release
    issue references);
  - `tools/llmtool/llmtool/worker_dispatch.py` (the `gw-agent` policy
    references);
  - `tools/llmtool/llmtool/test_triage_worker.py` (the `_AUTHORIZER`
    triage authorizer, used by `_grant`);
  - `tools/llmtool/llmtool/github_identity.py` (the two `_GITHUB_LOGINS`
    GitHub logins).

### 5.2 Migration marker

Existing: `_validate_schema` in `trust.py` requires the legacy file to have
exactly seven top-level keys: `schema_version`, `canonical_root`,
`workspace_root`, `tasks_root`, `repository`, `ci_trust` and `tools`. A
marker added as a key would make the file invalid.

Proposed: **the marker lives only in `registry.json`**, in
`legacy_migration`. The legacy file is not edited, renamed or deleted.

```json
"legacy_migration": {"project_id": "<key>", "legacy_trust_sha256": "<hex>"}
```

- Both keys are required and no others are allowed. `project_id` names a
  record in `projects`.
- `legacy_trust_sha256` is the digest of the legacy bytes that were
  migrated.
- The marker and the project record are committed by the same registry
  replacement.
- A build without the rules of this section consults neither the marker nor
  the legacy separation check, and removing both the registry and
  `projects/` removes the marker and the records the check needs (O10).

### 5.3 Migration steps

Proposed command name: `llmtool project migrate-legacy`, run explicitly
with a user-chosen key. No other command triggers it.

1. Apply the key order of section 2.1 while holding the writer lock, and
   require that no marker is set.
2. Load the legacy file with every check of `load_trust`, then run
   `verify_repository`.
3. Copy the values of `canonical_root`, `workspace_root`, `tasks_root`,
   `repository`, `ci_trust` and `tools` unchanged, converting tuples to
   lists. The legacy `schema_version` and binding digest are not carried
   over.
4. Take `target_branch`, `github_identity`, `permissions` and `checks`
   (with at least one code check and one docs check for the legacy
   self-development project under O6) from explicit user input, with no
   defaults. Obtain the identity parts as in section 3.2.
5. Validate as registration does (section 2.4, step 3, except the legacy
   separation check).
6. Show the proposed file and require explicit confirmation.
7. Read the legacy bytes again, bypassing the process cache. Their digest
   must equal the one from step 2. Repeat step 5.
8. Write as in section 2.3, setting the marker of section 5.2.

Interruption before the commit leaves the marker unset and may leave an
orphan (section 2.3), whose effect on legacy entry points follows section
5.1. Existing worktree records and Task state are bound without a bulk
rewrite (O9 decided): a record without a project binding counts as bound to
the migrated legacy project only when `legacy_migration` names that project,
the legacy trust file as read by the caller has the bytes digest that the
marker records in `legacy_trust_sha256`, and the record's trust-binding
digest equals that file's binding digest; otherwise it refuses
`PROJECT_RECORD_UNBOUND` (N34). The earlier wording could not hold because a
record's trust-binding digest is made from the project's identity while the
marker's `legacy_trust_sha256` is a digest of the legacy trust file's bytes,
so the two are never equal. Records created after migration carry
`project_id` explicitly, and legacy digest stamps are never recomputed.
Rollback of a committed migration is open (O7).

## 6. Negative cases and refusal codes

All behaviour here is proposed. Code type **E** is a name that
`trust.py` or `project_context.py` already raises, applied as proposed to
the new action; **P** is a proposed new name. A refusal reports the code
only, without paths or values, commits nothing and has no fallback to
another project, the legacy file or built-in values. An interrupted write
may leave only the orphan or temporary file of section 2.3.

A registration or migration write ends in one of the three results of
section 2.3: refused (a code below, before `registry.json` is replaced),
registered, or registered with durability UNKNOWN (`registry.json` replaced,
directory sync not confirmed). Only the first is a refusal; the third has no
code in this section and is never answered by a replay, rollback or
deletion.

### 6.1 Key and registry

| ID | Case | Code |
|---|---|---|
| N1 | Key is not a `str`, empty, longer than 64, or contains `/`, `\`, `.`, space, uppercase, underscore, control or non-ASCII characters, a leading or trailing `-`, or a trailing newline. Refused before any project path is derived | `PROJECT_KEY_INVALID` (P) |
| N2 | New key equals a registered key or a `projects/` entry after case folding, including an orphan; or an existing project's entry differs in case or has a case-folded twin | `PROJECT_KEY_COLLISION` (P) |
| N3 | Registry absent for a project-scoped operation, or absent while `projects/` has entries (legacy entry points included) | `PROJECT_REGISTRY_MISSING` (P) |
| N4 | Registry has wrong keys or types, a project key failing section 2.1, or a marker naming no record (duplicate JSON keys fall under N5) | `PROJECT_REGISTRY_INVALID` (P) |
| N5 | Unsafe, oversized, malformed or changing registry or trust file, or an unsafe directory | the matching `TRUST_*` reader or parser code (E) |
| N6 | Registry lock cannot be safely opened or acquired, by a writer (exclusive) or a legacy operation (shared) | `PROJECT_REGISTRY_LOCKED` (P) |
| N7 | No project key supplied | `PROJECT_SELECTION_REQUIRED` (P) |
| N8 | Well-formed key with no record | `PROJECT_NOT_REGISTERED` (P) |

### 6.2 Trust file, policy and cross-project use

| ID | Case | Code |
|---|---|---|
| N9 | Registered trust file is missing | `TRUST_MISSING` (E) |
| N10 | File digest differs from the registry, including after a manual edit | `PROJECT_TRUST_DIGEST_MISMATCH` (P) |
| N11 | `project_id` differs from the selected key; or a path, repository, Task, record or evidence item belongs to another project, even with equal issue or branch numbers | `PROJECT_CONTEXT_MISMATCH` (P) |
| N12 | Wrong schema version | `TRUST_SCHEMA_VERSION_UNSUPPORTED` (E) |
| N13 | Missing or extra key or invalid value, including a policy key that tries to relax the merge floor | `TRUST_SCHEMA_INVALID`, `TRUST_CI_INVALID` or `TRUST_TOOL_INVALID` (E) |
| N14 | Root fails the existing file or overlap rules within one project | `TRUST_PATH_INVALID` or `TRUST_PATHS_OVERLAP` (E) |
| N15 | `ProjectContext` rejects the mapping (under O1 decided, `ProjectContext` adopts the `trust.py` root relation) | `PROJECT_CONTEXT_INVALID` (E) |
| N16 | Operation's permission is `false` or the operation has no defined permission | `PROJECT_PERMISSION_DENIED` (P) |
| N17 | Real external write without a valid, unrevoked local authorization record matching the project ID, current trust-record digest and operation class (or, for this repository, the PM-relayed Owner record) (O5 decided) | `PROJECT_EXTERNAL_WRITE_UNAUTHORIZED` (P) |
| N18 | Pull request base or merge target differs from `target_branch` | `PROJECT_TARGET_BRANCH_MISMATCH` (P) |
| N19 | Operation needs an approval reference or CI evidence that is not configured, or a validation policy that is not designed | `PROJECT_POLICY_UNCONFIGURED` (P) |
| N20 | Request to re-validate a project or to roll back a migration (O7) | `PROJECT_OPERATION_UNSUPPORTED` (P) |

### 6.3 Repository identity

| ID | Case | Code |
|---|---|---|
| N21 | Wrong top level, linked worktree or separate Git directory as root, or any fetch or push origin outside `allowed_origins` | `TRUST_REPOSITORY_INVALID` (E) |
| N22 | Device or inode differs (re-cloned, moved or replaced checkout) | `PROJECT_ROOT_STALE` (P) |
| N23 | Observed repository ID or slug differs (rename, transfer, or deletion and re-creation under the same name) | `PROJECT_IDENTITY_STALE` (P) |
| N24 | GitHub query fails, is unauthorized, times out, is offline or returns incomplete data | `PROJECT_IDENTITY_UNVERIFIED` (P) |
| N25 | Authenticated user differs from `github_identity` | `PROJECT_GITHUB_IDENTITY_MISMATCH` (P) |
| N26 | Repository ID, slug or roots collide with another project, or those of the legacy file collide with a registered project during a legacy operation, by string or by device and inode | `PROJECT_IDENTITY_COLLISION` (P) |
| N27 | A registered trust file or its roots cannot be verified for the uniqueness or legacy separation check, or a legacy operation would act on a repository or root value that was not checked | `PROJECT_UNIQUENESS_UNVERIFIED` (P) |

### 6.4 Migration

| ID | Case | Code |
|---|---|---|
| N28 | Legacy file missing at migration or for a legacy operation; or an existing legacy file that is invalid or fails repository verification, at migration or during a legacy separation check | the matching `TRUST_*` code (E) |
| N29 | Ordinary registration targets, or overlaps, the unmigrated legacy repository | `PROJECT_LEGACY_MIGRATION_REQUIRED` (P) |
| N30 | Migration requested when a marker is already set; or a legacy entry point runs after it | `PROJECT_LEGACY_ALREADY_MIGRATED` (P) |
| N31 | Legacy bytes change between load and commit | `TRUST_CHANGED_DURING_RUN` (P; name taken from the legacy design) |
| N32 | A required new value or the confirmation is absent | `PROJECT_INPUT_REQUIRED` (P) |
| N33 | Registration or migration requested before the entry point inventory is complete (O8) | `PROJECT_OPERATION_UNSUPPORTED` (P) |
| N34 | Project-scoped mutation of a worktree record or Task state with no explicit `project_id` where any of these does not hold: a `legacy_migration` marker names that project; the legacy trust file as read by the caller has the bytes digest that the marker records in `legacy_trust_sha256`; the record's trust-binding digest equals that file's binding digest (O9 decided) | `PROJECT_RECORD_UNBOUND` (P) |

## 7. Open questions

Each is **open** unless marked **answered**. Where an open question affects
an action, the action is refused until a reviewed decision replaces that
refusal.

| ID | Question | Until decided |
|---|---|---|
| O1 | **Decided** (section 4.1): `ProjectContext` adopts the root relation trust validation already enforces: `canonical_root` does not overlap `workspace_root`, and `tasks_root` is a strict child of `workspace_root`; this is the layout every existing D6 uses. Ruling: [issuecomment-7276861852](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7276861852) | Non-compliant root layouts refuse (N14, N15) |
| O2 | Are device numbers stable across reboot and remount on each supported platform? | A mismatch refuses (N22) |
| O3 | May identity results be cached or local mutations run offline, and how is the interval between check and remote write closed? | No cache or offline mutation, and no offline legacy operation once a project is registered (N24); the interval, also after the legacy separation check, is an unclosed risk that must be decided before external writes are enabled |
| O4 | Which local Git settings can redirect transport despite matching URLs, and how are they excluded? | External writes stay refused |
| O5 | **Decided** (section 1): a per-user local authorization record, created only by an explicit interactive confirmation from the human user, bound to one project ID, the digest of that project trust record and named operation classes (branch push, PR write, issue write and merge as separate classes); it lapses when the project trust record changes or the user revokes it, with no fixed time limit; for this repository the PM-relayed Owner record stays the Owner channel. Ruling: [issuecomment-7273924781](https://github.com/davidcatcat/davidcattoolsproject/issues/1019#issuecomment-7273924781) | Missing, revoked or stale authorization record refuses (N17) |
| O6 | **Decided** (sections 4.2, 4.3): each project has a `checks` list, which may be empty; every entry is required in v1 (no optional checks); each entry has a unique `name` and a `mode` (`local`, `github` or `remote`) and exactly one of a `command` (an argument list, no shell, for `local` or `remote`) or a GitHub check-run name (for `github`); `ci_trust` is required only when a `github` check exists and must name a trusted workflow for each such check; the rule of at least one code check and one docs check stays for the legacy self-development project only; manual acceptance is never a check entry but a separate record per project and head; an empty list means `NOT_TESTED` per head and automatic merge is prohibited; for a `github` check the test selection is exactly one unit, the check run itself, named by its check name, its single outcome is the run conclusion (`PASS` to passed, `FAIL` to failed; `PENDING` and `NOT_RUN` give no passed outcome), llmtool makes no claim about tests inside the run, any other selection refuses with the gate selection-mismatch state, and `local` and `remote` checks keep per-test selections. Ruling: [issuecomment-7276861852](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7276861852), [issuecomment-7288972440](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7288972440) | Missing required `ci_trust` or unconfigured policy refuses (N19); empty `checks` list yields `NOT_TESTED` per head and prohibits automatic merge |
| O7 | **Decided in part**: update and unregister are ruled on [a13-1-o7-update-ruling.md](./a13-1-o7-update-ruling.md), and their commands are merged by pull requests 4826 and 4834; a key cannot be registered again while the project's folder is there. Re-validation and the rollback of a migration stay **open** | Re-validation and the rollback of a migration are refused (N20); stale or mismatched projects stay refused |
| O8 | **Answered** (section 5.1): inventory of `trust.load_trust` callers, embedded `_load_trust` copies and allowlisted built-in anchors (`tools/safe-git` is outside `test_owner_literal_guard.py`) | Registration and migration refused (N33) |
| O9 | **Decided** (section 5.3): no bulk rewrite; a record without a project binding counts as bound to the migrated legacy project only when the three conditions stated in section 5.3 hold, otherwise it refuses `PROJECT_RECORD_UNBOUND` (N34); records created after migration carry the `project_id` explicitly; legacy digest stamps are never recomputed. Ruling: [issuecomment-7276861852](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-7276861852) | Unbound records refuse (N34) |
| O10 | Do the marker and the legacy separation check need a second anchor against older builds or removal of the registry? | Downgrade or removal is unsupported; no claim that either prevents it |
| O11 | Are GitHub App or bot identities supported? | Not accepted (N13) |
| O12 | Is 16 KiB enough for the registry, and what do macOS ACLs and filesystem case behaviour require? macOS behaviour is unverified | Oversize refuses (N5); no macOS support claim |
