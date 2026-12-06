"""Build a Developer route runner that executes the provider CLI over SSH."""

from __future__ import annotations

import base64
import json
import math
import re
import subprocess
from typing import Any, Callable, Mapping, Sequence

from .developer_routes.base import MAX_STDERR_BYTES, MAX_STDOUT_BYTES, RouteError

REMOTE_TARGET_INVALID = 'REMOTE_TARGET_INVALID'
REMOTE_RUN_INVALID = 'REMOTE_RUN_INVALID'
REMOTE_CONNECTION_FAILED = 'REMOTE_CONNECTION_FAILED'
REMOTE_CONNECTION_LOST = 'REMOTE_CONNECTION_LOST'
REMOTE_OUTPUT_TOO_LARGE = 'REMOTE_OUTPUT_TOO_LARGE'

FIXED_HOST_ENV_NAMES = (
    'PATH',
    'HOME',
    'USER',
    'LOGNAME',
    'LANG',
    'LC_ALL',
    'LC_CTYPE',
    'TMPDIR',
    'SSL_CERT_FILE',
    'SSL_CERT_DIR',
    'NODE_EXTRA_CA_CERTS',
)

_HOST_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9.-]{0,251}[A-Za-z0-9]?\Z')
_USER_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_-]{0,31}\Z')
_ABS_POSIX_PATH_RE = re.compile(r'/[A-Za-z0-9._/-]{1,1023}\Z')
_STARTED_HEADER = b'LLMTOOL_RUN_V1:STARTED\n'

_REMOTE_SCRIPT_TEMPLATE = r'''import base64, json, os, select, selectors, signal, subprocess, sys, time

FIXED_ENV_NAMES = (
    'PATH', 'HOME', 'USER', 'LOGNAME', 'LANG', 'LC_ALL', 'LC_CTYPE',
    'TMPDIR', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'NODE_EXTRA_CA_CERTS',
)


def _write_frame(data):
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def _stdout_closed(poller):
    if poller is None:
        return False
    for _fd, revents in poller.poll(0):
        if revents & (select.POLLERR | select.POLLHUP | select.POLLNVAL):
            return True
    return False


def _handle_term_signal(signum, _frame):
    raise SystemExit(128 + signum)


def _kill_process_group(proc, timeout):
    pgid = proc.pid
    term_wait = min(0.1, timeout * 0.05)
    kill_wait = min(0.5, timeout * 0.1)
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        pass
    try:
        proc.wait(timeout=term_wait)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass
    try:
        proc.wait(timeout=kill_wait)
        return True
    except subprocess.TimeoutExpired:
        return False


def _main():
    payload = json.loads(base64.b64decode('__PAYLOAD_B64__').decode('utf-8'))
    executable = payload['executable']
    remote_dir = payload['dir']
    args = payload['args']
    timeout = payload['timeout']
    max_stdout = payload['max_stdout_bytes']
    max_stderr = payload['max_stderr_bytes']

    _write_frame(b'LLMTOOL_RUN_V1:STARTED\n')

    if os.geteuid() == 0 or os.getuid() == 0:
        msg = b'refusing to run as uid 0\n'[:max_stderr]
        _write_frame(f'E {len(msg)}\n'.encode('ascii') + msg)
        _write_frame(b'X 126\n')
        return 0

    host_env = {name: os.environ[name] for name in FIXED_ENV_NAMES if name in os.environ}
    try:
        proc = subprocess.Popen(
            [executable, *args],
            cwd=remote_dir,
            env=host_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            close_fds=True,
            start_new_session=True,
        )
    except OSError as exc:
        msg = f'{type(exc).__name__}: {exc}\n'.encode('utf-8', 'replace')[:max_stderr]
        _write_frame(f'E {len(msg)}\n'.encode('ascii') + msg)
        _write_frame(b'X 127\n')
        return 0

    deadline = time.monotonic() + timeout
    out_total = 0
    err_total = 0
    selector = selectors.DefaultSelector()
    poller = None
    if hasattr(select, 'poll'):
        poller = select.poll()
        poller.register(sys.stdout.fileno(), 0)
    for sig_name in ('SIGTERM', 'SIGHUP'):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            signal.signal(sig, _handle_term_signal)
    completed = False
    try:
        for stream, tag in ((proc.stdout, b'O'), (proc.stderr, b'E')):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, tag)
        while selector.get_map():
            if _stdout_closed(poller):
                return 1
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _kill_process_group(proc, timeout)
                _write_frame(b'T\n')
                completed = True
                return 0
            for key, _ in selector.select(min(remaining, 0.1)):
                chunk = os.read(key.fileobj.fileno(), 8192)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                if key.data == b'O':
                    out_total += len(chunk)
                    if out_total > max_stdout:
                        _kill_process_group(proc, timeout)
                        _write_frame(b'L stdout\n')
                        completed = True
                        return 0
                else:
                    err_total += len(chunk)
                    if err_total > max_stderr:
                        _kill_process_group(proc, timeout)
                        _write_frame(b'L stderr\n')
                        completed = True
                        return 0
                _write_frame(key.data + f' {len(chunk)}\n'.encode('ascii') + chunk)
        while True:
            if _stdout_closed(poller):
                return 1
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _kill_process_group(proc, timeout)
                _write_frame(b'T\n')
                completed = True
                return 0
            try:
                code = proc.wait(timeout=min(remaining, 0.1))
                break
            except subprocess.TimeoutExpired:
                continue
        _write_frame(f'X {code}\n'.encode('ascii'))
        completed = True
        return 0
    except (BrokenPipeError, OSError):
        return 1
    finally:
        if not completed:
            _kill_process_group(proc, timeout)
        selector.close()
        proc.stdout.close()
        proc.stderr.close()


if __name__ == '__main__':
    raise SystemExit(_main())
'''


def _has_control_or_dot_segment(value: str) -> bool:
    if any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in value):
        return True
    parts = value.split('/')
    return any(part in ('.', '..') for part in parts)


def _validate_host(host: Any) -> str:
    if (type(host) is not str or not host or '..' in host or
            host.startswith('-') or host.startswith('.') or host.endswith('.') or
            _HOST_RE.fullmatch(host) is None):
        raise RouteError(REMOTE_TARGET_INVALID)
    return host


def _validate_user(user: Any) -> str:
    if type(user) is not str or _USER_RE.fullmatch(user) is None or user.lower() == 'root':
        raise RouteError(REMOTE_TARGET_INVALID)
    return user


def _validate_remote_path(path: Any, *, allow_slash_only: bool) -> str:
    if type(path) is not str or not path:
        raise RouteError(REMOTE_TARGET_INVALID)
    if path == '/' and allow_slash_only:
        return path
    if (not allow_slash_only and path.endswith('/')) or _ABS_POSIX_PATH_RE.fullmatch(path) is None:
        raise RouteError(REMOTE_TARGET_INVALID)
    if _has_control_or_dot_segment(path):
        raise RouteError(REMOTE_TARGET_INVALID)
    return path


def _validate_port(port: Any) -> int | None:
    if port is None:
        return None
    if type(port) is not int or not 1 <= port <= 65535:
        raise RouteError(REMOTE_TARGET_INVALID)
    return port


def _validate_byte_bound(value: Any) -> int:
    if type(value) is not int or value < 1:
        raise RouteError(REMOTE_TARGET_INVALID)
    return value


def _validate_timeout(timeout: Any) -> int | float:
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise RouteError(REMOTE_RUN_INVALID)
    return timeout


def _ssh_transport(argv: Sequence[str], script: str, timeout: int | float) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        list(argv),
        input=script.encode('utf-8'),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        shell=False,
        check=False,
    )


def _parse_framed_output(
    raw: bytes,
    *,
    max_stdout_bytes: int,
    max_stderr_bytes: int,
) -> tuple[int, bytes, bytes]:
    if not raw.startswith(_STARTED_HEADER):
        raise RouteError(REMOTE_CONNECTION_FAILED, facts={'result_known': False})

    pos = len(_STARTED_HEADER)
    total_len = len(raw)
    out_buf = bytearray()
    err_buf = bytearray()

    while pos < total_len:
        nl = raw.find(b'\n', pos)
        if nl == -1:
            raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})
        header = raw[pos:nl]
        pos = nl + 1

        if header == b'T':
            raise TimeoutError('remote process timed out')
        if header in (b'L stdout', b'L stderr'):
            raise RouteError(REMOTE_OUTPUT_TOO_LARGE, facts={'result_known': False})
        if header.startswith(b'X '):
            if pos != total_len:
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})
            try:
                exit_code = int(header[2:].decode('ascii'))
            except (UnicodeError, ValueError):
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False}) from None
            return exit_code, bytes(out_buf), bytes(err_buf)

        if header.startswith(b'O ') or header.startswith(b'E '):
            tag = header[:1]
            try:
                chunk_len = int(header[2:].decode('ascii'))
            except (UnicodeError, ValueError):
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False}) from None
            if chunk_len < 0 or pos + chunk_len > total_len:
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})
            chunk = raw[pos:pos + chunk_len]
            pos += chunk_len
            if tag == b'O':
                if len(out_buf) + chunk_len > max_stdout_bytes:
                    raise RouteError(REMOTE_OUTPUT_TOO_LARGE, facts={'result_known': False})
                out_buf.extend(chunk)
            else:
                if len(err_buf) + chunk_len > max_stderr_bytes:
                    raise RouteError(REMOTE_OUTPUT_TOO_LARGE, facts={'result_known': False})
                err_buf.extend(chunk)
            continue

        raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})

    raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})


def build_remote_runner(
    *,
    host: str,
    user: str,
    remote_executable: str,
    remote_dir: str,
    port: int | None = None,
    max_stdout_bytes: int = MAX_STDOUT_BYTES,
    max_stderr_bytes: int = MAX_STDERR_BYTES,
    transport: Callable[[Sequence[str], str, int | float], Any] | None = None,
) -> Callable[[Sequence[str], Any, Mapping[str, str] | None, int | float], tuple[int, bytes, bytes]]:
    """Return a runner for ``run_route`` that executes the command on a remote host via SSH."""
    valid_host = _validate_host(host)
    valid_user = _validate_user(user)
    valid_executable = _validate_remote_path(remote_executable, allow_slash_only=False)
    valid_dir = _validate_remote_path(remote_dir, allow_slash_only=True)
    valid_port = _validate_port(port)
    valid_max_stdout = _validate_byte_bound(max_stdout_bytes)
    valid_max_stderr = _validate_byte_bound(max_stderr_bytes)
    if transport is not None and not callable(transport):
        raise RouteError(REMOTE_TARGET_INVALID)
    execute_transport = transport if transport is not None else _ssh_transport

    ssh_argv: list[str] = ['ssh', '-o', 'BatchMode=yes']
    if valid_port is not None:
        ssh_argv.extend(['-p', str(valid_port)])
    ssh_argv.extend([f'{valid_user}@{valid_host}', 'python3', '-'])

    def runner(
        argv: Sequence[str],
        cwd: Any,
        env: Mapping[str, str] | None,
        timeout: int | float,
    ) -> tuple[int, bytes, bytes]:
        del cwd, env
        runner.last_cleanup_status = 'UNKNOWN'
        if type(argv) not in (list, tuple) or not argv or any(type(item) is not str for item in argv):
            raise RouteError(REMOTE_RUN_INVALID)
        valid_timeout = _validate_timeout(timeout)

        payload = {
            'executable': valid_executable,
            'dir': valid_dir,
            'args': list(argv[1:]),
            'timeout': valid_timeout,
            'max_stdout_bytes': valid_max_stdout,
            'max_stderr_bytes': valid_max_stderr,
        }
        encoded_payload = base64.b64encode(
            json.dumps(payload, ensure_ascii=True, separators=(',', ':')).encode('ascii')
        ).decode('ascii')
        script = _REMOTE_SCRIPT_TEMPLATE.replace('__PAYLOAD_B64__', encoded_payload, 1)

        transport_timeout = valid_timeout * 2
        try:
            result = execute_transport(tuple(ssh_argv), script, transport_timeout)
        except (subprocess.TimeoutExpired, TimeoutError) as exc:
            partial_stdout = getattr(exc, 'stdout', None)
            if type(partial_stdout) is bytes and partial_stdout.startswith(_STARTED_HEADER):
                try:
                    _parse_framed_output(
                        partial_stdout,
                        max_stdout_bytes=valid_max_stdout,
                        max_stderr_bytes=valid_max_stderr,
                    )
                except TimeoutError:
                    runner.last_cleanup_status = 'CONFIRMED'
                    raise TimeoutError('remote runner timed out') from None
                except RouteError:
                    pass
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False}) from None
            raise RouteError(REMOTE_CONNECTION_FAILED, facts={'result_known': False}) from None
        except (OSError, ConnectionError):
            raise RouteError(REMOTE_CONNECTION_FAILED, facts={'result_known': False}) from None

        raw_stdout = getattr(result, 'stdout', None)
        if type(raw_stdout) is not bytes:
            raise RouteError(REMOTE_CONNECTION_FAILED, facts={'result_known': False})

        try:
            exit_code, stdout_bytes, stderr_bytes = _parse_framed_output(
                raw_stdout,
                max_stdout_bytes=valid_max_stdout,
                max_stderr_bytes=valid_max_stderr,
            )
        except TimeoutError:
            runner.last_cleanup_status = 'CONFIRMED'
            raise
        runner.last_cleanup_status = 'CONFIRMED'
        return exit_code, stdout_bytes, stderr_bytes

    runner.last_cleanup_status = 'UNKNOWN'
    return runner
