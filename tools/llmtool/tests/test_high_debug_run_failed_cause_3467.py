"""#3467: a High Debug run that ended without a recorded report names its cause.

Every provider outcome here is synthetic: a stub runner returns a fixed process
result. No provider, network or Git remote is used.
"""
import copy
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

from llmtool import high_debug
from llmtool.errors import LLMToolError

TASK = 'a' * 32
HEAD = 'a' * 40
PR = 3467
FAMILY = 'pr-3467'
RUN_FAILED = 'HIGH_DEBUG_RUN_FAILED'
LIMIT = 1024 * 1024
STDERR_LIMIT = 65536
SESSION = '12345678-1234-5678-1234-567812345678'
REPORT = ''.join('## ' + heading + '\nDetails.\n'
                 for heading in high_debug.REPORT_SECTIONS) + 'RCA_CONFIRMED'
FINDINGS = 'Finding: F1 [High] synthetic.py:1 synthetic finding\n'
CODEX_USAGE_EVENT = (json.dumps({'type': 'turn.completed', 'usage': {
    'input_tokens': 10, 'cached_input_tokens': 0, 'output_tokens': 5,
    'reasoning_output_tokens': 0}}) + '\n').encode('utf-8')


def review_claim():
    """A formal review claim shaped like the recorded dispatch result."""
    return {'review_kind': 'formal', 'executor_task': 'executor', 'pr': PR, 'version': 1,
            'head_sha': HEAD, 'state': 'COMPLETED', 'updated_at': '2026-12-04T00:00:00Z',
            'review_result': {'task_id': TASK, 'head': HEAD,
                              'verdict': 'FAIL', 'review_text': FINDINGS}}


class _Store:
    def __init__(self):
        self.record = {
            'task_id': TASK, 'run_id': 'b' * 32,
            'review_repair_claims': [{'family': FAMILY, 'pr': PR}] * 2,
            'review_dispatch_claim': [review_claim()],
            'high_debug': [],
            'completion': {'executor_task_id': 'executor',
                           'evidence': {'common_dir': '/tmp/ignored'}},
        }

    def task_ids(self):
        return [TASK]

    def get(self, task_id):
        if task_id != TASK:
            raise KeyError(task_id)
        return copy.deepcopy(self.record)

    @staticmethod
    def _completion_now():
        return '2026-12-04T00:00:00Z'

    def append_high_debug(self, _task_id, entry):
        self.record['high_debug'].append(entry)

    def finalize_high_debug(self, _task_id, index, entry):
        self.record['high_debug'][index] = entry

    def record_completion_event(self, _task_id, **_event):
        return {'created': True}

    @property
    def entries(self):
        return self.record['high_debug']


def codex_runner(*, returncode=0, stdout=b'', stderr=b'', written=b'synthetic', unlink=False):
    def runner(*, prompt, cwd, output_path):
        if unlink:
            os.unlink(output_path)
        elif written is not None:
            Path(output_path).write_bytes(written)
        return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)
    return runner


def claude_runner(*, returncode=0, stdout=None, stderr=b'', is_error=False, subtype='success',
                  result='synthetic'):
    model = high_debug._debug_default_model('claude-debug')
    payload = {'type': 'result', 'subtype': subtype, 'is_error': is_error,
               'session_id': SESSION, 'result': result,
               'usage': {'input_tokens': 100, 'output_tokens': 50,
                         'cache_read_input_tokens': 20},
               'modelUsage': {model: {'outputTokens': 50}}}
    body = json.dumps(payload).encode('utf-8') if stdout is None else stdout

    def runner(*, prompt, cwd, output_path):
        return subprocess.CompletedProcess([], returncode, stdout=body, stderr=stderr)
    return runner


class RunFailedCauseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.root = self.tmp / 'repo'
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        self.poster = Mock(return_value=True)
        patches = (
            patch.object(high_debug, '_post_github_record', self.poster),
            patch.object(high_debug.task_store, 'default_root',
                         return_value=self.tmp / 'tasks'),
            patch.object(high_debug, '_debug_rules', return_value=('RULES stub\n', 'c' * 64)),
            patch.object(high_debug.worker_dispatch, 'evaluate',
                         return_value=SimpleNamespace(allowed=True)),
            patch.object(high_debug.task_completion, 'collect_git_snapshot',
                         return_value=SimpleNamespace(head=HEAD)),
            patch.object(high_debug, '_d6_taken', return_value=False),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def invoke(self, store, runner, route='codex'):
        registration = SimpleNamespace(
            result_sha=HEAD, root=str(self.root), common_dir=str(self.root / '.git'))
        extra = {}
        if route == 'claude':
            grant = high_debug._issue_claude_grant(TASK, 'HIGH_DEBUG_QUOTA_EXHAUSTED')
            self.addCleanup(high_debug._revoke_claude_grant, grant)
            extra['claude_fallback'] = grant
        settings = {'role': 'reviewer', 'source': 'roles', 'account': 'reviewer-account',
                    'config_dir': '/safe/claude', 'provider': 'claude'}
        with patch.object(high_debug.role_config, 'resolve_role', return_value=settings), \
             redirect_stdout(StringIO()):
            high_debug.run_high_debug(
                store=store, task_id=TASK, executor_task='executor', pr_number=PR,
                family=FAMILY, failed_corrections=2, runner=runner,
                create_d6=Mock(return_value=str(self.root)), repo_root=str(self.root),
                read_registration=lambda *_args, **_kwargs: registration,
                route=route, **extra)

    def refused(self, runner, route='codex'):
        """Run one synthetic attempt; return (refusal, its stored entry)."""
        store = _Store()
        with self.assertRaises(LLMToolError) as caught:
            self.invoke(store, runner, route)
        self.assertEqual(len(store.entries), 1)
        return caught.exception, store.entries[0]

    def assert_cause(self, error, entry, cause, *, used):
        self.assertEqual(error.high_debug_code, RUN_FAILED)
        self.assertTrue(error.high_debug_detail.startswith('cause=' + cause))
        self.assertEqual(entry['status'], 'RUN_FAILED')
        self.assertEqual(entry['report'], RUN_FAILED + ' cause=' + cause)
        self.assertEqual(entry['report_sha256'],
                         hashlib.sha256(entry['report'].encode('utf-8')).hexdigest())
        self.assertEqual(high_debug._run_failed_cause(entry), cause)
        self.assertIs(high_debug._debug_entry_used(entry), used)
        body = self.poster.call_args.args[1]
        self.assertIn('Refusal code: ' + RUN_FAILED, body)
        self.assertIn('Cause: ' + cause, body)
        # Three such entries give the same lineage answer as their count.
        triple = [dict(entry), dict(entry), dict(entry)]
        if used:
            with self.assertRaises(LLMToolError):
                high_debug._admit_debug({'lineage': {'kind': 'root'}}, triple)
        else:
            self.assertIsNone(high_debug._admit_debug({'lineage': {'kind': 'root'}}, triple))

    # Codex route -----------------------------------------------------------

    def test_codex_failure_status_names_exit_failed_and_is_used(self):
        for stdout in (b'', CODEX_USAGE_EVENT):
            with self.subTest(stdout=stdout):
                error, entry = self.refused(codex_runner(returncode=1, stdout=stdout))
                self.assert_cause(error, entry, high_debug.CAUSE_EXIT_FAILED, used=True)

    def test_codex_failure_status_with_oversized_output_stays_exit_failed_and_used(self):
        error, entry = self.refused(codex_runner(returncode=2, stdout=b'x' * (LIMIT + 1)))
        self.assert_cause(error, entry, high_debug.CAUSE_EXIT_FAILED, used=True)

    def test_codex_oversized_output_after_normal_end_is_uncounted(self):
        cases = (('stdout', {'stdout': b'x' * (LIMIT + 1)}),
                 ('stderr', {'stderr': b'x' * (STDERR_LIMIT + 1)}))
        for name, options in cases:
            with self.subTest(name=name):
                error, entry = self.refused(codex_runner(**options))
                self.assert_cause(error, entry, high_debug.CAUSE_OUTPUT_TOO_LARGE, used=False)

    def test_codex_output_at_the_limit_is_still_read(self):
        store = _Store()
        self.invoke(store, codex_runner(stdout=b'x' * LIMIT, written=REPORT.encode('utf-8')))
        self.assertEqual(store.entries[0]['status'], 'RCA_CONFIRMED')

    def test_codex_unreadable_output_after_normal_end_is_uncounted(self):
        cases = (('missing', {'unlink': True}),
                 ('not_utf8', {'written': b'\xff\xfe\xfd'}),
                 ('not_utf8_with_usage', {'written': b'\xff\xfe\xfd',
                                          'stdout': CODEX_USAGE_EVENT}))
        for name, options in cases:
            with self.subTest(name=name):
                error, entry = self.refused(codex_runner(**options))
                self.assert_cause(error, entry, high_debug.CAUSE_OUTPUT_UNREADABLE, used=False)

    def test_codex_normal_report_is_still_recorded(self):
        store = _Store()
        self.invoke(store, codex_runner(written=REPORT.encode('utf-8')))
        self.assertEqual(store.entries[0]['status'], 'RCA_CONFIRMED')
        self.assertIsNone(high_debug._run_failed_cause(store.entries[0]))
        self.assertTrue(high_debug._debug_entry_used(store.entries[0]))

    def test_codex_quota_and_login_stay_unchanged_and_uncounted(self):
        cases = (('HIGH_DEBUG_QUOTA_EXHAUSTED', b"You've hit your usage limit."),
                 ('HIGH_DEBUG_AUTH_FAILED', b'Error: not logged in'))
        for code, stderr in cases:
            with self.subTest(code=code):
                error, entry = self.refused(codex_runner(returncode=1, stderr=stderr))
                self.assertEqual(error.high_debug_code, code)
                self.assertEqual(entry['report'], code)
                self.assertIsNone(high_debug._run_failed_cause(entry))
                self.assertFalse(high_debug._debug_entry_used(entry))

    def test_other_failures_keep_an_unnamed_report_and_stay_used(self):
        # An unclassified exception from the runner is recorded as before.
        def raising(*, prompt, cwd, output_path):
            raise subprocess.TimeoutExpired('provider', 1)
        error, entry = self.refused(raising)
        self.assertEqual(error.high_debug_code, RUN_FAILED)
        self.assertEqual(entry['report'], RUN_FAILED)
        self.assertIsNone(high_debug._run_failed_cause(entry))
        self.assertTrue(high_debug._debug_entry_used(entry))

    # Claude route ----------------------------------------------------------

    def test_claude_failure_status_names_exit_failed_and_is_used(self):
        runner = claude_runner(returncode=1, is_error=True, subtype='error', result='')
        error, entry = self.refused(runner, 'claude')
        self.assert_cause(error, entry, high_debug.CAUSE_EXIT_FAILED, used=True)

    def test_claude_failure_status_with_oversized_output_stays_exit_failed_and_used(self):
        for options in ({'stdout': b'x' * (LIMIT + 1)}, {'stderr': b'x' * (STDERR_LIMIT + 1)}):
            with self.subTest(options=sorted(options)):
                error, entry = self.refused(claude_runner(returncode=1, **options), 'claude')
                self.assert_cause(error, entry, high_debug.CAUSE_EXIT_FAILED, used=True)

    def test_claude_oversized_output_after_normal_end_is_uncounted(self):
        for options in ({'stdout': b'x' * (LIMIT + 1)}, {'stderr': b'x' * (STDERR_LIMIT + 1)}):
            with self.subTest(options=sorted(options)):
                error, entry = self.refused(claude_runner(**options), 'claude')
                self.assert_cause(error, entry, high_debug.CAUSE_OUTPUT_TOO_LARGE, used=False)

    def test_claude_unreadable_output_after_normal_end_is_uncounted(self):
        cases = (('not_json', {'stdout': b'not json\n'}),
                 ('no_result_event', {'stdout': b'{"type":"assistant"}\n'}),
                 ('result_is_not_text', {'result': None}))
        for name, options in cases:
            with self.subTest(name=name):
                error, entry = self.refused(claude_runner(**options), 'claude')
                self.assert_cause(error, entry, high_debug.CAUSE_OUTPUT_UNREADABLE, used=False)

    def test_claude_error_result_after_normal_end_names_result_failed_and_is_used(self):
        runner = claude_runner(is_error=True, subtype='error', result='')
        error, entry = self.refused(runner, 'claude')
        self.assert_cause(error, entry, high_debug.CAUSE_RESULT_FAILED, used=True)

    def test_claude_normal_report_is_still_recorded(self):
        store = _Store()
        self.invoke(store, claude_runner(result=REPORT), 'claude')
        self.assertEqual(store.entries[0]['status'], 'RCA_CONFIRMED')

    def test_claude_quota_result_stays_unchanged_and_uncounted(self):
        runner = claude_runner(returncode=1, is_error=True, subtype='error', result='',
                               stderr=b'usage limit exceeded\n')
        error, entry = self.refused(runner, 'claude')
        self.assertEqual(error.high_debug_code, 'HIGH_DEBUG_QUOTA_EXHAUSTED')
        self.assertEqual(entry['report'], 'HIGH_DEBUG_QUOTA_EXHAUSTED')
        self.assertIsNone(high_debug._run_failed_cause(entry))


class RunFailedEntryCountTests(unittest.TestCase):
    """The counted or uncounted answer for recorded entries, without a run."""

    USAGE = {'input': 10, 'cached': 0, 'output': 5, 'reasoning': 0}

    @staticmethod
    def entry(report, *, usage='UNKNOWN', observed='UNKNOWN', effort='UNKNOWN'):
        return high_debug._failed_entry(
            family=FAMILY, failed_corrections=2, early_reason=None, head=HEAD,
            d6='executor-hd1-aaaaaaa', code=RUN_FAILED, report=report, observed=observed,
            effort=effort, usage=usage, recorded_at='2026-12-04T00:00:00Z',
            model_requested='synthetic-model')

    def test_the_cause_words_are_fixed_and_distinct(self):
        self.assertEqual(
            (high_debug.CAUSE_EXIT_FAILED, high_debug.CAUSE_RESULT_FAILED,
             high_debug.CAUSE_OUTPUT_TOO_LARGE, high_debug.CAUSE_OUTPUT_UNREADABLE),
            ('PROVIDER_EXIT_FAILED', 'PROVIDER_RESULT_FAILED',
             'PROVIDER_OUTPUT_TOO_LARGE', 'PROVIDER_OUTPUT_UNREADABLE'))
        self.assertEqual(len(set(high_debug._RUN_FAILED_CAUSES)), 4)

    def test_each_cause_word_has_its_counted_result(self):
        expected = {high_debug.CAUSE_EXIT_FAILED: True,
                    high_debug.CAUSE_RESULT_FAILED: True,
                    high_debug.CAUSE_OUTPUT_TOO_LARGE: False,
                    high_debug.CAUSE_OUTPUT_UNREADABLE: False}
        for cause, used in expected.items():
            for usage in ('UNKNOWN', dict(self.USAGE)):
                with self.subTest(cause=cause, usage=usage):
                    entry = self.entry(RUN_FAILED + ' cause=' + cause, usage=usage)
                    self.assertEqual(high_debug._run_failed_cause(entry), cause)
                    self.assertIs(high_debug._debug_entry_used(entry), used)

    def test_an_entry_without_a_cause_word_stays_counted(self):
        for report in (RUN_FAILED, RUN_FAILED + ' cause=SOMETHING_ELSE',
                       RUN_FAILED + ' cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE + ' extra',
                       'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE):
            with self.subTest(report=report):
                entry = self.entry(report)
                self.assertIsNone(high_debug._run_failed_cause(entry))
                self.assertTrue(high_debug._debug_entry_used(entry))

    def test_a_cause_word_without_its_report_digest_stays_counted(self):
        entry = self.entry(RUN_FAILED + ' cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE)
        entry['report_sha256'] = 'e' * 64
        self.assertIsNone(high_debug._run_failed_cause(entry))
        self.assertTrue(high_debug._debug_entry_used(entry))

    def test_a_cause_word_on_another_status_names_no_cause(self):
        entry = self.entry(RUN_FAILED + ' cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE)
        for status in ('RCA_CONFIRMED', 'BLOCKED', 'REPORT_INVALID', 'RESERVED'):
            with self.subTest(status=status):
                other = dict(entry, status=status)
                self.assertIsNone(high_debug._run_failed_cause(other))
                self.assertTrue(high_debug._debug_entry_used(other))

    def test_outcomes_uncounted_before_stay_uncounted(self):
        for code in high_debug._DEBUG_NOT_STARTED:
            with self.subTest(code=code):
                self.assertFalse(high_debug._debug_entry_used(self.entry(code)))
        refused = self.entry('ROLE_MODEL_NOT_ALLOWED')
        self.assertFalse(high_debug._debug_entry_used(refused))

    def test_outcomes_counted_before_stay_counted(self):
        self.assertTrue(high_debug._debug_entry_used(self.entry(RUN_FAILED)))
        self.assertTrue(high_debug._debug_entry_used(
            self.entry(RUN_FAILED, usage=dict(self.USAGE))))
        self.assertTrue(high_debug._debug_entry_used(
            self.entry('HIGH_DEBUG_QUOTA_EXHAUSTED', usage=dict(self.USAGE))))
        self.assertTrue(high_debug._debug_entry_used(self.entry('HIGH_DEBUG_WROTE_FILES')))
        self.assertTrue(high_debug._debug_entry_used(self.entry('HIGH_DEBUG_MODEL_UNVERIFIED')))
        self.assertTrue(high_debug._debug_entry_used('not an entry'))

    def test_record_body_names_the_cause_only_when_one_is_recorded(self):
        named = self.entry(RUN_FAILED + ' cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE)
        body = high_debug._record_body(named, TASK, RUN_FAILED)
        self.assertIn('Refusal code: ' + RUN_FAILED, body)
        self.assertIn('Cause: ' + high_debug.CAUSE_OUTPUT_TOO_LARGE, body)
        unnamed = high_debug._record_body(self.entry(RUN_FAILED), TASK, RUN_FAILED)
        self.assertNotIn('Cause:', unnamed)
        self.assertFalse(high_debug._emitted_sensitive(body))


if __name__ == '__main__':
    unittest.main()
