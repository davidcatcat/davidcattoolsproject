# Design Note: AGY `run_command` PTY Creation Failure (Issue 4691)

- **Issue:** #4691
- **Triggering Task:** AGY repair Task `fb10943a` (2026-12-20), which returned `BLOCKED` because `run_command` failed with `failed to create PTY: operation not permitted`.
- **Policy Context:** Owner decision 2 of 2026-12-12 on issue #4139 allows Developers to run commands in their own work area. Claude and `gw-agent` can run commands; AGY cannot.
- **Baseline:** `main` at `5766e3c0` (`source_sha` `5766e3c094bbf4f85caea43a5b10206fe1c07e48`).

---

## 1. Trace of Both Sandbox Layers

On macOS, an AGY Developer run is wrapped by two distinct sandbox layers. Below is what the read code (`tools/llmtool/llmtool/developer_routes/base.py`, `tools/llmtool/llmtool/developer_routes/agy.py`, and `tools/llmtool/llmtool/developer_routes/write_boundary.py`) establishes for each layer, and what remains `UNKNOWN`.

### Layer 1 (Outer): llmtool macOS Write Boundary (`SandboxExecBoundary`)

1. In `tools/llmtool/llmtool/developer_routes/base.py` `run_route`, the runner obtains the boundary via `route.configure_boundary(boundary)`. `AgyRoute` does not override `DeveloperRoute.configure_boundary`, so it uses the unmodified boundary passed into `run_route`.
2. In `tools/llmtool/llmtool/developer_routes/write_boundary.py` `for_platform`, when `sys.platform == 'darwin'`, llmtool constructs a `SandboxExecBoundary`.
3. `base.py` `run_route` calls `boundary.prepare` and `boundary.verify`, then builds `argv = list(prefix) + route.build_argv(value['executable'], value)` and executes it via `_default_runner` (`subprocess.Popen` with `stdin=subprocess.DEVNULL`, `stdout=subprocess.PIPE`, `stderr=subprocess.PIPE`, `start_new_session=True`).
4. `write_boundary.py` `SandboxExecBoundary.prepare` calls `SandboxExecBoundary._profile` and returns `['/usr/bin/sandbox-exec', '-p', profile]`.
5. `SandboxExecBoundary._profile` emits the following Seatbelt (SBPL) rules:
   - `(version 1)`
   - `(deny default)`
   - `(allow process*)`
   - `(allow sysctl-read)`
   - `(allow mach*)`
   - `(allow ipc*)`
   - `(allow signal)`
   - `(allow network*)`
   - `(allow file-read*)` (optionally narrowed by `(deny file-read* ...)` when `read_policy` is set)
   - `(deny file-write*)`
   - `(allow file-write* (literal ...))` for authorized `write_paths`, `(allow file-write* (subpath ...))` for `state_paths` (including `private_tmp`), optional temporary-file regexes for `gw-agent` or `claude`, and `(allow file-write* (literal "/dev/null"))` and `(allow file-write* (literal "/dev/tty"))`.

**PTY creation impact of Layer 1:**
Creating a PTY on macOS requires opening `/dev/ptmx` for read and write, performing `ioctl` calls on it, and opening the matching `/dev/ttys` slave device. Because `SandboxExecBoundary._profile` starts with `(deny default)` and `(deny file-write*)`, and grants **no** `pseudo-tty` operation, **no** `file-ioctl` operation, and **no** `file-write*` access to `/dev/ptmx` or `/dev/ttys*` (only `/dev/null` and `/dev/tty`), **Layer 1 (`SandboxExecBoundary._profile`) definitely can refuse PTY creation with `operation not permitted` (`EPERM`)**.

### Layer 2 (Inner): AGY CLI `--sandbox` Flag

1. In `tools/llmtool/llmtool/developer_routes/agy.py` `AgyRoute.build_argv`, llmtool unconditionally passes `'--sandbox'` to the AGY CLI executable:
   `[executable, '-p', request['prompt'], '--model', request['model'], '--effort', request['effort'], '--sandbox', '--output-format', 'json', '--print-timeout', '0', '--log-file', str(request['log_path'])]`.
2. `AgyRoute.build_env` passes a restricted environment (`PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `AGY_HOME`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `TMPDIR`, and GitHub identity variables from `github_identity.ai_github_env`).

**PTY creation impact of Layer 2:** `UNKNOWN`.
The read code only shows that `AgyRoute.build_argv` passes `--sandbox` as a CLI flag. It does not contain the AGY CLI implementation or its internal sandbox profile. Whether AGY's `--sandbox` itself denies `pseudo-tty`, `file-ioctl`, `/dev/ptmx`, or `/dev/ttys*` when running `run_command` is `UNKNOWN` from the read code.

---

## 2. AGY CLI `--sandbox` Facts vs. `UNKNOWN`

### Facts Shown by the Read Code
- `agy.py` `AgyRoute.build_argv` always includes `'--sandbox'` in `argv` for every AGY run; there is no config flag or request parameter in `AgyRoute` to toggle or parameterize it.
- `agy.py` `AgyRoute.validate_request` and `AgyRoute.build_env` do not pass `write_paths` or Seatbelt profile arguments to `--sandbox`.
- `base.py` `run_route` runs the AGY CLI process inside `SandboxExecBoundary`'s `sandbox-exec -p <profile>` wrapper, so `--sandbox` executes as an inner layer beneath `SandboxExecBoundary`.

### What Is `UNKNOWN` About `--sandbox`
- What OS/Seatbelt or tool-level restrictions the AGY CLI's `--sandbox` flag enforces on macOS.
- Whether `--sandbox` blocks `pseudo-tty`, `file-ioctl`, `/dev/ptmx`, or `/dev/ttys*` when `run_command` allocates a PTY.
- Whether `--sandbox` can nest cleanly inside `sandbox-exec` on macOS or how it interacts with `SandboxExecBoundary`.
- What additional protections `--sandbox` provides (for example, on `network*`, `file-read*`, or subprocess execution) that `SandboxExecBoundary._profile` does not enforce.

---

## 3. Read-Only Real-Mac Probe to Tell the Two Layers Apart

Before changing any code, the PM (with Owner approval) can run a two-part read-only probe on the real Mac without running any test suite or modifying any repository or worktree files:

1. **Part A — Test Layer 1 (`SandboxExecBoundary._profile`) alone:**
   Generate the exact `SandboxExecBoundary._profile` string (using `SandboxExecBoundary._profile` with an empty `write_paths` list and a temporary `state_paths` directory, or the profile from a dry `SandboxExecBoundary.prepare` call) and run a read-only Python `pty.openpty()` check directly under `sandbox-exec` with `stdin` closed/null:
   ```sh
   sandbox-exec -p "$PROFILE" /usr/bin/python3 -I -B -c 'import os, pty; m, s = pty.openpty(); os.close(m); os.close(s); print("PTY_OK")' </dev/null
   ```
   - **Expected outcome:** Fails with `PermissionError: [Errno 1] Operation not permitted`, confirming Layer 1 blocks PTY creation.

2. **Part B — Test Layer 2 (AGY `--sandbox`) alone:**
   Invoke the AGY CLI *without* `sandbox-exec` (outside `SandboxExecBoundary`), passing `--sandbox` and a read-only prompt that asks AGY to execute a no-op read-only command via `run_command` (for example, `pwd` or `true`), using a throwaway `/tmp` log file and no writes to any repository:
   ```sh
   "$AGY_EXECUTABLE" -p "Run the read-only command 'true' using run_command and report whether it succeeded or failed." --model "$MODEL" --effort low --sandbox --output-format json --print-timeout 0 --log-file /tmp/agy-pty-probe.log </dev/null
   ```
   - **Interpretation:**
     - If Part A fails and Part B **succeeds**, then Layer 1 (`SandboxExecBoundary._profile`) is the sole blocker and Layer 2 (`--sandbox`) allows PTY creation.
     - If Part A fails and Part B **also fails** with `failed to create PTY: operation not permitted`, then Layer 2 (`--sandbox`) independently blocks PTY creation as well.

---

## 4. Options, Cost, and Security Effect

### Option (1): Narrow PTY Allowance in `SandboxExecBoundary` for the AGY Route Only

Add an opt-in `allow_pty` setting to `SandboxExecBoundary` (default `False`), enabled only by `AgyRoute.configure_boundary`. When `allow_pty=True`, `SandboxExecBoundary._profile` adds only the minimal PTY rules:
- `(allow pseudo-tty)`
- `(allow file-write* (literal "/dev/ptmx"))`
- `(allow file-ioctl (literal "/dev/ptmx"))` (and `file-ioctl` on `/dev/ttys*` only if required by macOS Seatbelt)

**Keeping writes to other sessions' `/dev/ttys` devices out:**
On macOS, `/dev/ttysN` slave device numbers are assigned dynamically by the kernel when `/dev/ptmx` is opened, so a static SBPL profile generated before process launch cannot name the exact `/dev/ttysN` path in advance.
- Ideally, `(allow pseudo-tty)` in macOS Seatbelt permits the process to open and use its own newly allocated slave `/dev/ttysN` without a broad `(allow file-write* (regex #"^/dev/ttys[0-9]+$"))` rule (whether Seatbelt behaves this way is `UNKNOWN` until verified on the real Mac).
- If Seatbelt instead requires an explicit `file-write*` rule on `/dev/ttys*`, a static profile cannot prevent writes to other active `/dev/ttys*` sessions (which could allow writing output or terminal control sequences to another user/Owner terminal). In that case, either the allowance must not be granted statically or PTY allocation would have to happen in a controlled wrapper rather than via a wildcard `/dev/ttys*` write rule.

- **Cost:** Low-to-moderate implementation cost (changes in `write_boundary.py` and `agy.py`, unit tests, and a real-Mac acceptance probe). Zero ongoing token/quota cost.
- **Security effect:** Preserves `SandboxExecBoundary` file-write confinement (`write_paths`, `.git`, `state_paths`) and `read_policy`, and keeps all other routes (`claude`, `opencode`, `gw-agent`) untouched. Security impact is minimal if `(allow pseudo-tty)` + `/dev/ptmx` suffices without a `/dev/ttys*` write wildcard; if a `/dev/ttys*` write wildcard were required, it would expose other sessions' TTYs. Note that if the Part B probe shows AGY `--sandbox` also blocks PTYs, Option (1) alone will not unblock `run_command`.

### Option (2): Launch AGY Without `--sandbox` While `SandboxExecBoundary` Stays

Remove `'--sandbox'` from `AgyRoute.build_argv` in `agy.py`, leaving `SandboxExecBoundary` (and `base.py` `run_route` post-run snapshot/diff checks) as the only sandbox.

- **Cost:** Very low code cost (removing one flag in `agy.py` `AgyRoute.build_argv` and updating tests). However, because Layer 1 (`SandboxExecBoundary._profile`) definitely blocks PTY creation, **Option (2) alone will not fix `run_command`** unless combined with Option (1) or a non-PTY command runner.
- **Security effect:** Removes AGY's inner `--sandbox` defense-in-depth layer. Because what `--sandbox` restricts is `UNKNOWN` from the read code (and `SandboxExecBoundary._profile` currently allows `network*` and `file-read*`), removing it may widen network, read, or subprocess capabilities inside the AGY process.

### Option (3): No Change; Tell AGY Runs They Have No Command Tool

Leave both `AgyRoute.build_argv` (`--sandbox`) and `SandboxExecBoundary._profile` unchanged, and configure/instruct AGY tasks as having no command tool (relying on file edits only, with the PM/workflow running commands and tests).

- **Cost:** Zero code change in `developer_routes/`. Higher operational/token cost when AGY cannot run local read-only commands or when tasks mistakenly expect `run_command` to work.
- **Security effect:** Strongest / unchanged posture: no new Seatbelt allowances (`pseudo-tty`, `file-ioctl`, `/dev/ptmx`, `/dev/ttys*`) and AGY's `--sandbox` stays enabled.

---

## 5. Recommendation and Next-Step Plan

### Recommendation
1. **Run the Section 3 read-only real-Mac probe first (with Owner approval)** to settle the two `UNKNOWN`s: (a) whether AGY `--sandbox` independently blocks PTYs, and (b) whether macOS Seatbelt `(allow pseudo-tty)` + `/dev/ptmx` works without a wildcard `/dev/ttys*` write rule.
2. **Recommend Option (1)** (narrow PTY allowance in `SandboxExecBoundary` for `AgyRoute` only) **if** the probe confirms that AGY `--sandbox` allows PTYs and that Seatbelt does not require a wildcard `file-write*` rule on `/dev/ttys*`.
   - **Why:** Option (1) directly fixes the missing PTY permissions in `SandboxExecBoundary._profile`, preserves `write_paths`/`.git` confinement and AGY's `--sandbox` defense-in-depth, and fulfills Owner decision 2 of 2026-12-12 on issue #4139. Option (2) alone does not unblock PTYs and weakens defense-in-depth.
3. **Fall back to Option (3)** if the probe shows either that Seatbelt requires an unsafe wildcard `/dev/ttys*` write rule or that AGY `--sandbox` also blocks PTY creation (so Option (1) alone cannot unblock it without dropping `--sandbox`).

### What a Later Code Piece and Its Tests Would Change (for Option (1))

- **`tools/llmtool/llmtool/developer_routes/write_boundary.py`:**
  - `SandboxExecBoundary.__init__`: add `allow_pty=False` (validated as `bool`, default `False`).
  - `SandboxExecBoundary.with_gw_agent_tmp`: keep `allow_pty=False` when constructing the `gw-agent` copy.
  - `SandboxExecBoundary._profile`: accept `allow_pty=False`; when `True`, emit `(allow pseudo-tty)`, `(allow file-write* (literal "/dev/ptmx"))`, and `(allow file-ioctl (literal "/dev/ptmx"))` (plus only the minimal probed rule if Seatbelt requires `file-ioctl` on `/dev/ttys*`).
  - `SandboxExecBoundary.prepare`: pass `self.allow_pty` to `SandboxExecBoundary._profile` so `policy_sha256` includes it.
  - `SandboxExecBoundary.verify`: when `self.allow_pty` is `True`, run a `pty.openpty()` probe alongside the existing `write_paths`, `.git`, `/dev/null`, and `read_policy` probes.
- **`tools/llmtool/llmtool/developer_routes/agy.py`:**
  - `AgyRoute.configure_boundary`: override `DeveloperRoute.configure_boundary` to return a `SandboxExecBoundary` with `allow_pty=True` (preserving `executable`, `denied_dirs`, `tmpdir`, `own_read_dirs`, `protected_read_dirs`, and `common_dir`) when given a `SandboxExecBoundary`, and return other boundary types (such as `UnsupportedBoundary`) unchanged.
- **Tests (in the `developer_routes` test suite):**
  - Unit test `SandboxExecBoundary._profile` and `SandboxExecBoundary.prepare` with `allow_pty=False` vs. `allow_pty=True` (verifying rule presence/absence and distinct `policy_sha256`).
  - Unit test `SandboxExecBoundary.verify` with a fake runner when `allow_pty=True` (verifying the PTY probe is executed and affects `verified`).
  - Unit test `AgyRoute.configure_boundary` (verifying `allow_pty=True` on `SandboxExecBoundary` without mutating the input instance, and pass-through for `UnsupportedBoundary`).
  - Real-Mac acceptance run (per `write_boundary.py` docstring) confirming `SandboxExecBoundary.verify` passes with `allow_pty=True` and AGY `run_command` succeeds in a D6 worktree.

---

## 6. Probe result and ruling

The Section 3 read-only probe ran on the real Mac on 2026-12-21, on `main` at `1b5948da`.

### Part A — `SandboxExecBoundary._profile` under `sandbox-exec`

The Python `pty.openpty()` check ran directly under `sandbox-exec` with `stdin` closed/null, against the real profile from `tools/llmtool/llmtool/developer_routes/write_boundary.py` `SandboxExecBoundary._profile`:

| Profile variant | Result |
| --- | --- |
| No sandbox | Opened a PTY. |
| Base `SandboxExecBoundary._profile` | Failed with `OSError: out of pty devices`. |
| Base profile + the three Option (1) rules (`(allow pseudo-tty)`, `(allow file-write* (literal "/dev/ptmx"))`, `(allow file-ioctl (literal "/dev/ptmx"))`) | Failed the same way: `OSError: out of pty devices`. |
| Base profile + the three Option (1) rules + a `/dev/ttys*` write wildcard | Opened a PTY. |

The Python start check passed under every profile variant.

### Part B — AGY `--sandbox` outside `sandbox-exec`

Inconclusive. AGY stopped with status `ERROR` before any `run_command`, and its log said the auth mode was unspecified, so the probe never observed AGY's own sandbox open or refuse a PTY.

### Ruling: Option (3)

Option (1) works only with a `/dev/ttys*` write wildcard, which Section 4 says would expose other sessions' terminals. Part B cannot change that outcome, because if AGY's own sandbox also blocked PTYs, Option (1) would not be enough either. Ruling: **Option (3)** — no change; AGY runs are told they have no command tool (file edits only, with the PM/workflow running commands and tests). A controlled wrapper that allocates the PTY outside the sandbox stays a possible later design and is not part of this ruling.
