"""One way to run for every role: start, bound, collect, clean (#4200, #4139 note section 3.5).

Two executors carry a run:

* ``LocalExecutor`` runs in the registered worktree through the existing local
  run entry (``developer_routes.base.run_route``) under the caller's own gate,
  write boundary and snapshot. Its direct variant keeps the route's own
  process supervisor and the delegate's post-run diff checks.
* ``PreparedExecutor`` runs in a fresh run directory on a remote place
  through the existing remote Developer run
  (``remote_developer_run.run_remote_developer``).

The four steps:

1. **bound** - one set of limits for every role (``BOUND_KEYS``): wall time,
   prompt bytes, output and error stream bytes, changed entries and changed
   bytes. Each value is given by the caller (the route and role
   configuration) and passed explicitly to the executor. This module holds no
   default for any of them: a run in which one is missing or invalid is
   refused before anything is started.
2. **start** - admits the place, prepares the exact commit and launches the
   route's command line, using what main already uses for each executor, and
   records ``launch_state`` (LAUNCHED, NOT_LAUNCHED or UNCERTAIN). With
   ``history='extract'`` it first writes the bounded, read-only history
   extract (``place_run_history``) outside the write list: into the run
   directory for a prepared executor, into a private state directory for the
   local one.
3. **collect** - returns the output and the changed set, screened against the
   write list by the screens main already has. A run with an empty write list
   is read-only: any change refuses it.
4. **clean** - removes the run directory, confirms the process tree ended and
   releases the place. A cleanup that is not confirmed keeps the place held
   exactly as main does.

Retries stay outside: ``run`` never repeats anything, and a run that is
UNCERTAIN is never repeated by it. Claude and OpenCode use it locally and on hosts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import stat
from typing import Any, Callable, Sequence

from . import place_run_history
from . import remote_developer_run
from .developer_routes import base as route_base
from .developer_routes.base import RouteError

EXECUTOR_LOCAL = 'local'
EXECUTOR_PREPARED = 'prepared'

LAUNCHED = remote_developer_run.LAUNCH_STATE_LAUNCHED
NOT_LAUNCHED = remote_developer_run.LAUNCH_STATE_NOT_LAUNCHED
UNCERTAIN = remote_developer_run.LAUNCH_STATE_UNCERTAIN

BOUND_KEYS = ('wall_seconds', 'prompt_bytes', 'stdout_bytes', 'stderr_bytes',
              'changed_entries', 'changed_bytes')

PLACE_RUN_ACCEPTED = 'PLACE_RUN_ACCEPTED'
PLACE_RUN_REQUEST_INVALID = 'PLACE_RUN_REQUEST_INVALID'
PLACE_RUN_BOUND_MISSING = 'PLACE_RUN_BOUND_MISSING'
PLACE_RUN_BOUND_INVALID = 'PLACE_RUN_BOUND_INVALID'
# The executor cannot hold the run to the value given (a stream bound above
# the local run entry's own maximum).
PLACE_RUN_BOUND_UNSUPPORTED = 'PLACE_RUN_BOUND_UNSUPPORTED'
PLACE_RUN_PROMPT_TOO_LARGE = 'PLACE_RUN_PROMPT_TOO_LARGE'
PLACE_RUN_HISTORY_INVALID = 'PLACE_RUN_HISTORY_INVALID'
PLACE_RUN_HISTORY_FAILED = 'PLACE_RUN_HISTORY_FAILED'
PLACE_RUN_READ_ONLY_CHANGED = 'PLACE_RUN_READ_ONLY_CHANGED'
PLACE_RUN_CHANGED_ENTRIES_EXCEEDED = 'PLACE_RUN_CHANGED_ENTRIES_EXCEEDED'
PLACE_RUN_CHANGED_BYTES_EXCEEDED = 'PLACE_RUN_CHANGED_BYTES_EXCEEDED'
# The executor's entry raised something other than its own refusal.
PLACE_RUN_EXECUTOR_FAILED = 'PLACE_RUN_EXECUTOR_FAILED'

_SHA = re.compile(r'[0-9a-f]{40}\Z')
_NAME = re.compile(r'[a-z][a-z0-9_-]{0,63}\Z')
_PROMPTED_CLIS = ('opencode', 'agy')


class _Refused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _count(value: Any) -> bool:
    return type(value) is int and value >= 1


def bound(limits: Any) -> dict[str, int]:
    """Return the run's limits; refuse a missing, extra or invalid one.

    ``limits`` maps every name of ``BOUND_KEYS`` to a whole number of at
    least 1. Raises ``ValueError`` carrying ``PLACE_RUN_BOUND_MISSING`` or
    ``PLACE_RUN_BOUND_INVALID``.
    """
    if not isinstance(limits, Mapping):
        raise ValueError(PLACE_RUN_BOUND_MISSING)
    if any(key not in limits or limits[key] is None for key in BOUND_KEYS):
        raise ValueError(PLACE_RUN_BOUND_MISSING)
    if set(limits) != set(BOUND_KEYS) or not all(_count(limits[key]) for key in BOUND_KEYS):
        raise ValueError(PLACE_RUN_BOUND_INVALID)
    return {key: limits[key] for key in BOUND_KEYS}


def _prompt_size(prompt: Any) -> int | None:
    if prompt is None:
        return 0
    if type(prompt) is bytes:
        return len(prompt)
    if type(prompt) is str:
        try:
            return len(prompt.encode('utf-8', 'strict'))
        except UnicodeError:
            return None
    return None


@dataclass(frozen=True)
class RunRequest:
    """What every role states for one run.

    ``prompt`` is the prompt the route sends (str or bytes, or None for none);
    it is measured against ``prompt_bytes``. ``history`` is ``none`` (the
    default) or ``extract``; ``extract`` needs ``base_sha`` and
    ``max_history_bytes``.
    """

    role: str
    route: str
    d6_root: str | Path
    head_sha: str | None
    ref: str | None
    write_paths: Sequence[str]
    bounds: Mapping[str, Any] | None
    prompt: str | bytes | None = None
    history: str = place_run_history.HISTORY_NONE
    base_sha: str | None = None
    max_history_bytes: int | None = None


@dataclass
class _Run:
    request: RunRequest
    bounds: dict[str, int]
    extract: place_run_history.Extract | None = None
    launch_state: str = NOT_LAUNCHED
    code: str | None = None
    ok: bool = False
    output: Any = None
    changed: tuple[str, ...] = ()
    cleanup_confirmed: bool = True
    held: bool = False
    details: dict[str, Any] = field(default_factory=dict)


def _check_request(request: Any, executor: Any) -> None:
    if not isinstance(request, RunRequest):
        raise _Refused(PLACE_RUN_REQUEST_INVALID)
    # Direct local runs bind the worktree via prelaunch_validate. Their host
    # preparation arguments are optional and are never used to select a tree.
    callback_binding = (isinstance(executor, DirectLocalExecutor) and
                        request.history == place_run_history.HISTORY_NONE)
    if not callback_binding and (
            type(request.head_sha) is not str or _SHA.fullmatch(request.head_sha) is None or
            type(request.ref) is not str or not request.ref):
        raise _Refused(PLACE_RUN_REQUEST_INVALID)
    if (type(request.role) is not str or _NAME.fullmatch(request.role) is None or
            type(request.route) is not str or _NAME.fullmatch(request.route) is None or
            not isinstance(request.d6_root, (str, Path)) or not str(request.d6_root) or
            type(request.write_paths) not in (list, tuple) or
            any(type(path) is not str or not path for path in request.write_paths)):
        raise _Refused(PLACE_RUN_REQUEST_INVALID)
    if request.history not in place_run_history.HISTORY_VALUES:
        raise _Refused(PLACE_RUN_HISTORY_INVALID)
    if request.history == place_run_history.HISTORY_EXTRACT:
        if (type(request.base_sha) is not str or _SHA.fullmatch(request.base_sha) is None or
                not _count(request.max_history_bytes)):
            raise _Refused(PLACE_RUN_HISTORY_INVALID)
    elif request.base_sha is not None or request.max_history_bytes is not None:
        raise _Refused(PLACE_RUN_HISTORY_INVALID)


def _mark_launch_boundary(exc: BaseException, launch_state: str,
                          host_entry: Any) -> None:
    """Attach the launch-boundary fact to an interruption escaping a remote call.

    A place comes only from facts recorded at the launch boundary: the launch
    state held or reported at that moment, and the host of the attempt. Never
    raises.
    """
    try:
        if getattr(exc, 'launch_state', None) is None and type(launch_state) is str:
            exc.launch_state = launch_state
    except Exception:
        pass
    try:
        if getattr(exc, 'executed_host', None) is None and isinstance(host_entry, Mapping):
            host = host_entry.get('host')
            if type(host) is str:
                exc.executed_host = host
    except Exception:
        pass


class PreparedExecutor:
    """A run in a fresh run directory on a remote place, through the existing remote run.

    ``host_entry`` is the place, ``account_name`` the sign-in, ``run_fn`` the
    route's own run step (as a direct caller of the remote run builds it),
    ``cli`` the route's CLI. ``run_remote`` defaults to the existing remote
    Developer run; it is a parameter only so tests can observe its inputs.
    ``practice`` (#4950, default False) asks the remote run for a practice
    repository in the run directory; it is handed on only when it is given,
    and the remote run refuses a value that is no boolean.
    """

    kind = EXECUTOR_PREPARED

    def __init__(self, *, host_entry: Mapping[str, Any], account_name: str,
                 run_fn: Callable[[Any, Callable[[Any], str | None]], Any],
                 cli: str = 'claude', opencode_settings: Mapping[str, Any] | None = None,
                 expected_executable: str | None = None, base: str | None = None,
                 dir_transport: Callable[..., Any] | None = None,
                 process_transport: Callable[..., Any] | None = None,
                 request_tests: Callable[..., Any] | None = None,
                 required_points: frozenset[str] | None = None,
                 practice: bool = False,
                 run_remote: Callable[..., dict[str, Any]] | None = None) -> None:
        self.host_entry = host_entry
        self.account_name = account_name
        self.run_fn = run_fn
        self.cli = cli
        self.opencode_settings = opencode_settings
        self.expected_executable = expected_executable
        self.base = base
        self.dir_transport = dir_transport
        self.process_transport = process_transport
        self.request_tests = request_tests
        self.required_points = required_points
        self.practice = practice
        self.run_remote = (remote_developer_run.run_remote_developer
                           if run_remote is None else run_remote)

    def check(self, run: _Run) -> None:
        request = run.request
        if (request.history == place_run_history.HISTORY_EXTRACT and
                request.max_history_bytes > remote_developer_run.HISTORY_MAX_BYTES):
            raise _Refused(PLACE_RUN_HISTORY_INVALID)

    def history_location(self) -> str:
        return remote_developer_run.HISTORY_DIR

    def start(self, run: _Run) -> None:
        request, limits = run.request, run.bounds
        kwargs: dict[str, Any] = {
            'host_entry': self.host_entry,
            'd6_root': request.d6_root,
            'head_sha': request.head_sha,
            'ref': request.ref,
            'write_paths': tuple(request.write_paths),
            'account_name': self.account_name,
            'run_fn': self.run_fn,
            'timeout': limits['wall_seconds'],
            'max_prompt_bytes': limits['prompt_bytes'],
            'max_stdout_bytes': limits['stdout_bytes'],
            'max_stderr_bytes': limits['stderr_bytes'],
            'max_entries': limits['changed_entries'],
            'max_total_bytes': limits['changed_bytes'],
            # No single file can pass the bound of all changed bytes.
            'max_file_bytes': limits['changed_bytes'],
            'dir_transport': self.dir_transport,
            'process_transport': self.process_transport,
        }
        if self.cli != 'claude':
            kwargs['cli'] = self.cli
        if self.cli in _PROMPTED_CLIS:
            kwargs['prompt'] = request.prompt
        if self.opencode_settings is not None:
            kwargs['opencode_settings'] = self.opencode_settings
        if self.expected_executable is not None:
            kwargs['expected_executable'] = self.expected_executable
        if self.base is not None:
            kwargs['base'] = self.base
        if run.extract is not None:
            kwargs['history_files'] = dict(run.extract.files)
        if self.request_tests is not None:
            kwargs['request_tests'] = self.request_tests
        if self.required_points is not None:
            kwargs['required_points'] = self.required_points
        if self.practice is not False:
            kwargs['practice'] = self.practice
        run.launch_state = UNCERTAIN
        run.details['launch_boundary'] = True
        try:
            remote = self.run_remote(**kwargs)
            run.details['remote'] = remote
            state = remote.get('launch_state') if type(remote) is dict else None
            run.launch_state = state if state in (LAUNCHED, NOT_LAUNCHED, UNCERTAIN) else UNCERTAIN
        except BaseException as exc:
            if not isinstance(exc, Exception):
                _mark_launch_boundary(exc, run.launch_state, self.host_entry)
            raise

    def collect(self, run: _Run) -> None:
        # The remote run already screened the returned set against the write
        # list and the bounds (check_returned_set) before applying it.
        remote = run.details.get('remote')
        if type(remote) is not dict:
            run.ok, run.code = False, PLACE_RUN_EXECUTOR_FAILED
            return
        run.ok = remote.get('ok') is True
        run.code = remote.get('code') if type(remote.get('code')) is str else None
        run.output = remote.get('result')
        applied = remote.get('applied_paths')
        run.changed = tuple(applied) if run.ok and type(applied) is tuple else ()

    def clean(self, run: _Run) -> None:
        # The remote run removed its directory, confirmed or not the end of
        # the process tree and released or kept its place hold.
        remote = run.details.get('remote')
        if type(remote) is not dict:
            # Nothing says how the remote run ended: never proof of a clean end.
            run.cleanup_confirmed, run.held = False, False
            return
        process_confirmed = remote.get('process_cleanup_confirmed', True) is True
        run.cleanup_confirmed = process_confirmed and remote.get('removal_confirmed') is True
        run.held = remote.get('code') == remote_developer_run.REMOTE_PROCESS_CLEANUP_UNCONFIRMED


class LocalExecutor:
    """A run in the registered worktree through the existing local run entry.

    ``route``, ``route_request``, ``gate``, ``boundary``, ``snapshot`` and the
    optional callbacks are exactly what a direct call of ``run_route`` takes.
    ``run_route`` defaults to the existing entry; it is a parameter only so
    tests can observe its inputs.
    """

    kind = EXECUTOR_LOCAL

    def __init__(self, *, route: Any, route_request: Mapping[str, Any], gate: Any,
                 boundary: Any, snapshot: Callable[[Any], Any], runner: Any = None,
                 on_launch: Callable[[], Any] | None = None,
                 on_delivered: Callable[[], Any] | None = None,
                 on_child: Callable[[int], Any] | None = None,
                 command_decision: Callable[[Mapping[str, Any]], str] | None = None,
                 delegate_checks_diff: bool = False,
                 run_route: Callable[..., Any] | None = None) -> None:
        self.delegate_checks_diff = delegate_checks_diff
        self.route = route
        self.route_request = route_request
        self.gate = gate
        self.boundary = boundary
        self.snapshot = snapshot
        self.runner = runner
        self.on_launch = on_launch
        self.on_delivered = on_delivered
        self.on_child = on_child
        self.command_decision = command_decision
        self.run_route = route_base.run_route if run_route is None else run_route
        self.private_dir: str | None = None

    def check(self, run: _Run) -> None:
        request, limits = run.request, run.bounds
        route_request = self.route_request
        if not isinstance(route_request, Mapping):
            raise _Refused(PLACE_RUN_REQUEST_INVALID)
        # The local entry holds a run to any stream bound up to its own
        # maximum; a larger value cannot be held and is refused rather than
        # silently lowered.
        if (limits['stdout_bytes'] > route_base.MAX_STDOUT_BYTES or
                limits['stderr_bytes'] > route_base.MAX_STDERR_BYTES):
            raise _Refused(PLACE_RUN_BOUND_UNSUPPORTED)
        if ('timeout' in route_request and
                route_request['timeout'] != limits['wall_seconds']):
            raise _Refused(PLACE_RUN_BOUND_INVALID)
        if (route_request.get('expected_head') != request.head_sha or
                route_request.get('expected_branch') != request.ref or
                type(route_request.get('write_paths')) not in (list, tuple) or
                tuple(route_request['write_paths']) != tuple(request.write_paths) or
                str(route_request.get('root')) != str(request.d6_root) or
                route_request.get('prompt') != request.prompt):
            raise _Refused(PLACE_RUN_REQUEST_INVALID)

    def history_location(self) -> str | None:
        return self.private_dir

    def write_history(self, extract: place_run_history.Extract) -> None:
        self.private_dir = place_run_history.write_private(extract)

    def start(self, run: _Run) -> None:
        reached = {'launch': False}
        snapshots: list[Any] = []

        def on_launch() -> None:
            if self.on_launch is not None:
                self.on_launch()
            reached['launch'] = True

        def snapshot(root: Any) -> Any:
            value = self.snapshot(root)
            snapshots.append(value)
            return value

        route_request = dict(self.route_request)
        route_request['timeout'] = run.bounds['wall_seconds']
        kwargs: dict[str, Any] = {
            'gate': self.gate,
            'boundary': self.boundary,
            'snapshot': snapshot,
            'on_launch': on_launch,
            'max_stdout_bytes': run.bounds['stdout_bytes'],
            'max_stderr_bytes': run.bounds['stderr_bytes'],
        }
        if self.runner is not None:
            kwargs['runner'] = self.runner
        if self.on_delivered is not None:
            kwargs['on_delivered'] = self.on_delivered
        if self.on_child is not None:
            kwargs['on_child'] = self.on_child
        if self.command_decision is not None:
            kwargs['command_decision'] = self.command_decision
        run.details['snapshots'] = snapshots
        try:
            result = self.run_route(self.route, route_request, **kwargs)
        except RouteError as exc:
            run.details['error'] = exc
            run.details['result'] = None
            facts = exc.execution_facts if isinstance(exc.execution_facts, Mapping) else {}
            if not reached['launch']:
                run.launch_state = NOT_LAUNCHED
            elif type(facts.get('process_exit_code')) is int:
                # The process ran and ended with an exit status.
                run.launch_state = LAUNCHED
            else:
                run.launch_state = UNCERTAIN
            return
        except Exception as exc:
            run.details['error'] = exc
            run.details['result'] = None
            run.launch_state = UNCERTAIN if reached['launch'] else NOT_LAUNCHED
            raise
        run.details['error'] = None
        run.details['result'] = result
        run.launch_state = LAUNCHED if reached['launch'] else UNCERTAIN

    def _changed(self, run: _Run) -> tuple[str, ...]:
        snapshots = run.details.get('snapshots') or []
        if len(snapshots) < 2:
            return ()
        return route_base._changed_files(snapshots[0], snapshots[-1])

    def _changed_bytes(self, paths: Sequence[str]) -> int:
        root = Path(str(self.route_request.get('root')))
        total = 0
        for path in paths:
            try:
                info = os.lstat(root / path)
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
        return total

    def collect(self, run: _Run) -> None:
        error = run.details.get('error')
        if error is not None:
            run.ok, run.code = False, error.code
            return
        result = run.details.get('result')
        run.output = result
        # run_route already refused any change outside the write list (and so
        # any change at all for an empty write list); these screens repeat
        # that and add the run's changed-entry and changed-byte bounds.
        changed = self._changed(run)
        if not run.request.write_paths and changed:
            run.ok, run.code = False, PLACE_RUN_READ_ONLY_CHANGED
            return
        if len(changed) > run.bounds['changed_entries']:
            run.ok, run.code = False, PLACE_RUN_CHANGED_ENTRIES_EXCEEDED
            return
        # A small patch to a large file can fit the delegate's diff budget.
        # In that mode the delegate measures the actual patch after delivery.
        if (not self.delegate_checks_diff and
                self._changed_bytes(changed) > run.bounds['changed_bytes']):
            run.ok, run.code = False, PLACE_RUN_CHANGED_BYTES_EXCEEDED
            return
        run.ok, run.code, run.changed = True, PLACE_RUN_ACCEPTED, changed

    def clean(self, run: _Run) -> None:
        # run_route removed its private state and ended its process tree; the
        # local place keeps no hold on main, so none is kept here.
        result = run.details.get('result')
        error = run.details.get('error')
        if result is not None:
            status = getattr(result, 'cleanup_status', None)
        elif isinstance(error, RouteError) and isinstance(error.execution_facts, Mapping):
            status = error.execution_facts.get('cleanup_status')
        else:
            status = None
        run.cleanup_confirmed = status == 'CONFIRMED' or run.launch_state == NOT_LAUNCHED
        run.held = False
        if self.private_dir is not None:
            run.details['history_removed'] = place_run_history.remove_private(self.private_dir)
            if not run.details['history_removed']:
                run.cleanup_confirmed = False


class DirectLocalExecutor(LocalExecutor):
    """A local supervisor that owns stdin, stream limits, parsing and cleanup.

    The Task delegate checks the D6 diff after delivery. Taking a run_route
    snapshot here would impose a different launch and write boundary.
    """

    def __init__(self, run_fn: Callable[..., Any], *, error_code: Callable[[Exception], str]) -> None:
        self.run_fn = run_fn
        self.error_code = error_code
        self.private_dir = None

    def check(self, run: _Run) -> None:
        if run.request.history != place_run_history.HISTORY_NONE:
            raise _Refused(PLACE_RUN_HISTORY_INVALID)

    def start(self, run: _Run) -> None:
        def launched() -> None:
            run.launch_state = LAUNCHED

        try:
            run.output = self.run_fn(run.request.prompt, run.bounds, launched)
        except Exception as exc:
            run.details['error'] = exc
            run.code = self.error_code(exc)

    def collect(self, run: _Run) -> None:
        if 'error' not in run.details:
            run.ok, run.code = True, PLACE_RUN_ACCEPTED

    def clean(self, run: _Run) -> None:
        outcome = run.details.get('error', run.output)
        run.cleanup_confirmed = (run.launch_state == NOT_LAUNCHED or
                                 getattr(outcome, 'cleanup_status', None) == 'CONFIRMED')


def _record(run: _Run | None, executor: Any, request: Any, code: str, *,
            ok: bool = False) -> dict[str, Any]:
    record: dict[str, Any] = {
        'ok': ok,
        'code': code,
        'executor': getattr(executor, 'kind', None),
        'launch_state': NOT_LAUNCHED if run is None else run.launch_state,
        'history': (request.history if isinstance(request, RunRequest) and
                    request.history in place_run_history.HISTORY_VALUES else None),
        'bounds': None if run is None else dict(run.bounds),
        'output': None,
        'changed': (),
        'cleanup_confirmed': True,
        'held': False,
    }
    if run is not None:
        record.update(output=run.output, changed=run.changed,
                      cleanup_confirmed=run.cleanup_confirmed, held=run.held)
        if run.extract is not None:
            record['history_extract'] = {**run.extract.record(),
                                         'location': executor.history_location()}
        for key in ('remote', 'error', 'history_removed'):
            if key in run.details:
                record[key] = run.details[key]
    if getattr(executor, 'kind', None) == EXECUTOR_LOCAL and record['history'] is not None:
        # The local run sits in the worktree, whose Git metadata it can read.
        record['git_metadata_readable'] = True
    return record


def run(request: RunRequest, executor: PreparedExecutor | LocalExecutor) -> dict[str, Any]:
    """Start, bound, collect and clean one run; return its record.

    Every refusal before the executor starts names ``NOT_LAUNCHED`` and starts
    nothing. The record carries ``launch_state``, ``history``, the limits,
    the output, the changed set, ``cleanup_confirmed`` and ``held``, and the
    executor's own result (``remote`` or ``error``) unchanged.
    """
    if not isinstance(executor, (PreparedExecutor, LocalExecutor)):
        return _record(None, executor, request, PLACE_RUN_REQUEST_INVALID)
    try:
        _check_request(request, executor)
    except _Refused as exc:
        return _record(None, executor, request, exc.code)
    try:
        limits = bound(request.bounds)
    except ValueError as exc:
        return _record(None, executor, request, str(exc))
    current = _Run(request=request, bounds=limits)
    size = _prompt_size(request.prompt)
    if size is None:
        return _record(None, executor, request, PLACE_RUN_REQUEST_INVALID)
    if size > limits['prompt_bytes']:
        return _record(current, executor, request, PLACE_RUN_PROMPT_TOO_LARGE)
    try:
        executor.check(current)
    except _Refused as exc:
        return _record(current, executor, request, exc.code)
    if request.history == place_run_history.HISTORY_EXTRACT:
        try:
            current.extract = place_run_history.make_extract(
                request.d6_root, request.base_sha, request.head_sha,
                request.max_history_bytes, limits['wall_seconds'])
            if isinstance(executor, LocalExecutor):
                executor.write_history(current.extract)
        except place_run_history.HistoryError:
            current.extract = None
            return _record(current, executor, request, PLACE_RUN_HISTORY_FAILED)
    try:
        try:
            executor.start(current)
        except Exception:
            current.ok, current.code = False, PLACE_RUN_EXECUTOR_FAILED
        else:
            executor.collect(current)
    except BaseException as exc:
        if (isinstance(executor, PreparedExecutor) and
                current.details.get('launch_boundary') is True):
            _mark_launch_boundary(exc, current.launch_state, executor.host_entry)
        raise
    finally:
        executor.clean(current)
    return _record(current, executor, request, current.code or PLACE_RUN_REQUEST_INVALID,
                   ok=current.ok)
