"""Shared, fail-closed contract for direct CLI Developer routes.

Provider-specific facts are supplied by a route configuration. This module
never embeds provider paths, account names, hosts, or output content in errors.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from copy import deepcopy
from dataclasses import dataclass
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
from typing import Any, Mapping

from ..errors import LLMToolError
from ..providers.cli_lifecycle import CLIProcessLifecycle
from .. import authorization_workflow_grant
from .. import developer_run_stop
from .. import developer_stderr
from .. import task_completion

# #2281 (Owner 2026-11-21): the provider reply travels on stdout; like every
# other AI Developer route byte bound below 5 MiB, it is raised to 5242880.
MAX_STDOUT_BYTES = 5 * 1024 * 1024
# Stderr stays a small diagnostic bound; it is never the Developer reply.
MAX_STDERR_BYTES = 64 * 1024
# Route timeouts come from developer-routes.json (default_timeout and
# max_timeout per route). A route without registry limits keeps the former
# fixed 600-second default and maximum. No route may exceed the hard cap.
# #2281 (Owner 2026-11-19): every AI run may run up to 5 hours (18000 s).
DEFAULT_TIMEOUT_SECONDS = 600
HARD_TIMEOUT_CAP_SECONDS = 18000
MAX_TIMEOUT_SECONDS = DEFAULT_TIMEOUT_SECONDS
TIMEOUT_KEYS = frozenset({'default_timeout', 'max_timeout'})
DEFAULT_MAX_DIFF_BYTES = 64 * 1024
MIN_MAX_DIFF_BYTES = 1024
# #1815: the TaskStore artifact limit (task_store.MAX_ARTIFACT_BYTES). #2281
# (Owner 2026-11-21) raises it with the route ceiling to 5 MiB.
HARD_MAX_DIFF_BYTES = 5 * 1024 * 1024
# #2281 (Owner 2026-11-21): 5 MiB is the hard ceiling for every route-level
# byte bound in developer-routes.json. A larger value is refused at load.
HARD_MAX_BYTE_BOUND = 5 * 1024 * 1024
# The Git state snapshot reads every ref (refname, object, peeled object,
# type). A repository with many task branches and remote-tracking refs passed
# the former 1 MiB bound (1,049,417 bytes on 2026-11-26), which refused every
# AGY and gw-agent dispatch. Same bound as the other route byte limits; the
# snapshot still compares every ref.
REF_SNAPSHOT_MAX_BYTES = 5 * 1024 * 1024
# #2157, #2281: Developer read and write path caps per route. TaskStore stores
# at most 1024 of each per Developer record, so a route may lower the cap but
# not raise it above the stored-record bound.
DEFAULT_MAX_TASK_PATHS = 1024
HARD_MAX_TASK_PATHS = 1024
DEFAULT_CLAUDE_MAX_PROMPT_BYTES = HARD_MAX_BYTE_BOUND
DEFAULT_AGY_MAX_PROMPT_BYTES = HARD_MAX_BYTE_BOUND
DEFAULT_OPENCODE_MAX_PROMPT_BYTES = HARD_MAX_BYTE_BOUND
DEFAULT_ROUTE_MAX_PROMPT_BYTES = {
    'claude': DEFAULT_CLAUDE_MAX_PROMPT_BYTES,
    'agy': DEFAULT_AGY_MAX_PROMPT_BYTES,
    'opencode': DEFAULT_OPENCODE_MAX_PROMPT_BYTES,
}
ROUTE_LIMIT_KEYS = TIMEOUT_KEYS | {
    'max_diff_bytes', 'max_task_paths', 'max_prompt_bytes',
}


def max_diff_bytes_ok(value: Any) -> bool:
    """Return True only for an int (not bool) with MIN_MAX_DIFF_BYTES <= value <= HARD_MAX_BYTE_BOUND."""
    return type(value) is int and MIN_MAX_DIFF_BYTES <= value <= HARD_MAX_BYTE_BOUND


def max_prompt_bytes_ok(value: Any) -> bool:
    """Return True only for an int (not bool) with 1 <= value <= HARD_MAX_BYTE_BOUND."""
    return type(value) is int and 1 <= value <= HARD_MAX_BYTE_BOUND


def max_task_paths_ok(value: Any) -> bool:
    """Return True only for an int (not bool) with 1 <= value <= HARD_MAX_TASK_PATHS."""
    return type(value) is int and 1 <= value <= HARD_MAX_TASK_PATHS


_ERROR_CODE = re.compile(r'[A-Z0-9_]{1,64}')


class RouteError(LLMToolError):
    """Fixed-text route failure with bounded, non-content observations."""

    def __init__(self, code: str, *, blocked_reason: str | None = None,
                 progress: Mapping[str, Any] | None = None,
                 facts: Mapping[str, Any] | None = None,
                 provider_evidence: Mapping[str, Any] | None = None):
        if type(code) is not str or _ERROR_CODE.fullmatch(code) is None:
            code = 'ROUTE_ERROR'
        super().__init__('Developer route execution unavailable; details omitted')
        self.code = code
        self.blocked_reason = blocked_reason
        self.progress = dict(progress) if progress is not None else None
        self.observed_facts = dict(facts or {})
        self.facts = self.observed_facts
        # Only run_route sets this, and only from the route's parsed output.
        self.provider_evidence = (dict(provider_evidence)
                                  if provider_evidence is not None else None)
        self.execution_facts = None
        # #2503: run_route sets this to the screened, bounded stderr tail
        # (developer_stderr) once the process ran; never the raw stream.
        self.stderr_excerpt = None


# #2281 W3: a workflow path is accepted only when the merged W1 grant module
# returns GRANTED for the exact Task Issue, mode and file path.
WORKFLOW_GRANT_REFUSED = 'WORKFLOW_GRANT_REFUSED'


def _is_workflow_path(path):
    """Return True when any adjacent components are .github/workflows.

    Case-varied, nested, absolute and dot-segment spellings are included so
    they reach the grant evaluator and are refused rather than slipping past.
    """
    parts = path.replace('\\', '/').split('/')
    return any(parts[index].casefold() == '.github' and
               parts[index + 1].casefold() == 'workflows'
               for index in range(len(parts) - 1))


def _request_grant_field(value, name):
    """Return the request/task values of ``name``; both must agree.

    An absent value returns None. A conflicting top-level and task value is
    refused, so a request cannot present two different grant identities.
    """
    found = []
    if value.get(name) is not None:
        found.append(value[name])
    task = value.get('task')
    if isinstance(task, Mapping) and task.get(name) is not None:
        found.append(task[name])
    if not found:
        return None
    if any(item != found[0] for item in found[1:]):
        raise RouteError(WORKFLOW_GRANT_REFUSED,
                         facts={'workflow_grant_code': 'GRANT_ISSUE_INVALID'
                                if name == 'issue' else 'GRANT_BASE_COMMIT_INVALID'})
    return found[0]


def _request_workflow_paths(value):
    """Return unique (mode, path) pairs under .github/workflows in a request."""
    task = value.get('task') if isinstance(value.get('task'), Mapping) else {}
    sources = (
        ('read', value.get('read_paths')),
        ('write', value.get('write_paths')),
        ('read', task.get('read_paths')),
        ('write', task.get('write_paths')),
    )
    pairs = []
    seen = set()
    for mode, paths in sources:
        if type(paths) not in (tuple, list):
            continue
        for path in paths:
            if type(path) is not str or (mode, path) in seen:
                continue
            seen.add((mode, path))
            if _is_workflow_path(path):
                pairs.append((mode, path))
    return pairs


def validate_workflow_grants(value):
    """Refuse any ungranted .github/workflows read or write path.

    This runs during request validation, before the dispatch gate and before
    any process launch. The Task Issue and base commit come from ``issue`` and
    ``base_commit`` in the request or its ``task`` record; the base commit
    defaults to ``expected_head``. The grant answer comes only from the W1
    module, which reads the reviewed rule file at that commit from the Git
    object store. Paths outside .github/workflows are left untouched.
    """
    pairs = _request_workflow_paths(value)
    if not pairs:
        return
    issue = _request_grant_field(value, 'issue')
    base_commit = _request_grant_field(value, 'base_commit')
    if base_commit is None:
        base_commit = value.get('expected_head')
    for mode, path in pairs:
        try:
            decision = authorization_workflow_grant.evaluate_workflow_grant(
                base_commit=base_commit, issue=issue, path=path, mode=mode,
                root=value.get('root'))
            code = getattr(decision.code, 'value', decision.code)
        except Exception:
            raise RouteError(
                WORKFLOW_GRANT_REFUSED,
                facts={'workflow_grant_code': 'GRANT_SOURCE_UNAVAILABLE'}) from None
        if decision.allowed is not True:
            raise RouteError(
                WORKFLOW_GRANT_REFUSED,
                facts={'workflow_grant_code': code})


# Design c6876861575 items 1-2: the evidence a route may return from its own
# parsed provider output. Exit 0, cleanup or a stdout digest alone give none.
PROVIDER_EVIDENCE_BASES = frozenset(('CLI_USAGE', 'STEP_USAGE', 'AGY_STATUS', 'GATEWAY_USAGE'))
QUOTA_EXHAUSTED_EVIDENCE = {'condition': 'QUOTA_EXHAUSTED'}


def accepted_evidence(basis):
    """Return {basis, accepted: True} for a known basis, else None."""
    if type(basis) is str and basis in PROVIDER_EVIDENCE_BASES:
        return {'basis': basis, 'accepted': True}
    return None


def usage_reported(usage):
    """Whether normalized usage reports a positive token total."""
    return (isinstance(usage, Mapping) and type(usage.get('total_tokens')) is int and
            usage['total_tokens'] > 0)


@dataclass(frozen=True)
class RouteResult:
    route: str
    status: str
    summary: str
    session_id: str | None
    model: str
    effort: str
    usage: Mapping[str, Any] | None
    changed_files: tuple[str, ...]
    exit_code: int
    stdout_sha256: str
    elapsed_ms: int
    cleanup_status: str
    boundary: Mapping[str, Any]
    provider_evidence: Mapping[str, Any] | None = None
    # #2503: the screened, bounded tail of the CLI's stderr (developer_stderr), never
    # the raw stream.
    stderr_excerpt: str | None = None
    # #3000: metadata-only observation of out-of-scope Read/Glob/Grep calls.
    outside_reads: Mapping[str, Any] | None = None


class DeveloperRoute(ABC):
    """Provider adapter contract. ``config`` contains all provider facts."""

    def __init__(self, config: Mapping[str, Any]):
        if not isinstance(config, Mapping):
            raise TypeError('route config must be a mapping')
        self.config = dict(config)

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def worker_key(self) -> str: ...

    @property
    @abstractmethod
    def family(self) -> str: ...

    @abstractmethod
    def validate_profile(self, model: str, effort: str) -> tuple[str, str]: ...

    @abstractmethod
    def build_argv(self, executable: str, request: Mapping[str, Any]) -> list[str]: ...

    @abstractmethod
    def build_env(self, tmpdir: str) -> dict[str, str]: ...

    @abstractmethod
    def parse_output(self, stdout: bytes, stderr: bytes,
                     log_text: str) -> Mapping[str, Any]: ...

    @abstractmethod
    def verified_model(self, log_text: str, requested: str) -> str | None: ...

    @abstractmethod
    def quota_exhausted(self, parsed: Mapping[str, Any], stderr: bytes) -> bool: ...

    def prepare_files(self, tmpdir: str, request: Mapping[str, Any]) -> None:
        """Optional hook, default no-op: create route-owned input files before argv is built."""
        return None

    def collect(self, tmpdir: str, request: Mapping[str, Any]) -> None:
        """Optional hook, default no-op: collect route outputs while the private tmpdir exists."""
        return None

    def configure_boundary(self, boundary: Any) -> Any:
        """Return the write boundary this route runs under; verified as usual."""
        return boundary

    def validate_exit(self, exit_code: int, parsed: Mapping[str, Any]) -> None:
        """Optional hook, default accepts: check provider status and process exit consistency."""
        return None

    def validate_status(self, parsed: Mapping[str, Any]) -> None:
        """Optional hook, default accepts: map a consistent provider status to route errors."""
        return None

    def provider_basis(self, parsed: Mapping[str, Any]) -> str | None:
        """Optional hook, default none: the evidence basis proven by parsed output."""
        return None

    def provider_evidence(self, parsed: Mapping[str, Any]) -> dict[str, Any] | None:
        """Return {basis, accepted: True} from this route's parsed output, else None."""
        try:
            return accepted_evidence(self.provider_basis(parsed))
        except Exception:
            return None

    def provider_quota_reported(self, parsed: Mapping[str, Any]) -> bool:
        """Optional hook, default False: a parsed provider field reports quota exhaustion.

        Evidence provenance only (v92 F1/RCA). Stderr text, a synthetic or
        unrelated result never qualify; the quota classifier is separate.
        """
        return False

    def outside_reads(self, parsed: Mapping[str, Any]) -> Mapping[str, Any] | None:
        """Optional hook, default none: metadata of out-of-scope read tool calls."""
        return None

    def stdout_collector(self):
        """Optional hook, default none: incremental collector for bounded stdout."""
        return None

    def validate_request(self, request: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(request, Mapping):
            raise RouteError(f'{self.name.upper()}_REQUEST_INVALID')
        value = dict(request)
        required = ('root', 'model', 'effort', 'expected_branch', 'expected_head',
                    'write_paths', 'executable')
        if any(key not in value for key in required):
            raise RouteError(f'{self.name.upper()}_REQUEST_INVALID')
        try:
            root = Path(value['root']).resolve(strict=True)
        except (TypeError, OSError, RuntimeError):
            raise RouteError(f'{self.name.upper()}_REQUEST_INVALID') from None
        if not root.is_dir():
            raise RouteError(f'{self.name.upper()}_REQUEST_INVALID')
        model, effort = self.validate_profile(value['model'], value['effort'])
        executable = value['executable']
        if type(executable) is not str or not os.path.isabs(executable):
            raise RouteError(f'{self.name.upper()}_REQUEST_INVALID')
        paths = value['write_paths']
        if (type(paths) not in (tuple, list) or
                any(type(path) is not str or not path or path.startswith('/') or
                    '\\' in path or any(part in ('', '.', '..') for part in path.split('/'))
                    for path in paths)):
            raise RouteError(f'{self.name.upper()}_REQUEST_INVALID')
        read_paths = value.get('read_paths', ())
        if (type(read_paths) not in (tuple, list) or
                any(type(path) is not str or not path or path.startswith('/') or
                    '\\' in path or any(part in ('', '.', '..') for part in path.split('/'))
                    for path in read_paths)):
            raise RouteError(f'{self.name.upper()}_REQUEST_INVALID')
        branch, head = value['expected_branch'], value['expected_head']
        if (type(branch) is not str or not branch or type(head) is not str or
                re.fullmatch(r'[0-9a-f]{40}', head) is None):
            raise RouteError(f'{self.name.upper()}_REQUEST_INVALID')
        requested = value.get('timeout')
        if 'timeout' in value and requested is None:
            raise RouteError(f'{self.name.upper()}_REQUEST_INVALID')
        try:
            timeout = resolve_route_timeout(self, requested)
        except RouteError as exc:
            raise RouteError(f'{self.name.upper()}_REQUEST_INVALID',
                             facts={'timeout_refusal': exc.code}) from None
        value.update(root=str(root), model=model, effort=effort, timeout=timeout,
                     read_paths=tuple(read_paths), write_paths=tuple(paths))
        validate_workflow_grants(value)
        return value


def timeout_limits_ok(default: Any, maximum: Any) -> bool:
    """Return True for int limits with 1 <= default <= maximum <= hard cap."""
    return (type(default) is int and type(maximum) is int and
            1 <= default <= maximum <= HARD_TIMEOUT_CAP_SECONDS)


def _route_timeout_limits(route: Any, config: Any) -> tuple[int, int]:
    """Return (default, maximum) seconds for route, or raise ROUTE_CONFIG_INVALID.

    A route name (str) must be registered. A DeveloperRoute is looked up by
    its name (case-folded, '_' read as '-'); an unregistered adapter keeps the
    600-second baseline. The registry is authoritative; adapter config cannot
    raise a registered route's limits.
    """
    if isinstance(route, DeveloperRoute):
        name = getattr(route, 'name', None)
        if type(name) is not str:
            raise RouteError('ROUTE_CONFIG_INVALID')
        key, registered_only = name.lower().replace('_', '-'), False
    elif type(route) is str:
        key, registered_only = route, True
    else:
        raise RouteError('ROUTE_CONFIG_INVALID')
    if config is None:
        from . import load_route_config
        config = load_route_config()
    routes = config.get('routes') if isinstance(config, Mapping) else None
    if not isinstance(routes, Mapping):
        raise RouteError('ROUTE_CONFIG_INVALID')
    entry = routes.get(key)
    if entry is None:
        if registered_only:
            raise RouteError('ROUTE_CONFIG_INVALID')
        return DEFAULT_TIMEOUT_SECONDS, DEFAULT_TIMEOUT_SECONDS
    if not isinstance(entry, Mapping):
        raise RouteError('ROUTE_CONFIG_INVALID')
    present = TIMEOUT_KEYS & set(entry)
    if not present:
        return DEFAULT_TIMEOUT_SECONDS, DEFAULT_TIMEOUT_SECONDS
    if (present != TIMEOUT_KEYS or
            not timeout_limits_ok(entry['default_timeout'], entry['max_timeout'])):
        raise RouteError('ROUTE_CONFIG_INVALID')
    return entry['default_timeout'], entry['max_timeout']


def resolve_route_timeout(route: Any, requested: Any = None, *,
                          config: Mapping[str, Any] | None = None) -> int:
    """Return the effective timeout in seconds for one route run.

    route is a registered route name or a DeveloperRoute; config is a
    load_route_config() result (None loads the repository file). requested
    None gives the route's default_timeout. Refusals (RouteError code):

    * TIMEOUT_INVALID: requested is not an int (bool and float included) or
      is below 1;
    * TIMEOUT_OVER_HARD_CAP: requested is above HARD_TIMEOUT_CAP_SECONDS
      (18000), for every route;
    * TIMEOUT_OVER_ROUTE_MAX: requested is above the route's max_timeout;
    * ROUTE_CONFIG_INVALID: unknown route name or invalid timeout limits.
    """
    default, maximum = _route_timeout_limits(route, config)
    if requested is None:
        return default
    if type(requested) is not int or requested < 1:
        raise RouteError('TIMEOUT_INVALID')
    if requested > HARD_TIMEOUT_CAP_SECONDS:
        raise RouteError('TIMEOUT_OVER_HARD_CAP')
    if requested > maximum:
        raise RouteError('TIMEOUT_OVER_ROUTE_MAX')
    return requested


def resolve_route_max_diff_bytes(route: Any, *,
                                 config: Mapping[str, Any] | None = None) -> int:
    """Return the effective max diff bytes for route (#1815).

    route is a registered route name or a DeveloperRoute; config is a
    load_route_config() result (None loads the repository file). A route
    without max_diff_bytes returns DEFAULT_MAX_DIFF_BYTES. An invalid value,
    unknown str route or bad config raises RouteError('ROUTE_CONFIG_INVALID').
    """
    if isinstance(route, DeveloperRoute):
        name = getattr(route, 'name', None)
        if type(name) is not str:
            raise RouteError('ROUTE_CONFIG_INVALID')
        key, registered_only = name.lower().replace('_', '-'), False
    elif type(route) is str:
        key, registered_only = route, True
    else:
        raise RouteError('ROUTE_CONFIG_INVALID')
    if config is None:
        from . import load_route_config
        config = load_route_config()
    routes = config.get('routes') if isinstance(config, Mapping) else None
    if not isinstance(routes, Mapping):
        raise RouteError('ROUTE_CONFIG_INVALID')
    entry = routes.get(key)
    if entry is None:
        if registered_only:
            raise RouteError('ROUTE_CONFIG_INVALID')
        return DEFAULT_MAX_DIFF_BYTES
    if not isinstance(entry, Mapping):
        raise RouteError('ROUTE_CONFIG_INVALID')
    if 'max_diff_bytes' not in entry:
        return DEFAULT_MAX_DIFF_BYTES
    val = entry['max_diff_bytes']
    if not max_diff_bytes_ok(val):
        raise RouteError('ROUTE_CONFIG_INVALID')
    return val


def resolve_route_max_task_paths(route: Any, *, config: Mapping[str, Any] | None = None) -> int:
    """Return the Developer read and write path cap for route (#2157, #2281).

    route is a registered route name or a DeveloperRoute; config is a
    load_route_config() result (None loads the repository file). A route
    without max_task_paths returns DEFAULT_MAX_TASK_PATHS. An invalid value,
    unknown str route or bad config raises RouteError('ROUTE_CONFIG_INVALID').
    """
    if isinstance(route, DeveloperRoute):
        name = getattr(route, 'name', None)
        if type(name) is not str:
            raise RouteError('ROUTE_CONFIG_INVALID')
        key, registered_only = name.lower().replace('_', '-'), False
    elif type(route) is str:
        key, registered_only = route, True
    else:
        raise RouteError('ROUTE_CONFIG_INVALID')
    if config is None:
        from . import load_route_config
        config = load_route_config()
    routes = config.get('routes') if isinstance(config, Mapping) else None
    if not isinstance(routes, Mapping):
        raise RouteError('ROUTE_CONFIG_INVALID')
    entry = routes.get(key)
    if entry is None:
        if registered_only:
            raise RouteError('ROUTE_CONFIG_INVALID')
        return DEFAULT_MAX_TASK_PATHS
    if not isinstance(entry, Mapping):
        raise RouteError('ROUTE_CONFIG_INVALID')
    if 'max_task_paths' not in entry:
        return DEFAULT_MAX_TASK_PATHS
    if not max_task_paths_ok(entry['max_task_paths']):
        raise RouteError('ROUTE_CONFIG_INVALID')
    return entry['max_task_paths']


def resolve_route_max_prompt_bytes(route: Any, *,
                                   config: Mapping[str, Any] | None = None) -> int:
    """Return the effective max prompt bytes for route (#2281).

    route is a registered route name or a DeveloperRoute; config is a
    load_route_config() result (None loads the repository file). A route
    without max_prompt_bytes returns today's default for that route
    (5242880 for claude, agy and opencode, #2281). An invalid value, unknown
    str route or bad config raises RouteError('ROUTE_CONFIG_INVALID').
    """
    if isinstance(route, DeveloperRoute):
        name = getattr(route, 'name', None)
        if type(name) is not str:
            raise RouteError('ROUTE_CONFIG_INVALID')
        key, registered_only = name.lower().replace('_', '-'), False
        adapter_config = getattr(route, 'config', None)
    elif type(route) is str:
        key, registered_only = route, True
        adapter_config = None
    else:
        raise RouteError('ROUTE_CONFIG_INVALID')
    if config is None and isinstance(adapter_config, Mapping) and 'max_prompt_bytes' in adapter_config:
        val = adapter_config['max_prompt_bytes']
        if not max_prompt_bytes_ok(val):
            raise RouteError('ROUTE_CONFIG_INVALID')
        return val
    if config is None:
        from . import load_route_config
        config = load_route_config()
    routes = config.get('routes') if isinstance(config, Mapping) else None
    if not isinstance(routes, Mapping):
        raise RouteError('ROUTE_CONFIG_INVALID')
    entry = routes.get(key)
    if entry is None:
        if registered_only:
            raise RouteError('ROUTE_CONFIG_INVALID')
        return DEFAULT_ROUTE_MAX_PROMPT_BYTES.get(key, DEFAULT_CLAUDE_MAX_PROMPT_BYTES)
    if not isinstance(entry, Mapping):
        raise RouteError('ROUTE_CONFIG_INVALID')
    if 'max_prompt_bytes' not in entry:
        return DEFAULT_ROUTE_MAX_PROMPT_BYTES.get(key, DEFAULT_CLAUDE_MAX_PROMPT_BYTES)
    val = entry['max_prompt_bytes']
    if not max_prompt_bytes_ok(val):
        raise RouteError('ROUTE_CONFIG_INVALID')
    return val


def _default_runner(argv, cwd, env, timeout, *, on_child=None, stdout_collector=None,
                    max_stdout_bytes=MAX_STDOUT_BYTES, max_stderr_bytes=MAX_STDERR_BYTES):
    started = time.monotonic()
    deadline = started + timeout
    lifecycle = CLIProcessLifecycle('direct-developer-route', deadline=deadline + 5)
    out, err = bytearray(), bytearray()
    process = None
    # The boundary probes use this runner too, without a child callback.
    channel = developer_run_stop.local_channel() if on_child is not None else None
    lifecycle.__enter__()
    try:
        developer_run_stop.check_local(channel)
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   shell=False, close_fds=True, start_new_session=True)
        lifecycle.own(process)
        selector = selectors.DefaultSelector()
        try:
            if on_child is not None:
                on_child(process.pid)
            for stream, name in ((process.stdout, 'stdout'), (process.stderr, 'stderr')):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_READ, name)
            while selector.get_map():
                lifecycle.check()
                developer_run_stop.check_local(channel, process)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError from None
                for key, _ in selector.select(min(remaining, 0.1)):
                    chunk = os.read(key.fileobj.fileno(), 8192)
                    if not chunk:
                        selector.unregister(key.fileobj)
                    elif key.data == 'stdout' and stdout_collector is not None:
                        stdout_collector.feed(chunk)
                    else:
                        target, cap = ((out, max_stdout_bytes) if key.data == 'stdout'
                                       else (err, max_stderr_bytes))
                        if len(target) + len(chunk) > cap:
                            raise RouteError('ROUTE_OUTPUT_TOO_LARGE')
                        target.extend(chunk)
            developer_run_stop.wait_local(channel, process, deadline)
            stdout_bytes = (stdout_collector.finish()
                            if stdout_collector is not None else bytes(out))
            return process.returncode, stdout_bytes, bytes(err)
        finally:
            selector.close()
            process.stdout.close()
            process.stderr.close()
    finally:
        lifecycle.__exit__(None, None, None)
        if channel is not None and channel.requested:
            channel.proven = lifecycle.cleanup_confirmed is True
        _default_runner.last_cleanup_status = 'CONFIRMED' if lifecycle.cleanup_confirmed else 'UNKNOWN'


_default_runner.last_cleanup_status = 'UNKNOWN'


def _route_code(route, suffix):
    return route.name.upper() + '_' + suffix


def _snapshot_value(value):
    """Canonicalize snapshots while retaining only diagnostic-safe file names."""
    if isinstance(value, Mapping):
        return dict(value)
    if hasattr(value, '__dict__'):
        return dict(vars(value))
    raise RouteError('ROUTE_SNAPSHOT_INVALID')


_FIXED_STEP_RE = re.compile(r'[a-z][a-z0-9_]{0,63}')
_FIXED_CODE_RE = re.compile(r'[A-Z0-9_]{1,64}')
_GIT_SUBCOMMAND_RE = re.compile(r'[a-z][a-z0-9-]{0,31}')


def _snapshot_output_invalid_facts(step, subcommand, *, inner_code='GIT_OUTPUT_INVALID'):
    return {
        'snapshot_step': step,
        'git_subcommand': subcommand,
        'git_exit_status': 0,
        'inner_code': inner_code,
    }


def _snapshot_failure_facts(exc, *, default_step):
    """Return bounded, fixed refusal facts for a snapshot or status failure."""
    if isinstance(exc, RouteError):
        raw_facts = exc.facts if isinstance(exc.facts, Mapping) else {}
        step = raw_facts.get('snapshot_step')
        if type(step) is not str or _FIXED_STEP_RE.fullmatch(step) is None:
            step = default_step
        inner = raw_facts.get('inner_code', exc.code)
        if type(inner) is not str or _FIXED_CODE_RE.fullmatch(inner) is None:
            inner = 'ROUTE_GIT_INSPECTION_FAILED'
        facts = {'snapshot_step': step, 'inner_code': inner}
        subcommand = raw_facts.get('git_subcommand')
        if type(subcommand) is str and _GIT_SUBCOMMAND_RE.fullmatch(subcommand) is not None:
            facts['git_subcommand'] = subcommand
        exit_status = raw_facts.get('git_exit_status')
        if type(exit_status) is int:
            facts['git_exit_status'] = exit_status
        return facts
    if isinstance(exc, LLMToolError):
        step = getattr(exc, 'snapshot_step', None)
        if type(step) is not str or _FIXED_STEP_RE.fullmatch(step) is None:
            step = default_step
        inner = getattr(exc, 'completion_code', None)
        if type(inner) is not str or _FIXED_CODE_RE.fullmatch(inner) is None:
            inner = 'GIT_INSPECTION_FAILED'
        facts = {'snapshot_step': step, 'inner_code': inner}
        started = getattr(exc, 'git_started', None)
        subcommand = getattr(exc, 'git_subcommand', None)
        if started is True and type(subcommand) is str and _GIT_SUBCOMMAND_RE.fullmatch(subcommand) is not None:
            facts['git_subcommand'] = subcommand
        exit_status = getattr(exc, 'git_exit_status', None)
        if type(exit_status) is int:
            facts['git_exit_status'] = exit_status
        return facts
    return {'snapshot_step': default_step, 'inner_code': 'UNEXPECTED_ERROR'}


def _snapshot_git(root, step, args, *, limit):
    subcommand = args[0]
    try:
        raw = task_completion._git(root, args, limit=limit)
    except LLMToolError as exc:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_failure_facts(exc, default_step=step),
        ) from None
    except Exception as exc:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_failure_facts(exc, default_step=step),
        ) from None
    if type(raw) is not bytes:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_output_invalid_facts(step, subcommand),
        )
    return raw


def capture_snapshot(root):
    """Fingerprint worktree files and read-only Git identity/state."""
    root = Path(root).resolve(strict=True)

    files = {}
    for base, dirs, names in os.walk(root, topdown=True, followlinks=False):
        if Path(base) == root:
            dirs[:] = [name for name in dirs if name != '.git']
        for name in list(dirs):
            path = Path(base) / name
            if path.is_symlink():
                rel = path.relative_to(root).as_posix()
                files[rel] = ('symlink', os.readlink(path))
                dirs.remove(name)
        for name in names:
            path = Path(base) / name
            rel = path.relative_to(root).as_posix()
            try:
                info = path.lstat()
                if stat.S_ISLNK(info.st_mode):
                    files[rel] = ('symlink', os.readlink(path))
                elif stat.S_ISREG(info.st_mode):
                    files[rel] = (stat.S_IMODE(info.st_mode),
                                  hashlib.sha256(path.read_bytes()).hexdigest())
                else:
                    files[rel] = ('unsupported', stat.S_IFMT(info.st_mode))
            except OSError:
                files[rel] = ('unavailable',)
    branch_raw = _snapshot_git(root, 'branch', ('branch', '--show-current'), limit=4096)
    try:
        branch = branch_raw.decode().strip()
    except UnicodeError:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_output_invalid_facts('branch', 'branch'),
        ) from None
    if branch:
        branch_ref_raw = _snapshot_git(
            root, 'branch_ref', ('rev-parse', '--verify', f'refs/heads/{branch}'),
            limit=4096)
        try:
            branch_ref = branch_ref_raw.decode().strip()
        except UnicodeError:
            raise RouteError(
                'ROUTE_GIT_INSPECTION_FAILED',
                facts=_snapshot_output_invalid_facts('branch_ref', 'rev-parse'),
            ) from None
        if not branch_ref:
            raise RouteError(
                'ROUTE_GIT_INSPECTION_FAILED',
                facts=_snapshot_output_invalid_facts('branch_ref', 'rev-parse'),
            )
    else:
        branch_ref = ''
    git_dir_raw = _snapshot_git(
        root, 'git_dir', ('rev-parse', '--path-format=absolute', '--git-dir'), limit=4096)
    try:
        git_dir_text = git_dir_raw.decode().strip()
    except UnicodeError:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_output_invalid_facts('git_dir', 'rev-parse'),
        ) from None
    if not git_dir_text:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_output_invalid_facts('git_dir', 'rev-parse'),
        )
    git_dir = Path(git_dir_text)
    common_dir_raw = _snapshot_git(
        root, 'common_dir', ('rev-parse', '--path-format=absolute', '--git-common-dir'),
        limit=4096)
    try:
        common_dir_text = common_dir_raw.decode().strip()
    except UnicodeError:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_output_invalid_facts('common_dir', 'rev-parse'),
        ) from None
    if not common_dir_text:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_output_invalid_facts('common_dir', 'rev-parse'),
        )
    common_dir = Path(common_dir_text)
    refs_raw = _snapshot_git(
        root,
        'refs',
        ('for-each-ref', '--format=%(refname) %(objectname) %(*objectname) %(objecttype)'),
        limit=REF_SNAPSHOT_MAX_BYTES,
    )
    refs = {}
    try:
        for line in refs_raw.decode().splitlines():
            name, object_id, peeled_id, object_type = line.split(' ', 3)
            if not name or not object_id or not object_type:
                raise ValueError('empty ref field')
            commit_id = peeled_id or (object_id if object_type == 'commit' else '')
            refs[name] = (object_id, commit_id)
    except (UnicodeError, ValueError):
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_output_invalid_facts('refs', 'for-each-ref'),
        ) from None
    # Read after refs: a list older than refs could miss a new worktree's branch.
    branch_line = b'branch refs/heads/'
    worktree_raw = _snapshot_git(
        root, 'worktree_branches', ('worktree', 'list', '--porcelain'),
        limit=1024 * 1024)
    try:
        worktree_branches = frozenset(
            line[len(branch_line):].decode('utf-8', 'strict')
            for line in worktree_raw.split(b'\n')
            if line.startswith(branch_line)) - {branch}
    except UnicodeError:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_output_invalid_facts('worktree_branches', 'worktree'),
        ) from None
    head_raw = _snapshot_git(root, 'head', ('rev-parse', '--verify', 'HEAD'), limit=4096)
    try:
        head = head_raw.decode().strip()
    except UnicodeError:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_output_invalid_facts('head', 'rev-parse'),
        ) from None
    if not head:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_output_invalid_facts('head', 'rev-parse'),
        )
    head_commits_raw = _snapshot_git(
        root, 'head_commits', ('rev-list', '--topo-order', 'HEAD'), limit=1024 * 1024)
    try:
        head_commits = frozenset(head_commits_raw.decode().splitlines())
    except UnicodeError:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_output_invalid_facts('head_commits', 'rev-list'),
        ) from None

    def file_digest(path):
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except FileNotFoundError:
            return None

    def common_config_digest(path, current_branch, existing_branches, default_branches):
        """Fingerprint common config except another existing branch's tracking data."""
        try:
            raw = task_completion._git(
                root, ('config', '--no-includes', '--null', '--list', '--file', str(path)),
                limit=1024 * 1024)
        except Exception:
            # Preserve a marker so _git_state_changed can reject an invalid
            # config even when both snapshots see the same malformed bytes.
            try:
                raw = path.read_bytes()
            except OSError:
                raw = b''
            return 'INVALID:' + hashlib.sha256(raw).hexdigest()
        entries = []
        for record in raw.split(b'\0'):
            if not record:
                continue
            key, separator, value = record.partition(b'\n')
            if not separator:
                # In --null --list output a key without a value separator is
                # Git's valueless boolean key, equivalent to an explicit true.
                value = b'true'
            # Git writes remote/merge when another Task pushes an existing
            # non-default branch. Keep all other branch variables significant.
            if key.startswith(b'branch.'):
                subsection, dot, variable = key[len(b'branch.'):].rpartition(b'.')
                if (dot and subsection != os.fsencode(current_branch) and
                        subsection in existing_branches and
                        subsection not in default_branches and
                        variable in (b'remote', b'merge')):
                    continue
            entries.append((key, value))
        digest = hashlib.sha256()
        for key, value in entries:
            digest.update(len(key).to_bytes(8, 'big'))
            digest.update(key)
            digest.update(len(value).to_bytes(8, 'big'))
            digest.update(value)
        return digest.hexdigest()

    # Only tracking values for branches that already exist can be concurrent
    # push -u bookkeeping. Protect conventional and configured default branches.
    existing_branches = {
        os.fsencode(name[len('refs/heads/'):]) for name in refs
        if name.startswith('refs/heads/')
    }
    default_branches = {b'main', b'master', b'default'}
    try:
        configured_default = task_completion._git(
            root, ('config', '--no-includes', '--get', 'init.defaultBranch'),
            limit=4096).decode().strip()
        if configured_default:
            default_branches.add(os.fsencode(configured_default))
    except LLMToolError:
        pass
    try:
        remote_head = task_completion._git(
            root, ('symbolic-ref', '--quiet', 'refs/remotes/origin/HEAD'),
            limit=4096).decode().strip()
        if remote_head.startswith('refs/remotes/origin/'):
            default_branches.add(os.fsencode(remote_head[len('refs/remotes/origin/'):]))
    except LLMToolError:
        pass

    index_raw = _snapshot_git(root, 'index', ('ls-files', '--stage', '-z'), limit=1024 * 1024)
    if index_raw and (not index_raw.endswith(b'\0') or
                      any(b'\t' not in record for record in index_raw.split(b'\0') if record)):
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_output_invalid_facts('index', 'ls-files'),
        )
    stash_raw = _snapshot_git(
        root, 'stash', ('for-each-ref', '--format=%(objectname)', 'refs/stash'), limit=4096)
    try:
        stash_text = stash_raw.decode('ascii').strip()
    except UnicodeError:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_output_invalid_facts('stash', 'for-each-ref'),
        ) from None
    if stash_text and re.fullmatch(r'[0-9a-f]{40}', stash_text) is None:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_output_invalid_facts('stash', 'for-each-ref'),
        )
    git = {
        'head': head,
        'branch': branch,
        'branch_ref': branch_ref,
        'git_dir': str(git_dir),
        'index': index_raw,
        'stash': stash_raw.strip(),
        'refs': refs,
        'worktree_branches': worktree_branches,
        'head_commits': head_commits,
        'config_worktree': file_digest(git_dir / 'config.worktree'),
        'config_common': common_config_digest(
            common_dir / 'config', branch, existing_branches, default_branches),
    }
    pointer = root / '.git'
    if pointer.is_symlink():
        git['pointer'] = ('symlink', os.readlink(pointer))
    elif pointer.is_file():
        git['pointer'] = ('file', pointer.read_bytes())
    else:
        git['pointer'] = ('directory',)
    return {'files': files, 'git_state': git}


def _changed_files(before: Any, after: Any) -> tuple[str, ...]:
    """Compare tree maps when supplied; generic snapshots may expose ``files``."""
    left, right = _snapshot_value(before), _snapshot_value(after)
    a, b = left.get('files', {}), right.get('files', {})
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        return tuple(sorted(str(key) for key in set(a) | set(b) if a.get(key) != b.get(key)))
    return ()


def _changed_symlink(before: Any, after: Any, paths: tuple[str, ...]) -> bool:
    left, right = _snapshot_value(before), _snapshot_value(after)
    a, b = left.get('files', {}), right.get('files', {})
    return any((isinstance(a.get(path), tuple) and a[path] and a[path][0] == 'symlink') or
               (isinstance(b.get(path), tuple) and b[path] and b[path][0] == 'symlink')
               for path in paths)


def _git_signature(snapshot):
    state = _snapshot_value(snapshot)
    git_state = state.get('git_state')
    if git_state is not None:
        return json.dumps(git_state, sort_keys=True, default=lambda item: item.hex()
                          if isinstance(item, bytes) else str(item))
    return tuple(state.get(key) for key in ('root', 'common_dir', 'branch', 'head'))


def _other_worktree_ref(name, worktree_branches):
    """Return whether ``name`` is a branch, or its tracking ref, of another worktree."""
    if name.startswith('refs/heads/'):
        return name[len('refs/heads/'):] in worktree_branches
    if name.startswith('refs/remotes/'):
        _remote, _separator, branch = name[len('refs/remotes/'):].partition('/')
        return branch in worktree_branches
    return False


def _git_state_difference(before, after):
    """Return the first differing fixed state label, or None.

    Labels are a closed set and carry no ref name, SHA, path or config value.
    Unrelated shared refs and other worktrees' branches are tolerated.
    """
    left, right = _snapshot_value(before), _snapshot_value(after)
    a, b = left.get('git_state'), right.get('git_state')
    if not isinstance(a, Mapping) or not isinstance(b, Mapping):
        return 'IDENTITY' if _git_signature(before) != _git_signature(after) else None
    for key in ('head', 'branch', 'branch_ref', 'git_dir', 'index', 'stash',
                'pointer', 'config_worktree', 'config_common'):
        if (key == 'config_common' and
                (str(a.get(key, '')).startswith('INVALID:') or
                 str(b.get(key, '')).startswith('INVALID:'))):
            return key.upper()
        if a.get(key) != b.get(key):
            return key.upper()
    before_refs, after_refs = a.get('refs', {}), b.get('refs', {})
    before_head_commits = a.get('head_commits', frozenset())
    d6_new_commits = b.get('head_commits', frozenset()) - before_head_commits
    worktree_branches = b.get('worktree_branches', frozenset())
    for name in set(before_refs) | set(after_refs):
        before_ref, after_ref = before_refs.get(name), after_refs.get(name)
        if before_ref == after_ref:
            continue
        if name == 'refs/stash' or name.startswith('refs/notes/'):
            return 'REFS'
        if _other_worktree_ref(name, worktree_branches):
            continue
        if after_ref and (after_ref[1] == b.get('head') or
                          after_ref[1] in d6_new_commits):
            return 'REFS'
    return None


def _git_state_changed(before, after):
    """Detect owned Git changes while tolerating unrelated shared refs."""
    return _git_state_difference(before, after) is not None


def _git_state_refusal(route, label, *, detail=None):
    facts = {'git_state_label': label}
    if detail:
        facts.update(detail)
    return RouteError(_route_code(route, f'GIT_STATE_CHANGED_{label}'),
                      facts=facts)


def _git_status_paths(root):
    """Return dirty and ignored paths from porcelain v1."""
    try:
        raw = task_completion._git(
            root, ('status', '--porcelain=v1', '-z', '--untracked-files=all', '--ignored'),
            limit=1024 * 1024)
    except LLMToolError as exc:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_failure_facts(exc, default_step='status'),
        ) from None
    except Exception as exc:
        raise RouteError(
            'ROUTE_GIT_INSPECTION_FAILED',
            facts=_snapshot_failure_facts(exc, default_step='status'),
        ) from None
    if type(raw) is not bytes:
        raise RouteError(
            'ROUTE_GIT_STATUS_INVALID',
            facts=_snapshot_output_invalid_facts(
                'status', 'status', inner_code='ROUTE_GIT_STATUS_INVALID'),
        )
    if raw and not raw.endswith(b'\0'):
        raise RouteError(
            'ROUTE_GIT_STATUS_INVALID',
            facts=_snapshot_output_invalid_facts(
                'status', 'status', inner_code='ROUTE_GIT_STATUS_INVALID'),
        )
    records = raw.split(b'\0')
    paths = []
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if not record:
            continue
        if len(record) < 4 or record[2:3] != b' ':
            raise RouteError(
                'ROUTE_GIT_STATUS_INVALID',
                facts=_snapshot_output_invalid_facts(
                    'status', 'status', inner_code='ROUTE_GIT_STATUS_INVALID'),
            )
        try:
            paths.append(record[3:].decode('utf-8', 'strict'))
        except UnicodeError:
            raise RouteError(
                'ROUTE_GIT_STATUS_INVALID',
                facts=_snapshot_output_invalid_facts(
                    'status', 'status', inner_code='ROUTE_GIT_STATUS_INVALID'),
            ) from None
        # Porcelain -z emits the original path in a second NUL record for a
        # rename/copy. Both ends are potentially outside the authorized set.
        if record[:2] in (b'R ', b'C ', b' R', b' C'):
            if index >= len(records) or not records[index]:
                raise RouteError(
                    'ROUTE_GIT_STATUS_INVALID',
                    facts=_snapshot_output_invalid_facts(
                        'status', 'status', inner_code='ROUTE_GIT_STATUS_INVALID'),
                )
            try:
                paths.append(records[index].decode('utf-8', 'strict'))
            except UnicodeError:
                raise RouteError(
                    'ROUTE_GIT_STATUS_INVALID',
                    facts=_snapshot_output_invalid_facts(
                        'status', 'status', inner_code='ROUTE_GIT_STATUS_INVALID'),
                ) from None
            index += 1
    return tuple(paths)


def _result_evidence(route, parsed):
    """Basis evidence from the route's own parsed output; any doubt gives none."""
    hook = getattr(route, 'provider_evidence', None)
    if not callable(hook):
        return None
    try:
        evidence = hook(parsed)
    except Exception:
        return None
    if (isinstance(evidence, Mapping) and set(evidence) == {'basis', 'accepted'} and
            evidence['accepted'] is True):
        return accepted_evidence(evidence['basis'])
    return None


def _result_outside_reads(route, parsed):
    """Metadata-only out-of-scope read observations from the route, else None."""
    hook = getattr(route, 'outside_reads', None)
    if not callable(hook):
        return None
    try:
        observed = hook(parsed)
    except Exception:
        return None
    if (isinstance(observed, Mapping) and set(observed) == {'count', 'targets'} and
            type(observed['count']) is int and observed['count'] >= 0 and
            type(observed['targets']) is tuple and
            all(type(item) is str for item in observed['targets'])):
        return {'count': observed['count'], 'targets': observed['targets']}
    return None


def _quota_evidence(route, parsed):
    """{condition: QUOTA_EXHAUSTED} only when a parsed provider field reports it."""
    hook = getattr(route, 'provider_quota_reported', None)
    if not callable(hook):
        return None
    try:
        reported = hook(parsed)
    except Exception:
        return None
    return dict(QUOTA_EXHAUSTED_EVIDENCE) if reported is True else None


def _exit_diagnostic(code, stderr):
    """#1606: exit code plus a bounded, screened, one-line stderr tail."""
    from ..task_submission_cli import _redact_rejected_output
    from ..test_output_excerpts import _emitted_sensitive
    text = _redact_rejected_output(stderr.decode('utf-8', 'replace'))
    text = ''.join(c for c in text.replace('\n', ' | ') if ' ' <= c <= '~')
    reason = 'exit_code=%d stderr_tail=%s' % (code, text[-1536:])
    if _emitted_sensitive(reason):
        return 'exit_code=%d stderr_tail=[withheld]' % code
    return reason


def _post_run_execution_facts(code, stdout, started, execute):
    return {
        'process_exit_code': code if type(code) is int else None,
        'stdout_sha256': hashlib.sha256(stdout).hexdigest() if type(stdout) is bytes else None,
        'elapsed_ms': int((time.monotonic() - started) * 1000),
        'cleanup_status': 'CONFIRMED' if getattr(execute, 'last_cleanup_status', None) == 'CONFIRMED' else 'UNKNOWN',
    }


def _fire_delivered(route, on_delivered):
    """Call ``on_delivered`` once; its RouteError passes through unchanged."""
    if on_delivered is None:
        return
    try:
        on_delivered()
    except RouteError:
        raise
    except Exception:
        raise RouteError(_route_code(route, 'DELIVERY_CALLBACK_FAILED')) from None


def _worktree_check(route, worktree_check):
    """#4478: run the caller's project worktree check, or refuse with its code.

    ``worktree_check`` is None (own mode: nothing runs) or a callable that
    raises the protected runner's refusal. The refusal keeps the runner's
    fixed code (its ``completion_code``); anything without one refuses
    <ROUTE>_D6_BINDING_INVALID.
    """
    if worktree_check is None:
        return
    try:
        worktree_check()
    except Exception as exc:
        code = getattr(exc, 'completion_code', None)
        if type(code) is not str or _ERROR_CODE.fullmatch(code) is None:
            code = _route_code(route, 'D6_BINDING_INVALID')
        raise RouteError(code) from None


def _partial_work_facts(root, snapshot, before, before_status_paths, route=None,
                        worktree_check=None):
    """Observe whether the D6 worktree holds partial work after a run refusal."""
    if worktree_check is not None:
        try:
            # #4478: no Git after a run in a project worktree that fails its check.
            _worktree_check(route, worktree_check)
        except Exception:
            return {'d6_partial_work': 'UNKNOWN', 'changed_files': ()}
    try:
        after = snapshot(root)
        changed_paths = _changed_files(before, after)
        after_status_paths = set(_git_status_paths(root))
        new_status_paths = tuple(sorted(after_status_paths - before_status_paths))
        all_changed = tuple(sorted(set(changed_paths) | set(new_status_paths)))
        return {
            'd6_partial_work': bool(all_changed),
            'changed_files': all_changed[:200],
        }
    except Exception:
        return {
            'd6_partial_work': 'UNKNOWN',
            'changed_files': (),
        }


def _apply_command_decision(route, value, proof, command_decision):
    """Only an explicit 'on' can invoke the route's command hook."""
    try:
        answer = command_decision(deepcopy(dict(proof)))
    except RouteError:
        raise
    except Exception:
        raise RouteError('COMMAND_DECISION_FAILED') from None
    if type(answer) is not str:
        raise RouteError('COMMAND_DECISION_FAILED')
    if answer == 'off':
        return
    if answer != 'on':
        raise RouteError(answer if _ERROR_CODE.fullmatch(answer) else 'COMMAND_DECISION_FAILED')
    enable = getattr(route, 'enable_commands', None)
    if not callable(enable):
        raise RouteError('COMMANDS_UNSUPPORTED')
    enable(value)


def run_route(route: DeveloperRoute, request: Mapping[str, Any], *, gate,
              runner=None, boundary, snapshot, on_launch=None, on_delivered=None,
              on_child=None, max_stdout_bytes=None, max_stderr_bytes=None,
              command_decision=None, worktree_check=None):
    """Run one route only after dispatch, D6, and OS write-boundary checks.

    Optional command_decision receives a copy of the checked proof before
    input preparation and returns 'off', 'on' or a RouteError code.

    ``worktree_check`` (optional, #4478) is given only for a project
    worktree: a callable with no arguments that raises the protected
    runner's refusal. It runs before the dispatch gate (a caller's gate may
    re-read its D6) and so before the first Git read of the worktree in this
    function, and again after the Developer process has
    ended and before the after-run snapshot (and before the partial-work
    snapshot of an oversized output). A refusal raises a RouteError with the
    runner's fixed code and starts no further Git in the worktree. None (the
    default, own mode) runs nothing and changes nothing.

    ``max_stdout_bytes`` and ``max_stderr_bytes`` (optional, #4200) are the
    run's own stream bounds: a whole number from 1 up to ``MAX_STDOUT_BYTES``
    or ``MAX_STDERR_BYTES``. Any other value is refused with
    <ROUTE>_REQUEST_INVALID before anything is started. None (the default)
    keeps exactly those maxima.

    ``on_launch`` (optional, no arguments) is called once at the launch
    boundary: after request validation, the dispatch/D6 gate, write-boundary
    verification and route input preparation, right before the process
    starts. No refusal before that point calls it. ``on_child`` runs only for
    the managed provider process once the lifecycle owns it. Boundary probes
    never receive the callback.

    ``on_delivered`` (optional, no arguments) is called once at the delivery
    boundary (#1502 WP-F design section 2.2 step 5): after every
    provider-result check has passed (output parsed, status, model evidence
    equal to the requested model, exit 0) and before the RouteResult is
    built. The process the runner starts may be a wrapper, so the runner
    starting is not delivery. It is never passed to a runner, so boundary
    probes cannot fire it. A RouteError it raises is re-raised with its own
    code; any other exception gives <ROUTE>_DELIVERY_CALLBACK_FAILED. Either
    way no RouteResult is returned.
    """
    started = time.monotonic()
    if on_launch is not None and not callable(on_launch):
        raise RouteError(_route_code(route, 'REQUEST_INVALID'))
    stream_caps = {}
    for key, given, ceiling in (('max_stdout_bytes', max_stdout_bytes, MAX_STDOUT_BYTES),
                                ('max_stderr_bytes', max_stderr_bytes, MAX_STDERR_BYTES)):
        if given is None:
            continue
        if type(given) is not int or not 1 <= given <= ceiling:
            raise RouteError(_route_code(route, 'REQUEST_INVALID'))
        stream_caps[key] = given
    stdout_cap = stream_caps.get('max_stdout_bytes', MAX_STDOUT_BYTES)
    stderr_cap = stream_caps.get('max_stderr_bytes', MAX_STDERR_BYTES)
    if on_child is not None and (not callable(on_child) or runner is not None):
        raise RouteError(_route_code(route, 'REQUEST_INVALID'))
    if on_delivered is not None and not callable(on_delivered):
        raise RouteError(_route_code(route, 'REQUEST_INVALID'))
    if worktree_check is not None and not callable(worktree_check):
        raise RouteError(_route_code(route, 'REQUEST_INVALID'))
    try:
        value = route.validate_request(request)
    except RouteError:
        raise
    except Exception:
        raise RouteError(_route_code(route, 'REQUEST_INVALID')) from None
    if not callable(gate):
        raise RouteError(_route_code(route, 'DISPATCH_DENIED'))
    # #4478: before the gate too, since a caller's gate may re-read its D6.
    _worktree_check(route, worktree_check)
    try:
        decision = gate()
    except Exception:
        raise RouteError(_route_code(route, 'DISPATCH_DENIED')) from None
    if decision is not True and getattr(decision, 'allowed', None) is not True:
        raise RouteError(_route_code(route, 'DISPATCH_DENIED'), blocked_reason='OWNER_DISPATCH_DENIED')
    try:
        before_git = task_completion.collect_git_snapshot(value['root'])
    except Exception as exc:
        raise RouteError(
            _route_code(route, 'D6_BINDING_INVALID'),
            facts=_snapshot_failure_facts(exc, default_step='git_snapshot'),
        ) from None
    if (before_git.branch != value['expected_branch'] or
            before_git.head != value['expected_head'] or not before_git.clean):
        raise RouteError(_route_code(route, 'D6_BINDING_INVALID'))
    try:
        before = snapshot(value['root'])
    except Exception as exc:
        raise _git_state_refusal(
            route, 'PRE_SPAWN_SNAPSHOT',
            detail=_snapshot_failure_facts(exc, default_step='snapshot')) from None
    try:
        before_status_paths = set(_git_status_paths(value['root']))
    except Exception as exc:
        raise _git_state_refusal(
            route, 'PRE_SPAWN_SNAPSHOT',
            detail=_snapshot_failure_facts(exc, default_step='status')) from None
    try:
        boundary = route.configure_boundary(boundary)
    except Exception:
        raise RouteError('BLOCKED_WRITE_ISOLATION',
                         blocked_reason='UNSUPPORTED_BOUNDARY') from None
    if boundary is None or not all(callable(getattr(boundary, method, None))
                                   for method in ('prepare', 'verify')):
        raise RouteError('BLOCKED_WRITE_ISOLATION', blocked_reason='UNSUPPORTED_BOUNDARY')
    root = Path(value['root'])
    root_git = root / '.git'
    resolved_git = root_git.resolve(strict=False)
    folders_to_create = []
    for item in value['write_paths']:
        # Refuse write paths with any .git component regardless of case.
        if any(part.casefold() == '.git' for part in Path(item).parts):
            raise RouteError('BLOCKED_WRITE_ISOLATION',
                             blocked_reason='BOUNDARY_PREPARATION_FAILED')
        rel_parent = Path(item).parent
        target_parent = root / rel_parent
        try:
            resolved_parent = target_parent.resolve(strict=False)
        except Exception:
            raise RouteError('BLOCKED_WRITE_ISOLATION',
                             blocked_reason='BOUNDARY_PREPARATION_FAILED') from None
        if resolved_parent != root and root not in resolved_parent.parents:
            raise RouteError('BLOCKED_WRITE_ISOLATION',
                             blocked_reason='BOUNDARY_PREPARATION_FAILED')
        if (target_parent == root_git or root_git in target_parent.parents or
                resolved_parent == resolved_git or resolved_git in resolved_parent.parents or
                '.git' in rel_parent.parts):
            raise RouteError('BLOCKED_WRITE_ISOLATION',
                             blocked_reason='BOUNDARY_PREPARATION_FAILED')
        current = root
        for part in Path(item).parts:
            current = current / part
            if current.is_symlink():
                raise RouteError('BLOCKED_WRITE_ISOLATION',
                                 blocked_reason='BOUNDARY_PREPARATION_FAILED')
        if not target_parent.exists():
            if target_parent not in folders_to_create:
                folders_to_create.append(target_parent)
        elif not target_parent.is_dir():
            raise RouteError('BLOCKED_WRITE_ISOLATION',
                             blocked_reason='BOUNDARY_PREPARATION_FAILED')
    for folder in folders_to_create:
        try:
            os.makedirs(folder, mode=0o755, exist_ok=True)
        except OSError:
            raise RouteError('BLOCKED_WRITE_ISOLATION',
                             blocked_reason='BOUNDARY_PREPARATION_FAILED') from None
    private_tmp = tempfile.mkdtemp(prefix='llmtool-route-')
    os.chmod(private_tmp, 0o700)
    requested_states = value.get('state_dirs', ())
    try:
        if type(requested_states) not in (tuple, list):
            raise ValueError
        private_root = Path(private_tmp).resolve(strict=True)
        for item in requested_states:
            if type(item) is not str or not os.path.isabs(item):
                raise ValueError
            state_path = Path(item).resolve(strict=False)
            if state_path == private_root or private_root not in state_path.parents:
                raise ValueError
    except (OSError, RuntimeError, ValueError):
        shutil.rmtree(private_tmp, ignore_errors=True)
        raise RouteError(_route_code(route, 'REQUEST_INVALID')) from None
    state_dirs = tuple(requested_states) + (private_tmp,)
    if type(value.get('log_path')) is str and not os.path.isabs(value['log_path']):
        value['log_path'] = str(Path(private_tmp) / value['log_path'])
    try:
        prefix, policy_sha256 = boundary.prepare(
            value['root'], value['write_paths'], state_dirs)
        if (type(prefix) not in (tuple, list) or
                any(type(item) is not str for item in prefix) or
                type(policy_sha256) is not str or
                re.fullmatch(r'[0-9a-f]{64}', policy_sha256) is None):
            raise ValueError('invalid boundary preparation')
        proof = boundary.verify(value['root'], value['write_paths'],
                                state_dirs, runner=runner or _default_runner)
    except Exception:
        shutil.rmtree(private_tmp, ignore_errors=True)
        raise RouteError('BLOCKED_WRITE_ISOLATION', blocked_reason='BOUNDARY_PREPARATION_FAILED') from None
    if (not isinstance(proof, Mapping) or proof.get('verified') is not True or
            proof.get('policy_sha256') != policy_sha256):
        shutil.rmtree(private_tmp, ignore_errors=True)
        raise RouteError('BLOCKED_WRITE_ISOLATION', blocked_reason='BOUNDARY_UNVERIFIED')
    try:
        if command_decision is not None:
            _apply_command_decision(route, value, proof, command_decision)
        value['_route_tmpdir'] = private_tmp
        route.prepare_files(private_tmp, value)
        env = route.build_env(private_tmp)
        argv = list(prefix) + route.build_argv(value['executable'], value)
        if on_launch is not None:
            on_launch()
    except RouteError:
        shutil.rmtree(private_tmp, ignore_errors=True)
        raise
    except Exception:
        shutil.rmtree(private_tmp, ignore_errors=True)
        raise RouteError(_route_code(route, 'REQUEST_INVALID')) from None
    execute = runner or _default_runner
    stdout_collector = route.stdout_collector()
    if ('max_stdout_bytes' in stream_caps and stdout_collector is not None and
            type(getattr(stdout_collector, 'max_bytes', None)) is int):
        # A smaller stream bound holds the route's own collector too.
        stdout_collector.max_bytes = min(stdout_collector.max_bytes, stdout_cap)
    try:
        runner_args = (argv, value['root'], env, value['timeout'])
        runner_kwargs = {}
        if on_child is not None:
            runner_kwargs['on_child'] = on_child
        if stdout_collector is not None and execute is _default_runner:
            runner_kwargs['stdout_collector'] = stdout_collector
        if execute is _default_runner:
            runner_kwargs.update(stream_caps)
        code, stdout, stderr = execute(*runner_args, **runner_kwargs)
    except (TimeoutError, subprocess.TimeoutExpired):
        shutil.rmtree(private_tmp, ignore_errors=True)
        exc = RouteError(_route_code(route, 'TIMEOUT'))
        exc.observed_facts.update(
            _partial_work_facts(value['root'], snapshot, before, before_status_paths,
                                route, worktree_check))
        exc.execution_facts = _post_run_execution_facts(None, None, started, execute)
        raise exc from None
    except RouteError as exc:
        shutil.rmtree(private_tmp, ignore_errors=True)
        if exc.code == 'ROUTE_OUTPUT_TOO_LARGE':
            exc.observed_facts.update(
                _partial_work_facts(value['root'], snapshot, before, before_status_paths,
                                    route, worktree_check))
            if exc.execution_facts is None:
                exc.execution_facts = _post_run_execution_facts(None, None, started, execute)
        raise
    except Exception as exc:
        shutil.rmtree(private_tmp, ignore_errors=True)
        raise RouteError(_route_code(route, 'RUNNER_FAILED'), facts={'exception_type': type(exc).__name__}) from None
    except BaseException:
        shutil.rmtree(private_tmp, ignore_errors=True)
        raise
    try:
        route.collect(private_tmp, value)
    except RouteError:
        shutil.rmtree(private_tmp, ignore_errors=True)
        raise
    except Exception:
        shutil.rmtree(private_tmp, ignore_errors=True)
        raise RouteError(_route_code(route, 'COLLECT_FAILED')) from None
    log_text = ''
    log_path = value.get('log_path')
    if log_path is not None:
        try:
            raw_log = Path(log_path).read_bytes()
            # #2281: the route log is read on the Developer result path, so it
            # follows the same 5 MiB ceiling as every other route byte bound.
            if len(raw_log) > HARD_MAX_BYTE_BOUND:
                raise RouteError(_route_code(route, 'MODEL_UNVERIFIED'))
            log_text = raw_log.decode('utf-8')
        except RouteError:
            shutil.rmtree(private_tmp, ignore_errors=True)
            raise
        except (OSError, UnicodeError, TypeError):
            log_text = ''
    shutil.rmtree(private_tmp, ignore_errors=True)
    try:
        if stdout_collector is not None and execute is not _default_runner and type(stdout) is bytes:
            stdout_collector.feed(stdout)
            stdout = stdout_collector.finish()
        if (type(code) is not int or type(stdout) is not bytes or type(stderr) is not bytes or
                len(stdout) > stdout_cap or len(stderr) > stderr_cap):
            raise RouteError(_route_code(route, 'RUNNER_RESULT_INVALID'))
        # #4478: the Developer process has ended; a setting it wrote refuses
        # here, before any Git reads the worktree after the run.
        _worktree_check(route, worktree_check)
        try:
            after = snapshot(value['root'])
        except Exception as exc:
            raise _git_state_refusal(
                route, 'SNAPSHOT',
                detail=_snapshot_failure_facts(exc, default_step='snapshot')) from None
        try:
            after_git = task_completion.collect_git_snapshot(value['root'])
        except Exception as exc:
            raise _git_state_refusal(
                route, 'SNAPSHOT',
                detail=_snapshot_failure_facts(exc, default_step='git_snapshot')) from None
        changed_paths = _changed_files(before, after)
        changed = changed_paths[:200]
        # Git identity/state changes must be classified before cleanliness so a
        # newly-created commit is not mislabeled as ordinary D6 dirtiness. The
        # specific label goes first: a new commit also changes the identity.
        label = _git_state_difference(before, after)
        if label is None and _git_signature(before_git) != _git_signature(after_git):
            label = 'IDENTITY'
        if label is not None:
            raise _git_state_refusal(route, label)
        allowed = set(value['write_paths'])
        try:
            after_status_paths = set(_git_status_paths(value['root']))
        except Exception as exc:
            raise _git_state_refusal(
                route, 'SNAPSHOT',
                detail=_snapshot_failure_facts(exc, default_step='status')) from None
        new_status_paths = after_status_paths - before_status_paths
        scope_violation = (any(path not in allowed for path in new_status_paths) or
                           any(path not in allowed for path in changed_paths) or
                           _changed_symlink(before, after, changed_paths))
        try:
            parsed = route.parse_output(stdout, stderr, log_text)
        except RouteError:
            raise
        except Exception:
            raise RouteError(_route_code(route, 'OUTPUT_INVALID')) from None
        if not isinstance(parsed, Mapping):
            raise RouteError(_route_code(route, 'OUTPUT_INVALID'))
        try:
            route.validate_exit(code, parsed)
        except RouteError:
            raise
        except Exception:
            raise RouteError(_route_code(route, 'OUTPUT_INVALID')) from None
        try:
            quota = route.quota_exhausted(parsed, stderr)
        except Exception:
            raise RouteError(_route_code(route, 'OUTPUT_INVALID')) from None
        quota_progress = {
            'state': 'QUOTA_EXHAUSTED', 'head_sha': after_git.head or 'UNKNOWN',
            'changed_files': list(changed), 'unfinished_checks': ['UNKNOWN'],
            'session_id': parsed.get('session_id')}
        if scope_violation:
            raise RouteError(_route_code(route, 'WRITE_SCOPE_VIOLATION'),
                             facts={'changed_files': changed},
                             progress=quota_progress if quota else None)
        if quota:
            facts = {}
            gateway_code = getattr(route, '_gateway_code', None)
            if type(gateway_code) is str and re.fullmatch(r'[A-Z0-9_]{1,48}', gateway_code):
                facts['gateway_code'] = gateway_code
            # The classifier (and so the refusal code) is unchanged. Evidence is
            # separate provenance: only a parsed provider field gives it, never
            # stderr text or a synthetic/unrelated result (v92 F1/RCA). A
            # signal-terminated process (negative exit) is an interruption or
            # host termination and gives none.
            raise RouteError(_route_code(route, 'QUOTA_EXHAUSTED'),
                             progress=quota_progress, facts=facts,
                             provider_evidence=(_quota_evidence(route, parsed) if code >= 0
                                                else None))
        try:
            route.validate_status(parsed)
        except RouteError:
            raise
        except Exception:
            raise RouteError(_route_code(route, 'OUTPUT_INVALID')) from None
        try:
            verified = route.verified_model(log_text, value['model'])
        except Exception:
            raise RouteError(_route_code(route, 'MODEL_UNVERIFIED')) from None
        if verified is None:
            raise RouteError(_route_code(route, 'MODEL_UNVERIFIED'))
        if verified != value['model']:
            raise RouteError(_route_code(route, 'MODEL_MISMATCH'))
        if code < 0:
            raise RouteError(_route_code(route, 'INTERRUPTED'))
        if code != 0:
            raise RouteError(_route_code(route, 'EXIT_NONZERO'), blocked_reason=(
                _exit_diagnostic(code, stderr) if route.name == 'agy' else None))
        # Delivery boundary: every provider-result check above has passed.
        _fire_delivered(route, on_delivered)
        try:
            stdout_hash = hashlib.sha256(stdout).hexdigest()
            elapsed = int((time.monotonic() - started) * 1000)
            return RouteResult(route.name, str(parsed.get('status', 'DONE')),
                               str(parsed.get('summary', '')), parsed.get('session_id'),
                               verified, value['effort'], parsed.get('usage'), changed,
                               code, stdout_hash, elapsed,
                               getattr(execute, 'last_cleanup_status', 'UNKNOWN'), dict(proof),
                               _result_evidence(route, parsed),
                               stderr_excerpt=developer_stderr.safe_excerpt(stderr),
                               outside_reads=_result_outside_reads(route, parsed))
        except Exception:
            raise RouteError(_route_code(route, 'OUTPUT_INVALID')) from None
    except RouteError as exc:
        if exc.code == 'ROUTE_OUTPUT_TOO_LARGE':
            exc.observed_facts.update(
                _partial_work_facts(value['root'], snapshot, before, before_status_paths,
                                    route, worktree_check))
        if exc.execution_facts is None:
            exc.execution_facts = _post_run_execution_facts(code, stdout, started, execute)
        if exc.stderr_excerpt is None and type(stderr) is bytes:
            exc.stderr_excerpt = developer_stderr.safe_excerpt(stderr)
        raise
