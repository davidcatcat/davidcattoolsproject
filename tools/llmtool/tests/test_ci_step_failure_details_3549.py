"""#3549: a CI job that fails in a step that is not a test names the job and step.

The PR #3545 case: the tests pass, then a step that checks the working tree is
clean ('git diff --exit-code') fails. Before #3549 the CI failure details were
'unavailable'; now the excerpt names the failed job, the failed step and a
bounded part of the step's message. A failed test step is reported as before,
also when its log names no failing test (a test command that collected no
tests, or a multiline wrapper that runs other commands before the test runner).
A failure message longer than the byte bound keeps a bounded UTF-8-safe prefix.

Consumers and verifiers of the CI failure details found for this change, each
with at least one test below that shows it accepts the new content:

1. task_advance._route_ci_failure (the drive): builds the ci_failure dict from
   task_advance._ci_failure_details and hands it to review_repair.repair_review.
2. review_repair._ci_failure: validates ci_failure (field set, excerpt screen,
   byte and line bound) and builds the test repair packet and its CI identity.
3. start_failure.repair_packet_matches (with start_failure._ci_identity_sha256):
   the start-failure packet verification; a CI packet binds the rebuilt CI
   identity, any other packet the ordinary digest of the packet.
4. start_failure.decode_repair_packet: the stored canonical packet text.
5. task_submission_cli._validate_repair_packet: the packet check before a
   repair Developer is launched.

All log text is synthetic plain text (Owner #763 A). The screen is either the
real one or a mock that records or refuses; no production check is bypassed.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import review_repair, start_failure, task_advance, task_submission_cli
from llmtool.errors import LLMToolError


HEAD = 'a' * 40
RUN_ID = 9001
JOB_ID = 9002
ROOT_TASK = '1' * 32
D6 = 'executor-ci-step'
CHECK = 'check (Linux 3.14)'
ERROR_LINE = '##[error]Process completed with exit code 1.'

# The PR #3545 shape: checkout, a passing test step, then the clean-tree step fails.
CLEAN_TREE_LOG = '\n'.join([
    '2026-12-04T10:00:00.0000000Z Current runner version: 2.330.0',
    '2026-12-04T10:00:00.1000000Z ##[group]Run actions/checkout@v4',
    '2026-12-04T10:00:00.2000000Z with:',
    '2026-12-04T10:00:00.3000000Z ##[endgroup]',
    '2026-12-04T10:00:01.0000000Z ##[group]Run python -m unittest discover -s tools/llmtool/tests',
    '2026-12-04T10:00:01.1000000Z shell: /usr/bin/bash -e {0}',
    '2026-12-04T10:00:01.2000000Z ##[endgroup]',
    '2026-12-04T10:00:09.0000000Z Ran 120 tests in 7.8s',
    '2026-12-04T10:00:09.1000000Z OK',
    '2026-12-04T10:00:10.0000000Z ##[group]Run git diff --exit-code',
    '2026-12-04T10:00:10.1000000Z git diff --exit-code',
    '2026-12-04T10:00:10.2000000Z shell: /usr/bin/bash -e {0}',
    '2026-12-04T10:00:10.3000000Z ##[endgroup]',
    '2026-12-04T10:00:10.4000000Z diff --git a/docs/notes.md b/docs/notes.md',
    '2026-12-04T10:00:10.5000000Z --- a/docs/notes.md',
    '2026-12-04T10:00:10.6000000Z +++ b/docs/notes.md',
    '2026-12-04T10:00:10.7000000Z @@ -1,2 +1,2 @@',
    '2026-12-04T10:00:10.8000000Z -generated list, old order',
    '2026-12-04T10:00:10.9000000Z +generated list, new order',
    '2026-12-04T10:00:11.0000000Z ' + ERROR_LINE,
    '2026-12-04T10:00:11.1000000Z Post job cleanup.',
])

TEST_STEP_LOG = '\n'.join([
    '##[group]Run python -m unittest discover -s tools/llmtool/tests',
    '##[endgroup]',
    'FAIL: test_alpha_one (test_alpha.AlphaTests)',
    'AssertionError: expected 1',
    ERROR_LINE,
])

# A test step that fails before naming any test (exit code 5: no tests collected).
NAMELESS_ERROR_LINE = '##[error]Process completed with exit code 5.'
NAMELESS_TEST_LOG = '\n'.join([
    '##[group]Run python -m pytest -q',
    '##[endgroup]',
    'no tests ran in 0.01s',
    NAMELESS_ERROR_LINE,
])

# A multiline Linux test step that runs a syntax check before unittest.
LINUX_WRAPPER_LOG = '\n'.join([
    '##[group]Run make -C tools/llmtool syntax',
    'make -C tools/llmtool syntax',
    'python -m unittest discover -s tools/llmtool/tests -t tools/llmtool',
    'shell: /usr/bin/bash -e {0}',
    '##[endgroup]',
    'syntax check finished',
    'Ran 0 tests in 0.000s',
    ERROR_LINE,
])

# A multiline macOS test step that does shell bookkeeping before the runner.
MAC_WRAPPER_LOG = '\n'.join([
    '##[group]Run set -o pipefail',
    'set -o pipefail',
    'started=$(date +%s)',
    "python3 - <<'PY'",
    'import sys, unittest',
    'result = unittest.TextTestRunner(verbosity=1).run(suite)',
    'PY',
    'shell: /bin/bash -e {0}',
    '##[endgroup]',
    'runner stopped early',
    ERROR_LINE,
])

AGGREGATE_LOG = '\n'.join([
    '##[group]Run python scripts/check_shard_results.py',
    '##[endgroup]',
    'one shard failed',
    ERROR_LINE,
])

OVERSIZED_PREFIX = '##[error]synthetic diagnostic: '


def _step_log(error_line):
    """A clean-tree step whose only message is one error line."""
    return '\n'.join(['##[group]Run git diff --exit-code', '##[endgroup]', error_line])


def _run(name=CHECK, output=None):
    run = {
        'id': 42,
        'name': name,
        'head_sha': HEAD,
        'status': 'completed',
        'conclusion': 'failure',
        'details_url': f'https://example.test/actions/runs/{RUN_ID}/job/{JOB_ID}',
    }
    if output is not None:
        run['output'] = output
    return run


class _Fetch:
    """An injected job log reader that records every read."""

    def __init__(self, logs):
        self.logs = logs
        self.calls = []

    def __call__(self, job_id):
        self.calls.append(job_id)
        return self.logs.get(job_id)


class _Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        tests = self.root / 'tools' / 'llmtool' / 'tests'
        tests.mkdir(parents=True)
        (tests / 'test_alpha.py').write_text('import unittest\n', encoding='utf-8')
        # No new provider or GitHub egress: only the injected reader is used.
        gh = patch.object(task_advance, '_publish_run_gh',
                          side_effect=AssertionError('no gh call expected'))
        gh.start()
        self.addCleanup(gh.stop)

    def details(self, logs, run=None, shard_job_ids=()):
        fetch = _Fetch(logs)
        result = task_advance._ci_failure_details(
            run or _run(), str(self.root), job_log_fetch=fetch, shard_job_ids=shard_job_ids)
        return result, fetch


class NonTestStepTests(_Base):
    def test_clean_tree_step_names_job_step_and_message(self):
        (excerpt, failing_tests, failing_modules, workflow_run_id, job_id,
         unavailable), fetch = self.details({JOB_ID: CLEAN_TREE_LOG})
        self.assertEqual(fetch.calls, [JOB_ID])
        lines = excerpt.splitlines()
        self.assertEqual(lines[0], f'failed_job={CHECK} failed_step=git diff --exit-code')
        self.assertEqual(lines[1], ERROR_LINE)
        self.assertIn('+generated list, new order', lines)
        self.assertIn('diff --git a/docs/notes.md b/docs/notes.md', lines)
        # Only the failed step: no earlier step and no line after the error.
        self.assertNotIn('Ran 120 tests in 7.8s', excerpt)
        self.assertNotIn('Post job cleanup.', excerpt)
        self.assertNotIn('2026-12-04T10:00:10', excerpt)
        self.assertEqual((failing_tests, failing_modules), ([], []))
        self.assertEqual((workflow_run_id, job_id), (RUN_ID, JOB_ID))
        self.assertFalse(unavailable)

    def test_failed_shard_step_names_the_shard_job(self):
        shard_ok, shard_failed = 9101, 9102
        shard_log = ('Complete job name: linux shard 2/3 (3.14)\n' + CLEAN_TREE_LOG)
        aggregate_log = '\n'.join([
            '##[group]Run python scripts/check_shard_results.py',
            '##[endgroup]',
            'one shard failed',
            ERROR_LINE,
        ])
        logs = {shard_ok: 'Ran 40 tests in 2.0s\nOK\n', shard_failed: shard_log,
                JOB_ID: aggregate_log}
        (excerpt, failing_tests, _modules, workflow_run_id, job_id,
         unavailable), fetch = self.details(logs, shard_job_ids=(shard_ok, shard_failed))
        # Each log is read once; the step pass reads nothing new.
        self.assertEqual(fetch.calls, [shard_ok, shard_failed, JOB_ID])
        self.assertEqual(excerpt.splitlines()[0],
                         'failed_job=linux shard 2/3 (3.14) failed_step=git diff --exit-code')
        self.assertEqual(failing_tests, [])
        self.assertEqual((workflow_run_id, job_id), (RUN_ID, shard_failed))
        self.assertFalse(unavailable)

    def test_aggregate_step_is_used_when_no_shard_log_has_a_failed_step(self):
        aggregate_log = '\n'.join([
            '##[group]Run python scripts/check_shard_results.py',
            '##[endgroup]',
            'one shard failed',
            ERROR_LINE,
        ])
        (excerpt, _tests, _modules, _run_id, job_id, unavailable), _fetch = self.details(
            {9101: None, JOB_ID: aggregate_log}, shard_job_ids=(9101,))
        self.assertEqual(excerpt.splitlines()[0],
                         f'failed_job={CHECK} failed_step=python scripts/check_shard_results.py')
        self.assertEqual(job_id, JOB_ID)
        self.assertFalse(unavailable)

    def test_log_without_a_failed_step_keeps_the_unavailable_packet(self):
        (excerpt, failing_tests, failing_modules, _run_id, job_id,
         unavailable), _fetch = self.details({JOB_ID: 'Ran 120 tests in 7.8s\nOK\n'})
        self.assertEqual((excerpt, failing_tests, failing_modules), ('', [], []))
        self.assertEqual(job_id, JOB_ID)
        self.assertTrue(unavailable)
        # An error line outside any step names no step either.
        (excerpt, _tests, _modules, _run_id, _job_id, unavailable), _fetch = self.details(
            {JOB_ID: ERROR_LINE + '\n'})
        self.assertEqual(excerpt, '')
        self.assertTrue(unavailable)


class TestStepUnchangedTests(_Base):
    def test_failed_test_step_log_gives_the_same_details_as_before(self):
        (excerpt, failing_tests, failing_modules, workflow_run_id, job_id,
         unavailable), fetch = self.details({JOB_ID: TEST_STEP_LOG})
        self.assertEqual(fetch.calls, [JOB_ID])
        self.assertEqual(excerpt, task_advance._ci_log_excerpt(
            task_advance._ci_job_log_text(TEST_STEP_LOG)))
        self.assertNotIn('failed_step=', excerpt)
        self.assertEqual(failing_tests, ['test_alpha_one (test_alpha.AlphaTests)'])
        self.assertEqual(failing_modules, ['tools/llmtool/tests/test_alpha.py'])
        self.assertEqual((workflow_run_id, job_id), (RUN_ID, JOB_ID))
        self.assertFalse(unavailable)

    def test_check_output_naming_a_test_is_used_without_any_log(self):
        output = {'title': 'Linux CI failed',
                  'summary': 'FAIL: test_alpha_one (test_alpha.AlphaTests)'}
        run = _run(output=output)
        (excerpt, failing_tests, _modules, _run_id, _job_id, unavailable), fetch = (
            self.details({JOB_ID: CLEAN_TREE_LOG}, run=run))
        self.assertEqual(fetch.calls, [])
        self.assertEqual(excerpt, task_advance._ci_excerpt(run))
        self.assertEqual(failing_tests, ['test_alpha_one (test_alpha.AlphaTests)'])
        self.assertFalse(unavailable)

    def test_shard_test_failure_wins_over_a_later_step_failure(self):
        logs = {9101: TEST_STEP_LOG, JOB_ID: CLEAN_TREE_LOG}
        (excerpt, failing_tests, _modules, _run_id, job_id, _unavailable), fetch = (
            self.details(logs, shard_job_ids=(9101,)))
        self.assertEqual(fetch.calls, [9101])
        self.assertEqual(excerpt, task_advance._ci_log_excerpt(
            task_advance._ci_job_log_text(TEST_STEP_LOG)))
        self.assertEqual(failing_tests, ['test_alpha_one (test_alpha.AlphaTests)'])
        self.assertEqual(job_id, 9101)

    # The legacy details for a failed check with no output and no named test.
    LEGACY_UNAVAILABLE = ('', [], [], RUN_ID, JOB_ID, True)

    def test_nameless_test_failure_without_check_output_is_unchanged(self):
        result, fetch = self.details({JOB_ID: NAMELESS_TEST_LOG})
        self.assertEqual(result, self.LEGACY_UNAVAILABLE)
        self.assertEqual(fetch.calls, [JOB_ID])

    def test_nameless_test_failure_keeps_the_check_output_excerpt(self):
        run = _run(output={'title': 'Linux CI failed',
                           'summary': 'Process completed with exit code 5.'})
        result, fetch = self.details({JOB_ID: NAMELESS_TEST_LOG}, run=run)
        legacy_excerpt = task_advance._ci_excerpt(run)
        self.assertTrue(legacy_excerpt.strip())
        self.assertEqual(result, (legacy_excerpt, [], [], RUN_ID, JOB_ID, False))
        self.assertNotIn('failed_step=', result[0])
        self.assertEqual(fetch.calls, [JOB_ID])

    def test_multiline_test_wrappers_are_test_steps(self):
        for log in (LINUX_WRAPPER_LOG, MAC_WRAPPER_LOG):
            with self.subTest(first_line=log.splitlines()[0]):
                result, _fetch = self.details({JOB_ID: log})
                self.assertEqual(result, self.LEGACY_UNAVAILABLE)
                self.assertTrue(task_advance._ci_log_failed_step(
                    task_advance._ci_job_log_text(log))[3])

    def test_the_failed_step_is_classified_not_an_earlier_test_step(self):
        # CLEAN_TREE_LOG runs a passing unittest step before the failing step.
        failed = task_advance._ci_log_failed_step(
            task_advance._ci_job_log_text(CLEAN_TREE_LOG))
        self.assertEqual(failed[0], 'git diff --exit-code')
        self.assertFalse(failed[3])
        failed = task_advance._ci_log_failed_step(NAMELESS_TEST_LOG)
        self.assertEqual(failed[0], 'python -m pytest -q')
        self.assertTrue(failed[3])

    def test_nameless_shard_test_failure_does_not_promote_the_aggregate_step(self):
        logs = {9101: NAMELESS_TEST_LOG, JOB_ID: AGGREGATE_LOG}
        result, fetch = self.details(logs, shard_job_ids=(9101,))
        self.assertEqual(result, self.LEGACY_UNAVAILABLE)
        self.assertEqual(fetch.calls, [9101, JOB_ID])

    def test_any_nameless_shard_test_failure_keeps_the_legacy_details(self):
        logs = {9101: CLEAN_TREE_LOG, 9102: NAMELESS_TEST_LOG, JOB_ID: AGGREGATE_LOG}
        result, fetch = self.details(logs, shard_job_ids=(9101, 9102))
        self.assertEqual(result, self.LEGACY_UNAVAILABLE)
        self.assertEqual(fetch.calls, [9101, 9102, JOB_ID])


class StepExcerptChecksTests(_Base):
    def assert_bounded_prefix(self, excerpt, error_line):
        lines = excerpt.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], f'failed_job={CHECK} failed_step=git diff --exit-code')
        self.assertTrue(lines[1].startswith(OVERSIZED_PREFIX))
        self.assertGreater(len(lines[1]), len(OVERSIZED_PREFIX))
        self.assertTrue(error_line.startswith(lines[1]))
        self.assertLess(len(lines[1]), len(error_line))
        self.assertLessEqual(len(excerpt.encode('utf-8')), review_repair.CI_EXCERPT_MAX_BYTES)

    def test_oversized_ascii_error_line_keeps_a_bounded_prefix(self):
        error_line = OVERSIZED_PREFIX + 'working tree differs ' * 300
        self.assertGreater(len(error_line.encode('utf-8')), review_repair.CI_EXCERPT_MAX_BYTES)
        (excerpt, failing_tests, _modules, _run_id, job_id, unavailable), _fetch = (
            self.details({JOB_ID: _step_log(error_line)}))
        self.assert_bounded_prefix(excerpt, error_line)
        self.assertEqual((failing_tests, job_id), ([], JOB_ID))
        self.assertFalse(unavailable)

    def test_oversized_multibyte_error_line_keeps_a_utf8_safe_prefix(self):
        error_line = OVERSIZED_PREFIX + 'café 東京 ' * 600
        self.assertGreater(len(error_line.encode('utf-8')), review_repair.CI_EXCERPT_MAX_BYTES)
        (excerpt, _tests, _modules, _run_id, _job_id, unavailable), _fetch = self.details(
            {JOB_ID: _step_log(error_line)})
        self.assert_bounded_prefix(excerpt, error_line)
        self.assertNotIn('�', excerpt)
        self.assertFalse(unavailable)

    def test_utf8_prefix_never_splits_a_character(self):
        for limit in range(0, 12):
            with self.subTest(limit=limit):
                prefix = task_advance._ci_utf8_prefix('東京東京', limit)
                self.assertLessEqual(len(prefix.encode('utf-8')), limit)
                self.assertTrue('東京東京'.startswith(prefix))
                self.assertEqual(len(prefix), limit // 3)

    def test_step_excerpt_has_the_test_excerpt_byte_and_line_bound(self):
        body = [f'+changed line {index}' for index in range(3000)]
        log = '\n'.join(['##[group]Run ' + 'x' * 500, '##[endgroup]', *body, ERROR_LINE])
        (excerpt, _tests, _modules, _run_id, _job_id, unavailable), _fetch = self.details(
            {JOB_ID: log})
        max_lines = min(task_advance.repair_policy.ci_excerpt_max_lines(),
                        review_repair.CI_EXCERPT_MAX_LINES)
        lines = excerpt.splitlines()
        self.assertLessEqual(len(excerpt.encode('utf-8')), review_repair.CI_EXCERPT_MAX_BYTES)
        self.assertLessEqual(len(lines), max_lines)
        self.assertEqual(lines[0], f'failed_job={CHECK} failed_step=' + 'x' * 200)
        if max_lines >= 3:
            self.assertEqual(lines[1], ERROR_LINE)
            self.assertEqual(lines[-1], '+changed line 2999')
        self.assertFalse(unavailable)

    def test_step_excerpt_goes_through_the_same_screen(self):
        screen = task_submission_cli._screen_text
        with patch.object(task_submission_cli, '_screen_text', wraps=screen) as spy:
            (excerpt, *_rest), _fetch = self.details({JOB_ID: CLEAN_TREE_LOG})
        spy.assert_any_call(excerpt, review_repair.CI_EXCERPT_MAX_BYTES + 1024)

    def test_a_screen_refusal_of_the_step_excerpt_is_not_swallowed(self):
        def refuse(value, limit):
            if 'failed_step=' in value:
                error = LLMToolError('refused by the injected screen')
                error.code = 'DELEGATE_TEXT_SENSITIVE'
                raise error
            return value

        with patch.object(task_submission_cli, '_screen_text', side_effect=refuse):
            with self.assertRaises(LLMToolError) as caught:
                self.details({JOB_ID: CLEAN_TREE_LOG})
        self.assertEqual(caught.exception.code, 'DELEGATE_TEXT_SENSITIVE')


class ConsumerTests(_Base):
    def ci_failure(self, log=CLEAN_TREE_LOG):
        """The ci_failure dict the drive builds for the PR #3545 shape (or log)."""
        captured = {}

        def repair_review_call(**kwargs):
            captured.update(kwargs)
            return {'status': 'DISPATCHED'}

        run = _run(name=review_repair.CI_REPAIR_CHECKS[0])
        fetch = _Fetch({JOB_ID: log})
        with patch.object(task_advance, '_same_out_of_write_failure', return_value=None), \
                patch.object(task_advance, '_test_family_used_up', return_value=False):
            step, codes, result = task_advance._route_ci_failure(
                store=None, record={'task_id': ROOT_TASK}, task_id=ROOT_TASK,
                executor_task=D6, number=41,
                d6={'result_head': HEAD, 'root': str(self.root)},
                related={'repair_claims': []}, run=run, fail_code='LINUX_CI_FAILED',
                github_get=lambda path: {}, repair_review_call=repair_review_call,
                job_log_fetch=fetch)
        self.assertEqual((step, codes, result), ('CI_FAILED', [], {'status': 'DISPATCHED'}))
        self.assertEqual(fetch.calls, [JOB_ID])
        return captured['ci_failure']

    def packet(self, log=CLEAN_TREE_LOG):
        return review_repair._ci_failure({'task_id': ROOT_TASK}, executor_task=D6,
                                         pr_number=41, ci_failure=self.ci_failure(log))

    def test_final_packet_keeps_part_of_an_oversized_error_line(self):
        check = review_repair.CI_REPAIR_CHECKS[0]
        for filler in ('working tree differs ', 'café 東京 '):
            error_line = OVERSIZED_PREFIX + filler * 600
            with self.subTest(filler=filler):
                packet, identity_sha = self.packet(_step_log(error_line))
                text = packet['reviewer_text_excerpt_untrusted_data']
                lines = text.splitlines()
                self.assertIn(f'failed_job={check} failed_step=git diff --exit-code', lines)
                self.assertIn(OVERSIZED_PREFIX + filler.strip(), text)
                self.assertNotIn('Failure details unavailable.', text)
                self.assertEqual(start_failure._ci_identity_sha256(packet), identity_sha)
                self.assertEqual(task_submission_cli._validate_repair_packet(packet), packet)

    def test_nameless_test_failure_packet_is_unchanged(self):
        packet, _identity = self.packet(NAMELESS_TEST_LOG)
        text = packet['reviewer_text_excerpt_untrusted_data']
        self.assertIn('Failure details unavailable.', text)
        self.assertNotIn('failed_step=', text)

    def test_drive_hands_the_step_details_to_the_repair(self):
        failure = self.ci_failure()
        self.assertTrue(set(failure) <= (review_repair._CI_FAILURE_FIELDS |
                                         review_repair._CI_FAILURE_OPTIONAL_FIELDS))
        self.assertTrue(failure['excerpt'].startswith(
            f'failed_job={review_repair.CI_REPAIR_CHECKS[0]} failed_step=git diff --exit-code'))
        self.assertEqual((failure['workflow_run_id'], failure['job_id']), (RUN_ID, JOB_ID))
        self.assertFalse(failure['details_unavailable'])

    def test_review_repair_builds_the_packet_from_the_step_details(self):
        packet, identity_sha = self.packet()
        text = packet['reviewer_text_excerpt_untrusted_data']
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith(review_repair.CI_PACKET_HEADER + ' '))
        self.assertIn(f'workflow_run={RUN_ID} job={JOB_ID}', lines)
        self.assertIn('failing_tests=unavailable', lines)
        self.assertIn(f'failed_job={review_repair.CI_REPAIR_CHECKS[0]} '
                      'failed_step=git diff --exit-code', lines)
        self.assertIn(ERROR_LINE, lines)
        self.assertNotIn('Failure details unavailable.', text)
        self.assertRegex(identity_sha, r'\A[0-9a-f]{64}\Z')

    def test_start_failure_verification_binds_the_ci_identity(self):
        packet, identity_sha = self.packet()
        self.assertEqual(start_failure._ci_identity_sha256(packet), identity_sha)
        claim = {'executor_task': D6, 'pr': 41, 'head_sha': HEAD, 'version': 1,
                 'attempt': 1, 'state': 'DISPATCHED', 'comment_id': None,
                 'packet_sha256': identity_sha, 'family': 'pr-41-ec2'}
        root = {'task_id': ROOT_TASK}
        self.assertTrue(start_failure.repair_packet_matches(packet, claim, root))
        # A CI packet is never bound by the ordinary digest of the packet.
        plain = dict(claim, packet_sha256=start_failure._sha256_text(
            start_failure.canonical(packet)))
        self.assertFalse(start_failure.repair_packet_matches(packet, plain, root))

    def test_stored_packet_decodes_and_passes_the_launch_check(self):
        packet, _identity = self.packet()
        self.assertEqual(start_failure.decode_repair_packet(start_failure.canonical(packet)),
                         packet)
        self.assertEqual(task_submission_cli._validate_repair_packet(packet), packet)


if __name__ == '__main__':
    unittest.main()
