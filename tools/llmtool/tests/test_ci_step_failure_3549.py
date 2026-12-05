"""#3549: a CI repair packet names the failed step and its message also when
the failed step is not a test."""

import tempfile
import unittest
from unittest.mock import patch

from llmtool import review_repair, task_advance, task_submission_cli

HEAD = 'a' * 40
OTHER_HEAD = 'c' * 40
TASK = 'b' * 32
EXECUTOR = 'fixture-executor'
PR = 17
LINUX_CHECK = 'check (Linux 3.14)'
DOCS_CHECK = 'check (docs)'
RUN, AGGREGATE, SHARD_1, SHARD_2 = 9001, 43, 44, 45
JOBS_PATH = f'actions/runs/{RUN}/jobs?per_page=100'
CLEAN_STEP = 'Working tree is clean'
AGGREGATE_STEP = 'Require every Linux shard to pass'
ESC = '\x1b'

# The shape of the failed shard job log of PR #3545 (run 47459735546): every
# test passed, then the clean-working-tree step failed. Timestamps and ANSI
# colour codes are as GitHub Actions writes them.
CLEAN_TREE_LOG = '\n'.join([
    '2026-12-05T01:20:11.4677218Z ',
    '2026-12-05T01:20:11.4677282Z OK',
    '2026-12-05T01:20:11.5552875Z ##[group]Run status=$(git status --porcelain)',
    f'2026-12-05T01:20:11.5553184Z {ESC}[36;1mstatus=$(git status --porcelain){ESC}[0m',
    f'2026-12-05T01:20:11.5553398Z {ESC}[36;1mif [ -n "$status" ]; then{ESC}[0m',
    f'2026-12-05T01:20:11.5554154Z {ESC}[36;1m  exit 1{ESC}[0m',
    f'2026-12-05T01:20:11.5554296Z {ESC}[36;1mfi{ESC}[0m',
    '2026-12-05T01:20:11.5583187Z shell: /usr/bin/bash --noprofile --norc -e -o pipefail {0}',
    '2026-12-05T01:20:11.5585789Z ##[endgroup]',
    '2026-12-05T01:20:11.5675876Z ##[error]the CI run changed tracked files or left '
    'untracked files:',
    '2026-12-05T01:20:11.5676740Z ?? .local/',
    '2026-12-05T01:20:11.5678012Z ##[error]Process completed with exit code 1.',
    '2026-12-05T01:20:11.6355162Z Post job cleanup.',
    '2026-12-05T01:20:11.6975681Z [command]/usr/bin/git version',
    '2026-12-05T01:20:11.7865428Z Cleaning up orphan processes',
])
AGGREGATE_LOG = '\n'.join([
    '2026-12-05T01:24:53.4212893Z ##[group]Run if [ "$SHARDS_RESULT" != success ]; then',
    '2026-12-05T01:24:53.5459477Z ##[endgroup]',
    '2026-12-05T01:24:53.5721517Z ##[error]Linux shard matrix result: failure',
    '2026-12-05T01:24:53.5736129Z ##[error]Process completed with exit code 1.',
])
NO_ERROR_LOG = '2026-12-05T01:20:11.4677282Z OK\n'
TEST_FAIL_LOG = (
    '2026-12-01T12:00:00.00Z FAIL: test_one (test_alpha.AlphaTests.test_one)\n'
    '2026-12-01T12:00:00.01Z AssertionError: expected 1\n'
    '2026-12-01T12:00:00.02Z ##[error]Process completed with exit code 1.\n')


def _check(name=LINUX_CHECK, check_id=AGGREGATE):
    return {'id': check_id, 'name': name, 'head_sha': HEAD, 'status': 'completed',
            'conclusion': 'failure', 'output': {},
            'details_url': f'https://example.test/actions/runs/{RUN}/job/{check_id}'}


def _job(job_id, name, conclusion='failure', steps=None, **changes):
    job = {'id': job_id, 'name': name, 'run_id': RUN, 'run_attempt': 1, 'head_sha': HEAD,
           'status': 'completed', 'conclusion': conclusion}
    if steps is not None:
        job['steps'] = steps
    job.update(changes)
    return job


def _steps(failed):
    return [{'name': 'Set up job', 'conclusion': 'success'},
            {'name': 'Run the tests', 'conclusion': 'success'},
            {'name': failed, 'conclusion': 'failure'},
            {'name': 'Post job cleanup', 'conclusion': 'success'}]


def _shard(job_id, number, conclusion='failure', **changes):
    return _job(job_id, f'linux shard {number}/3 (3.14)', conclusion, **changes)


def _listing(*jobs):
    return {'total_count': len(jobs), 'jobs': list(jobs)}


class CiStepFailure3549Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        patcher = patch.object(task_advance, '_test_family_used_up', return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.reads = []
        self.fetched = []
        self.repairs = []

    def _route(self, logs, *, jobs=None, listing=None, run=None):
        jobs = {} if jobs is None else jobs
        if listing is None:
            listing = _listing(_job(AGGREGATE, LINUX_CHECK), _shard(SHARD_1, 1))

        def github_get(path):
            self.reads.append(path)
            if path == JOBS_PATH:
                return listing
            for job_id, job in jobs.items():
                if path == f'actions/jobs/{job_id}':
                    if isinstance(job, Exception):
                        raise job
                    return job
            raise RuntimeError('fixture read unavailable')

        def job_log_fetch(job_id):
            self.fetched.append(job_id)
            return logs.get(job_id)

        def repair_call(**kwargs):
            self.repairs.append(kwargs['ci_failure'])
            return {'status': 'DISPATCHED'}

        step, codes, _ = task_advance._route_ci_failure(
            store=None, record={}, task_id=TASK, executor_task=EXECUTOR, number=PR,
            d6={'result_head': HEAD, 'root': self.root}, related={},
            run=_check() if run is None else run, fail_code='LINUX_CI_FAILED',
            github_get=github_get, repair_review_call=repair_call,
            job_log_fetch=job_log_fetch)
        self.assertEqual((step, codes), ('CI_FAILED', []))
        self.assertEqual(len(self.repairs), 1)
        return self.repairs[-1]

    def _packet_text(self, failure):
        packet, _ = review_repair._ci_failure(
            {'task_id': TASK}, executor_task=EXECUTOR, pr_number=PR, ci_failure=failure)
        return packet['reviewer_text_excerpt_untrusted_data']

    def test_clean_tree_step_failure_reaches_the_packet(self):
        failure = self._route(
            {AGGREGATE: AGGREGATE_LOG, SHARD_1: CLEAN_TREE_LOG},
            jobs={SHARD_1: _shard(SHARD_1, 1, steps=_steps(CLEAN_STEP))})
        self.assertEqual((failure['workflow_run_id'], failure['job_id']), (RUN, SHARD_1))
        self.assertEqual(failure['failing_tests'], [])
        self.assertIs(failure['details_unavailable'], False)
        excerpt = failure['excerpt']
        self.assertTrue(excerpt.startswith(f'failed_step={CLEAN_STEP}\n'))
        self.assertIn('##[group]Run status=$(git status --porcelain)', excerpt)
        self.assertIn('##[error]the CI run changed tracked files or left untracked files:',
                      excerpt)
        self.assertIn('?? .local/', excerpt)
        self.assertNotIn('\x1b', excerpt)
        self.assertNotIn('Post job cleanup', excerpt)
        self.assertNotIn('2026-12-05T01:20:11', excerpt)
        self.assertEqual(self.fetched, [SHARD_1, AGGREGATE])
        self.assertEqual(self.reads, [JOBS_PATH, f'actions/jobs/{SHARD_1}'])

        text = self._packet_text(failure)
        self.assertIn(f'workflow_run={RUN} job={SHARD_1}', text)
        self.assertIn(f'failed_step={CLEAN_STEP}', text)
        self.assertIn('?? .local/', text)
        self.assertNotIn('Failure details unavailable.', text)

    def test_unreadable_or_unbound_job_record_keeps_the_log_lines(self):
        cases = (
            ('read_error', RuntimeError('fixture')),
            ('other_head', _shard(SHARD_1, 1, steps=_steps(CLEAN_STEP), head_sha=OTHER_HEAD)),
            ('other_id', _shard(SHARD_1 + 100, 1, steps=_steps(CLEAN_STEP))),
            ('not_failed', _shard(SHARD_1, 1, 'success', steps=_steps(CLEAN_STEP))),
            ('no_steps', _shard(SHARD_1, 1)),
        )
        for label, job in cases:
            with self.subTest(label):
                self.reads.clear()
                self.fetched.clear()
                self.repairs.clear()
                failure = self._route({SHARD_1: CLEAN_TREE_LOG}, jobs={SHARD_1: job})
                self.assertEqual(failure['job_id'], SHARD_1)
                self.assertNotIn('failed_step=', failure['excerpt'])
                self.assertIn('?? .local/', failure['excerpt'])
                self.assertIs(failure['details_unavailable'], False)

    def test_aggregate_job_is_used_when_no_shard_log_has_an_error(self):
        failure = self._route(
            {AGGREGATE: AGGREGATE_LOG, SHARD_1: NO_ERROR_LOG},
            jobs={AGGREGATE: _job(AGGREGATE, LINUX_CHECK, steps=_steps(AGGREGATE_STEP))})
        self.assertEqual(failure['job_id'], AGGREGATE)
        self.assertIn(f'failed_step={AGGREGATE_STEP}', failure['excerpt'])
        self.assertIn('Linux shard matrix result: failure', failure['excerpt'])

    def test_non_sharded_check_uses_its_own_job(self):
        failure = self._route(
            {AGGREGATE: CLEAN_TREE_LOG}, run=_check(DOCS_CHECK),
            jobs={AGGREGATE: _job(AGGREGATE, DOCS_CHECK, steps=_steps(CLEAN_STEP))})
        self.assertEqual(failure['job_id'], AGGREGATE)
        self.assertIn(f'failed_step={CLEAN_STEP}', failure['excerpt'])
        self.assertIn('?? .local/', failure['excerpt'])

    def test_logs_without_an_error_line_keep_unavailable_details(self):
        failure = self._route({AGGREGATE: NO_ERROR_LOG, SHARD_1: NO_ERROR_LOG})
        self.assertEqual(failure['job_id'], AGGREGATE)
        self.assertEqual(failure['excerpt'], '')
        self.assertIs(failure['details_unavailable'], True)
        self.assertEqual(self.reads, [JOBS_PATH])

    def test_a_test_failure_keeps_the_test_path_and_reads_no_job_record(self):
        failure = self._route({SHARD_1: TEST_FAIL_LOG},
                              jobs={SHARD_1: _shard(SHARD_1, 1, steps=_steps(CLEAN_STEP))})
        self.assertEqual(failure['failing_tests'],
                         ['test_one (test_alpha.AlphaTests.test_one)'])
        self.assertNotIn('failed_step=', failure['excerpt'])
        self.assertEqual(self.reads, [JOBS_PATH])

    def test_long_step_is_bounded_and_keeps_its_run_line_and_errors(self):
        filler = [f'2026-12-05T01:20:11.0000000Z synthetic filler line {n}' for n in range(200)]
        lines = CLEAN_TREE_LOG.splitlines()
        log = '\n'.join(lines[:3] + filler + lines[3:])
        failure = self._route({SHARD_1: log},
                              jobs={SHARD_1: _shard(SHARD_1, 1, steps=_steps(CLEAN_STEP))})
        excerpt = failure['excerpt']
        self.assertLessEqual(len(excerpt.splitlines()), review_repair.CI_EXCERPT_MAX_LINES)
        self.assertLessEqual(len(excerpt.encode('utf-8')), review_repair.CI_EXCERPT_MAX_BYTES)
        self.assertTrue(excerpt.startswith(f'failed_step={CLEAN_STEP}\n'))
        self.assertIn('##[group]Run status=$(git status --porcelain)', excerpt)
        self.assertIn('?? .local/', excerpt)
        self.assertNotIn('synthetic filler line 0\n', excerpt)
        self.assertIn('Process completed with exit code 1.', excerpt)
        self._packet_text(failure)

    def test_failed_step_names_are_bounded(self):
        steps = [{'name': f'step\n{n}', 'conclusion': 'failure'} for n in range(9)]
        steps.append({'name': 'x' * 400, 'conclusion': 'failure'})
        names = task_advance._ci_failed_step_names(
            SHARD_1, HEAD, lambda path: _shard(SHARD_1, 1, steps=steps))
        self.assertEqual(names, [f'step {n}' for n in range(5)])
        self.assertEqual(task_advance._ci_failed_step_names(SHARD_1, HEAD, None), [])
        self.assertEqual(task_advance._ci_failed_step_names(True, HEAD, lambda path: {}), [])

    def test_screen_refusal_is_not_swallowed(self):
        class ScreenStop(Exception):
            pass

        with patch.object(task_submission_cli, '_screen_text', side_effect=ScreenStop):
            with self.assertRaises(ScreenStop):
                self._route({SHARD_1: CLEAN_TREE_LOG})
        self.assertEqual(self.repairs, [])


if __name__ == '__main__':
    unittest.main()
