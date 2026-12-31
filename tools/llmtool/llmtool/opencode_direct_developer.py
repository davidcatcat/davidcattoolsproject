"""Bounded, non-interactive OpenCode Developer invocation for one D6 task.

This is a direct CLI adapter, not the D8 Host/Worker route. The caller owns task
admission and durable TaskStore claims. OpenCode receives only a task-local config
and the current configured auth location; this module never reads credential data.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import stat
import subprocess
import tempfile
import time

from . import authorization_workflow_grant
from .errors import LLMToolError
from . import developer_stderr
from . import developer_run_stop
from . import opencode_run_commands
from . import worker_dispatch
from .opencode_worker import _observe_exit_without_reap, _path
from .providers.cli_lifecycle import CLIProcessLifecycle
from .test_output_excerpts import _emitted_sensitive

MODEL = 'opencode/deepseek-v4.1-flash-free#high'
AGENT = 'llmtool-direct-developer'
# #1815: each run's bound is resolve_route_timeout('opencode', requested) from
# developer-routes.json; MAX_WALL_CLOCK_SECONDS is only the absolute ceiling no
# run may exceed. #2281: it is developer_routes.HARD_TIMEOUT_CAP_SECONDS, read
# on access (module __getattr__ below) so there is no second hard-coded copy
# and this module keeps importing developer_routes lazily.
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
MAX_STDERR_BYTES = 64 * 1024
# #2281: default bound from developer-routes.json (resolved_max_prompt_bytes).
DEFAULT_MAX_PROMPT_BYTES = 5 * 1024 * 1024
MAX_PROMPT_BYTES = DEFAULT_MAX_PROMPT_BYTES
MAX_OUTPUT_TOKENS = 32768
DEFAULT_AGENT_STEPS = 1000
MIN_AGENT_STEPS = 3
MAX_AGENT_STEPS = 1000
MAX_VERSION_OUTPUT_BYTES = 4096
# #2281 (Owner 2026-11-19): read and write path counts of a Developer Task scope.
MAX_TASK_PATHS = 1024
MAX_DIFF_BYTES = 5 * 1024 * 1024  # Task delegate's post-run artifact limit.
VERSION_TIMEOUT_SECONDS = 5
_SESSION = re.compile(r'ses_[A-Za-z0-9]{1,100}\Z')
# Any well-formed release is accepted; event compatibility is enforced by the
# strict JSON event parser rather than by pinning one CLI version.
_VERSION = re.compile(r'opencode v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}'
                      r'(?:-[0-9A-Za-z.-]{1,64})?(?:\+[0-9A-Za-z.-]{1,64})?\Z')
# OpenCode-hosted free models.
_FREE_MODEL = re.compile(
    r'opencode/[A-Za-z0-9][A-Za-z0-9._-]{0,94}-free(?:#[a-z]{1,16})?\Z')
# Owner #289: any well-formed OpenCode model id (free or paid, any provider
# prefix OpenCode supports, with or without a #variant).
_OPENCODE_MODEL = re.compile(
    r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._-]{0,94}(?:#[a-z]{1,16})?\Z')

# #3987: the remote run's own launch states. Only the host's result names one;
# nothing here observes a launch locally.
_REMOTE_LAUNCHED = 'LAUNCHED'
_REMOTE_NOT_LAUNCHED = 'NOT_LAUNCHED'
_REMOTE_UNCERTAIN = 'UNCERTAIN'
_REMOTE_LAUNCH_STATES = frozenset(
    (_REMOTE_LAUNCHED, _REMOTE_NOT_LAUNCHED, _REMOTE_UNCERTAIN))
_FIXED_CODE = re.compile(r'[A-Z0-9_]{1,64}\Z')
# #3987: a remote attempt may be remade on the Mac only when the connection
# failed or time ran out and the host proved that nothing started there. A
# reached host's refusal, a launch, or an uncertain launch is never remade.
_REMOTE_UNREACHABLE_CODES = frozenset((
    'CONNECTION_FAILED', 'SSH_TIMEOUT', 'HOST_TIMEOUT', 'REMOTE_RUN_TIMEOUT',
    'REMOTE_CONNECTION_FAILED', 'REMOTE_CONNECTION_LOST'))
_REMOTE_UNREACHABLE_REMOVALS = frozenset(
    ('CONNECTION_FAILED', 'SSH_TIMEOUT', 'HOST_TIMEOUT'))
_REMOTE_UNREACHABLE_FALLBACK = 'HOST_UNREACHABLE'
# #4028: the remote run's own refusals for a host with no free place. With
# several named hosts the run moves on to the next one; to the Mac only when
# the caller's overflow_to_local is on (#3987).
_REMOTE_NO_FREE_PLACE_CODES = frozenset(('REMOTE_HOST_BUSY', 'REMOTE_HOST_HELD'))
# #3987: why such a run went to the Mac: every named host was full, or some
# were full and each other one was proven unreachable.
_REMOTE_FULL_FALLBACK = 'HOST_FULL'
_REMOTE_FULL_OR_UNREACHABLE_FALLBACK = 'HOST_FULL_OR_UNREACHABLE'
# The run's own fixed code when the named-host command screen said no.
COMMANDS_WITHHELD_CODE = 'OPENCODE_COMMANDS_WITHHELD'
# #4410: the exit codes the TaskStore accepts in developer.execution
# (process_exit_code). A host reports any integer and the store refuses the
# whole record for one outside this range, so such a code is not kept.
_STORED_EXIT_CODE_MIN = -127
_STORED_EXIT_CODE_MAX = 255


class DirectOpenCodeError(LLMToolError):
    """A bounded, non-sensitive adapter failure with a stable reason code."""

    def __init__(self, code, *, attempted=False, cleanup_status='UNKNOWN',
                 process_exit_code=None, stdout_sha256=None, elapsed_ms=None,
                 source_bytes=None, source_file_count=None,
                 source_manifest_sha256=None, task_id=None, run_id=None,
                 started_at=None, ended_at=None, native_session_id=None,
                 provider_evidence=None, stderr_excerpt=None,
                 launch_state=None, fallback_reason=None, executed_host=None,
                 executed_on=None, commands=None, commands_code=None, stopped_run=None,
                 sandbox_evidence=None, test_requests=None, refused_before_host=False,
                 underlying_code=None):
        super().__init__('OpenCode Developer execution unavailable; details omitted')
        self.direct_opencode_code = code
        self.refused_before_host = refused_before_host
        # The first fixed code of an unconfirmed remote end (f22a1aab5b074b0ca42532f913b14ab5).
        self.underlying_code = underlying_code
        # #4139: the evidence a host run's supervisor received; None on the
        # Mac, before a launch, or when none arrived.
        self.sandbox_evidence = sandbox_evidence
        self.test_requests = test_requests
        self.stopped_run = stopped_run
        self.commands = commands
        # Set only when the named-host command screen refused, so a caller can
        # see that the tool was withheld and why.
        self.commands_code = commands_code
        self.attempted = attempted
        self.cleanup_status = cleanup_status
        self.process_exit_code = process_exit_code
        self.stdout_sha256 = stdout_sha256
        self.elapsed_ms = elapsed_ms
        self.source_bytes = source_bytes
        self.source_file_count = source_file_count
        self.source_manifest_sha256 = source_manifest_sha256
        self.task_id = task_id
        self.run_id = run_id
        self.started_at = started_at
        self.ended_at = ended_at
        self.native_session_id = native_session_id
        self.event_summary = None
        self.stopped_before_prompt = False
        # #3987: a remote run's own launch state; None for a run on the Mac.
        # An UNCERTAIN launch is never reported as not started.
        self.launch_state = launch_state
        # #3987: set when this unreachable remote attempt may be remade on the
        # Mac in the same call, and on a failure of the Mac run that a full
        # host led to (executed_on is then 'MAC'); all other errors leave it
        # None.
        self.fallback_reason = fallback_reason
        # #4028: the remote host where a launch happened or may have happened.
        self.executed_host = executed_host
        self.executed_on = executed_on
        # Set only from parsed CLI events (design c6876861575 items 1-2).
        self.provider_evidence = provider_evidence
        # #2503: the screened, bounded stderr tail (developer_stderr) once the
        # process ran; never the raw stream.
        self.stderr_excerpt = stderr_excerpt


@dataclass(frozen=True)
class DirectResult:
    exit_code: int
    session_id: str | None
    text: str | None
    usage: dict | None
    usage_source: str
    stdout_sha256: str
    elapsed_ms: int
    cleanup_status: str
    cli_version: str
    source_bytes: int
    source_file_count: int
    source_manifest_sha256: str
    task_id: str | None = None
    run_id: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    event_summary: dict | None = None
    provider_evidence: dict | None = None
    # #2503: the screened, bounded stderr tail (see DirectOpenCodeError.stderr_excerpt).
    stderr_excerpt: str | None = None
    # #3987: a remote run's own launch state; None for a run on the Mac.
    launch_state: str | None = None
    # #3987: where this result was made and, when no named host could take it
    # (unreachable or full), why the same Task ran on the Mac.
    executed_on: str = 'MAC'
    fallback_reason: str | None = None
    # #4028: the name of the remote host that ran it; None for a run on the Mac.
    executed_host: str | None = None
    commands: list | None = None
    # None for callers supplying only a single reply in text. An empty final
    # step must never fall back to the earlier transcript.
    final_reply: str | None = None
    # The run's own fixed code when the named-host command screen said no;
    # None when no host run wanted the tool or the screen passed.
    commands_code: str | None = None
    # #4139: the sandbox evidence the host run's supervisor received (the four
    # points and the digest); None on the Mac or when none arrived.
    sandbox_evidence: dict | None = None
    test_requests: dict | None = None


def _reject(code):
    raise DirectOpenCodeError(code)


# Structured provider conditions reported as themselves; nothing else maps.
_CONDITION_EVIDENCE = {'OPENCODE_FREE_LIMIT': 'QUOTA_EXHAUSTED',
                       'OPENCODE_RATE_LIMITED': 'RATE_LIMITED'}


def condition_evidence(code):
    """Return {condition} for a classified OpenCode quota or rate code, else None."""
    condition = _CONDITION_EVIDENCE.get(code) if type(code) is str else None
    return {'condition': condition} if condition is not None else None


def exit_condition_evidence(returncode, code):
    """Condition evidence for a nonzero exit; a signal (negative) exit gives none."""
    if type(returncode) is not int or returncode <= 0:
        return None
    return condition_evidence(code)


def step_usage_evidence(events):
    """Return STEP_USAGE when at least one parsed step_finish reports token usage."""
    for event in events:
        if type(event) is not dict or event.get('type') != 'step_finish':
            continue
        part = event.get('part')
        tokens = part.get('tokens') if type(part) is dict else event.get('tokens')
        if type(tokens) is not dict:
            continue
        incoming, outgoing = tokens.get('input'), tokens.get('output')
        if (type(incoming) is int and type(outgoing) is int and
                0 <= incoming <= 10**9 and 0 <= outgoing <= 10**9 and
                incoming + outgoing > 0):
            return {'basis': 'STEP_USAGE', 'accepted': True}
    return None


def _max_wall_clock_seconds():
    """Return the absolute run ceiling, developer_routes.HARD_TIMEOUT_CAP_SECONDS."""
    from .developer_routes import HARD_TIMEOUT_CAP_SECONDS
    return HARD_TIMEOUT_CAP_SECONDS


def __getattr__(name):
    if name == 'MAX_WALL_CLOCK_SECONDS':
        return _max_wall_clock_seconds()
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def resolved_timeout(requested=None):
    """Return the OpenCode run bound from developer-routes.json (#1815).

    None gives the route default_timeout. A refusal raises DirectOpenCodeError
    with the resolver code (TIMEOUT_INVALID, TIMEOUT_OVER_HARD_CAP,
    TIMEOUT_OVER_ROUTE_MAX or ROUTE_CONFIG_INVALID).
    """
    from .developer_routes import RouteError, resolve_route_timeout
    try:
        value = resolve_route_timeout('opencode', requested)
    except RouteError as exc:
        raise DirectOpenCodeError(exc.code) from None
    if type(value) is not int or not 1 <= value <= _max_wall_clock_seconds():
        _reject('OPENCODE_BUDGET_INVALID')
    return value


def resolved_max_prompt_bytes(config=None):
    """Return the opencode max_prompt_bytes bound from developer-routes.json (#2281)."""
    from .developer_routes import RouteError, resolve_route_max_prompt_bytes
    try:
        return resolve_route_max_prompt_bytes('opencode', config=config)
    except RouteError as exc:
        raise DirectOpenCodeError(exc.code) from None


def is_free_model(model):
    return type(model) is str and _FREE_MODEL.match(model) is not None


def is_valid_model(model):
    return (type(model) is str and 1 <= len(model) <= 128 and
            '://' not in model and '..' not in model and
            '\n' not in model and '\r' not in model and
            _OPENCODE_MODEL.match(model) is not None)


def validate_model(model):
    if not is_valid_model(model):
        _reject('OPENCODE_MODEL_INVALID')
    return model


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


_DENIAL_CODES = frozenset(('TOOL_DENIED', 'PERMISSION_DENIED',
                           'PermissionDeniedError', 'PermissionRejectedError'))


def _tool_denied(event):
    """Recognize only structured refusal markers, never provider prose."""
    if type(event) is not dict:
        return False
    if event.get('type') in ('permission.asked', 'permission_requested'):
        # This route has no interactive approval channel.
        return True
    error = event.get('error')
    part = event.get('part')
    state = part.get('state') if type(part) is dict else None
    if event.get('type') == 'tool_use' and type(state) is dict:
        if state.get('status') in ('denied', 'rejected'):
            return True
        error = state.get('error')
    return (type(error) is dict and
            (type(error.get('code')) is str and error['code'] in _DENIAL_CODES or
             type(error.get('name')) is str and error['name'] in _DENIAL_CODES))


def _has_structured_tool_denial(raw):
    """Inspect a failed CLI result without retaining or returning its content."""
    try:
        for line in raw.decode('utf-8').splitlines():
            if line and _tool_denied(json.loads(line)):
                return True
    except (UnicodeError, ValueError, RecursionError):
        return False
    return False


def _has_provider_auth_error(raw):
    """Recognize the provider auth error type without retaining provider prose."""
    try:
        for line in raw.decode('utf-8').splitlines():
            if not line:
                continue
            event = json.loads(line)
            error = event.get('error') if type(event) is dict else None
            if (type(event) is dict and event.get('type') == 'error' and
                    type(error) is dict and error.get('type') == 'provider.auth'):
                return True
    except (UnicodeError, ValueError, RecursionError):
        return False
    return False


def _has_output_truncation(events, *, stderr=False):
    """Recognize bounded truncation markers without retaining provider output."""
    try:
        if stderr:
            decoded = events.decode('utf-8', 'replace')
            return ('StepFailedError' in decoded or
                    'Response still truncated' in decoded)
        for event in events:
            if type(event) is not dict or event.get('type') != 'error':
                continue
            error = event.get('error')
            if type(error) is not dict:
                continue
            # Error messages are provider prose. Only the fixed CLI fallback
            # marker may select a code when the provider type is unknown.
            if (error.get('type') == 'output-limit' or
                    (error.get('type') == 'unknown' and
                     type(error.get('message')) is str and
                     'Response still truncated' in error['message'])):
                return True
    except (ValueError, RecursionError):
        return False
    return False


def _json_event_prefix(raw):
    """Decode valid JSON events up to the first malformed line."""
    events = []
    complete = True
    for raw_line in raw.splitlines():
        try:
            line = raw_line.decode('utf-8')
        except UnicodeError:
            return events, False
        if not line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            return events, False
        if type(event) is not dict:
            # A valid non-object is invalid for the strict event parser, but
            # later objects still carry useful structured failure evidence.
            complete = False
            continue
        events.append(event)
    return events, complete


def _recovered_transport_indices(events):
    """Return transport errors recovered by a same-session step finish.

    The original OpenCode stream was not retained, so this recovery rule is
    inferred from the strongest available structured completion evidence.
    """
    recovered = set()
    finished_sessions = set()
    for index in range(len(events) - 1, -1, -1):
        event = events[index]
        error = event.get('error')
        session_id = event.get('sessionID')
        if (event.get('type') != 'error' or type(error) is not dict or
                error.get('type') != 'provider.transport' or
                type(session_id) is not str or _SESSION.fullmatch(session_id) is None):
            if (event.get('type') == 'step_finish' and
                    type(session_id) is str and
                    _SESSION.fullmatch(session_id) is not None):
                finished_sessions.add(session_id)
            continue
        if session_id in finished_sessions:
            recovered.add(index)
    return recovered


def _classify_provider_events(events, *, stderr=b''):
    """Classify structured OpenCode errors without retaining provider text."""
    if any(_tool_denied(event) for event in events):
        return 'TOOL_DENIED'
    if any(event.get('type') == 'error' and
           type(event.get('error')) is dict and
           event['error'].get('type') == 'provider.auth'
           for event in events):
        return 'OPENCODE_AUTH_REQUIRED'
    has_error = False
    has_free_limit = False
    has_rate_limit = False
    recovered = _recovered_transport_indices(events)
    for index, event in enumerate(events):
        if event.get('type') != 'error':
            continue
        error = event.get('error')
        error_type = error.get('type') if type(error) is dict else None
        if index not in recovered:
            has_error = True
        if type(error) is not dict:
            continue
        if error_type in ('provider.free-limit', 'provider.quota'):
            has_free_limit = True
        if error_type == 'provider.rate-limit':
            has_rate_limit = True
        status = error.get('status', error.get('statusCode',
                            error.get('status_code')))
        code = error.get('code')
        if status == 429 or code == 429 or code == '429':
            has_rate_limit = True
    if has_free_limit:
        return 'OPENCODE_FREE_LIMIT'
    if has_rate_limit:
        return 'OPENCODE_RATE_LIMITED'
    if (_has_output_truncation(events) or
            _has_output_truncation(stderr, stderr=True)):
        return 'OPENCODE_OUTPUT_TRUNCATED'
    return 'OPENCODE_PROVIDER_FAILED' if has_error else None


def _classify_provider_error(raw, *, stderr=b''):
    """Classify structured OpenCode errors, preserving valid events pre-truncation."""
    events, _ = _json_event_prefix(raw)
    return _classify_provider_events(events, stderr=stderr)


def _observed_native_session(raw):
    """Return a single syntactically valid CLI session ID, or UNKNOWN."""
    sid = None
    try:
        for line in raw.decode('utf-8').splitlines():
            if not line:
                continue
            event = json.loads(line)
            if type(event) is not dict:
                return None
            current = event.get('sessionID')
            if current is None:
                continue
            if (type(current) is not str or _SESSION.fullmatch(current) is None or
                    (sid is not None and sid != current)):
                return None
            sid = current
    except (UnicodeError, ValueError, RecursionError):
        return None
    return sid


def _observed_run_id(store, task_id):
    """Read an existing TaskStore binding when the caller supplies that interface."""
    getter = getattr(store, 'get', None)
    if not callable(getter):
        return None
    try:
        record = getter(task_id)
    except Exception:
        _reject('OPENCODE_D6_BINDING_CHANGED')
    if (type(record) is not dict or record.get('task_id') != task_id or
            type(record.get('run_id')) is not str or
            re.fullmatch(r'[0-9a-f]{32}', record['run_id']) is None):
        _reject('OPENCODE_D6_BINDING_CHANGED')
    return record['run_id']


def _workflow_grant_allows(root, name, mode, *, base_commit, issue):
    """Allow one exact workflow path only when the W1 grant module grants it."""
    if base_commit is None or issue is None:
        return False
    try:
        decision = authorization_workflow_grant.evaluate_workflow_grant(
            base_commit=base_commit, issue=issue, path=name, mode=mode, root=root)
    except Exception:
        return False
    return (decision.allowed is True and
            decision.code is authorization_workflow_grant.WorkflowGrantCode.GRANTED)


def _valid_paths(root, read_paths, write_paths, *, workflow_grant_base_commit=None,
                 workflow_grant_issue=None):
    if (type(read_paths) is not list or type(write_paths) is not list or
            not read_paths or len(read_paths) > MAX_TASK_PATHS or
            len(write_paths) > MAX_TASK_PATHS or
            read_paths != sorted(set(read_paths)) or
            write_paths != sorted(set(write_paths)) or
            not set(write_paths).issubset(read_paths)):
        _reject('OPENCODE_SCOPE_INVALID')
    root = Path(root)
    for name in read_paths:
        try:
            _path(name)
        except Exception:
            # F2 still refuses every .github/workflows path; the W1 module is
            # the only way one exact path is accepted, for this mode only.
            if not _workflow_grant_allows(
                    root, name, 'read',
                    base_commit=workflow_grant_base_commit,
                    issue=workflow_grant_issue):
                _reject('OPENCODE_SCOPE_INVALID')
    for name in write_paths:
        try:
            _path(name)
        except Exception:
            if not _workflow_grant_allows(
                    root, name, 'write',
                    base_commit=workflow_grant_base_commit,
                    issue=workflow_grant_issue):
                _reject('OPENCODE_SCOPE_INVALID')
    for name in read_paths:
        target = root / name
        for ancestor in (target, *target.parents):
            if ancestor == root:
                break
            try:
                if ancestor.is_symlink():
                    _reject('OPENCODE_SCOPE_INVALID')
            except OSError:
                _reject('OPENCODE_SCOPE_INVALID')
        try:
            if root not in target.resolve(strict=False).parents:
                _reject('OPENCODE_SCOPE_INVALID')
        except OSError:
            _reject('OPENCODE_SCOPE_INVALID')


def _filtered_checkout(root, base, name, size):
    """Return the content Git checks out for base:name, attributes applied."""
    from . import task_completion
    limit = min(MAX_OUTPUT_BYTES, 2 * size + 4096)
    return task_completion._git(
        root, ('cat-file', '--filters', f'--path={name}', f'{base}:{name}'),
        limit=limit)


def _read_scoped_file(root, name, *, blob=None, filter_base=None):
    """Read one regular file through no-follow directory descriptors.

    With ``blob`` the content must be that committed blob, except that
    ``filter_base`` may name a commit whose attributes convert the checkout
    (for example to CRLF); the content Git would check out for it also passes.
    """
    parts = name.split('/')
    directory_flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | os.O_NOFOLLOW
    root_fd = os.open(root, directory_flags)
    current_fd = root_fd
    try:
        for part in parts[:-1]:
            # #3680: a missing parent directory (ENOENT only) means the file
            # is absent, the same as a missing final file. A link or a
            # non-directory here fails with another OSError and still refuses.
            try:
                next_fd = os.open(part, directory_flags, dir_fd=current_fd)
            except FileNotFoundError:
                if blob is not None:
                    _reject('OPENCODE_SOURCE_UNAVAILABLE')
                return None
            if current_fd != root_fd:
                os.close(current_fd)
            current_fd = next_fd
        try:
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=current_fd)
        except FileNotFoundError:
            if blob is not None:
                _reject('OPENCODE_SOURCE_UNAVAILABLE')
            return None
        try:
            before = os.fstat(fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or
                    before.st_size < 0):
                _reject('OPENCODE_SOURCE_INVALID')
            raw = bytearray()
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                raw.extend(chunk)
            after = os.fstat(fd)
            identity = lambda info: (info.st_dev, info.st_ino, info.st_mode,
                                     info.st_nlink, info.st_size,
                                     info.st_mtime_ns, info.st_ctime_ns)
            if identity(before) != identity(after) or len(raw) != before.st_size:
                _reject('OPENCODE_SOURCE_CHANGED')
            if blob is not None:
                # The host materializes raw Git blobs. A checkout may differ
                # only by Git's own conversion (for example line endings from
                # .gitattributes); that is still the same committed file.
                digest = hashlib.sha1(b'blob %d\0' % len(raw))
                digest.update(raw)
                if digest.hexdigest() != blob:
                    if (filter_base is None or
                            raw != _filtered_checkout(
                                root, filter_base, name, len(raw))):
                        _reject('OPENCODE_SOURCE_CHANGED')
            try:
                bytes(raw).decode('utf-8')  # UTF-8 check only; the text is not kept
            except UnicodeError:
                if blob is not None:
                    return None  # non-text blob outside the explicit read screen
                _reject('OPENCODE_SOURCE_INVALID')
            return {
                'path': name, 'device': before.st_dev, 'inode': before.st_ino,
                'size': before.st_size, 'mtime_ns': before.st_mtime_ns,
                'ctime_ns': before.st_ctime_ns,
                'sha256': hashlib.sha256(raw).hexdigest(),
            }, len(raw)
        finally:
            os.close(fd)
    finally:
        if current_fd != root_fd:
            os.close(current_fd)
        os.close(root_fd)


def _command_sources_ok(root, head_sha):
    """Screen the committed tree without applying the Task path allowlist."""
    from . import task_completion
    try:
        if type(head_sha) is not str or not re.fullmatch('[0-9a-f]{40}', head_sha):
            return False
        tree = task_completion._git(root, ('ls-tree', '-r', '-z', '--full-tree', head_sha))
        if not tree.endswith(b'\0'):
            return False
        for record in tree[:-1].split(b'\0'):
            meta, name = record.split(b'\t', 1)
            mode, kind, oid = meta.decode('ascii').split()
            if mode == '160000' and kind == 'commit':
                continue  # prepared as an empty directory
            if mode not in ('100644', '100755') or kind != 'blob':
                return False
            path = name.decode('utf-8')
            if any(part in ('', '.', '..') for part in path.split('/')):
                return False
            _read_scoped_file(root, path, blob=oid, filter_base=head_sha)
        return True
    except Exception:
        return False


def _screen_sources(root, read_paths):
    """Screen and bind every source file before launching any OpenCode process."""
    entries = []
    total = 0
    for name in read_paths:
        try:
            captured = _read_scoped_file(root, name)
        except DirectOpenCodeError:
            raise
        except OSError:
            _reject('OPENCODE_SOURCE_UNAVAILABLE')
        if captured is None:
            entries.append({'path': name, 'exists': False})
            continue
        entry, size = captured
        total += size
        entries.append(entry)
    encoded = json.dumps(entries, ensure_ascii=True, sort_keys=True,
                         separators=(',', ':'), allow_nan=False).encode('ascii')
    return total, len(entries), hashlib.sha256(encoded).hexdigest(), entries


def _validate_steps(steps):
    if type(steps) is not int or not MIN_AGENT_STEPS <= steps <= MAX_AGENT_STEPS:
        _reject('OPENCODE_STEPS_INVALID')
    return steps


def configuration(*, read_paths, write_paths, model=MODEL,
                   steps=DEFAULT_AGENT_STEPS):
    """Return the exact task permission envelope consumed by OpenCode V2."""
    selected = validate_model(model)
    steps = _validate_steps(steps)
    rules = [{'action': '*', 'resource': '*', 'effect': 'deny'}]
    rules.extend({'action': 'read', 'resource': path, 'effect': 'allow'}
                 for path in read_paths)
    rules.extend({'action': 'edit', 'resource': path, 'effect': 'allow'}
                 for path in write_paths)
    provider, model = selected.split('/', 1)
    model = model.split('#', 1)[0]
    policies = [
        {'action': 'provider.use', 'resource': '*', 'effect': 'deny'},
        {'action': 'provider.use', 'resource': 'opencode', 'effect': 'allow'},
    ]
    if provider != 'opencode':
        policies.append({'action': 'provider.use', 'resource': provider, 'effect': 'allow'})
    policies.append({'action': 'integration.use', 'resource': '*', 'effect': 'deny'})
    # #1605 Owner A: OpenCode 2.2.6+ routes the free model via this one.
    policies.append({'action': 'integration.use', 'resource': 'opencode#*', 'effect': 'allow'})
    if provider != 'opencode':
        policies.append({'action': 'integration.use', 'resource': f'{provider}#*', 'effect': 'allow'})
    return {
        'model': selected,
        'default_agent': AGENT,
        'share': 'disabled',
        'snapshots': False,
        'providers': {provider: {'models': {model: {
            'limit': {'output': MAX_OUTPUT_TOKENS},
        }}}},
        'formatter': False,
        'lsp': False,
        'warming': False,
        'compaction': {'auto': False},
        'skills': [],
        'instructions': [],
        'mcp': {'servers': {}},
        'permissions': rules,
        'policies': policies,
        'agents': {
            # Read then edit need two tool-capable rounds before the final summary.
            AGENT: {'mode': 'primary', 'model': selected, 'steps': steps,
                    'permissions': rules},
            'title': {'disabled': True},
            'summary': {'disabled': True},
            'compaction': {'disabled': True},
        },
    }


def _screen_prompt(prompt, max_prompt_bytes=None):
    if type(prompt) is not str or not prompt.strip():
        _reject('OPENCODE_PROMPT_INVALID')
    if _emitted_sensitive(prompt):
        _reject('OPENCODE_PROMPT_SENSITIVE')
    try:
        raw = prompt.encode('utf-8')
    except UnicodeError:
        _reject('OPENCODE_PROMPT_INVALID')
    if max_prompt_bytes is None:
        max_prompt_bytes = resolved_max_prompt_bytes()
    if len(raw) > max_prompt_bytes:
        _reject('OPENCODE_PROMPT_TOO_LARGE')
    return raw


def _safe_environment(config_file, config_dir):
    """Pass only normal OpenCode auth locations and non-secret runtime settings."""
    home = os.path.realpath(os.path.expanduser('~'))
    if not os.path.isabs(home) or not os.path.isdir(home):
        _reject('OPENCODE_HOME_UNAVAILABLE')
    env = {
        'PATH': '/usr/bin:/bin:/usr/sbin:/sbin',
        'HOME': home,
        'OPENCODE_CONFIG': str(config_file),
        'OPENCODE_CONFIG_DIR': str(config_dir),
        'OPENCODE_CONFIG_PROJECT_DISABLE': '1',
        'OPENCODE_DISABLE_CLAUDE_CODE': '1',
        'OPENCODE_DISABLE_FFF': '1',
        'OPENCODE_FILEWATCHER_DISABLE': '1',
        'NO_COLOR': '1',
        'TERM': 'dumb',
    }
    # Respect a caller's configured OpenCode data/auth location by path only.
    data_home = os.environ.get('XDG_DATA_HOME')
    if data_home and os.path.isabs(data_home) and '\x00' not in data_home:
        env['XDG_DATA_HOME'] = data_home
    return env


def _await_exit_without_reap(process, *, deadline):
    remaining = max(0, deadline - time.monotonic())
    try:
        exited = _observe_exit_without_reap(process, remaining, deadline)
    except Exception:
        _reject('OPENCODE_CLEANUP_UNKNOWN')
    if not exited:
        _reject('OPENCODE_TIMEOUT')


# #1817: a run that spent every agent step is exhausted even when the forced
# no-tools turn appended a closing summary. Only these provider conditions
# outrank exhaustion; a generic provider failure or an in-stream error event
# (for example a tool refused because tools are disabled after the last step)
# does not.
_STEP_LIMIT_PRECEDENCE = frozenset((
    'TOOL_DENIED', 'OPENCODE_AUTH_REQUIRED', 'OPENCODE_FREE_LIMIT',
    'OPENCODE_RATE_LIMITED',
))


def _final_reply(events):
    """OpenCode emits completed text parts. Ignore earlier work and tool steps."""
    for event in reversed(events):
        if event.get('type') in ('step_start', 'tool_use', 'retry'):
            break
        if event.get('type') == 'text':
            part = event.get('part')
            value = part.get('text') if type(part) is dict else event.get('text')
            return value if type(value) is str else ''
    return ''


def parse_json_events(raw, *, step_limit=DEFAULT_AGENT_STEPS):
    """Validate OpenCode's newline-delimited JSON output; never infer success from prose."""
    step_limit = _validate_steps(step_limit)
    if type(raw) is not bytes or not raw:
        _reject('OPENCODE_OUTPUT_INVALID')
    if len(raw) > MAX_OUTPUT_BYTES:
        _reject('OPENCODE_OUTPUT_TOO_LARGE')
    events, complete = _json_event_prefix(raw)
    classified = _classify_provider_events(events)
    if classified in _STEP_LIMIT_PRECEDENCE:
        raise DirectOpenCodeError(classified,
                                  provider_evidence=condition_evidence(classified))
    observed_step_finishes = sum(1 for event in events
                                 if event.get('type') == 'step_finish')
    if observed_step_finishes >= step_limit:
        # Parsed step usage travels with the refusal, exactly as before.
        raise DirectOpenCodeError('OPENCODE_STEPS_EXHAUSTED',
                                  provider_evidence=step_usage_evidence(events))
    if classified is not None:
        raise DirectOpenCodeError(classified,
                                  provider_evidence=condition_evidence(classified))
    if not complete:
        _reject('OPENCODE_OUTPUT_INVALID')
    sid = None
    text = []
    input_tokens = output_tokens = 0
    usage_known = True
    step_finishes = 0
    pending_retry = False
    recovered = _recovered_transport_indices(events)
    for index, event in enumerate(events):
        if _tool_denied(event):
            _reject('TOOL_DENIED')
        event_type = event.get('type')
        event_sid = event.get('sessionID')
        allowed_type = (event_type in ('step_start', 'step_finish', 'text', 'tool_use', 'retry') or
                        (event_type == 'error' and index in recovered))
        if (not allowed_type or
                type(event_sid) is not str or _SESSION.fullmatch(event_sid) is None or
                (sid is not None and sid != event_sid)):
            _reject('OPENCODE_OUTPUT_INVALID')
        sid = event_sid
        if event_type == 'retry':
            pending_retry = True
        if event_type == 'text':
            part = event.get('part')
            value = part.get('text') if type(part) is dict else event.get('text')
            if type(value) is str:
                text.append(value)
        if event_type == 'step_finish':
            pending_retry = False
            step_finishes += 1
            part = event.get('part')
            tokens = part.get('tokens') if type(part) is dict else event.get('tokens')
            if type(tokens) is dict:
                incoming, outgoing = tokens.get('input'), tokens.get('output')
                if (type(incoming) is int and type(outgoing) is int and
                        0 <= incoming <= 10**9 and 0 <= outgoing <= 10**9 and
                        incoming + outgoing > 0):
                    input_tokens += incoming
                    output_tokens += outgoing
                else:
                    usage_known = False
            else:
                usage_known = False
    if sid is None or pending_retry:
        _reject('OPENCODE_OUTPUT_INCOMPLETE')
    output_text = ''.join(text)
    usage = (None if not usage_known or step_finishes == 0 else {
        'prompt_tokens': input_tokens,
        'completion_tokens': output_tokens,
        'total_tokens': input_tokens + output_tokens,
    })
    return sid, output_text or None, usage


def summarize_events(raw, *, step_limit=DEFAULT_AGENT_STEPS):
    """Return a bounded integer summary of the valid JSON event prefix."""
    try:
        step_limit_value = _validate_steps(step_limit)
    except Exception:
        step_limit_value = DEFAULT_AGENT_STEPS
    if type(raw) is not bytes:
        events = []
    else:
        try:
            events, _ = _json_event_prefix(raw)
        except Exception:
            events = []
    event_counts = {}
    step_finishes = 0
    text_chars = 0
    tool_use_count = 0
    edit_tool_uses = 0
    edited_files = set()
    for event in events:
        event_type = event.get('type') if type(event) is dict else None
        if event_type == 'step_start':
            event_counts['step_start'] = event_counts.get('step_start', 0) + 1
        elif event_type == 'step_finish':
            event_counts['step_finish'] = event_counts.get('step_finish', 0) + 1
            step_finishes += 1
        elif event_type == 'text':
            event_counts['text'] = event_counts.get('text', 0) + 1
            part = event.get('part')
            value = part.get('text') if type(part) is dict else event.get('text')
            if type(value) is str:
                text_chars += len(value)
        elif event_type == 'tool_use':
            event_counts['tool_use'] = event_counts.get('tool_use', 0) + 1
            tool_use_count += 1
            part = event.get('part')
            tool = part.get('tool') if type(part) is dict else None
            if tool in ('edit', 'write', 'patch'):
                edit_tool_uses += 1
                state = part.get('state') if type(part) is dict else None
                input_state = state.get('input') if type(state) is dict else None
                file_path = input_state.get('filePath') if type(input_state) is dict else None
                if type(file_path) is str:
                    edited_files.add(file_path)
        elif event_type == 'error':
            event_counts['error'] = event_counts.get('error', 0) + 1
        elif event_type == 'retry':
            event_counts['retry'] = event_counts.get('retry', 0) + 1
        else:
            event_counts['other'] = event_counts.get('other', 0) + 1
    return {
        'event_counts': {key: count for key, count in event_counts.items() if count},
        'step_finishes': step_finishes,
        'step_limit': step_limit_value,
        'text_chars': text_chars,
        'tool_use_count': tool_use_count,
        'edit_tool_uses': edit_tool_uses,
        'edited_file_count': len(edited_files),
    }


def _version(executable):
    started = time.monotonic()
    deadline = started + VERSION_TIMEOUT_SECONDS
    lifecycle = CLIProcessLifecycle('opencode-cli', deadline=deadline + 3)
    process = None
    output = bytearray()
    try:
        with lifecycle:
            selector = None
            try:
                try:
                    process = subprocess.Popen([executable, '--version'], stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False,
                        env={'PATH': '/usr/bin:/bin:/usr/sbin:/sbin',
                             'HOME': os.path.realpath(os.path.expanduser('~'))},
                        close_fds=True, start_new_session=True, bufsize=0)
                    lifecycle.own(process)
                except Exception:
                    _reject('OPENCODE_RUNTIME_UNAVAILABLE')
                selector = selectors.DefaultSelector()
                os.set_blocking(process.stdout.fileno(), False)
                selector.register(process.stdout, selectors.EVENT_READ)
                while selector.get_map():
                    lifecycle.check()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        _reject('OPENCODE_TIMEOUT')
                    for key, _ in selector.select(min(remaining, 0.1)):
                        try:
                            chunk = os.read(key.fileobj.fileno(),
                                            MAX_VERSION_OUTPUT_BYTES + 1 - len(output))
                        except (BlockingIOError, InterruptedError):
                            continue
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        output.extend(chunk)
                        if len(output) > MAX_VERSION_OUTPUT_BYTES:
                            _reject('OPENCODE_VERSION_OUTPUT_TOO_LARGE')
                _await_exit_without_reap(process, deadline=deadline)
            finally:
                if selector is not None:
                    selector.close()
                if process is not None and process.stdout is not None:
                    process.stdout.close()
    except DirectOpenCodeError:
        raise
    except Exception:
        _reject('OPENCODE_RUNTIME_UNAVAILABLE')
    value = bytes(output).decode('utf-8', 'replace').strip()
    if (not lifecycle.cleanup_confirmed or process is None or process.returncode != 0 or
            _VERSION.match(value) is None):
        _reject('OPENCODE_VERSION_UNSUPPORTED')
    return value


def _fire_delivered(delivered_callback):
    """Call delivered_callback once; its DirectOpenCodeError passes through."""
    if delivered_callback is None:
        return
    try:
        delivered_callback()
    except DirectOpenCodeError:
        raise
    except Exception:
        _reject('OPENCODE_DELIVERY_CALLBACK_FAILED')


def _cli_arguments(model):
    """The CLI arguments after the executable, for the Mac and the host."""
    return ('run', '--standalone', '--model', model, '--agent', AGENT,
            '--format', 'json', '--title', 'llmtool-task-developer')


def _remote_account_name(host_entry, account_name):
    """Return the account name the remote run requires for an OpenCode Task.

    A host entry always lists the Claude accounts it knows. An OpenCode run
    binds the sign-in directory and never an account's config directory, so it
    needs none of them; when the caller names none, the first listed name only
    satisfies the shared remote-run request.
    """
    if type(account_name) is str:
        return account_name
    if isinstance(host_entry, Mapping):
        config_dirs = host_entry.get('config_dirs')
        if isinstance(config_dirs, Mapping):
            names = sorted(name for name in config_dirs if type(name) is str)
            if names:
                return names[0]
    return None


def _remote_launch_state(remote):
    """The remote result's own launch state; a missing one is never not-started."""
    state = remote.get('launch_state') if type(remote) is dict else None
    return state if state in _REMOTE_LAUNCH_STATES else _REMOTE_UNCERTAIN


def _remote_code(remote):
    """The remote result's own fixed code, else a fixed invalid-result code."""
    code = remote.get('code') if type(remote) is dict else None
    if type(code) is not str or _FIXED_CODE.fullmatch(code) is None:
        return 'OPENCODE_REMOTE_RESULT_INVALID'
    return code


def _remote_fallback_reason(remote):
    """Name why a remote attempt may be remade on the Mac, else None.

    Only a result that proves nothing started on the host may be remade: the
    connection failed or time ran out before its process transport. A host that
    was reached and refused, a launched run and an uncertain launch never can.
    """
    if type(remote) is not dict:
        return None
    if _remote_launch_state(remote) != _REMOTE_NOT_LAUNCHED:
        return None
    code = _remote_code(remote)
    if code in _REMOTE_UNREACHABLE_CODES:
        return _REMOTE_UNREACHABLE_FALLBACK
    if (code == 'REMOTE_REMOVAL_UNCONFIRMED' and
            remote.get('removal') in _REMOTE_UNREACHABLE_REMOVALS):
        # A prepare whose connection failed also fails its removal attempt,
        # so the caller sees REMOTE_REMOVAL_UNCONFIRMED; nothing started.
        return _REMOTE_UNREACHABLE_FALLBACK
    return None


def _no_free_place(launch_state, code):
    """True when the host only refused the run because no place is free.

    The refusal itself must prove that this run started nothing there.
    """
    return launch_state == _REMOTE_NOT_LAUNCHED and code in _REMOTE_NO_FREE_PLACE_CODES


def _name_full_host_fallback(exc, fallback_reason):
    """Name on a Mac run's error that a full host sent it there; return it."""
    if fallback_reason in (_REMOTE_FULL_FALLBACK,
                           _REMOTE_FULL_OR_UNREACHABLE_FALLBACK):
        exc.executed_on = 'MAC'
        exc.fallback_reason = fallback_reason
    return exc


def _remote_error(remote, *, source_bytes, source_file_count,
                  source_manifest_sha256, task_id, run_id, started_at, ended_at,
                  elapsed_ms, fallback_reason=None, host=None, commands=None,
                  commands_code=None, test_requests=None):
    """Build the caller's error from the remote run's own result."""
    launch_state = _remote_launch_state(remote)
    stopped_run = None
    if launch_state == _REMOTE_LAUNCHED and _remote_code(remote) == 'REMOTE_RUN_TIMEOUT':
        stopped_run = remote.get('stopped_run')
        if commands is not None:
            commands = remote.get('stop_commands', commands)
    return DirectOpenCodeError(
        _remote_code(remote),
        # An uncertain launch was not proved not to start: never report it as
        # not started.
        attempted=launch_state != _REMOTE_NOT_LAUNCHED,
        cleanup_status=('CONFIRMED' if type(remote) is dict and
                        remote.get('process_cleanup_confirmed') is True
                        else 'UNKNOWN'),
        elapsed_ms=elapsed_ms,
        source_bytes=source_bytes,
        source_file_count=source_file_count,
        source_manifest_sha256=source_manifest_sha256,
        task_id=task_id,
        run_id=run_id,
        started_at=started_at,
        ended_at=ended_at,
        launch_state=launch_state,
        fallback_reason=fallback_reason,
        executed_host=(host if launch_state != _REMOTE_NOT_LAUNCHED else None),
        commands=commands if launch_state == _REMOTE_LAUNCHED else None,
        stopped_run=stopped_run,
        commands_code=commands_code,
        sandbox_evidence=_remote_sandbox_evidence(remote),
        test_requests=test_requests,
        underlying_code=(remote.get('underlying_code') if type(remote) is dict else None),
    )


def _storable_exit_code(code):
    """#4410: the exit code when the TaskStore accepts it, else None."""
    if (type(code) is int and
            _STORED_EXIT_CODE_MIN <= code <= _STORED_EXIT_CODE_MAX):
        return code
    return None


def _provider_failure_facts(code, *, exit_code, stdout, stderr,
                            provider_evidence, stdout_sha256, event_summary=None):
    """#4410: what the provider step of a remote run keeps of its own failure.

    Made on the Mac where the raw streams are read, as the Mac run makes them:
    the stderr excerpt is developer_stderr.safe_excerpt's screened, bounded
    text, and only it, the output hash, the storable exit code and the session
    seen in the output are kept; the raw streams are not.
    """
    return {
        'code': code,
        'process_exit_code': _storable_exit_code(exit_code),
        'stdout_sha256': stdout_sha256,
        'stderr_excerpt': developer_stderr.safe_excerpt(stderr),
        'native_session_id': _observed_native_session(stdout),
        'provider_evidence': provider_evidence,
        'event_summary': event_summary,
    }


def _attach_provider_failure(exc, remote, facts):
    """#4410: put the provider step's failure facts on a remote run's error.

    Only a launched remote failure whose own code is the code the provider
    step raised gets them (the model of the Claude remote route); a failure
    with another code (cleanup, removal) or a run whose provider step never
    ran keeps nothing, as before.
    """
    if (facts is None or type(remote) is not dict or remote.get('ok') is True or
            _remote_launch_state(remote) != _REMOTE_LAUNCHED or
            _remote_code(remote) != facts['code']):
        return exc
    exc.process_exit_code = facts['process_exit_code']
    exc.stdout_sha256 = facts['stdout_sha256']
    exc.stderr_excerpt = facts['stderr_excerpt']
    exc.native_session_id = facts['native_session_id']
    exc.provider_evidence = facts['provider_evidence']
    if facts['event_summary'] is not None:
        exc.event_summary = facts['event_summary']
    return exc


def _remote_sandbox_evidence(remote):
    """#4139: the remote result's own sandbox evidence, else None."""
    from . import remote_developer_run as remote_run
    if type(remote) is not dict:
        return None
    return remote_run.received_sandbox_evidence(
        remote.get(remote_run.SANDBOX_EVIDENCE_KEY))


def _run_remote(*, host_entry, root, read_paths, write_paths, payload, config,
                model, steps, timeout_seconds, head_sha, ref, account_name,
                dispatch_store, dispatch_task_id, prelaunch_validate,
                spawn_authorization, source_bytes, source_file_count,
                source_manifest_sha256, source_manifest,
                dir_transport=None, process_transport=None,
                authorized=False, run_id=None, command_tool=False,
                commands_code=None, selection=None, position=0,
                required_points=None, record_decision=None):
    """Run the same OpenCode Task through the remote run (#3987).

    Every pre-start refusal of a run on the Mac has already happened; this adds
    the dispatch and spawn authorizations, then exactly one remote run. The
    host gets the Task's own settings and prompt, and the returned CLI output
    is parsed by the same event parser as a run on the Mac.

    ``authorized`` (#4028) is True only after an earlier named host proved that
    it started nothing: this attempt keeps that one authorization and its
    ``run_id``, and every other check still runs.
    """
    from . import remote_developer_run as remote_run
    from .developer_routes.base import RouteError

    # The same pre-start gates as the Mac run, still before any connection.
    try:
        valid = prelaunch_validate()
    except Exception:
        _reject('OPENCODE_D6_BINDING_CHANGED')
    if valid is not True:
        _reject('OPENCODE_D6_BINDING_CHANGED')
    if not authorized:
        try:
            worker_dispatch.authorize_dispatch(
                dispatch_store, dispatch_task_id, 'opencode-developer', 'DISPATCH')
        except worker_dispatch.WorkerDispatchDenied as exc:
            raise DirectOpenCodeError(exc.dispatch_code) from None
        run_id = _observed_run_id(dispatch_store, dispatch_task_id)
        if spawn_authorization is not None:
            try:
                spawn_authorization()
            except Exception:
                _reject('OPENCODE_SPAWN_AUTHORIZATION_REFUSED')
    _, _, current_manifest_sha256, current_manifest = _screen_sources(
        root, read_paths)
    if (current_manifest_sha256 != source_manifest_sha256 or
            current_manifest != source_manifest):
        _reject('OPENCODE_SOURCE_CHANGED')

    remote_executable = (host_entry.get('executable')
                         if isinstance(host_entry, Mapping) else None)
    host_name = host_entry.get('host') if isinstance(host_entry, Mapping) else None
    commands = None
    if command_tool and host_name:
        # Both agent and global permissions share this run's fresh rule list.
        # The action is the one the installed CLI's version 2 settings know for
        # running a command; the earlier name never appears.
        config['permissions'].append({
            'action': opencode_run_commands.COMMAND_ACTION,
            'resource': '*', 'effect': 'allow'})
        commands = []
    cli_arguments = _cli_arguments(model)
    started = time.monotonic()
    started_at = _utc_now()
    # #4410: the provider step's own failure facts, remembered on the Mac
    # beside the remote run; never the raw streams.
    provider_failure = {'facts': None}

    def run_fn(runner, mapper):
        del mapper
        provider_failure['facts'] = None
        try:
            code, stdout, stderr = runner(
                [remote_executable, *cli_arguments], str(root), None,
                timeout_seconds)
        except (TimeoutError, subprocess.TimeoutExpired, RouteError):
            raise
        except Exception:
            raise RouteError('OPENCODE_REMOTE_CALL_FAILED') from None
        if (type(code) is not int or type(stdout) is not bytes or
                type(stderr) is not bytes):
            raise RouteError('OPENCODE_REMOTE_RESULT_INVALID')
        if commands is not None:
            commands.extend(opencode_run_commands.collect_commands(_json_event_prefix(stdout)[0]))
        if code != 0:
            failure_code = (_classify_provider_error(stdout, stderr=stderr) or
                            'OPENCODE_PROVIDER_FAILED')
            evidence = exit_condition_evidence(code, failure_code)
            provider_failure['facts'] = _provider_failure_facts(
                failure_code, exit_code=code, stdout=stdout, stderr=stderr,
                provider_evidence=evidence,
                stdout_sha256=(hashlib.sha256(stdout).hexdigest()
                               if stdout else None))
            raise RouteError(failure_code, provider_evidence=evidence)
        try:
            session_id, text, usage = parse_json_events(stdout, step_limit=steps)
        except DirectOpenCodeError as exc:
            provider_failure['facts'] = _provider_failure_facts(
                exc.direct_opencode_code, exit_code=code, stdout=stdout,
                stderr=stderr, provider_evidence=exc.provider_evidence,
                stdout_sha256=hashlib.sha256(stdout).hexdigest(),
                event_summary=summarize_events(stdout, step_limit=steps))
            raise RouteError(exc.direct_opencode_code,
                             provider_evidence=exc.provider_evidence) from None
        return {
            'exit_code': code,
            'session_id': session_id,
            'text': text,
            'usage': usage,
            'usage_source': 'CLI_REPORTED' if usage is not None else 'UNKNOWN',
            'stdout': stdout,
            'stderr': stderr,
            'stdout_sha256': hashlib.sha256(stdout).hexdigest(),
            'event_summary': summarize_events(stdout, step_limit=steps),
            'provider_evidence': step_usage_evidence(_json_event_prefix(stdout)[0]),
        }

    from . import place_run, test_request_offer
    offer = test_request_offer.options(
        selection, position, host_entry, head_sha, read_paths, write_paths, dir_transport)
    prepared = place_run.PreparedExecutor(
        host_entry=host_entry,
        account_name=_remote_account_name(host_entry, account_name),
        run_fn=run_fn,
        cli='opencode',
        opencode_settings=config,
        required_points=required_points,
        dir_transport=dir_transport,
        process_transport=process_transport,
        **offer,
    )
    record = place_run.run(place_run.RunRequest(
        role='opencode-developer', route='opencode', d6_root=root,
        head_sha=head_sha, ref=ref, write_paths=tuple(write_paths),
        prompt=payload, bounds={
            'wall_seconds': timeout_seconds,
            'prompt_bytes': remote_run.DEFAULT_MAX_PROMPT_BYTES,
            'stdout_bytes': remote_run.MAX_STDOUT_BYTES,
            'stderr_bytes': remote_run.MAX_STDERR_BYTES,
            'changed_entries': remote_run.DEFAULT_MAX_ENTRIES,
            'changed_bytes': remote_run.DEFAULT_MAX_TOTAL_BYTES,
        }), prepared)
    if 'remote' not in record and record['launch_state'] == place_run.NOT_LAUNCHED:
        raise DirectOpenCodeError(record['code'], launch_state=record['launch_state'],
                                  refused_before_host=True)
    remote = record.get('remote', record)
    test_requests = test_request_offer.reported(remote, offer)
    elapsed = max(0, int((time.monotonic() - started) * 1000))
    ended_at = _utc_now()
    launch_state = _remote_launch_state(remote)
    proof_error = None
    if required_points and not _no_free_place(launch_state, _remote_code(remote)):
        from .developer_place_selection import HOST_PROOF_INVALID

        decision = selection.decide_from_host(
            position, _remote_sandbox_evidence(remote), launch_state)
        try:
            if record_decision(decision) is False:
                proof_error = 'COMMAND_RECORD_UNAVAILABLE'
        except (LLMToolError, OSError, ValueError):
            proof_error = 'COMMAND_RECORD_UNAVAILABLE'
        if launch_state == _REMOTE_LAUNCHED and not decision.enabled:
            proof_error = proof_error or decision.refusal or HOST_PROOF_INVALID
    result = remote.get('result') if type(remote) is dict else None
    if (proof_error or type(remote) is not dict or remote.get('ok') is not True or
            launch_state != _REMOTE_LAUNCHED or type(result) is not dict):
        error = _remote_error(
            remote, source_bytes=source_bytes,
            source_file_count=source_file_count,
            source_manifest_sha256=source_manifest_sha256,
            task_id=dispatch_task_id, run_id=run_id, started_at=started_at,
            ended_at=ended_at, elapsed_ms=elapsed,
            fallback_reason=_remote_fallback_reason(remote), host=host_name,
            test_requests=test_requests,
            commands=commands, commands_code=commands_code)
        if proof_error:
            error.direct_opencode_code = proof_error
            raise error
        raise _attach_provider_failure(error, remote, provider_failure['facts'])
    raw = result.get('stdout') if type(result.get('stdout')) is bytes else b''
    stderr = result.get('stderr') if type(result.get('stderr')) is bytes else b''
    events = _json_event_prefix(raw)[0]
    return DirectResult(
        result.get('exit_code') if type(result.get('exit_code')) is int else 0,
        result.get('session_id') if type(result.get('session_id')) is str else None,
        result.get('text') if type(result.get('text')) is str else None,
        result.get('usage') if type(result.get('usage')) is dict else None,
        (result.get('usage_source') if type(result.get('usage_source')) is str
         else 'UNKNOWN'),
        (result.get('stdout_sha256') if type(result.get('stdout_sha256')) is str
         else hashlib.sha256(raw).hexdigest()),
        elapsed,
        'CONFIRMED',
        'UNKNOWN',
        source_bytes, source_file_count, source_manifest_sha256,
        dispatch_task_id, run_id, started_at, ended_at,
        event_summary=(result.get('event_summary')
                       if type(result.get('event_summary')) is dict else None),
        provider_evidence=(result.get('provider_evidence')
                           if type(result.get('provider_evidence')) is dict else None),
        stderr_excerpt=developer_stderr.safe_excerpt(stderr),
        launch_state=launch_state,
        executed_on='HOST',
        executed_host=host_name,
        commands=commands,
        final_reply=_final_reply(events),
        commands_code=commands_code,
        test_requests=test_requests,
        sandbox_evidence=_remote_sandbox_evidence(remote),
    )


def run(*, root, read_paths, write_paths, prompt, prelaunch_validate,
        dispatch_store=None, dispatch_task_id=None,
        launch_callback=None, delivered_callback=None, spawn_authorization=None,
        timeout_seconds=None, executable=None, model=MODEL,
        steps=DEFAULT_AGENT_STEPS,
        workflow_grant_base_commit=None, workflow_grant_issue=None,
        host_entry=None, head_sha=None, ref=None, account_name=None,
        dir_transport=None, process_transport=None, more_host_entries=(),
        overflow_to_local=False, selection=None, record_decision=None):
    """Invoke one bounded OpenCode run in the existing D6 task worktree.

    timeout_seconds None uses the opencode route default_timeout; a given value
    must pass resolve_route_timeout (route max_timeout, hard cap 18000). A
    refusal raises the resolver code before any provider process starts.

    workflow_grant_base_commit and workflow_grant_issue carry the Task base
    commit and Issue for the W1 workflow-file grant. A .github/workflows path
    is accepted for read or write only when that module grants that exact path
    for that mode; all other path rules and refusals are unchanged.

    host_entry (optional, #3987) runs the same Task on that remote host through
    the remote run instead of on the Mac. head_sha and ref name the commit the
    remote run prepares (the caller's remote run identity); account_name may be
    omitted because an OpenCode run uses no Claude account, only the host
    entry's sign-in directory. dir_transport and process_transport are test
    seams for the remote run. Every pre-start refusal of a run on the Mac is
    still made, before any connection. Without host_entry the run is the
    unchanged Mac run. (#3987) When the remote attempt cannot reach its host
    and its own launch state proves that nothing started there, the same Task
    is remade on the Mac in this same call, keeping the attempt's one dispatch
    authorization; a launched or uncertain attempt is never remade. The result
    then names where it ran and why it fell back.

    more_host_entries (optional, #4028) are the hosts named after host_entry,
    in order. The run goes to the next one only when the host before it has no
    free place or is proven unreachable, with proof that nothing started there;
    any other outcome ends the call. The Mac fallback needs every named host
    proven unreachable; when any of them was full, the first such refusal is
    raised instead. All attempts share the one dispatch authorization.

    overflow_to_local (optional, #3987) True lets the Mac take the run when every
    named host either has no free place or is proven unreachable, instead of
    raising that refusal. The proof is unchanged: any attempt that launched or
    may have launched ends the call.

    The command tool on a host comes from the selection's decision or the
    host's proof points; each deployment host must prove its own command
    request. Without either, commands stay off. Both paths keep the source
    screen.

    delivered_callback (optional, no arguments) is called once at the delivery
    boundary (#1502 WP-F design section 2.2 step 5): after os.write has
    accepted every prompt byte and the stdin pipe has closed without error.
    A write or close error, or a loop that ends before that point, refuses
    with OPENCODE_PROMPT_DELIVERY_INCOMPLETE. A DirectOpenCodeError the
    callback raises keeps its code; any other exception gives
    OPENCODE_DELIVERY_CALLBACK_FAILED. Either way the process is stopped and
    no result is returned. (A remote run has no local prompt pipe; the remote
    result decides delivery.)
    """
    validate_model(model)
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        _reject('OPENCODE_WORKTREE_INVALID')
    _valid_paths(root, read_paths, write_paths,
                 workflow_grant_base_commit=workflow_grant_base_commit,
                 workflow_grant_issue=workflow_grant_issue)
    max_prompt_bytes = resolved_max_prompt_bytes()
    payload = _screen_prompt(prompt, max_prompt_bytes)
    source_bytes, source_file_count, source_manifest_sha256, source_manifest = \
        _screen_sources(root, read_paths)
    if not callable(prelaunch_validate):
        _reject('OPENCODE_D6_BINDING_CHANGED')
    if delivered_callback is not None and not callable(delivered_callback):
        _reject('OPENCODE_DELIVERY_CALLBACK_INVALID')
    if dispatch_store is None or type(dispatch_task_id) is not str:
        _reject('WORKER_DISPATCH_CONTEXT_UNAVAILABLE')
    timeout_seconds = resolved_timeout(timeout_seconds)
    fallback_reason = None
    fallback_run_id = None
    no_free_place = None
    hosts = () if host_entry is None else (host_entry, *more_host_entries)
    deployed = selection is not None and selection.view is not None
    sources_ok = None
    commands_code = None

    def commands_for(position, points=None):
        nonlocal sources_ok
        decision = selection.decide(position) if selection is not None and not points else None
        if decision is not None and decision.refusal:
            record_decision(decision)
            _reject(decision.refusal)
        wanted = decision.enabled if decision is not None else bool(points)
        if wanted and sources_ok is None:
            sources_ok = _command_sources_ok(root, head_sha)
        withheld = COMMANDS_WITHHELD_CODE if wanted and not sources_ok else None
        if decision is not None and (position or withheld):
            record_decision(decision, withheld)
        if deployed and withheld:
            _reject(withheld)
        return wanted and not withheld, withheld

    if deployed:
        from .developer_place_selection import HOST_PROOF_INVALID, NEEDS_PROOF

    for position, entry in enumerate(hosts):
        points = None
        if deployed and selection.command_need(position) == NEEDS_PROOF:
            points = selection.required_points(position)
            if not points:
                _reject(HOST_PROOF_INVALID)
            if not callable(record_decision):
                _reject('COMMAND_RECORD_UNAVAILABLE')
        command_tool, commands_code = commands_for(position, points)
        try:
            return _run_remote(
                host_entry=entry, root=root, read_paths=read_paths,
                write_paths=write_paths, payload=payload,
                config=configuration(read_paths=read_paths,
                                     write_paths=write_paths, model=model,
                                     steps=steps),
                model=model, steps=steps, timeout_seconds=timeout_seconds,
                head_sha=head_sha, ref=ref, account_name=account_name,
                dispatch_store=dispatch_store, dispatch_task_id=dispatch_task_id,
                prelaunch_validate=prelaunch_validate,
                spawn_authorization=spawn_authorization,
                source_bytes=source_bytes,
                source_file_count=source_file_count,
                source_manifest_sha256=source_manifest_sha256,
                source_manifest=source_manifest,
                dir_transport=dir_transport, process_transport=process_transport,
                authorized=position > 0, run_id=fallback_run_id,
                selection=selection, position=position,
                required_points=points, record_decision=record_decision,
                command_tool=command_tool, commands_code=commands_code)
        except DirectOpenCodeError as exc:
            run_stop = developer_run_stop.current()
            if run_stop is not None and run_stop.requested:
                raise
            # #3987: only a connection failure or a timeout that proved nothing
            # started on the host is remade on the Mac, in this same call. The
            # remote attempt already authorized the Task once and started no
            # process there, so the Mac run keeps that one authorization.
            # #4028: a host with no free place also lets the next named host
            # try, under the same one authorization, but the Mac only when
            # overflow_to_local is on (below).
            if _no_free_place(exc.launch_state, exc.direct_opencode_code):
                if no_free_place is None:
                    no_free_place = exc
            elif deployed or exc.fallback_reason is None:
                raise
            else:
                fallback_reason = exc.fallback_reason
            fallback_run_id = exc.run_id
    if no_free_place is not None:
        if overflow_to_local is not True:
            raise no_free_place
        fallback_reason = (_REMOTE_FULL_FALLBACK if fallback_reason is None
                           else _REMOTE_FULL_OR_UNREACHABLE_FALLBACK)
    local_commands, _ = commands_for(len(hosts))
    executable = executable or shutil.which('opencode')
    if not executable or not os.path.isabs(executable):
        _reject('OPENCODE_RUNTIME_UNAVAILABLE')
    version = _version(executable)
    _, _, current_manifest_sha256, current_manifest = _screen_sources(
        root, read_paths)
    if (current_manifest_sha256 != source_manifest_sha256 or
            current_manifest != source_manifest):
        _reject('OPENCODE_SOURCE_CHANGED')
    config = configuration(read_paths=read_paths, write_paths=write_paths,
                           model=model, steps=steps)
    if local_commands:
        config['permissions'].append({
            'action': opencode_run_commands.COMMAND_ACTION,
            'resource': '*', 'effect': 'allow'})
    config_text = json.dumps(config, ensure_ascii=True, sort_keys=True,
                             separators=(',', ':'), allow_nan=False)
    from . import place_run

    def run_local(prompt_bytes, limits, launched):
        return _run_local(
            root=root, executable=executable, config_text=config_text, model=model,
            steps=steps, version=version, payload=prompt_bytes, limits=limits,
            launched=launched, prelaunch_validate=prelaunch_validate,
            dispatch_store=dispatch_store, dispatch_task_id=dispatch_task_id,
            spawn_authorization=spawn_authorization, launch_callback=launch_callback,
            delivered_callback=delivered_callback, fallback_reason=fallback_reason,
            fallback_run_id=fallback_run_id, commands_code=commands_code,
            source_bytes=source_bytes, source_file_count=source_file_count,
            source_manifest_sha256=source_manifest_sha256)

    def local_error_code(exc):
        return (exc.direct_opencode_code if isinstance(exc, DirectOpenCodeError)
                else place_run.PLACE_RUN_EXECUTOR_FAILED)

    executor = place_run.DirectLocalExecutor(run_local, error_code=local_error_code)
    record = developer_run_stop.local_call(place_run.run, place_run.RunRequest(
        role='opencode-developer', route='opencode', d6_root=root,
        head_sha=head_sha, ref=ref, write_paths=write_paths, prompt=payload,
        bounds={
            'wall_seconds': timeout_seconds,
            'prompt_bytes': max_prompt_bytes,
            'stdout_bytes': MAX_OUTPUT_BYTES,
            'stderr_bytes': MAX_STDERR_BYTES,
            'changed_entries': MAX_TASK_PATHS,
            'changed_bytes': MAX_DIFF_BYTES,
        }), executor)
    if record.get('error') is not None:
        raise record['error']
    if not record['ok']:
        _reject(record['code'])
    return record['output']


def _run_local(*, root, executable, config_text, model, steps, version, payload,
               limits, launched, prelaunch_validate, dispatch_store, dispatch_task_id,
               spawn_authorization, launch_callback, delivered_callback, fallback_reason,
               fallback_run_id, commands_code, source_bytes, source_file_count,
               source_manifest_sha256):
    started = time.monotonic()
    started_at = None
    run_id = fallback_run_id
    work_deadline = started + limits['wall_seconds']
    cleanup_deadline = work_deadline + 3
    stdout, stderr = bytearray(), bytearray()
    offset = 0
    process = None
    cleanup = 'UNKNOWN'
    with tempfile.TemporaryDirectory(prefix='llmtool-opencode-config-') as config_dir:
        os.chmod(config_dir, 0o700)
        config_file = Path(config_dir) / 'opencode.json'
        try:
            fd = os.open(config_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                stream.write(config_text)
                stream.flush()
                os.fsync(stream.fileno())
        except OSError:
            _reject('OPENCODE_CONFIG_UNAVAILABLE')
        env = _safe_environment(config_file, config_dir)
        argv = [executable, 'run', '--standalone', '--model', model, '--agent', AGENT,
                '--format', 'json', '--title', 'llmtool-task-developer']
        lifecycle = CLIProcessLifecycle('opencode-cli', deadline=cleanup_deadline)
        try:
            with lifecycle:
                selector = None
                try:
                    try:
                        valid = prelaunch_validate()
                    except Exception:
                        _reject('OPENCODE_D6_BINDING_CHANGED')
                    if valid is not True:
                        _reject('OPENCODE_D6_BINDING_CHANGED')
                    # #3987: a Mac run after an unreachable or full remote attempt
                    # reuses that attempt's one dispatch authorization and spawn
                    # check; every other check below still runs.
                    if fallback_reason is None:
                        try:
                            worker_dispatch.authorize_dispatch(
                                dispatch_store, dispatch_task_id, 'opencode-developer', 'DISPATCH')
                        except worker_dispatch.WorkerDispatchDenied as exc:
                            raise DirectOpenCodeError(exc.dispatch_code) from None
                        run_id = _observed_run_id(dispatch_store, dispatch_task_id)
                        if spawn_authorization is not None:
                            try:
                                spawn_authorization()
                            except Exception:
                                _reject('OPENCODE_SPAWN_AUTHORIZATION_REFUSED')
                    try:
                        process = subprocess.Popen(argv, cwd=str(root), env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, bufsize=0, shell=False,
                            close_fds=True, start_new_session=True)
                        launched()
                        started_at = _utc_now()
                        lifecycle.own(process)
                    except Exception:
                        _reject('OPENCODE_RUNTIME_UNAVAILABLE')
                    if launch_callback is not None:
                        try:
                            from .codex_direct_developer import process_start_time
                            launch_callback(process.pid, process_start_time(process.pid),
                                            os.getpgid(process.pid))
                        except Exception:
                            _reject('OPENCODE_LAUNCH_RECORD_REJECTED')
                    selector = selectors.DefaultSelector()
                    for stream, name in ((process.stdout, 'stdout'),
                                         (process.stderr, 'stderr')):
                        os.set_blocking(stream.fileno(), False)
                        selector.register(stream, selectors.EVENT_READ, name)
                    os.set_blocking(process.stdin.fileno(), False)
                    selector.register(process.stdin, selectors.EVENT_WRITE, 'stdin')
                    delivered = False
                    denial_line_start = 0
                    while selector.get_map():
                        lifecycle.check()
                        remaining = work_deadline - time.monotonic()
                        if remaining <= 0:
                            _reject('OPENCODE_TIMEOUT')
                        for key, _ in selector.select(min(remaining, 0.1)):
                            if key.data == 'stdin':
                                try:
                                    written = os.write(key.fileobj.fileno(),
                                                       payload[offset:offset + 8192])
                                except (BlockingIOError, InterruptedError):
                                    # Pipe full or interrupted: nothing accepted; retry.
                                    continue
                                except OSError:
                                    # #1502 WP-F: a failed write (including
                                    # BrokenPipeError) is never delivery.
                                    _reject('OPENCODE_PROMPT_DELIVERY_INCOMPLETE')
                                if type(written) is not int or written < 0:
                                    _reject('OPENCODE_PROMPT_DELIVERY_INCOMPLETE')
                                offset += written
                                if offset >= len(payload):
                                    selector.unregister(key.fileobj)
                                    try:
                                        key.fileobj.close()
                                    except OSError:
                                        _reject('OPENCODE_PROMPT_DELIVERY_INCOMPLETE')
                                    # Delivery boundary: the whole prompt is in
                                    # the provider's own stdin pipe.
                                    delivered = True
                                    _fire_delivered(delivered_callback)
                                continue
                            try:
                                chunk = os.read(key.fileobj.fileno(), 8192)
                            except (BlockingIOError, InterruptedError):
                                continue
                            if not chunk:
                                selector.unregister(key.fileobj)
                                continue
                            destination = stdout if key.data == 'stdout' else stderr
                            cap = limits['stdout_bytes' if key.data == 'stdout' else 'stderr_bytes']
                            chunk_start = len(stdout) if key.data == 'stdout' else 0
                            if len(destination) + len(chunk) > cap:
                                _reject('OPENCODE_OUTPUT_TOO_LARGE' if key.data == 'stdout'
                                        else 'OPENCODE_STDERR_TOO_LARGE')
                            destination.extend(chunk)
                            if key.data == 'stdout':
                                scan_from = 0
                                while True:
                                    end = chunk.find(b'\n', scan_from)
                                    if end < 0:
                                        break
                                    line_end = chunk_start + end + 1
                                    complete = bytes(stdout[denial_line_start:line_end])
                                    denial_line_start = line_end
                                    scan_from = end + 1
                                    if _has_structured_tool_denial(complete):
                                        _reject('TOOL_DENIED')
                    if not delivered:
                        _reject('OPENCODE_PROMPT_DELIVERY_INCOMPLETE')
                    _await_exit_without_reap(process, deadline=work_deadline)
                finally:
                    if selector is not None:
                        selector.close()
                    if process is not None:
                        for stream in (process.stdin, process.stdout, process.stderr):
                            if stream is not None:
                                try:
                                    stream.close()
                                except OSError:
                                    pass
            cleanup = 'CONFIRMED' if lifecycle.cleanup_confirmed else 'UNKNOWN'
        except DirectOpenCodeError as exc:
            cleanup = 'CONFIRMED' if lifecycle.cleanup_confirmed else 'UNKNOWN'
            _name_full_host_fallback(exc, fallback_reason)
            exc.cleanup_status = cleanup
            exc.stderr_excerpt = developer_stderr.safe_excerpt(bytes(stderr))
            exc.attempted = process is not None
            exc.process_exit_code = (process.returncode if process is not None and
                                     process.returncode is not None else None)
            exc.stdout_sha256 = (hashlib.sha256(bytes(stdout)).hexdigest()
                                 if stdout else None)
            exc.elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
            exc.source_bytes = source_bytes
            exc.source_file_count = source_file_count
            exc.source_manifest_sha256 = source_manifest_sha256
            exc.task_id = dispatch_task_id
            exc.run_id = run_id
            exc.started_at = started_at
            exc.ended_at = _utc_now() if started_at is not None else None
            exc.native_session_id = _observed_native_session(bytes(stdout))
            exc.commands_code = commands_code
            exc.stopped_before_prompt = (
                exc.attempted and cleanup == 'CONFIRMED' and
                type(exc.process_exit_code) is int and exc.process_exit_code != 0 and
                offset == 0 and not stdout and not stderr)
            raise
        except BaseException as exc:
            cleanup = 'CONFIRMED' if lifecycle.cleanup_confirmed else 'UNKNOWN'
            try:
                exc._llmtool_direct_opencode_execution = {
                    'process_exit_code': (process.returncode if process is not None else None),
                    'stdout_sha256': (hashlib.sha256(bytes(stdout)).hexdigest()
                                      if stdout else None),
                    'elapsed_ms': max(0, int((time.monotonic() - started) * 1000)),
                    'cleanup_status': cleanup,
                    'source_bytes': source_bytes,
                    'source_file_count': source_file_count,
                    'source_manifest_sha256': source_manifest_sha256,
                    'task_id': dispatch_task_id,
                    'run_id': run_id,
                    'started_at': started_at,
                    'ended_at': _utc_now() if started_at is not None else None,
                    'native_session_id': _observed_native_session(bytes(stdout)),
                }
            except Exception:
                pass
            raise
    elapsed = max(0, int((time.monotonic() - started) * 1000))
    ended_at = _utc_now() if started_at is not None else None
    raw = bytes(stdout)
    if cleanup != 'CONFIRMED':
        exc = DirectOpenCodeError('OPENCODE_CLEANUP_UNKNOWN', attempted=True,
                                  cleanup_status=cleanup,
                                  process_exit_code=(process.returncode if process else None),
                                  stdout_sha256=(hashlib.sha256(raw).hexdigest() if raw else None),
                                  elapsed_ms=elapsed, source_bytes=source_bytes,
                                  source_file_count=source_file_count,
                                  source_manifest_sha256=source_manifest_sha256,
                                  task_id=dispatch_task_id, run_id=run_id,
                                  started_at=started_at, ended_at=ended_at,
                                  native_session_id=_observed_native_session(raw),
                                  stderr_excerpt=developer_stderr.safe_excerpt(bytes(stderr)),
                                  commands_code=commands_code)
        raise _name_full_host_fallback(exc, fallback_reason)
    if process is None or process.returncode is None:
        exc = DirectOpenCodeError('OPENCODE_EXIT_UNKNOWN', attempted=process is not None,
                                  cleanup_status=cleanup,
                                  stdout_sha256=(hashlib.sha256(raw).hexdigest() if raw else None),
                                  elapsed_ms=elapsed, source_bytes=source_bytes,
                                  source_file_count=source_file_count,
                                  source_manifest_sha256=source_manifest_sha256,
                                  task_id=dispatch_task_id, run_id=run_id,
                                  started_at=started_at, ended_at=ended_at,
                                  native_session_id=_observed_native_session(raw),
                                  stderr_excerpt=developer_stderr.safe_excerpt(bytes(stderr)))
        exc.commands_code = commands_code
        raise _name_full_host_fallback(exc, fallback_reason)
    if process.returncode != 0:
        failure_code = (_classify_provider_error(raw, stderr=bytes(stderr)) or
                        'OPENCODE_PROVIDER_FAILED')
        exc = DirectOpenCodeError(
                                  failure_code, attempted=True,
                                  provider_evidence=exit_condition_evidence(
                                      process.returncode, failure_code),
                                  cleanup_status=cleanup, process_exit_code=process.returncode,
                                  stdout_sha256=(hashlib.sha256(raw).hexdigest() if raw else None),
                                  elapsed_ms=elapsed, source_bytes=source_bytes,
                                  source_file_count=source_file_count,
                                  source_manifest_sha256=source_manifest_sha256,
                                  task_id=dispatch_task_id, run_id=run_id,
                                  started_at=started_at, ended_at=ended_at,
                                  native_session_id=_observed_native_session(raw),
                                  stderr_excerpt=developer_stderr.safe_excerpt(bytes(stderr)))
        exc.commands_code = commands_code
        raise _name_full_host_fallback(exc, fallback_reason)
    try:
        session_id, text, usage = parse_json_events(raw, step_limit=steps)
    except DirectOpenCodeError as exc:
        _name_full_host_fallback(exc, fallback_reason)
        exc.attempted = True
        exc.cleanup_status = cleanup
        exc.stderr_excerpt = developer_stderr.safe_excerpt(bytes(stderr))
        exc.process_exit_code = process.returncode
        exc.stdout_sha256 = hashlib.sha256(raw).hexdigest()
        exc.event_summary = summarize_events(raw, step_limit=steps)
        exc.elapsed_ms = elapsed
        exc.source_bytes = source_bytes
        exc.source_file_count = source_file_count
        exc.source_manifest_sha256 = source_manifest_sha256
        exc.task_id = dispatch_task_id
        exc.run_id = run_id
        exc.started_at = started_at
        exc.ended_at = ended_at
        exc.native_session_id = _observed_native_session(raw)
        exc.commands_code = commands_code
        raise
    events = _json_event_prefix(raw)[0]
    return DirectResult(process.returncode, session_id, text, usage,
                        'CLI_REPORTED' if usage is not None else 'UNKNOWN',
                        hashlib.sha256(raw).hexdigest(), elapsed, cleanup, version,
                        source_bytes, source_file_count, source_manifest_sha256,
                        dispatch_task_id, run_id, started_at, ended_at,
                        event_summary=summarize_events(raw, step_limit=steps),
                        provider_evidence=step_usage_evidence(events),
                        final_reply=_final_reply(events),
                        stderr_excerpt=developer_stderr.safe_excerpt(bytes(stderr)),
                        fallback_reason=fallback_reason,
                        commands_code=commands_code)
