# Design note: place, command ability and test place for every role (#4139)

Status: design note only. It changes no code, no rule file and no dispatch authority. `tools/llmtool/worker-dispatch.json` stays the only source of dispatch authority. Nothing in this note lets a role run where, or do what, it cannot do on main today until the Owner decision named for that step is recorded (§5).

Source commit: `7ce9004f56b06b0630968d06e8b2a02f50d3acf1` (main at the time of writing).

Work items #4195 to #4203 are cut from §6 of this note. If an Issue body says something different from §6, that Issue needs updating. Whether the Issue bodies match §6 is UNKNOWN to this note, because Issues were not read.

How the note was read. The Task's read paths were read first. The writer had a command tool on a remote host, so it also read the files below, and the note names each one where it is used. These files are outside the Task's read paths:

- `tools/llmtool/llmtool/task_submission_cli.py`: only `_opencode_run_settings`, `run_task_claude_delegate` (the setting and command-tool lines), `run_task_agy_delegate` (the test-policy lines), `run_task_codex_delegate`, `_codex_direct_prompt` and `_remote_receipt_test_policy`.
- `tools/llmtool/llmtool/review_dispatch.py`: `_dispatch`, `_codex_argv`, `_agy_review_argv`, `_claude_security_argv` and `dispatch_review`'s runner arguments.
- `tools/llmtool/llmtool/high_debug.py`: `_run_codex` and `_run_claude`.
- `tools/llmtool/llmtool/pm_runtime.py`: the session argv.
- `tools/llmtool/llmtool/task_store.py`: `read_remote_test_hosts` and the constants around it.
- `tools/llmtool/llmtool/task_advance.py`: only the lines that call `selfdev_test_backend.read_setting`.
- `tools/llmtool/llmtool/developer_routes/__init__.py`: `load_route_config`, the Claude `remote_commands` check.
- `tools/llmtool/worker-dispatch.json`: the worker keys only.
- `AGENTS.md`: the home-LLM line only.

Anything else the note mentions without reading it is marked UNKNOWN. In particular: `scripts/claude_bg_dispatch.py`, the session helper for Claude formal review; the AGY CLI's own `--sandbox`; and the Codex CLI's own `--sandbox` limits.

## 1. Words

- **Place**: one machine or service where a run or a test can execute, together with how llmtool reaches it.
- **Role**: one key of `worker-dispatch.json`, for example `claude-developer` or `codex-reviewer`, or the PM.
- **Route**: the CLI or gateway that a role's run uses, for example `claude`, `opencode`, `agy`, `codex` or `gw-agent`.
- **Command ability**: whether the run's agent may start shell commands, which is more than reading and editing files.
- **Test place**: where the exact-head tests of a result run before review.

## 2. Main as it is

### 2.1 Table

"Mac" means the machine where llmtool runs. "Host" means a remote SSH machine named in a user setting.

| Role / route | Where its run can be placed | What gives or withholds command execution | Where its tests run, who starts them | Deciding file · function |
|---|---|---|---|---|
| **Claude Developer** (`claude-developer`, route `claude`) | Either the Mac (the D6 itself, under the macOS `sandbox-exec` write boundary), or one or more named hosts in order. A host run goes into a fresh run directory that holds no Git metadata. A run moves to the Mac only with `"full_to_mac": "on"`, and only when every host proved it had no free place and nothing started there. No setting file means the Mac. A bad setting refuses and never falls back. | The command tool (`Bash`) is added only to a request that the remote run marks, and only from inside its own run step. Two conditions must both hold. (1) The route goes to a host. (2) `remote_commands` is on, taken from the user setting when it states the value, otherwise from `developer-routes.json` `routes.claude.remote_commands`. On main that key is absent, so the answer is off. A Mac run always has `Read,Edit,Write,Glob,Grep` only. | **In-run:** only with the command tool on, inside the host run directory, started by the agent itself. The started commands are recorded in `developer.commands`. **Exact-head:** before review, started by the PM through `llmtool task advance`, at the test backend of §2.2. | `~/.config/llmtool/claude-route.json` · `developer_routes/claude.py` `select_claude_hosts_and_commands`, `run_remote_claude`, `ClaudeRoute.build_argv`. `claude_run_commands.py` `command_tool_wanted`, `remote_commands_on`. `remote_route_setting.py` `read_route_setting`. `task_submission_cli.py` `run_task_claude_delegate`. `developer_routes/write_boundary.py` (Mac boundary). |
| **OpenCode Developer** (`opencode-developer`, route `opencode`) | The same shapes as Claude: the Mac, named hosts in order, or `full_to_mac`. OpenCode adds one case. A host that is proven unreachable with nothing started lets the run be remade on the Mac in the same call. | `bash` is allowed in the OpenCode permission set only when all of these hold: the run goes to a named host; `remote_commands` is on in the user's OpenCode setting (the value means off when not stated, and there is no repo default); and `_command_sources_ok` screens the whole tree of `head_sha`. A Mac run, including a fallback run, is always given a fresh file-only configuration. | Same as Claude. **In-run:** only on a host with commands on. **Exact-head:** started by the PM through `task advance`. | `~/.config/llmtool/opencode-route.json` · `task_submission_cli.py` `_opencode_run_settings`, `run_task_opencode_delegate`. `opencode_direct_developer.py` `run`, `_run_remote` (adds the `bash` rule), `configuration`, `_command_sources_ok`. |
| **AGY Developer** (`agy`, route `agy`) | The Mac only, in the D6. The remote run already accepts `cli='agy'` with a host `agy_data_dir` (`remote_developer_run.py` `run_remote_developer`, `_validate_host_entry`). No caller passes it, so no AGY run reaches a host. | llmtool gives no command switch. The argv passes `--sandbox`. What the AGY sandbox allows is UNKNOWN. The role card says AGY has no command tool. | **In-run:** none is asked for. The prompt carries the Task's `test_policy` (`REMOTE_RECEIPT` or `LOCAL`). **Exact-head:** started by the PM through `task advance`. | `developer-routes.json` `routes.agy` · `developer_routes/agy.py` `AgyRoute.build_argv`. `task_submission_cli.py` `run_task_agy_delegate`. |
| **Codex Developer** (`codex-developer`) | The Mac only, in the D6 (`--cd <root>`). There is no host path. | Codex's own sandbox in `--sandbox workspace-write` mode, with `shell_environment_policy.inherit="none"` and a fixed `PATH` that puts the D6 venv first. Commands are therefore **always available** to this route, and no setting turns them off. The prompt limits them. Under `LOCAL` policy it says "run only listed test_commands". Under `REMOTE_RECEIPT` it says "do not run unittest in the sandbox", and only `py_compile` is allowed locally. | **In-run:** on the Mac, in the D6, for a `LOCAL`-policy Task (listed `test_commands`). **Exact-head:** started by the PM through `task advance`. | `codex_direct_developer.py` `_argv`, `_environment`, `_command_path`, `run`. `task_submission_cli.py` `_codex_direct_prompt`, `_remote_receipt_test_policy`, `run_task_codex_delegate`. |
| **Home LLM** (`gw-agent`) | The Mac only. The API Agent Gateway package runs at `package_path` (`~/.local/lib/api-agent-gateway`). | There is no shell. The gateway tools are `list_dir`, `read_file`, `grep`, `apply_edit` and `finish` (`_AUDIT_TOOLS`), and the gateway enforces them. No setting adds a command. | **In-run:** none. **Exact-head:** started by the PM through `task advance`. | `developer-routes.json` `routes.gw-agent` · `developer_routes/gw_agent.py` `GwAgentRoute`. `task_submission_cli.py` `run_task_gw_agent_delegate`. `AGENTS.md` (home-LLM line). |
| **Reviewer** (`codex-reviewer`, `claude-reviewer`, `agy-reviewer`) | The Mac only, in a Reviewer D6 at the PR head. Moving Codex review to a host is designed in `remote-reviewer-4028.md`, which is not built. | Read-only by argv. Codex: `-s read-only`. AGY: `--sandbox --mode plan`. Claude security review: `--tools Read,Glob,Grep`. Claude formal review goes through the session helper `claude_bg_dispatch.py`, and its tool set is UNKNOWN. There is no setting. | **In-run:** none. The Codex prompt says to run no tests. **Exact-head:** the Reviewer reads the receipt of §2.2 and does not start it. | `review_dispatch.py` `_codex_argv`, `_agy_review_argv`, `_claude_security_argv`, `_dispatch`, `dispatch_review`. Models: `developer-routes.json` `roles`. |
| **Debug** (`codex-debug`, `claude-debug`) | The Mac only, in a Debug D6 at the head. | Read-only by argv. Codex: `-s read-only`. Claude: `--tools Read,Glob,Grep`. The prompt says "diagnose only". `HIGH_DEBUG_WROTE_FILES` refuses a run that changed the D6. | None. | `high_debug.py` `_run_codex`, `_run_claude`, `run_high_debug`. |
| **PM** (no `worker-dispatch.json` key) | The Mac, as one long-lived Claude Code session (or Codex through `pm_runtime_codex.py`, not read). | The session runs with `--permission-mode auto`. Only `Skill` is disallowed (`--disallowedTools Skill`), so the session can run commands. There is no place setting. | The PM starts the exact-head tests with `llmtool task advance` / `task remote-test`. It does not run them itself. | `pm_runtime.py` (session argv, `PM_PERMISSION_MODE`). |

`company-gw` is a `worker-dispatch.json` key that the Task does not list. This note does not describe it (UNKNOWN).

### 2.2 Exact-head tests on main

- **Backend.** `~/.config/llmtool/selfdev-test-backend.json` sets `backend` to `ec2` (also when there is no file), `github-hosted`, or `local`. `local` is accepted only together with `"local_risk_acknowledged": true`. The setting is read in `selfdev_test_backend.py` `read_setting` and called from `task_advance.py` `_pre_review_action` and `_advance_step`.
- **SSH test hosts.** `~/.config/llmtool/remote-test.json` holds either one host or a `hosts` list named `ec2-<n>` with a `default`. The file must be mode 0600 and owned by the user. Names are bound to endpoints for good by the history file `remote-test-host-names.json`. This is read in `task_store.py` `read_remote_test_hosts` and `bind_remote_test_host_names`. The run itself is `remote_test_part2.py` `run_remote_test`, which uses its own SSH script in `remote_test_part1.py`, separate from the Developer remote run. The time bound is `developer-routes.json` `remote_test_timeout` (`developer_routes.remote_test_timeout`).
- **Hosted service.** The workflow is `.github/workflows/llmtool-remote-test.yml` (`remote_test_part1.py` constants).
- **Owner rule (#4139 decision 2).** Tests never run on the Owner's Mac. The `local` backend, and a Codex `LOCAL`-policy run, are the two places in code where they still can.

### 2.3 Where places are described on main

The same machine can be described up to four times, in four shapes:

1. As a Developer host entry in `claude-route.json`: `host`, `user`, `repo_path`, `executable`, `config_dirs`, and optionally `opencode_data_dir`, `agy_data_dir`, `places`, `ssh_config`, `base`. The check is `remote_developer_run._validate_host_entry`.
2. As the same kind of entry again in `opencode-route.json`.
3. As a test host in `remote-test.json`: `host`, `user`, `repo_path`, `python`, and optionally `connect_timeout` and `keepalive_interval`.
4. As an informational entry in `execution-resources.json` (`local-mac`, `aws-ec2`, `aws-ec2-2`). That file says it grants nothing.

Nothing checks that these four agree. `load_hold.py` holds new `task delegate` calls on the load of the machine llmtool runs on (hold at ≥ 50, release below 20). It knows nothing of a host's load. A host's load is bounded only by `places` and by host holds (`remote_developer_run._admit_host_place`).

### 2.4 Mismatches found while reading

- The developer role card says that only a Claude Developer run on a named host with `remote_commands` on gets a command tool, and lists OpenCode among the routes with "no command tool". In code, OpenCode on a host gets `bash` when its user setting says on (`opencode_direct_developer.run`, `_run_remote`). The rule file and the code disagree. This note does not settle which one is right (§5, O-8).
- Codex Developer commands are not controlled by any setting and run on the Mac (§2.1).

## 3. Design

The five answers below are written in terms of places, roles and routes only. No answer names a cloud, a vendor or a machine. Concrete names appear only in §4, where today's files are mapped onto the design.

### 3.1 A place is described once

**Options considered**

- (a) Keep a host entry inside each role's setting, as today. A machine is then repeated, and the copies can drift apart.
- (b) Add one place catalogue, a user-level file, where each place has an id and every other setting names places only by id.
- (c) Add a place catalogue kept in the repository.

**Chosen:** (b). The file is `~/.config/llmtool/places.json`, mode 0600, owned by the user, and read with the same checks as `remote_route_setting._read_bytes`.

A place entry has these parts:

- `id`: a name the user chooses, matching `[a-z][a-z0-9-]{0,31}`.
- `kind`: `local` (the machine llmtool runs on), `ssh` (reached by SSH), or `ci` (a hosted test service reached through its API).
- For `ssh`, connection values: `host`, `user`, `ssh_config`, `connect_timeout`, `keepalive_interval`. The checks are today's: `remote_run_process._validate_host` / `_validate_user`, and root is refused.
- For `ssh`: `repo_path` and `python`.
- `capacity`: today's `places`, the number of runs at once.
- `routes`: one entry for each route the place can run. Each entry gives the route's `executable` and its sign-in reference: an account → directory map for a route with accounts, or one directory otherwise. llmtool never opens a sign-in directory. It only binds it into the sandbox, as `_sandbox_plan` does today.
- For `ci`: the workflow reference only.

An id, once bound to an endpoint, stays bound to it. This generalises `bind_remote_test_host_names`, so a receipt that names an id never comes to mean another machine.

**Reason.** One description removes drift between the four shapes of §2.3. A user file keeps addresses and sign-in paths out of the repository. Option (c) would publish them, and they belong to the deployment, not the project. Naming places by id lets a role move without its connection values being copied. `execution-resources.json` stays informational and is not read for decisions.

### 3.2 A role is assigned to a place by a setting

**Options considered**

- (a) One user file per role, as today (§2.3).
- (b) Put the assignment inside each place entry.
- (c) Use one deployment file with a `roles` section that maps each role to places by id.

**Chosen:** (c). The file is `~/.config/llmtool/deployment.json`, and its `roles` maps a `worker-dispatch.json` key, or `pm`, to these values:

- `places`: an ordered list of place ids. The next place is tried only when the one before it proved it had no free place and started nothing. This is today's `remote_no_free_place` rule.
- `overflow`: a place id, or absent. This generalises today's overflow-to-local value: it is used only when every listed place was full with nothing started.
- `commands` (§3.3).

A role that is not listed is assigned to the `local` place, which keeps today's default. A malformed file, or an id that the catalogue does not know, refuses with a fixed code and never falls back.

**Reason.** Moving a role then changes one line, not a host entry. (b) would make a machine decide which roles it takes, which mixes up the two kinds of facts. The assignment chooses **where** only. Whether a role may be dispatched at all is still `worker-dispatch.json`, and the assignment never widens it.

### 3.3 Command ability is a value per route that no place implies

**Options considered**

- (a) Commands follow from the place, as in effect today: on a remote place, a switch turns them on.
- (b) A value in the repository route configuration, as today's `remote_commands` key (§2.1).
- (c) A value per role in the deployment file. A place only has to be **able to confine** the run, and never turns commands on.

**Chosen:** (c). `roles.<key>.commands` is `"on"` or `"off"`, and an absent value means `"off"`. The run gets commands only when `commands` is `"on"` **and** the chosen place reports that it can confine a run with commands for that route. If it cannot, the run is refused before launch (proposed code `PLACE_CANNOT_CONFINE_COMMANDS`) and is never sent to another place.

A place can confine a run in one of two ways:

- It has a sandbox of its own kind, checked by a readiness probe, as `remote_run_process._sandbox_probe` does today.
- The route has a sandbox that the route configuration declares, so the place itself adds nothing.

For read-only roles (Reviewer, Debug) the reader refuses `"on"`, because they have no command use today and turning one on is an Owner widening (§5).

One function decides: `command_ability(role, route, place)`. It returns on, off, or a refusal code. Its answer is recorded with the run.

**Reason.** Today a run on a remote host is the only thing that can turn commands on (§2.1). Ability and place are tied together, and a second remote place for another route would carry the same implicit grant. With (c), an ability is a written value, and a place only gives the confinement that ability needs. The repository default (b) is dropped because the ability belongs to a deployment, not to the project. The existing repository value stays readable during migration (§4, step 4).

### 3.4 The place where tests may run is a deployment setting

**Options considered**

- (a) Keep today's two user files: one for the backend kind, one for the SSH test hosts.
- (b) Use one `tests` section in the deployment file that lists test places by id.
- (c) Decide per repository in tracked configuration.

**Chosen:** (b). `deployment.json` gets a `tests` section with these values:

- `exact_head`: an ordered list of place ids, each of kind `ssh` or `ci`, with the first as the default. A place of kind `local` may be listed only together with `"local_risk_acknowledged": true` in the same section. This is today's rule.
- `in_run`: a list of place ids where a run whose `commands` is on may also run the project's tests inside its run directory. A place not listed here refuses in-run tests: the prompt says "do not run tests" and the run's recorded commands are reported. The default is the empty list.

A receipt names the test place by its id.

**Reason.** One section answers both test questions — where tests run before review, and where a run may test itself — so the two cannot disagree. Tests stay deployment facts, because the same project can run in a deployment with different test places. (c) would put a deployment fact in the repository and tie every clone to one set of machines.

### 3.5 One mechanism to start, bound, collect and clean a run for every role

**Options considered**

- (a) Keep one code path per route and role, as today. There are four local paths and one remote path used by two routes (§2.1).
- (b) Build one interface with two executors. A **local** executor runs in the D6 under the existing write boundary. A **prepared** executor runs in a fresh run directory on an `ssh` place.
- (c) Always use a prepared run directory, also on the local place.

**Chosen:** (b). A new module `place_run.py` has four steps that every role calls.

1. **start(place, role, route, spec).**
   - Admits the place. This covers capacity, holds, and the readiness of the route on that place.
   - Prepares the exact commit. A prepared executor uses today's `remote_run_dir.prepare`. A local executor checks the D6 head.
   - Launches the route's CLI with the argv the route builds and with the command ability of §3.3.
   - Records `launch_state` as `LAUNCHED`, `NOT_LAUNCHED` or `UNCERTAIN`. A prepared executor uses today's host frames and exclusive launch record. A local executor uses the process start.
2. **bound.**
   - One set of limits for every role: wall time (`resolve_route_timeout`, `role_timeout`), prompt bytes, stdout and stderr bytes, changed entries and bytes.
   - The values come from the route or role configuration and are passed explicitly. No executor keeps hidden defaults; this answers the `max_stdout_bytes` gap of `remote-reviewer-4028.md` §3.
3. **collect.**
   - Returns the output stream and the changed set.
   - The changed set is screened against `write_paths` (`remote_run_result.check_returned_set` / `remote_run_dir.collect` for a prepared executor, and the snapshot and write-scope checks of `run_route` for a local one).
   - A read-only role passes `write_paths=()`, so any change refuses.
   - The PM's `collect` is its session stream, and the PM has no changed set.
4. **clean.**
   - Removes the run directory, confirms that the process tree has ended, and releases the place.
   - Cleanup that is not confirmed keeps a hold on the place, as `_persist_host_hold` does today.

Retries stay outside the mechanism. A run that is `UNCERTAIN` is never repeated.

**Reason.** Option (a) repeats launch-state, hold and cleanup logic, which is where the remote run's safety work lives. (c) is not possible on every local platform, because the prepared executor needs a user-namespace sandbox (`remote_run_process.SANDBOX_FLAGS`) that not every local operating system provides. It would also change every route's local behaviour at once. With (b), each route keeps its own argv and parser, and only the parts around them become shared.

## 4. Moving from main to the design

Every step leaves a working system. Each step names its way back. The old files are read until step 8, and a step never deletes them.

| Step | What changes | Why the system still works | Way back |
|---|---|---|---|
| 1 | Readers for `places.json` and `deployment.json` are added. Nothing calls them yet. | No caller has changed. | Remove the two modules. |
| 2 | **Legacy view.** When `places.json` / `deployment.json` are absent, the readers build the same answer from `claude-route.json`, `opencode-route.json`, `remote-test.json` and `selfdev-test-backend.json`. A host entry becomes a place with id `<user>-<host>`. A test host keeps its `ec2-<n>` name as its id, so old receipts still resolve. `route: mac` becomes the `local` place. | Behaviour equals main, because the answers come from the same files. | Remove the view. Nothing has been written. |
| 3 | **Converter.** `python -m llmtool.settings_migration --dry-run` prints the new files, and `--write` creates them. The old files stay. When both exist, the new files decide and the reader refuses if the old and new answers differ (proposed code `SETTINGS_LEGACY_CONFLICT`). | The new files say exactly what the old ones said. | Delete `places.json` / `deployment.json`, and the old files decide again. |
| 4 | **Command ability.** Claude and OpenCode Developer selection read `roles.<key>.commands` through `command_ability`. The old values are read when the new ones are absent, with today's precedence: Claude takes the user setting, then `developer-routes.json` `remote_commands`; OpenCode takes the user setting only. A `local` place cannot confine, so a run sent there with commands on is refused. Today that run silently gets file tools only. With an `overflow` to `local`, the overflow run gets file tools only and is told so, as `_attach_claude_run_place` does today. | Every run that is valid on main gets the same tools. | Remove `commands` from `deployment.json`, or revert the step. The old values still decide. |
| 5 | **Test places.** `task advance` reads `tests.exact_head`. Absent, it uses `selfdev-test-backend.json` + `remote-test.json`. `tests.in_run` starts empty. Without the new file, a host with commands on keeps today's behaviour, and the legacy view lists every Developer host in `in_run`. | Same backends and same hosts. Receipts keep the `ec2-<n>` ids. | Remove the `tests` section. |
| 6 | **`place_run`.** The module wraps `remote_developer_run.run_remote_developer` and the local `run_route`. Explicit bounds are added. A read-only mode is added (`write_paths=()`). A Codex sandbox kind is added (#4028 P1). No caller uses it yet. | No caller has changed. | Revert the step. |
| 7 | **Claude and OpenCode Developer** run through `place_run`. | The existing tests for the remote run, the route setting and the delegate pin the behaviour. `launch_state`, holds and fallback are unchanged. | Revert the step. Settings are unchanged. |
| 8 | **Other roles.** Codex Developer, AGY, `gw-agent`, Reviewer and Debug run through `place_run` on the `local` place first. A role may name a non-`local` place only after the Owner decisions of §5. Codex Developer keeps today's commands only under O-6. When the Owner says so, the old files are retired: the readers refuse a legacy file next to the new ones. | On `local`, each role runs as on main. | Revert the role's step. Retiring is undone with `settings_migration --to-legacy`, which writes the old files back from the new ones. |

## 5. What is asked of the Owner, and when

Owner decisions come in PM chat, and the PM records them (`actor=PM`). llmtool never reads, copies or logs a sign-in.

| # | Asked | When (before which step or item) |
|---|---|---|
| O-1 | An SSH account (non-root) and key on each `ssh` place in the catalogue. This exists today for the places already named. | Before a new `ssh` place is added to `places.json`: any time after step 3. |
| O-2 | A sign-in for each route on each place where that route will run: a Claude account directory, an OpenCode sign-in directory, an AGY data directory, or a Codex home. The Owner places it on the place outside llmtool. | Before a role is assigned to that place (step 8, #4202 and #4203). Today's Claude and OpenCode sign-ins on today's hosts carry over. |
| O-3 | Whether a gateway credential for `gw-agent` may exist on any place other than `local`. | Before `gw-agent` names a non-`local` place (#4202). Until then, `local` only. |
| O-4 | Any change to the hosted test service's credentials or app identity. Using it as a test place is unchanged. | Only if a `ci` place other than today's workflow is added (#4199). |
| O-5 | **Widening:** turning `commands` on for any role beyond Claude and OpenCode Developer. | Before such a value is accepted (#4198 keeps the reader refusing it until then). |
| O-6 | **Widening, or keeping it:** whether Codex Developer keeps its route-owned command sandbox on `local`, which on main also lets it run listed tests on the Mac. The alternatives are moving it to an `ssh` place or turning its commands off. | Before #4202. Until decided, it keeps main's behaviour. |
| O-7 | **Widening:** a Reviewer, Debug or PM run on a place other than `local`. This includes `remote-reviewer-4028.md` Q1, Q2, Q6 and Q8: shared places between Developer and Reviewer sign-ins, and whether a proven `NOT_LAUNCHED` run uses up a review version. | Before #4203 allows a non-`local` place for these roles. |
| O-8 | The rule-file text. The developer role card and `AGENTS.md` / `CLAUDE.md` say only Claude has a command tool and that tests run only on named machine kinds, while the code also gives OpenCode commands (§2.4). These need a rule-file change by the Integrator, under the rule-file process. No item in §6 writes a rule file. | Before #4198 merges, so that the card matches what `command_ability` allows. |
| O-9 | **Widening:** adding a place to `tests.in_run`, or a `local` place to `tests.exact_head`. The local-risk acknowledgement stays an Owner act. | Each time such a place is added (#4199 and later). |
| O-10 | Retiring the old setting files. | Step 8, after #4201 to #4203. |

## 6. Work items

"Central" marks a file that more than one item writes. Items that share a central file must merge one after the other, in the order given. Test files follow the existing pattern `tools/llmtool/tests/test_<name>.py`. New names are proposed.

| Item | What it does | Files it writes | Must merge before it |
|---|---|---|---|
| **#4195** Place catalogue reader | §3.1 and step 1. `place_catalogue.py`: reads and checks `places.json`, and binds ids to endpoints. It reuses `remote_run_process._validate_host` / `_validate_user` without changing them. | `tools/llmtool/llmtool/place_catalogue.py` (new), `tools/llmtool/tests/test_place_catalogue.py` (new) | This note |
| **#4196** Deployment setting reader | §3.2 to §3.4 and step 1. `deployment_setting.py`: `roles` (`places`, `overflow`, `commands`), `tests` (`exact_head`, `in_run`, local acknowledgement), and `command_ability`. | `tools/llmtool/llmtool/deployment_setting.py` (new), `tools/llmtool/tests/test_deployment_setting.py` (new) | #4195 |
| **#4197** Legacy view and converter | Steps 2 and 3. Builds the answers from the old files, and provides `--dry-run`, `--write` and `--to-legacy`. It reads `remote_route_setting.read_route_setting`, `task_store.read_remote_test_hosts` and `selfdev_test_backend.read_setting` without changing them. | `tools/llmtool/llmtool/settings_migration.py` (new), `tools/llmtool/tests/test_settings_migration.py` (new) | #4195, #4196 |
| **#4198** Developer selection and command ability | Step 4. Claude and OpenCode selection through `deployment_setting`. `command_tool_wanted` → `command_ability`. A `local` place with commands on is refused. | `tools/llmtool/llmtool/developer_routes/claude.py` **(central)**, `tools/llmtool/llmtool/claude_run_commands.py`, `tools/llmtool/llmtool/task_submission_cli.py` **(central)**, `tools/llmtool/llmtool/remote_route_setting.py`, tests: `test_remote_route_setting_3718.py` and the delegate tests that pin selection | #4196, #4197; O-8 |
| **#4199** Test places | Step 5. `task advance` reads `tests.exact_head`, and receipts name place ids. `in_run` is added to the Developer prompt line (`_CLAUDE_COMMAND_TOOL_LIMITS` and the OpenCode prompt). | `tools/llmtool/llmtool/selfdev_test_backend.py`, `tools/llmtool/llmtool/task_store.py`, `tools/llmtool/llmtool/remote_test_part1.py`, `tools/llmtool/llmtool/task_advance.py`, `tools/llmtool/llmtool/task_submission_cli.py` **(central)**, tests: `test_remote_test.py` and the backend test (proposed `test_selfdev_test_backend_places.py`) | #4196, #4197; after #4198 because of `task_submission_cli.py` |
| **#4200** One run mechanism | Step 6. `place_run.py` with start, bound, collect and clean. Explicit bounds. Read-only mode. A Codex sandbox kind (absorbs #4028 P1 and P2). | `tools/llmtool/llmtool/place_run.py` (new), `tools/llmtool/llmtool/remote_developer_run.py` **(central)**, `tools/llmtool/llmtool/remote_run_process.py` **(central)**, `tools/llmtool/llmtool/remote_run_dir.py`, tests: `test_place_run.py` (new), `test_remote_developer_run_3718.py` | #4195 |
| **#4201** Claude and OpenCode through `place_run` | Step 7. | `tools/llmtool/llmtool/developer_routes/claude.py` **(central)**, `tools/llmtool/llmtool/opencode_direct_developer.py`, `tools/llmtool/llmtool/task_submission_cli.py` **(central)**, `tools/llmtool/llmtool/remote_developer_run.py` **(central)**, delegate tests | #4198, #4200; after #4199 because of `task_submission_cli.py` |
| **#4202** Codex, AGY and home LLM through `place_run` | Step 8 for Developers, on `local` first. Codex commands follow O-6. `gw-agent` stays `local` until O-3. | `tools/llmtool/llmtool/codex_direct_developer.py`, `tools/llmtool/llmtool/developer_routes/agy.py`, `tools/llmtool/llmtool/developer_routes/gw_agent.py`, `tools/llmtool/llmtool/developer_routes/base.py`, `tools/llmtool/llmtool/task_submission_cli.py` **(central)**, route tests | #4201; O-6 |
| **#4203** Reviewer, Debug and PM through `place_run` | Step 8 for read-only roles and the PM. A Reviewer or Debug run goes through `place_run` read-only (absorbs #4028 P3 to P5). The PM is admitted to `local` only. A non-`local` place stays refused until O-7. | `tools/llmtool/llmtool/review_dispatch.py`, `tools/llmtool/llmtool/high_debug.py`, `tools/llmtool/llmtool/pm_runtime.py`, `tools/llmtool/llmtool/remote_run_process.py` **(central)**, review and Debug tests | #4200, #4196; after #4202 so that the old files are retired once; O-7 |

Central files, and the items that write each one:

- `task_submission_cli.py`: #4198, #4199, #4201, #4202, in that order.
- `developer_routes/claude.py`: #4198, then #4201.
- `remote_developer_run.py`: #4200, then #4201.
- `remote_run_process.py`: #4200, then #4203.

No item writes `worker-dispatch.json`, `AGENTS.md`, `CLAUDE.md` or `.claude/skills/` (see O-8).
