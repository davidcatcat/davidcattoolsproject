"""#3645: a structured sign-in refusal in a Reviewer run has its own fixed code.

The Reviewer envelope decoder counts the same structured Claude CLI sign-in
refusal as the Claude Developer route (#3840), under REVIEW_WORKER_AUTH_REFUSED.
Every other error status and every malformed reply stays
REVIEW_WORKER_ENVELOPE_INVALID. Only structured fields decide; provider reply
text and stderr are never read, kept, printed or recorded.

Test data rule (Owner #763 A): the markers below are plain words, not
credential-shaped strings. A screen call is injected to fail if the refusal
path touches reply text; no production check is disabled.
"""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool.developer_routes import load_route_config
from llmtool.developer_routes import claude as developer_claude
from llmtool.errors import LLMToolError
from llmtool.providers import claude_cli
from llmtool.providers.claude_cli import ClaudeCLIProvider, decode_review_envelope

SESSION = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
REVIEW_MODEL = load_route_config()['roles']['claude-reviewer']['allowed_models'][0]
CODE = claude_cli.REVIEW_AUTH_REFUSED
INVALID = 'REVIEW_WORKER_ENVELOPE_INVALID'
REPLY_MARKER = 'REVIEW-REPLY-MARKER'
STDERR_MARKER = 'REVIEW-STDERR-MARKER'
_DROP = object()


def envelope(**changes):
    value = dict(type='result', subtype='success', is_error=False,
                 session_id=SESSION, result='{}')
    for key, change in changes.items():
        if change is _DROP:
            value.pop(key, None)
        else:
            value[key] = change
    return json.dumps(value)


def code(case, raw, **kwargs):
    with case.assertRaises(LLMToolError) as caught:
        decode_review_envelope(raw, **kwargs)
    return caught.exception


class ReviewerAuthRefusalCodeTests(unittest.TestCase):
    def test_each_developer_sign_in_status_gets_the_new_code(self):
        for status in developer_claude.AUTH_ERROR_STATUSES:
            with self.subTest(status=status):
                exc = code(self, envelope(is_error=True, api_error_status=status,
                                          result=REPLY_MARKER))
                self.assertEqual(exc.review_code, CODE)
                self.assertNotEqual(CODE, INVALID)

    def test_other_error_statuses_and_malformed_replies_stay_invalid(self):
        cases = {
            'other status 500': envelope(is_error=True, api_error_status=500),
            'other status 429': envelope(is_error=True, api_error_status=429),
            'success carries a sign-in status': envelope(api_error_status=401),
            'is_error is not a bool': envelope(is_error=1, api_error_status=401),
            'status is not an int': envelope(is_error=True, api_error_status='401'),
            'status is a bool': envelope(is_error=True, api_error_status=True),
            'missing status': envelope(is_error=True, api_error_status=_DROP),
            'missing subtype': envelope(is_error=True, api_error_status=401,
                                        subtype=_DROP),
            'sign-in status without result': envelope(
                is_error=True, api_error_status=401, result=_DROP),
            'sign-in status with an unknown key': envelope(
                is_error=True, api_error_status=401, extra='private'),
            'bad session': envelope(is_error=True, api_error_status=401,
                                    session_id='not-a-uuid'),
            'broken json': envelope(is_error=True, api_error_status=401)[:-1],
        }
        for label, raw in cases.items():
            with self.subTest(label=label):
                self.assertEqual(code(self, raw).review_code, INVALID)
        # A session the review context forbids is not a sign-in refusal.
        self.assertEqual(code(self, envelope(is_error=True, api_error_status=401),
                              forbidden_sessions=(SESSION,)).review_code, INVALID)

    def test_statuses_are_stated_once_and_agree_with_the_developer_route(self):
        self.assertIs(claude_cli.review_auth_statuses(),
                      developer_claude.AUTH_ERROR_STATUSES)
        self.assertEqual(claude_cli.review_auth_statuses(), frozenset((401, 403)))

    def test_new_code_keeps_no_reply_text_or_error_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / 'fake-auth-envelope'
            result = envelope(is_error=True, api_error_status=403,
                              result=REPLY_MARKER)
            exe.write_text(
                '#!' + sys.executable + ' -IB\n'
                'import sys\n'
                'sys.stdin.read()\n'
                'sys.stderr.write(' + repr(STDERR_MARKER + '\n') + ')\n'
                'sys.stderr.flush()\n'
                'sys.stdout.write(' + repr(result) + ')\n'
                # #3645 F1: the CLI reports the refusal with a nonzero exit, as
                # the Developer route's own fixture does.
                'sys.exit(1)\n')
            exe.chmod(0o700)
            provider = ClaudeCLIProvider({'model': REVIEW_MODEL}, None)
            with patch('llmtool.task_review.screen',
                       side_effect=AssertionError('refusal path read reply text')):
                with self.assertRaises(LLMToolError) as caught:
                    provider._invoke_review_job(
                        str(exe), 'prompt', deadline=time.monotonic() + 30,
                        auth_home=tmp, launch_nonce='a' * 32,
                        runtime_pin='b' * 64, forbidden_sessions=())
        exc = caught.exception
        self.assertEqual(exc.review_code, CODE)
        texts = (str(exc), repr(exc), repr(exc.args), repr(vars(exc)))
        for text in texts:
            for marker in (REPLY_MARKER, STDERR_MARKER):
                self.assertNotIn(marker, text)
        self.assertIsNone(provider.job_evidence)
        self.assertIsNone(provider.pending_job)

    def test_other_failed_replies_keep_the_process_failure_code(self):
        cases = {
            'other status': envelope(is_error=True, api_error_status=500),
            'malformed': 'not json',
        }
        for label, result in cases.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                exe = Path(tmp) / 'fake-failed-envelope'
                exe.write_text(
                    '#!' + sys.executable + ' -IB\n'
                    'import sys\n'
                    'sys.stdin.read()\n'
                    'sys.stdout.write(' + repr(result) + ')\n'
                    'sys.exit(1)\n')
                exe.chmod(0o700)
                provider = ClaudeCLIProvider({'model': REVIEW_MODEL}, None)
                with patch('llmtool.task_review.screen',
                           side_effect=AssertionError('failed path read reply text')):
                    with self.assertRaises(LLMToolError) as caught:
                        provider._invoke_review_job(
                            str(exe), 'prompt', deadline=time.monotonic() + 30,
                            auth_home=tmp, launch_nonce='a' * 32,
                            runtime_pin='b' * 64, forbidden_sessions=())
                self.assertEqual(caught.exception.review_code,
                                 'REVIEW_WORKER_PROCESS_FAILED')
                self.assertIsNone(provider.job_evidence)
                self.assertIsNone(provider.pending_job)


if __name__ == '__main__':
    unittest.main()
