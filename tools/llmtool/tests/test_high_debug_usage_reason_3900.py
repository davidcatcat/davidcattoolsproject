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

    def test_codex_refusal_reported_in_output_records_usage_absent(self):
        # The refusal is in the event stream, so the run produced output
        # that carried no usage; it was not refused before any output.
        stdout = (json.dumps({'type': 'thread.started', 'thread_id': 't'}) + '\n' +
                  json.dumps({'type': 'error',
                              'message': 'usage limit reached'}) + '\n')
        error, entry = self.refused(
            _Store(), _codex_runner(returncode=1, stdout=stdout.encode('utf-8')))
        self.assertEqual(error.high_debug_code, 'HIGH_DEBUG_QUOTA_EXHAUSTED')
        self.assertEqual(entry['status'], 'RUN_FAILED')
        self.assert_unknown_reason(entry, high_debug.USAGE_UNKNOWN_USAGE_ABSENT)

    def test_codex_login_refusal_reported_in_output_records_usage_absent(self):
        stdout = json.dumps({'type': 'turn.failed',
                             'error': {'message': 'not logged in'}}) + '\n'
        error, entry = self.refused(
            _Store(), _codex_runner(returncode=1, stdout=stdout.encode('utf-8')))
        self.assertEqual(error.high_debug_code, 'HIGH_DEBUG_AUTH_FAILED')
        self.assert_unknown_reason(entry, high_debug.USAGE_UNKNOWN_USAGE_ABSENT)

    def test_codex_refusal_without_output_records_refused_before_output(self):
        error, entry = self.refused(
            _Store(), _codex_runner(returncode=1, stderr=b'usage limit reached'))
        self.assertEqual(error.high_debug_code, 'HIGH_DEBUG_QUOTA_EXHAUSTED')
        self.assert_unknown_reason(
            entry, high_debug.USAGE_UNKNOWN_REFUSED_BEFORE_OUTPUT)

    def test_codex_refusal_keeps_usage_its_output_carries(self):
        stdout = (json.dumps({'type': 'turn.completed', 'usage': CODEX_USAGE}) + '\n' +
                  json.dumps({'type': 'error',
                              'message': 'usage limit reached'}) + '\n')
        error, entry = self.refused(
            _Store(), _codex_runner(returncode=1, stdout=stdout.encode('utf-8')))
        self.assertEqual(error.high_debug_code, 'HIGH_DEBUG_QUOTA_EXHAUSTED')
        self.assertEqual(entry['usage'], CODEX_USAGE_FIELDS)
        self.assertNotIn('usage_reason', entry)

    def test_claude_refusal_reported_in_output_records_usage_absent(self):
        payload = json.dumps({
            'type': 'result', 'subtype': 'error_during_execution',
            'is_error': True, 'session_id': SESSION,
            'result': 'usage limit reached', 'api_error_status': 429,
        }).encode('utf-8')
        error, entry = self.refused(
            _Store(), _claude_runner(stdout=payload, returncode=1),
            route='claude')
        self.assertEqual(error.high_debug_code, 'HIGH_DEBUG_QUOTA_EXHAUSTED')
        self.assertEqual(entry['status'], 'RUN_FAILED')
        self.assert_unknown_reason(entry, high_debug.USAGE_UNKNOWN_USAGE_ABSENT)

    def test_claude_refusal_without_output_records_refused_before_output(self):
        error, entry = self.refused(
            _Store(), _claude_runner(stdout=b'', returncode=1,
                                     stderr=b'usage limit reached'),
            route='claude')
        self.assertEqual(error.high_debug_code, 'HIGH_DEBUG_QUOTA_EXHAUSTED')
        self.assert_unknown_reason(
            entry, high_debug.USAGE_UNKNOWN_REFUSED_BEFORE_OUTPUT)

    def test_launcher_model_refusal_records_provider_not_started(self):
        def runner(**_kwargs):
            refused = high_debug._LaunchRefused('refused')
            refused.high_debug_code = 'ROLE_MODEL_NOT_ALLOWED'
            raise refused

        error, entry = self.refused(_Store(), runner)
        self.assertEqual(error.high_debug_code, 'ROLE_MODEL_NOT_ALLOWED')
        self.assert_unknown_reason(
            entry, high_debug.USAGE_UNKNOWN_PROVIDER_NOT_STARTED)

    def test_provider_launch_failure_records_provider_not_started(self):
        # F1 (v91): the provider executable could not be launched, so no
        # provider process started; the failure code stays RUN_FAILED.
        def runner(**_kwargs):
            raise FileNotFoundError(2, 'No such file or directory', 'codex')

        error, entry = self.refused(_Store(), runner)
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertEqual(entry['status'], 'RUN_FAILED')
        self.assert_unknown_reason(
            entry, high_debug.USAGE_UNKNOWN_PROVIDER_NOT_STARTED)

    def test_real_launcher_subprocess_launch_failure_records_not_started(self):
        # F1 (v91): the real Claude launcher's subprocess.run raises
        # FileNotFoundError before any provider process exists.
        from llmtool.developer_routes.claude import ClaudeRoute
        model = high_debug._debug_default_model('claude-debug')
        real_run = subprocess.run
        launches = []

        def launch(argv, *args, **kwargs):
            if argv and argv[0] == 'claude':
                launches.append(argv)
                raise FileNotFoundError(2, 'No such file or directory', 'claude')
            return real_run(argv, *args, **kwargs)

        with patch.object(high_debug, '_launch_settings',
                          return_value=(model, 60)), \
                patch.object(high_debug, '_debug_timeout', return_value=60), \
                patch.object(ClaudeRoute, 'build_env', return_value={}), \
                patch.object(high_debug.subprocess, 'run', side_effect=launch):
            error, entry = self.refused(_Store(), None, route='claude')
        self.assertEqual(len(launches), 1)
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assert_unknown_reason(
            entry, high_debug.USAGE_UNKNOWN_PROVIDER_NOT_STARTED)

    def test_provider_timeout_records_usage_absent(self):
        # A timeout means the provider process started, so it is not a
        # not-started outcome.
        def runner(**_kwargs):
            raise subprocess.TimeoutExpired(['codex'], 60)

        error, entry = self.refused(_Store(), runner)
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assert_unknown_reason(entry, high_debug.USAGE_UNKNOWN_USAGE_ABSENT)

    def _claude_result_line(self, usage=CLAUDE_USAGE, padding=0, **changes):
        model = high_debug._debug_default_model('claude-debug')
        event = {'type': 'result', 'subtype': 'success', 'is_error': False,
                 'session_id': SESSION, 'result': REPORT, 'usage': usage,
                 'modelUsage': {model: {'outputTokens': 50}}}
        event.update(changes)
        if padding:
            event['padding'] = 'x' * padding
        return json.dumps(event).encode('utf-8')

    def test_claude_oversized_single_line_is_unknown(self):
        # F1: one result line over the per-line cap is never decoded or parsed.
        payload = self._claude_result_line(
            padding=high_debug._CLAUDE_EVENT_LINE_LIMIT)
        self.assertGreater(len(payload), high_debug._CLAUDE_EVENT_LINE_LIMIT)
        error, entry = self.refused(
            _Store(), _claude_runner(stdout=payload), route='claude')
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE))
        self.assert_unknown_reason(
            entry, high_debug.USAGE_UNKNOWN_OUTPUT_UNREADABLE)

    def test_claude_oversized_stream_recovers_the_final_result_usage(self):
        # F1: filler of several MiB followed by a small final result line.
        payload = (b'a' * (2 * 1024 * 1024) + b'\n' +
                   self._claude_result_line())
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

    def test_claude_oversized_output_is_never_fully_parsed(self):
        from llmtool.developer_routes.claude import ClaudeRoute
        payload = (b'a' * (2 * 1024 * 1024) + b'\n' +
                   self._claude_result_line())
        with patch.object(ClaudeRoute, 'parse_output',
                          side_effect=AssertionError('oversized stream parsed')):
            error, entry = self.refused(
                _Store(), _claude_runner(stdout=payload), route='claude')
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE))
        self.assertEqual(entry['usage'],
                         {'input': 100, 'cached': 20, 'output': 50, 'reasoning': 0})
        self.assertNotIn('usage_reason', entry)

    def test_bounded_selection_parses_exactly_one_event(self):
        # F1: many MiB of earlier lines never cost more than one parse.
        payload = (b'{not json}\n' * (512 * 1024) +
                   self._claude_result_line())
        self.assertGreater(len(payload), 4 * 1024 * 1024)
        expected = {'input': 100, 'cached': 20, 'output': 50, 'reasoning': 0}
        # Warm the route import so only the selected event is counted below.
        self.assertEqual(high_debug._bounded_claude_usage(payload), expected)
        calls = []
        real_loads = json.loads

        def counting(*args, **kwargs):
            calls.append(1)
            return real_loads(*args, **kwargs)

        with patch.object(high_debug.json, 'loads', side_effect=counting):
            usage = high_debug._bounded_claude_usage(payload)
        self.assertEqual(usage, expected)
        self.assertEqual(len(calls), 1)

    def test_claude_final_line_must_be_the_result_event(self):
        # F1: an earlier result event never supplies usage for a later line.
        payload = (self._claude_result_line() + b'\n' +
                   json.dumps({'type': 'assistant', 'message': {}}).encode('utf-8'))
        self.assertEqual(high_debug._bounded_claude_usage(payload), 'UNKNOWN')

    def test_claude_oversized_final_non_result_line_records_unreadable(self):
        payload = (b'a' * (2 * 1024 * 1024) + b'\n' +
                   json.dumps({'type': 'assistant'}).encode('utf-8'))
        error, entry = self.refused(
            _Store(), _claude_runner(stdout=payload), route='claude')
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE))
        self.assert_unknown_reason(
            entry, high_debug.USAGE_UNKNOWN_OUTPUT_UNREADABLE)

    def test_claude_trailing_blanks_are_bounded(self):
        # F1: trailing blank bytes never widen the bounded suffix scan.
        payload = (self._claude_result_line() + b'\n' +
                   b'\n' * (2 * 1024 * 1024))
        self.assertEqual(high_debug._bounded_claude_usage(payload), 'UNKNOWN')

    def test_claude_oversized_result_after_oversized_earlier_line(self):
        # An earlier over-cap line does not block the final within-cap result.
        earlier = self._claude_result_line(
            usage={'input_tokens': 1, 'output_tokens': 2},
            padding=2 * 1024 * 1024)
        payload = earlier + b'\n' + self._claude_result_line()
        self.assertEqual(
            high_debug._bounded_claude_usage(payload),
            {'input': 100, 'cached': 20, 'output': 50, 'reasoning': 0})

    def test_claude_oversized_duplicate_key_final_line_records_unknown(self):
        # F1: the canonical parser rejects a duplicate key, so an oversized
        # event the canonical parser would refuse must never supply usage.
        final = self._claude_result_line()[:-1] + b',"type":"assistant"}'
        payload = b'a' * (2 * 1024 * 1024) + b'\n' + final
        self.assertGreater(len(payload), 1024 * 1024)
        error, entry = self.refused(
            _Store(), _claude_runner(stdout=payload), route='claude')
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE))
        self.assert_unknown_reason(
            entry, high_debug.USAGE_UNKNOWN_OUTPUT_UNREADABLE)

    def test_claude_final_event_envelope_must_be_well_typed(self):
        result = {'type': 'result', 'subtype': 'success', 'is_error': False,
                  'session_id': SESSION, 'usage': CLAUDE_USAGE}
        for changes in ({'is_error': 'no'}, {'subtype': None},
                        {'session_id': 'not-a-uuid'}):
            with self.subTest(changes=changes):
                event = dict(result, **changes)
                self.assertEqual(
                    high_debug._bounded_claude_usage(
                        json.dumps(event).encode('utf-8')), 'UNKNOWN')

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
            'malformed-line': b'not json',
            'non-object-line': b'[]',
            'missing-usage': json.dumps(without_usage).encode('utf-8'),
            'invalid-usage': json.dumps(bad_usage).encode('utf-8'),
            'non-json-constant': valid[:-1] + b',"extra":NaN}',
        }
        for name, selected in cases.items():
            with self.subTest(case=name):
                try:
                    parsed = route.parse_output(selected, b'', '')
                except Exception:
                    expected = 'UNKNOWN'
                else:
                    expected = high_debug._claude_usage(
                        parsed['raw'].get('usage'))
                self.assertEqual(
                    high_debug._bounded_claude_usage(selected), expected)

    def test_claude_oversized_output_without_readable_usage_records_reason(self):
        error, entry = self.refused(
            _Store(), _claude_runner(stdout=b'x' * (1024 * 1024 + 1)),
            route='claude')
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE))
        self.assert_unknown_reason(
            entry, high_debug.USAGE_UNKNOWN_OUTPUT_UNREADABLE)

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
