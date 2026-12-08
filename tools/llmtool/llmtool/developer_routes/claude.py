"""Claude CLI adapter for the provider-neutral Developer route contract."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import uuid

from .base import (
    DeveloperRoute,
    MAX_STDOUT_BYTES,
    RouteError,
    resolve_route_max_prompt_bytes,
    usage_reported,
)
from .. import github_identity

# #2302 part 1 (Owner B): the route accepts any well-formed model id; the shared
# admission check (developer_routes.check_route_model) also needs a known family.
# A model the Claude CLI cannot serve fails from the CLI, never by a fallback.
_MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}\Z')
_EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')
_QUOTA = re.compile(r'quota|rate.?limit|usage limit|overloaded|spend.?limit', re.IGNORECASE)
MAX_PROMPT_BYTES = 5 * 1024 * 1024
# #2275: Claude CLI result subtypes kept as structured run evidence. Any other
# subtype string is OTHER; the CLI string itself is never kept.
CLI_SUBTYPES = {
    'success': 'SUCCESS',
    'error_max_turns': 'ERROR_MAX_TURNS',
    'error_during_execution': 'ERROR_DURING_EXECUTION',
    'error_max_budget_usd': 'ERROR_MAX_BUDGET_USD',
    'error_max_structured_output_retries': 'ERROR_MAX_STRUCTURED_OUTPUT_RETRIES',
}
CLI_SUBTYPE_OTHER = 'OTHER'
CLI_MAX_TURNS = 1_000_000
CLI_MAX_DURATION_MS = 86_400_000
# #3000: metadata-only observation of out-of-scope Read, Glob and Grep calls.
OUTSIDE_REPO_PLACEHOLDER = '[outside-repo]'
MAX_OUTSIDE_READ_TARGETS = 64
MAX_OUTSIDE_READ_TARGET_CHARS = 256
_OBSERVED_READ_TOOLS = frozenset(('Read', 'Glob', 'Grep'))


def cli_run_fields(obj):
    """#2275: structured fields of one parsed Claude CLI result object.

    Returns a dict with only the keys the object reports with a valid type:
    subtype (a CLI_SUBTYPES value, or OTHER for any other string), is_error
    (bool), num_turns and duration_ms (bounded non-negative ints; bool is not
    an int). A missing or ill-typed field is absent, never invented. Anything
    that is not a CLI object of type "result" gives {}. No text is kept.
    """
    if type(obj) is not dict or obj.get('type') != 'result':
        return {}
    fields = {}
    subtype = obj.get('subtype')
    if type(subtype) is str:
        fields['subtype'] = CLI_SUBTYPES.get(subtype, CLI_SUBTYPE_OTHER)
    if type(obj.get('is_error')) is bool:
        fields['is_error'] = obj['is_error']
    for key, limit in (('num_turns', CLI_MAX_TURNS), ('duration_ms', CLI_MAX_DURATION_MS)):
        value = obj.get(key)
        if type(value) is int and 0 <= value <= limit:
            fields[key] = value
    return fields


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError('invalid JSON constant')


def _is_protected_write_path(path):
    """#3236: True when a write path is .claude or lies under a .claude directory.

    Only an exact path component counts, so a near-miss name such as
    ``not.claude`` is not refused. The check runs before any process starts.
    """
    return any(part.casefold() == '.claude' for part in path.split('/'))


def _is_canonical_uuid(value):
    if type(value) is not str:
        return False
    try:
        return str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def _quota_fallback():
    """The fixed result for a quota stderr with non-JSON stdout; no stderr text."""
    return {'status': 'error', 'summary': '', 'session_id': None, 'usage': None,
            'raw': {}}


def _is_quota_fallback(parsed):
    """Only the exact quota-fallback shape. A parsed CLI result always has a
    canonical session_id and a non-empty raw object, so it never matches."""
    try:
        return dict(parsed) == _quota_fallback()
    except Exception:
        return False


def _normalize_read_target(tool_name, tool_input, root):
    """Return a repository-relative target for Read/Glob/Grep, or a fixed placeholder."""
    if type(tool_input) is not dict:
        return '.' if tool_name in ('Glob', 'Grep') else OUTSIDE_REPO_PLACEHOLDER
    if tool_name == 'Read':
        raw = tool_input.get('file_path')
        if type(raw) is not str or not raw.strip():
            return OUTSIDE_REPO_PLACEHOLDER
    else:
        raw = tool_input.get('path')
        if raw is None or (type(raw) is str and not raw.strip()):
            return '.'
        if type(raw) is not str:
            return OUTSIDE_REPO_PLACEHOLDER
    if '\x00' in raw or any(ord(char) < 32 or ord(char) == 127 for char in raw):
        return OUTSIDE_REPO_PLACEHOLDER
    try:
        root_resolved = Path(root).resolve(strict=False)
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = root_resolved / candidate
        resolved = candidate.resolve(strict=False)
        return resolved.relative_to(root_resolved).as_posix()
    except (OSError, RuntimeError, ValueError):
        return OUTSIDE_REPO_PLACEHOLDER


def _in_read_scope(rel, read_scope):
    """True when repository-relative ``rel`` lies inside a path in ``read_scope``."""
    if rel in ('.', OUTSIDE_REPO_PLACEHOLDER):
        return False
    return any(rel == scope or rel.startswith(scope + '/') for scope in read_scope)


def _collect_outside_reads(events, root, read_scope):
    """Count and deduplicate out-of-scope Read/Glob/Grep targets from stream events."""
    count = 0
    targets = []
    seen = set()
    for event in events:
        if event.get('type') != 'assistant':
            continue
        message = event.get('message')
        if type(message) is not dict:
            continue
        content = message.get('content')
        if type(content) is not list:
            continue
        for block in content:
            if type(block) is not dict or block.get('type') != 'tool_use':
                continue
            name = block.get('name')
            if name not in _OBSERVED_READ_TOOLS:
                continue
            rel = _normalize_read_target(name, block.get('input'), root)
            if _in_read_scope(rel, read_scope):
                continue
            count += 1
            bounded = rel[:MAX_OUTSIDE_READ_TARGET_CHARS]
            if bounded not in seen:
                seen.add(bounded)
                if len(targets) < MAX_OUTSIDE_READ_TARGETS:
                    targets.append(bounded)
    return {'count': count, 'targets': tuple(targets)}


_DISCARDABLE_LINE_PREFIX = re.compile(rb'^\s*\{\s*"type"\s*:\s*"(?:user|system)"\s*[,}]')


def _kept_assistant_line(item):
    """Return a compact JSONL line with only Read/Glob/Grep tool_use blocks, or None."""
    message = item.get('message')
    if type(message) is not dict:
        return None
    content = message.get('content')
    if type(content) is not list:
        return None
    kept_blocks = []
    for block in content:
        if type(block) is not dict or block.get('type') != 'tool_use':
            continue
        name = block.get('name')
        if name not in _OBSERVED_READ_TOOLS:
            continue
        tool_input = block.get('input')
        kept_input = (
            {key: tool_input[key] for key in ('file_path', 'path') if key in tool_input}
            if type(tool_input) is dict else None
        )
        kept_blocks.append({'type': 'tool_use', 'name': name, 'input': kept_input})
    if not kept_blocks:
        return None
    compact = {'type': 'assistant', 'message': {'content': kept_blocks}}
    return json.dumps(compact, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'


class _ClaudeStdoutCollector:
    """#3484: Keep only the bounded result and read-tool metadata from stream-json."""

    def __init__(self, max_bytes=MAX_STDOUT_BYTES):
        self.max_bytes = max_bytes
        self._kept = bytearray()
        self._line_buf = bytearray()
        self._discard_until_newline = False

    def _append_kept(self, data):
        if len(self._kept) + len(data) > self.max_bytes:
            raise RouteError('ROUTE_OUTPUT_TOO_LARGE')
        self._kept.extend(data)

    def _process_line(self, raw_line):
        stripped = raw_line.rstrip(b'\r')
        if not stripped.strip():
            return
        try:
            text = stripped.decode('utf-8')
            item = json.loads(text, object_pairs_hook=_unique_pairs,
                              parse_constant=_reject_constant)
        except (UnicodeError, ValueError, TypeError, RecursionError):
            self._append_kept(stripped + b'\n')
            return
        if type(item) is not dict:
            self._append_kept(stripped + b'\n')
            return
        event_type = item.get('type')
        if event_type == 'result':
            self._append_kept(stripped + b'\n')
        elif event_type == 'assistant':
            kept = _kept_assistant_line(item)
            if kept is not None:
                self._append_kept(kept)

    def feed(self, chunk):
        if not chunk:
            return
        pos = 0
        if self._discard_until_newline:
            nl = chunk.find(b'\n')
            if nl == -1:
                return
            self._discard_until_newline = False
            pos = nl + 1
        while pos < len(chunk):
            nl = chunk.find(b'\n', pos)
            if nl == -1:
                tail = chunk[pos:]
                if len(self._line_buf) + len(tail) > self.max_bytes:
                    self._line_buf.extend(tail[:self.max_bytes - len(self._line_buf) + 1])
                    if _DISCARDABLE_LINE_PREFIX.match(self._line_buf):
                        self._discard_until_newline = True
                        self._line_buf.clear()
                        return
                    raise RouteError('ROUTE_OUTPUT_TOO_LARGE')
                self._line_buf.extend(tail)
                return
            if self._line_buf:
                self._line_buf.extend(chunk[pos:nl])
                line = bytes(self._line_buf)
                self._line_buf.clear()
            else:
                line = chunk[pos:nl]
            self._process_line(line)
            pos = nl + 1

    def finish(self):
        if self._line_buf:
            line = bytes(self._line_buf)
            self._line_buf.clear()
            self._process_line(line)
        return bytes(self._kept)


REMOTE_HOST_UNAVAILABLE = 'REMOTE_HOST_UNAVAILABLE'
REMOTE_RUN_RESULT_UNKNOWN = 'REMOTE_RUN_RESULT_UNKNOWN'
REMOTE_RUN_FAILED = 'REMOTE_RUN_FAILED'
_FIXED_CODE = re.compile(r'[A-Z0-9_]{1,64}\Z')
# #3718 security v91: the developer outcome a remote refusal means.
REMOTE_OUTCOME_UNAVAILABLE = 'DEVELOPER_UNAVAILABLE'
REMOTE_OUTCOME_UNKNOWN = 'DEVELOPER_OUTCOME_UNKNOWN'
REMOTE_OUTCOME_FACT = 'remote_outcome'
# The host refused admission before this run prepared or launched anything on it.
_REMOTE_ADMISSION_CODES = frozenset(('REMOTE_HOST_BUSY', 'REMOTE_HOST_HELD'))
# The merged remote run could not confirm the launch, the run's result or its cleanup.
_REMOTE_UNKNOWN_CODES = frozenset((REMOTE_RUN_RESULT_UNKNOWN,
                                   'REMOTE_PROCESS_CLEANUP_UNCONFIRMED',
                                   'REMOTE_REMOVAL_UNCONFIRMED'))


def _remote_outcome(code, *, provider_called, cleanup_confirmed, removal_confirmed):
    """#3718: UNAVAILABLE when the host never ran the CLI and everything is confirmed
    clean, else UNKNOWN (launch, result or cleanup uncertain).

    An uncertain launch or cleanup always wins: even a host-unavailable code
    gives UNKNOWN when the removal or process cleanup was not confirmed (#3718
    review v1 F1). Busy and held are admission refusals: this run launched and
    prepared nothing on the host (a held host's unconfirmed cleanup belongs to
    an earlier run), so they stay UNAVAILABLE."""
    if code in _REMOTE_ADMISSION_CODES:
        return REMOTE_OUTCOME_UNAVAILABLE
    if (code in _REMOTE_UNKNOWN_CODES or provider_called is not False or
            cleanup_confirmed is not True or removal_confirmed is not True):
        return REMOTE_OUTCOME_UNKNOWN
    return REMOTE_OUTCOME_UNAVAILABLE


def remote_refusal_outcome(exc):
    """#3718: the developer state a remote Claude route refusal means, else None.

    Only a RouteError the remote runner raised carries the fact, under a
    REMOTE_ code; a local refusal, or anything else, gives None and keeps the
    caller's current state. The caller has already caught the RouteError, so
    only its code and facts are read here.
    """
    code = getattr(exc, 'code', None)
    facts = getattr(exc, 'observed_facts', None)
    if type(code) is not str or not code.startswith('REMOTE_') or not isinstance(facts, dict):
        return None
    value = facts.get(REMOTE_OUTCOME_FACT)
    return value if value in (REMOTE_OUTCOME_UNAVAILABLE, REMOTE_OUTCOME_UNKNOWN) else None


def _remote_route_code(code):
    """#3718: the remote run's own code, kept under a REMOTE_ prefix; never a provider code."""
    if type(code) is not str or _FIXED_CODE.match(code) is None:
        return REMOTE_RUN_FAILED
    if not code.startswith('REMOTE_'):
        code = 'REMOTE_' + code
    return code[:64]


def _mapped_read_target(value, mapper, root):
    """#3718: a host path inside the run directory becomes the same path in the D6.

    A relative path is relative to the run directory, which mirrors the D6,
    so it is kept. Any other absolute host path is outside the repository.
    """
    if type(value) is not str or not value.startswith('/'):
        return value
    try:
        rel = mapper(value)
    except Exception:
        rel = None
    if type(rel) is not str or not rel:
        return OUTSIDE_REPO_PLACEHOLDER
    return str(Path(root) / rel)


def _map_remote_stream(stdout, mapper, root):
    """#3718: map Read/Glob/Grep host paths in the stream-json events to D6 paths.

    Only assistant events with such tool_use blocks are rewritten; every other
    line is passed through byte for byte to the existing collector.
    """
    if type(stdout) is not bytes:
        return stdout
    lines = stdout.split(b'\n')
    for index, line in enumerate(lines):
        if b'"assistant"' not in line:
            continue
        try:
            item = json.loads(line.rstrip(b'\r').decode('utf-8'),
                              object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
        except (UnicodeError, ValueError, TypeError, RecursionError):
            continue
        if type(item) is not dict or item.get('type') != 'assistant':
            continue
        message = item.get('message')
        content = message.get('content') if type(message) is dict else None
        if type(content) is not list:
            continue
        changed = False
        for block in content:
            if (type(block) is not dict or block.get('type') != 'tool_use' or
                    block.get('name') not in _OBSERVED_READ_TOOLS or
                    type(block.get('input')) is not dict):
                continue
            tool_input = block['input']
            for key in ('file_path', 'path'):
                if key in tool_input:
                    mapped = _mapped_read_target(tool_input[key], mapper, root)
                    if mapped != tool_input[key]:
                        tool_input[key] = mapped
                        changed = True
        if changed:
            lines[index] = json.dumps(item, ensure_ascii=False,
                                      separators=(',', ':')).encode('utf-8')
    return b'\n'.join(lines)


_SETTING_NOT_PINNED = object()


# The local ssh process could not be started at all (no executable, no
# permission): no byte left the Mac, so this run created nothing on the host.
_SSH_NOT_STARTED_ERRORS = (FileNotFoundError, PermissionError)


class _HostReachProbe:
    """#3718: wraps the run-directory transport to see how the first host call ended.

    Only positive evidence that the first call never left the Mac counts as
    ``NOT_STARTED``: the local ssh process could not be started. Every other
    failed first call is ``UNCERTAIN``: a timeout, any other OS error, or
    SSH's exit 255 with no answer (the connection may have dropped after the
    host ran the prepare step and created the run directory). An uncertain
    first call counts as an unavailable host only when the merged run confirms
    removal and process cleanup (#3718 review v1 F1, security v94 F1).
    With no injected transport the public SSH call of the setting module runs,
    so the route never reaches a remote run module other than the merged one.
    """

    def __init__(self, transport):
        self.transport = transport
        self.first = None

    def __call__(self, argv, script, timeout):
        first = self.first is None
        if self.transport is None:
            from .. import remote_route_setting
            execute = remote_route_setting.ssh_transport
        else:
            execute = self.transport
        try:
            result = execute(argv, script, timeout)
        except _SSH_NOT_STARTED_ERRORS:
            if first:
                self.first = 'NOT_STARTED'
            raise
        except Exception:
            if first:
                self.first = 'UNCERTAIN'
            raise
        if first:
            self.first = ('UNCERTAIN' if getattr(result, 'returncode', None) == 255 and
                          not getattr(result, 'stdout', b'') else 'REACHED')
        return result


class ClaudeRoute(DeveloperRoute):
    name = 'claude'
    worker_key = 'claude-developer'
    # #2275: cli_run_fields() of this route's last parsed stdout; None until
    # parse_output runs, {} when stdout held no CLI result object.
    cli_fields = None
    _read_scope_root = None
    _read_scope = None
    _outside_reads = None
    # #3718: the validated remote setting of the current request; None is the Mac.
    _remote_setting = None
    # #3718: the setting a caller read when it chose the executable (None is the
    # Mac); unpinned routes read the setting alone, as before.
    pinned_remote_setting = _SETTING_NOT_PINNED
    # #3718: injected run-directory and process transports (tests); None is SSH.
    remote_dir_transport = None
    remote_process_transport = None

    @property
    def family(self):
        return 'claude'

    def validate_profile(self, model, effort):
        if (type(model) is not str or _MODEL.fullmatch(model) is None or
                '://' in model or '..' in model or
                type(effort) is not str or effort not in _EFFORTS):
            raise RouteError('CLAUDE_PROFILE_INVALID')
        return model, effort

    def build_argv(self, executable, request):
        # --tools is variadic, so -- ends it before the user prompt.
        return [executable, '-p', '--output-format', 'stream-json', '--verbose',
                '--model', request['model'], '--effort', request['effort'],
                '--no-session-persistence', '--restricted',
                '--tools', 'Read,Edit,Write,Glob,Grep', '--permission-mode', 'acceptEdits',
                '--permission-prompts', 'none', '--strict-mcp-config', '--', request['prompt']]

    def build_env(self, tmpdir):
        keys = ('PATH', 'HOME', 'USER', 'LOGNAME', 'LANG', 'LC_ALL', 'LC_CTYPE',
                'SSL_CERT_FILE', 'SSL_CERT_DIR', 'NODE_EXTRA_CA_CERTS')
        env = {key: os.environ[key] for key in keys if key in os.environ}
        config_dir_present = 'config_dir' in self.config
        if config_dir_present:
            env['CLAUDE_CONFIG_DIR'] = self.config['config_dir']
        for key in ('HOME', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'NODE_EXTRA_CA_CERTS',
                    'CLAUDE_CONFIG_DIR'):
            if key in env and (type(env[key]) is not str or not os.path.isabs(env[key]) or
                               any(ord(char) < 32 or 127 <= ord(char) <= 159
                                   for char in env[key])):
                raise RouteError('CLAUDE_ENV_INVALID')
        env['TMPDIR'] = tmpdir
        home = env.get('HOME') or str(Path.home())
        return github_identity.ai_github_env(env, home)

    def validate_request(self, request):
        self._remote_setting = None
        value = super().validate_request(request)
        # #3236: Claude Code protects its own .claude directory, so a headless
        # run cannot edit it even when the Task write list names it. Refuse the
        # request before the dispatch gate and before any process starts.
        if any(_is_protected_write_path(path) for path in value['write_paths']):
            raise RouteError('CLAUDE_PROTECTED_WRITE')
        prompt = value.get('prompt')
        try:
            prompt_size = len(prompt.encode('utf-8')) if type(prompt) is str else None
        except UnicodeEncodeError:
            prompt_size = None
        max_prompt_bytes = resolve_route_max_prompt_bytes(self)
        if prompt_size is None or prompt_size > max_prompt_bytes:
            raise RouteError('CLAUDE_REQUEST_INVALID')
        if type(self.config.get('executable')) is not str:
            raise RouteError('CLAUDE_CONFIG_INVALID')
        if 'config_dir' in self.config:
            config_dir = self.config['config_dir']
            if type(config_dir) is not str or not os.path.isabs(config_dir):
                raise RouteError('CLAUDE_CONFIG_INVALID')
        self._read_scope_root = value['root']
        self._read_scope = tuple(dict.fromkeys(
            (*value.get('read_paths', ()), *value['write_paths'])))
        # #3718: where the route runs comes only from the explicit setting. A
        # malformed setting refuses here, before the dispatch gate and before
        # any provider call, and never falls back to the Mac.
        from .. import remote_route_setting
        try:
            self._remote_setting = remote_route_setting.load_claude_route_setting()
        except remote_route_setting.RemoteRouteSettingError as exc:
            raise RouteError(exc.code) from None
        except Exception:
            raise RouteError(remote_route_setting.REMOTE_ROUTE_SETTING_INVALID) from None
        # A caller that chose the executable from its own read of the setting
        # pins that read; a different setting now refuses, never runs the other way.
        pinned = self.pinned_remote_setting
        if pinned is not _SETTING_NOT_PINNED and self._remote_setting != pinned:
            self._remote_setting = None
            raise RouteError(remote_route_setting.REMOTE_ROUTE_SETTING_INVALID)
        return value

    def launch_prefix(self, prefix):
        """#3718: the local boundary prefix does not wrap a process run on the host."""
        return () if self._remote_setting is not None else prefix

    def process_runner(self, request):
        """#3718: with the remote setting, the merged remote run executes the CLI.

        The returned runner runs the same argv (the prompt included) through
        ``run_remote_developer``: its admission (one run per host), hold check,
        run directory, SSH runner, path mapper, result screen and apply into
        the D6. The stream-json stdout is path-mapped before run_route feeds it
        to the existing collector, and run_route's second snapshot and
        write-scope check then judge the applied files. Every remote refusal
        ends with a RouteError under its own REMOTE_ code and carries no
        provider result; its ``remote_outcome`` fact names the developer
        outcome it means (see ``remote_refusal_outcome``). None (the Mac)
        keeps the local runner.
        """
        setting = self._remote_setting
        if setting is None:
            return None
        from .. import remote_developer_run
        root = request['root']
        head = request['expected_head']
        ref = request['expected_branch']
        write_paths = tuple(request['write_paths'])
        dir_transport = self.remote_dir_transport
        process_transport = self.remote_process_transport

        def runner(argv, cwd, env, timeout):
            runner.last_cleanup_status = 'UNKNOWN'
            probe = _HostReachProbe(dir_transport)
            state = {'called': False}

            def run_fn(remote_runner, mapper):
                state['called'] = True
                code, stdout, stderr = remote_runner(argv, cwd, env, timeout)
                return code, _map_remote_stream(stdout, mapper, root), stderr

            try:
                outcome = remote_developer_run.run_remote_developer(
                    host_entry=setting.host_entry, d6_root=root, head_sha=head, ref=ref,
                    write_paths=write_paths, account_name=setting.account, run_fn=run_fn,
                    expected_executable=argv[0] if argv else None, timeout=timeout,
                    dir_transport=probe, process_transport=process_transport)
            except Exception:
                raise RouteError(REMOTE_RUN_RESULT_UNKNOWN,
                                 facts={'provider_called': state['called'],
                                        'result_known': False,
                                        REMOTE_OUTCOME_FACT: REMOTE_OUTCOME_UNKNOWN}) from None
            if type(outcome) is not dict:
                raise RouteError(REMOTE_RUN_RESULT_UNKNOWN,
                                 facts={'provider_called': state['called'],
                                        'result_known': False,
                                        REMOTE_OUTCOME_FACT: REMOTE_OUTCOME_UNKNOWN})
            cleanup_confirmed = outcome.get('process_cleanup_confirmed', True) is True
            runner.last_cleanup_status = 'CONFIRMED' if cleanup_confirmed else 'UNKNOWN'
            if outcome.get('ok') is True:
                result = outcome.get('result')
                if type(result) is not tuple or len(result) != 3:
                    raise RouteError(REMOTE_RUN_RESULT_UNKNOWN,
                                     facts={'provider_called': state['called'],
                                            'result_known': False,
                                            REMOTE_OUTCOME_FACT: REMOTE_OUTCOME_UNKNOWN})
                return result
            raw_code = outcome.get('code')
            removal_confirmed = outcome.get('removal_confirmed') is True
            code = _remote_route_code(raw_code)
            not_launched = not state['called'] and cleanup_confirmed
            if (not_launched and probe.first == 'NOT_STARTED' and
                    code not in _REMOTE_ADMISSION_CODES):
                # The local ssh process of the first call never started, so no
                # byte reached the host and this run created nothing there; a
                # removal that also cannot start is moot.
                code = REMOTE_HOST_UNAVAILABLE
                remote_outcome = REMOTE_OUTCOME_UNAVAILABLE
            else:
                # Any other failed first call (timeout, exit 255 with no answer,
                # other OS error) may have run the prepare step on the host and
                # created the run directory: the host-unavailable code replaces
                # the runner's code only when the runner confirmed removal and
                # cleanup; otherwise the cleanup-uncertain code stays and the
                # outcome is UNKNOWN (review v1 F1, security v94 F1).
                if (not_launched and probe.first == 'UNCERTAIN' and removal_confirmed and
                        code not in _REMOTE_UNKNOWN_CODES and
                        code not in _REMOTE_ADMISSION_CODES):
                    code = REMOTE_HOST_UNAVAILABLE
                remote_outcome = _remote_outcome(
                    code, provider_called=state['called'],
                    cleanup_confirmed=cleanup_confirmed,
                    removal_confirmed=removal_confirmed)
            facts = {'provider_called': state['called'],
                     'removal_confirmed': removal_confirmed,
                     'process_cleanup_confirmed': cleanup_confirmed,
                     REMOTE_OUTCOME_FACT: remote_outcome}
            if type(raw_code) is str and _FIXED_CODE.match(raw_code) is not None:
                facts['remote_code'] = raw_code
            underlying = outcome.get('underlying_code')
            if type(underlying) is str and _FIXED_CODE.match(underlying) is not None:
                facts['underlying_code'] = underlying
            raise RouteError(code, facts=facts)

        runner.last_cleanup_status = 'UNKNOWN'
        return runner

    def parse_output(self, stdout, stderr, log_text):
        self._model_usage = None
        self.cli_fields = {}
        self._outside_reads = None
        try:
            text = stdout.decode('utf-8')
            events = []
            for line in text.splitlines():
                if not line.strip():
                    continue
                item = json.loads(line, object_pairs_hook=_unique_pairs,
                                  parse_constant=_reject_constant)
                if type(item) is not dict:
                    raise ValueError('CLI stream event must be a JSON object')
                events.append(item)
        except (UnicodeError, ValueError, TypeError, RecursionError):
            # A quota stderr with non-JSON stdout gives the fixed quota-fallback
            # result; validate_status maps it to CLAUDE_QUOTA_EXHAUSTED (#2158).
            # No stderr text is stored or returned.
            if _QUOTA.search(stderr.decode('utf-8', 'replace')):
                return _quota_fallback()
            raise RouteError('CLAUDE_OUTPUT_INVALID') from None
        obj = None
        for event in events:
            if event.get('type') == 'result':
                obj = event
        if obj is None:
            if _QUOTA.search(stderr.decode('utf-8', 'replace')):
                return _quota_fallback()
            raise RouteError('CLAUDE_OUTPUT_INVALID')
        # #2275: kept before validation, so a result object that is refused
        # (CLAUDE_OUTPUT_INVALID) still gives its well-typed fields.
        self.cli_fields = cli_run_fields(obj)
        if (type(obj) is not dict or obj.get('type') != 'result' or
                type(obj.get('is_error')) is not bool or type(obj.get('subtype')) is not str or
                not _is_canonical_uuid(obj.get('session_id'))):
            raise RouteError('CLAUDE_OUTPUT_INVALID')
        if self._read_scope_root is not None and self._read_scope is not None:
            self._outside_reads = _collect_outside_reads(
                events, self._read_scope_root, self._read_scope)
        model_usage = obj.get('modelUsage')
        self._model_usage = model_usage if type(model_usage) is dict else None
        usage = self._normalized_usage(obj.get('usage'))
        result = obj.get('result')
        summary = result[:4000] if type(result) is str else ''
        return {'status': ('DONE' if not obj['is_error'] and obj['subtype'] == 'success'
                           else 'error'),
                'summary': summary, 'session_id': obj['session_id'], 'usage': usage,
                'raw': obj}

    def outside_reads(self, parsed):
        """Metadata-only count and bounded targets of out-of-scope Read/Glob/Grep calls."""
        return self._outside_reads

    def stdout_collector(self):
        """#3484: Incremental collector that discards verbose tool_result volume."""
        return _ClaudeStdoutCollector(MAX_STDOUT_BYTES)

    @staticmethod
    def _normalized_usage(value):
        if type(value) is not dict:
            return None
        names = {'input': 'input_tokens', 'output': 'output_tokens',
                 'cache_read': 'cache_read_input_tokens',
                 'cache_creation': 'cache_creation_input_tokens'}
        counts = {}
        for key, field in names.items():
            if field in value:
                count = value[field]
                if type(count) is not int or count < 0:
                    return None
                counts[key] = count
        if 'input' not in counts or 'output' not in counts:
            return None
        cache_read = counts.get('cache_read', 0)
        cache_creation = counts.get('cache_creation', 0)
        prompt = counts['input'] + cache_read + cache_creation
        normalized = {'prompt_tokens': prompt, 'completion_tokens': counts['output'],
                      'total_tokens': prompt + counts['output']}
        if 'cache_read' in counts:
            normalized['cached_prompt_tokens'] = cache_read
        return normalized

    def verified_model(self, log_text, requested):
        model_usage = getattr(self, '_model_usage', None)
        if type(model_usage) is not dict or not model_usage:
            return None
        # A reported model that is not a well-formed id never verifies; any other
        # id is compared with the requested one below, so a different model is a
        # MODEL_MISMATCH and never a silent fallback (#2302 part 1).
        if any(type(key) is not str or _MODEL.fullmatch(key) is None
               for key in model_usage):
            return '\0'
        requested_usage = model_usage.get(requested)
        if (type(requested_usage) is dict and
                type(requested_usage.get('outputTokens')) is int and
                requested_usage['outputTokens'] > 0):
            return requested
        candidates = [(details.get('outputTokens'), key)
                      for key, details in model_usage.items() if type(details) is dict and
                      type(details.get('outputTokens')) is int and
                      details['outputTokens'] > 0]
        if not candidates:
            return None
        return max(candidates, key=lambda item: item[0])[1]

    def validate_status(self, parsed):
        if parsed.get('status') != 'DONE':
            # #2158: the quota-fallback result (quota stderr, non-JSON stdout)
            # is a quota refusal, so worker_availability records it. Only the
            # fixed code is kept.
            if _is_quota_fallback(parsed):
                raise RouteError('CLAUDE_QUOTA_EXHAUSTED')
            raise RouteError('CLAUDE_STATUS_FAILED')

    def provider_basis(self, parsed):
        """CLI_USAGE only for a parsed Claude CLI JSON result reporting token usage."""
        raw = parsed.get('raw')
        if (type(raw) is dict and raw.get('type') == 'result' and
                _is_canonical_uuid(raw.get('session_id')) and
                parsed.get('session_id') == raw['session_id'] and
                usage_reported(parsed.get('usage'))):
            return 'CLI_USAGE'
        return None

    def provider_quota_reported(self, parsed):
        """Only a parsed Claude CLI JSON error result with api_error_status 429.

        Stderr text and result text are never evidence; quota_exhausted still
        classifies them as before. The quota-fallback result (raw {}, no
        session) is never evidence.
        """
        raw = parsed.get('raw')
        return (type(raw) is dict and raw.get('type') == 'result' and
                raw.get('is_error') is True and
                _is_canonical_uuid(raw.get('session_id')) and
                parsed.get('session_id') == raw['session_id'] and
                type(raw.get('api_error_status')) is int and
                raw['api_error_status'] == 429)

    def quota_exhausted(self, parsed, stderr):
        if parsed.get('status') == 'DONE':
            return False
        raw = parsed.get('raw')
        if type(raw) is not dict:
            raw = {}
        status = raw.get('api_error_status')
        return (type(status) is int and status == 429 or
                (type(raw.get('result')) is str and bool(_QUOTA.search(raw['result']))) or
                bool(_QUOTA.search(stderr.decode('utf-8', 'replace'))))
