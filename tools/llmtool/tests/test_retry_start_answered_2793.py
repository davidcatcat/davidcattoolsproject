"""#2793: `task retry-start` says that the account did not answer only when this
restart's Developer did not answer.

What runs for real: run_task_retry_start, run_task_claude_delegate and, for the
project Task, run_task_direct_result_event up to its refused test step, through
the #2188 harness (test_task_retry_start). The route runner and the Git and
registration reads are stand-ins; no AI, Git or test process is started.

Test data (Owner #763 A): plain English prose and SHA digests of fixed prose
only. No credential-shaped strings.
"""

import io
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

try:
    import test_task_retry_start as base
except ImportError:
    from tests import test_task_retry_start as base

from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError

# Plain words: no digest, number or temporary path can hold this text.
SENTENCE = 'the account did not answer'
LINE = 'llmtool: retry-start failed; ' + SENTENCE + '\n'
# The harness replaces this function; the project test runs the real one.
RESULT_EVENT = cli.run_task_direct_result_event


class RetryStartAnsweredTests(unittest.TestCase):
    setUp = base.TaskRetryStartTests.setUp
    first_delegate = base.TaskRetryStartTests.first_delegate
    started_task = base.TaskRetryStartTests.started_task
    quota_stopped = base.TaskRetryStartTests.quota_stopped
    retry = base.TaskRetryStartTests.retry

    def restart(self, record, *, route=None):
        """(exit status, printed errors, Developer stored afterwards)."""
        errors = io.StringIO()
        with redirect_stderr(errors):
            status, route = self.retry(record['task_id'], route=route)
        self.assertEqual(len(route.requests), 1)
        return status, errors.getvalue(), self.store.records[record['task_id']]['developer']

    def test_an_answered_restart_in_a_project_does_not_print_the_sentence(self):
        record = self.quota_stopped(self.started_task(
            pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                              'base_url': None}))
        collected = {'source_sha': base.HEAD, 'result_head': None,
                     'diff_sha256': base._sha256(base.DIFF), 'changed_paths': [base.WRITE],
                     'root': base.ROOT, 'common_dir': base.COMMON, 'branch': base.BRANCH}
        with patch.object(cli, 'run_task_direct_result_event', RESULT_EVENT), \
                patch.object(cli.skill_gate, 'check_completion', return_value=None), \
                patch.object(cli, '_result_project_gate', return_value=True), \
                patch.object(cli.task_completion, 'collect_executor_worktree_result',
                             return_value=collected):
            status, errors, developer = self.restart(record)
        self.assertEqual(status, 1)
        self.assertEqual((developer['state'], developer['error_code']),
                         ('DEVELOPER_RESPONDED', None))
        self.assertEqual(developer['direct_result_callback']['missing_gates'],
                         ['PROJECT_TESTS_NOT_WIRED'])
        self.assertNotIn(SENTENCE, errors)

    def test_an_error_after_the_answer_keeps_its_own_text(self):
        record = self.quota_stopped(self.started_task())
        refusal = LLMToolError('verified direct result could not be persisted')
        with patch.object(cli, 'run_task_direct_result_event', side_effect=refusal), \
                self.assertRaises(LLMToolError) as raised:
            self.restart(record)
        self.assertIs(raised.exception, refusal)

    def test_a_restart_whose_account_failed_again_prints_the_sentence(self):
        record = self.quota_stopped(self.started_task())
        status, errors, developer = self.restart(
            record, route=base.Route(error='CLAUDE_QUOTA_EXHAUSTED'))
        self.assertEqual(status, 1)
        self.assertEqual((developer['state'], developer['error_code']),
                         ('BLOCKED', 'CLAUDE_QUOTA_EXHAUSTED'))
        self.assertEqual(errors, LINE)

    def test_the_sentence_is_printed_when_the_stored_developer_does_not_show_the_answer(self):
        def unreadable(record):
            stack.enter_context(patch.object(
                self.store, 'get', side_effect=LLMToolError('task not found')))

        def replaced(record):
            developer = self.store.get(record['task_id'])['developer']
            self.store.force(record['task_id'], developer=dict(
                developer, assignment_id=base.task_store.new_id()))

        def with_error_code(record):
            developer = self.store.get(record['task_id'])['developer']
            self.store.force(record['task_id'], developer=dict(
                developer, error_code='CLAUDE_RESULT_UNKNOWN'))

        for after_answer in (unreadable, replaced, with_error_code):
            with self.subTest(after_answer=after_answer.__name__), base.ExitStack() as stack:
                record = self.quota_stopped(self.started_task())

                def result_event(*_args, **_kwargs):
                    after_answer(record)
                    return 1

                stack.enter_context(patch.object(
                    cli, 'run_task_direct_result_event', side_effect=result_event))
                status, errors, developer = self.restart(record)
                self.assertEqual(status, 1)
                self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
                self.assertEqual(errors, LINE)


if __name__ == '__main__':
    unittest.main()
