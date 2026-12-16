# Design note: the command decision at the boundary proof (#4202)

Status: design note only. It decides nothing and changes no code, setting or rule. [worker-dispatch.json](../../tools/llmtool/worker-dispatch.json) remains the sole source of dispatch authority.

Source commit: `9157eb0cbb383d85ad0af57160ec59a5ec6e7f01`.

## How this note separates code facts from reasoning

- **[Read]** marks a statement taken directly from code read for this note at the source commit. It names the file and function.
- **[Reasoning]** marks the writer's analysis, proposals and judgement. None of it is a code fact.
- **UNKNOWN** marks something this note did not read and does not guess.

Files read (the Task's read list):
[deployment_setting.py](../../tools/llmtool/llmtool/deployment_setting.py),
[developer_place_selection.py](../../tools/llmtool/llmtool/developer_place_selection.py),
[place_run.py](../../tools/llmtool/llmtool/place_run.py),
[developer_routes/base.py](../../tools/llmtool/llmtool/developer_routes/base.py),
[developer_routes/claude.py](../../tools/llmtool/llmtool/developer_routes/claude.py),
[developer_routes/gw_agent.py](../../tools/llmtool/llmtool/developer_routes/gw_agent.py),
[developer_routes/write_boundary.py](../../tools/llmtool/llmtool/developer_routes/write_boundary.py),
[claude_run_commands.py](../../tools/llmtool/llmtool/claude_run_commands.py),
[remote_developer_run.py](../../tools/llmtool/llmtool/remote_developer_run.py),
[remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py),
[settings_migration.py](../../tools/llmtool/llmtool/settings_migration.py),
[task_submission_cli.py](../../tools/llmtool/llmtool/task_submission_cli.py) (the Claude, OpenCode and home LLM Developer delegates only),
[test_command_network_accepted_4202.py](../../tools/llmtool/tests/test_command_network_accepted_4202.py),
[test_deployment_setting.py](../../tools/llmtool/tests/test_deployment_setting.py) (test names only),
[test_developer_place_selection_4198.py](../../tools/llmtool/tests/test_developer_place_selection_4198.py),
[test_place_selection_all_routes_4202.py](../../tools/llmtool/tests/test_place_selection_all_routes_4202.py),
[place-ability-test-place-4139.md](place-ability-test-place-4139.md),
[old-settings-retirement-4203.md](old-settings-retirement-4203.md).

Read outside the read list (the run had a command tool): [remote_sandbox_evidence.py](../../tools/llmtool/llmtool/remote_sandbox_evidence.py) (module text and the network lines of the host probe step only), and `tools/llmtool/scripts/docs_check.py` (to meet the documentation check).

Not read, so **UNKNOWN** wherever it matters: `opencode_direct_developer.py`, `task_store.py` (the strict Developer record schema), `place_catalogue.py`, the Codex and AGY delegates, the host transport internals beyond `build_remote_runner`, and the tests `test_claude_host_commands_4139.py` and `test_remote_claude_route_wiring_3718.py`.

Words used: **selection** is `developer_place_selection.select` and its `Selection`; **the ability function** is `deployment_setting.command_ability`; **the shared runner** is `place_run.run` with its executors, and below it `developer_routes.base.run_route`; **the proof** is the mapping a boundary's `verify` returns; **old settings** are `claude-route.json` and `opencode-route.json`; **new files** are `places.json` and `deployment.json`.

## 1. Facts on main

### 1.1 The ability function

- **[Read]** `deployment_setting.command_ability(setting, role, route, place, *, evidence)` returns `off` when the role has no `commands` entry for the place. Otherwise it returns `on` with the boundary kind and the evidence digest only if every one of these holds: the catalogue gives the place and route a boundary kind `place` or `route`; the route belongs to the role; `evidence` is not None and names the same place, route and kind; the digest is 64 lower-case hex; `writes_confined`, `reads_confined` and `git_protected` are True; `network_confined` is True, or the role is `gw-agent`, the place is local and the place is in the Owner's `command_network_accepted` list; for kind `place`, `probe_verified` is True. Any other case returns `PLACE_CANNOT_CONFINE_COMMANDS`.
- **[Read]** `BoundaryEvidence` is a frozen dataclass whose docstring calls it "caller attestation for this run's probe or the route's declaration". `Assignment.network_accepted` comes only from the setting file (`_network_accepted`), which refuses the whole setting if the list names another role, a non-local place or a place without commands.
- **[Read]** `test_command_network_accepted_4202.py` pins that the acceptance replaces only the network fact; `test_deployment_setting.py` has `test_place_probe_and_overflow` and `test_route_declaration_and_missing_boundary` for the function.

### 1.2 Where selection decides, and with what evidence

- **[Read]** `developer_place_selection.select(route, path)` reads the settings once (`settings_migration.developer_view`). With the new files it builds the place list (`_deployment_selection`), then sets `selection.first = selection.decide(0)` before returning.
- **[Read]** `Selection.decide(position)` with the new files calls `probe_boundary(route, name, spec)` with **no proof**. `probe_boundary` then sets every fact False and the digest to the empty string, and the ability function is called with that evidence. Its docstring says: "Without a proof, nothing is attested."
- **[Read]** So with the new files and commands configured for the place, `decide` can only return `PLACE_CANNOT_CONFINE_COMMANDS`. Without commands configured it returns `off`. `test_place_selection_all_routes_4202.py` (`test_dispatch_roles_and_test_routing`) pins exactly this for `agy`, `gw-agent` and `codex`: a refusal with digest `''` at both a local and a remote place.
- **[Read]** The only tests in which a deployment run gets `on` replace `probe_boundary` with a function that returns complete evidence (`test_developer_place_selection_4198.py`: `test_complete_probe_grants_and_records_boundary`, `test_unlisted_place_is_file_only_even_with_a_capable_boundary`, `OpenCodeHostTests.test_only_second_host_gets_command_permission_after_complete_probe`).
- **[Read]** With the old settings, `decide` builds unproved evidence too, but sets the answer from `legacy_enabled` (`settings_migration.legacy_commands`): `on` only for a remote position when the old setting (or, for Claude, `claude_run_commands.command_tool_wanted`) says on. The ability function is not called. `test_legacy_on_has_no_unproved_confinement_claims` pins this, including all-False evidence and a None boundary and digest in the record.
- **[Read]** `Selection.result()` returns `REFUSED` with `self.error or self.first.refusal`. A refused first decision therefore stops the whole Developer run, not only its commands.

### 1.3 Local run path (the Mac, the `local` place)

Claude, step by step:

1. **[Read]** `run_task_claude_delegate` calls `select('claude', ...)` and `selection.result()`. The prompt text about commands comes from `command_tool`, which with the new files is "the role has commands at any place" (`bool(...assignment('claude-developer').commands)`).
2. **[Read]** After the Task claim it calls `developer_place_selection.record(store, task, developer, selection.first)`. A failed write becomes `COMMAND_RECORD_UNAVAILABLE`; any refusal returns `DEVELOPER_UNAVAILABLE` before a provider call.
3. **[Read]** For a local run it calls `local = selection.decide(len(selection.entries))`. If `local.enabled` it sets `route_request['remote_command_tool'] = True` (`claude_run_commands.REQUEST_KEY`) **before** the shared runner starts.
4. **[Read]** It builds `place_run.LocalExecutor` with `GatedBoundary` (the boundary from `_claude_mac_write_boundary`, whose `verify` also re-asks the dispatch gate) and calls `place_run.run`. `LocalExecutor.start` calls `run_route`.
5. **[Read]** In `run_route` the order is: validate the request; gate; Git and file snapshots; `route.configure_boundary`; write-path checks; `private_tmp = tempfile.mkdtemp(prefix='llmtool-route-')`; `boundary.prepare(root, write_paths, state_dirs)` where `state_dirs` ends with `private_tmp`; `boundary.verify(...)`; refusal `BLOCKED_WRITE_ISOLATION` unless `proof['verified'] is True` and the proof's `policy_sha256` equals the prepared one; then `route.prepare_files`, `route.build_env`, `route.build_argv`, `on_launch`, the runner.
6. **[Read]** `SandboxExecBoundary.prepare` builds a profile that includes every state path as an allowed write subpath and returns `sha256(profile)` as `policy_sha256`. The digest therefore covers this run's private temporary directory, which exists only inside `run_route`.
7. **[Read]** `SandboxExecBoundary.verify` returns `writes_confined`, `reads_confined`, `git_protected` and `network_confined` only when it was built with `own_read_dirs`; then `network_confined` is always False, because the profile holds `(allow network*)`. Without `own_read_dirs` the proof has only `verified`, `policy_sha256` and `probes`. `_claude_mac_write_boundary` builds it without `own_read_dirs` (`for_platform(denied_dirs=..., allow_claude_tmp=True)`).
8. **[Read]** `ClaudeRoute.build_argv` gives `--tools Read,Edit,Write,Glob,Grep,Bash --allowedTools Bash` only when the request carries `REQUEST_KEY` True; `validate_request` stores the same flag in `_command_tool`, which also selects the command-keeping stdout collector.
9. **[Read]** The proof is returned to the caller only inside `RouteResult.boundary` (`dict(proof)`), after the run.

Home LLM (`gw-agent`), local:

- **[Read]** `run_task_gw_agent_delegate` does **not** call selection or `record`. It calls `_run_local_developer_route` with `boundary=for_platform()` (no `own_read_dirs`), and its `task_input` has no `allow_commands` field.
- **[Read]** `GwAgentRoute.validate_request` sets `_allow_commands` from `task['allow_commands'] is True`; `_prepare_files` (called by `run_route` after `verify`) writes the task file and drops the field unless it is True. `configure_boundary` returns `boundary.with_gw_agent_tmp()`, which keeps `own_read_dirs`.
- **[Reasoning]** So on main the home LLM never asks for commands from the Task path, whatever the settings say.

What is recorded on the Task, local:

- **[Read]** `record()` writes a sidecar `command-ability-<assignment_id>.json` beside the Task through `store._write_sidecar_at`: Task, run and assignment ids, source SHA, the `Decision` (source, evidence, ability), `command_tool` and `withheld`. A later position overwrites it. The Developer dict itself gets `commands` and `sandbox_evidence` attached after the run (`_attach_run_commands`, `_attach_sandbox_evidence`).

### 1.4 Remote run path (an `ssh` place)

Claude, step by step:

1. **[Read]** For each named host, `run_task_claude_delegate` calls `decision = selection.decide(position)`, records it (position 0 was recorded already), returns `DEVELOPER_UNAVAILABLE` on a refusal, re-asks the dispatch gate, then calls `run_remote_claude(..., command_tool=decision.enabled)`.
2. **[Read]** `run_remote_claude` copies the request and sets `REQUEST_KEY` True only when `command_tool is True`. It runs `place_run.run` with a `PreparedExecutor`, whose `run_fn` calls `run_route` under `RemoteRunBoundary` with the remote runner.
3. **[Read]** `RemoteRunBoundary.prepare` hashes a fixed policy name and the sorted write paths; `verify` starts no probe, re-asks the gate, and is verified only when the gate allows. Its proof has no confinement facts.
4. **[Read]** `run_route` builds the argv on the Mac (with or without `Bash`). `build_remote_runner` puts `claude_commands: True` in the host payload when the argv asks for the command tool. The host script runs over one SSH call.
5. **[Read]** On the host, the role of the boundary is played by the sandbox (`_sandbox_plan`, `SANDBOX_FLAGS`). Before the launch, in the same call, the host runs `_sandbox_probe` with the same sandbox arguments. It returns four points (`writes`, `reads`, `git`, `network`) and a digest of the points and the full sandbox argument list. That list binds the run directory (`--bind run_real run_real`, `--chdir run_real`), and the run directory is per run (`llmtool-run-dir.<32 hex>`). So the host digest covers this run's own directory.
6. **[Read]** If the probe fails, the host writes `R SANDBOX_UNAVAILABLE` and launches nothing. Otherwise it writes a `P` frame with the evidence and goes on to launch the CLI **whatever the four points say**. Nothing on the host compares them with a requirement.
7. **[Read]** `SANDBOX_FLAGS` has no network unsharing, and the text `unshare-net` does not appear in `remote_run_process.py`. The probe step reports `network` True only when every visible network interface is loopback ([remote_sandbox_evidence.py](../../tools/llmtool/llmtool/remote_sandbox_evidence.py)). **[Reasoning]** On a real host the `network` point is therefore expected to be False. The Claude CLI has to reach its model service, so a fully cut network would also stop the run.
8. **[Read]** On the Mac, `build_remote_runner` parses the framed output after the transport call returns (`_parse_framed_output` on the whole stdout, or on the partial stdout of a timeout) and only then sets `runner.last_sandbox_evidence`. `run_remote_developer` keeps the evidence of the last call that reached the host and returns it as `sandbox_evidence` unless the run is `NOT_LAUNCHED`. Its docstring: "Nothing here decides anything from it." Whether the transport could hand the `P` frame over earlier is **UNKNOWN**.
9. **[Read]** `run_remote_claude` sets `route.sandbox_evidence`; the delegate copies it to the Developer dict after the run.
10. **[Read]** `RemoteRunBoundary`'s docstring and `run_remote_developer` show that the D6 write list is enforced after the run by the result screen (`check_returned_set`), not by the sandbox. The host `writes` point is about the run directory.
11. **[Read]** The comment in `probe_boundary` says "The host's later bwrap /true checks startup only. It does not test write_paths, protected reads, Git or egress." The host probe step read for this note tests four points. Which text states current intent is **UNKNOWN**.

OpenCode, remote: **[Read]** the delegate records `selection.first`, passes `selection` and a `record_decision` callback into `opencode_direct_developer.run`, and `OpenCodeHostTests` shows that the decision is made per host before that host's call. The inside of `opencode_direct_developer.run` is **UNKNOWN**.

### 1.5 What main gives, by settings mode

| Settings | Local place | Remote place |
|---|---|---|
| Old settings | **[Read]** Commands off (`legacy_enabled` is only for a remote position). | **[Read]** Commands on when the old setting says on. No proof is consulted, the record keeps all-False evidence. |
| New files, no `commands` | **[Read]** Off, record `source: deployment`, ability `off`. | **[Read]** Off. |
| New files, `commands` on | **[Read]** Refused, `PLACE_CANNOT_CONFINE_COMMANDS`, nothing launched. | **[Read]** Refused the same way, and never sent to another place. |

- **[Read]** `settings_migration._build` writes `commands: {<run-n>: "on"}` for each host whose old setting had commands on, with `confinement: "place"`.
- **[Reasoning]** So moving a machine with remote Claude commands on to the new files does not only take commands away: by the third row, every Claude run at that host is refused. This is the strongest reason to land the remote piece first (§4).

## 2. The requirement, as invariants

**[Reasoning]** These are the properties any change must keep. §3 checks each option against them.

- **I1 (proof of this run).** Commands are on for a run only when the evidence used for the decision is the proof of that very run's boundary. Locally: the proof `run_route` verified for this run's private directory. Remotely: the host probe made inside this run's sandbox arguments for this run's directory, in the same call that starts the CLI.
- **I2 (decision before reach).** The decision is final before the CLI process (or the gateway's command tool) can run any command. A proof that arrives only after the process started cannot turn commands on.
- **I3 (refusal, never a quiet fallback).** When commands are configured for the place and the proof fails any required fact, the run is refused with `PLACE_CANNOT_CONFINE_COMMANDS` and nothing is launched. It is not run with commands off and it is not sent to another place.
- **I4 (no declared or default evidence, ever).** No evidence fact is ever set to proved by a declaration, a catalogue entry, a default, a missing value or a caller's statement. Each fact is True only when the proof mapping returned by the boundary (or the host's `P` frame) holds the literal True for it. Only the Owner's recorded network acceptance may stand in for the network fact, and only where the setting reader admits it.
- **I5 (recorded).** The decision, the boundary kind, the digest and the evidence it was made from are recorded on the Developer record for the assignment, before the launch for a local run, and with the run's result for a remote run (§3.3). On main this record is the sidecar keyed by the assignment id (§1.3). Whether the strict Developer dict can also carry a bounded copy depends on `task_store.py`, which is **UNKNOWN** here; piece 1 (§4) reads it and decides.
- **I6 (unchanged when not configured).** With no `commands` entry for the role and place, the argv, task file, prompt, record bytes and refusal codes are byte for byte as on main. With the old settings, behaviour is unchanged.

**[Reasoning]** One tension: `command_ability` accepts boundary kind `route` (declared by the route) without `probe_verified`, and the #4139 note describes a "declared by the route" boundary. I4 forbids a declaration from proving a fact. Under I4 a `route` kind can only be on when its facts still come from a proof of the run. On main no code produces such a proof, so a `route` kind stays refused. This note does not change that; §5 says what it means.

## 3. Options

### 3.1 Local option A: a narrow callback after the proof

**[Reasoning]** `run_route` takes a new optional keyword `command_decision`. Right after the proof checks pass, and before `route.prepare_files`, it calls `command_decision(proof)` with the proof it has just checked (verified, matching `policy_sha256`). The callback returns one of `off`, `on`, or a refusal code.

- **Shared runner.** `base.py`: one call site and one refusal path (`RouteError(code)` after removing `private_tmp`, before `on_launch`, so `place_run` records `NOT_LAUNCHED`). `place_run.LocalExecutor` passes the keyword through. When the keyword is absent nothing changes (I6).
- **Routes.** A small route hook, for example `enable_commands(value)`, called by `run_route` only on `on`. Claude sets `REQUEST_KEY` in the validated request and `_command_tool`; `gw-agent` sets `task['allow_commands'] = True` and `_allow_commands`. Both are read later than the call (`build_argv`, `stdout_collector`, `_prepare_files`), so the order works as read in §1.3.
- **Selection.** A new method, for example `Selection.decide_with_proof(position, proof)`, calls `probe_boundary(route, name, spec, proof)` and then the unchanged `command_ability`. At selection time a structural pre-check replaces today's evidence-free call: it answers `off` (not configured; the record is written exactly as today), a refusal for structural faults (unknown kind, route not of the role), or "needs proof". The pre-check never looks at evidence, so it cannot grant anything.
- **Record.** The callback writes the sidecar through `record()` before it returns `on`. A failed write refuses, as `COMMAND_RECORD_UNAVAILABLE` does today.
- **Boundary.** For any fact to be proved, the local boundary must be built with `own_read_dirs` (the Claude Mac boundary and `for_platform()` for `gw-agent`). Without it the proof has no facts and the answer is a refusal, which is correct under I3.
- **Against the invariants.** I1: the proof is the one whose digest covers this run's private directory. I2: decided before argv, task file and launch. I3 and I4: `command_ability` is unchanged, facts come only from the proof. I5: written before launch. I6: no keyword, no change.
- **Risk.** Low to medium. One more call in a long function that many tests pin. `GatedBoundary.verify` re-asks the dispatch gate, so the proof passed on is already gate-checked. The callback must not be offered to probes or runners, as `on_delivered` is not.

### 3.2 Local option B: launch in two phases

**[Reasoning]** Split `run_route` into `prepare(...)`, which returns a handle holding `private_tmp`, the prefix and the checked proof, and `launch(handle, commands)`.

- **Shared runner.** A large change to `run_route` and every caller. `place_run` gains a phase between `start` and launch.
- **Routes.** Unchanged hooks, but the handle must carry the route state between phases.
- **Selection and record.** As in option A, called by the caller between the phases.
- **Against the invariants.** Same as A if done right.
- **Risk.** High. The private directory and its cleanup now live across a caller boundary. Every refusal and interruption between the phases needs its own cleanup, and the `on_launch` and `launch_state` rules of `place_run` would have to be restated. Many tests pin `run_route`'s single shape.

### 3.3 Remote: when can the host's proof be had?

- **[Read]** The host makes the proof before the CLI starts, inside the same call (§1.4 steps 5 and 6). The Mac sees it only when the call returns, with the result.
- **[Reasoning]** So the Mac cannot decide from the proof of this run before the Developer process starts. Deciding on the Mac after the result would break I2: the CLI would already have had the command tool. Three ways were considered:

**Remote option R1 (recommended): the host refuses at the proof point.** The Mac sends, in the payload, the facts the decision needs: "commands requested" and, per fact, "must be True" (network either required or accepted, as computed from the setting by the Mac before the call). The host script, after `_sandbox_probe` and before the launch, compares the probe points with that list. If any required point is False it writes a new refusal frame, for example `R COMMANDS_UNCONFINED`, and launches nothing. On return, the Mac maps the `P` frame to `BoundaryEvidence` (writes, reads, git, network, `probe_verified` True because the frame exists, digest from the frame) and runs `command_ability` again, so the Mac's own answer and the host's agree; any disagreement is `UNCERTAIN`, never `on`.

- Shared runner: none in `place_run`; `remote_developer_run` passes the requirement and maps the new refusal to `NOT_LAUNCHED`.
- Routes: `run_remote_claude` passes the requirement instead of a bare bool; the argv still carries `Bash` when commands were requested.
- Selection: per position, the structural pre-check of §3.1 and a function that turns the setting into the required-facts list.
- Record: before the call, the sidecar records "requested, pending the host's proof"; after the call it records the decision with the host digest and evidence. An `UNCERTAIN` run with no `P` frame records the evidence as UNKNOWN.
- Invariants: I1 holds (the host probe uses this run's sandbox arguments and directory). I2 holds (the host refuses before the spawn). I3 holds (refusal frame, `NOT_LAUNCHED`, no next host: `remote_no_free_place` accepts only busy or held). I4 holds (the host compares literal booleans; the Mac re-checks). I5 holds, with the result. I6: without a request the payload has no new field and the host never compares.
- Risk: medium. The host script gains a decision; it already carries the sensitive screen, so a carried check is an existing pattern. The frame grammar of `_parse_framed_output` gains one refusal code.

**Remote option R2: a probe call, then a launch call.** **[Reasoning]** The first call returns the probe, the Mac decides, the second call launches. The second call re-probes anyway before its spawn, so I1 needs the second probe's digest to equal the first. That reduces to R1 plus a round trip, and leaves a window between calls. Not recommended.

**Remote option R3: decide on the Mac after the result.** **[Reasoning]** Breaks I2. Rejected.

## 4. Recommendation and pieces

**[Reasoning]** Recommend local option A and remote option R1. Pieces, in this order. Each test listed exists on main and pins the behaviour named; new tests are named as such.

**Piece 1: remote Claude at the host's proof (lands first).**
- Writes: `remote_run_process.py` (payload field, host comparison, refusal frame, parse), `remote_developer_run.py` (pass-through, `NOT_LAUNCHED` mapping), `developer_routes/claude.py` (`run_remote_claude` requirement, evidence mapping), `developer_place_selection.py` (structural pre-check, required-facts list, decision from host evidence, pending record), `task_submission_cli.py` (Claude delegate wiring and record after the result).
- Tests on main it must update or keep: `test_developer_place_selection_4198.py` (`test_complete_probe_grants_and_records_boundary`, `test_one_missing_point_refuses_and_preserves_partial_evidence`, `test_full_host_does_not_decide_the_next_hosts_permission`, and the remote case of `test_local_and_first_host_refuse_without_launch_or_fallback`, which today asserts that no directory or process call reached the host; under R1 the host is reached and refuses before the spawn, so each is updated on purpose to keep the code `PLACE_CANNOT_CONFINE_COMMANDS`, no spawn and no fallback; `test_legacy_on_has_no_unproved_confinement_claims` and `test_conflicting_sources_stop_both_routes` unchanged), `test_place_selection_all_routes_4202.py` (remote case moves from selection refusal to "needs proof"), `test_command_network_accepted_4202.py` and `test_deployment_setting.py` unchanged. Tests not read (`test_claude_host_commands_4139.py`, `test_remote_claude_route_wiring_3718.py`): **UNKNOWN**, to be read by that piece.
- New tests: a host refusal when one required point is False, with nothing spawned; `on` only with all points True; the record holding the host digest; no new payload field when commands are not configured.
- Note: with the network point False on real hosts (§1.4 step 7), this piece alone gives a clean refusal, not commands. Keeping remote Claude commands after a move needs the Owner's answer in §5.

**Piece 2: shared runner callback for local runs.**
- Writes: `developer_routes/base.py` (`command_decision` keyword, refusal path), `place_run.py` (pass-through), `developer_routes/claude.py` and `developer_routes/gw_agent.py` (`enable_commands` hook), `developer_place_selection.py` (`decide_with_proof`), `task_submission_cli.py` (Claude local wiring; build the Mac boundary with `own_read_dirs` only when commands are configured, so I6 holds).
- Tests on main to update or keep: the `test_place_selection_all_routes_4202.py` local case (moves to "needs proof"); the local case of `test_local_and_first_host_refuse_without_launch_or_fallback`, which today asserts that the boundary is never built (`for_platform` not called); under option A the refusal comes after the proof, so the test is updated on purpose to keep the code and "nothing launched". New tests: refusal before `on_launch` for each missing fact; `on` with a complete injected proof whose `policy_sha256` matches; absent keyword gives the argv of main.

**Piece 3: home LLM commands at the local place.**
- Writes: `task_submission_cli.py` (the `gw-agent` delegate calls selection, records, passes the callback, uses a boundary with `own_read_dirs`), `developer_routes/gw_agent.py` if piece 2 left anything. The rule text that says home LLM "has no shell" changes in the same pull request, per the #4139 note; that rule change is the PM's and Owner's, not this note's.
- Tests on main to keep: `test_command_network_accepted_4202.py`. New tests: the gateway task file carries `allow_commands` only after a complete local proof plus the Owner's acceptance; byte-identical task file otherwise.

**Piece 4: OpenCode, Codex and AGY.** Same pattern after reading `opencode_direct_developer.py` and the other delegates (**UNKNOWN** today).

**Machine moves.** No machine with remote Claude commands on is moved to the new files before piece 1 lands and the Owner has answered §5 item 1. Until then, a move refuses every Claude run on that host (§1.5).

## 5. What remains for the Owner

**[Reasoning]** In plain words:

1. **Network for Claude commands on a remote host.** The host sandbox does not cut the network, and Claude needs the network to reach its model. The code accepts network use only for the home LLM at a local place. So either the Owner accepts network use for Claude commands at named remote hosts (a widening under O-11 in the #4139 note, written in the setting as for the home LLM), or Claude commands on remote hosts stay off after a machine moves to the new files. In the second case the move must drop the `commands` entry for those hosts, or every Claude run there is refused.
2. **Turning on home LLM commands at the local place.** The setting already has a place for the Owner's network acceptance. Writing `commands` on for that place, and accepting its network use, stays the Owner's act (O-5, O-11).
3. **Boundaries "declared by the route".** Under "no declared evidence, ever", a route whose boundary is only declared (for example Codex's own sandbox) cannot get commands until it can show a proof made for each run. The Owner may want to know this before O-6.

Nothing else here needs the Owner. The pieces in §4 are technical work for the usual Task flow.
