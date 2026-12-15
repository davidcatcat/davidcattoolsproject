"""The withdrawn-security-findings command names a registered dispatch action.

A security FAIL at the head with every blocking finding withdrawn tells the PM
to dispatch a new security review. The printed command must name the CLI action
that really dispatches a review and accept every argument it prints.
Placeholder ids only; no credential-shaped text (Owner #763 A).
"""

import shlex
import unittest
from unittest.mock import patch

from llmtool import cli, task_advance, task_submission_cli
import test_advance_records_security_fix_3842 as security
import test_task_advance as advance


def setUpModule():
    security.setUpModule()
    advance.setUpModule()


def tearDownModule():
    advance.tearDownModule()
    security.tearDownModule()


class WithdrawnSecurityCommandTests(unittest.TestCase):
    setUp = security.AdvanceRecordsSecurityFixTests.setUp
    _advance = security.AdvanceRecordsSecurityFixTests._advance

    def _withdrawn_result(self):
        security._seed(self.real)
        security._manual_review_result(self.real)
        record = self.real.get(security.TASK)
        record['review_disputes'] = [{
            'finding_id': 'F1', 'state': 'RULED', 'pr': security.PR,
            'head_sha': security.HEAD, 'review_version': 91,
            'ruling': {'outcome': 'WITHDRAWN', 'head_sha': security.HEAD,
                       'review_version': 91},
        }]
        with patch.object(self.store, 'get', return_value=record):
            return self._advance(), record

    def test_printed_command_names_dispatch_with_bindings(self):
        result, record = self._withdrawn_result()
        self.assertEqual(result['step'], task_advance.REVIEW_SECURITY_NOT_PASS)
        self.assertTrue(all(
            not (type(item) is dict and item.get('pr') == security.PR and
                 item.get('head_sha') == security.HEAD and
                 item.get('review_kind') == 'formal')
            for item in record['review_dispatch_claim']))
        command = (f'llmtool task review-dispatch {security.TASK} '
                   f'--executor-task {security.EXECUTOR} --pr {security.PR} '
                   f'--version 92')
        self.assertEqual(result['next'], command)
        self.assertEqual(result['result']['next_step'], command)
        self.assertIn(command, result['result']['message'])

    def test_printed_action_is_registered_and_accepts_printed_arguments(self):
        result, _record = self._withdrawn_result()
        argv = shlex.split(result['next'])
        self.assertEqual(argv[:2], ['llmtool', 'task'])
        action = argv[2]
        self.assertIn(action, cli.TASK_ACTIONS)
        handler, _needs_fresh = cli.TASK_ACTIONS[action]
        self.assertTrue(callable(getattr(task_submission_cli, handler)))
        parsed = cli.parser_for_cli().parse_args(argv[1:])
        self.assertEqual(parsed.command, 'task')
        self.assertEqual(parsed.action, action)
        self.assertEqual(parsed.task_id, security.TASK)
        self.assertEqual(parsed.executor_task, security.EXECUTOR)
        self.assertEqual(parsed.pr, security.PR)
        self.assertEqual(parsed.version, 92)
        self.assertTrue(handler)


if __name__ == '__main__':
    unittest.main()
