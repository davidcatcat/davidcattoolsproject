"""#5086 Session wake usage from synthetic Claude Code transcripts.

Every transcript is made up and written to a temporary directory. No message
text, path, session id or account value may reach the output. No credential-
shaped value appears (Owner #763 A).
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, Path(__file__).resolve().parent, ROOT / 'scripts'):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from llmtool import pm_session_usage  # noqa: E402
import session_wake_usage as swu  # noqa: E402

CONTENT = 'synthetic message text must never appear in output'
SESSION_ID = 'synthetic-session-identifier-5086'
ACCOUNT = 'synthetic-account-5086'
WINDOW_START = '2026-01-05T10:00:00Z'
WINDOW_END = '2026-01-05T11:00:00Z'
KINDS = swu.KINDS


def _common(**values):
    entry = {
        'sessionId': SESSION_ID,
        'cwd': '/synthetic/private/workspace',
        'account': ACCOUNT,
    }
    entry.update(values)
    return entry


def _wake(text, timestamp):
    return json.dumps(_common(
        type='user', timestamp=timestamp,
        message={'role': 'user', 'content': text}))


def _tool_result(timestamp):
    return json.dumps(_common(
        type='user', timestamp=timestamp,
        message={'role': 'user', 'content': [{
            'type': 'tool_result', 'tool_use_id': 'synthetic-tool-1',
            'content': CONTENT,
        }]}))


def _answer(timestamp, message_id, *, input_tokens=0, output_tokens=0,
            cache_creation=0, cache_read=0, text=CONTENT):
    message = {
        'id': message_id,
        'role': 'assistant',
        'model': 'synthetic-model-5086',
        'content': [{'type': 'text', 'text': text}],
        'usage': {
            'input_tokens': input_tokens,
            'output_tokens': output_tokens,
            'cache_creation_input_tokens': cache_creation,
            'cache_read_input_tokens': cache_read,
        },
    }
    return json.dumps(_common(
        type='assistant', timestamp=timestamp, message=message))


def _expected(wakes=0, answers=0, input_tokens=0, output_tokens=0,
              cache_creation=0, cache_read=0):
    return {
        'wakes': wakes,
        'answers': answers,
        'input_tokens': input_tokens,
        'output_tokens': output_tokens,
        'cache_creation_input_tokens': cache_creation,
        'cache_read_input_tokens': cache_read,
    }


def _expected_answers(answers=0, input_tokens=0, output_tokens=0,
                      cache_creation=0, cache_read=0):
    return {
        'answers': answers,
        'input_tokens': input_tokens,
        'output_tokens': output_tokens,
        'cache_creation_input_tokens': cache_creation,
        'cache_read_input_tokens': cache_read,
    }


class SessionWakeUsageTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def transcript(self, name, lines):
        path = Path(self._tmp.name) / name
        data = b'\n'.join(
            line if isinstance(line, bytes) else line.encode('utf-8')
            for line in lines) + b'\n'
        path.write_bytes(data)
        return path

    def run_main(self, argv):
        stdout, stderr = [], []
        code = swu.main(argv, stdout=_Writer(stdout), stderr=_Writer(stderr))
        return code, ''.join(stdout), ''.join(stderr)

    def test_each_wake_kind_keeps_wakes_answers_and_token_sums_apart(self):
        path = self.transcript('session.jsonl', [
            _wake('PM SWEEP (schedule: synthetic check',
                  '2026-01-05T10:00:00Z'),
            _answer('2026-01-05T10:00:01Z', 'msg-1', input_tokens=10,
                    output_tokens=1, cache_creation=2, cache_read=3),
            _answer('2026-01-05T10:00:02Z', 'msg-2', input_tokens=20,
                    output_tokens=2, cache_creation=4, cache_read=6),
            _wake('Another Claude session sent a message: synthetic handoff',
                  '2026-01-05T10:01:00Z'),
            _answer('2026-01-05T10:01:01Z', 'msg-3', input_tokens=5,
                    output_tokens=3, cache_read=1),
            _wake('<task-notification> synthetic background task ended',
                  '2026-01-05T10:02:00Z'),
            _answer('2026-01-05T10:02:01Z', 'msg-4', input_tokens=30,
                    output_tokens=4, cache_creation=1, cache_read=2),
            _wake('This session is being continued from a previous '
                  'conversation that ran out of context',
                  '2026-01-05T10:03:00Z'),
            _answer('2026-01-05T10:03:01Z', 'msg-5', input_tokens=40,
                    output_tokens=5),
            _wake('Please inspect the synthetic report',
                  '2026-01-05T10:04:00Z'),
            _answer('2026-01-05T11:00:00Z', 'msg-6', input_tokens=7,
                    output_tokens=6, cache_creation=1, cache_read=2),
            _answer('2026-01-05T11:00:01Z', 'msg-outside', input_tokens=99,
                    output_tokens=99),
        ])
        report = swu.summarize_file(
            path, swu.parse_window_time(WINDOW_START),
            swu.parse_window_time(WINDOW_END))
        self.assertEqual(report['kinds'], {
            swu.SCHEDULED_SWEEP: _expected(
                1, 2, 30, 3, 6, 9),
            swu.OTHER_SESSION: _expected(
                1, 1, 5, 3, 0, 1),
            swu.BACKGROUND_TASK_ENDED: _expected(
                1, 1, 30, 4, 1, 2),
            swu.CONTEXT_SUMMARISED: _expected(
                1, 1, 40, 5, 0, 0),
            swu.OTHER: _expected(
                1, 1, 7, 6, 1, 2),
        })
        self.assertEqual(report['before_first_wake'], _expected_answers())
        self.assertEqual(report['context_size_median'], 22.5)
        self.assertEqual(report['context_size_max'], 40)
        self.assertEqual(report['skipped_lines'], 0)
        self.assertEqual(report['untimed_lines'], 0)
        self.assertEqual(report['entries_outside_window'], 1)

    def test_only_real_beginnings_choose_a_kind_even_behind_a_reminder(self):
        reminder = ('  <system-reminder synthetic="yes">\n'
                    'synthetic reminder body\n</system-reminder>\n\n')
        cases = (
            ('PM SWEEP (schedule synthetic', swu.SCHEDULED_SWEEP),
            ('Another Claude session sent a message: synthetic',
             swu.OTHER_SESSION),
            ('<task-notification> synthetic', swu.BACKGROUND_TASK_ENDED),
            ('This session is being continued from a previous conversation '
             'synthetic', swu.CONTEXT_SUMMARISED),
            ('Please note PM SWEEP (schedule appears later', swu.OTHER),
            ('Please note Another Claude session sent a message: later',
             swu.OTHER),
            ('Please note <task-notification> later', swu.OTHER),
            ('Please note This session is being continued from a previous '
             'conversation later', swu.OTHER),
            ('Scheduled sweep: guessed variant', swu.OTHER),
            ('Message from another session: guessed variant', swu.OTHER),
            ('A notice that a background task ended', swu.OTHER),
        )
        for text, kind in cases:
            with self.subTest(text=text):
                self.assertEqual(swu.classify_wake(text), kind)
                self.assertEqual(swu.classify_wake(reminder + text), kind)
        self.assertIsNone(swu.classify_wake('   '))
        self.assertIsNone(swu.classify_wake(
            ' <system-reminder synthetic="yes">only reminder'
            '</system-reminder> '))

    def test_reminder_only_entry_is_no_wake_and_answers_before_first_wake_are_bucketed(self):
        reminder = ('<system-reminder synthetic="yes">synthetic reminder'
                    '</system-reminder>')
        path = self.transcript('session.jsonl', [
            _wake(reminder, '2026-01-05T10:00:00Z'),
            _answer('2026-01-05T10:00:01Z', 'msg-before',
                    input_tokens=1, output_tokens=2, cache_creation=3,
                    cache_read=4),
            _wake('  ' + reminder + '\nPM SWEEP (schedule synthetic',
                  '2026-01-05T10:01:00Z'),
            _answer('2026-01-05T10:01:01Z', 'msg-one',
                    input_tokens=5, output_tokens=6),
            _wake(reminder + ' ' + reminder, '2026-01-05T10:02:00Z'),
            _answer('2026-01-05T10:02:01Z', 'msg-two',
                    input_tokens=7, output_tokens=8),
        ])
        report = swu.summarize_file(
            path, swu.parse_window_time(WINDOW_START),
            swu.parse_window_time(WINDOW_END))
        self.assertEqual(report['kinds'][swu.SCHEDULED_SWEEP],
                         _expected(1, 2, 12, 14))
        self.assertEqual(report['before_first_wake'],
                         _expected_answers(1, 1, 2, 3, 4))
        for kind in KINDS:
            if kind != swu.SCHEDULED_SWEEP:
                self.assertEqual(report['kinds'][kind], _expected())

    def test_before_first_wake_and_kind_sums_match_pm_window_usage(self):
        path = self.transcript('session.jsonl', [
            _answer('2026-01-05T10:00:00Z', 'msg-before', input_tokens=1,
                    output_tokens=2, cache_creation=3, cache_read=4),
            _answer('2026-01-05T10:00:01Z', 'msg-before', input_tokens=90,
                    output_tokens=90),
            _wake('PM SWEEP (schedule synthetic', '2026-01-05T10:01:00Z'),
            _answer('2026-01-05T10:01:01Z', 'msg-sweep', input_tokens=5,
                    output_tokens=6, cache_creation=7, cache_read=8),
            _wake('Please inspect the synthetic report',
                  '2026-01-05T10:02:00Z'),
            _answer('2026-01-05T10:02:01Z', 'msg-other', input_tokens=9,
                    output_tokens=10),
            _answer('2026-01-05T11:00:01Z', 'msg-outside', input_tokens=99,
                    output_tokens=99),
        ])
        start = swu.parse_window_time(WINDOW_START)
        end = swu.parse_window_time(WINDOW_END)
        report = swu.summarize_file(path, start, end)
        self.assertEqual(report['before_first_wake'],
                         _expected_answers(1, 1, 2, 3, 4))
        with open(path, 'rb') as handle:
            window = pm_session_usage.summarize_window_usage(
                handle, start, end)
        for field in pm_session_usage.USAGE_FIELDS:
            total = report['before_first_wake'][field] + sum(
                bucket[field] for bucket in report['kinds'].values())
            expected = sum(model.get(field, 0)
                           for model in window['models'].values())
            self.assertEqual(total, expected, field)
        answers = report['before_first_wake']['answers'] + sum(
            bucket['answers'] for bucket in report['kinds'].values())
        self.assertEqual(answers, window['entries_counted'])

    def test_duplicate_message_ids_and_tool_results_do_not_add_answers(self):
        path = self.transcript('session.jsonl', [
            _wake('Another Claude session sent a message: synthetic',
                  '2026-01-05T10:00:00Z'),
            _answer('2026-01-05T10:00:01Z', 'msg-dup', input_tokens=10,
                    output_tokens=1, cache_creation=2, cache_read=3),
            _answer('2026-01-05T10:00:02Z', 'msg-dup', input_tokens=99,
                    output_tokens=99, cache_creation=99, cache_read=99),
            _tool_result('2026-01-05T10:01:00Z'),
            _answer('2026-01-05T10:01:01Z', 'msg-unique', input_tokens=20,
                    output_tokens=2, cache_creation=3, cache_read=4),
            _wake('PM SWEEP (schedule next synthetic check',
                  '2026-01-05T10:02:00Z'),
            _answer('2026-01-05T10:02:01Z', 'msg-dup', input_tokens=50,
                    output_tokens=5),
        ])
        report = swu.summarize_file(
            path, swu.parse_window_time(WINDOW_START),
            swu.parse_window_time(WINDOW_END))
        self.assertEqual(report['kinds'][swu.OTHER_SESSION],
                         _expected(1, 2, 30, 3, 5, 7))
        self.assertEqual(report['kinds'][swu.SCHEDULED_SWEEP],
                         _expected(1, 0, 0, 0, 0, 0))
        self.assertEqual(report['context_size_median'], 21)
        self.assertEqual(report['context_size_max'], 27)

    def test_window_borders_are_inclusive_and_keep_prior_wake_attribution(self):
        path = self.transcript('session.jsonl', [
            _wake('PM SWEEP (schedule starts just before the window',
                  '2026-01-05T09:59:59Z'),
            _answer('2026-01-05T10:00:00Z', 'msg-at-start',
                    input_tokens=3, output_tokens=1),
            _wake('Another Claude session sent a message: synthetic border check',
                  '2026-01-05T10:10:00Z'),
            _answer('2026-01-05T10:10:00Z', 'msg-at-end',
                    input_tokens=4, output_tokens=2),
            _answer('2026-01-05T10:10:01Z', 'msg-after-end',
                    input_tokens=8, output_tokens=8),
            _wake('PM SWEEP (schedule after the window',
                  '2026-01-05T10:20:00Z'),
        ])
        report = swu.summarize_file(
            path, swu.parse_window_time('2026-01-05T10:00:00Z'),
            swu.parse_window_time('2026-01-05T10:10:00Z'))
        self.assertEqual(report['kinds'][swu.SCHEDULED_SWEEP],
                         _expected(0, 1, 3, 1))
        self.assertEqual(report['kinds'][swu.OTHER_SESSION],
                         _expected(1, 1, 4, 2))
        self.assertEqual(report['entries_outside_window'], 1)
        self.assertEqual(report['context_size_median'], 3.5)
        self.assertEqual(report['context_size_max'], 4)
        self.assertEqual(
            'Another Claude session sent a message: synthetic border check'
            in json.dumps(report), False)

    def test_unreadable_and_untimed_lines_are_counted_and_shown(self):
        path = self.transcript('session.jsonl', [
            _wake('Please inspect the synthetic report',
                  '2026-01-05T10:00:00Z'),
            b'\xff\xfe',
            '{not json',
            json.dumps([1, 2]),
            _answer(None, 'msg-no-time', input_tokens=90, output_tokens=90),
            _wake('PM SWEEP (schedule no timestamp', None),
            _answer('2026-01-05T10:00:01Z', 'msg-timed',
                    input_tokens=2, output_tokens=1),
        ])
        report = swu.summarize_file(
            path, swu.parse_window_time(WINDOW_START),
            swu.parse_window_time(WINDOW_END))
        self.assertEqual(report['skipped_lines'], 3)
        self.assertEqual(report['untimed_lines'], 2)
        self.assertEqual(report['kinds'][swu.OTHER],
                         _expected(1, 1, 2, 1))
        self.assertEqual(report['kinds'][swu.SCHEDULED_SWEEP],
                         _expected(0, 0, 0, 0, 0, 0))

    def test_cli_prints_one_object_per_file_in_order_without_names(self):
        first = self.transcript('private-session-one.jsonl', [
            _wake('Please inspect the synthetic report',
                  '2026-01-05T10:00:00Z'),
            _answer('2026-01-05T10:00:01Z', 'msg-1'),
        ])
        second = self.transcript('private-session-two.jsonl', [
            _wake('PM SWEEP (schedule first', '2026-01-05T10:01:00Z'),
            _wake('PM SWEEP (schedule second', '2026-01-05T10:02:00Z'),
        ])
        code, out, err = self.run_main([
            '--start', WINDOW_START, '--end', WINDOW_END,
            str(first), str(second),
        ])
        self.assertEqual(code, 0)
        self.assertEqual(err, '')
        lines = out.splitlines()
        self.assertEqual(len(lines), 2)
        reports = [json.loads(line) for line in lines]
        self.assertEqual(reports[0]['kinds'][swu.OTHER]['wakes'], 1)
        self.assertEqual(reports[0]['kinds'][swu.SCHEDULED_SWEEP]['wakes'], 0)
        self.assertEqual(reports[1]['kinds'][swu.SCHEDULED_SWEEP]['wakes'], 2)
        self.assertEqual(reports[1]['kinds'][swu.OTHER]['wakes'], 0)
        for path in (first, second):
            self.assertNotIn(str(path), out)
            self.assertNotIn(path.name, out)

    def test_no_message_text_path_session_id_or_account_reaches_output(self):
        text = 'PRIVATE_SYNTHETIC_BODY_5086'
        path = self.transcript(SESSION_ID + '.jsonl', [
            _wake(text, '2026-01-05T10:00:00Z'),
            _answer('2026-01-05T10:00:01Z', 'msg-private',
                    input_tokens=4, output_tokens=2, text=text),
        ])
        code, out, err = self.run_main([
            '--start', WINDOW_START, '--end', WINDOW_END, str(path),
        ])
        self.assertEqual(code, 0)
        self.assertEqual(err, '')
        report = json.loads(out)
        allowed_strings = {swu.SCHEMA, *KINDS}
        for value in _walk_strings(report):
            self.assertIn(value, allowed_strings)
        for forbidden in (text, str(path), path.name, SESSION_ID, ACCOUNT,
                          '/synthetic/private/workspace'):
            self.assertNotIn(forbidden, out)
            self.assertNotIn(forbidden, err)

    def test_refusals_exit_2_with_one_fixed_code_and_no_input_details(self):
        good = self.transcript(SESSION_ID + '.jsonl', [
            _wake('Please inspect the synthetic report',
                  '2026-01-05T10:00:00Z'),
        ])
        missing = Path(self._tmp.name) / 'missing-session.jsonl'
        cases = (
            ['--start', WINDOW_START, '--end', WINDOW_END, str(missing)],
            ['--start', WINDOW_START, '--end', WINDOW_END, self._tmp.name],
            ['--start', 'not-a-time', '--end', WINDOW_END, str(good)],
            ['--start', WINDOW_END, '--end', WINDOW_START, str(good)],
            ['--start', WINDOW_START, '--end', WINDOW_START, str(good)],
            ['--start', WINDOW_START, '--end', WINDOW_END],
            ['--start', WINDOW_START, '--end', WINDOW_END, '--bad-flag'],
        )
        for argv in cases:
            with self.subTest(argv=argv):
                code, out, err = self.run_main(argv)
                self.assertEqual(code, 2)
                self.assertEqual(out, '')
                self.assertEqual(err, swu.REFUSAL + '\n')
                for value in (str(missing), missing.name, str(good), good.name,
                              SESSION_ID):
                    self.assertNotIn(value, out + err)

    def test_window_time_uses_pm_session_usage_time_rules(self):
        self.assertEqual(
            swu.parse_window_time('2026-01-05T10:00:00.123456789Z'),
            swu.parse_window_time('2026-01-05T10:00:00.123456Z'))
        self.assertIsNone(swu.parse_window_time('2026-01-05T10:00:00+00:00'))
        self.assertEqual(
            pm_session_usage.entry_time('2026-01-05T10:00:00Z'),
            swu.parse_window_time('2026-01-05T10:00:00Z'))


class _Writer:
    def __init__(self, chunks):
        self._chunks = chunks

    def write(self, value):
        self._chunks.append(value)
        return len(value)

    def flush(self):
        pass


def _walk_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_strings(item)


if __name__ == '__main__':
    unittest.main()
