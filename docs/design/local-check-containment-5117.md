# Local check containment design note (#5117)

**Status:** Design note only. None of the containment options proposed below are built.
**Scope:** Declared project checks with `"mode": "local"` on version 1 target platforms (macOS and Linux; native Windows is not supported in version 1, per [install-guide.md](../guides/install-guide.md) and [a13-7-capability-matrix.md](a13-7-capability-matrix.md)).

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
- **What `SandboxExecBoundary` leaves open on macOS:**
  - `(allow network*)` — full network access (`verify` reports `network_confined: False`).
  - `(allow process*)`, `(allow sysctl-read)`, `(allow mach*)`, `(allow ipc*)`, `(allow signal)` — unrestricted process execution, IPC, Mach services, and sysctl reads.
  - `(allow file-read*)` — broad filesystem read access; even with `own_read_dirs`, it is a denylist of specific AI/SSH/llmtool paths (for example, `~/.config/gh-ai` is not in `_read_directories` by default, nor are user documents or other credentials).
  - Apple has deprecated `sandbox-exec` (noted in [write_boundary.py](../../tools/llmtool/llmtool/developer_routes/write_boundary.py)); future macOS support is `UNKNOWN`.
- **What `write_boundary.py` gives on another system (Linux):**
  - `for_platform` returns `UnsupportedBoundary`, whose `prepare` returns `[], None` (no wrapper, no confinement) and whose `verify` returns `_unverified` (`verified: False`).
- **Which parts could serve for a local check, and which could not:**
  - *Could serve:* The `WriteBoundary` / `for_platform` / `verify` pattern; `(deny default)` + `(deny file-write*)` + `(subpath ...)` for private `home`/`tmp` (`state_dirs`) and `/dev/null`, `/dev/tty`; and `_read_directories` denylist rules (extended to include `~/.config/gh-ai` and any other sensitive llmtool paths).
  - *Could not serve:* `UnsupportedBoundary` (no Linux protection); per-file `literal` `write_paths` and `_policy`'s requirement for `root / '.git'` and `git_common_dir` (exported `tree` in `selfdev_local_check.py` has no `.git` directory, and tests/builds create new files inside `tree`, which needs `(subpath <tree>)`); and `(allow network*)` if network confinement is desired.

## 3. Linux: `remote_run_process.py` (`bwrap`) vs. plain refusal

[remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py) confines remote Developer runs on Linux using **Bubblewrap** (`SANDBOX_EXECUTABLE = '/usr/bin/bwrap'`):

- `_sandbox_plan` constructs a new user/PID/IPC/UTS/cgroup namespace (`SANDBOX_FLAGS`: `--unshare-user`, `--unshare-ipc`, `--unshare-pid`, `--unshare-uts`, `--unshare-cgroup-try`, `--die-with-parent`, `--new-session`), mounts `--proc /proc`, `--dev /dev`, `--tmpfs /tmp`, binds `SANDBOX_SYSTEM_PATHS` (`/usr`, `/bin`, `/sbin`, `/lib`, `/lib32`, `/lib64`, `/etc`, `/run/systemd/resolve`) read-only (`--ro-bind-try`), binds the run directory read-write (`--bind`), and hides the rest of the host filesystem (including `$HOME`, `.ssh`, `.config/llmtool`, `.config/gh-ai`, and other repos).
- `_sandbox_probe` (`SANDBOX_PROBE_STEP`) verifies `writes`, `reads`, `git`, and `network` inside the `bwrap` environment before launch; `_enable_subreaper` and `_kill_process_tree` ensure descendant cleanup.
- Note: `SANDBOX_FLAGS` omits `--unshare-net` (Developer runs may need network), whereas a local check sandbox can add `--unshare-net` if network isolation is wanted.

| Aspect | Linux `bwrap` (from `remote_run_process.py`) | Plain refusal on Linux |
|---|---|---|
| **Isolation** | Strong mount, PID, IPC, UTS, and user-namespace isolation; host `$HOME` and secrets are completely unmounted. | No local execution; relies on `"mode": "github"` or `"mode": "remote"`. |
| **Dependencies / Failure mode** | Requires `/usr/bin/bwrap` and unprivileged user namespaces enabled by the kernel/distro; fails closed (`SANDBOX_UNAVAILABLE`) if missing or restricted. Whether target users' distros enable both by default is `UNKNOWN`. | Zero runtime dependencies; never gives false confidence. |
| **User experience** | `"mode": "local"` works out of the box for standard unit tests on Linux. | Breaks `"mode": "local"` on Linux unless the user configures CI/SSH or explicitly opts into uncontained execution. |

## 4. What usual checks need and how each approach affects them

| Check need | Current (`selfdev_local_check.py`) | macOS `sandbox-exec` | Linux `bwrap` | Plain refusal |
|---|---|---|---|---|
| **Package caches** (`~/.npm`, `~/.cache/pip`, `~/.cargo`, etc.) | `HOME` is empty `tmp/home`; hardcoded host cache reads/writes succeed and mutate host. | Reads allowed (unless denied); writes to host caches **blocked** by `(deny file-write*)`. | Host caches **invisible** (not mounted) unless explicitly bound. | Does not run locally. |
| **Temporary folders** (`TMPDIR`, `/tmp`) | `TMPDIR` is `tmp/tmp`, but `/tmp` is still readable/writable. | `TMPDIR` (`state_dirs`) writable; hardcoded `/tmp` or `/var/folders` writes **blocked** unless allowed. | Private `--tmpfs /tmp` works transparently; host `/tmp` hidden. | Does not run locally. |
| **Network** (package fetch, API/localhost tests) | Allowed. | Allowed by `(allow network*)` unless restricted to `(deny network*)` or localhost. | Allowed unless `--unshare-net` is added; `--unshare-net` blocks external and host-localhost network. | Does not run locally. |
| **Browser** (Playwright, Chrome/Chromium) | Works if invoked by absolute path. | Often **breaks** without broad Mach/WindowServer/GPU/cache/temp rules (`UNKNOWN` exact minimal profile). | Often **breaks** without `/dev/shm`, fonts, or `--no-sandbox` inside userns (`UNKNOWN` per browser). | Does not run locally. |
| **Container program** (`docker`, `podman`, Testcontainers) | Works if socket reachable (note: `docker.sock` grants host root-equivalent access). | **Blocked** (socket writes like `/var/run/docker.sock` and `~/.docker` writes denied). | **Blocked** (socket not mounted; nested containers/overlayfs fail in unprivileged `bwrap`). | Does not run locally. |

## 5. Allowing more for one project, and already-registered projects

- **Per-project exceptions:** In [project_trust_schema.py](../../tools/llmtool/llmtool/project_trust_schema.py) (`validate_project_trust`, `_validate_checks`), project `checks` currently accept only `name`, `mode`, `command` or `github_check`, and `required: true` ([a13-github-checks.md](../guides/a13-github-checks.md)); unknown fields are refused. To allow more for one project (such as network access, read-only/read-write cache paths, or an explicit uncontained opt-in), the project trust schema would add a per-project or per-check capability/exception field, editable via `llmtool project update` (extending `UPDATE_FIELDS` in `project_settings_update.py`, documented in [install-guide.md](../guides/install-guide.md)). Because `project update` changes `trust_sha256`, any existing external-write consent automatically lapses and requires fresh human confirmation via `llmtool consent grant`.
- **Already-registered projects:** Existing `trust.json` records have `schema_version: 1` and no containment/exception fields. Under a safe default, existing `"mode": "local"` checks run **contained** once this ships; checks that depended on host caches, `/tmp`, browsers, containers, or (if disabled) network will fail until the user either updates the project with `project update` (and re-grants consent) or moves those checks to `"mode": "github"` or `"mode": "remote"`.

## 6. Options, recommendation, and work breakdown

### Options (macOS and Linux)

1. **Option 1 — OS-native containment on both platforms (`sandbox-exec` on macOS + `bwrap` on Linux), fail-closed**
   - *Protects:* Host filesystem writes on both OSes; full filesystem/PID/IPC/UTS isolation on Linux (`bwrap`); sensitive credential/config reads on macOS via denylist (`.ssh`, `.config/llmtool`, `.config/gh-ai`, AI dirs); optional network restriction.
   - *Breaks / User cost:* Breaks checks needing containers, browsers, or host cache writes (unless declared exceptions are added); Linux requires `/usr/bin/bwrap` and unprivileged user namespaces; macOS relies on deprecated `sandbox-exec`.
   - *Size:* Medium–Large (4 Tasks).
2. **Option 2 — `sandbox-exec` on macOS + plain refusal on Linux (unless opted in or moved to `remote`/`github`)**
   - *Protects:* Host writes and denylisted reads on macOS; prevents uncontained local execution on Linux by refusing `mode: "local"` by default.
   - *Breaks / User cost:* Linux users cannot run `mode: "local"` checks without switching to `github`/`remote` or opting into uncontained mode; macOS still breaks containers/browsers/host caches.
   - *Size:* Small–Medium (2–3 Tasks).
3. **Option 3 — Policy-only gate (explicit uncontained opt-in, no OS sandbox)**
   - *Protects:* Nothing at runtime for opted-in checks; only prevents *accidental* uncontained local execution by refusing `mode: "local"` until the user explicitly opts in via project trust/consent.
   - *Breaks / User cost:* Breaks no check tools (browsers, containers, caches, network all work when opted in), but AI-written check code still runs with full user privileges.
   - *Size:* Small (1–2 Tasks).

### Recommendation

**Choose Option 1** (`sandbox-exec` on macOS + `bwrap` on Linux, failing closed when unavailable). Both platforms are version 1 targets, and llmtool already has working, probed implementations of both mechanisms in [write_boundary.py](../../tools/llmtool/llmtool/developer_routes/write_boundary.py) and [remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py). Option 1 gives real containment by default while keeping `"mode": "local"` usable out of the box, and leaves `"mode": "github"` / `"mode": "remote"` as the escape hatch for heavier checks (browsers, containers).

### Work breakdown for Option 1 (1 Task per piece)

1. **Task 1 — macOS check boundary:** Add a check-mode boundary (adapting `SandboxExecBoundary` in [write_boundary.py](../../tools/llmtool/llmtool/developer_routes/write_boundary.py)) that allows `(subpath <tree>)` and `(subpath <home>)`/`(subpath <tmp>)` instead of `.git`-checked `literal` `write_paths`, denies reads to `.ssh`, `.config/llmtool`, `.config/gh-ai`, and AI config dirs, and verifies the profile via live probes.
2. **Task 2 — Linux `bwrap` check boundary:** Extract/adapt the `bwrap` plan and `_sandbox_probe` pattern from [remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py) for local check directories (`tree` rw, `SANDBOX_SYSTEM_PATHS` ro, `--tmpfs /tmp`, `--unshare-user/pid/ipc/uts/cgroup`, optional `--unshare-net`), failing closed if `/usr/bin/bwrap` or user namespaces are unavailable.
3. **Task 3 — Wire into `selfdev_local_check.py`:** Integrate the platform check boundary into [selfdev_local_check.py](../../tools/llmtool/llmtool/selfdev_local_check.py) (`_run_in_copy`) and [local_check_runner.py](../../tools/llmtool/llmtool/local_check_runner.py) (`run_local_check`), returning a fixed refusal code when containment cannot be prepared or verified.
4. **Task 4 — Per-project exception schema & consent:** Add optional per-project/per-check containment exception fields (e.g., network or cache allowance, if needed) to [project_trust_schema.py](../../tools/llmtool/llmtool/project_trust_schema.py) and `project_settings_update.py` so users can relax containment per project with automatic consent lapse and re-confirmation.
