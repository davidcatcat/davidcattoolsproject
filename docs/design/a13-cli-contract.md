# A13 design: command line contract

Status: **proposed design. Docs only.** No command, flag, output shape or
code proposed here is implemented, and this note grants no authority.
Tracking: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793).

## 1. Scope and reading rules

This note fixes the user-facing surface of `project`, `consent`, `accept`,
`doctor` and `setup` before they are built. It proposes no code.

Related notes, linked and not restated:

- [A13.1 registration and trust](./a13-1-registration-trust-design.md): the
  registry, the project trust file, migration, refusal codes `N1` to `N34`
  and the questions `O1` to `O12`.
- [Test execution modes](./a13-test-execution-modes.md): checks,
  `NOT_TESTED`, manual acceptance and merge gates.
- [A13.4 packaging resources](./a13-4-packaging-resources-design.md):
  onboarding order and the all-paused policy template.

Reading rules:

- **Existing** means read in `cli.py`, `config.py`, `configure.py` or
  `doctor.py` under `tools/llmtool/llmtool/`.
- **Per A13.1** means that the registration note reports it for `trust.py`
  or `project_context.py`, at the commit that note names. Those two files
  were not read for this note.
- **Not merged** means that no file read for this note shows a merged
  interface. Its file and function are `UNKNOWN`, as is whether work on it
  has merged elsewhere.
- Everything else is proposed. Code references name file and function only.

## 2. Wizard review requirements

These are requirements for review of the wizard and the commands it uses.

| ID | Requirement |
|---|---|
| R1 | Every step can run on its own, as a standalone command. A step with no standalone command in a given form is not part of `setup` in that form. |
| R2 | No secrets in config files or arguments. Where a secret is needed, only an environment variable name field is accepted. No new command takes a secret value. |
| R3 | A non-terminal never prompts. A form that needs a prompt refuses before asking for anything and before writing. |
| R4 | O5 consent is never part of a plan file. A plan or config file that carries consent is refused, and no plan digest or apply grants consent. |
| R5 | `setup` is a thin orchestrator with no logic of its own: validation, planning, digests and writes belong to the step modules. |

R2 and R3 describe the new surface. They do not change existing commands.
Existing: `run_configure` in `configure.py` can collect a literal API key by
hidden input and save it in the user config, and it asks several prompts
before its terminal check, which applies only to the key input. Section 4.9
states what this means for `setup`.

## 3. Rules shared by the new commands

### 3.1 Command parser

Existing, in `cli.py`:

- `parser_for_cli` builds one `SafeParser` with a required top-level
  subparser set (`dest="command"`). `config`, `skill` and `validate` each
  have a nested required set with `dest="action"`.
- Other commands are added by `add_*_parser` calls. `doctor` is present
  after those calls, and `parser_for_cli` then adds `--strict` to it. Which
  module defines the base `doctor` parser, and whether it has other flags,
  is `UNKNOWN` from the files read.
- `main` returns from an explicit branch for most commands. A command with
  no earlier branch reaches `resolve_config` with a configured provider
  required, unless it is `config` or `chat`.

Proposed:

| Name | Parser form | Effect on existing names |
|---|---|---|
| `project` | New top-level group; required actions `register`, `migrate-legacy`, `list` | Added only |
| `consent` | New top-level group; required actions `grant`, `show`, `revoke` | Added only |
| `accept` | New single top-level parser | Added only; separate from the existing `action` and `approval` commands |
| `setup` | New single top-level parser, flags only | Added only |
| `doctor` | Existing parser; one added flag `--json` | `--strict` and the text output are unchanged |
| `config`, `configure` | Not touched | Actions `init`, `show`, `path` and the bare `configure` are unchanged |
| `trust` | Not touched | The legacy trust command stays separate |

- There is one subparser group per noun with actions (`project`, `consent`).
  `dest="action"` is reused, as `config` does; the existing branches in
  `main` test `command` before `action`.
- None of `project`, `consent`, `accept` or `setup` is registered or
  dispatched by name in `cli.py`. Whether an imported `add_*_parser` already
  registers one of them is `UNKNOWN`; the build must confirm it does not.
- Each new command has its own branch in `main` before the provider config
  resolution, so none of them requires a configured provider to be reached.
- No new command accepts the provider options of `add_options`.

### 3.2 Exit codes

| Exit | Meaning | Basis |
|---|---|---|
| 0 | The command did what it states | Existing convention |
| 1 | Refusal or failure; nothing further is done | Existing handlers in `main` for `LLMToolError`, `OSError`, `UnicodeError` and `EOFError` |
| 2 | Parse error or invalid flag combination, with the fixed usage message | Existing `SafeParser.error`; applying it to flag combinations is proposed |
| 130 | Interrupted | Existing `KeyboardInterrupt` handler |

- A refusal of a new command prints `llmtool: <CODE>` on stderr, with no
  path, key or value.
- Existing: `main` returns 0 on `BrokenPipeError`. For a writing command,
  that exit alone is therefore not proof of a commit.
- An interrupted write may leave the orphan or temporary file described in
  the A13.1 note, section 2.3.

### 3.3 Project key

Proposed: the key is passed raw, never rewritten, and checked as in the
A13.1 note, section 2.1. Its positional argument is optional to the parser,
so that a missing key refuses `PROJECT_SELECTION_REQUIRED` (N7) with exit 1.
There is no default project and no inference from directory or environment.

### 3.4 Terminal rule

Proposed: "terminal" means that both stdin and stderr are terminals. Prompts
go to stderr. Confirmation defaults to no. There is no flag that skips a
confirmation of `consent` or `accept`.

### 3.5 Plan and apply

This applies to `project register`, `project migrate-legacy` and `setup`.

| Flags | Form |
|---|---|
| none of the four flags | Interactive; needs a terminal |
| `--plan --config <file>` | Plan; writes nothing and never prompts |
| `--apply --config <file> --plan-digest <hex>` | Apply; never prompts |
| any other combination | Exit 2 |

- A plan prints what would be written, then a last line
  `plan_digest=<64 lowercase hex>` (SHA-256).
- The digest binds the command, the project key, the config file bytes, the
  exact content to be written and every observed value the checks used. The
  step lists below add to this. The serialization is `UNKNOWN`.
- Apply builds the plan again from current inputs, repeats every check and
  compares digests before the first write. A malformed or different digest
  refuses `PLAN_DIGEST_MISMATCH` (proposed) and writes nothing.
- Supplying the digest of a plan is the explicit confirmation of the apply
  form. It is not Owner authorization for any external write.
- The config file is explicit user input. A file inside the target
  repository or its workspace is refused, because repository content cannot
  set or approve trust values.
- Unknown fields, secret value fields (R2) and consent fields (R4) refuse
  `PLAN_CONFIG_INVALID` (proposed).

### 3.6 Project trust file validation

This applies to `project register` and `project migrate-legacy`.

Per A13.1, `_validate_schema` in `trust.py` requires the legacy file to have
exactly the top-level keys `schema_version`, `canonical_root`,
`workspace_root`, `tasks_root`, `repository`, `ci_trust` and `tools`. The
proposed project file also has `project_id`, `repository_identity`,
`root_identity`, `target_branch`, `github_identity`, `permissions` and
`checks`, so that function would refuse every proposed project file. It is not
called on one, and the legacy format stays unchanged.

A project-schema validator is needed and is **not merged**; its file and
function are `UNKNOWN`. It checks the exact key sets of the A13.1 note,
section 4.2, where only `repository.approval_refs` may be omitted.

| Project file fields | Existing checks to reuse, per A13.1 | Needed in the project-schema validator |
|---|---|---|
| `canonical_root`, `workspace_root`, `tasks_root` | Root rules of `_validate_schema` and `_validate_roots` in `trust.py` | Applying them to the project file |
| `repository` | Slug, origin and `approval_refs` rules | `approval_refs` may be absent; then no approval reference is configured |
| `ci_trust` | Rules for the object form | `null` is allowed; the object is required only when a `github` check exists and must name a trusted workflow for each such check; the rule of at least one code check and one docs check stays for the legacy self-development project only |
| `tools` | Rules of `_validate_schema` and `_validate_tools` in `trust.py` | Applying them to the project file |
| `schema_version` | The refusal code name `TRUST_SCHEMA_VERSION_UNSUPPORTED` (N12) | The check of the project file version |
| `project_id` | None of the legacy field checks | The key syntax of A13.1 section 2.1, which is narrower than `_validate_project_id` in `project_context.py` |
| `repository_identity`, `root_identity`, `target_branch`, `github_identity`, `permissions`, `checks` | None of the legacy field checks | The rules of A13.1 section 4.2 |

Reusing a rule does not mean calling `_validate_schema` with the project file.
How the rules inside it are shared, and whether `_validate_roots` and
`_validate_tools` can take project file values as they are, is `UNKNOWN`.

## 4. Commands

### 4.1 `project register`

| Item | Contract (proposed) |
|---|---|
| Syntax | `llmtool project register [<key>] [--plan \| --apply] [--config <file>] [--plan-digest <hex>]` |
| Interactive | Not interactive only. The interactive form takes each trust value from the user, shows the proposed file and requires confirmation. On a non-terminal it refuses `PROJECT_INPUT_REQUIRED` (N32). An absent value or a declined confirmation refuses the same way |
| Plan and apply | Section 3.5. The config file supplies `canonical_root`, `workspace_root`, `tasks_root`, `repository`, `target_branch`, `github_identity`, `permissions`, `ci_trust`, `checks` and `tools`. Repository and root identity are observed, never supplied |
| Digest binding | Also binds the repository ID, device and inode pairs, the authenticated GitHub user and the registry state |
| Writes | Only under `<home>/.config/llmtool`, with the lock, order and single commit point of A13.1 sections 2.3 and 2.4 |
| Exit codes | 0 registered, or plan produced; 1 refusal, with the A13.1 code (for example N1, N2, N5, N6, N13 to N15, N21 to N27, N29, N32, N33); 2; 130 |
| JSON | None |
| Calls | Per A13.1: `project_context.py` `_validate_project_id` and `ProjectContext.from_trust`; `trust.py` `verify_repository`, the field checks that section 3.6 marks for reuse (not a call to `_validate_schema`), and `load_trust` for the legacy separation check. Whether `verify_repository` accepts project file values as it is: `UNKNOWN`. Project-schema validator (section 3.6), `ProjectContext` mapping adapter, further identity checks, registry reader, writer, key checks and planner: **not merged** |
| Parser | Action of the new `project` group; no existing name changes |

Per A13.1, registration and migration requested before the entry point
inventory is complete refuse `PROJECT_OPERATION_UNSUPPORTED` (N33). That note
marks the inventory question (O8) answered, and says that registration,
migration and the per-operation check depend on each listed reader applying
its section 5.1 rules. Whether the readers apply them is `UNKNOWN`.

### 4.2 `project migrate-legacy`

| Item | Contract (proposed) |
|---|---|
| Syntax | `llmtool project migrate-legacy [<key>] [--plan \| --apply] [--config <file>] [--plan-digest <hex>]` |
| Interactive | Not interactive only. The interactive form asks for the four new values with no defaults, shows the proposed file and requires confirmation. Non-terminal and absent input behave as in 4.1 |
| Plan and apply | Section 3.5. The config file supplies only `target_branch`, `github_identity`, `permissions` and `checks`. Values copied from the legacy file cannot be overridden |
| Digest binding | Also binds the legacy file digest, observed identity and registry state. Apply keeps the A13.1 re-read of the legacy bytes; a change between load and commit refuses `TRUST_CHANGED_DURING_RUN` (N31) |
| Writes | The project trust file and one registry replacement that sets the migration marker. The legacy file is not edited |
| Exit codes | 0 migrated, or plan produced; 1 refusal, with the A13.1 code (for example N28, N30 to N33); 2; 130 |
| JSON | None |
| Calls | Per A13.1: `trust.py` `load_trust` (legacy file only) and `verify_repository`; `project_context.py` `ProjectContext.from_trust`. The new project file is validated as section 3.6 states. Migration, project-schema validator, `ProjectContext` mapping adapter, further identity checks, registry writer and planner: **not merged** |
| Parser | Action of the new `project` group; no existing name changes |

Migration runs only when the user runs this command. `setup` and every other
command never trigger it. Rollback has no command (N20, O7). The N33
condition of 4.1 applies.

### 4.3 `project list`

| Item | Contract |
|---|---|
| Syntax | `llmtool project list [--json]` |
| Interactive | No; never prompts. Takes no key |
| Plan, apply, digest | Not applicable; read-only and offline |
| Behaviour | Lists registered keys with each row's trust status and the migration mark. The trust status comes from the merged listing logic, which checks each key's registered digest and project trust file; a bad row is shown with its code while the other rows still list. With no registry and `projects/` absent or empty, the list is empty. With no registry and entries in `projects/`, it refuses `PROJECT_REGISTRY_MISSING` (N3). The `projects/` check is read-only and uses the project file readers' no-symlink, owner-only, no-follow rules. Repository identity is not verified |
| Exit codes | 0 listed, including an empty list and non-OK rows; 1 for a registry-level refusal (the readers' fixed codes and `PROJECT_REGISTRY_INVALID`); 2; 130 |
| Text output | One sorted line per key: the key, then its status; the migrated key is followed by `legacy-migrated` |
| Calls | Registry and trust bytes: `project_files_read.py` `read_registry`, `read_project_trust` and `projects_directory_has_entries`; rows: `project_listing.py` `list_projects` |
| Parser | Action of the new `project` group; no existing name changes |

JSON shape, sorted by key, with no paths or digests:

```json
{
  "schema_version": 1,
  "projects": [
    {
      "project_id": "<key>",
      "repository": "<owner/name or null>",
      "target_branch": "<branch or null>",
      "status": "<OK or refusal code>",
      "legacy_migrated": false
    }
  ]
}
```

`repository` and `target_branch` are `null` when the row's status is not
`OK`.

### 4.4 Consent: common contract

- All three actions are **interactive only**. On a non-terminal each one
  refuses `INTERACTIVE_TERMINAL_REQUIRED` (proposed) with exit 1, before
  reading or writing the consent record. This includes `show`.
- There is no plan, apply, digest, config file or JSON form (R4).
- Per A13.1, the record that proves Owner authorization, its scope and its
  expiry are open (O5), and external writes stay refused
  `PROJECT_EXTERNAL_WRITE_UNAUTHORIZED` (N17). Naming these commands does
  not decide O5 or lift that refusal.
- Until a reviewed decision replaces the O5 refusal, no consent action may
  record anything that permits an external write. Scope and expiry arguments
  are `UNKNOWN`; none is defined here.
- Registration, migration, `setup`, a trust file and a `permissions` value
  never supply consent.

### 4.5 `consent grant`

| Item | Contract (proposed) |
|---|---|
| Syntax | `llmtool consent grant [<key>] --operation <class> [--operation <class> ...]` |
| Operation classes | Named explicitly with a repeatable `--operation`, limited to the allowed classes (`branch_push`, `pull_request_write`, `issue_write`, `merge`). None given, or a class outside that set, is a usage error (exit 2). There is no default and no `all` |
| Interactive | Only. Shows what would be granted and requires confirmation: the exact answer `yes <key>` |
| Plan, apply, digest | None. The write is bound to the selected project key, to the named operation classes and to the selected project's registered trust-file digest (the one the registry binds, not the global `trust.json`). The record lapses when that digest changes |
| Exit codes | 0 recorded; 1 refusal, including N7, N8, non-terminal (`INTERACTIVE_TERMINAL_REQUIRED`) and declined confirmation (`CONFIRMATION_DECLINED`); 2; 130 |
| JSON | None |
| Calls | Consent record writer: **not merged** |
| Parser | Action of the new `consent` group; no existing name changes |

### 4.6 `consent show`

| Item | Contract (proposed) |
|---|---|
| Syntax | `llmtool consent show [<key>]` |
| Interactive | Only (terminal required); asks no confirmation |
| Plan, apply, digest | Not applicable; read-only |
| Exit codes | 0 state shown, including no consent recorded; 1 refusal, including N7, N8, non-terminal or an unreadable record; 2; 130 |
| JSON | None |
| Calls | Consent record reader: **not merged** |
| Parser | Action of the new `consent` group; no existing name changes |

### 4.7 `consent revoke`

| Item | Contract (proposed) |
|---|---|
| Syntax | `llmtool consent revoke [<key>]` |
| Interactive | Only. Shows the recorded consent and requires the same exact confirmation as `grant`: the answer `yes <key>` |
| Plan, apply, digest | None. Acts on the selected project's record only |
| Exit codes | 0 revoked, or nothing recorded (a plain no-consent message is printed and nothing is asked); 1 refusal, including N7, N8, non-terminal or declined confirmation; 2; 130 |
| JSON | None |
| Calls | Consent record writer: **not merged** |
| Parser | Action of the new `consent` group; no existing name changes |

### 4.8 `accept`

| Item | Contract (proposed) |
|---|---|
| Syntax | `llmtool accept [<key>] --head <commit>` |
| Arguments | `--head` is required: a full commit ID of 40 lowercase hex characters. Abbreviations, branch names and `HEAD` are refused; there is no inference |
| Interactive | **Only.** On a non-terminal it refuses `INTERACTIVE_TERMINAL_REQUIRED` before writing. Shows the key and full head and requires confirmation |
| Plan, apply, digest | None. The record is bound to exactly that project and head and never carries over to another head |
| Meaning | Records manual acceptance. It is not a check, a check result, a formal review or consent, and it does not merge. It never turns `NOT_TESTED` into a pass or overrides a required failed or missing check |
| Exit codes | 0 recorded; 1 refusal, including N7, N8, non-terminal, declined confirmation, or a head that is not a full commit ID; 2; 130 |
| JSON | None |
| Calls | Acceptance record writer and head verification: **not merged** |
| Parser | New single top-level parser; no existing name changes |

### 4.9 `doctor`

| Item | Contract |
|---|---|
| Syntax | `llmtool doctor [--strict] [--json]` (`--json` is proposed). Not project-scoped; takes no key |
| Interactive | No; never prompts |
| Plan, apply, digest | Not applicable. Existing: offline and read-only |
| Exit codes | Existing: 0; 1 when diagnostics metadata is degraded, when `--strict` and overall is `not-ready`, for an invalid config, or when the store cannot be read; 2 for a parse error; 130. `--json` changes none of them |
| Errors | Existing messages on stderr. With `--json`, a failure before the report prints no JSON |
| Calls | Existing: `doctor.py` `run_doctor` and `doctor_output`; `config.py` `inspect_config`. JSON rendering: **not merged** |
| Parser | Existing parser; adding one flag keeps every current invocation valid. Whether `--json` is already defined on it is `UNKNOWN` |

Proposed JSON shape. It carries the same facts as the existing text lines and
adds no configuration string, path or credential value. With `--strict` or
degraded metadata, the object is still printed and the exit code carries the
result. Angle brackets mark placeholders; the types of settings and store
values are `UNKNOWN` from the files read and follow their sources.

```json
{
  "schema_version": 1,
  "offline_only": true,
  "persistence_supported": "<boolean>",
  "settings": {
    "persist_metadata": "<value>",
    "max_runs": "<value>",
    "max_total_bytes": "<value>",
    "max_age_days": "<value>",
    "max_run_bytes": "<value>"
  },
  "provider": {
    "type": "<provider type>",
    "readiness": "ready | not-configured",
    "executable": "available | missing | not-applicable",
    "credential": "<existing status word>"
  },
  "overall": "ready | not-ready",
  "store": {
    "state": "<value>",
    "run_count": "<value>",
    "active_count": "<value>",
    "unknown_count": "<value>",
    "root_unknown_count": "<value>",
    "staging_count": "<value>"
  },
  "capacity": "ok | blocked",
  "metadata": "<value>",
  "damaged_count": "<value>"
}
```

The existing credential status words are `literal-configured`,
`env-configured-present`, `env-configured-absent`, `not-configured` and
`not-applicable`.

### 4.10 `setup`

| Item | Contract (proposed) |
|---|---|
| Syntax | `llmtool setup` (interactive); `llmtool setup --plan --config <file>`; `llmtool setup --apply --config <file> --plan-digest <hex>` |
| Interactive | The bare form only. On a non-terminal it refuses `INTERACTIVE_TERMINAL_REQUIRED` before calling any step (R3). The plan and apply forms never prompt |
| Plan and apply | Section 3.5. The project key is an explicit field of the config file |
| Digest binding | One digest covers the ordered steps and each step's bound inputs. All of it is checked before the first write, and each step repeats its own checks before writing |
| Partial failure | Apply stops at the first refusal. Earlier committed steps stay committed and are reported; there is no rollback or automatic retry |
| Exit codes | 0 every requested step succeeded, or plan produced; 1 refusal of setup or of a step, reporting the step's code; 2; 130 |
| JSON | None |
| Calls | Orchestrator, shared plan digest and non-interactive step interfaces: **not merged** |
| Parser | New single top-level parser; `config`, `configure` and `doctor` are unchanged |

Steps, each runnable on its own (R1):

| Step | Standalone command | Interactive `setup` | Plan and apply `setup` |
|---|---|---|---|
| Provider profile | `llmtool configure` (existing, `configure.py` `run_configure`) | Not called until an environment-variable-name-only interface exists (R2); `setup` names the command | Not available: no standalone non-interactive form exists. A provider section refuses `PLAN_CONFIG_INVALID` |
| Project registration | `llmtool project register` | Calls the step | Calls the step |
| Readiness report | `llmtool doctor` | Calls the step; read-only | Not part of the digest or of apply |
| Consent | `llmtool consent grant` | Not run; `setup` may name the command | Never (R4) |

`setup` never runs `project migrate-legacy`, `accept`, `consent revoke` or
`config init --force`. Existing `config.py` functions `init_config` and
`save_config` write user config; `setup` does not call them itself (R5).

## 5. Gates

- Exact-head documentation check.
- Formal review by a Reviewer of another model family.

## 6. Open questions

Each concerns a module interface that is not merged. An affected action is
not built past the stated limit until a reviewed decision answers it.

| ID | Interface | Question | Until decided |
|---|---|---|---|
| Q1 | Registry module (4.1 to 4.3) | Which file and functions provide the registry reader, writer and planner, and what lock does a plan or list take without writing? | For `list`: reader `project_files_read.read_registry`, `read_project_trust` and `projects_directory_has_entries`; rows `project_listing.list_projects`; no lock. Writer and planner: `UNKNOWN` |
| Q2 | Planner (3.5) | What are the config file format and the digest serialization, and which module owns the digest shared with `setup` (R5)? | No apply form |
| Q3 | Consent record (4.4 to 4.7) | The O5 record, scope, expiry, storage, arguments, refusal code and revoke result when nothing is recorded | No consent permits an external write (N17) |
| Q4 | Acceptance record (4.8) | Where is it stored, how is the authorized human established, and must the head be verified in the registered repository? | `accept` records nothing |
| Q5 | `doctor` JSON (4.9) | Which function returns the structured report that both text and JSON use? | Text output only |
| Q6 | Provider step (4.10) | Which interface configures a provider profile with environment variable name fields only, interactively and from a plan? | `setup` does not run the step |
| Q7 | Policy onboarding (4.10) | A13.4 proposes materializing an all-paused worker policy. Which standalone command does this? | Not a `setup` step (R1) |
| Q8 | Orchestrator (4.10) | How does a second apply treat a step that an earlier apply already committed? | The step's own refusal applies, for example N2 |
| Q9 | Project-schema validator (3.6, 4.1, 4.2) | Which file and function validate the project trust file, and how are the existing field checks shared with it? | `project register` and `project migrate-legacy` write nothing |
