# Design note: publish and guidance refresh in a project worktree (#2793)

Status: design note only. It changes no code, setting or rule, and it does not authorize anything. Writing to an external repository keeps its own authorization ([ROADMAP](../../tools/llmtool/ROADMAP.md): "external repository writes and public publication keep their own authorization"; A11b: "F2 general user-repository mutation NOT AUTHORIZED, except `task advance` in this repository"). [worker-dispatch.json](../../tools/llmtool/worker-dispatch.json) remains the sole source of dispatch authority.

Source commit: `c9636aba87976312d37b023b2ca5986b0c5475e0`.

## How this note separates facts from reasoning

- **[Read]** a statement taken from code or text read for this note at the source commit. It names the file and function.
- **[Task]** a statement given by the Task about the first attempt (pull request 4368, not merged) and its three failed verdicts. That pull request and its verdicts were not read (no network); these statements are the Task's, not checked here.
- **[Reasoning]** the writer's analysis and decisions. None of it is a code fact.
- **UNKNOWN** something this note did not read and does not guess. Open questions for the Advisor are collected in §11.

Files read from the Task's read list: [ROADMAP.md](../../tools/llmtool/ROADMAP.md), [worktree-lifecycle.md](../../.claude/skills/safe-git/worktree-lifecycle.md), [command-decision-boundary-proof-4202.md](command-decision-boundary-proof-4202.md) (as a format model), [d6_origin_binding.py](../../tools/llmtool/llmtool/d6_origin_binding.py), [origin_url_check.py](../../tools/llmtool/llmtool/origin_url_check.py), [project_active_selection.py](../../tools/llmtool/llmtool/project_active_selection.py), [project_context.py](../../tools/llmtool/llmtool/project_context.py), [project_trust_schema.py](../../tools/llmtool/llmtool/project_trust_schema.py), [source_freshness.py](../../tools/llmtool/llmtool/source_freshness.py), [task_advance.py](../../tools/llmtool/llmtool/task_advance.py) (the publish, guidance, guard and step-entry functions named below), [task_completion.py](../../tools/llmtool/llmtool/task_completion.py) (`_git`, `collect_git_snapshot`, `_reject_legacy_grafts`, `_trusted_slug`, `_github_get` head, the part imports), [task_end_worktrees.py](../../tools/llmtool/llmtool/task_end_worktrees.py) (module text, `_git_env`, `_run_git`, `project_git_reads_safe`), [d6_worktree_lifecycle.py](../../tools/llmtool/scripts/d6_worktree_lifecycle.py) (project constants, `_run_git`, project trust and origin functions, `_refuse_project_git_programs`, `record_result` head).

Read outside the read list (the run had a command tool): [guidance_refresh.py](../../tools/llmtool/llmtool/guidance_refresh.py), [guidance_conflict.py](../../tools/llmtool/llmtool/guidance_conflict.py), [task_completion_part3.py](../../tools/llmtool/llmtool/task_completion_part3.py) (`read_authenticated_main_sha`, `_commit_present`, `ensure_main_commit`, `head_adds_only_main`, `_private_git_repository`), [ai_github_exec.py](../../tools/llmtool/llmtool/ai_github_exec.py) (`verified_ai_env`), [github_identity.py](../../tools/llmtool/llmtool/github_identity.py) (`ai_github_env`), [cli.py](../../tools/llmtool/llmtool/cli.py) (the `task` branch that calls `require_fresh_source`), [trust.py](../../tools/llmtool/llmtool/trust.py) (`PROJECT_ENV` only), [a13-threat-model-draft.md](a13-threat-model-draft.md) (RT-6), and `tools/llmtool/scripts/docs_check.py` (to meet the documentation check).

Not read, so **UNKNOWN** where it matters: pull request 4368 and its verdicts; `read_d6_registration` and the D6 registration fields; `task_submission_cli._validate_trusted_main_pin`; `_developer_tip` beyond its head; the lifecycle's `_llmtool_modules` loader; every test file.

Words used: **project mode** is a `task advance` step on a Task whose D6 worktree belongs to a registered project (not llmtool's own repository); **own mode** is every other step; **the runner** is the one protected Git runner this note proposes (§4, §5); **the publish path** is `task_advance._publish_task` and what it calls; **the guidance refresh path** is `guidance_refresh.refresh_guidance_hashes` inside publish and the `RESOLVE_GUIDANCE` step (`_guidance_candidate`, `_resolve_guidance`).

## 1. Background, checked against main

### 1.1 Repository content is untrusted

- **[Read]** ROADMAP, A13 "Boundaries and definition of done": "target repository content is untrusted and cannot grant itself permissions". A13 onboarding: "repository content cannot authorize execution, credentials, network access or policy changes".
- **[Read]** [a13-threat-model-draft.md](a13-threat-model-draft.md), RT-6 "Target repository content influences trust": mitigation "repository content is untrusted; commands are argument lists without a shell"; missing "implementation evidence (UNKNOWN)".
- **[Reasoning]** A project worktree's Git settings (`.git/config`, the per-worktree file, any included file) and its hooks folder are written by whoever writes in the worktree, the Developer included. They are repository content in this sense even though Git does not commit them.

### 1.2 The read path for project trees

- **[Read]** `d6_worktree_lifecycle._run_git` runs `/usr/bin/git --no-optional-locks --no-replace-objects -c core.fsmonitor=false -c core.hooksPath=/dev/null -c gc.auto=0` with an environment built from nothing: `PATH=/usr/bin:/bin`, `HOME`, `LC_ALL=C`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_ATTR_NOSYSTEM=1`, `GIT_OPTIONAL_LOCKS=0`, `GIT_NO_LAZY_FETCH=1`, `GIT_TERMINAL_PROMPT=0`, `GIT_PAGER=cat`, `PAGER=cat`. It sets no protocol limit.
- **[Read]** `d6_worktree_lifecycle._refuse_project_git_programs` reads `git config --list -z --show-scope`, skips the `command` scope, and refuses (`D6_PROJECT_GIT_PROGRAM_CONFIGURED`) a key that is empty or matches `PROJECT_PROGRAM_CONFIG_RE`, a list of names: `filter.*`, `include.*`, `includeif.*`, `submodule.*`, `alias.*`, `pager.*`, `credential.*`, `gpg.*`, `diff.external`, `diff.*.textconv|command`, `merge.*.driver`, `core.sshcommand|editor|pager|askpass|gitproxy|alternaterefscommand|fsmonitor`, `sequence.editor`, `uploadpack.packobjectshook`, `extensions.partialclone`, `trailer.*.command`, `remote.*.uploadpack|receivepack|vcs|promisor|partialclonefilter`. With `worktree=True` it also refuses `.gitmodules` and gitlinks (`160000` index entries).
- **[Read]** `task_end_worktrees._git_env` and `_run_git` carry the same environment and the same three switches except `gc.auto=0`. `task_end_worktrees.project_git_reads_safe` holds a **second, shorter** list: `filter.`, `include.`, `includeif.`, `submodule.` prefixes, `diff.external`, `core.alternaterefscommand`, `extensions.partialclone`, `diff.*.command|textconv`, `remote.*.promisor|partialclonefilter`, plus the same `.gitmodules` and gitlink checks.
- **[Read]** `task_completion._git` (used by `collect_git_snapshot`, `_commit_present` and `_private_git_repository`) runs `/usr/bin/git --no-pager` with `core.useReplaceRefs=false`, `core.fsmonitor=false`, `core.hooksPath=/dev/null`, `core.untrackedCache=false`, `core.attributesFile=/dev/null`, `core.pager=cat`, `color.ui=false`, `protocol.allow=never`, and the lifecycle environment plus `GIT_NO_REPLACE_OBJECTS=1`, `GIT_LITERAL_PATHSPECS=1`, `TMPDIR=/tmp`. It checks no setting.
- **[Reasoning]** So main already has three hardened Git callers and two different deny lists. Neither list names `core.hooksPath`, `remote.*.url`, `remote.*.pushurl` or `url.*.insteadOf`.

### 1.3 Registered remote addresses

- **[Read]** `project_context._validate_origins`: `allowed_origins` is a list of one or two distinct strings, each exactly `git@github.com:<slug>.git` or `https://github.com/<slug>.git`, where `<slug>` passed `_validate_slug`.
- **[Read]** `origin_url_check.verify_origin_urls` refuses (`TRUST_REPOSITORY_INVALID`) unless the fetch list and the push list are both non-empty lists of strings and every entry is in `allowed_origins`, by exact membership.
- **[Read]** `d6_origin_binding.verify_origin_binding(site, project, fetch_urls, push_urls)` maps that refusal to the site's code (`D6_ORIGIN_INVALID` for create, rebind, retire, release). `d6_worktree_lifecycle._verify_project_origin` feeds it from `git remote get-url --all origin` and `git remote get-url --push --all origin`.
- **[Reasoning]** The check covers the remote named `origin` only. Another remote name, and a `url.<base>.insteadOf` or `pushInsteadOf` rewrite, are not looked at. `get-url` reports the address after such rewrites, but which rewrite applies at push time also depends on settings read at that time.

### 1.4 How publish and guidance refresh run Git and gh on main

- **[Read]** `task_advance._publish_run_git(root, args)` runs `['git', *args]` (found on `PATH`) with `cwd=root`. For `push`, `fetch`, `pull`, `ls-remote`, `clone` it uses `ai_github_exec.verified_ai_env()`; for every other command it passes no `env`, so the whole process environment is inherited. It adds no `-c` switch.
- **[Read]** `github_identity.ai_github_env` starts from the process environment, deletes `GH_*`, `GITHUB_*`, `SSH_*`, `GIT_TRACE*`, `GIT_CONFIG_*`, `GIT_ASKPASS`, `GIT_SSH*`, `GIT_CONFIG_GLOBAL`, `GIT_CONFIG_SYSTEM`, `GIT_CURL_VERBOSE`, sets `GH_CONFIG_DIR`, and adds three command-scope settings: `credential.helper` empty, then `credential.helper` = `!gh auth git-credential`, and `url.https://github.com/.insteadOf` = `git@github.com:`. **[Reasoning]** So on main every remote Git call reaches GitHub over HTTPS, and the user's own global and system Git settings are read (only the variables that redirect them are removed).
- **[Read]** `task_advance._publish_run_gh(root, args)` runs `['gh', *args]` with `cwd=root` and `verified_ai_env()`.
- **[Read]** `task_advance.advance` wraps both runners in `_guarded_runner`, which calls the Task's external-action guard before each command that `_external_command` classes as external. That guard re-checks the Task record and lineage; it does not look at Git settings.
- **[Read]** `guidance_refresh._default_git_runner` runs plain `git`; under publish it is not used, because `_publish_task` passes `git_runner`.
- **[Read]** `guidance_conflict.can_resolve` and `build` run through `task_completion_part3._private_git_repository`: a temporary bare repository with its own minimal `config`, using the project's object directory as `GIT_ALTERNATE_OBJECT_DIRECTORIES` (or as `GIT_OBJECT_DIRECTORY` with `persist_objects=True`), through `task_completion._git`. The worktree's own settings are not read there.

### 1.5 Calls outside any protection

- **[Task]** The first attempt left two calls outside any protection: the fetch of the main branch made through the freshness check, and the GitHub command line tool run in the project root.
- **[Read]** The fetch: `task_completion_part3.ensure_main_commit(root, main_sha)` calls `source_freshness._fetch_origin_main(root)` when the commit is not local. That function runs `git -c http.lowSpeedLimit=1 -c http.lowSpeedTime=60 fetch --no-auto-gc --quiet --no-tags origin main` with `cwd=root` and `ai_github_env`: no hook, fsmonitor or protocol switch, and the remote is the name `origin`, resolved from the worktree's settings. Callers on the publish path: `_adopt_remote_main_merge`, and `_publish_base_commits` through `materialize_main`. `head_adds_only_main` calls it too.
- **[Read]** The gh tool: `_publish_run_gh` with `cwd=root` (§1.4). **[Reasoning]** gh locates its repository from the Git remotes of its working directory, so it runs Git inside the project root with none of the switches above. Which Git commands a given gh version runs is **UNKNOWN**; the design below does not depend on it.
- **[Read]** The freshness check itself, `source_freshness.source_freshness`, works on llmtool's own checkout (`Path(llmtool.__file__).resolve().parents[3]`). `cli.py` calls `require_fresh_source()` for Task actions marked `needs_fresh_source`. It never touches a project tree; only `_fetch_origin_main`, reused with a project root, does.

### 1.6 Comparison against llmtool's own repository

- **[Task]** The first attempt compared against llmtool's own repository where the project's was meant.
- **[Read]** On main, the comparisons the publish and guidance paths make are all bound to llmtool's own trust: `task_completion_part3.read_authenticated_main_sha` reads `_github_get('git/ref/heads/main')`, and `_github_get` takes `_trusted_slug()` (from `trust.load_trust()`, llmtool's own trust) unless `_slug` is passed. `_guidance_candidate` and `_resolve_guidance` compare the pull request's repositories with `task_completion._trusted_slug()`. `_publish_base_commits` and `_publish_task_scope_bases` read `refs/heads/main`; `_publish_created_pr` passes `--base main`; `_guidance_candidate` requires `pr['base']['ref'] == 'main'`.
- **[Read]** A project's trust has its own `target_branch` (`project_trust_schema.validate_project_trust`) and its own slug (`project_active_selection.load_selected` → `ProjectTrustConfig.repository`).

### 1.7 The three ways the first attempt was failed

- **[Task]** It refused settings by a list of names and was failed three times: (1) a hooks directory setting; (2) a remote address naming a program transport; (3) a push address naming a local repository whose own hooks then run.
- **[Read]** None of `core.hooksPath`, `remote.*.url`, `remote.*.pushurl`, `url.*` is in either deny list on main (§1.2).
- **[Reasoning]** (1) A `-c core.hooksPath=/dev/null` on the command line outranks the same key in the repository, but any call that lacks the switch (for example the gh tool's own Git calls, or `_publish_run_git` as it is on main) runs the hooks the setting names. (2) A transport that runs a program is reached whenever Git takes the address from the worktree's settings and no protocol limit is in force; `_publish_run_git` and the lifecycle `_run_git` set none. (3) A push to a local path starts the receiving side in that other repository under that repository's own settings and hooks, which the calling command's switches do not govern. Exactly which variables Git passes to the receiving side is not settled here, and the design below does not depend on it: it never pushes anywhere but the registered HTTPS address.
- **[Reasoning]** All three share one root: the attempt decided what is dangerous by naming it. Git keeps adding settings that start programs or redirect transports, and a name list is always one entry short. Hence the fail-closed rule in §2.

## 2. Decision 1: the rule for Git settings in a project worktree

**[Reasoning]** Fail-closed, as the Advisor directed: a setting is accepted only when it is on a short list of settings known to start no program and reach no address, each with the value check it needs. Every other key refuses, whatever its value.

How the settings are read:

- The runner reads `git config --list -z --show-scope --includes` in the same working directory, with the same environment and the same `-c` switches as the command it is about to run, immediately before **every** Git command it runs in the worktree. So the list is the one that command would see, including the repository file, any included file and the per-worktree file.
- Scope `command` must equal, entry for entry, the runner's own switches (§4); anything else there refuses. Scopes `system` and `global` must be empty (the environment switches them off); any entry refuses. Scopes `local` and `worktree` are checked against the list below. An unknown scope, an unreadable or malformed answer, or a non-zero exit refuses.
- `include.*` and `includeIf.*` are not on the list, so a repository that includes a file refuses on the include key itself; what the included file says never needs judging. `extensions.*` are not on the list, so `extensions.worktreeConfig` refuses; without it Git ignores the per-worktree file, and with it the per-worktree entries are in scope `worktree` and judged anyway.
- `.gitmodules` in the worktree, a gitlink in the index, or a legacy grafts file refuse, as on main (`_refuse_project_git_programs`, `project_git_reads_safe`, `_reject_legacy_grafts`).
- The refusal is `PROJECT_GIT_SETTING_REFUSED` with the scope and the key name only. A value is never printed, logged or stored.

The accepted list, with value checks. It is the set `git clone` and `git worktree add` write for a plain GitHub clone; nothing else is needed by the publish path.

| Key (case-insensitive; subsection exact) | Value check |
|---|---|
| `core.repositoryformatversion` | `0` or `1` |
| `core.filemode`, `core.logallrefupdates`, `core.ignorecase`, `core.precomposeunicode`, `core.symlinks` | a Git boolean word only (`true`, `false`, `yes`, `no`, `on`, `off`, `1`, `0`) |
| `core.bare` | false |
| `remote.origin.url` | exactly one entry, and it is in the project's `allowed_origins` |
| `remote.origin.fetch` | exactly `+refs/heads/*:refs/remotes/origin/*` |
| `branch.<name>.remote` | `origin` |
| `branch.<name>.merge` | `refs/heads/` followed by a name that passes the project's branch-name check |

- **[Reasoning]** `remote.origin.url` is accepted only so an ordinary clone is not refused; the runner never reaches a remote through it (§3). `remote.origin.pushurl`, any other remote name, `url.*`, `core.hooksPath`, `core.worktree`, `core.sshCommand`, `credential.*`, `http.*`, `protocol.*`, `user.*`, `commit.gpgSign` and every key not in the table refuse.
- **[Reasoning]** Attributes in `.gitattributes` or `info/attributes` can name a filter or diff driver, but a driver is a program only through a `filter.*`, `diff.*` or `merge.*` setting, which refuses. So the settings rule also closes the attribute route; `core.attributesFile=/dev/null` and `GIT_ATTR_NOSYSTEM=1` stay as on main.
- **[Reasoning]** The list is deliberately small. Real repositories often carry more (for example line-ending or pull settings, or Git LFS filters); each addition is an Advisor decision (§11 Q2), never a default.

## 3. Decision 2: how a remote is reached

- **[Reasoning]** Only the registered address, given to Git explicitly. The runner takes the project's slug from the selected `ProjectContext` and uses `https://github.com/<slug>.git`, the HTTPS form `project_context._validate_origins` permits for that slug. It checks the address with `origin_url_check.verify_origin_urls([address], [address], allowed_origins)` when the project registered the HTTPS form; when only the SSH form is registered it uses the HTTPS form of the same slug, which is what main already reaches through the `insteadOf` rewrite in `ai_github_env` (§1.4). Confirm with the Advisor (§11 Q3).
- **[Reasoning]** No remote name is ever passed, so no `remote.*` or `url.*` setting is consulted. The network commands do not run in the worktree's settings at all: they run in a private bare repository like `_private_git_repository` (§1.4), with the project's object directory as alternates for `push` and as the object directory for a fetch that must land objects:
  - `ls-remote <address> refs/heads/<branch>`;
  - `fetch --no-auto-gc --no-tags --no-write-fetch-head <address> <exact sha>`;
  - `push <address> <exact sha>:refs/heads/<task branch>`.
- **[Reasoning]** Transports: HTTPS only, the one llmtool itself uses (§1.4). The environment carries `GIT_ALLOW_PROTOCOL=https`, which per the Git documentation acts like `protocol.allow=never` plus an allowance for each listed protocol and overrides settings; the command line also carries `-c protocol.allow=never -c protocol.https.allow=always`. Local paths, `file`, `ext` and SSH are refused by Git before any program starts. The marker tests in §8 prove this on a real Git rather than relying on the documentation.
- **[Reasoning]** Credentials come only from llmtool's own command-scope helper (`ai_github_env`), as on main. The project's settings are not read in the private repository, so they cannot add a helper.

## 4. Decision 3: environment, switches and hooks

**[Reasoning]** Every Git call the runner makes, local or network, carries:

- Program: `/usr/bin/git`, as `d6_worktree_lifecycle._run_git` and `task_completion._git` use. Never a `PATH` lookup.
- Environment built from nothing: `PATH=/usr/bin:/bin`, `HOME`, `LC_ALL=C`, `TMPDIR=/tmp`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_ATTR_NOSYSTEM=1`, `GIT_OPTIONAL_LOCKS=0`, `GIT_NO_LAZY_FETCH=1`, `GIT_NO_REPLACE_OBJECTS=1`, `GIT_TERMINAL_PROMPT=0`, `GIT_PAGER=cat`, `PAGER=cat`, `GIT_ALLOW_PROTOCOL=https` (also for local commands, where it only refuses). Network calls add exactly the variables `ai_github_env` sets (`GH_CONFIG_DIR` and its three command-scope settings). No other `GIT_*` variable, no editor variable and no inherited `GIT_DIR` or `GIT_WORK_TREE` is passed.
- Switches: `--no-pager --no-optional-locks --no-replace-objects -c core.hooksPath=/dev/null -c core.fsmonitor=false -c core.untrackedCache=false -c core.attributesFile=/dev/null -c core.pager=cat -c color.ui=false -c gc.auto=0 -c maintenance.auto=false -c commit.gpgSign=false -c protocol.allow=never -c protocol.https.allow=always`. Diff reads keep main's fixed `_PUBLISH_SCREEN_DIFF` options (`--no-ext-diff --no-textconv` among them).
- Process: `stdin` closed, its own session, bounded output, the timeouts main uses, refusal codes only (no stderr text kept except the push cause words main already reads, `_publish_push_cause`).

Hooks are files, not settings, so they are handled in two places:

- Local commands in the worktree (`commit`, `merge --ff-only`, ref updates): `core.hooksPath=/dev/null` in command scope replaces the repository's own hooks folder for every hook Git would run (`pre-commit`, `commit-msg`, `post-commit`, `post-merge`, `reference-transaction` and the rest). The hooks folder is never read, listed or run. A `core.hooksPath` in the repository refuses under §2 anyway.
- Network commands: they run in the private bare repository, which has no hooks folder, with the same switch. The receiving side is GitHub over HTTPS, never a local repository.

Before each step the runner also re-checks that `rev-parse --show-toplevel` and `--git-common-dir` give the registered root and common directory (as `collect_git_snapshot` does), so a `.git` file pointed elsewhere refuses before settings are judged.

## 5. Decision 4: every command of the two paths, with its treatment

Marks: **G** goes through the runner in the worktree (settings checked first); **N** replaced by a runner network call in the private repository with the explicit address; **H** replaced by a gh call with an explicit repository, run from a private empty directory outside any repository; **X** refused in project mode (never run); **P** private-repository read already on main, kept but moved onto the runner's environment. Code functions are in `task_advance` unless named.

### 5.1 Publish path (`_publish_task`)

| # | Where | Command on main | Project mode |
|---|---|---|---|
| 1 | `_publish_task` | `rev-parse --show-toplevel` | G |
| 2 | `_publish_task` | `branch --show-current` | G |
| 3 | `_publish_task` | `ls-files --others --ignored --exclude-standard -z` | G |
| 4 | `_publish_task` | `diff --no-renames --name-only -z HEAD` | G |
| 5 | `_publish_task` | `ls-files --others --exclude-standard -z` | G |
| 6 | `_publish_task` | `ls-remote --heads origin refs/heads/<branch>` | N |
| 7 | `_publish_task` | `rev-parse --verify HEAD` | G |
| 8 | `_publish_task` | `merge-base --is-ancestor <remote> HEAD` | G |
| 9 | `_adopt_remote_main_merge` | `fetch --no-auto-gc --no-tags origin <sha>` | N |
| 10 | `_adopt_remote_main_merge` | `cat-file -e`, `merge-base --is-ancestor` | G |
| 11 | `_adopt_remote_main_merge` | `read_authenticated_main_sha()` (GitHub read, llmtool's slug) | project slug and branch (§6) |
| 12 | `ensure_main_commit` (part3) | `_commit_present` (`task_completion._git`) | G |
| 13 | `ensure_main_commit` (part3) | `source_freshness._fetch_origin_main(root)`: `fetch ... origin main` | N (exact pinned sha) |
| 14 | `_reject_legacy_grafts`, `_developer_tip` | `rev-parse` reads, ancestry reads | G |
| 15 | `_adopt_remote_main_merge` | `merge --ff-only <sha>`, `rev-parse` | G |
| 16 | `_publish_base_commits` | `cat-file -e` | G |
| 17 | `_publish_base_commits` | `ls-remote --heads origin refs/heads/main` | N (project target branch) |
| 18 | `_publish_base_commits` | `materialize_main` → `ensure_main_commit` | as 12 and 13 |
| 19 | `_publish_added_commits` | `_reject_legacy_grafts`; `rev-list --parents HEAD --not ...` | G |
| 20 | `_publish_task_scope_bases` | `ls-remote` | N |
| 21 | `_publish_task_scope_bases` | `cat-file -e`, `merge-base --is-ancestor`, `merge-base`, `diff --name-only` | G |
| 22 | `_publish_commit_paths` | `ls-tree -r`, `diff --name-only` | G |
| 23 | `_publish_commit_diff`, `_publish_blob_reader` | `diff-tree -p`, `diff -p` with fixed options, `cat-file blob` | G |
| 24 | `_publish_task` | `add -- <paths>` | G |
| 25 | `_publish_task` | `diff --cached --name-only` | G |
| 26 | `_publish_task` | `commit -m <title> -m <task line>` | G (identity: §11 Q1) |
| 27 | `_publish_task` | `rev-parse`, `rev-list` (own-commit check) | G |
| 28 | `_publish_task` | guidance refresh block | X (§5.2) |
| 29 | `_record_d6_result` | lifecycle `record_result(...)` without `project` | lifecycle `record_result(..., project=<key>)`, its own protected Git |
| 30 | `_publish_task` | `push origin HEAD:refs/heads/<branch>` | N (`push <address> <sha>:refs/heads/<branch>`) |
| 31 | `_require_published_head` | `rev-parse --verify HEAD`; `ls-remote` | G; N |
| 32 | `_read_open_prs`, `_publish_pr` | `gh pr list --head <b> --state open --json ...` | H |
| 33 | `_publish_created_pr` | `gh pr create --head <b> --base main ...` | H, base is the project's target branch |
| 34 | `_recheck_created_pr` | `gh pr view <n> --repo <r> --json ...` | H |
| 35 | `_recheck_created_pr` | `gh repo view --json nameWithOwner` | replaced by comparing with the project slug; no call |
| 36 | `_recheck_created_pr` | `gh api user` | H |
| 37 | `_publish_created_pr` | `gh pr close <n> --repo <r>` | H |
| 38 | `_publish_created_pr` | `gh pr comment <n> --repo <r> --body ...` | H |
| 39 | `_advance_step` → `_find_published_pr` | `gh pr list --head <b> --state all` | H |
| 40 | `_advance_step` → `_d6_snapshot` | `collect_git_snapshot` reads (`task_completion._git`) | G |
| 41 | `_advance_step` → `_pr_snapshot` | `_github_get('pulls/<n>')` with llmtool's slug | project slug (§6) |

**[Reasoning]** H in detail: every gh call gets `--repo <project slug>` (or an explicit `repos/<slug>/...` path for `gh api`), runs with its working directory a fresh private empty directory and `GIT_CEILING_DIRECTORIES` set to that directory's parent, so even a Git call gh makes on its own finds no repository and no project setting. Whether `gh pr create` accepts this without a local repository is **UNKNOWN**; if not, piece 5 uses `gh api` calls on `repos/<slug>/pulls` instead (§11 Q6). Refusal codes stay main's (`PUBLISH_GITHUB_FAILED` and the rest).

### 5.2 Guidance refresh path

| Where | Commands on main | Project mode |
|---|---|---|
| `_publish_task` → `guidance_refresh.refresh_guidance_hashes` | `rev-parse`, `ls-tree`, `diff --name-only`, `diff --name-only HEAD -- <config>`, `ls-files --others -- <config>`, `cat-file blob` (config and each guidance file), a file write of `tools/llmtool/guidance-drift.json`, `add`, `diff --cached`, `commit`, `rev-parse` | X: the block is not entered |
| `_advance_step` → `_guidance_candidate` | `_trusted_slug()`, `collect_git_snapshot`, `read_authenticated_main_sha`, `_commit_present`, `fetch ... origin <main>`, `guidance_conflict.can_resolve` (private repository: `merge-tree`, `ls-tree`, `cat-file`, `rev-parse`) | X: returns no candidate, so the step stops as main does for a conflict it cannot resolve (`MERGE_PR_CONFLICT`) |
| `_resolve_guidance` | `ls-remote` (twice), `guidance_conflict.build` (private repository with the project's objects persisted: `merge-tree`, `ls-tree`, `cat-file`, `rev-parse`, `read-tree`, `update-index`, `write-tree`, `commit-tree`, `hash-object`), `push`, `merge --ff-only`, lifecycle `record_result`, `record_published_pr` | X: not reached; a direct call refuses `PROJECT_GUIDANCE_UNSUPPORTED` before any command |

**[Reasoning]** Why refused and not protected: `guidance_refresh` maintains llmtool's own guidance digest file for llmtool's own `AGENTS.md` and `CLAUDE.md` (`CONFIG_REL_PATH`, `GUIDANCE_FILES`). In a project those names are ordinary project files and the digest file does not belong to the project. Running the step would write an llmtool file into a project tree, which the lifecycle already forbids for project worktrees ("nothing of llmtool is written into the project's worktree", [worktree-lifecycle.md](../../.claude/skills/safe-git/worktree-lifecycle.md)). If a project later wants its own digest, that is a new decision (§11 Q7).

## 6. Decision 5: which repository the main-branch comparison uses

**[Reasoning]** In project mode every comparison uses the selected project's registered repository and branch, never llmtool's trust:

- the GitHub read of the trusted tip: `read_authenticated_main_sha` takes the project slug (`_github_get(..., _slug=<project slug>)`, a parameter `_github_get` already has) and reads `git/ref/heads/<target_branch>` from the project trust;
- the published-base reads (rows 17, 20) use `refs/heads/<target_branch>` at the registered address;
- the pull request base is `<target_branch>`; pull request repository checks compare with the project slug;
- `_pr_snapshot` and `_find_published_pr` read the project repository.

The project comes from the explicit selection (`project_active_selection.load_selected`) and must equal the `project_id` in the worktree's D6 record, as `task_end_worktrees._handle` already requires (`project == os.environ.get(PROJECT_ENV)`). A missing or unequal selection refuses; there is no fallback to llmtool's own trust in either direction. A project that names llmtool's own repository is already refused at creation (`_refuse_own_repository`, `D6_PROJECT_IS_OWN_REPOSITORY`).

Not settled from the code read: how `_validate_trusted_main_pin` in `task_submission_cli` binds the recorded main pin for a project Task (**UNKNOWN**, §11 Q5), and which D6 registration field `_d6_snapshot` would expose for `project_id` (**UNKNOWN**, §11 Q4).

## 7. Decision 6: what stays exactly as on main in own mode

**[Reasoning]** For llmtool's own repository nothing changes, byte for byte: `_publish_run_git` and `_publish_run_gh` with their environments, the guarded runners, every argv in §5.1 including `origin`, `refs/heads/main` and `--base main`, the guidance refresh block and the `RESOLVE_GUIDANCE` step, `source_freshness` (both the freshness check and `_fetch_origin_main` as called today), `read_authenticated_main_sha` with llmtool's trust, and `_record_d6_result` without `project`. Project mode is chosen only from the explicit project selection plus the D6 record (§6); own mode never reads the new runner.

Hardening own mode with the same runner is attractive but is a separate decision: own mode relies on the user's global settings today (for example the commit identity), so it would change behaviour (§11 Q8).

## 8. Decision 7: tests that prove the outcome

**[Reasoning]** Each test builds a throwaway repository and a linked worktree with real Git, writes a **marker program** (a small executable that, if run, creates a marker file in a test-owned directory and does nothing else), configures the repository so that a careless call would run it, runs the real project-mode publish step, and asserts both the expected refusal or result and that the marker file does not exist.

Each test also has a positive control that runs plain `git` on the same fixture and asserts the marker **does** appear, so a test cannot pass because the fixture was inert. No test contacts the network: the runner's HTTPS leg is replaced by a recorded fake only where a test needs a step to go past it, and those tests also assert the exact argv and environment handed to it. No test uses any credential-shaped string; the marker programs touch only the marker path (Owner #763 A).

| Test | Fixture | Expected |
|---|---|---|
| T1 hooks setting (verdict 1) | `extensions.worktreeConfig=true` and, in the per-worktree file, `core.hooksPath` naming a folder of marker hooks (`pre-commit`, `post-commit`, `reference-transaction`, `pre-push`) | `PROJECT_GIT_SETTING_REFUSED` before the first command; no marker |
| T2 program transport (verdict 2) | `include.path` to a file that sets `remote.origin.pushurl`, and a `url.*.insteadOf` entry that rewrites the registered HTTPS address, both to an address using a program transport that runs the marker | refused on the include key; no marker. Second case: the runner's network command, given the built environment, against such an address directly: Git refuses the transport; no marker |
| T3 local push address (verdict 3) | `remote.origin.pushurl` naming a local bare repository whose own `pre-receive` and `post-receive` hooks run the marker; a second remote with the same | refused on the key; no marker in the receiving repository's marker path |
| T4 unknown setting | one key of a made-up section with a harmless value, nothing else | `PROJECT_GIT_SETTING_REFUSED` naming scope and key, value not in the output |
| T5 hooks folder (not a setting) | marker hooks in the repository's own hooks folder, accepted settings only | publish runs `add`, `commit` and `merge --ff-only` for real; commit made; no marker |
| T6 gh outside the project | a fake `gh` (test-owned) that records its working directory and asks Git for a toplevel | the recorded directory is outside the worktree and Git finds no repository; `--repo <slug>` present |
| T7 main fetch replaced | project mode with a commit missing locally; `source_freshness._fetch_origin_main` replaced by a function that fails the test if called | the runner's network fetch is called with the explicit address and exact sha, never a remote name |
| T8 own mode unchanged | own-mode publish with injected runners | argv and environment arguments identical to main's for every row of §5.1 |

T1 to T4 are the one-per-way tests the Task asks for; T5 to T8 pin the hook folder, the two formerly unprotected calls and own mode. A settings fixture that the list accepts (a plain clone) is the positive case inside T5.

## 9. Decision 8: pieces, product files and the owner of the runner

**[Reasoning]** Owner of the runner: **`task_completion`**, next to `_git`. It is the existing module that already holds the hardened Git reader shared by `task_advance`, `guidance_conflict` and the completion path, and `_private_git_repository` (in `task_completion_part3`, re-exported through `task_completion`), which the network leg reuses. `d6_origin_binding`, `origin_url_check` and `project_context` are wrong owners: their docstrings promise that they run no Git or start no process. Today the lifecycle (`_refuse_project_git_programs`) and `task_end_worktrees.project_git_reads_safe` hold two different deny lists (§1.2); once both call the one settings check in `task_completion`, the lifecycle's read path and this path cannot drift. If `task_completion.py` must not grow, the code goes into a part file re-exported through `task_completion`, as the existing parts are.

Pieces, in order, each one pull request:

1. **Settings rule and local runner.** `task_completion.py` (or a part file): the accepted list, the per-command settings read, the environment and switches of §4, root and common-directory re-check. Tests T1, T4, T5.
2. **Network leg.** Same owner: private-repository `ls-remote`, exact-sha fetch and push to the explicit HTTPS address with `GIT_ALLOW_PROTOCOL=https`. Tests T2, T3.
3. **One check for all readers.** `scripts/d6_worktree_lifecycle.py` (`_refuse_project_git_programs` calls the shared check) and `task_end_worktrees.py` (`project_git_reads_safe` calls it). Subject to §11 Q9.
4. **Publish Git in project mode.** `task_advance.py` (`_publish_task`, `_adopt_remote_main_merge`, `_publish_base_commits`, `_publish_task_scope_bases`, `_require_published_head`, `_record_d6_result` with `project`, the `_d6_snapshot` reads), `task_completion_part3.py` (`read_authenticated_main_sha` with slug and branch, `ensure_main_commit` using the runner's fetch in project mode). Tests T7, T8.
5. **gh in project mode.** `task_advance.py` (`_publish_run_gh` project variant, `_read_open_prs`, `_publish_created_pr`, `_recheck_created_pr`, `_find_published_pr`, `_pr_snapshot` slug). Test T6.
6. **Guidance refusal in project mode.** `task_advance.py` (`_publish_task` skips the block, `_guidance_candidate` returns no candidate, `_resolve_guidance` refuses). One test that the refresh is not entered and nothing is written to the project tree.

Until pieces 1 to 5 are merged, no `--project` publish runs outside tests, as the lifecycle reference already says for project worktrees.

## 10. Boundaries this note keeps

- No setting, file or name in the project can widen the runner: the accepted list, the address and the switches come only from llmtool code and the registered trust.
- Nothing falls back: a refusal in project mode never retries in own mode or with fewer switches.
- This note grants no external write. Publishing to a project repository still needs its own authorization (see Status at the top).

## 11. Open questions for the Advisor

1. **Commit identity.** The runner reads no global setting, so `commit` (rows 26 and the guidance block) has no author unless the runner supplies one. Which identity a project commit carries is not settled by the code read.
2. **Accepted list.** Real projects may carry more settings (line endings, pull behaviour, Git LFS filters and hooks). Which, if any, to add, each with its value check, is the Advisor's call; a Git LFS project is refused as drafted.
3. **SSH-only registration.** If a project registered only `git@github.com:<slug>.git`, is reaching `https://github.com/<slug>.git` acceptable? Main already does this through the `insteadOf` rewrite in `ai_github_env`.
4. **How advance knows project mode.** `read_d6_registration` and the D6 fields it returns were not read; whether `project_id` is available to `_d6_snapshot` is **UNKNOWN**.
5. **Recorded main pin.** How `task_submission_cli._validate_trusted_main_pin` binds the pin for a project Task is **UNKNOWN**.
6. **gh without a repository.** Whether `gh pr create --repo` works from a directory outside any repository is **UNKNOWN**; the fallback is `gh api` on explicit paths.
7. **Project guidance digests.** Whether a project should ever get its own guidance digest refresh.
8. **Own mode.** Whether llmtool's own repository should later move to the same runner.
9. **Lifecycle script.** The ROADMAP says new A13 work "adds nothing to the old lifecycle script except the change-over's own steps". Does piece 3 count as allowed, or does the lifecycle keep its list until the TreeGuard change-over?
10. **Remote-tracking refs.** A push and fetch from the private repository do not update the worktree's `refs/remotes/origin/*`. `task_end_worktrees._unique_commits` reads refs to decide whether commits exist elsewhere; whether it then keeps worktrees it would otherwise remove is **UNKNOWN**.
11. **Concurrent writers.** The settings are read before every command, but a writer acting between the read and the command is not excluded by any code read here; D6 promises one writer per tree.
