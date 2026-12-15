"""#3870: the Codex High Debug event stream is bounded, not size-refused."""

import json
import os
import subprocess
import tempfile
import time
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
PR = 3870
FAMILY = 'pr-3870'
THREAD_ID = '12345678-1234-5678-1234-567812345678'
USAGE = {'input_tokens': 10, 'cached_input_tokens': 2,
         'output_tokens': 5, 'reasoning_output_tokens': 1}
USAGE_FIELDS = {'input': 10, 'cached': 2, 'output': 5, 'reasoning': 1}
REPORT = ''.join('## ' + heading + '\nDetails.\n'
                 for heading in high_debug.REPORT_SECTIONS) + 'RCA_CONFIRMED'


def _line(event):
    return json.dumps(event).encode('utf-8') + b'\n'


def _valid_stream():
    return (_line({'type': 'thread.started', 'thread_id': THREAD_ID}) +
            _line({'type': 'turn.completed', 'usage': USAGE}))


def _large_valid_stream():
    parts = [_line({'type': 'thread.started', 'thread_id': THREAD_ID})]
    parts.extend(_line({'type': 'item.completed',
                        'item': {'type': 'agent_message',
                                 'text': 'synthetic progress %d %s' % (number, 'x' * 80)}})
                 for number in range(12000))
    parts.append(_line({'type': 'turn.completed', 'usage': USAGE}))
    return b''.join(parts)


def _claim():
    """A formal review FAIL at HEAD, as stored for the Debug head gate."""
    return {'review_kind': 'formal', 'executor_task': 'executor', 'pr': PR,
            'version': 1, 'head_sha': HEAD, 'state': 'COMPLETED',
            'updated_at': '2026-12-09T00:00:00Z',
            'review_result': {'task_id': TASK, 'head': HEAD, 'verdict': 'FAIL',
                              'review_text': 'Finding: F1 [High] synthetic.py:1 synthetic\n'}}


class _Store:
    def __init__(self):
        self.entries = []
        self.events = []

    def task_ids(self):
        return [TASK]

    def get(self, task_id):
        return {'task_id': task_id, 'run_id': 'b' * 32,
                'review_repair_claims': [{'family': FAMILY, 'pr': PR}] * 2,
                'review_dispatch_claim': [_claim()],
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


def _runner(stdout=b'', *, returncode=0, stderr=b'', report=REPORT):
    def runner(*, prompt, cwd, output_path):
        Path(output_path).write_bytes(report.encode('utf-8'))
        return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)
    return runner


class HighDebugEventStreamTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.root = self.tmp / 'repo'
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        self.poster = Mock(return_value=True)
        self.registration = SimpleNamespace(result_sha=HEAD, root=str(self.root),
                                            common_dir=str(self.root / '.git'))
        patches = (
            patch.object(high_debug, '_post_github_record', self.poster),
            patch.object(high_debug.task_store, 'default_root',
                         return_value=self.tmp / 'tasks'),
            patch.object(high_debug, '_debug_rules',
                         return_value=('RULES stub\n', 'c' * 64)),
            patch.object(high_debug.worker_dispatch, 'evaluate',
                         return_value=SimpleNamespace(allowed=True)),
            patch.object(high_debug.task_completion, 'collect_git_snapshot',
                         return_value=SimpleNamespace(head=HEAD)),
            patch.object(high_debug, '_d6_taken', return_value=False),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def _invoke(self, store, runner, observer=None):
        observe = (patch.object(high_debug, '_session_observed', side_effect=observer)
                   if observer is not None else
                   patch.object(high_debug, '_session_observed',
                                return_value=('UNKNOWN', 'UNKNOWN')))
        with observe, redirect_stdout(StringIO()):
            return high_debug.run_high_debug(
                store=store, task_id=TASK, executor_task='executor', pr_number=PR,
                family=FAMILY, failed_corrections=2, runner=runner,
                create_d6=Mock(return_value=str(self.root)), repo_root=str(self.root),
                read_registration=lambda *_args, **_kwargs: self.registration)

    def _refused(self, runner, observer=None):
        store = _Store()
        with self.assertRaises(LLMToolError) as caught:
            self._invoke(store, runner, observer)
        return caught.exception, store

    def test_large_valid_event_stream_is_not_refused_and_keeps_facts(self):
        stream = _large_valid_stream()
        self.assertGreater(len(stream), high_debug._CODEX_EVENT_STREAM_LIMIT)
        seen = []

        def observe(thread_id, sessions_dir=None, codex_home=None):
            seen.append(thread_id)
            return 'gpt-synthetic', 'high'

        store = _Store()
        self._invoke(store, _runner(stream), observer=observe)
        self.assertEqual(seen, [THREAD_ID])
        self.assertEqual(len(store.entries), 1)
        entry = store.entries[0]
        self.assertEqual(entry['status'], 'RCA_CONFIRMED')
        self.assertEqual(entry['model_observed'], 'gpt-synthetic')
        self.assertEqual(entry['effort_observed'], 'high')
        self.assertEqual(entry['usage'], USAGE_FIELDS)
        self.assertEqual(len(store.events), 1)

    def test_run_codex_streams_events_and_keeps_no_stdout(self):
        def fake_run(argv, **kwargs):
            os.write(kwargs['stdout'],
                     _line({'type': 'thread.started', 'thread_id': THREAD_ID}) +
                     _line({'type': 'turn.completed', 'usage': USAGE}))
            return subprocess.CompletedProcess(argv, 0, stdout=None, stderr=b'')

        with patch.object(high_debug, 'subprocess') as subprocess_module:
            subprocess_module.run.side_effect = fake_run
            subprocess_module.PIPE = subprocess.PIPE
            with patch.object(high_debug, '_launch_settings',
                              return_value=('gpt-synthetic', 60)), \
                 patch('llmtool.codex_direct_developer._command_path',
                       return_value='/usr/bin'), \
                 patch('llmtool.codex_direct_developer._environment',
                       return_value={}):
                result = high_debug._run_codex(
                    prompt='synthetic', cwd=str(self.root),
                    output_path=str(self.tmp / 'report.md'))

        self.assertIsNone(result.stdout)
        facts = result.high_debug_event_facts
        self.assertEqual(facts.thread(), THREAD_ID)
        self.assertEqual(facts.usage(), USAGE_FIELDS)

    def test_stalled_event_reader_is_bounded_and_unreadable(self):
        held = []
        joins = []
        original_thread = high_debug.threading.Thread

        class RecordingThread(original_thread):
            def join(self, timeout=None):
                joins.append(timeout)
                return super().join(timeout)

        def fake_run(argv, **kwargs):
            # A descendant of Codex still holds the write end of the pipe.
            held.append(os.dup(kwargs['stdout']))
            os.write(kwargs['stdout'],
                     _line({'type': 'thread.started', 'thread_id': THREAD_ID}) +
                     _line({'type': 'turn.completed', 'usage': USAGE}))
            return subprocess.CompletedProcess(argv, 0, stdout=None, stderr=b'')

        try:
            with patch.object(high_debug, 'subprocess') as subprocess_module, \
                 patch.object(high_debug.threading, 'Thread', RecordingThread), \
                 patch.object(high_debug, '_CODEX_EVENT_DRAIN_SECONDS', 0.05), \
                 patch.object(high_debug, '_launch_settings',
                              return_value=('gpt-synthetic', 60)), \
                 patch('llmtool.codex_direct_developer._command_path',
                       return_value='/usr/bin'), \
                 patch('llmtool.codex_direct_developer._environment',
                       return_value={}):
                subprocess_module.run.side_effect = fake_run
                subprocess_module.PIPE = subprocess.PIPE
                result = high_debug._run_codex(
                    prompt='synthetic', cwd=str(self.root),
                    output_path=str(self.tmp / 'report.md'))
        finally:
            for fd in held:
                os.close(fd)

        self.assertTrue(joins)
        self.assertEqual(joins[0], 0.05)
        self.assertIsNotNone(result.high_debug_event_facts.error)

    def test_stalled_reader_still_records_failure_and_usage(self):
        def runner(*, prompt, cwd, output_path):
            Path(output_path).write_bytes(REPORT.encode('utf-8'))
            facts = high_debug._CodexEventFacts()
            facts.last_usage = USAGE
            facts.error = TimeoutError('synthetic drain stall')
            result = subprocess.CompletedProcess([], 0, stdout=None, stderr=b'')
            result.high_debug_event_facts = facts
            return result

        error, store = self._refused(runner)
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_UNREADABLE))
        entry = store.entries[0]
        self.assertEqual(entry['status'], 'RUN_FAILED')
        self.assertEqual(entry['usage'], USAGE_FIELDS)

    def test_facts_keep_no_whole_stream(self):
        def chunks():
            yield _line({'type': 'thread.started', 'thread_id': THREAD_ID})
            for _number in range(20000):
                yield _line({'type': 'item.completed',
                             'item': {'type': 'agent_message', 'text': 'y' * 80}})
            yield _line({'type': 'turn.completed', 'usage': USAGE})

        facts = high_debug._codex_event_facts(chunks())

        self.assertEqual(facts.thread(), THREAD_ID)
        self.assertEqual(facts.usage(), USAGE_FIELDS)
        self.assertGreater(facts.total_bytes, high_debug._CODEX_EVENT_STREAM_LIMIT)
        self.assertEqual(facts.stats.get('skipped', 0), 0)
        for name in facts.__slots__:
            value = getattr(facts, name)
            if name == 'stats':
                self.assertLessEqual(len(value), 1)
            else:
                self.assertNotIsInstance(value, (bytes, bytearray))
                self.assertNotIsInstance(value, list)

    def test_overlong_line_is_skipped_and_its_fact_is_absent(self):
        limit = high_debug._CODEX_EVENT_LINE_LIMIT
        stream = (_line({'type': 'thread.started', 'thread_id': THREAD_ID,
                         'note': 'z' * (limit + 10)}) +
                  _line({'type': 'turn.completed', 'usage': USAGE}))
        facts = high_debug._codex_event_facts([stream])
        self.assertIsNone(facts.thread())
        self.assertEqual(facts.stats.get('skipped'), 1)
        self.assertEqual(facts.usage(), USAGE_FIELDS)

        seen = []

        def observe(thread_id, sessions_dir=None, codex_home=None):
            seen.append(thread_id)
            return 'UNKNOWN', 'UNKNOWN'

        store = _Store()
        self._invoke(store, _runner(stream), observer=observe)
        self.assertEqual(seen, [None])
        self.assertEqual(store.entries[0]['status'], 'RCA_CONFIRMED')
        self.assertEqual(store.entries[0]['usage'], USAGE_FIELDS)

        # A final overlong event without its newline is still skipped, not a
        # size refusal, even though it starts with a JSON object.
        final_line = _line({'type': 'thread.started', 'thread_id': THREAD_ID,
                            'note': 'z' * (limit + 10)})[:-1]
        facts = high_debug._codex_event_facts([final_line])
        self.assertIsNone(facts.thread())
        self.assertEqual(facts.stats.get('skipped'), 1)
        self.assertEqual(facts.usage(), 'UNKNOWN')
        store = _Store()
        self._invoke(store, _runner(final_line), observer=observe)
        self.assertEqual(store.entries[0]['status'], 'RCA_CONFIRMED')

    def test_stderr_size_refusal_keeps_stream_usage(self):
        error, store = self._refused(
            _runner(_valid_stream(), stderr=b'y' * (65536 + 1)))
        self.assertEqual(error.high_debug_code, high_debug._RUN_FAILED_CODE)
        self.assertTrue(error.high_debug_detail.startswith(
            'cause=' + high_debug.CAUSE_OUTPUT_TOO_LARGE))
        entry = store.entries[0]
        self.assertEqual(entry['status'], 'RUN_FAILED')
        self.assertEqual(entry['report'], high_debug._RUN_FAILED_CODE + ' cause=' +
                         high_debug.CAUSE_OUTPUT_TOO_LARGE)
        self.assertEqual(entry['usage'], USAGE_FIELDS)

    def test_failed_stream_is_classified_from_error_events(self):
        cases = (
            ('HIGH_DEBUG_AUTH_FAILED',
             {'type': 'turn.failed', 'error': {'message': '401 synthetic unauthorized'}}),
            ('HIGH_DEBUG_QUOTA_EXHAUSTED',
             {'type': 'error', 'message': 'synthetic usage limit reached'}),
            ('HIGH_DEBUG_AUTH_FAILED',
             {'type': 'error', 'message': 'synthetic not logged in; usage limit reached'}),
            (high_debug._RUN_FAILED_CODE,
             {'type': 'error', 'message': 'synthetic stream disconnected'}),
        )
        for expected, event in cases:
            with self.subTest(expected=expected):
                stream = (_line({'type': 'thread.started', 'thread_id': THREAD_ID}) +
                          _line(event))
                error, store = self._refused(_runner(stream, returncode=1))
                self.assertEqual(error.high_debug_code, expected)
                if expected == high_debug._RUN_FAILED_CODE:
                    self.assertEqual(store.entries[0]['report'], expected + ' cause=' +
                                     high_debug.CAUSE_EXIT_FAILED)
                else:
                    self.assertEqual(store.entries[0]['report'], expected)


if __name__ == '__main__':
    unittest.main()
