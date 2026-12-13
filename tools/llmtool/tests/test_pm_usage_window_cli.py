"""#1019 C2: read-only PM session usage for one UTC window.

Every fixture is synthetic: Task records live in an in-memory read-only fake
store and transcripts are synthetic JSONL files in a temporary directory. No
credential-shaped value appears (Owner #763 A).
"""

from __future__ import annotations

import copy
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from llmtool import pm_usage_window_cli as cli  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402

CONTENT = 'synthetic message text must never reach the report'
ACCOUNT = 'synthetic-pm-account'
START = '2026-12-09T10:00:00Z'
END = '2026-12-09T11:00:00Z'
S1 = 'pm-11111111-1111-4111-8111-111111111111'
S2 = 'pm-22222222-2222-4222-8222-222222222222'
S3 = 'pm-33333333-3333-4333-8333-333333333333'
S4 = 'pm-44444444-4444-4444-8444-444444444444'
S5 = 'pm-55555555-5555-4555-8555-555555555555'
ZERO = {'input_tokens': 0, 'output_tokens': 0,
        'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 0}


def _usage(input_tokens=0, output_tokens=0, cache_creation=0, cache_read=0):
    return {'input_tokens': input_tokens, 'output_tokens': output_tokens,
            'cache_creation_input_tokens': cache_creation,
            'cache_read_input_tokens': cache_read}


def _entry(model, when, *, message_id=None, **usage):
    """One synthetic assistant transcript line timed ``when``."""
    message = {'role': 'assistant', 'model': model,
               'content': [{'type': 'text', 'text': CONTENT}],
               'usage': _usage(**usage)}
    if message_id is not None:
        message['id'] = message_id
    return json.dumps({'type': 'assistant', 'timestamp': when,
                       'message': message})


def _user(when):
    return json.dumps({'type': 'user', 'timestamp': when,
                       'message': {'role': 'user', 'content': CONTENT}})


def _task(task_id, session, created, updated, *, adoptions=None,
          runtime='claude-code'):
    record = {'task_id': task_id, 'pm_session_id': session,
              'created_at': created, 'updated_at': updated,
              'pm_provenance': {'pm_runtime': runtime}}
    if adoptions is not None:
        record['pm_session_adoptions'] = adoptions
    return record


def _adoption(old, new, at):
    return {'old_session_key': old, 'new_session_key': new, 'at': at,
            'old_runtime': 'claude-code', 'new_runtime': 'claude-code',
            'new_account': ACCOUNT, 'liveness': ['PROCESS_CLEAN']}


class ReadOnlyFakeStore:
    """Offers only the two TaskStore reads; any other attribute fails loudly."""

    def __init__(self, records):
        self._records = {record['task_id']: copy.deepcopy(record)
                         for record in records}
        self.original = copy.deepcopy(self._records)
        self.calls = []

    def task_ids(self):
        self.calls.append('task_ids')
        return sorted(self._records)

    def get(self, task_id):
        self.calls.append('get')
        return copy.deepcopy(self._records[task_id])

    def __getattr__(self, name):
        raise AssertionError('store attribute used: ' + name)


class WindowCliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.config_dir = self.tmp / 'claude-config'
        self.project = self.config_dir / 'projects' / '-synthetic-project'
        self.project.mkdir(parents=True)

    def transcript(self, session, lines, project=None):
        path = (project or self.project) / (session[3:] + '.jsonl')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        return path

    def run_cli(self, records, argv=None, *, config_dir=None):
        store = ReadOnlyFakeStore(records)
        stdout, stderr = io.StringIO(), io.StringIO()
        code = cli.main(['--start', START, '--end', END] if argv is None else argv,
                        store=store,
                        config_dir=str(config_dir or self.config_dir),
                        stdout=stdout, stderr=stderr)
        return code, stdout.getvalue(), stderr.getvalue(), store

    def report(self, records, **kwargs):
        code, out, err, store = self.run_cli(records, **kwargs)
        self.assertEqual((code, err), (0, ''))
        return json.loads(out), out, store

    def rows(self, report):
        return {row['pm_session_id']: row for row in report['sessions']}

    # -- A1: per-session, per-model totals inside the window only --------

    def test_two_sessions_get_window_totals_per_model(self):
        self.transcript(S1, [
            _entry('model-a', '2026-12-09T09:59:59.900Z', input_tokens=1000),
            _entry('model-a', '2026-12-09T10:00:00Z', input_tokens=4,
                   output_tokens=1),
            _entry('model-a', '2026-12-09T10:15:00.000Z', message_id='msg-s1-1',
                   input_tokens=10, output_tokens=5, cache_creation=2,
                   cache_read=3),
            _entry('model-a', '2026-12-09T10:15:00.100Z', message_id='msg-s1-1',
                   input_tokens=10, output_tokens=5, cache_creation=2,
                   cache_read=3),
            _user('2026-12-09T10:20:00Z'),
            _entry('model-b', '2026-12-09T10:59:59.500Z', input_tokens=20,
                   output_tokens=7),
            _entry('model-a', '2026-12-09T11:00:00Z', input_tokens=1),
            _entry('model-a', '2026-12-09T11:00:00.500Z', input_tokens=500),
        ])
        self.transcript(S2, [
            _entry('model-a', '2026-12-09T10:30:00Z', input_tokens=100,
                   output_tokens=50, cache_read=25),
            _entry('model-a', '2026-12-09T12:00:00Z', input_tokens=9),
        ])
        self.transcript(S3, [
            _entry('model-a', '2026-12-09T10:30:00Z', input_tokens=7000),
        ])
        report, _out, _store = self.report([
            _task('task-one', S1, '2026-12-09T09:00:00Z', '2026-12-09T12:00:00Z'),
            _task('task-two', S2, '2026-12-09T10:30:00Z', '2026-12-09T10:45:00Z'),
            # Acted only after, or only before, the window: not reported.
            _task('task-three', S3, '2026-12-09T12:00:00Z', '2026-12-09T13:00:00Z'),
            _task('task-four', S4, '2026-12-09T08:00:00Z', '2026-12-09T09:00:00Z'),
        ])
        self.assertEqual(report['schema'], 'llmtool.pm_usage_window.v1')
        self.assertEqual(report['window'], {'start': START, 'end': END})
        self.assertEqual(report['tasks_scanned'], 4)
        self.assertEqual(report['config_source'], 'argument')
        self.assertEqual(
            (report['session_count'], report['sessions_counted'],
             report['sessions_unknown']), (2, 2, 0))
        rows = self.rows(report)
        self.assertEqual(set(rows), {S1, S2})
        self.assertEqual(rows[S1], {
            'pm_session_id': S1, 'status': 'COUNTED',
            'models': {
                'model-a': {'input_tokens': 15, 'output_tokens': 6,
                            'cache_creation_input_tokens': 2,
                            'cache_read_input_tokens': 3},
                'model-b': {'input_tokens': 20, 'output_tokens': 7,
                            'cache_creation_input_tokens': 0,
                            'cache_read_input_tokens': 0},
            },
            'entries_counted': 4, 'entries_outside_window': 2,
            'untimed_lines': 0, 'skipped_lines': 0,
        })
        self.assertEqual(rows[S2], {
            'pm_session_id': S2, 'status': 'COUNTED',
            'models': {'model-a': {'input_tokens': 100, 'output_tokens': 50,
                                   'cache_creation_input_tokens': 0,
                                   'cache_read_input_tokens': 25}},
            'entries_counted': 1, 'entries_outside_window': 1,
            'untimed_lines': 0, 'skipped_lines': 0,
        })
        self.assertEqual(report['totals'], {'models': {
            'model-a': {'input_tokens': 115, 'output_tokens': 56,
                        'cache_creation_input_tokens': 2,
                        'cache_read_input_tokens': 28},
            'model-b': {'input_tokens': 20, 'output_tokens': 7,
                        'cache_creation_input_tokens': 0,
                        'cache_read_input_tokens': 0},
        }})

    def test_untimed_usage_entry_is_counted_apart_and_never_summed(self):
        self.transcript(S1, [
            json.dumps({'type': 'assistant', 'message': {
                'model': 'model-a', 'usage': _usage(input_tokens=50)}}),
            _entry('model-a', '2026-12-09 10:10:00', input_tokens=60),
            _entry('model-a', '2026-12-09T10:10:00Z', input_tokens=3),
        ])
        report, _out, _store = self.report([
            _task('task-one', S1, START, END)])
        row = self.rows(report)[S1]
        self.assertEqual(row['untimed_lines'], 2)
        self.assertEqual(row['entries_counted'], 1)
        self.assertEqual(row['models'], {'model-a': dict(ZERO, input_tokens=3)})

    def test_repeat_of_a_message_first_seen_before_the_window_is_not_counted(self):
        self.transcript(S1, [
            _entry('model-a', '2026-12-09T09:59:59Z', message_id='msg-edge',
                   input_tokens=8),
            _entry('model-a', '2026-12-09T10:00:01Z', message_id='msg-edge',
                   input_tokens=8),
        ])
        report, _out, _store = self.report([
            _task('task-one', S1, START, END)])
        row = self.rows(report)[S1]
        self.assertEqual(row['models'], {})
        self.assertEqual((row['entries_counted'], row['entries_outside_window']),
                         (0, 1))

    # -- Named extra configuration directories ---------------------------

    def test_named_extra_directory_is_searched(self):
        extra = self.tmp / 'second-config'
        self.transcript(S1, [
            _entry('model-a', '2026-12-09T10:10:00Z', input_tokens=4),
        ], project=extra / 'projects' / '-extra-project')
        report, out, _store = self.report(
            [_task('task-one', S1, START, END)],
            argv=['--start', START, '--end', END, '--config-dir', str(extra)])
        self.assertEqual(report['config_source'], 'argument')
        self.assertEqual(self.rows(report)[S1]['models'],
                         {'model-a': dict(ZERO, input_tokens=4)})
        self.assertNotIn(str(extra), out)

    def test_transcript_found_in_two_named_directories_is_ambiguous(self):
        line = _entry('model-a', '2026-12-09T10:10:00Z', input_tokens=1)
        self.transcript(S1, [line])
        extra = self.tmp / 'second-config'
        self.transcript(S1, [line], project=extra / 'projects' / '-extra-project')
        report, _out, _store = self.report(
            [_task('task-one', S1, START, END)],
            argv=['--start', START, '--end', END, '--config-dir', str(extra)])
        self.assertEqual(report['session_count'], 1)
        self.assertUnknown(report, S1, cli.TRANSCRIPT_AMBIGUOUS)

    def test_named_directory_is_found_when_the_role_lookup_fails(self):
        extra = self.tmp / 'second-config'
        self.transcript(S1, [
            _entry('model-a', '2026-12-09T10:10:00Z', input_tokens=6),
        ], project=extra / 'projects' / '-extra-project')
        store = ReadOnlyFakeStore([_task('task-one', S1, START, END)])
        stdout, stderr = io.StringIO(), io.StringIO()
        failure = LLMToolError('synthetic role configuration failure')
        with mock.patch('llmtool.role_config.resolve_role', side_effect=failure):
            code = cli.main(['--start', START, '--end', END,
                             '--config-dir', str(extra)],
                            store=store, environ={},
                            stdout=stdout, stderr=stderr)
        self.assertEqual((code, stderr.getvalue()), (0, ''))
        report = json.loads(stdout.getvalue())
        self.assertEqual(report['config_source'], 'argument')
        row = self.rows(report)[S1]
        self.assertEqual(row['status'], 'COUNTED')
        self.assertEqual(row['models'], {'model-a': dict(ZERO, input_tokens=6)})

    # -- A2: each UNKNOWN reason has its own fixed code and no totals -----

    def assertUnknown(self, report, session, reason):
        row = self.rows(report)[session]
        self.assertEqual(row, {'pm_session_id': session, 'status': 'UNKNOWN',
                               'reason': reason})
        self.assertIn(reason, cli.REASONS)

    def test_session_without_transcript_is_unknown(self):
        report, _out, _store = self.report([_task('task-one', S1, START, END)])
        self.assertUnknown(report, S1, cli.TRANSCRIPT_NOT_FOUND)
        self.assertEqual(report['sessions_unknown'], 1)
        self.assertEqual(report['totals'], {'models': {}})

    def test_config_dir_without_projects_is_not_found(self):
        empty = self.tmp / 'empty-config'
        empty.mkdir()
        report, _out, _store = self.report([_task('task-one', S1, START, END)],
                                           config_dir=empty)
        self.assertUnknown(report, S1, cli.TRANSCRIPT_NOT_FOUND)

    def test_session_with_two_transcripts_is_unknown(self):
        line = _entry('model-a', '2026-12-09T10:10:00Z', input_tokens=1)
        self.transcript(S1, [line])
        self.transcript(S1, [line],
                        project=self.config_dir / 'projects' / '-other-project')
        report, _out, _store = self.report([_task('task-one', S1, START, END)])
        self.assertUnknown(report, S1, cli.TRANSCRIPT_AMBIGUOUS)

    def test_symlinked_transcript_is_unknown(self):
        target = self.tmp / 'elsewhere.jsonl'
        target.write_text(_entry('model-a', '2026-12-09T10:10:00Z',
                                 input_tokens=1) + '\n', encoding='utf-8')
        os.symlink(str(target), str(self.project / (S1[3:] + '.jsonl')))
        report, _out, _store = self.report([_task('task-one', S1, START, END)])
        self.assertUnknown(report, S1, cli.TRANSCRIPT_LINK)

    def test_hard_linked_transcript_is_unknown(self):
        path = self.transcript(S1, [_entry('model-a', '2026-12-09T10:10:00Z',
                                           input_tokens=1)])
        os.link(str(path), str(self.tmp / 'second-name.jsonl'))
        report, _out, _store = self.report([_task('task-one', S1, START, END)])
        self.assertUnknown(report, S1, cli.TRANSCRIPT_LINK)

    def test_transcript_over_the_old_bound_is_counted(self):
        line = _entry('model-a', '2026-12-09T10:10:00Z', input_tokens=1)
        self.transcript(S1, [line, line])
        # The old bound no longer refuses; it only shows the file is larger.
        with mock.patch.object(cli, 'MAX_TRANSCRIPT_BYTES', 1):
            report, _out, _store = self.report([_task('task-one', S1, START, END)])
        row = self.rows(report)[S1]
        self.assertEqual(row['status'], 'COUNTED')
        self.assertEqual(row['models'], {'model-a': dict(ZERO, input_tokens=2)})
        self.assertEqual(row['entries_counted'], 2)

    def test_read_transcript_yields_lines_one_at_a_time(self):
        self.transcript(S1, [
            _entry('model-a', '2026-12-09T10:10:00Z', input_tokens=1),
            _entry('model-a', '2026-12-09T10:11:00Z', input_tokens=2),
        ])
        located, reason = cli.locate_transcript(str(self.config_dir), S1[3:])
        self.assertIsNone(reason)
        lines, reason = cli.read_transcript(*located)
        self.assertIsNone(reason)
        self.assertNotIsInstance(lines, (bytes, list, tuple))
        try:
            self.assertEqual(len(list(lines)), 2)
        finally:
            lines.close()

    def test_transcript_changed_since_locate_is_unknown(self):
        path = self.transcript(S1, [
            _entry('model-a', '2026-12-09T10:10:00Z', input_tokens=1),
        ])
        info = os.lstat(path)
        replacement = os.stat_result((
            stat.S_IFREG | 0o600, info.st_ino + 1, info.st_dev, 1,
            info.st_uid, info.st_gid, info.st_size, info.st_atime,
            info.st_mtime, info.st_ctime))
        with mock.patch.object(cli.os, 'fstat', return_value=replacement):
            lines, reason = cli.read_transcript(str(path), info)
        self.assertIsNone(lines)
        self.assertEqual(reason, cli.TRANSCRIPT_CHANGED)

    def test_directory_in_place_of_transcript_is_unknown(self):
        (self.project / (S1[3:] + '.jsonl')).mkdir()
        report, _out, _store = self.report([_task('task-one', S1, START, END)])
        self.assertUnknown(report, S1, cli.TRANSCRIPT_NOT_REGULAR)

    def test_codex_session_and_non_native_id_are_unknown(self):
        report, _out, _store = self.report([
            _task('task-one', S1, START, END, runtime='codex'),
            _task('task-two', 'pm-synthetic-label', START, END),
        ])
        self.assertUnknown(report, S1, cli.PM_RUNTIME_NOT_CLAUDE)
        self.assertUnknown(report, 'pm-synthetic-label', cli.SESSION_ID_NOT_NATIVE)

    def test_role_config_failure_never_falls_back_to_another_directory(self):
        failure = LLMToolError('synthetic role configuration failure')
        store = ReadOnlyFakeStore([_task('task-one', S1, START, END)])
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch('llmtool.role_config.resolve_role', side_effect=failure):
            code = cli.main(['--start', START, '--end', END], store=store,
                            environ={}, stdout=stdout, stderr=stderr)
        self.assertEqual((code, stderr.getvalue()), (0, ''))
        report = json.loads(stdout.getvalue())
        self.assertEqual(report['config_source'], 'unavailable')
        self.assertUnknown(report, S1, cli.PM_CONFIG_DIR_UNAVAILABLE)

    # -- A3: a session seen only in an adoption inside the window ---------

    def test_session_only_in_an_adoption_inside_the_window_is_included(self):
        self.transcript(S5, [
            _entry('model-a', '2026-12-09T10:05:00Z', input_tokens=6),
        ])
        self.transcript(S1, [
            _entry('model-a', '2026-12-09T10:40:00Z', input_tokens=2),
        ])
        report, _out, _store = self.report([
            _task('task-one', S1, '2026-12-09T08:00:00Z', '2026-12-09T12:00:00Z',
                  adoptions=[_adoption(S5, S1, '2026-12-09T10:30:00Z')]),
        ])
        rows = self.rows(report)
        self.assertEqual(set(rows), {S1, S5})
        self.assertEqual(rows[S5]['models'], {'model-a': dict(ZERO, input_tokens=6)})
        self.assertEqual(rows[S1]['models'], {'model-a': dict(ZERO, input_tokens=2)})

    def test_session_adopted_away_before_the_window_is_not_included(self):
        report, _out, _store = self.report([
            _task('task-one', S1, '2026-12-09T08:00:00Z', '2026-12-09T12:00:00Z',
                  adoptions=[_adoption(S5, S1, '2026-12-09T09:00:00Z')]),
        ])
        self.assertEqual(set(self.rows(report)), {S1})

    def test_adoption_chain_reports_every_session_that_held_the_task(self):
        report, _out, _store = self.report([
            _task('task-one', S1, '2026-12-09T08:00:00Z', '2026-12-09T10:50:00Z',
                  adoptions=[_adoption(S4, S5, '2026-12-09T10:10:00Z'),
                             _adoption(S5, S1, '2026-12-09T10:20:00Z')]),
        ])
        self.assertEqual(set(self.rows(report)), {S1, S4, S5})

    # -- A4: no content, path or account name; nothing is changed --------

    def snapshot(self):
        state = {}
        for directory, names, files in os.walk(str(self.tmp)):
            for name in names + files:
                path = os.path.join(directory, name)
                info = os.lstat(path)
                data = None
                if os.path.isfile(path) and not os.path.islink(path):
                    data = Path(path).read_bytes()
                state[path] = (info.st_mode, info.st_size, info.st_mtime_ns,
                               info.st_ino, data)
        return state

    def test_output_has_no_content_path_or_account_and_nothing_changes(self):
        self.transcript(S1, [
            _entry('model-a', '2026-12-09T10:10:00Z', input_tokens=5),
            _entry('/synthetic/model/path', '2026-12-09T10:11:00Z',
                   input_tokens=1),
            _user('2026-12-09T10:12:00Z'),
            '{not json',
        ])
        extra = self.tmp / 'second-config'
        self.transcript(S5, [
            _entry('model-a', '2026-12-09T10:05:00Z', input_tokens=7),
        ], project=extra / 'projects' / '-extra-project')
        records = [
            _task('task-one', S1, '2026-12-09T08:00:00Z', '2026-12-09T12:00:00Z',
                  adoptions=[_adoption(S5, S1, '2026-12-09T10:30:00Z')]),
        ]
        before = self.snapshot()
        report, out, store = self.report(
            records,
            argv=['--start', START, '--end', END, '--config-dir', str(extra)])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(store._records, store.original)
        self.assertEqual(set(store.calls), {'task_ids', 'get'})
        for forbidden in (CONTENT, ACCOUNT, str(self.tmp), str(self.config_dir),
                          str(extra), 'projects', 'synthetic-project',
                          'extra-project', '.jsonl', 'content'):
            self.assertNotIn(forbidden, out)
        self.assertNotIn('/', out)
        rows = self.rows(report)
        row = rows[S1]
        self.assertEqual(row['skipped_lines'], 1)
        self.assertEqual(row['models'], {
            'model-a': dict(ZERO, input_tokens=5),
            'MODEL_NAME_INVALID': dict(ZERO, input_tokens=1),
        })
        self.assertEqual(rows[S5]['models'], {'model-a': dict(ZERO, input_tokens=7)})

    def test_unreadable_task_record_refuses_without_output(self):
        broken = _task('task-one', S1, 'not a time', END)
        code, out, err, _store = self.run_cli([broken])
        self.assertEqual((code, out, err),
                         (2, '', cli.TASK_STORE_UNREADABLE + '\n'))

    # -- A5: an invalid window is refused with a fixed code, no output ----

    def test_invalid_window_is_refused_with_a_fixed_code_and_no_output(self):
        cases = [
            (['--start', START, '--end', START], cli.WINDOW_ORDER_INVALID),
            (['--start', END, '--end', START], cli.WINDOW_ORDER_INVALID),
            (['--start', '2026-12-09 10:00:00', '--end', END],
             cli.WINDOW_TIME_INVALID),
            (['--start', START, '--end', '2026-13-01T00:00:00Z'],
             cli.WINDOW_TIME_INVALID),
            (['--start', '2026-12-09T10:00:00+00:00', '--end', END],
             cli.WINDOW_TIME_INVALID),
            (['--start', '2026-12-09T10:00:00.5Z', '--end', END],
             cli.WINDOW_TIME_INVALID),
            (['--start', START], cli.ARGS_INVALID),
            (['--start', START, '--end', END, '--extra', 'x'], cli.ARGS_INVALID),
        ]
        for argv, expected in cases:
            with self.subTest(argv=argv):
                code, out, err, store = self.run_cli(
                    [_task('task-one', S1, START, END)], argv=argv)
                self.assertEqual((code, out, err), (2, '', expected + '\n'))
                self.assertIn(expected, cli.REFUSALS)
                self.assertEqual(store.calls, [])


if __name__ == '__main__':
    unittest.main()
