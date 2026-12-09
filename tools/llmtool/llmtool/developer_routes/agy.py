"""AGY CLI adapter for the provider-neutral Developer route contract."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re

from .base import DeveloperRoute, RouteError, resolve_route_max_prompt_bytes
from .. import github_identity

_MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}\Z')
_EFFORT = re.compile(r'(?:minimal|low|medium|high)\Z')
_CONVERSATION = re.compile(r'[A-Za-z0-9_-]{8,128}\Z')
_QUOTA_TEXT = re.compile(r'quota|RESOURCE_EXHAUSTED|rate\s*limit', re.IGNORECASE)
# #3881: free text alone never proves quota exhaustion. It is recorded as a
# transient route-level unavailable outcome, not as a provider quota result.
AGY_QUOTA_TEXT_UNCONFIRMED = 'AGY_QUOTA_TEXT_UNCONFIRMED'
MAX_PROMPT_BYTES = 5 * 1024 * 1024


def _quota_text(value):
    return type(value) is str and _QUOTA_TEXT.search(value) is not None


def _stderr_quota_text(stderr):
    return (type(stderr) is bytes and
            _QUOTA_TEXT.search(stderr.decode('utf-8', 'replace')) is not None)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


class AgyRoute(DeveloperRoute):
    name = 'agy'
    worker_key = 'agy'

    @property
    def family(self):
        # Route identity is not the model family; review separation uses the
        # actual model recorded on the Developer Task.
        return 'agy'

    def validate_profile(self, model, effort):
        if (type(model) is not str or _MODEL.fullmatch(model) is None or
                type(effort) is not str or _EFFORT.fullmatch(effort) is None):
            raise RouteError('AGY_PROFILE_INVALID')
        return model, effort

    def build_argv(self, executable, request):
        return [executable, '-p', request['prompt'], '--model', request['model'],
                '--effort', request['effort'], '--sandbox', '--output-format', 'json',
                '--print-timeout', '0', '--log-file', str(request['log_path'])]

    def build_env(self, tmpdir):
        env = {key: os.environ[key] for key in (
            'PATH', 'HOME', 'USER', 'LOGNAME', 'LANG', 'LC_ALL', 'LC_CTYPE',
            'AGY_HOME', 'SSL_CERT_FILE', 'SSL_CERT_DIR') if key in os.environ}
        for key in ('HOME', 'AGY_HOME', 'SSL_CERT_FILE', 'SSL_CERT_DIR'):
            if key in env and (not os.path.isabs(env[key]) or
                               any(ord(char) < 32 for char in env[key])):
                raise RouteError('AGY_ENV_INVALID')
        env['TMPDIR'] = tmpdir
        home = env.get('HOME') or str(Path.home())
        return github_identity.ai_github_env(env, home)

    def validate_request(self, request):
        value = super().validate_request(request)
        prompt = value.get('prompt')
        log_path = value.get('log_path')
        max_prompt_bytes = resolve_route_max_prompt_bytes(self)
        if (type(prompt) is not str or len(prompt.encode('utf-8')) > max_prompt_bytes or
                type(log_path) is not str or not log_path or os.path.isabs(log_path) or
                '\\' in log_path or any(part in ('', '.', '..') for part in log_path.split('/')) or
                any(ord(char) < 32 or ord(char) == 127 for char in log_path)):
            raise RouteError('AGY_REQUEST_INVALID')
        if not isinstance(self.config.get('executable'), str):
            raise RouteError('AGY_CONFIG_INVALID')
        value['log_path'] = log_path
        return value

    def parse_output(self, stdout, stderr, log_text):
        try:
            obj = json.loads(stdout.decode('utf-8'), object_pairs_hook=_unique_pairs,
                             parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        except (UnicodeError, ValueError, TypeError, RecursionError):
            if _stderr_quota_text(stderr):
                return {'status': 'error', 'summary': '', 'session_id': None,
                        'usage': None, 'raw': {}, 'quota_text_unconfirmed': True}
            raise RouteError('AGY_OUTPUT_INVALID') from None
        if (type(obj) is not dict or type(obj.get('conversation_id')) is not str or
                _CONVERSATION.fullmatch(obj['conversation_id']) is None or
                type(obj.get('status')) is not str):
            raise RouteError('AGY_OUTPUT_INVALID')
        usage_value = obj.get('usage')
        usage = ({key: item for key, item in usage_value.items()
                  if type(key) is str and type(item) is int}
                 if type(usage_value) is dict else {})
        summary = obj.get('response', obj.get('result', ''))
        if type(summary) is not str:
            summary = ''
        # #2503: the reply is kept for the PM; task_submission_cli bounds it to 8 KiB
        # with a truncation marker, so only a generous parse-time cut applies here.
        parsed = {'status': obj['status'], 'summary': summary[:64 * 1024],
                  'session_id': obj['conversation_id'], 'usage': usage or None,
                  'raw': obj}
        # #3881: a parsed quota result is provider evidence; free text in the
        # status, the error field or stderr is not. Mark the latter so
        # validate_status can refuse it under its own transient code.
        if (not self.provider_quota_reported(parsed) and
                (_stderr_quota_text(stderr) or _quota_text(obj.get('status')) or
                 _quota_text(obj.get('error')))):
            parsed['quota_text_unconfirmed'] = True
        return parsed

    def verified_model(self, log_text, requested):
        names = re.findall(r'model_resolver.*?Resolving model ([^\s]+)', log_text)
        if not names:
            return None
        return names[0] if all(name == names[0] for name in names) else '\0'

    def provider_basis(self, parsed):
        """AGY_STATUS only for parsed status SUCCESS with a valid conversation_id."""
        raw = parsed.get('raw')
        if (type(raw) is dict and raw.get('status') == 'SUCCESS' and
                type(raw.get('conversation_id')) is str and
                _CONVERSATION.fullmatch(raw['conversation_id']) is not None and
                parsed.get('session_id') == raw['conversation_id']):
            return 'AGY_STATUS'
        return None

    def provider_quota_reported(self, parsed):
        """Only a parsed status RESOURCE_EXHAUSTED with a valid conversation_id.

        Stderr text, the synthetic stderr-fallback result and the error field
        are never evidence; free text alone records AGY_QUOTA_TEXT_UNCONFIRMED.
        """
        raw = parsed.get('raw')
        return (type(raw) is dict and raw.get('status') == 'RESOURCE_EXHAUSTED' and
                type(raw.get('conversation_id')) is str and
                _CONVERSATION.fullmatch(raw['conversation_id']) is not None and
                parsed.get('session_id') == raw['conversation_id'])

    def quota_exhausted(self, parsed, stderr):
        """A quota stop requires the parsed structured provider result (#3881).

        The stderr text and the error field are never quota evidence; #3881
        records a free-text-only match under AGY_QUOTA_TEXT_UNCONFIRMED.
        """
        return self.provider_quota_reported(parsed)

    def validate_status(self, parsed):
        """Refuse an unconfirmed free-text quota mention as transient (#3881)."""
        if parsed.get('quota_text_unconfirmed') is True:
            error = RouteError(AGY_QUOTA_TEXT_UNCONFIRMED)
            # This outcome rests on free text only. Keep that text out of the
            # refusal record; base.run_route leaves a non-None excerpt alone.
            error.stderr_excerpt = ''
            raise error


def owner_assignment_gate(task_id, owner_ref):
    """Return a gate that re-evaluates the authoritative local dispatch file."""
    from .. import worker_dispatch

    def evaluate():
        decision = worker_dispatch.evaluate('agy', owner_ref, task_id)
        if (getattr(decision, 'allowed', False) is True and
                getattr(decision, 'reason_code', None) in (
                    'OWNER_POLICY_ALLOWED', 'OWNER_ASSIGNMENT_MATCHED')):
            return decision
        return False
    return evaluate
