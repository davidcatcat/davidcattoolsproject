"""#3549: a failed exact-head CI step that is not a test is named in the CI failure details.

The job logs are synthetic GitHub Actions logs in the shape of the PR #3545
case, where a clean-working-tree step failed. All text is plain prose and
diff output (Owner #763 A); the log fetch and the screen are injected.
"""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import review_repair, start_failure, task_advance, task_submission_cli
from llmtool.errors import LLMToolError


HEAD = 'a' * 40
RUN_ID = 9001
JOB_ID = 9002
SHARD_JOB_ID = 9010
ROOT_TASK = '1' * 32
D6 = 'executor-ci-step'
STEP = 'git status --porcelain && git diff --exit-code'


def _run(name='check (Linux 3.14)', output=None):
    run = {
        'id': JOB_ID,
        'name': name,
        'head_sha': HEAD,
        'status': 'completed',
        'conclusion': 'failure',
        'details_url': f'https://example.test/actions/runs/{RUN_ID}/job/{JOB_ID}',
    }
    if output is not None:
        run['output'] = output
    return run


def _clean_tree_log(extra_diff_lines=()):
    """A PR #3545-shaped job log: tests pass, then the clean-tree step fails."""
    return '\n'.join([
        '2026-12-01T10:00:00.0000000Z ##[group]Run actions/checkout@v4',
        '2026-12-01T10:00:00.1000000Z with:',
        '2026-12-01T10:00:00.2000000Z ##[endgroup]',
        '2026-12-01T10:00:01.0000000Z ##[group]Run python -m unittest discover',
        '2026-12-01T10:00:01.1000000Z python -m unittest discover',
        '2026-12-01T10:00:01.2000000Z ##[endgroup]',
        '2026-12-01T10:00:09.0000000Z Ran 12 tests in 8.000s',
        '2026-12-01T10:00:09.1000000Z OK',
        f'2026-12-01T10:00:10.0000000Z ##[group]Run {STEP}',
        f'2026-12-01T10:00:10.1000000Z {STEP}',
        '2026-12-01T10:00:10.2000000Z shell: /usr/bin/bash -e {0}',
        '2026-12-01T10:00:10.3000000Z ##[endgroup]',
        '2026-12-01T10:00:10.4000000Z  M tools/llmtool/README.md',
        '2026-12-01T10:00:10.5000000Z diff --git a/tools/llmtool/README.md '
        'b/tools/llmtool/README.md',
        '2026-12-01T10:00:10.6000000Z -old guide line',
        '2026-12-01T10:00:10.7000000Z +generated guide line',
        *extra_diff_lines,
        '2026-12-01T10:00:11.0000000Z ##[error]Process completed with exit code 1.',
        '2026-12-01T10:00:12.0000000Z Post job cleanup.',
    ])


def _test_failure_log():
    """A failed test step that also carries the step's error line."""
    return '\n'.join([
        '2026-12-01T10:00:01.0000000Z ##[group]Run python -m unittest discover',
        '2026-12-01T10:00:01.1000000Z ##[endgroup]',
        '2026-12-01T10:00:05.0000000Z FAIL: test_alpha_one (test_alpha.AlphaTests)',
        '2026-12-01T10:00:05.1000000Z AssertionError: expected 1',
        '2026-12-01T10:00:06.0000000Z ##[error]Process completed with exit code 1.',
    ])


def _ci_failure_dict(run, details):
    """The ci_failure dict exactly as task_advance._route_ci_failure builds it."""
    excerpt, failing_tests, failing_modules, workflow_run_id, job_id, unavailable = details
    failure = {
        'head': HEAD, 'check_name': run['name'], 'check_run_id': run['id'],
        'conclusion': 'failure', 'excerpt': excerpt, 'failing_tests': failing_tests,
        'failing_modules': failing_modules, 'details_unavailable': unavailable,
    }
    if workflow_run_id is not None and job_id is not None:
        failure['workflow_run_id'] = workflow_run_id
        failure['job_id'] = job_id
    return failure


class CiStepFailureDetails3549Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        tests = self.root / 'tools' / 'llmtool' / 'tests'
        tests.mkdir(parents=True)
        (tests / 'test_alpha.py').write_text('import unittest\n', encoding='utf-8')

    def _details(self, log, run=None, **kwargs):
        with patch.object(task_advance, '_fetch_ci_job_log', return_value=log):
            return task_advance._ci_failure_details(run or _run(), str(self.root), **kwargs)

    def test_clean_tree_step_failure_names_job_step_and_message(self):
        excerpt, failing_tests, failing_modules, run_id, job_id, unavailable = (
            self._details(_clean_tree_log()))
        lines = excerpt.splitlines()
        self.assertEqual(lines[0], f'CI step failure: job=check (Linux 3.14) '
                                   f'job_id={JOB_ID} failed_step={STEP}')
        self.assertIn(' M tools/llmtool/README.md', lines)
        self.assertIn('+generated guide line', lines)
        self.assertIn('##[error]Process completed with exit code 1.', lines)
        # Only the failed step's own log; no earlier step and no timestamp.
        self.assertNotIn('Ran 12 tests in 8.000s', excerpt)
        self.assertNotIn('actions/checkout', excerpt)
        self.assertNotIn('Post job cleanup.', excerpt)
        self.assertNotIn('2026-12-01T', excerpt)
        self.assertEqual((failing_tests, failing_modules), ([], []))
        self.assertEqual((run_id, job_id), (RUN_ID, JOB_ID))
        self.assertFalse(unavailable)

    def test_failed_test_step_is_reported_as_before(self):
        log = _test_failure_log()
        details = self._details(log)
        excerpt, failing_tests, failing_modules, run_id, job_id, unavailable = details
        # The test excerpt is the tail of the log, unchanged by #3549.
        expected = task_advance._ci_log_excerpt(task_advance._ci_job_log_text(log))
        self.assertEqual(excerpt, expected)
        self.assertNotIn('CI step failure', excerpt)
        self.assertEqual(failing_tests, ['test_alpha_one (test_alpha.AlphaTests)'])
        self.assertEqual(failing_modules, ['tools/llmtool/tests/test_alpha.py'])
        self.assertEqual((run_id, job_id), (RUN_ID, JOB_ID))
        self.assertFalse(unavailable)

    def test_output_failure_is_used_and_the_log_is_not_read(self):
        output = {'title': 'Linux CI failed',
                  'summary': 'FAIL: test_alpha_one (test_alpha.AlphaTests)'}
        with patch.object(task_advance, '_fetch_ci_job_log',
                          side_effect=AssertionError('log must not be read')):
            details = task_advance._ci_failure_details(_run(output=output), str(self.root))
        self.assertIn('Linux CI failed', details[0])
        self.assertNotIn('CI step failure', details[0])
        self.assertEqual(details[1], ['test_alpha_one (test_alpha.AlphaTests)'])

    def test_log_without_a_failed_step_keeps_the_previous_details(self):
        log = '\n'.join(['##[group]Run make docs', 'all pages built', '##[endgroup]'])
        details = self._details(log)
        self.assertEqual(details[:3], ('', [], []))
        self.assertTrue(details[-1])
        # An error line outside any step names no step either.
        details = self._details('##[error]The runner has received a shutdown signal.')
        self.assertEqual(details[:3], ('', [], []))
        self.assertTrue(details[-1])

    def test_step_excerpt_has_the_same_bound_and_screen_as_a_test_excerpt(self):
        extra = [f'2026-12-01T10:00:10.8000000Z +generated line {index} ' + 'x' * 80
                 for index in range(500)]
        log = _clean_tree_log(extra)
        screened = []

        def screen(value, limit):
            screened.append((value, limit))
            return value

        with patch.object(task_submission_cli, '_screen_text', side_effect=screen):
            excerpt = self._details(log)[0]
        self.assertEqual(screened, [(excerpt, review_repair.CI_EXCERPT_MAX_BYTES + 1024)])
        self.assertTrue(excerpt.startswith(f'CI step failure: job=check (Linux 3.14) '
                                           f'job_id={JOB_ID} failed_step={STEP}\n'))
        self.assertLessEqual(len(excerpt.splitlines()), review_repair.CI_EXCERPT_MAX_LINES)
        self.assertLessEqual(len(excerpt.encode('utf-8')), review_repair.CI_EXCERPT_MAX_BYTES)
        self.assertTrue(excerpt.endswith('##[error]Process completed with exit code 1.'))
        self.assertNotIn('+generated line 0 ', excerpt)

    def test_an_error_line_longer_than_the_budget_keeps_a_bounded_message(self):
        # #3549 F1: one error line longer than the whole byte budget, after
        # several shorter step lines, still reaches the excerpt in bounded form.
        message = ('The working tree is not clean after the build; '
                   'changed file tools/llmtool/README.md. ' * 120)
        self.assertGreater(len(message.encode('utf-8')), review_repair.CI_EXCERPT_MAX_BYTES)
        log = '\n'.join([
            f'2026-12-01T10:00:10.0000000Z ##[group]Run {STEP}',
            f'2026-12-01T10:00:10.1000000Z {STEP}',
            '2026-12-01T10:00:10.2000000Z ##[endgroup]',
            '2026-12-01T10:00:10.4000000Z  M tools/llmtool/README.md',
            f'2026-12-01T10:00:11.0000000Z ##[error]{message}',
        ])
        screened = []

        def screen(value, limit):
            screened.append((value, limit))
            return value

        with patch.object(task_submission_cli, '_screen_text', side_effect=screen):
            excerpt, failing_tests, _modules, run_id, job_id, unavailable = (
                self._details(log))
        self.assertEqual(screened, [(excerpt, review_repair.CI_EXCERPT_MAX_BYTES + 1024)])
        lines = excerpt.splitlines()
        header = (f'CI step failure: job=check (Linux 3.14) '
                  f'job_id={JOB_ID} failed_step={STEP}')
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], header)
        self.assertTrue(lines[1].startswith(
            '##[error]The working tree is not clean after the build; '
            'changed file tools/llmtool/README.md.'))
        self.assertTrue(f'##[error]{message}'.startswith(lines[1]))
        self.assertLessEqual(len(excerpt.encode('utf-8')), review_repair.CI_EXCERPT_MAX_BYTES)
        # #3549 review v2 F1: the cut fills exactly what the repair packet text
        # has left after its own header lines.
        self.assertEqual(len(excerpt),
                         task_advance._ci_step_packet_budget('check (Linux 3.14)', [])[0])
        self.assertEqual(failing_tests, [])
        self.assertEqual((run_id, job_id), (RUN_ID, JOB_ID))
        self.assertFalse(unavailable)

    def test_a_long_multibyte_error_line_is_cut_on_a_character_boundary(self):
        message = 'Arbeitsbaum geändert: tools/llmtool/README.md. ' * 150
        log = '\n'.join([f'##[group]Run {STEP}', '##[endgroup]', f'##[error]{message}'])
        excerpt = self._details(log)[0]
        lines = excerpt.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(f'##[error]{message}'.startswith(lines[1]))
        self.assertGreater(len(lines[1]), len('##[error]'))
        self.assertLessEqual(len(excerpt.encode('utf-8')), review_repair.CI_EXCERPT_MAX_BYTES)

    def test_a_screen_refusal_of_the_step_excerpt_is_not_swallowed(self):
        refusal = LLMToolError('screen refused the excerpt')
        with patch.object(task_submission_cli, '_screen_text', side_effect=refusal):
            with self.assertRaises(LLMToolError) as caught:
                self._details(_clean_tree_log())
        self.assertIs(caught.exception, refusal)

    def test_failed_shard_step_names_the_shard_job(self):
        shard_name = 'linux shard 2/3 (3.14)'
        listing = {'total_count': 2, 'jobs': [
            {'id': JOB_ID, 'name': 'check (Linux 3.14)', 'run_id': RUN_ID,
             'head_sha': HEAD, 'status': 'completed', 'conclusion': 'failure',
             'run_attempt': 1},
            {'id': SHARD_JOB_ID, 'name': shard_name, 'run_id': RUN_ID,
             'head_sha': HEAD, 'status': 'completed', 'conclusion': 'failure',
             'run_attempt': 1},
        ]}
        shard_ids = task_advance._failed_linux_shard_job_ids(
            _run(), HEAD, lambda path: listing)
        self.assertEqual(shard_ids, [SHARD_JOB_ID])
        aggregate_log = '\n'.join([
            '##[group]Run python tools/ci/shard_results.py',
            'one shard failed',
            '##[error]Process completed with exit code 1.',
        ])
        logs = {SHARD_JOB_ID: _clean_tree_log(), JOB_ID: aggregate_log}
        with patch.object(task_advance, '_fetch_ci_job_log', side_effect=logs.get):
            details = task_advance._ci_failure_details(
                _run(), str(self.root), shard_job_ids=shard_ids)
        excerpt, failing_tests, _modules, run_id, job_id, unavailable = details
        self.assertEqual(excerpt.splitlines()[0],
                         f'CI step failure: job={shard_name} '
                         f'job_id={SHARD_JOB_ID} failed_step={STEP}')
        self.assertEqual(failing_tests, [])
        self.assertEqual((run_id, job_id), (RUN_ID, SHARD_JOB_ID))
        self.assertFalse(unavailable)

    def test_failed_shard_test_is_reported_as_before(self):
        logs = {SHARD_JOB_ID: _test_failure_log()}
        with patch.object(task_advance, '_fetch_ci_job_log', side_effect=logs.get):
            details = task_advance._ci_failure_details(
                _run(), str(self.root), shard_job_ids=[SHARD_JOB_ID])
        expected = task_advance._ci_log_excerpt(
            task_advance._ci_job_log_text(_test_failure_log()))
        self.assertEqual(details, (expected, ['test_alpha_one (test_alpha.AlphaTests)'],
                                   ['tools/llmtool/tests/test_alpha.py'],
                                   RUN_ID, SHARD_JOB_ID, False))

    def test_repair_packet_and_start_failure_verification_accept_the_step_details(self):
        run = _run(name=review_repair.CI_REPAIR_CHECKS[0])
        failure = _ci_failure_dict(run, self._details(_clean_tree_log(), run=run))
        packet, identity_sha = review_repair._ci_failure(
            {'task_id': ROOT_TASK}, executor_task=D6, pr_number=41, ci_failure=failure)
        text = packet['reviewer_text_excerpt_untrusted_data']
        lines = text.splitlines()
        self.assertEqual(lines[0], f'{review_repair.CI_PACKET_HEADER} '
                                   f'check={run["name"]} run={JOB_ID} '
                                   f'conclusion=failure head={HEAD}')
        self.assertIn(f'workflow_run={RUN_ID} job={JOB_ID}', lines)
        self.assertIn(f'CI step failure: job={run["name"]} job_id={JOB_ID} '
                      f'failed_step={STEP}', lines)
        self.assertIn('+generated guide line', lines)
        # The stored packet text decodes back to the same packet.
        self.assertEqual(start_failure.decode_repair_packet(
            start_failure.canonical(packet)), packet)
        # The CI identity digest still binds the packet to its claim.
        identity = {'kind': 'CI', 'task': ROOT_TASK, 'pr': 41, 'executor_task': D6,
                    'head': HEAD, 'check_name': run['name'], 'check_run_id': JOB_ID,
                    'conclusion': 'failure'}
        self.assertEqual(identity_sha, hashlib.sha256(
            start_failure.canonical(identity).encode('utf-8')).hexdigest())
        claim = {'executor_task': D6, 'pr': 41, 'head_sha': HEAD, 'version': 1,
                 'attempt': 1, 'state': 'DISPATCHED', 'comment_id': None,
                 'packet_sha256': identity_sha, 'claimed_at': '2026-12-01T00:00:00Z',
                 'family': 'pr-41-ec2', 'repair_task_id': '2' * 32}
        self.assertTrue(start_failure.repair_packet_matches(
            packet, claim, {'task_id': ROOT_TASK}))

    def _packet_text(self, log):
        run = _run(name=review_repair.CI_REPAIR_CHECKS[0])
        details = self._details(log, run=run)
        failure = _ci_failure_dict(run, details)
        packet, _identity = review_repair._ci_failure(
            {'task_id': ROOT_TASK}, executor_task=D6, pr_number=41, ci_failure=failure)
        self.assertLessEqual(len(start_failure.canonical(packet).encode('utf-8')), 8192)
        return details[0], packet['reviewer_text_excerpt_untrusted_data']

    def test_error_line_after_many_short_step_lines_reaches_the_repair_packet(self):
        # #3549 review v2 F1: about 40 short step lines make a near-4096-byte
        # step tail; the packet keeps only its first 2000 characters, so the
        # step excerpt is bounded to fit and the error line is still delivered.
        extra = [f'2026-12-01T10:00:10.8000000Z +generated line {index} ' + 'x' * 80
                 for index in range(40)]
        excerpt, text = self._packet_text(_clean_tree_log(extra))
        error = '##[error]Process completed with exit code 1.'
        self.assertTrue(excerpt.endswith(error))
        self.assertLess(len(text), review_repair.MAX_EXCERPT_CHARS + 1)
        self.assertTrue(text.endswith(error))
        self.assertIn(f'CI step failure: job={review_repair.CI_REPAIR_CHECKS[0]} '
                      f'job_id={JOB_ID} failed_step={STEP}', text.splitlines())
        # The whole excerpt reaches the packet uncut.
        self.assertTrue(text.endswith('\n' + excerpt))

    def test_non_ascii_step_lines_keep_the_error_line_in_the_packet_json(self):
        # #3549 review v2 F1: escaped non-ASCII text makes the packet JSON
        # larger than its characters; the step excerpt is bounded so the
        # packet's 8192-byte trim never cuts the error line.
        extra = [f'2026-12-01T10:00:10.8000000Z +Prüfung {index} ' + 'ü' * 80
                 for index in range(40)]
        excerpt, text = self._packet_text(_clean_tree_log(extra))
        error = '##[error]Process completed with exit code 1.'
        self.assertTrue(excerpt.endswith(error))
        self.assertTrue(text.endswith('\n' + excerpt))

    def test_a_long_error_line_reaches_the_repair_packet(self):
        message = ('The working tree is not clean after the build; '
                   'changed file tools/llmtool/README.md. ' * 120)
        log = '\n'.join([f'##[group]Run {STEP}', '##[endgroup]',
                         ' M tools/llmtool/README.md', f'##[error]{message}'])
        excerpt, text = self._packet_text(log)
        last = excerpt.splitlines()[-1]
        self.assertTrue(last.startswith('##[error]The working tree is not clean'))
        self.assertTrue(f'##[error]{message}'.startswith(last))
        self.assertTrue(text.endswith('\n' + excerpt))


if __name__ == '__main__':
    unittest.main()
