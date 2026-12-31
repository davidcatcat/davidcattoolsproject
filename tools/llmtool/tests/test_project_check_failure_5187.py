"""#5187: the failed jobs behind one failed GitHub check of a project.

GitHub is a table of answers by request path.  The real check reader, run
binding, log cleaner and excerpt bounds run; only the screen for sensitive text
or its rules are replaced where a refusal is wanted.  Every name, id and log is made up.
"""

import json
import re
import unittest
from unittest import mock

from llmtool import github_check_fetch, project_check_failure as failure
from llmtool import github_check_reader as reader
from llmtool import high_debug, review_repair, sensitive_paths, task_submission_cli
from llmtool.github_run_binding import GITHUB_RUN_BINDING_EVENT_NOT_PUSH

REPO, HEAD, APP = 'example-owner/example-repo', 'a' * 40, 4242
CHECK, WORKFLOW = 'All green', '.github/workflows/example.yml'
RUN, SUITE, REQUIRED = 501, 9001, 7
STAMP = '2026-11-26T00:00:00.0000000Z '
SUMMARY_LOG = 'Some job did not pass\n##[error]Process completed with exit code 1.\n'


def job(number, name, conclusion='failure', status='completed'):
    return {'id': number, 'run_id': RUN, 'head_sha': HEAD, 'name': name,
            'status': status, 'conclusion': conclusion}


def log(*lines):
    return ('\ufeff' + ''.join(f'{STAMP}{line}\n' for line in lines)).encode()


def failed_test(name, error, kind='FAIL', note=()):
    """The lines unittest prints for one failure."""
    return ['=' * 70, f'{kind}: {name}', *note, '-' * 70, _TRACEBACK,
            '  File "/work/tests/test_plum.py", line 3, in test', '    self.check()',
            error, 'more of the message', '']


def unittest_log(failures, *, filler=60):
    """A log whose failures stand ``filler`` lines before its last error."""
    lines = [line for failure_ in failures for line in failed_test(*failure_)]
    return log('Run the tests', *lines, '-' * 70, 'Ran 99 tests in 1.234s', '',
               f'FAILED (failures={len(failures)})', *['step output'] * filler,
               '##[error]Process completed with exit code 1.', 'Post job cleanup.')


_TRACEBACK = 'Traceback (most recent call last):'
NINE = [(f'test_quokka_{number} (tests.test_plum.Tree.test_quokka_{number})',
         f'AssertionError: {number} plums are missing') for number in range(9)]


class ProjectCheckFailureTests(unittest.TestCase):
    def setUp(self):
        self.check = {'id': REQUIRED, 'name': CHECK, 'head_sha': HEAD,
                      'status': 'completed', 'conclusion': 'failure',
                      'app': {'id': APP}, 'check_suite': {'id': SUITE}}
        repo = {'full_name': REPO}
        self.run_object = {'id': RUN, 'check_suite_id': SUITE, 'head_sha': HEAD,
                           'event': 'push', 'path': WORKFLOW, 'status': 'completed',
                           'repository': repo, 'head_repository': repo}
        self.jobs = [job(REQUIRED, CHECK)]
        self.logs = {REQUIRED: log(*SUMMARY_LOG.splitlines())}
        self.paths = []

    def read(self, path, max_bytes):
        self.assertTrue(github_check_fetch._allowed_path(path), path)
        self.paths.append(path)
        if path.endswith('/logs'):
            answer = self.logs[int(path.split('/')[-2])]
            if isinstance(answer, Exception):
                raise answer
            return answer[:max_bytes + 1] if type(answer) is bytes else answer
        key, items = (('check_runs', [self.check]) if '/check-runs?' in path else
                      ('jobs', self.jobs) if '/jobs?' in path else
                      ('workflow_runs', [self.run_object]))
        page = int(path.rpartition('=')[2])
        return json.dumps({'total_count': len(items),
                           key: items[(page - 1) * 100:page * 100]}).encode()

    def answer(self):
        self.paths.clear()
        return failure.read_check_failure(self.read, REPO, HEAD, CHECK, APP, WORKFLOW)

    def found(self):
        answer = self.answer()
        self.assertEqual(answer.code, failure.PROJECT_CHECK_FAILURE_FOUND)
        self.assertTrue(answer.found)
        return answer.text

    def assert_no_text(self, code):
        self.assertEqual(self.answer(), (code, ''))
        self.assertFalse(any(path.endswith('/logs') for path in self.paths))

    def test_failed_jobs_are_given_before_the_summary_up_to_the_last_error(self):
        self.jobs += [job(8, 'unit (3.12)'), job(9, 'docs', 'success'), job(10, 'lint')]
        self.logs[8] = log('\x1b[31mFAIL: test_quokka\x1b[0m', '##[error]first',
                           'more output', '##[error]second', 'Post job cleanup.')
        self.logs[10] = log('bad style', 'no marked line')
        self.assertEqual(self.found(), (
            'failed_job=unit (3.12)\nFAIL: test_quokka\n##[error]first\nmore output\n'
            '##[error]second\nfailed_job=lint\nbad style\nno marked line\n'
            f'failed_job={CHECK}\n{SUMMARY_LOG}').rstrip())

    def test_the_required_check_alone_is_a_cause(self):
        self.jobs.append(job(9, 'docs', 'skipped'))
        self.assertEqual(self.found(), f'failed_job={CHECK}\n{SUMMARY_LOG}'.rstrip())

    def test_a_failed_job_beside_a_stopped_one_is_a_cause(self):
        self.logs[8] = log('##[error]boom')
        for conclusion in ('cancelled', 'timed_out'):
            with self.subTest(conclusion=conclusion):
                self.jobs = [job(REQUIRED, CHECK), job(9, 'unit b', conclusion),
                             job(8, 'unit a')]
                text = self.found()
                self.assertTrue(text.startswith('failed_job=unit a\n##[error]boom\n'))
                self.assertNotIn('unit b', text)

    def test_only_a_stopped_job_is_no_cause(self):
        for conclusion in ('cancelled', 'timed_out'):
            with self.subTest(conclusion=conclusion):
                self.jobs = [job(REQUIRED, CHECK), job(8, 'unit', conclusion)]
                self.assert_no_text(failure.PROJECT_CHECK_FAILURE_NO_CAUSE)
        # The required check itself ran out of time.
        self.check['conclusion'] = 'timed_out'
        self.jobs = [job(REQUIRED, CHECK, 'timed_out')]
        self.assert_no_text(failure.PROJECT_CHECK_FAILURE_NO_CAUSE)

    def test_a_check_that_is_not_failed_here_reads_no_job(self):
        for change, code in (
                ({'conclusion': 'success'}, failure.PROJECT_CHECK_FAILURE_NOT_FAILED),
                ({'conclusion': 'cancelled'}, failure.PROJECT_CHECK_FAILURE_NOT_FAILED),
                ({'status': 'in_progress', 'conclusion': None},
                 failure.PROJECT_CHECK_FAILURE_NOT_FAILED),
                ({'head_sha': 'b' * 40}, failure.PROJECT_CHECK_FAILURE_NOT_FAILED)):
            with self.subTest(change=change), mock.patch.dict(self.check, change):
                self.assert_no_text(code)
                self.assertFalse(any('/jobs?' in path for path in self.paths))
        self.run_object['event'] = 'pull_request'
        self.assert_no_text(GITHUB_RUN_BINDING_EVENT_NOT_PUSH)

    def test_an_unfinished_run_gives_no_text(self):
        self.jobs.append(job(8, 'unit'))
        with mock.patch.dict(self.run_object, status='in_progress'):
            self.assert_no_text(failure.PROJECT_CHECK_FAILURE_RUN_NOT_FINISHED)
        self.jobs.append(job(9, 'docs', None, 'queued'))
        self.assert_no_text(failure.PROJECT_CHECK_FAILURE_RUN_NOT_FINISHED)

    def test_a_job_list_without_the_failed_check_gives_no_text(self):
        self.jobs = [job(17, CHECK), job(18, 'unit')]
        self.assert_no_text(failure.PROJECT_CHECK_FAILURE_JOBS_MISMATCH)
        self.jobs = [job(REQUIRED, CHECK), dict(job(8, 'unit'), run_id=RUN + 1)]
        self.assert_no_text(failure.PROJECT_CHECK_FAILURE_JOBS_MISMATCH)

    def test_an_incomplete_job_list_gives_no_text(self):
        # The same job on two pages hides another one.
        self.jobs += [job(number, 'unit') for number in range(100, 199)] + [job(100, 'unit')]
        self.assert_no_text(failure.PROJECT_CHECK_FAILURE_JOBS_UNREADABLE)

    def test_a_failed_read_of_the_check_keeps_the_code_of_the_reader(self):
        def refuse(path, max_bytes):
            raise OSError
        self.assertEqual(
            failure.read_check_failure(refuse, REPO, HEAD, CHECK, APP, WORKFLOW),
            (reader.GITHUB_CHECK_READER_READ_FAILED, ''))

    def test_a_log_that_cannot_be_given_leaves_the_name_and_a_statement(self):
        self.jobs.append(job(8, 'unit'))
        for answer, statement in (
                (OSError(), failure.LOG_UNREADABLE),
                ((404, {'message': 'Quokka'}), failure.LOG_UNREADABLE),
                (b'', failure.LOG_UNREADABLE),
                (b'\xff\xfe', failure.LOG_UNREADABLE),
                (b'x' * (4 * 1024 * 1024 + 1), failure.LOG_TOO_LARGE)):
            with self.subTest(statement=statement, kind=type(answer)):
                self.logs[8] = answer
                self.assertTrue(self.found().startswith(
                    f'failed_job=unit\n{statement}\nfailed_job={CHECK}\n'))

    def test_all_jobs_together_keep_the_bounds_and_the_ends(self):
        for width in (1, 300):
            with self.subTest(width=width):
                self.jobs = [job(REQUIRED, CHECK)]
                for number in range(10, 13):
                    self.jobs.append(job(number, f'unit {number}'))
                    self.logs[number] = log(*['é' * width] * 60, f'##[error]end {number}')
                text = self.found()
                self.assertLessEqual(len(text.splitlines()),
                                     review_repair.CI_EXCERPT_MAX_LINES)
                self.assertLessEqual(len(text.encode()), review_repair.MAX_EXCERPT_CHARS)
                for number in range(10, 13):
                    self.assertIn(f'failed_job=unit {number}\n', text)
                    self.assertIn(f'##[error]end {number}\n', text)
                self.assertTrue(text.endswith(SUMMARY_LOG.rstrip()))

    def test_five_failed_jobs_and_the_required_check_all_give_their_logs(self):
        self.jobs += [job(number, f'unit {number}') for number in range(10, 15)]
        self.logs.update((number, log(f'##[error]end {number}'))
                         for number in range(10, 15))
        self.assertEqual(self.found(), ''.join(
            f'failed_job=unit {number}\n##[error]end {number}\n'
            for number in range(10, 15)) + f'failed_job={CHECK}\n{SUMMARY_LOG}'.rstrip())

    def test_jobs_beyond_the_bounds_are_named_and_the_rest_counted(self):
        numbers = range(100, 250)
        self.logs.update((number, log(*['x' * 80] * 9, f'##[error]end {number}'))
                         for number in numbers)
        # The line bound ends the logs of short names, the byte bound of long ones.
        for filler, logs in (('', 9), ('n' * 300, 4)):
            with self.subTest(logs=logs):
                self.jobs = [job(REQUIRED, CHECK)] + [
                    job(number, f'unit {number}{filler}') for number in numbers]
                text = self.found()
                self.assertEqual([path.split('/')[-2] for path in self.paths
                                  if path.endswith('/logs')],
                                 [str(number) for number in numbers[:logs]])
                for number in numbers[:logs]:
                    self.assertIn(f'##[error]end {number}\n', text)
                self.assertLessEqual(len(text.splitlines()),
                                     review_repair.CI_EXCERPT_MAX_LINES)
                self.assertLessEqual(len(text.encode()), review_repair.MAX_EXCERPT_CHARS)
                last = text.splitlines()[-1]
                self.assertRegex(last, '^Also failed, log not given here: '
                                       f'unit {numbers[logs]}.*; and [0-9]+ more$')
                self.assertEqual(last.count('unit') + int(last.split()[-2]), 151 - logs)

    # Logs that hold the results of a test run.

    def matrix(self, *logs):
        self.jobs = [job(REQUIRED, CHECK)]
        for number, given in enumerate(logs, 10):
            self.jobs.append(job(number, f'unit {number}'))
            self.logs[number] = given

    def test_jobs_with_the_same_failures_share_one_list(self):
        # An older Python names a test without its method in the brackets.
        older = [(name.rpartition('.')[0] + ')', error) for name, error in NINE]
        # The results of the last job stand before the end that the log cleaner keeps.
        self.matrix(unittest_log(NINE), unittest_log(older),
                    unittest_log(NINE[::-1], filler=60000))
        self.assertGreater(len(self.logs[12]), 1024 * 1024)
        tests = ''.join(f'- tests.test_plum.Tree.test_quokka_{number}\n'
                        f'  AssertionError: {number} plums are missing\n'
                        for number in range(9))
        self.assertEqual(self.found(), (
            'failed_job=unit 10\nfailed_job=unit 11\nfailed_job=unit 12\n'
            f'failing_tests=9 left_out=0\n{tests}'
            f'failed_job={CHECK}\n{SUMMARY_LOG}').rstrip())

    def test_an_address_or_temporary_name_makes_no_other_failure(self):
        self.matrix(*(unittest_log([(NINE[0][0], f'OSError: <Plum at {address}> /tmp/{name}')])
                      for address, name in (('0x7f01', 'tmpabcd1234'), ('0x7f02', 'tmpefgh5678'))))
        self.assertEqual(self.found().count('failing_tests='), 1)

    def test_jobs_with_different_failures_have_their_own_lists(self):
        self.matrix(unittest_log(NINE[:1]), log('bad style', '##[error]lint'),
                    unittest_log([(NINE[0][0], 'OSError: no plum')]))
        self.assertEqual(self.found(), (
            'failed_job=unit 10\nfailing_tests=1 left_out=0\n'
            '- tests.test_plum.Tree.test_quokka_0\n  AssertionError: 0 plums are missing\n'
            'failed_job=unit 12\nfailing_tests=1 left_out=0\n'
            '- tests.test_plum.Tree.test_quokka_0\n  OSError: no plum\n'
            'failed_job=unit 11\nbad style\n##[error]lint\n'
            f'failed_job={CHECK}\n{SUMMARY_LOG}').rstrip())

    def test_the_forms_of_unittest(self):
        name = 'test_wombat (tests.test_plum.Tree.test_wombat)'
        lines = [
            *failed_test(f'{name} [note] (tree=1)', 'AssertionError: 1', note=['A docstring.']),
            *failed_test(f'{name} (tree=2)', 'AssertionError: 2'),
            *failed_test(f'{name} (tree=3)', 'AssertionError: 2'),
            *failed_test(name, 'KeyError: 3', 'ERROR')[:-1], '',
            'During handling of the above exception, another exception occurred:', '',
            *failed_test(name, 'OSError: the last one')[3:],
            '=' * 70, 'ERROR: tests.test_fig (unittest.loader._FailedTest.tests.test_fig)',
            '-' * 70, 'ImportError: Failed to import test module: tests.test_fig',
            _TRACEBACK, '  File "x.py", line 1', 'ModuleNotFoundError: No fig', '',
            '=' * 70, 'UNEXPECTED SUCCESS: test_fern (tests.test_plum.Tree.test_fern)',
            '-' * 70, 'Ran 4 tests in 0.1s', '', 'FAILED (failures=3, errors=2)',
            # Printed text that only looks like a failure.
            'FAIL: test_printed (tests.test_plum.Tree.test_printed)']
        self.matrix(log(*lines))
        self.assertTrue(self.found().startswith(
            'failed_job=unit 10\nfailing_tests=3 left_out=0\n'
            '- tests.test_plum.Tree.test_wombat\n'
            '  AssertionError: 1\n  AssertionError: 2\n  OSError: the last one\n'
            '- tests.test_fig\n  ModuleNotFoundError: No fig\n'
            '- tests.test_plum.Tree.test_fern\n  unexpected success\n'
            f'failed_job={CHECK}\n'))

    def test_the_forms_of_pytest(self):
        self.matrix(log(
            '===== test session starts =====', 'collected 9 items',
            '===== ERRORS =====', '___ ERROR collecting tests/test_fig.py ___',
            'E     File "/work/tests/test_fig.py", line 1', 'E       plum plum',
            'E   SyntaxError: invalid syntax',
            '===== FAILURES =====', '____ Tree.test_wombat[a - b] ____',
            '    def test_wombat(self):', '>       check()', 'E       KeyError: 1', '',
            'During handling of the above exception, another exception occurred:', '',
            '_ _ _ _ _ _ _ _', 'E       ValueError: a long line about plums',
            '---- Captured stdout call ----', 'E   printed',
            '____ Tree.test_sub (tree=1) ____', 'E       AssertionError: 1 is no plum',
            '===== short test summary info =====',
            'FAILED tests/test_plum.py::Tree::test_wombat[a - b] - ValueError: a lo...',
            'SUBFAILED(tree=1) tests/test_plum.py::Tree::test_sub - AssertionError: 1 is...',
            'SUBFAILED[note] (tree=2) tests/test_plum.py::Tree::test_sub - OSError: 2',
            'FAILED tests/test_plum.py::test_fern - OSError: a - b',
            'more of the message', 'ERROR tests/test_fig.py',
            '===== 4 failed, 1 error in 0.12s =====',
            # A second run without the short summary.
            '===== FAILURES =====', '____ test_alone ____', 'E   OSError: alone',
            '1 failed in 0.10s', *['step output'] * 60, '##[error]end'))
        self.assertTrue(self.found().startswith(
            'failed_job=unit 10\nfailing_tests=5 left_out=0\n'
            '- tests/test_plum.py::Tree::test_wombat[a - b]\n'
            '  ValueError: a long line about plums\n'
            '- tests/test_plum.py::Tree::test_sub\n'
            '  AssertionError: 1 is no plum\n  OSError: 2\n'
            '- tests/test_plum.py::test_fern\n  OSError: a - b\n'
            '- tests/test_fig.py\n  SyntaxError: invalid syntax\n'
            '- test_alone\n  OSError: alone\n'
            f'failed_job={CHECK}\n'))

    def test_names_come_before_error_lines_and_the_rest_is_counted(self):
        def many(count, width):
            return [(f'test_{number}_{"n" * width} (tests.Tree)', 'OSError: ' + 'é' * 300)
                    for number in range(count)]

        # The line bound ends the names of the first case, the byte bound of the second.
        for count, width, errors in ((60, 1, False), (60, 80, False), (12, 40, True)):
            with self.subTest(count=count, width=width):
                self.matrix(unittest_log(many(count, width)))
                text = self.found()
                lines = text.splitlines()
                self.assertLessEqual(len(lines), review_repair.CI_EXCERPT_MAX_LINES)
                self.assertLessEqual(len(text.encode()), review_repair.MAX_EXCERPT_CHARS)
                named = [line for line in lines if line.startswith('- ')]
                self.assertEqual(named, [f'- tests.Tree.test_{number}_{"n" * width}'
                                         for number in range(len(named))])
                self.assertEqual(
                    lines[1], f'failing_tests={count} left_out={count - len(named)}')
                self.assertEqual(any(line.startswith('  OSError: é') for line in lines), errors)
                if errors:
                    self.assertEqual(len(named), count)
                self.assertIn(f'failed_job={CHECK}', lines)

    def test_the_new_lines_are_screened_uncut(self):
        screen = mock.patch.object(task_submission_cli, '_emitted_sensitive',
                                   side_effect=lambda text: 'Wallaby' in text)
        name = NINE[0][0]
        for failed in ((name, 'OSError: Wallaby'), (name, 'x' * 5000 + 'Wallaby'),
                       ('test_Wallaby (tests.Tree)', 'OSError')):
            with self.subTest(size=len(failed[1])), screen:
                self.matrix(unittest_log([failed]))
                self.assertEqual(self.found(), failure.TEXT_WITHHELD)

    def test_refused_text_is_withheld_as_a_whole(self):
        self.jobs.append(job(8, 'unit'))
        screen = mock.patch.object(task_submission_cli, '_emitted_sensitive',
                                   side_effect=lambda text: 'Quokka' in text)
        # The second log loses the refused word to the cut.
        for body in ('Quokka', 'Quokka' + 'x' * 5000):
            with self.subTest(size=len(body)), screen:
                self.logs[8] = log(body, '##[error]boom')
                self.assertEqual(self.found(), failure.TEXT_WITHHELD)

    def test_a_key_block_that_loses_its_opening_line_is_withheld(self):
        # The private-key rule of the screen is replaced by a made-up opening line.
        rules = dict(high_debug._SCREEN_RULES)
        self.assertIn('PRIVATE KEY', rules['private_key'].pattern)
        rules['private_key'] = re.compile('^.*Quokka block opens$', re.MULTILINE)
        body = ['quokka' * 10] * 60
        self.jobs.append(job(8, 'unit'))
        with mock.patch.object(high_debug, '_SCREEN_RULES', tuple(rules.items())):
            self.logs[8] = log(*body, '##[error]boom')
            self.assertIn(body[0], self.found())  # The screen does not know the body.
            # The second log is also longer than the end the log cleaner keeps.
            for lines in (body, body * 200):
                with self.subTest(lines=len(lines)):
                    self.logs[8] = log('Quokka block opens', *lines, '##[error]boom')
                    self.assertEqual(self.found(), failure.TEXT_WITHHELD)

    def test_refused_lines_outside_the_given_end_do_not_withhold(self):
        # As the masked sign-in lines of a checkout step: every rule but the
        # private-key one, and the screen itself, refuses the made-up word.
        rules = tuple((name, rule if name == 'private_key' else re.compile('Quokka'))
                      for name, rule in high_debug._SCREEN_RULES)
        self.jobs.append(job(8, 'unit'))
        with mock.patch.object(high_debug, '_SCREEN_RULES', rules), \
                mock.patch.object(task_submission_cli, '_emitted_sensitive',
                                  side_effect=lambda text: 'Quokka' in text):
            self.logs[8] = log('Quokka ***', '##[error]boom')
            self.assertEqual(self.found(), failure.TEXT_WITHHELD)
            self.logs[8] = log('Quokka ***', *['step output'] * 60, '##[error]boom')
            self.assertIn('step output\n##[error]boom\n', self.found())

    def test_both_modules_are_sensitive_paths(self):
        for name in ('github_check_fetch', 'project_check_failure'):
            self.assertTrue(sensitive_paths.is_sensitive(
                f'tools/llmtool/llmtool/{name}.py'))


if __name__ == '__main__':
    unittest.main()
