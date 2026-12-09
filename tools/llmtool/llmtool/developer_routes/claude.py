"""Claude CLI adapter for the provider-neutral Developer route contract."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import uuid

from .base import (
    DeveloperRoute,
    MAX_STDOUT_BYTES,
    RouteError,
    resolve_route_max_prompt_bytes,
    usage_reported,
)
from .. import github_identity
from ..start_failure import AUTH_REFUSAL_CODE

# #3840: the CLI result api_error_status values that mean the account login is
# expired, invalid or not allowed. Only this structured field decides an auth
# refusal; provider text never does.
AUTH_API_ERROR_STATUSES = frozenset((401, 403))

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


class ClaudeRoute(DeveloperRoute):
    name = 'claude'
    worker_key = 'claude-developer'
    # #2275: cli_run_fields() of this route's last parsed stdout; None until
    # parse_output runs, {} when stdout held no CLI result object.
    cli_fields = None
    _read_scope_root = None
    _read_scope = None
    _outside_reads = None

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
        return value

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
            if self.provider_auth_refused(parsed):
                raise self._auth_refusal()
            raise RouteError('CLAUDE_STATUS_FAILED')

    def _auth_refusal(self):
        """#3840: the fixed auth refusal, carrying no provider text.

        The reply an auth failure gives is the provider's login message, so
        none of it is kept: the parsed reply a subclass keeps for the PM
        (task_submission_cli._DiagnosedClaudeRoute.parsed_cli_result) is
        dropped, and the stderr excerpt is set empty so run_route keeps none.
        The structured CLI fields (cli_fields) stay; they hold no text.
        """
        if getattr(self, 'parsed_cli_result', None) is not None:
            self.parsed_cli_result = None
        error = RouteError(AUTH_REFUSAL_CODE)
        error.stderr_excerpt = ''
        return error

    def provider_auth_refused(self, parsed):
        """#3840: only a parsed CLI error result with api_error_status 401 or 403.

        The same provenance as provider_quota_reported: a CLI JSON result of
        type "result", is_error true, a canonical session matching the parsed
        one, and an int (never bool) status. Result and stderr text are never
        read; the quota-fallback result (raw {}) never qualifies.
        """
        raw = parsed.get('raw')
        return (type(raw) is dict and raw.get('type') == 'result' and
                raw.get('is_error') is True and
                _is_canonical_uuid(raw.get('session_id')) and
                parsed.get('session_id') == raw['session_id'] and
                type(raw.get('api_error_status')) is int and
                raw['api_error_status'] in AUTH_API_ERROR_STATUSES)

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
        # #3840 (v91 F1): a structured 401/403 auth refusal takes precedence
        # over quota words in the result or stderr text. run_route asks this
        # classifier before validate_status, so without this a login failure
        # with quota text became an expiring quota hold instead of the auth
        # hold that stays until a recovery is recorded.
        if self.provider_auth_refused(parsed):
            return False
        raw = parsed.get('raw')
        if type(raw) is not dict:
            raw = {}
        status = raw.get('api_error_status')
        return (type(status) is int and status == 429 or
                (type(raw.get('result')) is str and bool(_QUOTA.search(raw['result']))) or
                bool(_QUOTA.search(stderr.decode('utf-8', 'replace'))))
