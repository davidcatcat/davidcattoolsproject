"""Bounded Codex CLI Developer invocation for one registered D6 task."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import subprocess
import tempfile
import time

from . import developer_run_stop, worker_dispatch
from .config import CODEX_DIRECT_MAX_TIMEOUT_SECONDS, codex_direct_timeout
from .errors import LLMToolError
from .providers.cli_lifecycle import CLIHostTermination, CLIProcessLifecycle

# #2281 (Owner 2026-11-19): the run ceiling is the configured Codex direct
# maximum (5 hours), the same bound config.py enforces on timeout_seconds.
MAX_WALL_CLOCK_SECONDS = CODEX_DIRECT_MAX_TIMEOUT_SECONDS
# Positive stdout_bytes value for the action record only. Neither stream
# size nor individual JSONL line size terminates a Developer run.
MAX_OUTPUT_BYTES = 1024 * 1024
MAX_STDERR_BYTES = 64 * 1024
MAX_PROMPT_BYTES = 64 * 1024
_THREAD_ID = re.compile(r'[0-9a-fA-F-]{16,64}\Z')
_EFFORT = re.compile(r'(?:minimal|low|medium|high|xhigh)\Z')
_TOOL_CALL_ITEM_TYPES = frozenset((
    'command_execution', 'tool_call', 'function_call', 'mcp_tool_call',
))
_JSON_CODE_FENCE = re.compile(r'\A```(?:json)?[ \t]*\r?\n(.*?)\r?\n?```\Z', re.DOTALL)


class DirectCodexError(LLMToolError):
    def __init__(self, code, *, attempted=False, process_exit_code=None,
                 stdout_sha256=None, elapsed_ms=None, cleanup_status='UNKNOWN',
                 native_session_id=None, usage=None, final_message=''):
        super().__init__('Codex Developer execution unavailable; details omitted')
        self.direct_codex_code = code
        self.attempted = attempted
        self.process_exit_code = process_exit_code
        self.stdout_sha256 = stdout_sha256
        self.elapsed_ms = elapsed_ms
        self.cleanup_status = cleanup_status
        self.native_session_id = native_session_id
        self.usage = usage
        self.final_message = final_message


@dataclass(frozen=True)
class DirectResult:
    status: str
    summary: str
    tests: tuple
    self_review: str
    blocked_reason: str | None
    exit_code: int
    thread_id: str
    stdout_sha256: str
    elapsed_ms: int
    cleanup_status: str
    usage: dict | None
    final_message: str = ''


class _CodexEventResult(tuple):
    """Three-value parser result with the original agent message as metadata."""

    def __new__(cls, thread_id, fields, usage, final_message):
        parsed = super().__new__(cls, (thread_id, fields, usage))
        parsed.final_message = final_message
        return parsed


def _fail(code):
    raise DirectCodexError(code)


def _invalid_final(code, final_message=''):
    raise DirectCodexError(code, final_message=final_message)


def adapter_error_code(exc, prefix='CODEX_ADAPTER_'):
    """Stable, content-free error code naming an unexpected exception.

    A D6/Git binding stop keeps its own completion code; anything else is
    named by its exception class. Messages, paths and prompt text never
    reach the code.
    """
    code = getattr(exc, 'completion_code', None)
    if type(code) is not str or not re.fullmatch(r'[A-Z0-9_]{1,48}', code):
        code = re.sub(r'(?<=[a-z0-9])(?=[A-Z])', '_', type(exc).__name__).upper()
        code = re.sub(r'[^A-Z0-9_]', '_', code) or 'EXCEPTION'
    return (prefix + code)[:64]


# Codex runs its shell commands with no inherited environment, so the command
# PATH is explicit: the registered worktree's llmtool virtualenv first (the
# ENV-2 bootstrapped interpreter the Task's tests need), then fixed system
# directories. Without it every command fails with "command not found".
_SYSTEM_COMMAND_PATH = ('/opt/homebrew/bin', '/usr/local/bin', '/usr/bin', '/bin')


def _command_path(root):
    venv_bin = Path(root) / 'tools' / 'llmtool' / '.venv' / 'bin'
    entries = list(_SYSTEM_COMMAND_PATH)
    if venv_bin.is_dir() and not venv_bin.is_symlink():
        entries.insert(0, str(venv_bin))
    return ':'.join(entries)


class _EventStream:
    """Fold stdout into bounded observations. Defer parse errors until exit."""

    def __init__(self):
        self.digest = hashlib.sha256()
        self.seen = False
        self.pending = bytearray()
        self.thread_id = None
        self.thread_invalid = False
        self.error = None
        self.final = None
        self.usage = None
        self.tool_calls = 0
        self.usage_stopped = False
        self.quota_line = b''

    def feed(self, chunk):
        # Hash every byte including delimiters. Only LF frames JSONL (#1893).
        start = 0
        while start < len(chunk):
            nl = chunk.find(b'\n', start)
            end = len(chunk) if nl < 0 else nl
            self.pending.extend(chunk[start:end])
            if nl < 0:
                break
            self.finish()
            start = nl + 1
        self.digest.update(chunk)
        self.seen = True

    def finish(self):
        """Consume an unterminated last line too, including on early exit."""
        if self.pending:
            line = bytes(self.pending)
            self.pending.clear()
            self._observe(line)
        return self

    def _observe(self, line):
        try:
            event = json.loads(line.decode('utf-8'), object_pairs_hook=_unique_keys,
                               parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        except (UnicodeError, ValueError, RecursionError) as exc:
            # The original parser decoded the entire stream before parsing.
            if isinstance(exc, UnicodeError):
                self.usage = None
                self.error = 'CODEX_EVENT_INVALID'
            self.error = self.error or 'CODEX_EVENT_INVALID'
            self.thread_invalid = self.usage_stopped = True
            self._quota_parts(line)
            return

        if b'\r' in line.rstrip(b'\r'):
            self._quota_parts(line)
        else:
            self._remember_quota(event, line)
        if type(event) is not dict:
            self.error = self.error or 'CODEX_EVENT_INVALID'
            self.thread_invalid = True
            return
        kind = event.get('type')
        if self.thread_id is None and kind != 'thread.started':
            self.error = self.error or 'CODEX_THREAD_ID_MISSING'
            self.thread_invalid = True
        if kind == 'thread.started':
            current = event.get('thread_id')
            if (type(current) is not str or not _THREAD_ID.fullmatch(current)
                    or (self.thread_id and current != self.thread_id)):
                self.error = self.error or 'CODEX_THREAD_ID_INVALID'
                self.thread_invalid = True
            else:
                self.thread_id = current
        elif kind == 'item.completed':
            item = event.get('item')
            if type(item) is dict and item.get('type') == 'agent_message':
                if type(item.get('text')) is not str:
                    self.error = self.error or 'CODEX_FINAL_MESSAGE_INVALID'
                else:
                    self.final = item['text']
        elif not self.usage_stopped and kind == 'item.started':
            item = event.get('item')
            if type(item) is dict:
                item_type = item.get('type')
                if isinstance(item_type, (dict, list)):
                    self.error = self.error or 'CODEX_ADAPTER_TYPE_ERROR'
                    self.usage_stopped = True
                    self.usage = None
                elif item_type in _TOOL_CALL_ITEM_TYPES:
                    self.tool_calls += 1
        elif not self.usage_stopped and kind == 'turn.completed':
            self._observe_usage(event.get('usage'))

    def _observe_usage(self, candidate):
        if type(candidate) is not dict:
            return
        prompt = candidate.get('input_tokens')
        completion = candidate.get('output_tokens')
        if type(prompt) is int and prompt >= 0 and type(completion) is int and completion >= 0:
            self.usage = {'prompt_tokens': prompt, 'completion_tokens': completion,
                          'total_tokens': prompt + completion}
            for source, target in (('cached_input_tokens', 'cached_prompt_tokens'),
                                   ('reasoning_output_tokens', 'reasoning_tokens')):
                value = candidate.get(source)
                if type(value) is int and value >= 0:
                    self.usage[target] = value

    def _quota_parts(self, line):
        # Reviewer quota parsing tolerates malformed neighbours, CR boundaries
        # and nonstandard JSON constants independently of strict result parsing.
        for part in line.splitlines():
            try:
                event = json.loads(part.strip().decode('utf-8'), object_pairs_hook=_unique_keys)
            except (ValueError, RecursionError):
                continue
            self._remember_quota(event, part)

    def _remember_quota(self, event, line):
        # Match _extract_codex_quota precedence. Even an invalid non-null
        # report supersedes an older one. Leave sanitization to that parser.
        if type(event) is not dict:
            return
        for obj in (event, event.get('item')):
            if type(obj) is dict:
                if 'rate_limits' in obj:
                    if obj['rate_limits'] is not None:
                        self.quota_line = line
                    return
                if obj.get('type') == 'rate_limits':
                    self.quota_line = line
                    return


def _events(raw):
    if isinstance(raw, _EventStream):
        return raw.finish()
    stream = _EventStream()
    stream.feed(raw)
    return stream.finish()


def _thread_from_events(raw):
    stream = _events(raw)
    return None if stream.thread_invalid else stream.thread_id


def _usage_from_events(raw):
    stream = _events(raw)
    if stream.usage is not None and stream.tool_calls and not stream.usage_stopped:
        return dict(stream.usage, tool_calls=stream.tool_calls)
    return stream.usage


def _result_from_events(raw):
    stream = _events(raw)
    if stream.error:
        _fail(stream.error)
    thread_id = stream.thread_id
    final = stream.final
    usage = _usage_from_events(stream)
    if thread_id is None:
        _fail('CODEX_THREAD_ID_MISSING')
    if final is None:
        _invalid_final('CODEX_FINAL_MESSAGE_MISSING')
    candidate = final
    fenced = _JSON_CODE_FENCE.fullmatch(final)
    if fenced is not None:
        candidate = fenced.group(1)
    try:
        obj = json.loads(candidate, object_pairs_hook=_unique_keys,
                         parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, TypeError, RecursionError):
        _invalid_final('CODEX_FINAL_JSON_INVALID', final)
    fields = {'status', 'summary', 'tests', 'self_review', 'blocked_reason'}
    try:
        invalid = (type(obj) is not dict or set(obj) != fields or
            obj.get('status') not in ('DONE', 'BLOCKED') or
            type(obj.get('summary')) is not str or len(obj['summary'].encode('utf-8')) > 8192 or
            type(obj.get('tests')) is not list or len(obj['tests']) > 32 or
            any(type(item) not in (str, dict) for item in obj['tests']) or
            type(obj.get('self_review')) is not str or len(obj['self_review'].encode('utf-8')) > 8192 or
            (obj.get('blocked_reason') is not None and
             (type(obj['blocked_reason']) is not str or len(obj['blocked_reason'].encode('utf-8')) > 2048)))
    except (UnicodeError, TypeError, KeyError):
        invalid = True
    if invalid:
        _invalid_final('CODEX_FINAL_JSON_INVALID', final)
    if (obj['status'] == 'BLOCKED') != (obj['blocked_reason'] is not None):
        _invalid_final('CODEX_FINAL_JSON_INVALID', final)
    normalized_tests = []
    for item in obj['tests']:
        if type(item) is str:
            normalized = item
        else:
            normalized = '; '.join(
                f'{key}: {value if type(value) is str else json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)}'
                for key, value in sorted(item.items())
            )
        try:
            if len(normalized.encode('utf-8')) > 1024:
                _fail('CODEX_FINAL_JSON_INVALID')
        except UnicodeError:
            _fail('CODEX_FINAL_JSON_INVALID')
        normalized_tests.append(normalized)
    obj['tests'] = normalized_tests
    return _CodexEventResult(thread_id, obj, usage, final)


def _d6_has_changes(root):
    """Return whether Git reports tracked, staged, or untracked D6 changes."""
    try:
        result = subprocess.run(
            ['git', 'status', '--porcelain', '--untracked-files=all'],
            cwd=str(root), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, check=False, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and bool(result.stdout)


def _worktree_refusal(worktree_check):
    """#4478: None when the project worktree check passes, else its fixed code.

    ``worktree_check`` raises the protected runner's refusal (an error whose
    ``completion_code`` is its fixed code). A refusal with no valid code reads
    PROJECT_GIT_BINDING_INVALID. Never raises.
    """
    try:
        worktree_check()
    except Exception as exc:
        code = getattr(exc, 'completion_code', None)
        if type(code) is not str or re.fullmatch(r'[A-Z0-9_]{1,64}', code) is None:
            code = 'PROJECT_GIT_BINDING_INVALID'
        return code
    return None


def _quota_exhausted_from_events(raw):
    """Whether the run's own rate-limit report shows a used-up usage window.

    Owner 2026-12-12 (#289), security review v91: a Codex Developer run that
    the provider ends on its usage limit is recognised only from the newest
    ``rate_limits`` report in the JSONL event output, read by the same parser
    the Codex Reviewer path uses (review_dispatch._extract_codex_quota). A
    window whose ``used_percent`` is 100 or more is exhausted. Error wording is
    never read; no report, or an unreadable one, gives False.
    """
    try:
        from .review_dispatch import _extract_codex_quota
        report = _extract_codex_quota(bytes(raw))
    except Exception:
        return False
    if type(report) is not dict:
        return False
    for section in ('primary', 'secondary'):
        window = report.get(section)
        used = window.get('used_percent') if type(window) is dict else None
        if type(used) in (int, float) and used >= 100:
            return True
    return False


def _has_valid_final_result(raw):
    try:
        _result_from_events(raw)
    except DirectCodexError:
        return False
    return True


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _environment(tmpdir, codex_home=None):
    env = {name: os.environ[name] for name in (
        'PATH', 'HOME', 'USER', 'LOGNAME', 'LANG', 'LC_ALL', 'LC_CTYPE',
        'CODEX_HOME', 'SSL_CERT_FILE', 'SSL_CERT_DIR') if name in os.environ}
    for name in ('HOME', 'CODEX_HOME', 'SSL_CERT_FILE', 'SSL_CERT_DIR'):
        if name in env and (not os.path.isabs(env[name]) or any(ord(c) < 32 for c in env[name])):
            _fail('CODEX_ENV_INVALID')
    if codex_home is not None:
        if (type(codex_home) is not str or not os.path.isabs(codex_home) or
                any(ord(c) < 32 for c in codex_home)):
            _fail('CODEX_ENV_INVALID')
        env['CODEX_HOME'] = codex_home
    env['TMPDIR'] = tmpdir
    return env


def validate_profile(model, effort):
    if (type(model) is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}', model) or
            type(effort) is not str or not _EFFORT.fullmatch(effort)):
        _fail('CODEX_PROFILE_INVALID')
    return model, effort


def _argv(executable, root, model, effort, *, pycache_prefix, command_path=None):
    model, effort = validate_profile(model, effort)
    if type(pycache_prefix) is not str or not os.path.isabs(pycache_prefix):
        _fail('CODEX_ENV_INVALID')
    command_path = _command_path(root) if command_path is None else command_path
    if (type(command_path) is not str or not command_path or
            any(not os.path.isabs(entry) or any(ord(c) < 32 for c in entry)
                for entry in command_path.split(':'))):
        _fail('CODEX_ENV_INVALID')
    args = [executable, '--no-daemon', '--ask-for-approval', 'never', 'exec',
            '--ignore-user-config', '--ignore-rules', '--strict-config',
            '--color', 'never', '--json', '--model', model,
            '-c', 'model_reasoning_effort=' + effort,
            '--sandbox', 'workspace-write', '--cd', str(root), '-']
    settings = (
        'web_search="live"', 'features.multi_agent=false', 'features.hooks=false',
        'features.apps=false', 'features.memories=false', 'features.remote_plugin=false',
        'features.code_mode.enabled=false', 'shell_environment_policy.inherit="none"',
        'shell_environment_policy.set.PYTHONDONTWRITEBYTECODE="1"',
        'shell_environment_policy.set.PYTHONPYCACHEPREFIX=' + json.dumps(pycache_prefix),
        'shell_environment_policy.set.PATH=' + json.dumps(command_path),
        'allow_login_shell=false', 'model_reasoning_summary="none"',
        'hide_agent_reasoning=true', 'show_raw_agent_reasoning=false',
    )
    for setting in settings:
        args.extend(('-c', setting))
    return args


def run(*, root, prompt, model, reasoning_effort, dispatch_store, dispatch_task_id,
        prelaunch_validate=None, launch_callback=None, timeout=None,
        dispatch_action='DISPATCH', codex_home=None, worktree_check=None):
    """Run one bounded Codex Developer process in ``root``.

    ``worktree_check`` (optional, #4478) is given only for a project
    worktree: a callable with no arguments that raises the protected
    runner's refusal. It runs after the provider process has ended and
    before this run's own change scan (``git status``); a refusal replaces
    the error's code with the check's fixed code and starts no Git. None
    (own mode) runs nothing and changes nothing.
    """
    if worktree_check is not None and not callable(worktree_check):
        _fail('CODEX_REQUEST_INVALID')
    root = Path(root).resolve(strict=True)
    if type(prompt) is not str or len(prompt.encode('utf-8')) > MAX_PROMPT_BYTES:
        _fail('CODEX_PROMPT_INVALID')
    if timeout is None:
        timeout = codex_direct_timeout(cwd=root)
    if type(timeout) not in (int, float) or not 0 < timeout <= MAX_WALL_CLOCK_SECONDS:
        _fail('CODEX_BUDGET_INVALID')
    executable = shutil.which('codex')
    if executable is None or not os.path.isabs(executable):
        _fail('CODEX_RUNTIME_UNAVAILABLE')
    started = time.monotonic()
    deadline = started + timeout
    output, errors = _EventStream(), bytearray()
    process = None
    collection_error = None
    lifecycle = CLIProcessLifecycle('codex-direct-developer', deadline=deadline + 5)
    lifecycle.__enter__()
    lifecycle_closed = False
    channel = developer_run_stop.local_channel()

    def close_lifecycle(kind=None, value=None, traceback=None):
        nonlocal lifecycle_closed
        if not lifecycle_closed:
            lifecycle_closed = True
            lifecycle.__exit__(kind, value, traceback)
            if channel is not None and channel.requested:
                channel.proven = lifecycle.cleanup_confirmed is True

    try:
        with tempfile.TemporaryDirectory(prefix='llmtool-codex-direct-') as tmpdir:
            os.chmod(tmpdir, 0o700)
            env = _environment(tmpdir, codex_home=codex_home)
            try:
                if prelaunch_validate is not None:
                    try:
                        valid = prelaunch_validate()
                    except DirectCodexError:
                        raise
                    except Exception:
                        valid = False
                    if valid is not True:
                        _fail('CODEX_D6_BINDING_CHANGED')
                try:
                    worker_dispatch.authorize_dispatch(
                        dispatch_store, dispatch_task_id, 'codex-developer', dispatch_action)
                except worker_dispatch.WorkerDispatchDenied as exc:
                    raise DirectCodexError(exc.dispatch_code) from None
                try:
                    argv = _argv(executable, root, model, reasoning_effort,
                                 pycache_prefix=tmpdir)
                    developer_run_stop.check_local(channel)
                    process = subprocess.Popen(
                        argv, cwd=str(root), env=env,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        bufsize=0, shell=False, close_fds=True, start_new_session=True)
                except OSError:
                    _fail('CODEX_RUNTIME_UNAVAILABLE')
                try:
                    lifecycle.own(process)
                except LLMToolError:
                    _fail('CODEX_PROCESS_OWNERSHIP_UNKNOWN')
                if launch_callback is not None:
                    try:
                        launch_callback(process.pid, process_start_time(process.pid),
                                        os.getpgid(process.pid))
                    except Exception:
                        _fail('CODEX_LAUNCH_RECORD_REJECTED')
                selector = selectors.DefaultSelector()
                try:
                    for stream in (process.stdin, process.stdout, process.stderr):
                        os.set_blocking(stream.fileno(), False)
                    selector.register(process.stdin, selectors.EVENT_WRITE, 'stdin')
                    selector.register(process.stdout, selectors.EVENT_READ, 'stdout')
                    selector.register(process.stderr, selectors.EVENT_READ, 'stderr')
                    payload = prompt.encode('utf-8')
                    offset = 0
                    while selector.get_map():
                        lifecycle.check()
                        developer_run_stop.check_local(channel, process)
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise DirectCodexError('CODEX_TIMEOUT')
                        for key, _ in selector.select(min(remaining, 0.1)):
                            if key.data == 'stdin':
                                try:
                                    if offset < len(payload):
                                        offset += os.write(key.fileobj.fileno(), payload[offset:offset + 8192])
                                    else:
                                        selector.unregister(key.fileobj)
                                        key.fileobj.close()
                                except (BrokenPipeError, OSError):
                                    selector.unregister(key.fileobj)
                                    key.fileobj.close()
                            else:
                                chunk = os.read(key.fileobj.fileno(), 8192)
                                if not chunk:
                                    selector.unregister(key.fileobj)
                                    continue
                                if key.data == 'stdout':
                                    output.feed(chunk)
                                else:
                                    if len(errors) + len(chunk) > MAX_STDERR_BYTES:
                                        _fail('CODEX_STDERR_TOO_LARGE')
                                    errors.extend(chunk)
                    developer_run_stop.wait_local(channel, process, deadline)
                except subprocess.TimeoutExpired:
                    raise DirectCodexError('CODEX_TIMEOUT') from None
                finally:
                    selector.close()
                    for stream in (process.stdin, process.stdout, process.stderr):
                        try:
                            stream.close()
                        except OSError:
                            pass
            except BaseException as exc:
                # Keep the first collection failure across process cleanup.
                # Cleanup can terminate the child with a signal; that signal
                # is an observed cleanup result, not a replacement for the
                # cap or adapter error that caused cleanup to start.
                collection_error = exc
                # Keep TMPDIR alive until the owned child has stopped using it.
                close_lifecycle(type(exc), exc, exc.__traceback__)
                raise
        # A signalled child may have emitted no JSON, or only a partial JSONL
        # record. Preserve the more useful interruption outcome before any
        # event/final-message parser can classify that output as malformed.
        if process.returncode is not None and process.returncode < 0:
            _fail('CODEX_INTERRUPTED')
        if process.returncode != 0:
            # #289 / v91: the route's quota code comes only from the run's own
            # rate-limit report; otherwise a non-zero exit stays as on main.
            _fail('CODEX_QUOTA_EXHAUSTED' if _quota_exhausted_from_events(output.finish().quota_line)
                  else 'CODEX_EXIT_NONZERO')
        parsed = _result_from_events(output)
        thread_id, result, usage = parsed
        close_lifecycle()
        cleanup_status = 'CONFIRMED' if lifecycle.cleanup_confirmed else 'UNKNOWN'
        return DirectResult(result['status'], result['summary'], tuple(result['tests']),
                            result['self_review'], result['blocked_reason'], process.returncode,
                            thread_id, output.digest.hexdigest(),
                            max(0, int((time.monotonic() - started) * 1000)),
                            cleanup_status, usage, parsed.final_message)
    except Exception as exc:
        try:
            close_lifecycle(type(exc), exc, exc.__traceback__)
        except BaseException as interrupt:
            # A host signal surfaces from cleanup: keep the observed facts on it.
            _attach_observed(interrupt, process, output, started, lifecycle)
            raise
        if isinstance(exc, CLIHostTermination):
            _attach_observed(exc, process, output, started, lifecycle)
            raise
        # An unexpected exception still becomes a typed, fail-closed result
        # with the observed process facts, never a bare adapter UNKNOWN.
        original_error = collection_error or exc
        error = (original_error if isinstance(original_error, DirectCodexError) else
                 DirectCodexError(adapter_error_code(original_error)))
        if (error.direct_codex_code in ('CODEX_FINAL_JSON_INVALID',
                                        'CODEX_FINAL_MESSAGE_INVALID',
                                        'CODEX_FINAL_MESSAGE_MISSING') and
                process is not None and process.returncode == 0):
            # #4478: the process has ended (its lifecycle is closed above); a
            # project worktree is checked before the change scan, and a
            # refusal keeps its code with no Git started in the worktree.
            refusal = (None if worktree_check is None else
                       _worktree_refusal(worktree_check))
            if refusal is not None:
                error.direct_codex_code = refusal
            elif _d6_has_changes(root):
                error.direct_codex_code = 'CODEX_FINAL_INVALID_WITH_CHANGES'
        error.attempted = process is not None
        error.process_exit_code = process.returncode if process is not None else None
        error.stdout_sha256 = (output.digest.hexdigest()
                               if process is not None else None)
        error.elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
        error.cleanup_status = 'CONFIRMED' if lifecycle.cleanup_confirmed else 'UNKNOWN'
        error.native_session_id = _thread_from_events(output)
        if error.usage is None:
            # Usage is optional evidence. A malformed or truncated JSONL
            # record must never replace the error that caused cleanup.
            try:
                error.usage = _usage_from_events(output)
            except Exception:
                error.usage = None
        if error is exc:
            raise
        raise error from None
    except BaseException as exc:
        close_lifecycle(type(exc), exc, exc.__traceback__)
        _attach_observed(exc, process, output, started, lifecycle)
        raise


def _attach_observed(exc, process, output, started, lifecycle):
    try:
        exc._llmtool_direct_codex_execution = {
            'native_session_id': _thread_from_events(output),
            'usage': _usage_from_events(output),
            'process_exit_code': process.returncode if process is not None else None,
            'stdout_sha256': output.digest.hexdigest() if output.seen else None,
            'elapsed_ms': max(0, int((time.monotonic() - started) * 1000)),
            'cleanup_status': 'CONFIRMED' if lifecycle.cleanup_confirmed else 'UNKNOWN',
        }
    except Exception:
        pass


def process_start_time(pid):
    """Return a stable OS process start marker, or None when it cannot be read."""
    if type(pid) is not int or pid <= 0:
        return None
    # Linux exposes the kernel start tick in field 22. The command name may
    # contain spaces, so parse fields only after the final closing parenthesis.
    try:
        with open(f'/proc/{pid}/stat', 'r', encoding='ascii') as stream:
            fields = stream.read(4096).rsplit(')', 1)[1].split()
        if fields[0] == 'Z':
            return 'EXITED'
        value = fields[19]
        return value if value.isdigit() else None
    except (OSError, IndexError, UnicodeError):
        pass
    # macOS does not expose procfs. `ps` provides the kernel start time in a
    # bounded, content-free format; never include its output in an error.
    try:
        result = subprocess.run(['/bin/ps', '-o', 'lstart=,stat=', '-p', str(pid)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=2, check=False, close_fds=True, shell=False,
            env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
        raw = result.stdout.decode('ascii', 'strict').strip()
        value, _, state = raw.rpartition(' ')
        if state.startswith('Z'):
            return 'EXITED'
        return value if result.returncode == 0 and value and len(value) <= 64 else None
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return None

