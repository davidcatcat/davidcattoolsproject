# Design note: place, command ability and test place for every role (#4139)

Status: design note only. It changes no code, no rule file and no dispatch authority. `tools/llmtool/worker-dispatch.json` stays the only source of dispatch authority. Nothing in this note lets a role run where, or do what, it cannot do on main today until the Owner decision named for that step is recorded (§5).

Source commit: `7ce9004f56b06b0630968d06e8b2a02f50d3acf1` (main at the first writing). The revision below was checked against `436d4618a1b64fddf4193d9ddd2ea4f5abc2158e`.

Work items #4195 to #4203 are cut from §6 of this note. If an Issue body says something different from §6, that Issue needs updating. Whether the Issue bodies match §6 is UNKNOWN to this note, because Issues were not read.

How the note was read. The Task's read paths were read first. The writer had a command tool on a remote host, so it also read the files below, and the note names each one where it is used. These files are outside the Task's read paths:

- `tools/llmtool/llmtool/task_submission_cli.py`: only `_opencode_run_settings`, `run_task_claude_delegate` (the setting and command-tool lines), `run_task_agy_delegate` (the test-policy lines), `run_task_codex_delegate`, `_codex_direct_prompt` and `_remote_receipt_test_policy`.
- `tools/llmtool/llmtool/review_dispatch.py`: `_dispatch`, `_codex_argv`, `_agy_review_argv`, `_claude_security_argv` and `dispatch_review`'s runner arguments.
- `tools/llmtool/llmtool/high_debug.py`: `_run_codex` and `_run_claude`.
- `tools/llmtool/llmtool/pm_runtime.py`: the session argv.
- `tools/llmtool/llmtool/task_store.py`: `read_remote_test_hosts` and the constants around it.
- `tools/llmtool/llmtool/task_advance.py`: only the lines that call `selfdev_test_backend.read_setting`.
- `tools/llmtool/llmtool/developer_routes/__init__.py`: `load_route_config`, the Claude `remote_commands` check, and the names `role_timeout` and `remote_test_timeout` (for §6, #4190).
- `tools/llmtool/worker-dispatch.json`: the worker keys only.
- `AGENTS.md`: the home-LLM line only.
- `tools/api-agent-gateway/api_agent_gateway/`: the file names only (for §6, #4196). No file content was read.

Revision. This revision corrects the first delivery on seven points: (1) a place of the local kind is judged by the same confinement rule as every other place (§3.3); (2) every Developer route is in scope of the ability value (§3.3, §5); (3) home LLM gets a command tool through the gateway under the same value (§3.3, §6); (4) home LLM's per-run budgets are listed (§3.6); (5) a Developer without in-run tests can ask for its listed tests at a test place (§3.4); (6) the Git-history difference between places is stated (§3.5); (7) §6 places #4190, retires the old names in the last item, and says which item changes which rule line.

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

- The developer role card says that only a Claude Developer run on a named host with `remote_commands` on gets a command tool, and lists OpenCode among the routes with "no command tool". In code, OpenCode on a host gets `bash` when its user setting says on (`opencode_direct_developer.run`, `_run_remote`). The rule file and the code disagree. #4193 corrects the Developer card (§5, O-8).
- Codex Developer commands are not controlled by any setting and run on the Mac (§2.1).
- A host run directory holds the files of `head_sha` and no Git history. `remote_run_dir.prepare` writes the tree that `ls-tree` lists, with the blobs from `cat-file --batch`, and refuses any `.git` part. A Mac run in the D6 can read the D6's `.git` pointer and the common Git directory: `SandboxExecBoundary` allows `file-read*` everywhere and denies only writes there. A run with commands therefore sees history on the Mac and none on a host. Nothing records this difference (§3.5).

### 2.5 The Mac write boundary, as code proves it

`developer_routes/write_boundary.py` `SandboxExecBoundary` (`for_platform` returns it on macOS only, and returns `UnsupportedBoundary` elsewhere, whose `verify` is never `verified`):

- **Proved, every run.** `prepare` builds a profile with `(deny default)` and `(deny file-write*)`. It then allows writes only to each `write_paths` literal, private temporary state directories, the route's exact temporary names, `/dev/null` and `/dev/tty`. `_policy` refuses write paths that touch `.git`, the Git common directory, a symlink or a configured `denied_dirs` entry. `verify` runs probes through the same profile: a write to an allowed target must succeed, and writes to the D6 root, the Git directory, the task parent and each denied directory must fail. A hard link from outside the boundary must fail. Child processes run under the same profile (`(allow process*)` does not lift it). The boundary therefore confines **writes** of a run and of every command it starts, and llmtool can prove it on the run.
- **Not confined.** `(allow file-read*)` and `(allow network*)`: a command could read any file the user can read, including other routes' sign-ins and llmtool settings, and send it out. By contrast the host sandbox (`remote_run_process._sandbox_plan`, `SANDBOX_FLAGS`) shows the run only the system paths read-only, the CLI, the run directory and the route's sign-in directory.

## 3. Design

§3.1 to §3.5 answer the five settings questions. Each answer is written in terms of places, roles, routes and today's code names only, and none names a cloud, a vendor or a machine as part of the design. §3.6 records home LLM's budgets and is not a settings answer. Today's concrete setting files and values are mapped onto the design in §4.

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
- `routes`: one entry for each route the place can run. Each entry gives the route's `executable` and its sign-in reference: an account → directory map for a route with accounts, or one directory otherwise. llmtool never opens a sign-in directory. It only binds it into the sandbox, as `_sandbox_plan` does today. The gateway (`gw-agent`) is one of these routes like any other: its entry gives the gateway package path and profile name, and its sign-in reference is the name of the environment variable that holds the gateway credential, never the value.
- `confinement`: for each route entry, how the place confines a run with commands (§3.3). The value is either `place` (the place's own boundary, proved by a probe on every run) or `route` (a boundary that the route configuration declares). An entry without it cannot confine a run with commands.
- For `ci`: the workflow reference only.

An id, once bound to an endpoint, stays bound to it. This generalises `bind_remote_test_host_names`, so a receipt that names an id never comes to mean another machine. Ids and every new name in this design (file names, keys, kinds, codes) name no cloud, vendor or machine.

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

**Chosen:** (c). In `deployment.json`, `roles.<key>.commands` maps place ids to `"on"`. A place that is not named, or an absent `commands`, means off. Each Developer role key has exactly one route, so the value is a value per route, written for each place where it holds. The run gets commands only when `commands` names the chosen place **and** that place can confine a run with commands for that route. If it cannot, the run is refused before launch (proposed code `PLACE_CANNOT_CONFINE_COMMANDS`) and is never sent to another place.

**Scope.** The Owner directs that every Developer route is in scope of this value: Claude, OpenCode, Codex Developer, AGY and home LLM (`gw-agent`). No route is excluded by its kind. What the Owner is asked is whether the value is turned on for one role at one place (§5, O-5), not whether a route may ever have it. For the read-only roles (Reviewer, Debug) the reader refuses any `"on"`, because they have no command use today and giving one is a separate Owner widening (§5, O-7).

**One rule for every place.** A place, whatever its kind, can confine a run with commands only by a boundary that it proves or that the route declares:

- **Proved by the place.** The place has a boundary of its own and proves it on every run with a probe before launch. Today's host sandbox does this (`remote_run_process._sandbox_probe`). The local place's write boundary does this for writes (`SandboxExecBoundary.verify`, §2.5).
- **Declared by the route.** The route configuration declares a boundary that the route's own CLI or service enforces, for example Codex's `--sandbox workspace-write`, or the gateway's confinement of its tools to declared paths. llmtool records the declaration with the run, and the declaration states what it confines.

The boundary must cover what a command can reach. It must deny (i) writes outside `write_paths` and the run's private state, including Git metadata; (ii) reads of sign-ins, credentials and settings other than the route's own sign-in; and (iii) any change to Git. Network reach is what the route needs for its model service. Any wider reach is an Owner widening (§5, O-11).

**The local place's existing boundary, examined by this rule.** It is not refused for being local. It is examined like any other:

- (i) is proved on every run (§2.5).
- (iii) is proved for writes into Git metadata. Reads of Git history are allowed, which §3.5 records.
- (ii) is **not** met. `(allow file-read*)` lets a command read every file of the user.

So on main the local place cannot confine a run with commands for `claude` or `opencode`, and `command_ability` refuses `"on"` there. The refusal comes from that fact, not from the place's kind. When the boundary is extended to deny reads of the user's credential and setting directories, and the probe proves that denial, the same rule accepts the local place with no other change. This design does not decide that extension. It is a change to `write_boundary.py` under its own item, and turning the value on there is still O-5. On a platform where `for_platform` gives `UnsupportedBoundary`, nothing is proved and the answer is refuse. For Codex Developer, whose commands on the local place come from a route-declared boundary today, the declaration must state (i)–(iii). What Codex's sandbox confines for reads is UNKNOWN to this note (see the head of the note), so #4202 records it and O-6 decides.

**Home LLM.** The gateway offers a command tool when the task asks for it. This is gateway work under #4196 (§6). llmtool asks for it with the same `commands` value as every other route, and the gateway route is listed in a place entry like any other route (§3.1). The tool runs inside the place's or the route's boundary as above, and its output counts against `max_tool_result_bytes` and `max_wall_seconds` (§3.6). The rule text saying home LLM "has no shell" (`AGENTS.md` home-LLM line, and the Developer card's route appendix) changes in the same pull request that turns this on in llmtool (#4202).

One function decides: `command_ability(role, route, place)`. It returns on, off, or a refusal code, together with which boundary was used (`place` or `route`) and its probe or declaration digest. Its answer is recorded with the run.

**Reason.** Today a run on a remote host is the only thing that can turn commands on (§2.1). Ability and place are tied together, and a second remote place for another route would carry the same implicit grant. With (c), an ability is a written value, and a place only gives the confinement that ability needs. The repository default (b) is dropped because the ability belongs to a deployment, not to the project. The existing repository value stays readable during migration (§4, step 4). One confinement rule, rather than a rule per kind of place, means a place qualifies by what it proves, so moving a role never changes what its commands can reach.

### 3.4 The place where tests may run is a deployment setting

**Options considered**

- (a) Keep today's two user files: one for the backend kind, one for the SSH test hosts.
- (b) Use one `tests` section in the deployment file that lists test places by id.
- (c) Decide per repository in tracked configuration.

**Chosen:** (b). `deployment.json` gets a `tests` section with these values:

- `exact_head`: an ordered list of place ids, each of kind `ssh` or `ci`, with the first as the default. A place of kind `local` may be listed only together with `"local_risk_acknowledged": true` in the same section. This is today's rule.
- `in_run`: a list of place ids where a run whose `commands` is on may also run the project's tests inside its run directory. A place not listed here refuses in-run tests: the prompt says "do not run tests" and the run's recorded commands are reported. Such a run may still use the test request below. The default is the empty list.

A receipt names the test place by its id.

**Test request from a run without in-run tests.** A Developer whose run has commands, at a place not listed in `in_run`, can ask for its Task's listed tests to run on its current work at a test place, and can read the result. Nothing else is given to it.

- **How it asks.** The run has one request command, bound into its boundary by the run mechanism (§3.5). It takes no arguments. It only writes one request on a channel that the run's own supervisor watches. The gateway offers the same thing as a tool.
- **What the supervisor does.** The supervisor is llmtool's side of the run, outside the run's boundary. It snapshots the run's current changed set and screens it against `write_paths` exactly as `collect` does. A set that fails the screen is refused and never sent. It prepares `head_sha` plus that set in a fresh directory at the first `exact_head` test place, the same way `collect` / `remote_run_dir.prepare` do. There it runs only the Task's listed `test_commands`, and returns the exit status and a bounded, screened excerpt (today's `test_output_excerpts` screen) on the channel.
- **Bound to its own Task.** The request carries no Task, commit, path or command. The supervisor takes them all from the run's own record, so a run can test only its own work for its own Task.
- **No Git write.** No commit, ref or push is made. The tree exists only in the test place's directory and is cleaned like a run directory.
- **No credential.** The connection to the test place is the supervisor's. The run never receives a key, a token or a place address.
- **Not a receipt.** A test-request result is advice to the run. It is recorded with the run (`developer.test_requests`: count, exit codes, digests), and it never replaces the exact-head test before review.
- **Bounds.** Requests are serialised and count against the run's wall time. This design adds no new cap.
- **Carried by** #4199 (§6).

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

**Git history is the same on every place.** A prepared run directory holds the files of `head_sha` and no Git history. A run on the local place sits in the D6, and its commands can read the D6's history (§2.4). The design does not leave this as a hidden difference between places:

- The run spec states `history`: `none` (the default) or `extract`.
- With `extract`, `start` writes a bounded, read-only history extract into the run, outside `write_paths`, on **every** executor. The extract holds the log of `head_sha` from the Task's base and the diff from that base, made by llmtool from the repository it already holds. A prepared executor writes it into the run directory. The local executor writes it into the run's private state directory.
- A role that needs history (for example to compare against the base) asks for `extract` and gets the same extract wherever it runs. No role is given a Git directory on any place. A run without commands cannot run Git anyway, so the difference matters only for a run with commands.
- The run record carries `history` and, for the local executor, `git_metadata_readable: true`. Whether the local boundary should also deny reads of Git metadata, so that `none` means the same everywhere, belongs to the read-denial extension of §3.3. It is not decided here.
- Which roles use history on main is UNKNOWN to this note: the Reviewer and Debug prompts were not read for it.

### 3.6 Home LLM budgets per run

This is not a sixth settings question. It records what bounds a home-LLM run, because a command tool (§3.3) adds tool output to it. Values are from `developer-routes.json` `routes.gw-agent`. The ranges are from `gw_agent.py` `_GATEWAY_BUDGETS`, and the meaning is from the gateway README. Each budget applies to one invocation, not to a session.

| Budget | Value on main (range) | What it protects | Real limit or open |
|---|---|---|---|
| `profile.context_cap_tokens` | 32768 | Requests the served model cannot accept. Above it, compaction replaces older turns. | **Follows a real limit**, the model's context window, and stays. Whether 32768 equals the served model's window is UNKNOWN. |
| `profile.max_output_tokens` | 16384 (must be < context cap, `gw_agent.py`) | One reply exceeding what the provider returns and the context holds. | **Follows a real limit** (the provider's reply limit and the context cap) and stays. |
| `profile.timeout_seconds` | 10800 per call | A provider call that hangs or drips without end. | Open. The value is chosen, not derived. |
| `max_wall_seconds` | 10800 (1–86400) | The D6, the place and the Task against a run that never ends. | **Follows a real limit**, the route's run time limit (`default_timeout` 10800, `max_timeout` 18000, `HARD_TIMEOUT_CAP_SECONDS` 18000 in `base.py`), and stays tied to it. The value is set with #4190. |
| `max_turns` | 512 (1–1000) | A loop of tool calls that never finishes. | Open. Chosen value (#2281 L9). |
| `max_input_tokens` | 262144 (1–50,000,000) | Spend, and the amount of repository text sent to the provider. | Open. |
| `max_output_tokens` | 65536 (1–5,000,000) | Spend on generated text, including thinking and length re-prompts. | Open. |
| `max_tool_result_bytes` | 262144 (256–1,048,576) | One tool result, and with §3.3 one command's output, flooding the context. | Open. |
| `max_sent_bytes` | 16 MiB (1 KiB–512 MiB) | The total bytes sent to the provider, which is the egress bound. | Open. |
| `profile.max_length_retries` | default 2 (0–5) | Endless re-prompts after truncated replies. | Open. |

The gateway README (Phase 1 limits) leaves open whether budgets should apply per session instead of per invocation. This note proposes no new cap. A command tool adds no budget of its own: its time counts against `max_wall_seconds`, its output against `max_tool_result_bytes`, and what the model sends about it against `max_sent_bytes`.

**Reason.** Option (a) repeats launch-state, hold and cleanup logic, which is where the remote run's safety work lives. (c) is not possible on every local platform, because the prepared executor needs a user-namespace sandbox (`remote_run_process.SANDBOX_FLAGS`) that not every local operating system provides. It would also change every route's local behaviour at once. With (b), each route keeps its own argv and parser, and only the parts around them become shared.

## 4. Moving from main to the design

Every step leaves a working system. Each step names its way back. The old files are read until step 8b, and a step never deletes them.

| Step | What changes | Why the system still works | Way back |
|---|---|---|---|
| 1 | Readers for `places.json` and `deployment.json` are added. Nothing calls them yet. | No caller has changed. | Remove the two modules. |
| 2 | **Legacy view.** When `places.json` / `deployment.json` are absent, the readers build the same answer from `claude-route.json`, `opencode-route.json`, `remote-test.json` and `selfdev-test-backend.json`. A Developer host entry becomes a place with id `run-<n>`, in setting order, and a test host becomes `test-<n>`. An id names no machine. Each old test-host name (`ec2-<n>`) is kept only as an alias of its new id in the name history, so old receipts still resolve. `route: mac` becomes the `local` place. | Behaviour equals main, because the answers come from the same files. | Remove the view. Nothing has been written. |
| 3 | **Converter.** `python -m llmtool.settings_migration --dry-run` prints the new files, and `--write` creates them. The old files stay. When both exist, the new files decide and the reader refuses if the old and new answers differ (proposed code `SETTINGS_LEGACY_CONFLICT`). | The new files say exactly what the old ones said. | Delete `places.json` / `deployment.json`, and the old files decide again. |
| 4 | **Command ability.** Claude and OpenCode Developer selection read `roles.<key>.commands` through `command_ability`. The old values are read when the new ones are absent, with today's precedence: Claude takes the user setting, then `developer-routes.json` `remote_commands`; OpenCode takes the user setting only. An old value of on maps to on at the run's listed remote places only, which is exactly where main gives commands. `command_ability` applies the one rule of §3.3 at every place. On main the local place does not meet (ii) for `claude` / `opencode`, so a new value naming `local` is refused (`PLACE_CANNOT_CONFINE_COMMANDS`). Today such a run silently gets file tools only. With an `overflow` to a place the value does not name, the overflow run gets file tools only and is told so, as `_attach_claude_run_place` does today. Other Developer routes keep main's behaviour until their item (#4202). | Every run that is valid on main gets the same tools. | Remove `commands` from `deployment.json`, or revert the step. The old values still decide. |
| 5 | **Test places.** `task advance` reads `tests.exact_head`. Absent, it uses `selfdev-test-backend.json` + `remote-test.json`. `tests.in_run` starts empty. Without the new file, a host with commands on keeps today's behaviour, and the legacy view lists every Developer host in `in_run`. The test request of §3.4 is added, and only a run with commands at a place outside `in_run` is offered it. On main no such run exists, so nothing changes until a value names such a place. | Same backends and same hosts. Old receipts resolve through the aliases of step 2. | Remove the `tests` section. Reverting the test request removes the command from the run's boundary, and runs then get "do not run tests" as on main. |
| 6 | **`place_run`.** The module wraps `remote_developer_run.run_remote_developer` and the local `run_route`. Explicit bounds are added. A read-only mode is added (`write_paths=()`). A Codex sandbox kind is added (#4028 P1). The `history` spec value and its extract (§3.5) are added, with `none` as the default, which is main's prepared-directory behaviour. No caller uses it yet. | No caller has changed. | Revert the step. |
| 7 | **Claude and OpenCode Developer** run through `place_run`. | The existing tests for the remote run, the route setting and the delegate pin the behaviour. `launch_state`, holds and fallback are unchanged. | Revert the step. Settings are unchanged. |
| 8a | **Other Developer routes** (#4202). Codex Developer, AGY and `gw-agent` run through `place_run` on the `local` place first, and their `commands` values are read through `command_ability`. Codex Developer keeps main's commands on `local` through a route declaration, as decided by O-6. `gw-agent` gets the gateway command tool only when a value names its place (O-5), and the home-LLM rule line changes in this step's pull request. A role may name a non-`local` place only after the Owner decisions of §5. | On `local` with no value turned on, each route runs as on main. | Revert the route's part of the step. Turning a value off in `deployment.json` removes the command ability without a revert. |
| 8b | **Read-only roles and the PM, then retirement** (#4203). Reviewer, Debug and PM run through `place_run` on `local`. When the Owner says so (O-10), the old files and old names are retired: the readers refuse a legacy file next to the new ones, and the old names listed under #4203 in §6 stop being read. | On `local`, each role runs as on main. | Revert the role's step. Retiring is undone with `settings_migration --to-legacy`, which writes the old files back from the new ones, and with a revert of the retirement commit, which restores reading the old names. |

## 5. What is asked of the Owner, and when

Owner decisions come in PM chat, and the PM records them (`actor=PM`). llmtool never reads, copies or logs a sign-in.

| # | Asked | When (before which step or item) |
|---|---|---|
| O-1 | An SSH account (non-root) and key on each `ssh` place in the catalogue. This exists today for the places already named. | Before a new `ssh` place is added to `places.json`: any time after step 3. |
| O-2 | A sign-in for each route on each place where that route will run: a Claude account directory, an OpenCode sign-in directory, an AGY data directory, or a Codex home. The Owner places it on the place outside llmtool. | Before a role is assigned to that place (steps 8a and 8b, #4202 and #4203). Today's Claude and OpenCode sign-ins on today's hosts carry over. |
| O-3 | Whether a gateway credential for `gw-agent` may exist on any place other than `local`. | Before `gw-agent` names a non-`local` place (#4202). Until then, `local` only. |
| O-4 | Any change to the hosted test service's credentials or app identity. Using it as a test place is unchanged. | Only if a `ci` place other than today's workflow is added (#4199). |
| O-5 | **Widening:** turning `commands` on for one Developer role at one place: any of Claude, OpenCode, Codex Developer, AGY or home LLM. Every Developer route is in scope by the Owner's direction, so the question is never whether a route may have the ability, only whether it is on for this role at this place. The values main already has on (Claude and OpenCode at their current hosts) carry over through the legacy view and are not asked again. | Each time a value names a new role and place pair: from #4198 for Claude and OpenCode, and from #4202 for Codex Developer, AGY and home LLM. Until then the reader refuses the pair. |
| O-6 | **Widening, or keeping it:** whether Codex Developer keeps its route-declared command boundary on `local`, which on main also lets it run listed tests on the local place. The alternatives are moving it to an `ssh` place, or turning its commands off. If it keeps the boundary, the declaration must state what the boundary confines for reads (§3.3 (ii)). | Before #4202. Until decided, it keeps main's behaviour. |
| O-7 | **Widening:** a Reviewer, Debug or PM run on a place other than `local`. This includes `remote-reviewer-4028.md` Q1, Q2, Q6 and Q8: shared places between Developer and Reviewer sign-ins, and whether a proven `NOT_LAUNCHED` run uses up a review version. | Before #4203 allows a non-`local` place for these roles. |
| O-8 | The rule-file text. The Developer card is corrected by #4193: it says only Claude has a command tool, while the code also gives OpenCode commands (§2.4). Each further rule line changes with the item that changes the behaviour, in the same pull request and under the rule-file process. The home-LLM "no shell" line changes in #4202, and the test-place lines change in #4199. | #4193 before #4198 merges. Each further line with its item. |
| O-9 | **Widening:** adding a place to `tests.in_run`, or a `local` place to `tests.exact_head`. The local-risk acknowledgement stays an Owner act. | Each time such a place is added (#4199 and later). |
| O-10 | Retiring the old setting files and old names. | Step 8b, in #4203, after #4201 and #4202. |
| O-11 | **Widening:** any reach of a run with commands beyond §3.3 (i)–(iii), for example network beyond the route's model service, or reads of another route's sign-in. The same applies to the test request of §3.4 reaching any place other than a listed `exact_head` place. | Before such a boundary or declaration is accepted (#4198, #4199, #4202). |
| O-12 | Whether to extend the local place's boundary to deny reads of credential and setting directories (§3.3), which would let it qualify under the one rule. This is not a widening in itself. Turning a value on there is still O-5. | Any time. It is not on the path of #4195 to #4203. |

## 6. Work items

"Central" marks a file that more than one item writes. Items that share a central file must merge one after the other, in the order given. Test files follow the existing pattern `tools/llmtool/tests/test_<name>.py`. New names are proposed, and none names a cloud, a vendor or a machine.

**Rule files.** The Developer card is corrected by #4193. Each further rule line changes with the item that changes the behaviour, in that item's pull request and under the rule-file process (O-8). `CLAUDE.md` was not read. Whether it repeats a line named below is UNKNOWN, and if it does, the same item changes it.

**#4190 (time limits).** Its Issue was not read, so its exact diff is UNKNOWN. On main the time-limit code is `developer_routes/base.py` (`resolve_route_timeout`, `HARD_TIMEOUT_CAP_SECONDS`), `developer_routes/__init__.py` (`role_timeout`, `remote_test_timeout`) and `developer-routes.json` (`default_timeout`, `max_timeout`, `remote_test_timeout`). The order below places #4190 by those files:

- It merges before #4200, whose `bound` step takes the time values explicitly.
- It merges before #4202, which writes `base.py` and `developer-routes.json`.
- If #4190 also writes another central file below, it goes first in that file's chain.

| Item | What it does | Files it writes | Must merge before it |
|---|---|---|---|
| **#4195** Place catalogue reader | §3.1 and step 1. `place_catalogue.py`: reads and checks `places.json`, including route entries (the gateway among them) and `confinement`, and binds ids to endpoints. It reuses `remote_run_process._validate_host` / `_validate_user` without changing them. | `tools/llmtool/llmtool/place_catalogue.py` (new), `tools/llmtool/tests/test_place_catalogue.py` (new) | This note |
| **#4196** Deployment setting reader, and the gateway command tool | §3.2 to §3.4 and step 1. `deployment_setting.py`: `roles` (`places`, `overflow`, `commands` per place), `tests` (`exact_head`, `in_run`, local acknowledgement), and `command_ability` with the one rule of §3.3. **Gateway part (§3.3, Home LLM):** the gateway offers a command tool when `task.json` asks for it. The tool is bounded by the existing budgets (§3.6) with no new cap, audited like the other tools, and refused when not asked for. llmtool does not ask for it yet. | `tools/llmtool/llmtool/deployment_setting.py` (new), `tools/llmtool/tests/test_deployment_setting.py` (new); gateway: `tools/api-agent-gateway/api_agent_gateway/tools.py`, `contract.py`, `agent.py`, `audit.py`, `tools/api-agent-gateway/README.md`, a new gateway test under `tools/api-agent-gateway/tests/`. The gateway file list comes from file names only; the item confirms it. | #4195 (the gateway part has no predecessor) |
| **#4197** Legacy view and converter | Steps 2 and 3. Builds the answers from the old files, gives the new ids (`run-<n>`, `test-<n>`) with aliases for old names, and provides `--dry-run`, `--write` and `--to-legacy`. It reads `remote_route_setting.read_route_setting`, `task_store.read_remote_test_hosts` and `selfdev_test_backend.read_setting` without changing them. | `tools/llmtool/llmtool/settings_migration.py` (new), `tools/llmtool/tests/test_settings_migration.py` (new) | #4195, #4196 |
| **#4198** Developer selection and command ability (Claude, OpenCode) | Step 4. Claude and OpenCode selection through `deployment_setting`. `command_tool_wanted` → `command_ability`. A place that does not meet §3.3, including `local` on main, is refused. | `tools/llmtool/llmtool/developer_routes/claude.py` **(central)**, `tools/llmtool/llmtool/claude_run_commands.py`, `tools/llmtool/llmtool/task_submission_cli.py` **(central)**, `tools/llmtool/llmtool/remote_route_setting.py` **(central)**, tests: `test_remote_route_setting_3718.py` and the delegate tests that pin selection | #4196, #4197; #4193 (O-8) |
| **#4200** One run mechanism | Step 6. `place_run.py` with start, bound, collect and clean. Explicit bounds, with time values from #4190. Read-only mode. A Codex sandbox kind (absorbs #4028 P1 and P2). The `history` spec value and extract (§3.5). | `tools/llmtool/llmtool/place_run.py` (new) **(central)**, `tools/llmtool/llmtool/remote_developer_run.py` **(central)**, `tools/llmtool/llmtool/remote_run_process.py` **(central)**, `tools/llmtool/llmtool/remote_run_dir.py`, tests: `test_place_run.py` (new), `test_remote_developer_run_3718.py` | #4195, #4190 |
| **#4199** Test places and the test request | Step 5. `task advance` reads `tests.exact_head`, and receipts name place ids. `in_run` is added to the Developer prompt line (`_CLAUDE_COMMAND_TOOL_LIMITS` and the OpenCode prompt). **Test request (§3.4):** the request command is bound into the run's boundary, and the supervisor runs the listed tests at a test place and returns a screened result. It is recorded as `developer.test_requests`. Rule lines: the card's and `AGENTS.md`'s test-place lines. | `tools/llmtool/llmtool/selfdev_test_backend.py` **(central)**, `tools/llmtool/llmtool/task_store.py` **(central)**, `tools/llmtool/llmtool/remote_test_part1.py`, `tools/llmtool/llmtool/task_advance.py`, `tools/llmtool/llmtool/task_submission_cli.py` **(central)**, `tools/llmtool/llmtool/test_request.py` (new), `tools/llmtool/llmtool/place_run.py` **(central)**, `tools/llmtool/llmtool/remote_run_process.py` **(central)**, `.claude/skills/role-cards/developer.md` **(central)**, `AGENTS.md` **(central)**, tests: `test_remote_test.py`, `test_selfdev_test_backend_places.py` (new), `test_test_request.py` (new) | #4196, #4197; after #4198 (`task_submission_cli.py`) and #4200 (`place_run.py`, `remote_run_process.py`) |
| **#4201** Claude and OpenCode through `place_run` | Step 7. | `tools/llmtool/llmtool/developer_routes/claude.py` **(central)**, `tools/llmtool/llmtool/opencode_direct_developer.py`, `tools/llmtool/llmtool/task_submission_cli.py` **(central)**, `tools/llmtool/llmtool/remote_developer_run.py` **(central)**, delegate tests | #4198, #4200; after #4199 because of `task_submission_cli.py` |
| **#4202** Codex, AGY and home LLM through `place_run`, with the ability value | Step 8a. Each route on `local` first, with its `commands` value read through `command_ability`. Route declarations of confinement go in `developer-routes.json` (Codex per O-6; the gateway's). llmtool asks the gateway for its command tool when the value names the place. Rule lines: the `AGENTS.md` home-LLM line and the card's route-appendix line that say home LLM has no shell. | `tools/llmtool/llmtool/codex_direct_developer.py`, `tools/llmtool/llmtool/developer_routes/agy.py`, `tools/llmtool/llmtool/developer_routes/gw_agent.py`, `tools/llmtool/llmtool/developer_routes/base.py` **(central)**, `tools/llmtool/developer-routes.json` **(central)**, `tools/llmtool/llmtool/task_submission_cli.py` **(central)**, `.claude/skills/role-cards/developer.md` **(central)**, `AGENTS.md` **(central)**, route tests | #4201, #4196 (gateway part), #4190; O-6 |
| **#4203** Reviewer, Debug and PM through `place_run`, and retirement of the old names | Step 8b. A Reviewer or Debug run goes through `place_run` read-only (absorbs #4028 P3 to P5). The PM is admitted to `local` only. A non-`local` place stays refused until O-7. **Retirement (O-10)** of the old files and old names: the files `claude-route.json`, `opencode-route.json`, `remote-test.json` and `selfdev-test-backend.json`; the values `route: "mac"`, `full_to_mac` and `remote_commands` (user settings and `developer-routes.json`); the backend names `ec2` and `github-hosted` with `BACKEND_EC2` and `switch_to_ec2_instruction`; the test-host names `ec2-<n>`, which stay readable only as aliases so old receipts resolve, and no new receipt uses them; and the `execution-resources.json` ids `local-mac`, `aws-ec2` and `aws-ec2-2`. | `tools/llmtool/llmtool/review_dispatch.py`, `tools/llmtool/llmtool/high_debug.py`, `tools/llmtool/llmtool/pm_runtime.py`, `tools/llmtool/llmtool/remote_run_process.py` **(central)**, `tools/llmtool/llmtool/remote_route_setting.py` **(central)**, `tools/llmtool/llmtool/selfdev_test_backend.py` **(central)**, `tools/llmtool/llmtool/task_store.py` **(central)**, `tools/llmtool/llmtool/settings_migration.py` **(central)**, `tools/llmtool/developer-routes.json` **(central)**, `tools/llmtool/execution-resources.json`, review, Debug and settings tests | #4200, #4196; after #4202 so that the old files and names are retired once; O-7, O-10 |

`settings_migration.py` is written by #4197 and then by #4203. Merge order overall: #4195 → #4196 → #4197 → #4198; #4190 → #4200; then #4199 → #4201 → #4202 → #4203.

Central files, and the items that write each one, in merge order:

- `task_submission_cli.py`: #4198, #4199, #4201, #4202.
- `developer_routes/claude.py`: #4198, then #4201.
- `remote_route_setting.py`: #4198, then #4203.
- `remote_developer_run.py`: #4200, then #4201.
- `remote_run_process.py`: #4200, #4199, #4203.
- `place_run.py`: #4200, then #4199.
- `selfdev_test_backend.py`, `task_store.py`: #4199, then #4203.
- `settings_migration.py`: #4197, then #4203.
- `developer_routes/base.py`: #4190, then #4202.
- `developer-routes.json`: #4190, #4202, #4203.
- `.claude/skills/role-cards/developer.md`: #4193, #4199, #4202.
- `AGENTS.md`: #4199, then #4202.

No item writes `worker-dispatch.json`.
