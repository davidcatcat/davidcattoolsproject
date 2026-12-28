# Local check containment design note (#5117)

**Status:** Built and switched on. Option 1 below was built with the pull requests [5151](https://github.com/davidcatcat/davidcattoolsproject/pull/5151), [5152](https://github.com/davidcatcat/davidcattoolsproject/pull/5152), [5154](https://github.com/davidcatcat/davidcattoolsproject/pull/5154), [5156](https://github.com/davidcatcat/davidcattoolsproject/pull/5156), [5157](https://github.com/davidcatcat/davidcattoolsproject/pull/5157) and [5158](https://github.com/davidcatcat/davidcattoolsproject/pull/5158). Since pull request 5158 every declared check with `"mode": "local"` runs contained, or it does not run. Version 0.1.1 and older do not have this.
**Scope:** Declared project checks with `"mode": "local"` on version 1 target platforms (macOS and Linux; native Windows is not supported in version 1, per [install-guide.md](../guides/install-guide.md) and [a13-7-capability-matrix.md](a13-7-capability-matrix.md)).

**Present state, and how to read this note.** The sections below keep the reasoning as it was written before the building; "now", "current" and "present" in them mean the state before containment.

- **Where the code is:** [project_check_containment.py](../../tools/llmtool/llmtool/project_check_containment.py) (`ContainedCheckRunner`) runs a check contained or not at all, with the rules of [local_check_boundary.py](../../tools/llmtool/llmtool/local_check_boundary.py) on macOS (`sandbox-exec`) and [local_check_boundary_linux.py](../../tools/llmtool/llmtool/local_check_boundary_linux.py) on Linux (`bwrap`). The two fields of a check, `tool_folders` and `internet`, are validated in [project_checks.py](../../tools/llmtool/llmtool/project_checks.py) (`validate_project_checks`).
- **What stays open** is said for users in the [install guide](../guides/install-guide.md#what-local-and-remote-checks-run-with), and the refusals are in the [refusal guide](../guides/a13-project-refusals.md#when-a-local-check-was-not-run-check_refusal).

Two points were built in another way than Task 4 and section 5 planned:

1. **The runner is handed in.** [project_check_step.py](../../tools/llmtool/llmtool/project_check_step.py) (`_publish_checks`, `run_project_local_check`) makes the contained runner and hands it to `run_exported_local_check`, so the runner that exports the commit ([selfdev_local_check.py](../../tools/llmtool/llmtool/selfdev_local_check.py)) did not change.
2. **The notice to the owner of a registered project comes afterwards.** It stands in the answer after a local check that failed, did not finish or did not run (field `check_containment`, `project_check_step.py` `publish_checks`) and in the guides, and not before the first contained check. The answer that an automatic repair has started does not carry it.

## 1. How a local check is started now and what it can reach

1. **Trigger and export:** At publish time (before push), [project_check_step.py](../../tools/llmtool/llmtool/project_check_step.py) (`publish_checks` → `run_project_local_check`) filters `checks` for `mode == "local"` and calls [selfdev_local_check.py](../../tools/llmtool/llmtool/selfdev_local_check.py) (`run_exported_local_check` → `_run_in_copy`) with `env={}` and an export callback that copies the verified commit's tree into a fresh directory. (`selfdev_local_check.py` `run_selfdev_local_check` uses the same `_run_in_copy` path after exporting via `git archive` and verifying against `git ls-tree`.)
2. **Environment and process launch:** `_run_in_copy` creates a temporary directory (`0o700`) containing `tree`, `home`, and `tmp`, acquires `_ACTIVE` and `_CrossProcessLock`, and builds an environment via `_check_environment` with only:
   - `PATH` set to `_SEARCH_PATH` (`/usr/bin:/bin:/usr/sbin:/sbin`),
   - `HOME` set to the temporary `home` directory, and
   - `TMPDIR` set to the temporary `tmp` directory.
   It then calls [local_check_runner.py](../../tools/llmtool/llmtool/local_check_runner.py) (`run_local_check`), which spawns the command (`subprocess.Popen` with `shell=False`, `stdin=subprocess.DEVNULL`, `cwd=tree`, `start_new_session=True`), hashes/counts bounded stdout/stderr, and kills the process group (`_kill_process_group`) on timeout (`MAX_TIMEOUT_SECONDS = 3600.0`).
3. **What it can reach now:** As [selfdev_local_check.py](../../tools/llmtool/llmtool/selfdev_local_check.py) states, the temporary `HOME`/`TMPDIR` and scrubbed `PATH` are **not a security sandbox**. The check runs with the calling user's OS UID and privileges, so AI-written code executed by the check can:
   - **Read** any file the user can read (`~/.ssh`, `~/.config/gh-ai`, `~/.config/llmtool`, AI account directories, other repositories, personal files).
   - **Write** anywhere the user can write (outside `tree`/`home`/`tmp`, including `~`, `/tmp`, and registered project roots).
   - **Use the network** without restriction (allowed per Owner decision on #2793, noted in [project_check_step.py](../../tools/llmtool/llmtool/project_check_step.py) and [install-guide.md](../guides/install-guide.md)).
   - **Invoke any binary** by absolute path and spawn child processes (processes that leave the process group are not tracked by `_kill_process_group`).

## 2. What `write_boundary.py` confines on macOS vs. other systems, and reuse for checks

[write_boundary.py](../../tools/llmtool/llmtool/developer_routes/write_boundary.py) (`for_platform`) selects `SandboxExecBoundary` on macOS (`darwin`) and `UnsupportedBoundary` on all other platforms.

- **What `SandboxExecBoundary` confines on macOS:**
  - Wraps the command with `/usr/bin/sandbox-exec -p <profile>` (`SandboxExecBoundary.prepare`).
  - `_profile` starts with `(deny default)` and `(deny file-write*)`, then allows `file-write*` only to explicit `(literal <path>)` targets in `write_paths`, `(subpath <path>)` for private `state_dirs` under `TMPDIR`, optional temporary-file regexes (`allow_gw_agent_tmp`, `allow_claude_tmp`), and `/dev/null` and `/dev/tty`. Writes to `.git`, `common_dir`, `root`, sibling tasks, `~`, and `/tmp` outside `state_dirs` are denied.
  - When `own_read_dirs` is provided (`_read_directories`), `_profile` adds `(deny file-read* (subpath ...))` for protected directories (`.claude`, `.gemini`, `.codex`, `.local/share/opencode`, `.ssh`, `.config/llmtool`, `user_config_dir`, `CODEX_HOME`, `CLAUDE_CONFIG_DIR`, `AGY_HOME`, `denied_dirs`, `protected_read_dirs`, minus `own_read_dirs`).
  - `SandboxExecBoundary.verify` runs live probes through `sandbox-exec` to confirm allowed writes succeed and denied writes/hardlinks (and protected reads, when enabled) fail.
- **What `SandboxExecBoundary` leaves open on macOS (2026-12-26 probe):**
  - `(allow network*)` — full network access (`verify` reports `network_confined: False`). A probe on a Mac on 2026-12-26 using the `_profile` rules in [write_boundary.py](../../tools/llmtool/llmtool/developer_routes/write_boundary.py) showed that while a write to a file outside the allowed folder was refused, a connection to a local socket outside that folder succeeded because `(allow network*)` allows all network and a local socket counts as network there. With network rules restricted to internet addresses only, the same local socket connection was refused. Thus, a container program or a key agent listening on a local socket stays reachable under the present rules.
  - `(allow process*)`, `(allow sysctl-read)`, `(allow mach*)`, `(allow ipc*)`, `(allow signal)` — unrestricted process execution, IPC, Mach system services, and sysctl reads. The same 2026-12-26 Mac probe reached the service manager of the user's login session from inside because the rules allow all system services; a program inside can ask such a service to start something outside the boundary.
  - `(allow file-read*)` — broad filesystem read access; even with `own_read_dirs`, `_read_directories` is only a denylist of specific AI/SSH/llmtool paths, leaving user documents and every key store it does not name readable while the network is open.
  - Apple has deprecated `sandbox-exec` (noted in [write_boundary.py](../../tools/llmtool/llmtool/developer_routes/write_boundary.py)); future macOS support is `UNKNOWN`.
- **What `write_boundary.py` gives on another system (Linux):**
  - `for_platform` returns `UnsupportedBoundary`, whose `prepare` returns `[], None` (no wrapper, no confinement) and whose `verify` returns `_unverified` (`verified: False`).
- **Which parts could serve for a local check, and which could not:**
  - The rules for Developer runs in `write_boundary.py` are **not** containment for a local check as they are, because local sockets, system services (including the login session's service manager), and unnamed home-folder reads remain open.
  - *Could serve:* The `WriteBoundary` / `for_platform` / `verify` pattern, plus `(deny default)` and `(deny file-write*)` with `(subpath ...)` for private `home`/`tmp` (`state_dirs`) and `/dev/null`, `/dev/tty`.
  - *Could not serve:* `UnsupportedBoundary` (no Linux protection); per-file `literal` `write_paths` and `_policy`'s requirement for `root / '.git'` and `git_common_dir` (exported `tree` in `selfdev_local_check.py` has no `.git` directory, and tests/builds create new files inside `tree`, which needs `(subpath <tree>)`); `(allow network*)`; `(allow mach*)`; and `_read_directories`'s denylist approach.
  - *What a macOS check boundary needs instead:* Its own ruleset that:
    1. Makes the user's home folder unreadable by default, except the exported copy of the project (`tree`, `home`, `tmp`) and tool folders that the user has named (mirroring Linux's allowlist approach).
    2. Allows network to **internet addresses only** rather than `(allow network*)` (refusing local sockets), with a per-project option to switch internet access off.
    3. Allows only the system services that a probe shows to be needed, verified by a test that asks a service to start a program outside the boundary and shows that it cannot.
    4. Whether usual check tools still work with so few system services is `UNKNOWN` and is the first thing to find out; when it cannot be done, macOS gets the plain refusal with a clear way on (such as `"mode": "github"` or `"mode": "remote"`).

## 3. Linux: `remote_run_process.py` (`bwrap`) vs. plain refusal

[remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py) confines remote Developer runs on Linux using **Bubblewrap** (`SANDBOX_EXECUTABLE = '/usr/bin/bwrap'`):

- `_sandbox_plan` constructs a new user/PID/IPC/UTS/cgroup namespace (`SANDBOX_FLAGS`: `--unshare-user`, `--unshare-ipc`, `--unshare-pid`, `--unshare-uts`, `--unshare-cgroup-try`, `--die-with-parent`, `--new-session`), mounts `--proc /proc`, `--dev /dev`, `--tmpfs /tmp`, binds `SANDBOX_SYSTEM_PATHS` (`/usr`, `/bin`, `/sbin`, `/lib`, `/lib32`, `/lib64`, `/etc`, `/run/systemd/resolve`) read-only (`--ro-bind-try`), binds the run directory read-write (`--bind`), and hides the rest of the host filesystem (including `$HOME`, `.ssh`, `.config/llmtool`, `.config/gh-ai`, and other repos).
- `_sandbox_probe` (`SANDBOX_PROBE_STEP`) verifies `writes`, `reads`, `git`, and `network` inside the `bwrap` environment before launch; `_enable_subreaper` and `_kill_process_tree` ensure descendant cleanup.
- Note: `SANDBOX_FLAGS` omits `--unshare-net` (Developer runs may need network), whereas a local check sandbox can add `--unshare-net` if network isolation is wanted.

| Aspect | Linux `bwrap` (from `remote_run_process.py`) | Plain refusal on Linux |
|---|---|---|
| **Isolation** | Strong mount, PID, IPC, UTS, and user-namespace isolation; host `$HOME` and secrets are completely unmounted. | No local execution; relies on `"mode": "github"` or `"mode": "remote"`. |
| **Dependencies / Failure mode** | Requires `/usr/bin/bwrap` and unprivileged user namespaces enabled by the kernel/distro; some distributions restrict the user namespaces that `bwrap` needs (which distributions do so is `UNKNOWN` unless a source is linked). Fails closed (`SANDBOX_UNAVAILABLE`) with a plain-word refusal when missing or restricted, and llmtool changes no system setting for it. | Zero runtime dependencies; never gives false confidence. |
| **User experience** | `"mode": "local"` works out of the box for standard unit tests on Linux. | Breaks `"mode": "local"` on Linux unless the user configures CI/SSH or explicitly opts into uncontained execution. |

## 4. What usual checks need and how each approach affects them

| Check need | Current (`selfdev_local_check.py`) | macOS `sandbox-exec` | Linux `bwrap` | Plain refusal |
|---|---|---|---|---|
| **Package caches** (`~/.npm`, `~/.cache/pip`, `~/.cargo`, etc.) | `HOME` is empty `tmp/home`; hardcoded host cache reads/writes succeed and mutate host. | Present `write_boundary.py` rules allow reads (unless denied) and block writes; recommended check rules make `~` unreadable except named tool folders, so host caches are hidden unless named. | Host caches **invisible** (not mounted) unless explicitly bound. | Does not run locally. |
| **Temporary folders** (`TMPDIR`, `/tmp`) | `TMPDIR` is `tmp/tmp`, but `/tmp` is still readable/writable. | `TMPDIR` (`state_dirs`) writable; hardcoded `/tmp` or `/var/folders` writes **blocked** unless allowed. | Private `--tmpfs /tmp` works transparently; host `/tmp` hidden. | Does not run locally. |
| **Network** (package fetch, API/localhost tests) | Allowed. | Present rules allow `(allow network*)` (including local sockets). Recommended check rules keep **internet addresses** allowed at the beginning (since checks start in a fresh copy without installed packages) while refusing local sockets; a project can switch internet access off. | Allowed unless `--unshare-net` is added; `--unshare-net` blocks external and host-localhost network. | Does not run locally. |
| **Browser** (Playwright, Chrome/Chromium) | Works if invoked by absolute path. | Often **breaks** without broad Mach/WindowServer/GPU/cache/temp rules (`UNKNOWN` exact minimal profile). | Often **breaks** without `/dev/shm`, fonts, or `--no-sandbox` inside userns (`UNKNOWN` per browser). | Does not run locally. |
| **Container program** (`docker`, `podman`, Testcontainers) | Works if socket reachable (note: `docker.sock` grants host root-equivalent access). | **Not blocked** by present `write_boundary.py` rules: local sockets (e.g., container daemons and key agents) succeed under `(allow network*)`, and system services remain open under `(allow mach*)`. Refused under recommended internet-only network + minimal system services. | **Blocked** (socket not mounted; nested containers/overlayfs fail in unprivileged `bwrap`). | Does not run locally. |

Note on initial internet access: because a check starts in a fresh copy without installed packages, many checks fetch dependencies first. Keeping internet addresses allowed at the beginning lets those fetches work while blocking local sockets, but it leaves outbound internet connections open (allowing any readable file to be sent out or external endpoints to be reached) unless the project switches internet access off.

## 5. Allowing more for one project, and already-registered projects

- **Per-project exceptions:** In [project_trust_schema.py](../../tools/llmtool/llmtool/project_trust_schema.py) (`validate_project_trust`, `_validate_checks`), project `checks` currently accept only `name`, `mode`, `command` or `github_check`, and `required: true` ([a13-github-checks.md](../guides/a13-github-checks.md)); unknown fields are refused. To allow more for one project — **tool folders in the home folder above all**, plus switching internet network off (or an explicit uncontained opt-in) — the project trust schema adds per-project or per-check capability/exception fields, editable via `llmtool project update` (extending `UPDATE_FIELDS` in [project_settings_update.py](../../tools/llmtool/llmtool/project_settings_update.py), documented in [install-guide.md](../guides/install-guide.md)). Because `project update` changes `trust_sha256`, any existing external-write consent automatically lapses and requires fresh human confirmation via `llmtool consent grant`.
- **Already-registered projects:** Existing `trust.json` records have `schema_version: 1` and no containment/exception fields. Under a safe default, existing `"mode": "local"` checks run **contained** once this ships, and the per-project exception support ships together with switching containment on (never after it). Before the first contained check runs on an already-registered project, llmtool tells the owner what changes (home folder unreadable except the project copy and named tool folders, local sockets and unapproved system services blocked, and internet-only network) and what to do (add needed tool folders or switch network off via `llmtool project update` and re-grant consent, or move checks to `"mode": "github"` or `"mode": "remote"`).

## 6. Options, recommendation, and work breakdown

### Options (macOS and Linux)

1. **Option 1 — OS-native containment on both platforms (check-specific `sandbox-exec` on macOS + `bwrap` on Linux), fail-closed**
   - *Protects:* Host filesystem writes on both OSes; home-folder reads on both OSes (unreadable except the project copy and user-named tool folders); local sockets (blocked by internet-only network, with a per-project switch-off) and unapproved system services on macOS; full mount/PID/IPC/UTS isolation on Linux (`bwrap`).
   - *Breaks / User cost:* Breaks checks needing containers, browsers, or unnamed host caches; Linux requires `/usr/bin/bwrap` and unprivileged user namespaces (plain-word refusal when restricted, with no system setting changed by llmtool); macOS depends on whether usual tools work with minimal system services (`UNKNOWN` until probed — if not, macOS falls back to plain refusal).
   - *Size:* Medium–Large (4 Tasks).
2. **Option 2 — Check-specific `sandbox-exec` on macOS + plain refusal on Linux (unless opted in or moved to `remote`/`github`)**
   - *Protects:* Host writes, home-folder reads, local sockets, and unapproved system services on macOS; prevents uncontained local execution on Linux by refusing `mode: "local"` by default.
   - *Breaks / User cost:* Linux users cannot run `mode: "local"` checks without switching to `github`/`remote` or opting into uncontained mode; macOS still breaks containers/browsers/unnamed host caches and still depends on the minimal-services probe.
   - *Size:* Small–Medium (3 Tasks).
3. **Option 3 — Policy-only gate (explicit uncontained opt-in, no OS sandbox)**
   - *Protects:* Nothing at runtime for opted-in checks; only prevents *accidental* uncontained local execution by refusing `mode: "local"` until the user explicitly opts in via project trust/consent.
   - *Breaks / User cost:* Breaks no check tools (browsers, containers, caches, network all work when opted in), but AI-written check code still runs with full user privileges.
   - *Size:* Small (1–2 Tasks).

### Recommendation

**Choose Option 1** (OS-native containment on macOS and Linux, failing closed with a plain refusal when unavailable). Both platforms are version 1 targets, and llmtool already has `bwrap` in [remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py) and `sandbox-exec` scaffolding in [write_boundary.py](../../tools/llmtool/llmtool/developer_routes/write_boundary.py). Option 1 gives real containment by default while keeping `"mode": "local"` usable out of the box when supported, falls back to plain refusal when system services or user namespaces cannot support it, and leaves `"mode": "github"` / `"mode": "remote"` as the clear way on for heavier checks.

### Work breakdown for Option 1 (1 Task per piece)

1. **Task 1 — Probe macOS minimal system services and home-read allowlist:** Find out whether usual check tools work inside `sandbox-exec` when `~` is unreadable (except `tree`, `home`, `tmp`, and named tool folders), network is restricted to internet addresses only (refusing local sockets), and only minimal system services are allowed, with a test that asks the login session service manager to start a program outside the boundary and shows that it cannot. (If usual tools cannot work with so few services, this establishes that macOS uses plain refusal.)
2. **Task 2 — macOS check boundary:** Implement the macOS check-mode boundary (separate from Developer `write_boundary.py` rules) with home-folder read deny + named tool-folder exceptions, `(subpath <tree>)` / `home` / `tmp` writes, internet-only network (with switch-off support), minimal system services, and the outside-launch refusal probe — or plain refusal with a clear way on if Task 1 showed it cannot be done.
3. **Task 3 — Linux `bwrap` check boundary:** Extract/adapt the `bwrap` plan and `_sandbox_probe` pattern from [remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py) for local check directories (`tree` rw, `SANDBOX_SYSTEM_PATHS` ro, `--tmpfs /tmp`, `--unshare-user/pid/ipc/uts/cgroup`, optional `--unshare-net`), failing closed with a plain-word refusal when `/usr/bin/bwrap` or unprivileged user namespaces are unavailable or restricted, without changing any system setting.
4. **Task 4 — Per-project exceptions, owner notice, and switching containment on:** Add per-project/per-check exception fields (tool folders in `~` above all, plus switching internet network off) to [project_trust_schema.py](../../tools/llmtool/llmtool/project_trust_schema.py) and [project_settings_update.py](../../tools/llmtool/llmtool/project_settings_update.py) together with wiring and enabling the platform check boundaries in [selfdev_local_check.py](../../tools/llmtool/llmtool/selfdev_local_check.py) (`_run_in_copy`) and [local_check_runner.py](../../tools/llmtool/llmtool/local_check_runner.py) (`run_local_check`), and telling the owner of an already-registered project before the first contained check what changes and what to do.
