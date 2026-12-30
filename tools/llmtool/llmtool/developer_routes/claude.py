"""Claude CLI adapter for the provider-neutral Developer route contract."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import uuid

from .base import (
    DeveloperRoute,
    MAX_STDOUT_BYTES,
    RouteError,
    resolve_route_max_prompt_bytes,
    run_route,
    usage_reported,
)
from .. import claude_run_commands
from .. import github_identity
from .. import oversized_result_scan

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
# #5086: the largest count of one run kept; a larger one is left out. The Task
# record check has the same limit (task_store.MAX_RUN_COUNT).
MAX_RUN_COUNT = 1_000_000
# #3840: a CLI error result whose structured API error status is an
# authentication or authorization error (an expired or invalid login). Only the
# parsed result field decides; result text and stderr are never evidence.
AUTH_REFUSAL_CODE = 'CLAUDE_AUTH_REFUSED'
AUTH_ERROR_STATUSES = frozenset((401, 403))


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


def _is_env_path(value):
    """An absolute path without control characters, fit for the child environment."""
    return (type(value) is str and os.path.isabs(value) and
            not any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in value))


def _select_account(env):
    """Select the account folder ``env`` names in the way Claude Code expects.

    As in scripts/claude_bg_dispatch.py and review_session_stop: the default
    account is selected by HOME alone, because Claude Code looks for its
    sign-in only when CLAUDE_CONFIG_DIR is not set. Every other account keeps
    the variable. The default folder is the one of the operating system user,
    not of the caller's HOME.
    """
    try:
        home = pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:
        home = None
    if not _is_env_path(home):
        raise RouteError('CLAUDE_ENV_INVALID')
    default_dir = os.path.join(home, '.claude')
    if os.path.realpath(env['CLAUDE_CONFIG_DIR']) == os.path.realpath(default_dir):
        env['HOME'] = home
        del env['CLAUDE_CONFIG_DIR']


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


def _read_file_key(tool_input, root_resolved):
    """One key per different file of a Read call; None when it names no file."""
    raw = tool_input.get('file_path') if type(tool_input) is dict else None
    if type(raw) is not str or not raw.strip():
        return None
    if raw == OUTSIDE_REPO_PLACEHOLDER:
        return raw
    try:
        return str((root_resolved / raw).resolve(strict=False))
    except (OSError, RuntimeError, ValueError):
        return raw


def _collect_run_counts(events, fields, root):
    """#5086: the whole-number counts of one parsed run, never a path or a text.

    ``turns`` comes from ``fields`` (cli_run_fields). ``read_calls``,
    ``files_read`` (different files) and ``search_calls`` (Glob and Grep
    together) are given only when at least one assistant event with a tool
    call arrived. Without one they are not known, and not zero: the stream's
    filters drop an assistant event that has only other calls (such as Edit),
    so that run looks the same as a result object with no event stream. A host
    path outside the run directory arrives as one fixed placeholder, so with
    two or more such reads the number of different files is not known and is
    left out. So is a count above MAX_RUN_COUNT.
    """
    counts = {}
    if 'num_turns' in fields:
        counts['turns'] = fields['num_turns']
    calls = []
    for event in events:
        message = event.get('message') if event.get('type') == 'assistant' else None
        content = message.get('content') if type(message) is dict else None
        if type(content) is list:
            calls += [block for block in content
                      if type(block) is dict and block.get('type') == 'tool_use']
    if calls:
        root_resolved = None if root is None else Path(root).resolve(strict=False)
        read_calls = search_calls = unnamed_outside = 0
        files = set()
        for block in calls:
            name = block.get('name')
            if name in ('Glob', 'Grep'):
                search_calls += 1
            elif name == 'Read':
                read_calls += 1
                if root_resolved is None:
                    continue
                key = _read_file_key(block.get('input'), root_resolved)
                if key is not None:
                    files.add(key)
                    unnamed_outside += key == OUTSIDE_REPO_PLACEHOLDER
        counts['read_calls'] = read_calls
        counts['search_calls'] = search_calls
        if root_resolved is not None and unnamed_outside < 2:
            counts['files_read'] = len(files)
    return {key: value for key, value in counts.items() if value <= MAX_RUN_COUNT}


_DISCARDABLE_LINE_PREFIX = re.compile(rb'^\s*\{\s*"type"\s*:\s*"(?:user|system)"\s*[,}]')
_USER_LINE_PREFIX = re.compile(rb'^\s*\{\s*"type"\s*:\s*"user"\s*[,}]')


def _kept_assistant_line(item, command_ids=None):
    """Return a compact JSONL line with only Read/Glob/Grep tool_use blocks, or None.

    #4139: with ``command_ids`` (a run offered the command tool) a command
    tool_use block is kept too, as its id and bounded command only.
    """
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
        if command_ids is not None and name == claude_run_commands.COMMAND_TOOL:
            kept_blocks.append(claude_run_commands.kept_tool_use(block, command_ids))
            continue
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
    """#3484: Keep only the bounded result and read-tool metadata from stream-json.

    #4139: with ``commands`` True (a run offered the command tool) command
    calls and the id and error flag of their results are kept too, never the
    results' content.
    """

    def __init__(self, max_bytes=MAX_STDOUT_BYTES, commands=False):
        self.max_bytes = max_bytes
        self._command_ids = set() if commands is True else None
        self._kept = bytearray()
        self._line_buf = bytearray()
        self._discard_until_newline = False
        self._oversized_scanner = None

    def _append_kept(self, data):
        if len(self._kept) + len(data) > self.max_bytes:
            raise RouteError('ROUTE_OUTPUT_TOO_LARGE')
        self._kept.extend(data)

    def _feed_oversized_scanner(self, data):
        if not data or self._oversized_scanner is None:
            return
        try:
            self._oversized_scanner.feed(data)
        except oversized_result_scan.OversizedResultTooLarge:
            self._oversized_scanner = None
            raise RouteError('ROUTE_OUTPUT_TOO_LARGE') from None

    def _finish_oversized_scanner(self):
        scanner = self._oversized_scanner
        self._oversized_scanner = None
        if scanner is None:
            return
        try:
            kept = scanner.finish()
        except oversized_result_scan.OversizedResultTooLarge:
            raise RouteError('ROUTE_OUTPUT_TOO_LARGE') from None
        if not kept:
            return
        compact = {'type': 'user', 'message': {'content': kept}}
        line = json.dumps(compact, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'
        self._append_kept(line)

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
            kept = _kept_assistant_line(item, self._command_ids)
            if kept is not None:
                self._append_kept(kept)
        elif event_type == 'user' and self._command_ids is not None:
            kept = claude_run_commands.kept_result_line(item, self._command_ids)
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
        elif self._oversized_scanner is not None:
            nl = chunk.find(b'\n')
            if nl == -1:
                self._feed_oversized_scanner(chunk)
                return
            self._feed_oversized_scanner(chunk[:nl])
            self._finish_oversized_scanner()
            pos = nl + 1
        while pos < len(chunk):
            nl = chunk.find(b'\n', pos)
            if nl == -1:
                tail = chunk[pos:]
                if len(self._line_buf) + len(tail) > self.max_bytes:
                    take = self.max_bytes - len(self._line_buf) + 1
                    self._line_buf.extend(tail[:take])
                    if _DISCARDABLE_LINE_PREFIX.match(self._line_buf):
                        if self._command_ids and _USER_LINE_PREFIX.match(self._line_buf):
                            prefix = bytes(self._line_buf)
                            self._line_buf.clear()
                            self._oversized_scanner = oversized_result_scan.OversizedUserResultScanner(
                                self._command_ids,
                                max_kept_bytes=self.max_bytes - len(self._kept),
                            )
                            self._feed_oversized_scanner(prefix)
                            self._feed_oversized_scanner(tail[take:])
                            return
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
        if self._oversized_scanner is not None:
            self._finish_oversized_scanner()
        if self._line_buf:
            line = bytes(self._line_buf)
            self._line_buf.clear()
            self._process_line(line)
        return bytes(self._kept)


class ClaudeRoute(DeveloperRoute):
    name = 'claude'
    worker_key = 'claude-developer'
    # #2275: cli_run_fields() of this route's last parsed stdout; None until
    # parse_output runs, {} when stdout held no CLI result object.
    cli_fields = None
    _read_scope_root = None
    _read_scope = None
    _outside_reads = None
    # #4139: whether this run was offered the command tool (by the remote
    # request or the local decision after verification), and the
    # commands its stream shows (parse_output), else None.
    _command_tool = False
    _run_commands = None
    # #4950: how many commands the same stream started beyond that list
    # (parse_output), else None: not known.
    _commands_not_listed = None
    # #5086: the counts of the last parsed result (parse_output), else None.
    _run_counts = None
    # #4950: True when the last run had a practice repository on its host. Set
    # off for each new run (validate_request, and run_remote_claude before it
    # asks a host). Only run_remote_claude sets it on, after the attempt and
    # only when the remote run's own result says so.
    practice_repository = False
    # #4139: the sandbox evidence the last remote run's supervisor received
    # (run_remote_claude), else None. A run on the Mac never sets it.
    sandbox_evidence = None
    test_requests = None

    @property
    def family(self):
        return 'claude'

    def validate_profile(self, model, effort):
        if (type(model) is not str or _MODEL.fullmatch(model) is None or
                '://' in model or '..' in model or
                type(effort) is not str or effort not in _EFFORTS):
            raise RouteError('CLAUDE_PROFILE_INVALID')
        return model, effort

    def enable_commands(self, value):
        value[claude_run_commands.REQUEST_KEY] = True
        self._command_tool = True

    def build_argv(self, executable, request):
        # --tools is variadic, so -- ends it before the user prompt.
        if request.get(claude_run_commands.REQUEST_KEY) is True:
            tools = ['--tools', claude_run_commands.FILE_AND_COMMAND_TOOLS,
                     '--allowedTools', claude_run_commands.COMMAND_TOOL]
        else:
            tools = ['--tools', claude_run_commands.FILE_TOOLS]
        return [executable, '-p', '--output-format', 'stream-json', '--verbose',
                '--model', request['model'], '--effort', request['effort'],
                '--no-session-persistence', '--restricted',
                *tools, '--permission-mode', 'acceptEdits',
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
            if key in env and not _is_env_path(env[key]):
                raise RouteError('CLAUDE_ENV_INVALID')
        if config_dir_present:
            _select_account(env)
        env['TMPDIR'] = tmpdir
        home = env.get('HOME') or str(Path.home())
        return github_identity.ai_github_env(env, home)

    def validate_request(self, request):
        # #4139: no earlier request's command tool or command list carries over.
        self._command_tool = False
        self._run_commands = None
        self._commands_not_listed = None
        self._run_counts = None
        self.practice_repository = False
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
        command_tool = value.get(claude_run_commands.REQUEST_KEY, False)
        if type(command_tool) is not bool:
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
        self._command_tool = command_tool
        self._run_commands = None
        return value

    def parse_output(self, stdout, stderr, log_text):
        self._model_usage = None
        self.cli_fields = {}
        self._outside_reads = None
        self._run_commands = None
        self._commands_not_listed = None
        self._run_counts = None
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
        if self._command_tool is True:
            # #4139: from the run's own event stream, also when the result
            # object is missing or refused below.
            self._run_commands = claude_run_commands.collect_commands(events)
            self._commands_not_listed = claude_run_commands.count_not_listed(events)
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
        try:
            self._run_counts = _collect_run_counts(
                events, self.cli_fields, self._read_scope_root)
        except Exception:
            # #5086: counts are only an observation; the run's result stays.
            self._run_counts = None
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

    def run_commands(self):
        """#4139: the commands this run started and their ends, else None.

        A list (claude_run_commands.collect_commands) only for a run offered
        the command tool whose stream was parsed; None for every other run.
        """
        value = self._run_commands
        return [dict(item) for item in value] if type(value) is list else None

    def commands_not_listed(self):
        """#4950: how many started commands run_commands() leaves out, else None.

        Counted from the same events as that list; 0 when it holds them all.
        None (not known) for a run without the command tool, for a new request
        and where the list came from a run stopped by its time limit.
        """
        return self._commands_not_listed

    def run_counts(self):
        """#5086: the counts of the last parsed run (_collect_run_counts), else None."""
        value = self._run_counts
        return dict(value) if type(value) is dict else None

    def stdout_collector(self):
        """#3484: Incremental collector that discards verbose tool_result volume."""
        return _ClaudeStdoutCollector(MAX_STDOUT_BYTES, commands=self._command_tool is True)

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
            # #3840: an expired or invalid login has its own fixed code, so the
            # worker is held until a recovery is recorded. Quota stops are
            # decided earlier by run_route and are unchanged; quota_exhausted
            # never takes a structured 401 or 403 (PR 3929 F2).
            if self.provider_auth_refused(parsed):
                raise RouteError(AUTH_REFUSAL_CODE)
            raise RouteError('CLAUDE_STATUS_FAILED')

    def provider_auth_refused(self, parsed):
        """#3840: only a parsed Claude CLI JSON error result with api_error_status 401 or 403.

        The same structured checks as provider_quota_reported: a CLI result
        object with ``is_error`` true, a canonical session ID matching the
        parsed one, and an integer (never bool) API error status. Result text
        and stderr are never read, and nothing from them is kept.
        """
        try:
            raw = parsed.get('raw')
            return (type(raw) is dict and raw.get('type') == 'result' and
                    raw.get('is_error') is True and
                    _is_canonical_uuid(raw.get('session_id')) and
                    parsed.get('session_id') == raw['session_id'] and
                    type(raw.get('api_error_status')) is int and
                    raw['api_error_status'] in AUTH_ERROR_STATUSES)
        except Exception:
            return False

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
        # #3840 (PR 3929 F2): a structured 401 or 403 result is an auth refusal
        # even when its result or stderr text has quota words, so validate_status
        # records AUTH_REFUSAL_CODE and the worker is held until recovery. Every
        # other status is classified exactly as before.
        if self.provider_auth_refused(parsed):
            return False
        raw = parsed.get('raw')
        if type(raw) is not dict:
            raw = {}
        status = raw.get('api_error_status')
        return (type(status) is int and status == 429 or
                (type(raw.get('result')) is str and bool(_QUOTA.search(raw['result']))) or
                bool(_QUOTA.search(stderr.decode('utf-8', 'replace'))))


# #3718 R-4: where a Claude Developer run executes.
#
# Runtime selection comes from the paired settings through
# developer_place_selection; remote_route_setting is a compatibility answer.
# The answer names the Mac, the named remote host entries in order, or a fixed
# refusal. No setting file means the Mac. A refusal ends the run under its own
# code and never leads to the Mac. A Mac fallback is controlled by
# overflow_to_local from the deployment's overflow, and only when every named
# host refused it for want of a free place before anything started there.
CLAUDE_ROUTE_SETTING_RELATIVE = '.config/llmtool/deployment.json'
CLAUDE_ROUTE_MAC = 'MAC'
CLAUDE_ROUTE_REMOTE = 'REMOTE'
CLAUDE_ROUTE_REFUSED = 'REFUSED'
# The setting reader never raises; an unexpected failure still refuses.
CLAUDE_ROUTE_SETTING_UNREADABLE = 'ROUTE_SETTING_UNREADABLE'

# Outcome kinds of one remote Claude run, taken from the remote run's own result.
REMOTE_OUTCOME_ACCEPTED = 'ACCEPTED'
REMOTE_OUTCOME_FAILED = 'FAILED'
REMOTE_OUTCOME_UNAVAILABLE = 'UNAVAILABLE'
REMOTE_OUTCOME_UNKNOWN = 'UNKNOWN'
# Only for a remote result whose own code is not a fixed code (never expected).
REMOTE_OUTCOME_CODE_INVALID = 'CLAUDE_RESULT_UNKNOWN'
_FIXED_CODE = re.compile(r'[A-Z0-9_]{1,64}\Z')
_REMOTE_BOUNDARY_POLICY = 'llmtool-remote-run-boundary-v1'


def claude_route_setting_path(home=None):
    """The user setting file that chooses where a Claude Developer run executes."""
    return (Path(home) if home is not None else Path.home()) / CLAUDE_ROUTE_SETTING_RELATIVE


def select_claude_route(path):
    """Return ``(route, host_entry, refusal_code)`` from the setting at ``path``.

    ``route`` is CLAUDE_ROUTE_MAC (no file, or an exact Mac selection),
    CLAUDE_ROUTE_REMOTE (``host_entry`` is the one validated host entry) or
    CLAUDE_ROUTE_REFUSED (``refusal_code`` is the reader's fixed code). The
    reader writes nothing and starts no process or connection.

    This is the one-host reader: it refuses the several-host form and an
    overflow_to_local selection; the old route-file key is not read. A Claude
    Developer run and the doctor read the setting through select_claude_hosts,
    which accepts both the several-host form and an overflow selection.
    """
    from .. import remote_route_setting
    try:
        setting = remote_route_setting.read_route_setting(path)
    except Exception:
        return CLAUDE_ROUTE_REFUSED, None, CLAUDE_ROUTE_SETTING_UNREADABLE
    if type(setting) is not dict:
        return CLAUDE_ROUTE_REFUSED, None, CLAUDE_ROUTE_SETTING_UNREADABLE
    code = setting.get('code')
    if setting.get('ok') is not True:
        if type(code) is not str or _FIXED_CODE.fullmatch(code) is None:
            code = CLAUDE_ROUTE_SETTING_UNREADABLE
        return CLAUDE_ROUTE_REFUSED, None, code
    if (setting.get('route') == remote_route_setting.ROUTE_REMOTE and
            code == remote_route_setting.ROUTE_SETTING_REMOTE and
            type(setting.get('host_entry')) is dict):
        return CLAUDE_ROUTE_REMOTE, setting['host_entry'], None
    if (setting.get('route') == remote_route_setting.ROUTE_MAC and
            code == remote_route_setting.ROUTE_SETTING_MAC):
        return CLAUDE_ROUTE_MAC, None, None
    return CLAUDE_ROUTE_REFUSED, None, CLAUDE_ROUTE_SETTING_UNREADABLE


def select_claude_hosts(path):
    """Return ``(route, host_entries, refusal_code, overflow_to_local)`` from ``path``.

    The Claude Developer run's selection (#3718, with the OpenCode route's
    #4028 and #3987 forms). ``route`` is CLAUDE_ROUTE_MAC (no file, or an
    exact Mac selection), CLAUDE_ROUTE_REMOTE (``host_entries`` is the tuple
    of validated host entries in order: one for ``host_entry``, every named
    one for ``host_entries``) or CLAUDE_ROUTE_REFUSED (``refusal_code`` is the
    reader's fixed code; a malformed setting, one bad entry or a host named
    twice refuses the whole setting). ``overflow_to_local`` comes from the
    deployment's overflow in the paired settings. One read gives every part. A
    deployment may also specify the ordered hosts and overflow. The paired
    reader binds catalogue ids without contacting a host.

    The fourth value is the selection's overflow answer and the omitted fifth
    value is the deployment's ``commands`` decision; the old keys are refused,
    not read.

    select_claude_route keeps its one-host answer for its existing callers.
    """
    return select_claude_hosts_and_commands(path)[:4]


def select_claude_hosts_and_commands(path):
    """Legacy stated value or the deployment decision for the first place."""
    from .. import developer_place_selection
    return developer_place_selection.select('claude', path).result()


def select_claude_hosts_for_doctor(path):
    """select_claude_hosts plus whether only a run's proof decides the first place.

    The last value is True only when the delegate's own deferral applies:
    there is no selection error, hosts are named, and command_need(0) is
    NEEDS_PROOF. Then the named hosts are selection.entries and the plain
    answer's refusal is caused only by the missing per-run host proof.
    """
    from .. import developer_place_selection
    selection = developer_place_selection.select('claude', path)
    route, host_entries, refusal, overflow_to_local = selection.result()[:4]
    deferred = (not selection.error and bool(selection.entries) and
                selection.command_need(0) == developer_place_selection.NEEDS_PROOF)
    if deferred:
        return (CLAUDE_ROUTE_REMOTE, selection.entries, None,
                selection.overflow_to_local, True)
    return route, host_entries, refusal, overflow_to_local, False


def remote_no_free_place(outcome):
    """True when a run_remote_claude outcome is only a host with no free place.

    The remote run's own result must say the host is busy or held and that
    nothing was launched (REMOTE_OUTCOME_UNAVAILABLE, ``NOT_LAUNCHED``). Only
    such an outcome lets the run try the next named host, or the Mac with
    overflow_to_local on; every other outcome (a launch, an uncertain launch, any
    other refusal) ends the run there.
    """
    from .. import remote_developer_run as remote_run
    return (type(outcome) is dict and
            outcome.get('kind') == REMOTE_OUTCOME_UNAVAILABLE and
            outcome.get('launch_state') == remote_run.LAUNCH_STATE_NOT_LAUNCHED and
            outcome.get('code') in (remote_run.REMOTE_HOST_BUSY,
                                    remote_run.REMOTE_HOST_HELD))


class RemoteRunBoundary:
    """Write boundary for a Claude run on the remote host.

    The CLI runs on the host in the remote run's private directory, so no local
    command prefix applies (the remote runner refuses a wrapped command). What
    may reach the D6 is limited by the remote run's result screen against the
    Task write paths, and the applied result is judged afterwards by the
    delegate's own snapshot and write-scope checks. ``verify`` never starts a
    probe through the host runner; it re-asks the dispatch gate, as the local
    gated boundary does, and is verified only when the gate allows.
    """

    def __init__(self, gate):
        self._gate = gate
        self._policy_sha256 = None

    def prepare(self, root, paths, state_dirs=()):
        policy = json.dumps({'policy': _REMOTE_BOUNDARY_POLICY,
                             'write_paths': sorted(paths)},
                            sort_keys=True, separators=(',', ':'))
        self._policy_sha256 = hashlib.sha256(policy.encode('utf-8')).hexdigest()
        return (), self._policy_sha256

    def verify(self, root, paths, state_dirs=(), *, runner):
        del runner
        if self._policy_sha256 is None or not self._gate():
            return {'verified': False, 'policy_sha256': self._policy_sha256}
        return {'verified': True, 'policy_sha256': self._policy_sha256}


def _mapped_read_value(value, mapper, root):
    """A host path of a read tool call as the matching D6 path, else outside."""
    try:
        rel = mapper(value)
    except Exception:
        rel = None
    if type(rel) is not str or not rel:
        return OUTSIDE_REPO_PLACEHOLDER
    return str(Path(root) / rel)


def _mapped_stream_line(raw, mapper, root):
    stripped = raw.rstrip(b'\r')
    if not stripped.strip() or _DISCARDABLE_LINE_PREFIX.match(stripped):
        return raw
    try:
        item = json.loads(stripped.decode('utf-8'), object_pairs_hook=_unique_pairs,
                          parse_constant=_reject_constant)
    except (UnicodeError, ValueError, TypeError, RecursionError):
        return raw
    if type(item) is not dict or item.get('type') != 'assistant':
        return raw
    message = item.get('message')
    content = message.get('content') if type(message) is dict else None
    if type(content) is not list:
        return raw
    changed = False
    for block in content:
        if (type(block) is not dict or block.get('type') != 'tool_use' or
                block.get('name') not in _OBSERVED_READ_TOOLS or
                type(block.get('input')) is not dict):
            continue
        tool_input = block['input']
        for key in ('file_path', 'path'):
            value = tool_input.get(key)
            if type(value) is str and value.startswith('/'):
                tool_input[key] = _mapped_read_value(value, mapper, root)
                changed = True
    if not changed:
        return raw
    return json.dumps(item, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def map_remote_stream(stdout, mapper, root):
    """Map host paths of read tool calls in a remote stream-json to D6 paths.

    ``mapper`` is the remote run's path mapper (host path to D6-relative path
    or None). Only absolute ``file_path``/``path`` inputs of Read, Glob and
    Grep calls change: a mapped one becomes the same path under ``root``, any
    other one the fixed outside-repo placeholder. Every other line is kept
    byte for byte, so the existing collector and parser judge it unchanged.
    """
    if type(stdout) is not bytes or not callable(mapper):
        return stdout
    return b'\n'.join(_mapped_stream_line(line, mapper, root)
                      for line in stdout.split(b'\n'))


def remote_outcome(remote):
    """Return ``(kind, code)`` of a remote Claude run from the remote run's result.

    ``code`` is always the remote run's own code. Whether the CLI launched is
    taken only from the result's own ``launch_state`` (#3897), never from a
    local observation: a local launch point proves only that the route got as
    far as calling the runner, not that the host started the CLI. ``kind`` is:

    * REMOTE_OUTCOME_UNKNOWN for an ``UNCERTAIN``, missing or invalid launch
      state, and for every unconfirmed removal or process cleanup the result
      reports, before any other rule (an accepted result included);
    * REMOTE_OUTCOME_ACCEPTED for an accepted, ``LAUNCHED`` run with
      confirmed removal and confirmed process cleanup;
    * REMOTE_OUTCOME_FAILED for a ``LAUNCHED`` run that ended with a known
      failure, confirmed removal and confirmed process cleanup;
    * REMOTE_OUTCOME_UNAVAILABLE for a ``NOT_LAUNCHED`` failure with confirmed
      removal and no unconfirmed process cleanup (a result from before
      admission names no process cleanup). A held host is unavailable: this
      run launched nothing, and its cleanup flag is the earlier holding run's.
    """
    from .. import remote_developer_run as remote_run
    if type(remote) is not dict:
        return REMOTE_OUTCOME_UNKNOWN, REMOTE_OUTCOME_CODE_INVALID
    code = remote.get('code')
    if type(code) is not str or _FIXED_CODE.fullmatch(code) is None:
        return REMOTE_OUTCOME_UNKNOWN, REMOTE_OUTCOME_CODE_INVALID
    launch_state = remote.get('launch_state')
    if type(launch_state) is not str or launch_state not in (
            remote_run.LAUNCH_STATE_LAUNCHED, remote_run.LAUNCH_STATE_NOT_LAUNCHED):
        return REMOTE_OUTCOME_UNKNOWN, code
    if code in (remote_run.REMOTE_PROCESS_CLEANUP_UNCONFIRMED,
                remote_run.REMOTE_REMOVAL_UNCONFIRMED):
        return REMOTE_OUTCOME_UNKNOWN, code
    if remote.get('removal_confirmed') is not True:
        return REMOTE_OUTCOME_UNKNOWN, code
    ok = remote.get('ok')
    if launch_state == remote_run.LAUNCH_STATE_NOT_LAUNCHED:
        if ok is not False:
            return REMOTE_OUTCOME_UNKNOWN, code
        if code == remote_run.REMOTE_HOST_HELD:
            return REMOTE_OUTCOME_UNAVAILABLE, code
        if remote.get('process_cleanup_confirmed') is False:
            return REMOTE_OUTCOME_UNKNOWN, code
        return REMOTE_OUTCOME_UNAVAILABLE, code
    if remote.get('process_cleanup_confirmed') is not True:
        return REMOTE_OUTCOME_UNKNOWN, code
    if ok is True and code == remote_run.REMOTE_RUN_ACCEPTED:
        return REMOTE_OUTCOME_ACCEPTED, code
    if ok is False and code != remote_run.REMOTE_RUN_ACCEPTED:
        return REMOTE_OUTCOME_FAILED, code
    return REMOTE_OUTCOME_UNKNOWN, code


def run_remote_claude(route, request, *, host_entry, account_name, gate, snapshot,
                      run_route_fn=None, dir_transport=None, process_transport=None,
                      command_tool=False, selection=None, position=0, required_points=None,
                      on_launch=None):
    """Run one Claude Developer request on the remote host (#3718 R-4).

    The same request (so the same CLI arguments and prompt) goes through
    ``run_route`` with the remote run's runner, under RemoteRunBoundary. The
    runner's stream-json has its host paths mapped (map_remote_stream) before
    run_route feeds it to the route's existing collector. The remote run
    admits the host, holds it for one run at a time, screens and applies the
    returned files to the D6 and removes its directory.

    Returns a dict: ``remote`` (the remote run's result), ``kind`` and ``code``
    (remote_outcome, from the remote result alone), ``result`` (the
    RouteResult when run_route returned one), ``error`` (the RouteError
    run_route raised, else None) and ``launch_state`` (the remote result's
    own launch state, else None). No local launch observation is made: only
    the remote result says whether the host started the CLI.

    #4139: with ``command_tool`` True (this run's deployment command decision
    or host proof allows the command tool) the request handed to run_route
    from inside the remote run's own run step carries
    claude_run_commands.REQUEST_KEY, so only the CLI started in the remote
    run's confined directory gets the command tool. The request the caller
    holds is never changed, so a later Mac run never carries it.

    #4139: ``sandbox_evidence`` is the remote result's own evidence
    (remote_developer_run.SANDBOX_EVIDENCE_KEY), else None; it is also set on
    ``route.sandbox_evidence`` (None first, so a host run without evidence
    carries none from an earlier one). Nothing decides anything from it.

    #4950: with ``command_tool`` True the run directory is asked for with a
    practice repository, and this attempt's test request is told of it. When
    it cannot be made the remote run starts nothing and is not tried without
    it. ``route.practice_repository`` is True afterwards only when the remote
    result says that the directory was prepared so, however the run ended.
    """
    from .. import remote_developer_run as remote_run
    execute = run_route if run_route_fn is None else run_route_fn
    _set_sandbox_evidence(route, None)
    _set_practice_repository(route, False)
    observed = {'result': None, 'error': None}
    boundary = RemoteRunBoundary(gate)
    run_request = dict(request)
    run_request.pop(claude_run_commands.REQUEST_KEY, None)
    if command_tool is True:
        run_request[claude_run_commands.REQUEST_KEY] = True

    def run_fn(runner, mapper):
        def mapped_runner(argv, cwd, env, timeout):
            try:
                code, stdout, stderr = runner(argv, cwd, env, timeout)
            finally:
                mapped_runner.last_cleanup_status = getattr(
                    runner, 'last_cleanup_status', 'UNKNOWN')
            return code, map_remote_stream(stdout, mapper, cwd), stderr

        mapped_runner.last_cleanup_status = getattr(runner, 'last_cleanup_status', 'UNKNOWN')
        try:
            launch = {} if on_launch is None else {'on_launch': on_launch}
            result = execute(route, run_request, gate=gate, runner=mapped_runner,
                             boundary=boundary, snapshot=snapshot, **launch)
        except RouteError as exc:
            observed['error'] = exc
            raise
        observed['result'] = result
        return result

    from .. import place_run, test_request_offer
    practice = {'practice': True} if command_tool is True else {}
    offer = test_request_offer.options(
        selection, position, host_entry, request['expected_head'],
        request.get('read_paths', ()), request['write_paths'], dir_transport, **practice)
    prepared = place_run.PreparedExecutor(
        host_entry=host_entry, account_name=account_name, run_fn=run_fn,
        dir_transport=dir_transport, process_transport=process_transport,
        required_points=required_points, **practice, **offer)
    record = place_run.run(place_run.RunRequest(
        role='claude-developer', route='claude',
        d6_root=request['root'], head_sha=request['expected_head'],
        ref=request['expected_branch'], write_paths=tuple(request['write_paths']),
        prompt=request.get('prompt'), bounds={
            'wall_seconds': request.get('timeout'),
            'prompt_bytes': remote_run.DEFAULT_MAX_PROMPT_BYTES,
            'stdout_bytes': remote_run.MAX_STDOUT_BYTES,
            'stderr_bytes': remote_run.MAX_STDERR_BYTES,
            'changed_entries': remote_run.DEFAULT_MAX_ENTRIES,
            'changed_bytes': remote_run.DEFAULT_MAX_TOTAL_BYTES,
        }), prepared)
    if 'remote' not in record:
        before_start = record['launch_state'] == place_run.NOT_LAUNCHED
        return {'remote': {}, 'kind': (REMOTE_OUTCOME_UNAVAILABLE if before_start
                                       else REMOTE_OUTCOME_UNKNOWN),
                'code': record['code'], 'launch_state': record['launch_state'],
                'result': None, 'error': observed['error'], 'sandbox_evidence': None,
                'refused_before_host': before_start}
    remote = record['remote']
    _set_practice_repository(
        route, type(remote) is dict and remote.get(remote_run.PRACTICE_KEY) is True)
    kind, code = remote_outcome(remote)
    if kind == REMOTE_OUTCOME_FAILED and code == 'CLAUDE_TIMEOUT' and command_tool:
        # #4950: the stopped run's list comes without a number.
        route._run_commands = remote.get('stop_commands')
        route._commands_not_listed = None
    launch_state = remote.get('launch_state') if type(remote) is dict else None
    evidence = (remote_run.received_sandbox_evidence(
        remote.get(remote_run.SANDBOX_EVIDENCE_KEY)) if type(remote) is dict else None)
    _set_sandbox_evidence(route, evidence, test_request_offer.reported(remote, offer))
    return {'remote': remote, 'kind': kind, 'code': code, 'result': observed['result'],
            'error': observed['error'], 'launch_state': launch_state,
            'sandbox_evidence': evidence}


def _set_practice_repository(route, value):
    """#4950: keep on the route whether this attempt had a practice repository."""
    try:
        route.practice_repository = value
    except Exception:
        pass


def _set_sandbox_evidence(route, evidence, test_requests=None):
    """Keep this attempt's supervisor evidence on the route for the record."""
    try:
        route.sandbox_evidence = evidence
        route.test_requests = test_requests
    except Exception:
        pass
