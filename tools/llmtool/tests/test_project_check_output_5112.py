"""The end of a failed local check's output in the answer of `task advance` (#5112).

The answer tests use the throwaway project of
test_project_publish_advance_2793 and let a real child process print made-up
text through the real runner. The push stand-in of that fixture fails the test
when called. No test holds a credential-shaped string: the withheld cases put a
stand-in in place of the check on emitted test output.
"""

import contextlib
import dataclasses
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from llmtool import local_check_runner, project_check_store as store
from llmtool import review_repair, test_output_excerpts
from llmtool.errors import LLMToolError
import test_project_publish_advance_2793 as base

REAL_RUN = local_check_runner.run_local_check
REAL_WRITE = store._write_atomic
OUT_TEXT = 'made-up finding on the plum tree'
ERR_TEXT = 'made-up warning on the pear tree'
FAILING = (f'import sys; print({OUT_TEXT!r}); print({ERR_TEXT!r}, file=sys.stderr); '
           'sys.exit(7)')


class AnswerTests(base._Base):
    def setUp(self):
        super().setUp()
        self.project.permissions.update(branch_push=True, pull_request_write=True)
        (self.fx.worktree / 'notes.txt').write_text('plain notes\n', encoding='utf-8')
        self.script = FAILING
        self.timeout = 60
        self.runs = 0
        # The repair after a failure has its own module; here its start is refused.
        self.enterContext(mock.patch.object(review_repair, 'repair_project_check',
                                            side_effect=LLMToolError('REPAIR_STAND_IN')))

    def local_check(self, argv, directory, timeout, limit, env):
        self.runs += 1
        return REAL_RUN([sys.executable, '-c', self.script], directory, self.timeout, limit, env)

    @contextlib.contextmanager
    def process_record(self):
        real = subprocess.Popen
        with super().process_record():
            recorded = subprocess.Popen

            def start(argv, *args, **kwargs):
                started = real if list(argv)[0] == sys.executable else recorded
                return started(argv, *args, **kwargs)

            with mock.patch.object(subprocess, 'Popen', side_effect=start):
                yield

    def first(self):
        return self.advance(self.task())

    def again(self):
        self.registration = dataclasses.replace(
            self.registration, result_sha=self.fx.registered_head())
        return self.advance(self.task())

    def folder(self):
        return (self.fx.home / 'config' / store.PROJECT_CHECK_RECORDS_DIRNAME / base.KEY /
                base.TASK_ID / self.fx.registered_head() / self.project.trust_digest)

    def output_file(self):
        return self.folder() / store.PROJECT_CHECK_OUTPUT_FILENAME

    def files_with_text(self):
        found = []
        for directory, _names, files in os.walk(self.fx.base):
            for name in files:
                path = Path(directory) / name
                data = path.read_bytes()
                if OUT_TEXT.encode() in data or ERR_TEXT.encode() in data:
                    found.append(path)
        return found

    def assert_failed(self, answer, state):
        self.assertEqual(answer['codes'], ['PROJECT_CHECK_FAILED', 'REPAIR_STAND_IN'])
        self.assertEqual((answer['head'], answer['check']),
                         (self.fx.registered_head(), 'unit'))
        self.assertEqual(answer['check_output']['state'], state)
        self.assertIn('run contained', answer['check_containment'])
        if state != 'SHOWN':
            self.assertEqual(set(answer['check_output']), {'state', 'note'})
        self.assertEqual(self.runs, 1)
        self.assert_nothing_unprotected()  # The push stand-in was not called.

    def test_first_and_repeated_answer_show_exit_code_and_text(self):
        first = self.first()
        self.assert_failed(first, 'SHOWN')
        self.assertEqual(first['exit_code'], 7)
        self.assertEqual(first['check_output'], {
            'state': 'SHOWN', 'stdout': OUT_TEXT + '\n', 'stderr': ERR_TEXT + '\n',
            'stdout_cut': False, 'stderr_cut': False})
        self.assertEqual(self.again(), first)
        self.assertEqual(self.runs, 1)
        # Only the file of its own holds the text, and only its owner may use it.
        self.assertEqual(self.files_with_text(), [self.output_file()])
        self.assertEqual(stat.S_IMODE(self.output_file().stat().st_mode), 0o600)
        self.assertEqual(sorted(os.listdir(self.folder())),
                         sorted([store.PROJECT_CHECK_OUTPUT_FILENAME,
                                 store.PROJECT_CHECK_RECORD_FILENAME]))
        record = json.loads((self.folder() / store.PROJECT_CHECK_RECORD_FILENAME).read_text())
        self.assertEqual(set(record), store._RECORD_FIELDS)

    def test_refused_text_is_neither_stored_nor_shown(self):
        with mock.patch.object(test_output_excerpts, '_emitted_json_sensitive',
                               return_value=True) as check:
            first = self.first()
        self.assertTrue(check.called)
        for answer in (first, self.again()):
            self.assert_failed(answer, 'WITHHELD')
            self.assertEqual(answer['exit_code'], 7)
            self.assertIn('withheld', answer['check_output']['note'])
            self.assertNotIn('made-up', json.dumps(answer))
        self.assertEqual(self.files_with_text(), [])

    def test_unwritable_file_keeps_the_failure(self):
        def write(target, raw, **kwargs):
            if target.name == store.PROJECT_CHECK_OUTPUT_FILENAME:
                raise OSError
            return REAL_WRITE(target, raw, **kwargs)

        with mock.patch.object(store, '_write_atomic', side_effect=write):
            first = self.first()
        self.assert_failed(first, 'UNAVAILABLE')
        self.assertEqual(first['exit_code'], 7)
        self.assert_failed(self.again(), 'UNAVAILABLE')
        self.assertEqual(self.files_with_text(), [])

    def test_unusable_file_keeps_the_failure(self):
        self.assert_failed(self.first(), 'SHOWN')
        path = self.output_file()
        good = path.read_bytes()
        document = json.loads(good)
        elsewhere = self.fx.base / 'elsewhere.json'

        def changed(**fields):
            return lambda: path.write_text(json.dumps(dict(document, **fields)))

        def link():
            elsewhere.write_bytes(good)
            elsewhere.chmod(0o600)
            path.symlink_to(elsewhere)

        cases = {
            'missing': lambda: None,
            'link': link,
            'damaged': lambda: path.write_bytes(good[:-9]),
            'too large': lambda: path.write_bytes(good + b' ' * store.MAX_RECORD_BYTES),
            'other check': changed(check='lint'),
            'other head': changed(head='b' * 40),
            'pass code': changed(exit_code=0),
            'terminal colour': changed(stdout='\x1b[31mred'),
            'readable by others': lambda: (path.write_bytes(good), path.chmod(0o644)),
        }
        for name, prepare in cases.items():
            with self.subTest(name):
                path.unlink(missing_ok=True)
                prepare()
                if path.exists() and name not in ('link', 'readable by others'):
                    path.chmod(0o600)
                answer = self.again()
                self.assert_failed(answer, 'UNAVAILABLE')
                self.assertNotIn('made-up', json.dumps(answer))

    def test_other_outcomes_leave_no_file(self):
        def refuse(*_args):
            raise OSError

        cases = (
            ('pass', f'print({OUT_TEXT!r})', 60, None),
            ('not finished', f'print({OUT_TEXT!r}, flush=True); import time; time.sleep(60)',
             1, 'PROJECT_CHECK_NOT_FINISHED'),
            ('refused', refuse, 60, 'PROJECT_DECLARED_CHECKS_REFUSED'),
        )
        for index, (name, script, timeout, code) in enumerate(cases):
            with self.subTest(name):
                # Another trust digest gives each case a record of its own.
                self.project.trust_digest = str(index) * 64
                self.script, self.timeout = script, timeout
                if callable(script):
                    self.local_check = script
                answer = self.first() if index == 0 else self.again()
                if code is None:
                    self.assertNotIn('PROJECT_CHECK_FAILED', answer['codes'])
                else:
                    self.assertEqual(answer['codes'], [code])
                self.assertNotIn('check_output', answer)
                self.assertEqual('check_containment' in answer, code is not None)
                self.assertEqual(os.listdir(self.folder()),
                                 [store.PROJECT_CHECK_RECORD_FILENAME])
                self.assertEqual(self.files_with_text(), [])


class KeptTextTests(unittest.TestCase):
    KEYS = (base.KEY, base.TASK_ID, 'a' * 40, 'c' * 64)

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='project-check-output-')
        self.addCleanup(directory.cleanup)
        self.where = {'env': {}, 'home': os.path.realpath(directory.name)}
        store.claim_project_check_record(*self.KEYS, ('unit',), **self.where)
        store.save_project_check_outcome(
            *self.KEYS, 'unit', store.OUTCOME_FAIL, **self.where)

    def save(self, stdout, stderr=b'', **cut):
        saved = store.save_project_check_output(
            *self.KEYS, 'unit', 3, stdout, stderr, **cut, **self.where)
        self.assertEqual(
            store.load_project_check_output(*self.KEYS, 'unit', **self.where), saved)
        return saved

    def test_cut_keeps_the_end_on_a_character_border(self):
        limit = store.MAX_OUTPUT_TEXT_BYTES
        saved = self.save(('é' * limit + 'x').encode(), b'short')
        self.assertEqual((saved.stdout_cut, saved.stderr_cut), (True, False))
        self.assertEqual(saved.stderr, 'short')
        self.assertEqual(set(saved.stdout[:-1]), {'é'})
        self.assertTrue(saved.stdout.endswith('éx'))
        size = len((saved.stdout + saved.stderr).encode())
        self.assertTrue(limit - 1 <= size <= limit)
        both = self.save(b'o' * limit, b'e' * limit)
        self.assertEqual((len(both.stdout), len(both.stderr)), (limit // 2, limit // 2))
        # The runner's own cut can lie inside a character too.
        inside = self.save('éa'.encode()[1:], stdout_cut=True)
        self.assertEqual((inside.stdout, inside.stdout_cut), ('a', True))

    def test_control_characters_and_invalid_bytes_do_not_stay(self):
        saved = self.save(b'\x1b[1;31mred\x1b[0m\r\n\x1b]0;title\x07a\x00b\x08\xff\tc\n',
                          'x‮y\x9b2Jz'.encode())
        self.assertEqual(saved.stdout, 'red\na�b��\tc\n')
        self.assertEqual(saved.stderr, 'x�yz')

    def test_text_before_the_cut_and_split_words_are_judged(self):
        word = 'plumword'
        cases = {
            'before the cut': b'plumword' + b'.' * store.MAX_OUTPUT_TEXT_BYTES,
            'split by a control character': b'plum\x00word',
            'hidden behind a colour': b'x\x1b[31m plumword',
        }
        with mock.patch.object(test_output_excerpts, '_emitted_json_sensitive',
                               side_effect=lambda text: word in text):
            for name, raw in cases.items():
                with self.subTest(name):
                    self.assertEqual(
                        self.save(raw), store.ProjectCheckOutput('unit', 3, withheld=True))
            self.assertFalse(self.save(b'plum tree').withheld)

    def test_runner_gives_text_only_inside_the_block_and_never_in_the_result(self):
        call = ([sys.executable, '-c', FAILING], self.where['home'], 60, 1024, {})
        plain = REAL_RUN(*call)
        with local_check_runner.keep_failed_output(6) as kept:
            result = REAL_RUN(*call)
        self.assertEqual((kept.stdout, kept.stdout_cut), (b' tree\n', True))
        for item in (plain, result):
            self.assertEqual(set(dataclasses.asdict(item)), {
                'status', 'exit_code', 'duration_seconds', 'stdout', 'stderr',
                'execution_mode'})
            self.assertNotIn('made-up', repr(item))
        self.assertEqual((plain.stdout, plain.stderr), (result.stdout, result.stderr))


if __name__ == '__main__':
    unittest.main()
