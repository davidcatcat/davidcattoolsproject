#!/usr/bin/env python3
"""Run selected llmtool unittest modules and write a remote-test receipt.json."""

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_MODULE = re.compile(r"test_[a-z0-9_]{1,80}\Z")
_POLICY_PATH = Path(__file__).resolve().parents[1] / "policy.json"
_MODULE_TIMEOUT = 180  # for a policy without the key
_TOTAL_TIMEOUT = 540  # for a policy without the key
_WORK_RESERVE_SECONDS = 60  # for a policy without the key
_REMOTE_LIMIT = 32768
_FAILURE_EXCERPT_LIMIT = 4096
_FAILURE_EXCERPT_LINES = 40
_MAX_LOG_BYTES = 20_000_000
_RECEIPT_FIELDS = frozenset((
    "result", "exit_code", "source_sha", "tree", "fetch_head", "modules",
    "identity", "started_at", "ended_at", "elapsed_s", "ran_total", "final",
    "failures", "log_bytes", "log_sha256", "remote_log_path",
))
CHECKOUT_REASON = "CHECKOUT_INVALID"
_CHECKOUT_REASON = CHECKOUT_REASON
LAUNCH_REASON = "LAUNCH_FAILED"
_LAUNCH_REASON = LAUNCH_REASON
LAUNCH_FAILED = LAUNCH_REASON
LAUNCH_ERROR = LAUNCH_REASON
SENSITIVE = re.compile(
    r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|(?:(?<![A-Za-z0-9_])(?:AKIA|ASIA)[A-Z0-9]{16}\b|(?<!(?-i:[A-Za-z0-9_]))(?:AKIA|ASIA)[A-Z0-9]{16}(?=(?-i:[^\W\x00-\x7f])))|\bsk-[A-Za-z0-9_-]{12,}|\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}|\bxox[abprs]-[A-Za-z0-9-]{20,}|\b(?:bearer|basic)\s+\S+|\b[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@|\b[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b|[\"']?\b(?:api[_-]?key|password|passwd|token|secret|access[_-]?token|client[_-]?secret|aws_secret_access_key)[\"']?\s*[:=]",
    re.I,
)


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def screen_line(line):
    return SENSITIVE.search(line) is not None


def final_line(lines):
    return next(
        (
            line for line in reversed(lines)
            if line.endswith("OK") or line.startswith("FAILED (") or
            re.fullmatch(
                r"OK(?: \((?:skipped=\d+|expected failures=\d+)(?:, (?:skipped=\d+|expected failures=\d+))*\))?",
                line,
            ) or
            line.endswith("FAILED") or line.startswith("ERROR")
        ),
        "NO_FINAL",
    )


def passing_final(line):
    return line.endswith("OK") or re.fullmatch(r"OK \(skipped=[1-9][0-9]{0,5}\)", line) is not None


_LAST_RAN = re.compile(r"^Ran (\d+) tests? in ")
_SKIPPED_COUNT = re.compile(r"skipped=(\d+)")


def module_result(module, test_output, final):
    """One module_results entry per #2119 design section 3.

    ran comes from the last line matching 'Ran N tests in ', so earlier nested output
    does not count; it is 0 when there is no such line. skipped comes from
    'skipped=N' in final, or is 0. final is returned unchanged.
    """
    if isinstance(test_output, bytes):
        test_output = test_output.decode("utf8", "replace")
    ran = 0
    for line in test_output.splitlines():
        match = _LAST_RAN.match(line.strip())
        if match:
            ran = int(match.group(1))
    found = _SKIPPED_COUNT.search(final)
    skipped = int(found.group(1)) if found else 0
    return {"module": module, "ran": ran, "skipped": skipped, "final": final}


def failure_excerpt(outputs, work, home, *, screen=None):
    check_sensitive = screen_line if screen is None else screen
    if isinstance(home, str):
        homes = [home] if home else []
    elif isinstance(home, (list, tuple, set)):
        homes = [item for item in home if isinstance(item, str) and item]
    else:
        homes = []
    real_home = os.path.expanduser("~")
    if real_home and real_home != "/" and real_home not in homes:
        homes.append(real_home)
    blocks = []

    def safe_line(line):
        if work:
            line = line.replace(work, "<REMOTE_WORKDIR>")
        for item in homes:
            line = line.replace(item, "<REMOTE_HOME>")
        if not check_sensitive(line):
            return line
        if re.fullmatch(r"(?:FAIL|ERROR): [A-Za-z0-9_.-]+ \([A-Za-z0-9_.]+\)", line):
            without_test_id = re.sub(r"\([A-Za-z0-9_.]+\)", "()", line)
            if not check_sensitive(without_test_id):
                return line
        return None

    for output in outputs:
        raw_bytes = output if isinstance(output, bytes) else str(output).encode("utf-8")
        lines = raw_bytes.decode("utf8", "replace").splitlines()
        index = 0
        while index < len(lines):
            if not re.match(r"^(?:FAIL|ERROR): ", lines[index]):
                index += 1
                continue
            block = []
            header = safe_line(lines[index])
            if header is not None:
                block.append(header)
            index += 1
            if index < len(lines) and re.match(r"^(?:={10,}|-{10,})$", lines[index]):
                index += 1
            while index < len(lines) and not re.match(r"^(?:={10,}|-{10,})$", lines[index]):
                line = safe_line(lines[index])
                if line is not None:
                    block.append(line)
                index += 1
            blocks.extend(block)
    kept = []
    size = 0
    for line in blocks:
        encoded = (line + "\n").encode("utf8")
        if len(kept) >= _FAILURE_EXCERPT_LINES or size + len(encoded) > _FAILURE_EXCERPT_LIMIT:
            break
        kept.append(line)
        size += len(encoded)
    return "\n".join(kept)


def _kill_session(pid):
    if not isinstance(pid, int) or pid <= 0:
        return
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        pass


def run_module(python, src, module, timeout):
    temp_root = tempfile.mkdtemp(prefix="llmtool-remote-test-mod.")
    os.chmod(temp_root, 0o700)
    home_dir = os.path.join(temp_root, "home")
    tmp_dir = os.path.join(temp_root, "tmp")
    os.mkdir(home_dir, 0o700)
    os.mkdir(tmp_dir, 0o700)
    env = os.environ.copy()
    env.update({
        "HOME": home_dir,
        "TMPDIR": tmp_dir,
        "TEMP": tmp_dir,
        "TMP": tmp_dir,
        "GIT_OPTIONAL_LOCKS": "0",
        "PYTHONNOUSERSITE": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INPUT": "1",
    })
    argv = [python, "-m", "unittest", "discover", "-s", "tests", "-p", f"{module}.py"]
    proc = None
    timed_out = False
    stdout = b""
    stderr = b""
    try:
        try:
            proc = subprocess.Popen(
                argv,
                cwd=src,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            try:
                stdout, stderr = proc.communicate(timeout=max(0.1, float(timeout)))
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_session(proc.pid)
                stdout, stderr = proc.communicate()
        except OSError:
            return SimpleNamespace(
                returncode=1,
                stdout=b"",
                stderr=f"ERROR: {module}\n{LAUNCH_REASON}\n".encode("utf-8"),
                timed_out=False,
                home=home_dir,
            )
    finally:
        if proc is not None:
            _kill_session(proc.pid)
        shutil.rmtree(temp_root, ignore_errors=True)
    if timed_out:
        returncode = 124
    else:
        returncode = proc.returncode if proc is not None and proc.returncode is not None else 1
    return SimpleNamespace(
        returncode=returncode,
        stdout=stdout or b"",
        stderr=stderr or b"",
        timed_out=timed_out,
        home=home_dir,
    )


def run_git(cmd):
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=10,
        check=False,
    )


def _normalize_git_result(raw):
    if isinstance(raw, tuple):
        returncode = raw[0]
        stdout = raw[1] if len(raw) > 1 else b""
        stderr = raw[2] if len(raw) > 2 else b""
    else:
        returncode = getattr(raw, "returncode", 1)
        stdout = getattr(raw, "stdout", b"")
        stderr = getattr(raw, "stderr", b"")
    if isinstance(stdout, str):
        stdout = stdout.encode("utf-8")
    elif stdout is None:
        stdout = b""
    if isinstance(stderr, str):
        stderr = stderr.encode("utf-8")
    elif stderr is None:
        stderr = b""
    return returncode, stdout, stderr


def _resolve_tree(src, sha, git=None):
    git_cmd = run_git if git is None else git
    for rev in ("HEAD^{tree}", f"{sha}^{{tree}}"):
        try:
            proc = git_cmd(["git", "-C", src, "rev-parse", "--verify", rev])
            returncode, stdout, _ = _normalize_git_result(proc)
        except (OSError, subprocess.SubprocessError):
            continue
        if returncode == 0:
            candidate = stdout.decode("ascii", "replace").strip()
            if _SHA.fullmatch(candidate):
                return candidate
    return None


def _verify_checkout(src, sha, git_runner):
    try:
        head_res = git_runner(["git", "-C", src, "rev-parse", "HEAD"])
        rc_head, out_head, _ = _normalize_git_result(head_res)
        if rc_head != 0:
            return False, None
        head = out_head.decode("ascii", "replace").strip()
        if head != sha or _SHA.fullmatch(head) is None:
            return False, None

        status_res = git_runner(["git", "-C", src, "status", "--porcelain"])
        rc_status, out_status, _ = _normalize_git_result(status_res)
        if rc_status != 0 or bool(out_status.strip()):
            return False, None

        tree = _resolve_tree(src, sha, git_runner)
        if tree is None:
            return False, None
        return True, tree
    except (OSError, subprocess.SubprocessError):
        return False, None


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _parse_and_validate(argv):
    parser = _ArgumentParser(prog="remote_test_receipt.py", add_help=False)
    subparsers = parser.add_subparsers(dest="command")

    run_parser = subparsers.add_parser("run", add_help=False)
    run_parser.add_argument("--src", required=True)
    run_parser.add_argument("--python", required=True)
    run_parser.add_argument("--out", required=True)
    run_parser.add_argument("--sha", required=True)
    run_parser.add_argument("--fetch-head", dest="fetch_head", required=True)
    run_parser.add_argument("modules", nargs="+")

    mismatch_parser = subparsers.add_parser("mismatch", add_help=False)
    mismatch_parser.add_argument("--out", required=True)
    mismatch_parser.add_argument("--sha", required=True)
    mismatch_parser.add_argument("--fetch-head", dest="fetch_head", required=True)
    mismatch_parser.add_argument("modules", nargs="+")

    args = parser.parse_args(argv)
    if args.command not in ("run", "mismatch"):
        raise ValueError("missing or invalid subcommand")
    if (
        not isinstance(args.out, str) or not args.out or
        ".." in Path(args.out).parts or os.path.lexists(args.out)
    ):
        raise ValueError("invalid or existing out directory")
    if not isinstance(args.sha, str) or _SHA.fullmatch(args.sha) is None:
        raise ValueError("invalid sha")
    if (
        not args.modules or
        any(not isinstance(mod, str) or _MODULE.fullmatch(mod) is None for mod in args.modules) or
        len(set(args.modules)) != len(args.modules)
    ):
        raise ValueError("invalid modules")
    args.modules = sorted(args.modules)

    if args.command == "run":
        if (
            not isinstance(args.fetch_head, str) or
            _SHA.fullmatch(args.fetch_head) is None or
            args.fetch_head != args.sha
        ):
            raise ValueError("invalid fetch-head for run")
        if (
            not isinstance(args.src, str) or not os.path.isabs(args.src) or
            ".." in Path(args.src).parts or not os.path.isdir(args.src)
        ):
            raise ValueError("invalid src path")
        if (
            not isinstance(args.python, str) or not os.path.isabs(args.python) or
            ".." in Path(args.python).parts or not os.path.isfile(args.python)
        ):
            raise ValueError("invalid python path")
    else:
        if args.fetch_head == "none":
            args.fetch_head = None
        elif (
            not isinstance(args.fetch_head, str) or
            _SHA.fullmatch(args.fetch_head) is None or
            args.fetch_head == args.sha
        ):
            raise ValueError("invalid fetch-head for mismatch")
    return args


def _run_limits(module_count):
    """#4052: ``(module, whole run)`` seconds, by the rule of the EC2 run.

    The whole run gets the policy total, or every module's own limit plus the
    reserve when that is longer. The EC2 rule's SSH call window has no
    counterpart here, and set-up is done before this script starts. A policy
    that cannot be read or honoured raises OSError or ValueError.
    """
    policy = json.loads(_POLICY_PATH.read_text(encoding="utf-8"))
    if type(policy) is not dict:
        raise ValueError("invalid policy")
    module_limit = policy.get("remote_test_module_timeout_seconds", _MODULE_TIMEOUT)
    total = policy.get("remote_test_total_timeout_seconds", _TOTAL_TIMEOUT)
    reserve = policy.get("remote_test_work_reserve_seconds", _WORK_RESERVE_SECONDS)
    if (
        type(module_limit) is not int or type(total) is not int or
        type(reserve) is not int or reserve < 1 or
        not 1 <= module_limit <= total - reserve
    ):
        raise ValueError("invalid policy limits")
    return module_limit, max(total, module_count * module_limit + reserve)


def _normalize_run_result(raw_result):
    if isinstance(raw_result, tuple):
        returncode, stdout, stderr = raw_result[:3]
        timed_out = bool(raw_result[3]) if len(raw_result) > 3 else (returncode == 124)
        home = None
    else:
        returncode = getattr(raw_result, "returncode", 1)
        stdout = getattr(raw_result, "stdout", b"")
        stderr = getattr(raw_result, "stderr", b"")
        timed_out = bool(getattr(raw_result, "timed_out", False)) or returncode == 124
        home = getattr(raw_result, "home", None)
    if isinstance(stdout, str):
        stdout = stdout.encode("utf-8")
    elif stdout is None:
        stdout = b""
    if isinstance(stderr, str):
        stderr = stderr.encode("utf-8")
    elif stderr is None:
        stderr = b""
    return returncode, stdout, stderr, timed_out, home


def _compact(raw):
    """#4038: a zlib/base64 envelope so a full selection still fits the limit."""
    packed = zlib.compress(raw, 9)
    return json.dumps(
        {"z": base64.b64encode(packed).decode("ascii")},
        separators=(",", ":"), sort_keys=True,
    ).encode("utf-8")


def _write_receipt(out_dir, receipt):
    raw = json.dumps(receipt, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(raw) > _REMOTE_LIMIT:
        raw = _compact(raw)
    if len(raw) > _REMOTE_LIMIT:
        raise ValueError("receipt exceeds limit")
    (Path(out_dir) / "receipt.json").write_bytes(raw)


def main(argv=None, *, runner=None, clock=None, git=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    monotonic = time.monotonic if clock is None else clock
    execute_module = run_module if runner is None else runner
    git_runner = run_git if git is None else git
    try:
        args = _parse_and_validate(argv)
        if args.command == "run":
            module_timeout, total_timeout = _run_limits(len(args.modules))
        os.makedirs(args.out, mode=0o700, exist_ok=False)
    except (OSError, ValueError):
        return 40

    started = _now()
    begin = monotonic()
    uid = os.getuid()

    if args.command == "mismatch":
        ended = _now()
        elapsed = round(max(0.0, monotonic() - begin), 3)
        receipt = {
            "result": "SHA_MISMATCH",
            "exit_code": 41,
            "source_sha": args.sha,
            "tree": None,
            "fetch_head": args.fetch_head,
            "modules": args.modules,
            "identity": {"uid": uid},
            "started_at": started,
            "ended_at": ended,
            "elapsed_s": elapsed,
            "ran_total": 0,
            "final": [],
            "failures": [],
            "log_bytes": 0,
            "log_sha256": hashlib.sha256(b"").hexdigest(),
            "remote_log_path": None,
            "failure_excerpt": "",
        }
        try:
            _write_receipt(args.out, receipt)
        except (OSError, ValueError):
            return 1
        print("SHA_MISMATCH")
        return 41

    verified, tree = _verify_checkout(args.src, args.sha, git_runner)
    if not verified:
        ended = _now()
        elapsed = round(max(0.0, monotonic() - begin), 3)
        receipt = {
            "result": "FAIL",
            "exit_code": 1,
            "source_sha": args.sha,
            "tree": None,
            "fetch_head": args.fetch_head,
            "modules": args.modules,
            "identity": {"uid": uid},
            "started_at": started,
            "ended_at": ended,
            "elapsed_s": elapsed,
            "ran_total": 0,
            "final": [CHECKOUT_REASON],
            "failures": [],
            "log_bytes": 0,
            "log_sha256": hashlib.sha256(b"").hexdigest(),
            "remote_log_path": None,
            "failure_excerpt": CHECKOUT_REASON,
        }
        try:
            _write_receipt(args.out, receipt)
        except (OSError, ValueError):
            return 1
        print(CHECKOUT_REASON)
        print("FAIL")
        return 1

    deadline = begin + total_timeout
    log = b""
    result = "FAIL"
    code = 1
    finals = []
    module_results = []
    failures = []
    failed_outputs = []
    homes = []
    ran = 0
    printed_summaries = []

    for mod in args.modules:
        remaining = deadline - monotonic()
        if remaining <= 0:
            result = "TIMEOUT"
            code = 124
            failures.append(mod)
            finals.append("NO_FINAL")
            module_results.append(module_result(mod, b"", "NO_FINAL"))
            printed_summaries.append((None, "NO_FINAL"))
            break
        limit = min(module_timeout, remaining)
        launch_failed = False
        try:
            raw_res = execute_module(args.python, args.src, mod, limit)
            returncode, stdout, stderr, timed_out, mod_home = _normalize_run_result(raw_res)
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout.encode("utf-8") if isinstance(exc.stdout, str) else (exc.stdout or b"")
            stderr = exc.stderr.encode("utf-8") if isinstance(exc.stderr, str) else (exc.stderr or b"")
            returncode = 124
            timed_out = True
            mod_home = None
        except OSError:
            returncode = 1
            stdout = b""
            stderr = f"ERROR: {mod}\n{LAUNCH_REASON}\n".encode("utf-8")
            timed_out = False
            mod_home = None
            launch_failed = True

        if mod_home:
            homes.append(mod_home)
        test_output = stdout + stderr
        log += test_output
        if not launch_failed and stderr == f"ERROR: {mod}\n{LAUNCH_REASON}\n".encode("utf-8"):
            launch_failed = True
        lines = [
            x.decode("utf8", "replace").strip()
            for x in test_output.splitlines()
            if b"Ran " in x or b"OK" in x or b"FAILED" in x or b"ERROR" in x
        ]
        final = final_line(lines)[:512]
        if launch_failed:
            final = LAUNCH_REASON
        finals.append(final)
        evidence = module_result(mod, test_output, final)
        module_results.append(evidence)
        ran += evidence["ran"]
        ran_line = next(
            (
                x.decode("utf8", "replace").strip()
                for x in test_output.splitlines()
                if re.match(rb"^Ran \d+ tests?\b", x.strip())
            ),
            None,
        )
        printed_summaries.append((ran_line, final))

        if timed_out or returncode == 124:
            result = "TIMEOUT"
            code = 124
            failures.append(mod)
            failed_outputs.extend((stdout, stderr))
            break
        if returncode != 0 or not passing_final(final) or evidence["ran"] <= evidence["skipped"]:
            result = "FAIL"
            code = returncode if isinstance(returncode, int) and returncode > 0 else 1
            failures.append(mod)
            failed_outputs.extend((stdout, stderr))

    if result != "TIMEOUT" and len(failures) == 0 and ran > 0:
        result = "PASS"
        code = 0

    ended = _now()
    elapsed = round(max(0.0, monotonic() - begin), 3)
    receipt = {
        "result": result,
        "exit_code": code,
        "source_sha": args.sha,
        "tree": tree,
        "fetch_head": args.fetch_head,
        "modules": args.modules,
        "identity": {"uid": uid},
        "started_at": started,
        "ended_at": ended,
        "elapsed_s": elapsed,
        "ran_total": ran,
        "final": finals,
        "module_results": module_results,
        "failures": failures[:10],
        "log_bytes": min(len(log), _MAX_LOG_BYTES),
        "log_sha256": hashlib.sha256(log).hexdigest(),
        "remote_log_path": None,
    }
    if result != "PASS":
        receipt["failure_excerpt"] = failure_excerpt(failed_outputs, args.src, homes)

    try:
        _write_receipt(args.out, receipt)
    except (OSError, ValueError):
        return 1

    for ran_line, final in printed_summaries:
        if ran_line and not screen_line(ran_line):
            print(ran_line)
        if final and not screen_line(final):
            print(final)
    if result != "PASS" and receipt.get("failure_excerpt"):
        print(receipt["failure_excerpt"])
    print(result)
    return 0 if result == "PASS" else (code or 1)


if __name__ == "__main__":
    sys.exit(main())
