"""#3900: every Debug entry with UNKNOWN usage carries one fixed reason.

Every provider outcome here is synthetic: a stub runner returns a fixed process
result. No provider, network or Git remote is used.
"""
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import review_trust_fixture
import test_task_store as task_store_fixtures
import worker_policy_fixture

from llmtool import high_debug, task_store
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore

TASK = 'a' * 32
HEAD = 'a' * 40
PR = 3900
FAMILY = 'pr-3900'
SESSION = '12345678-1234-5678-1234-567812345678'
CODEX_USAGE = {'input_tokens': 10, 'cached_input_tokens': 2,
               'output_tokens': 5, 'reasoning_output_tokens': 1}
CODEX_USAGE_FIELDS = {'input': 10, 'cached': 2, 'output': 5, 'reasoning': 1}
CLAUDE_USAGE = {'input_tokens': 100, 'output_tokens': 50,
                'cache_read_input_tokens': 20}
STDERR_LIMIT = 65536
REPORT = ''.join('## ' + heading + '\nDetails.\n'
                 for heading in high_debug.REPORT_SECTIONS) + 'RCA_CONFIRMED'
FINDINGS = 'Finding: F1 [High] synthetic.py:1 synthetic finding\n'
setUpModule = review_trust_fixture.start_module
tearDownModule = review_trust_fixture.stop_module


def _review_claim():
    """A formal review FAIL at HEAD, as stored for the Debug head gate."""
    return {'review_kind': 'formal', 'executor_task': 'executor', 'pr': PR,
            'version': 1, 'head_sha': HEAD, 'state': 'COMPLETED',
            'updated_at': '2026-12-09T00:00:00Z',
            'review_result': {'task_id': TASK, 'head': HEAD,
                              'verdict': 'FAIL', 'review_text': FINDINGS}}


class _Store:
    def __init__(self):
        self.entries = []
        self.events = []

    def task_ids(self):
        return [TASK]

    def get(self, task_id):
        return {'task_id': task_id, 'run_id': 'b' * 32,
                'review_repair_claims': [{'family': FAMILY, 'pr': PR}] * 2,
                'review_dispatch_claim': [_review_claim()],
                'completion': {'executor_task_id': 'executor',
                               'evidence': {'common_dir': '/tmp/ignored'}},
                'high_debug': list(self.entries)}

    @staticmethod
    def _completion_now():
        return '2026-12-09T00:00:00Z'

    def append_high_debug(self, _task_id, entry):
        self.entries.append(entry)

    def finalize_high_debug(self, _task_id, index, entry):
        self.entries[index] = entry

    def record_completion_event(self, _task_id, **event):
        self.events.append(event)
        return {'created': True}


def _codex_runner(*, returncode=0, stdout=b'', stderr=b'', report=REPORT,
                  unlink=False):
    def runner(*, prompt, cwd, output_path):
        if unlink:
            os.unlink(output_path)
        else:
            Path(output_path).write_bytes(report.encode('utf-8'))
        return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)
    return runner


def _claude_runner(*, stdout, returncode=0, stderr=b''):
    def runner(*, prompt, cwd, output_path):
        return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)
    return runner


class HighDebugUsageReasonTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.root = self.tmp / 'repo'
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        settings = {'role': 'reviewer', 'source': 'roles',
                    'account': 'reviewer-account', 'config_dir': '/safe/claude',
                    'provider': 'claude'}
        patches = (
            patch.object(high_debug, '_post_github_record', Mock(return_value=True)),
            patch.object(high_debug.task_store, 'default_root',
                         return_value=self.tmp / 'tasks'),
            patch.object(high_debug, '_debug_rules',
                         return_value=('RULES stub\n', 'c' * 64)),
            patch.object(high_debug.worker_dispatch, 'evaluate',
                         return_value=SimpleNamespace(allowed=True)),
            patch.object(high_debug.task_completion, 'collect_git_snapshot',
                         return_value=SimpleNamespace(head=HEAD)),
            patch.object(high_debug.role_config, 'resolve_role', return_value=settings),
            patch.object(high_debug, '_d6_taken', return_value=False),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def invoke(self, store, runner, *, route='codex', create=None):
        registration = SimpleNamespace(
            result_sha=HEAD, root=str(self.root), common_dir=str(self.root / '.git'))
        extra = {}
        if route == 'claude':
            grant = high_debug._issue_claude_grant(TASK, 'HIGH_DEBUG_QUOTA_EXHAUSTED')
            self.addCleanup(high_debug._revoke_claude_grant, grant)
            extra['claude_fallback'] = grant
        with redirect_stdout(StringIO()):
            return high_debug.run_high_debug(
                store=store, task_id=TASK, executor_task='executor', pr_number=PR,
                family=FAMILY, failed_corrections=2, runner=runner,
                create_d6=create or Mock(return_value=str(self.root)),
                repo_root=str(self.root),
                read_registration=lambda *_args, **_kwargs: registration,
                route=route, **extra)

    def refused(self, store, runner, *, route='codex', create=None):
        with self.assertRaises(LLMToolError) as caught:
            self.invoke(store, runner, route=route, create=create)
        return caught.exception, store.entries[0]

    def assert_unknown_reason(self, entry, reason):
        self.assertEqual(entry['usage'], 'UNKNOWN')
        self.assertEqual(entry['usage_reason'], reason)
        self.assertIn(entry['usage_reason'], high_debug.USAGE_UNKNOWN_REASONS)

    def test_d6_create_refusal_records_provider_not_started(self):
        def create(**_kwargs):
            raise high_debug._D6CreateRejected('D6_TEST_REJECTED')

        with patch.object(high_debug, '_d6_path_absent', return_value=True):
            error, entry = self.refused(_Store(), Mock(), create=create)
        self.assertEqual(error.high_debug_code, 'HIGH_DEBUG_D6_CREATE_FAILED')
        self.assertEqual(entry['status'], 'RUN_FAILED')
        self.assert_unknown_reason(
            entry, high_debug.USAGE_UNKNOWN_PROVIDER_NOT_STARTED)

    def test_provider_exit_failure_without_usage_records_usage_absent(self):
        error, entry = self.refused(_Store(), _codex_runner(returncode=1))
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_EXIT_FAILED))
        self.assert_unknown_reason(entry, high_debug.USAGE_UNKNOWN_USAGE_ABSENT)

    def test_unreadable_output_records_its_own_reason(self):
        error, entry = self.refused(_Store(), _codex_runner(unlink=True))
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_UNREADABLE))
        self.assert_unknown_reason(entry, high_debug.USAGE_UNKNOWN_OUTPUT_UNREADABLE)

    def test_reservation_records_not_finished(self):
        class Crash(BaseException):
            pass

        def runner(**_kwargs):
            raise Crash()

        store = _Store()
        with self.assertRaises(Crash):
            self.invoke(store, runner)
        entry = store.entries[0]
        self.assertEqual(entry['status'], 'RESERVED')
        self.assert_unknown_reason(
            entry, high_debug.USAGE_UNKNOWN_RESERVATION_NOT_FINISHED)

    def test_finished_entry_without_usage_records_usage_absent(self):
        store = _Store()
        self.invoke(store, _codex_runner())
        entry = store.entries[0]
        self.assertEqual(entry['status'], 'RCA_CONFIRMED')
        self.assert_unknown_reason(entry, high_debug.USAGE_UNKNOWN_USAGE_ABSENT)

    def test_usage_bearing_entry_has_no_reason(self):
        stdout = (json.dumps({'type': 'thread.started', 'thread_id': 't'}) + '\n' +
                  json.dumps({'type': 'turn.completed', 'usage': CODEX_USAGE}) + '\n')
        store = _Store()
        self.invoke(store, _codex_runner(stdout=stdout.encode('utf-8')))
        entry = store.entries[0]
        self.assertEqual(entry['usage'], CODEX_USAGE_FIELDS)
        self.assertNotIn('usage_reason', entry)

    def _claude_oversized_payload(self):
        model = high_debug._debug_default_model('claude-debug')
        return json.dumps({
            'type': 'result', 'subtype': 'success', 'is_error': False,
            'session_id': SESSION, 'result': REPORT, 'usage': CLAUDE_USAGE,
            'modelUsage': {model: {'outputTokens': 50}},
            'padding': 'x' * (1024 * 1024),
        }).encode('utf-8')

    def test_claude_oversized_output_keeps_readable_usage(self):
        store = _Store()
        error, entry = self.refused(
            store, _claude_runner(stdout=self._claude_oversized_payload()),
            route='claude')
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE))
        self.assertEqual(entry['usage'],
                         {'input': 100, 'cached': 20, 'output': 50, 'reasoning': 0})
        self.assertNotIn('usage_reason', entry)

    def test_claude_oversized_output_is_never_fully_parsed(self):
        from llmtool.developer_routes.claude import ClaudeRoute
        with patch.object(ClaudeRoute, 'parse_output',
                          side_effect=AssertionError('oversized stream parsed')):
            error, entry = self.refused(
                _Store(), _claude_runner(stdout=self._claude_oversized_payload()),
                route='claude')
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE))
        self.assertEqual(entry['usage'],
                         {'input': 100, 'cached': 20, 'output': 50, 'reasoning': 0})
        self.assertNotIn('usage_reason', entry)

    def test_claude_oversized_output_finds_usage_outside_both_windows(self):
        model = high_debug._debug_default_model('claude-debug')
        payload = json.dumps({
            'type': 'result', 'subtype': 'success', 'is_error': False,
            'session_id': SESSION, 'result': REPORT,
            'padding_before': 'h' * (2 * high_debug._CLAUDE_USAGE_SCAN_LIMIT),
            'usage': CLAUDE_USAGE,
            'modelUsage': {model: {'outputTokens': 50}},
            'padding_after': 't' * (1024 * 1024),
        }).encode('utf-8')
        self.assertGreater(len(payload), 1024 * 1024)
        store = _Store()
        error, entry = self.refused(
            store, _claude_runner(stdout=payload), route='claude')
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE))
        self.assertEqual(entry['usage'],
                         {'input': 100, 'cached': 20, 'output': 50, 'reasoning': 0})
        self.assertNotIn('usage_reason', entry)

    def test_claude_oversized_output_uses_final_result_event_usage(self):
        # F1: an earlier event's nested usage and an earlier result event carry
        # different counts; only the final result event's own usage may be kept.
        wrong = {'input_tokens': 1, 'output_tokens': 2,
                 'cache_read_input_tokens': 3}
        model = high_debug._debug_default_model('claude-debug')
        payload = (json.dumps({
            'type': 'assistant',
            'message': {'usage': wrong},
            'padding': 'a' * (1024 * 1024),
        }) + '\n' + json.dumps({
            'type': 'result', 'subtype': 'success', 'is_error': False,
            'session_id': SESSION, 'result': REPORT, 'usage': wrong,
            'modelUsage': {model: {'outputTokens': 2}},
            'padding': 'b' * 1024,
        }) + '\n' + json.dumps({
            'type': 'result', 'subtype': 'success', 'is_error': False,
            'session_id': SESSION, 'result': REPORT, 'usage': CLAUDE_USAGE,
            'modelUsage': {model: {'outputTokens': 50}},
            'padding': 'c' * 1024,
        })).encode('utf-8')
        self.assertGreater(len(payload), 1024 * 1024)
        store = _Store()
        error, entry = self.refused(
            store, _claude_runner(stdout=payload), route='claude')
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE))
        self.assertEqual(entry['usage'],
                         {'input': 100, 'cached': 20, 'output': 50, 'reasoning': 0})
        self.assertNotIn('usage_reason', entry)

    def test_claude_oversized_duplicate_key_event_records_unknown(self):
        # F1: the canonical parser rejects a duplicate key, so an oversized
        # event the canonical parser would refuse must never supply usage.
        payload = (self._claude_oversized_payload()[:-1] +
                   b',"type":"assistant"}')
        self.assertGreater(len(payload), 1024 * 1024)
        error, entry = self.refused(
            _Store(), _claude_runner(stdout=payload), route='claude')
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE))
        self.assert_unknown_reason(entry, high_debug.USAGE_UNKNOWN_USAGE_ABSENT)

    def test_claude_oversized_invalid_later_event_records_unknown(self):
        # A later invalid event invalidates the whole stream, so an earlier
        # result's usage is never published.
        payload = self._claude_oversized_payload() + b'\nnot json'
        self.assertGreater(len(payload), 1024 * 1024)
        error, entry = self.refused(
            _Store(), _claude_runner(stdout=payload), route='claude')
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE))
        self.assert_unknown_reason(entry, high_debug.USAGE_UNKNOWN_USAGE_ABSENT)

    def test_claude_usage_reader_matches_the_canonical_parser(self):
        from llmtool.developer_routes.claude import ClaudeRoute
        route = ClaudeRoute(
            {'executable': 'claude', 'config_dir': '/safe/claude'})
        route._read_scope_root = None
        route._read_scope = None
        result = {'type': 'result', 'subtype': 'success', 'is_error': False,
                  'session_id': SESSION, 'result': REPORT, 'usage': CLAUDE_USAGE}
        valid = json.dumps(result).encode('utf-8')
        without_usage = {key: value for key, value in result.items()
                         if key != 'usage'}
        bad_usage = dict(result, usage={'input_tokens': -1, 'output_tokens': 5})
        cases = {
            'valid': valid,
            'duplicate-key': valid[:-1] + b',"type":"assistant"}',
            'malformed-line': valid + b'\nnot json',
            'non-object-line': valid + b'\n[]',
            'missing-usage': json.dumps(without_usage).encode('utf-8'),
            'invalid-usage': json.dumps(bad_usage).encode('utf-8'),
            'non-json-constant': valid[:-1] + b',"extra":NaN}',
        }
        for name, stdout in cases.items():
            with self.subTest(case=name):
                try:
                    parsed = route.parse_output(stdout, b'', '')
                except Exception:
                    expected = 'UNKNOWN'
                else:
                    expected = high_debug._claude_usage(
                        parsed['raw'].get('usage'))
                self.assertEqual(
                    high_debug._bounded_claude_usage(stdout), expected)

    def test_claude_oversized_output_without_readable_usage_records_reason(self):
        error, entry = self.refused(
            _Store(), _claude_runner(stdout=b'x' * (1024 * 1024 + 1)),
            route='claude')
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE))
        self.assert_unknown_reason(entry, high_debug.USAGE_UNKNOWN_USAGE_ABSENT)

    def test_claude_oversized_stderr_keeps_readable_usage(self):
        payload = json.dumps({
            'type': 'result', 'subtype': 'success', 'is_error': False,
            'session_id': SESSION, 'result': REPORT, 'usage': CLAUDE_USAGE,
            'modelUsage': {high_debug._debug_default_model('claude-debug'):
                           {'outputTokens': 50}},
        }).encode('utf-8')
        error, entry = self.refused(
            _Store(), _claude_runner(stdout=payload,
                                     stderr=b'y' * (STDERR_LIMIT + 1)),
            route='claude')
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE))
        self.assertEqual(entry['usage']['input'], 100)
        self.assertNotIn('usage_reason', entry)

    def test_fixed_reason_set_matches_the_task_store(self):
        self.assertEqual(high_debug.USAGE_UNKNOWN_REASONS,
                         task_store.HIGH_DEBUG_USAGE_REASONS)
        self.assertEqual(
            high_debug.USAGE_UNKNOWN_REASONS,
            frozenset(('PROVIDER_NOT_STARTED', 'PROVIDER_USAGE_ABSENT',
                       'PROVIDER_OUTPUT_UNREADABLE',
                       'PROVIDER_REFUSED_BEFORE_OUTPUT',
                       'RESERVATION_NOT_FINISHED')))


class HighDebugUsageReasonStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = TaskStore(Path(self.temp.name).resolve() / 'tasks')
        self.policy_path = worker_policy_fixture.install(self)
        review_trust_fixture.install_for_case(self)
        self.task = task_store_fixtures.TaskStoreTests._codex_dispatch_task(self)
        self.store.create(self.task)

    def entry(self, **changes):
        entry = {
            'family': 'test-family', 'failed_corrections': 2, 'early_reason': None,
            'examined_sha': HEAD, 'd6': 'executor-hd1-aaaaaaa',
            'model_requested': 'gpt-6.1-sol', 'model_observed': 'UNKNOWN',
            'effort_observed': 'UNKNOWN', 'status': 'RUN_FAILED',
            'report_sha256': hashlib.sha256(b'').hexdigest(), 'report': '',
            'usage': 'UNKNOWN', 'recorded_at': '2026-12-09T00:00:00Z',
        }
        entry.update(changes)
        return entry

    def stored(self):
        return self.store.get(self.task['task_id']).get('high_debug', [])

    def test_new_entry_with_a_fixed_reason_is_accepted(self):
        entry = self.entry(
            usage_reason=high_debug.USAGE_UNKNOWN_RESERVATION_NOT_FINISHED)
        saved = self.store.append_high_debug(self.task['task_id'], entry)
        self.assertEqual(saved['high_debug'], [entry])
        self.assertEqual(self.stored(), [entry])

    def test_legacy_entry_without_a_reason_stays_valid(self):
        entry = self.entry()
        saved = self.store.append_high_debug(self.task['task_id'], entry)
        self.assertEqual(saved['high_debug'], [entry])
        self.assertNotIn('usage_reason', self.stored()[0])

    def test_a_reason_outside_the_fixed_set_is_refused(self):
        for reason in ('NOT_A_REASON', '', None, 7):
            with self.subTest(reason=reason):
                with self.assertRaises(LLMToolError) as caught:
                    self.store.append_high_debug(
                        self.task['task_id'], self.entry(usage_reason=reason))
                self.assertEqual(caught.exception.task_store_error_code,
                                 'HIGH_DEBUG_INVALID')
                self.assertEqual(self.stored(), [])

    def test_a_reason_on_an_entry_with_usage_is_refused(self):
        usage = {'input': 1, 'cached': 0, 'output': 1, 'reasoning': 0}
        with self.assertRaises(LLMToolError) as caught:
            self.store.append_high_debug(
                self.task['task_id'],
                self.entry(usage=usage,
                           usage_reason=high_debug.USAGE_UNKNOWN_USAGE_ABSENT))
        self.assertEqual(caught.exception.task_store_error_code,
                         'HIGH_DEBUG_INVALID')
        self.assertEqual(self.stored(), [])


if __name__ == '__main__':
    unittest.main()
