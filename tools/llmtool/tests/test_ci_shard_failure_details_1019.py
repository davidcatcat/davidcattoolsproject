"""#1019: a failed Linux aggregate check takes its failure details from the failed shard job."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import review_repair, task_advance, task_submission_cli
from llmtool.ci_profile import default_profile

HEAD = 'a' * 40
OTHER_HEAD = 'c' * 40
TASK = 'b' * 32
EXECUTOR = 'fixture-executor'
PR = 17
LINUX_CHECK = 'check (Linux 3.14)'
DOCS_CHECK = 'check (docs)'
RUN, AGGREGATE, SHARD_1, SHARD_2, SHARD_3 = 9001, 43, 44, 45, 46
JOBS_PATH = f'actions/runs/{RUN}/jobs?per_page=100'
ALPHA = 'tools/llmtool/tests/test_alpha.py'
BETA = 'tools/llmtool/tests/test_beta.py'
ALPHA_LOG = (
    '2026-12-01T12:00:00.00Z FAIL: test_one (test_alpha.AlphaTests.test_one)\n'
    '2026-12-01T12:00:00.01Z AssertionError: expected 1\n')
BETA_LOG = (
    '2026-12-01T12:00:00.00Z ERROR: test_two (test_beta.BetaTests.test_two)\n'
    '2026-12-01T12:00:00.01Z AttributeError: missing fixture field\n')
AGGREGATE_LOG = '2026-12-01T12:00:00.00Z a shard did not succeed\n'


class _ScreenStop(Exception):
    """Stands in for a refusal raised by the injected screen function."""


def _check(name=LINUX_CHECK, check_id=AGGREGATE):
    return {'id': check_id, 'name': name, 'head_sha': HEAD, 'status': 'completed',
            'conclusion': 'failure', 'output': {},
            'details_url': f'https://example.test/actions/runs/{RUN}/job/{check_id}'}


def _job(job_id, name, conclusion='failure', **changes):
    job = {'id': job_id, 'name': name, 'run_id': RUN, 'run_attempt': 1, 'head_sha': HEAD,
           'status': 'completed', 'conclusion': conclusion}
    job.update(changes)
    return job


def _shard(job_id, number, conclusion='failure', **changes):
    return _job(job_id, f'linux shard {number}/3 (3.14)', conclusion, **changes)


def _listing(*jobs):
    return {'total_count': len(jobs), 'jobs': list(jobs)}


class CiShardFailureDetails1019Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        for module in (ALPHA, BETA):
            path = Path(self.root) / module
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('import unittest\n', encoding='utf-8')
        patcher = patch.object(task_advance, '_test_family_used_up', return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.reads = []
        self.fetched = []
        self.repairs = []

    def _route(self, listing, logs, *, run=None, **route_args):
        def github_get(path):
            self.reads.append(path)
            if path != JOBS_PATH or isinstance(listing, Exception):
                raise RuntimeError('fixture read unavailable')
            return listing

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
            job_log_fetch=job_log_fetch, **route_args)
        self.assertEqual((step, codes), ('CI_FAILED', []))
        self.assertEqual(len(self.repairs), 1)
        return self.repairs[-1]

    def _reset(self):
        self.reads.clear()
        self.fetched.clear()
        self.repairs.clear()

    def _assert_unavailable(self, failure):
        self.assertEqual(failure['job_id'], AGGREGATE)
        self.assertEqual(failure['excerpt'], '')
        self.assertEqual(failure['failing_tests'], [])
        self.assertEqual(failure['failing_modules'], [])
        self.assertIs(failure['details_unavailable'], True)

    def test_failing_shard_supplies_packet_details(self):
        listing = _listing(_job(AGGREGATE, LINUX_CHECK), _shard(SHARD_1, 1, 'success'),
                           _shard(SHARD_3, 3))
        logs = {AGGREGATE: AGGREGATE_LOG, SHARD_3: ALPHA_LOG}
        for label, route_args in (('legacy', {}), ('profile', {'profile': default_profile()})):
            with self.subTest(label):
                self._reset()
                failure = self._route(listing, logs, **route_args)
                self.assertEqual(self.reads, [JOBS_PATH])
                self.assertEqual(self.fetched, [SHARD_3])
                self.assertEqual(failure['check_name'], LINUX_CHECK)
                self.assertEqual(failure['check_run_id'], AGGREGATE)
                self.assertEqual((failure['workflow_run_id'], failure['job_id']), (RUN, SHARD_3))
                self.assertEqual(failure['failing_tests'],
                                 ['test_one (test_alpha.AlphaTests.test_one)'])
                self.assertEqual(failure['failing_modules'], [ALPHA])
                self.assertIn('AssertionError: expected 1', failure['excerpt'])
                self.assertIs(failure['details_unavailable'], False)

        packet, _ = review_repair._ci_failure(
            {'task_id': TASK}, executor_task=EXECUTOR, pr_number=PR, ci_failure=failure)
        text = packet['reviewer_text_excerpt_untrusted_data']
        self.assertIn(f'workflow_run={RUN} job={SHARD_3}', text)
        self.assertIn(f'failing_modules={ALPHA}', text)
        self.assertIn('AssertionError: expected 1', text)
        self.assertNotIn('Failure details unavailable.', text)

    def test_first_failing_shard_with_named_tests_is_used(self):
        listing = _listing(_shard(SHARD_3, 3), _shard(SHARD_2, 2), _shard(SHARD_1, 1),
                           _job(AGGREGATE, LINUX_CHECK))
        failure = self._route(listing, {SHARD_2: BETA_LOG, SHARD_3: ALPHA_LOG})
        # #4106 security v91 F2: the no-test scan reads every failed shard log
        # once (shard name order); the packet still takes the first named shard.
        self.assertEqual(self.fetched, [SHARD_1, SHARD_2, SHARD_3])
        self.assertEqual(failure['job_id'], SHARD_2)
        self.assertEqual(failure['failing_modules'], [BETA])
        self.assertNotIn('test_alpha', failure['excerpt'])

    def test_no_failing_shard_keeps_unavailable_details(self):
        aggregate = _job(AGGREGATE, LINUX_CHECK)
        cases = (
            ('all_success', _listing(aggregate, _shard(SHARD_1, 1, 'success'))),
            ('cancelled', _listing(aggregate, _shard(SHARD_1, 1, 'cancelled'))),
            ('other_job', _listing(aggregate, _job(SHARD_1, 'another job'))),
            ('other_head', _listing(aggregate, _shard(SHARD_1, 1, head_sha=OTHER_HEAD))),
            ('other_run', _listing(aggregate, _shard(SHARD_1, 1, run_id=RUN + 1))),
            ('other_attempt', _listing(aggregate, _shard(SHARD_1, 1, run_attempt=2))),
            ('incomplete_job', _listing(aggregate, _shard(SHARD_1, 1, status='in_progress'))),
            ('no_aggregate', _listing(_shard(SHARD_1, 1))),
            ('aggregate_name', _listing(_job(AGGREGATE, 'another job'), _shard(SHARD_1, 1))),
            ('partial_listing', dict(_listing(aggregate, _shard(SHARD_1, 1)), total_count=3)),
            ('malformed', []),
            ('read_error', RuntimeError('fixture')),
        )
        for label, listing in cases:
            with self.subTest(label):
                self._reset()
                failure = self._route(listing, {AGGREGATE: AGGREGATE_LOG, SHARD_1: ALPHA_LOG})
                self._assert_unavailable(failure)
                self.assertEqual(self.fetched, [AGGREGATE])

    def test_unusable_shard_log_keeps_unavailable_details(self):
        listing = _listing(_job(AGGREGATE, LINUX_CHECK), _shard(SHARD_1, 1))
        for label, shard_log in (('unreadable', None), ('no_test_names', AGGREGATE_LOG)):
            with self.subTest(label):
                self._reset()
                failure = self._route(listing, {AGGREGATE: AGGREGATE_LOG, SHARD_1: shard_log})
                self._assert_unavailable(failure)
                self.assertEqual(self.fetched, [SHARD_1, AGGREGATE])

    def test_mismatched_check_job_identity_reads_no_listing(self):
        run = dict(_check(), id=AGGREGATE + 100)
        failure = self._route(
            _listing(_job(AGGREGATE, LINUX_CHECK), _shard(SHARD_1, 1)),
            {AGGREGATE: AGGREGATE_LOG, SHARD_1: ALPHA_LOG}, run=run)
        self._assert_unavailable(failure)
        self.assertEqual(self.reads, [])
        self.assertEqual(self.fetched, [AGGREGATE])

    def test_non_sharded_failure_uses_its_own_job_log(self):
        failure = self._route(
            _listing(_job(AGGREGATE, DOCS_CHECK), _shard(SHARD_1, 1)),
            {AGGREGATE: BETA_LOG, SHARD_1: ALPHA_LOG}, run=_check(DOCS_CHECK))
        self.assertEqual(self.reads, [])
        self.assertEqual(self.fetched, [AGGREGATE])
        self.assertEqual(failure['job_id'], AGGREGATE)
        self.assertEqual(failure['failing_modules'], [BETA])
        self.assertIs(failure['details_unavailable'], False)

    def test_shard_excerpt_is_bounded_and_screened(self):
        listing = _listing(_job(AGGREGATE, LINUX_CHECK), _shard(SHARD_1, 1))
        long_log = ALPHA_LOG + ('synthetic filler line ' * 20 + '\n') * 200
        with patch.object(task_submission_cli, '_screen_text',
                          return_value='screened fixture excerpt') as screen:
            failure = self._route(listing, {SHARD_1: long_log})
        self.assertEqual(failure['excerpt'], 'screened fixture excerpt')
        screen.assert_called_once()
        screened_input = screen.call_args.args[0]
        self.assertIn('synthetic filler line', screened_input)
        self.assertLessEqual(len(screened_input.encode('utf-8')),
                             review_repair.CI_EXCERPT_MAX_BYTES)
        self.assertLessEqual(len(screened_input.splitlines()),
                             review_repair.CI_EXCERPT_MAX_LINES)

    def test_shard_screen_refusal_stops_without_another_log_or_repair(self):
        listing = _listing(_job(AGGREGATE, LINUX_CHECK), _shard(SHARD_1, 1), _shard(SHARD_2, 2))
        with patch.object(task_submission_cli, '_screen_text', side_effect=_ScreenStop):
            with self.assertRaises(_ScreenStop):
                self._route(listing, {SHARD_1: ALPHA_LOG, SHARD_2: BETA_LOG})
        # #4106 security v91 F2: the no-test scan read both failed shard logs
        # before the screen stop; no log is read after it and no repair is made.
        self.assertEqual(self.fetched, [SHARD_1, SHARD_2])
        self.assertEqual(self.repairs, [])


if __name__ == '__main__':
    unittest.main()
