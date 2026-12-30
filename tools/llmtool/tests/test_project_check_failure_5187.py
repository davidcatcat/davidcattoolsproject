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
