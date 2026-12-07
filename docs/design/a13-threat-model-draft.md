# A13 threat model (DRAFT)

Status: **DRAFT.** Docs only. This note grants no authority, changes no gate, and is not a security review or acceptance. It is written as input to the independent security review in A13.7 acceptance.
Tracking: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793).
Source inspection basis: Task source SHA `dc297c974e7cb8f8971adfbc9d03fbae57d744c2`. No test, run, install or probe was performed.

## 1. Reading rules

Only these files were read:

- [AGENTS.md](../../AGENTS.md)
- Design notes: [GitHub target identity](a13-1-github-target-identity-design.md), [registration and trust](a13-1-registration-trust-design.md), [packaging resources](a13-4-packaging-resources-design.md), [npm launcher](a13-npm-launcher-design.md), [test execution modes](a13-test-execution-modes.md)
- Modules: [ai_github_exec.py](../../tools/llmtool/llmtool/ai_github_exec.py), [config_override.py](../../tools/llmtool/llmtool/config_override.py), [evidence_binding.py](../../tools/llmtool/llmtool/evidence_binding.py), [external_write_authorization.py](../../tools/llmtool/llmtool/external_write_authorization.py), [project_atomic_write.py](../../tools/llmtool/llmtool/project_atomic_write.py), [write_operation_class.py](../../tools/llmtool/llmtool/write_operation_class.py)

Labels on mitigations:

| Label | Meaning |
|---|---|
| **code** | Read in one of the modules above. Whether any caller uses it is UNKNOWN unless stated |
| **note** | Stated by a design note about existing code that was not read here |
| **proposed** | A design proposal. The notes describe it as not implemented at their own source basis; its state at this note's basis is UNKNOWN unless a module above shows it |
| **rule** | Text in AGENTS.md. A text rule is not by itself technical enforcement |

UNKNOWN means the read files do not establish the point. Where a mitigation names no file and function, or only a document, the read files establish no implementing file and function for it (UNKNOWN). Each asset section names the documents its **proposed** and **rule** items come from. Each threat lists the attacker or failure, the mitigation, the residual risk and what is missing. PR numbers for individual mitigations are UNKNOWN unless given.

## 2. Same-user non-boundary

The repository's Residual statement ([AGENTS.md](../../AGENTS.md), Delivery and claims) reads:

> Residual (Owner S2): a same-user AI can still merge directly. Nothing here is a security boundary; never claim the process prevents this.

AGENTS.md also records, for the #926 decision, "same-user accident guards only, not a security boundary", and the module description of `ai_github_exec.py` says that launcher "is not a containment or security boundary".

This note reuses that statement for every per-user file below. A process running as the same user, including a same-user AI, is **not** held back by file modes, digests, locks, strict parsers or refusal codes. It is assumed able to read, change, replace or delete the file. The mitigations in this note address accidents, other local accounts or malformed input, as each says. None is claimed to stop the same user.

| Per-user file or record | Location (state) | Same-user statement |
|---|---|---|
| AI-only GitHub configuration directory | `<home>/.config/gh-ai` (note); project-scoped directory (proposed) | Applies: not a security boundary against the same user |
| Owner `gh` configuration | `<home>/.config/gh` (note) | Applies: not a security boundary against the same user |
| Local OpenCode credential | Location UNKNOWN (rule: D8a) | Applies: not a security boundary against the same user |
| External write authorization record | Location UNKNOWN | Applies: not a security boundary against the same user |
| Manual acceptance record | Location and format UNKNOWN (proposed) | Applies: not a security boundary against the same user |
| Task, D6 and Host registration records | Location UNKNOWN (note names the readers) | Applies to each as a local record: not a security boundary against the same user |
| Test evidence records | Location UNKNOWN | Applies: not a security boundary against the same user |
| Legacy `trust.json` | `<home>/.config/llmtool/trust.json` (note) | Applies: not a security boundary against the same user |
| `registry.json` | `<home>/.config/llmtool/` (proposed) | Applies: not a security boundary against the same user |
| `registry.lock` | `<home>/.config/llmtool/` (proposed) | Applies: not a security boundary against the same user |
| Project `trust.json` | `<home>/.config/llmtool/projects/<key>/` (proposed) | Applies: not a security boundary against the same user |
| Project temporary file | Destination directory (code: `write_project_file`) | Applies: not a security boundary against the same user |
| User configuration override files | Directory returned by `user_config_dir`; exact path UNKNOWN (code) | Applies: not a security boundary against the same user |
| Per-user worker dispatch policy | Location open (proposed) | Applies: not a security boundary against the same user |
| Per-user developer routes file | Location and existence open (proposed) | Applies: not a security boundary against the same user |
| User-level llmtool config (role accounts and models) | Location UNKNOWN (rule) | Applies: not a security boundary against the same user |
| Approved install pin | `~/.local/state/llmtool/approved-install.json` (note) | Applies: not a security boundary against the same user |
| Install identity record | User state area; filename open (proposed) | Applies: not a security boundary against the same user |

## 3. Asset: user GitHub credentials and identity

Per-user files here (AI and Owner `gh` configuration) fall under the section 2 statement: not a security boundary against the same user.

Sources: [GitHub target identity](a13-1-github-target-identity-design.md) sections 2, 3 and 5; AGENTS.md.

### GH-1 A wrapped command takes or misuses the AI credential

- **Attacker or failure:** any command run through the launcher, or repository content that gets such a command run.
- **Mitigation:** code: `ai_github_exec.py` `main` refuses `gh` calls whose first argument is `auth`, except exactly `auth status` (`AI_GH_AUTH_REFUSED`).
- **Residual risk:** the module states that any wrapped command holds the AI credential, and that environment access, `sh -c`, `git credential fill` and `gh` aliases are not blocked. The check looks only at the first argument after `gh`.
- **Missing:** a containment boundary. Credential isolation for untrusted commands is UNKNOWN.

### GH-2 A different program answers as `gh`

- **Attacker or failure:** an altered `PATH`, or a planted executable named `gh`.
- **Mitigation:** code: `verified_ai_env` runs without a shell, with closed standard input and a 30 second timeout, and requires the reported login to equal `ai_login()`.
- **Residual risk:** `verified_ai_env` invokes the bare name `gh`, so lookup depends on the environment's `PATH`; the login check trusts that program's output. `main` runs the wrapped command with `os.execvpe`, which also searches `PATH`.
- **Missing:** use of a pinned tool path in this launcher. The proposed project trust file has `tools.gh_path` (proposed), but this module does not read it.

### GH-3 A stale verified environment is reused

- **Failure:** the configuration directory, `HOME`, the login or the active project changes after the first verification in a process.
- **Mitigation:** code: `clear_verified_ai_env_cache` clears the cache. proposed: re-verify or key the cache by project identity, configuration revision, configuration directory and expected login.
- **Residual risk:** `verified_ai_env` returns the process-global `_verified_env` before looking at its arguments, so a later call is not re-checked and can receive an environment built for different inputs.
- **Missing:** the proposed cache change. Callers of the clear function are UNKNOWN.

### GH-4 The configuration directory is redirected

- **Attacker or failure:** a changed `HOME`, or changed contents of the AI configuration directory.
- **Mitigation:** code: `verified_ai_env` refuses a missing directory (`AI_GH_CONFIG_MISSING`), a failed login probe (`AI_GH_LOGIN_CHECK_FAILED`), a probe that reached its time limit (`AI_GH_LOGIN_TIMEOUT`) and a probe that returned a different login (`AI_GH_LOGIN_MISMATCH`), without reporting probe output. A check that did not finish and a different login are therefore reported with different reason words.
- **Residual risk:** the home value (the `home` argument, otherwise `HOME` from the environment, otherwise the platform home) is passed to `ai_github_env`, and the note places the directory under it. This module checks only that the result is a directory, not its owner or mode. Which inherited variables `ai_github_env` removes or overrides is UNKNOWN.
- **Missing:** project-bound directory resolution (proposed); evidence of how inherited GitHub credential variables are handled.

### GH-5 One login stands for several actors

- **Attacker or failure:** an agent acting as another role, or an AI action read as an Owner action.
- **Mitigation:** rule: separate Reviewer context and D6 record; login identity never proves independence. proposed: project `owner_login` differs from `ai_login`; the AI directory accepts only `ai_login`; separate `verified_owner_env`.
- **Residual risk:** rule: the AI-account pilot (#1234) has not passed and all agents still post as one login. note: `task_advance.py` `_owner_acceptance_code` accepts either `owner_login()` or `ai_login()`. How this fits the AI-only login check in `verified_ai_env` for each current posting path is UNKNOWN.
- **Missing:** verified identity separation; a decision on single-account users (open).

### GH-6 Excessive or uninspectable permissions

- **Failure:** a credential can write to other repositories, administer the repository or bypass branch protection.
- **Mitigation:** proposed: permission probes that refuse with `AI_PERMISSION_EXCESSIVE` or `GITHUB_PERMISSIONS_UNVERIFIABLE`. rule: ruleset `protect-main` blocks force pushes and deletion of main.
- **Residual risk:** note: no universal read-only API reports fine-grained token permissions or cross-repository write isolation. rule: the ruleset has no required status checks.
- **Missing:** the probes; the token mechanism and the excessive-permission threshold (both open).

### GH-7 Credentials copied during migration

- **Failure:** automation copies a `gh` credential into a project directory.
- **Mitigation:** proposed: never copy silently; explicit Owner authorization or direct user login. rule: credentials need explicit Owner authorization; D8a forbids printing, logging, persisting, copying or enumerating the OpenCode credential.
- **Residual risk:** the rules are text. Technical enforcement is UNKNOWN.
- **Missing:** the migration path decision (open).

## 4. Asset: consent and acceptance records

The authorization record, manual acceptance record and Task, D6 and Host records fall under the section 2 statement: not a security boundary against the same user.

Sources: [registration and trust](a13-1-registration-trust-design.md) sections 1, 4 and 6; [test execution modes](a13-test-execution-modes.md); AGENTS.md.

### CA-1 A consent record is forged or edited

- **Attacker or failure:** a same-user process writes a record with `confirmed` set to true.
- **Mitigation:** code: `external_write_authorization.py` `check_external_write` and `_is_well_formed` require exactly four keys, `confirmed` exactly true, a 64-character lowercase hex digest, a non-empty list of allowed operations, and a matching digest, project and operation.
- **Residual risk:** these checks establish shape and match only. The record carries no author, signature or provenance.
- **Missing:** proof that a human or the Owner created the record. Storage, creation flow and protection are UNKNOWN.

### CA-2 Consent is broader or longer-lived than intended

- **Failure:** one record authorizes later writes the human did not consider.
- **Mitigation:** code: `check_external_write` refuses when the trust digest changed (`refuse_trust_mismatch`) or the operation class is not listed.
- **Residual risk:** the record has no expiry, repository, branch, pull request or head field. Consent is per operation class, including `merge`, for as long as record and digest match.
- **Missing:** scope and expiry. The registration note lists the record, scope and expiry as open question O5; whether O5 has since been decided is UNKNOWN.

### CA-3 A write path skips or misclassifies the consent check

- **Failure:** a new or unlisted write action, or a caller that treats an unknown-action refusal as "no consent needed".
- **Mitigation:** code: `write_operation_class.py` `classify_write_action` maps a closed list of actions and returns `refuse_unknown_action` otherwise; `_mapping_is_well_formed` is checked at import. proposed: refusal N17 `PROJECT_EXTERNAL_WRITE_UNAUTHORIZED` for each real external write without verifiable authorization.
- **Residual risk:** read actions and unmapped writes get the same refusal code, so the code alone does not tell a caller which it saw. Both modules are pure and enforce nothing unless called.
- **Missing:** evidence that every external write path calls both functions (UNKNOWN); a stated caller rule for unknown actions. Which digest callers pass as the current trust digest is UNKNOWN.

### CA-4 Relayed Owner decisions or verdicts are wrong

- **Attacker or failure:** a PM misquotes the Owner, edits a Reviewer output, or posts a fabricated verdict.
- **Mitigation:** rule: relayed comments are marked `actor=PM` and quote the Owner; verdicts are unedited and labelled; a PASS binds reviewer, Task, pull request, exact head and evidence; a Codex PASS needs one matching completed review dispatch claim; no response is not consent.
- **Residual risk:** all agents post as one login (GH-5), and the Residual statement applies: a same-user AI can still merge directly.
- **Missing:** independent authentication of Owner decisions. The implementation of the `task complete` checks was not read.

### CA-5 Manual acceptance replaces a required check

- **Failure:** a human confirmation or preset is used in place of failed or missing evidence.
- **Mitigation:** proposed: manual acceptance is a separate record per project and head, never a check entry; it cannot override a required check; `NOT_TESTED` revisions are never merged automatically.
- **Residual risk:** enforcement is UNKNOWN.
- **Missing:** record format, storage, writer and verification.

## 5. Asset: registry and project trust files

The legacy `trust.json`, `registry.json`, `registry.lock`, each project `trust.json` and the project temporary file fall under the section 2 statement: not a security boundary against the same user.

Sources: [registration and trust](a13-1-registration-trust-design.md) sections 2 to 7. Its statements about existing code are from its own earlier source basis.

### RT-1 Trust or registry content is altered

- **Attacker or failure:** a manual or malicious edit changes roots, origins, permissions or check commands.
- **Mitigation:** proposed: `trust_sha256` in the registry must match the project file (`PROJECT_TRUST_DIGEST_MISMATCH`); strict exact-key parsing; the shared reader's no-follow walk, mode and link checks; explicit confirmation at registration. note: `trust.py` reads the legacy file with such checks.
- **Residual risk:** the digest and the file it covers are both per-user, so the same user can rewrite both. note: the owner-only `0700` rule applies to the last directory only today.
- **Missing:** a second anchor (open question O10). Update and re-validation design (O7).

### RT-2 Unsafe or interrupted writes

- **Failure:** a name collision, partial write, symlink swap or crash.
- **Mitigation:** code: `project_atomic_write.py` `create_project_directory` creates exclusively, leaves existing entries untouched and verifies type, mode and owner; `write_project_file` uses an exclusive `0600` temporary file with a random name, syncs, renames and syncs the directory, and removes only a temporary file it created.
- **Residual risk:** `create_project_directory` calls `os.chmod` on the path, which follows links by default, after `mkdir` and before the no-follow open. It performs no directory sync, and a later check failure leaves the directory behind. `write_project_file` does not check the parent's owner or mode, or walk its ancestors without following links. A failure while syncing the directory reports `PROJECT_WRITE_FAILED` after the destination has already changed.
- **Missing:** the registry writer lock is not in this module (proposed); whether callers supply it and verify ancestors is UNKNOWN. Orphan handling is manual.

### RT-3 The repository or checkout is not the registered one

- **Attacker or failure:** rename, transfer, re-creation under the same name, a replaced checkout, or an added push URL.
- **Mitigation:** note: `trust.py` `verify_repository` checks top level, Git directory and the `origin` fetch URL. proposed: numeric repository ID, device and inode, all fetch and push URLs, and GitHub user, checked before each mutation.
- **Residual risk:** note: the existing check does not cover push URLs, repository ID or filesystem identity. The interval between check and remote write is unclosed (O3). Git settings may redirect transport despite matching URLs (O4). Device number stability is open (O2).
- **Missing:** decisions on O2, O3 and O4; current implementation state of the proposed checks is UNKNOWN.

### RT-4 One project's authority is used on another

- **Failure:** key collision, case folding, overlapping roots, default selection or an unbound legacy record.
- **Mitigation:** proposed: strict project key, collision and uniqueness checks, explicit selection with no default, and refusals such as `PROJECT_CONTEXT_MISMATCH` and `PROJECT_RECORD_UNBOUND`.
- **Residual risk:** note: the existing `_validate_project_id` accepts path separators and `..`. macOS ACL and case behaviour are unverified (O12).
- **Missing:** implementation evidence (UNKNOWN); macOS verification.

### RT-5 Old readers, removal or downgrade skip the new rules

- **Failure:** an older build, an embedded reader copy, or removal of the registry and `projects/`.
- **Mitigation:** proposed: every legacy operation takes a shared lock and runs the legacy separation check. note: the registration design inventories `load_trust` callers, embedded `_load_trust` copies and built-in anchors.
- **Residual risk:** note: older builds consult neither marker nor check; `tools/safe-git` is outside the owner literal guard test.
- **Missing:** O10; evidence that each inventoried reader applies the rules (UNKNOWN).

### RT-6 Target repository content influences trust

- **Attacker or failure:** content in an external repository that suggests or sets trust values, policy or check commands.
- **Mitigation:** proposed: values come from explicit user input; policy comes only from the project file; repository content is untrusted; commands are argument lists without a shell; the format has no key to weaken the merge floor.
- **Residual risk:** a user can confirm a value suggested by discovery. A configured command can still run repository code (see TX-1).
- **Missing:** implementation evidence (UNKNOWN).

## 6. Asset: per-user route and policy overrides

Each override file, the per-user dispatch policy, developer routes file and user-level config fall under the section 2 statement: not a security boundary against the same user.

Sources: [packaging resources](a13-4-packaging-resources-design.md) sections 3, 4 and 6; AGENTS.md.

### OV-1 An override grants dispatch or changes routes

- **Attacker or failure:** a same-user process places a valid override that allows a paused worker or changes a route, model, role or budget.
- **Mitigation:** rule: `worker-dispatch.json` is the sole source of Owner dispatch authority and the gate rereads and validates it. note: `worker_dispatch.py` `_parse_policy` and `developer_routes/__init__.py` `load_route_config` validate strictly. code: `config_override.py` `resolve_config_resource` returns the source label `USER_OVERRIDE` or `SHIPPED_DEFAULT`.
- **Residual risk:** a well-formed override wins over the shipped default. This module does not parse content, so validity of content depends on the consumer.
- **Missing:** which resources use this resolver (UNKNOWN); how a per-user policy relates to the sole-source rule; whether the source label is recorded or shown (UNKNOWN).

### OV-2 Unsafe override file or a swap after the check

- **Attacker or failure:** a symlink, non-regular or oversize file, or replacement between check and use.
- **Mitigation:** code: `_check_user_override` refuses a configuration directory that is a symlink or not a directory, and an invalid entry (`USER_OVERRIDE_INVALID`), with no fallback to the default.
- **Residual risk:** the resolver returns a path, not the checked bytes, so a consumer reads the file again. This module checks no ancestor of the configuration directory and no owner or mode.
- **Missing:** the checks inside `_read_regular_file` (not read; UNKNOWN); evidence that consumers revalidate what they read.

### OV-3 The environment redirects configuration, or an override disappears

- **Attacker or failure:** a changed `XDG_CONFIG_HOME` or home value; deletion of an override.
- **Mitigation:** code: `_normalize_home` and `_resolve_user_config_dir` require absolute paths and refuse bad types.
- **Residual risk:** another absolute directory passes. An absent directory or entry silently selects the shipped default, which may be less restrictive; whether shipped defaults are restrictive is open.
- **Missing:** the exact precedence in `user_config_dir` (UNKNOWN); a decision on the shipped default.

### OV-4 Two active policy copies disagree

- **Failure:** source, package, installed and user copies differ.
- **Mitigation:** note: `worker_dispatch.py` `evaluate` returns `WORKER_POLICY_AMBIGUOUS` when the default path is used and existing candidates differ. code: shipped candidates go to `locate_resource` with an ambiguity code. proposed: keep ambiguity refusal when two active copies disagree.
- **Residual risk:** `resolve_config_resource` returns a valid user override without comparing it with shipped candidates.
- **Missing:** reconciliation of override precedence with the proposed ambiguity refusal; the behaviour of `locate_resource` (UNKNOWN).

### OV-5 A new installation can dispatch before the user decides

- **Failure:** a shipped policy carries allowed entries or someone else's evidence.
- **Mitigation:** proposed: an all-paused per-user template with no Owner-specific data, parsed by the same strict parser.
- **Residual risk:** note: a generic template cannot satisfy `_parse_policy` before the user's repository configuration exists.
- **Missing:** template form, evidence reference and policy location (open).

## 7. Asset: npm artifact and launcher

The install identity record and approved install pin fall under the section 2 statement: not a security boundary against the same user. The npm launcher design describes nothing as implemented; current state is UNKNOWN.

Sources: [npm launcher](a13-npm-launcher-design.md) sections 2 to 7; [packaging resources](a13-4-packaging-resources-design.md) sections 2, 7 and 8.

### PK-1 Hostile or wrong Python through `PATH` or an override

- **Attacker or failure:** a planted interpreter earlier in `PATH`, or an override variable pointing at one. The Task names `LLMTOOL_PYTHON`; the read files mention only "an explicit user override", so that name's behaviour is UNKNOWN.
- **Mitigation:** proposed: override first, then usual names; a bounded probe for version 3.9 or newer that imports no project code and uses no network; fixed refusal; no Python download.
- **Residual risk:** probing and launching execute the chosen program, and a version report does not establish that it is trustworthy. It runs the core as the user.
- **Missing:** candidate order, upper version bound and Windows launcher scope (open); any check of interpreter path or ownership; handling of Python environment variables and the inherited environment (UNKNOWN).

### PK-2 Dependencies or vendored code are substituted

- **Attacker or failure:** a modified or wrong dependency, such as PyYAML, in the user's interpreter, or a stale vendored copy.
- **Mitigation:** proposed: the launcher runs no package manager; a missing required dependency fails closed. v1 bundles no Python runtime.
- **Residual risk:** refusing a missing dependency does not verify a present one. Vendoring is one unchosen option.
- **Missing:** the dependency source decision (open); version and integrity rules for any vendored code (UNKNOWN).

### PK-3 Package manifest includes too much or too little

- **Failure:** tests, workspaces, per-user state or Owner-specific configuration are packed, or a data file or helper script is omitted.
- **Mitigation:** proposed: a `package.json` `files` allowlist with stated exclusions; helper scripts as package data; missing resources fail closed. note: today `pyproject.toml` declares only `llmtool*` packages and the dispatch policy data file.
- **Residual risk:** no wheel or npm artifact was built or inspected.
- **Missing:** final layout and data-file choices (open); a check of the packed contents. Any further manifest format is UNKNOWN.

### PK-4 The artifact is tampered with after install, or identity is forged

- **Attacker or failure:** changed installed files, or an edited identity record.
- **Mitigation:** proposed: a per-user record whose `integrity` is the npm value; note: `artifact_identity.py` `check_artifact_identity` fails closed on missing, unreadable or mismatching identity, and `install_mode.py` `decide_install_mode` refuses bad metadata.
- **Residual risk:** the source of the observed `integrity` is unresolved, so installed mode is not claimed verified. The install hook does not re-hash the installed tree. The same user can edit record and files.
- **Missing:** observed-integrity source and binding; `artifact_digest` derivation; linked-directory installs; record filename (all open).

### PK-5 Wrong copy or wrong mode is run

- **Failure:** a stale global install, another package copy, a broken checkout treated as installed, or installed mode treated as fresh.
- **Mitigation:** proposed: resolve the core relative to the launcher with no fallback; installed mode only from metadata; source-first resource lookup, trying the installed location only when the source path is not the active installation. note: `source_freshness.py` `require_fresh_source` refuses unknown, stale, unapproved or dirty source unless the explicit override is set.
- **Residual risk:** note: an explicit stale-source override exists.
- **Missing:** installed-mode statuses, pin use and override rule (open).

### PK-6 Publication and install-time supply chain

- **Attacker or failure:** a look-alike or taken package name, an unauthorized publish, a compromised release, or a skipped or altered install hook.
- **Mitigation:** proposed: publication, tags, name availability and provenance need explicit Owner authorization; with hooks skipped, installed mode stays unavailable.
- **Residual risk:** name availability is unverified. An install hook is code run at install time.
- **Missing:** publishing identity, release provenance and update verification (UNKNOWN); hook mechanism per package manager (open).

## 8. Asset: test execution

Evidence and acceptance records fall under the section 2 statement: not a security boundary against the same user.

Sources: [test execution modes](a13-test-execution-modes.md) (it cites Roadmap amendment [PR #2923](https://github.com/davidcatcat/davidcattoolsproject/pull/2923)); [registration and trust](a13-1-registration-trust-design.md) section 4; AGENTS.md.

### TX-1 Local runner executes untrusted code

- **Attacker or failure:** a candidate change or external repository whose tests read credentials or alter per-user files.
- **Mitigation:** proposed: `local` mode runs at a recorded commit; credential and worktree isolation cannot be disabled; commands come from the trust file without a shell.
- **Residual risk:** `local` is the proposed default for new users and runs on the user's machine. A shell-free command can still run arbitrary repository code. The same-user statement applies to everything it can reach.
- **Missing:** the isolation mechanism, environment filtering and network policy (UNKNOWN).

### TX-2 Evidence is accepted as bound but the tests did not pass

- **Failure:** a caller reads "accepted" as "passed".
- **Mitigation:** code: `evidence_binding.py` `evidence_binding_status` requires one known outcome for every selected test.
- **Residual risk:** it returns accepted for `FAIL`, `ERROR` and `SKIP` outcomes too, because it checks binding, not success.
- **Missing:** a gate that evaluates outcomes. The module states it is pure and not wired in.

### TX-3 Evidence is forged, stale or replayed, including GitHub evidence

- **Attacker or failure:** a fabricated evidence mapping, an older run for the same commit, or a run on a different ref.
- **Mitigation:** code: `evidence_binding_status` matches project, full 40-character commit, mode and test selection and refuses with fixed codes. proposed: `ci_trust` names a trusted workflow. rule: skipped, cancelled, timed-out or pending jobs are `NOT_RUN`; Actions are GitHub-owned and pinned to a commit SHA.
- **Residual risk:** the function trusts the supplied mapping; it has no source, signature, run identity, workflow or time field. A longer object name is refused as unverified.
- **Missing:** an authenticated collector for each mode, rerun selection, and how a pull request checkout ref maps to the head. Protection against candidate changes to test selection or workflows is UNKNOWN.

### TX-4 GitHub CI result is trusted at the wrong stage or skipped

- **Failure:** a disabled workflow, a PR-only run used as pre-PR proof, or a merge without checks.
- **Mitigation:** proposed (decided): the pre-PR test is `remote`; GitHub CI gates the PR stage only; no silent mode fallback. rule: required exact-head checks must be SUCCESS; a repository variable can skip workflows and a skipped job is never PASS.
- **Residual risk:** rule: the main ruleset has no required status checks and the Integrator checks gates; the Residual statement applies.
- **Missing:** server-side enforcement of required checks.

### TX-5 Remote runner, current and future

- **Attacker or failure:** a compromised or wrong host, leftover state from earlier runs, hostile test code on the host, or altered returned results.
- **Mitigation:** rule: tests run through `llmtool task remote-test` on EC2; no `sudo` or root; the resource inventory grants no SSH authority; self-hosted CI is retired. proposed: `remote` mode uses a configured user-owned host and fails rather than falling back.
- **Residual risk:** user ownership of a host does not show that its results are genuine. Current host verification, run isolation, cleanup, network access and result integrity are UNKNOWN.
- **Missing:** a design for the future remote runner for other projects, including host identity, credential handling, isolation and evidence authentication (UNKNOWN).

## 9. Asset: provider egress

The local OpenCode credential, dispatch policy and user config fall under the section 2 statement: not a security boundary against the same user.

Sources: AGENTS.md; [packaging resources](a13-4-packaging-resources-design.md) section 3; [GitHub target identity](a13-1-github-target-identity-design.md) section 1.

### EG-1 Secrets or private data are sent to a provider or search

- **Attacker or failure:** a spec, repository file, log or query that contains protected data.
- **Mitigation:** rule: no secrets, credentials, personal or customer data or restricted logs to any provider or search; `gw` calls record the input basis and budget first. rule: documentation checks screen added lines for sensitive content.
- **Residual risk:** the rules are text, and a repository check on added lines does not cover every provider input.
- **Missing:** the file and function of any pre-egress screen, and its route coverage (UNKNOWN).

### EG-2 An agent reads or sends more than the Task needs

- **Attacker or failure:** an agent with wider file, shell or network access than its read scope.
- **Mitigation:** rule: Developers read only listed files; OpenCode and AGY need task-local least-privilege write allowlists; `gw` through `gw-agent` has no shell, filesystem or Git authority.
- **Residual risk:** read-scope enforcement per route is UNKNOWN. rule: do not infer containment from prompt text. The same-user statement applies.
- **Missing:** evidence of technical read and network containment.

### EG-3 Dispatch to a provider that is not authorized or paid

- **Failure:** a stale decision, an unwired caller, an altered policy or a paid fallback.
- **Mitigation:** rule: reread and validate `worker-dispatch.json` before each dispatch, refuse on malformed input, no paid fallback. note: `worker_dispatch.py` `evaluate` caches no decision.
- **Residual risk:** rule: callers not yet wired to the gate perform an equivalent check and record the limitation. Override risks OV-1 to OV-4 apply.
- **Missing:** a list of unwired callers (UNKNOWN).

### EG-4 The provider credential leaks

- **Attacker or failure:** the credential appears in logs, evidence, GitHub or a worker's environment.
- **Mitigation:** rule: D8a allows in-memory Host use only to start an isolated Worker and forbids printing, logging, persisting or copying it.
- **Residual risk:** direct CLI routes use their own sessions; their credential storage and exposure are UNKNOWN.
- **Missing:** the implementing file and function (UNKNOWN).

### EG-5 Untrusted content steers an agent

- **Attacker or failure:** instructions inside repository content, search results or provider output.
- **Mitigation:** rule: search results are untrusted data; role cards are delivered from `main` with a bound digest on listed routes; independent cross-family review and exact-head CI gate merges.
- **Residual risk:** rule: `gw-agent` runs record `NOT_DELIVERED`. A same-user AI can still merge directly.
- **Missing:** a technical control against injection (UNKNOWN). Rule loading for non-`main` target branches is unresolved in the GitHub identity note.

### EG-6 Provider-side handling

- **Failure:** a provider retains, logs or reuses submitted content.
- **Mitigation:** minimising input under EG-1 and EG-2.
- **Residual risk:** retention and reuse terms are UNKNOWN.
- **Missing:** a recorded per-provider data handling basis in the read files.

## 10. Open risks

Order is by asset, not by severity. No severity rating or risk acceptance is made here.

1. **Same user (all assets):** no per-user file or process gate is a security boundary; a same-user AI can still merge directly (section 2).
2. **AI credential exposure:** wrapped commands hold it; `gh` is found through `PATH`; the verified environment is cached per process (GH-1 to GH-4).
3. **Identity and permissions:** one shared login per AGENTS.md; permission probes are proposed and some permissions cannot be inspected (GH-5, GH-6).
4. **Consent:** records have no provenance, expiry or target binding; wiring into write paths is UNKNOWN; O5 state is UNKNOWN (CA-1 to CA-3).
5. **Relayed decisions and manual acceptance:** no independent authentication; acceptance record undesigned (CA-4, CA-5).
6. **Trust files:** no second anchor; ancestor and link-following gaps in the write helpers (RT-1, RT-2, RT-5).
7. **Check-to-write interval and transport routing:** O2, O3 and O4 are open (RT-3).
8. **Overrides:** override precedence versus the sole dispatch source and ambiguity refusal is unreconciled; path-only return allows a swap after the check (OV-1 to OV-4).
9. **Launcher interpreter and dependencies:** `PATH` and override trust, and dependency source, are undecided (PK-1, PK-2).
10. **Artifact identity and release:** observed integrity has no chosen source; publication and update verification are unresolved (PK-3 to PK-6).
11. **Test evidence:** binding acceptance is not test success; evidence is unauthenticated; the module is not wired in (TX-2, TX-3).
12. **Test runners:** local and remote isolation and remote result integrity are UNKNOWN; required checks are not enforced by the main ruleset (TX-1, TX-4, TX-5).
13. **Egress:** pre-egress screening, containment, credential storage and provider retention are UNKNOWN (EG-1 to EG-6).
14. **Coverage of this draft:** only the files in section 1 were read. Implementation and wiring state outside them is UNKNOWN, and independent security review is still required.
