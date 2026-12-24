"""#2793: the refusal after the one repair of a project's pull request names the way on.

The fixtures are those of the two repair modules: a throwaway project with real
protected Git, and stand-ins for GitHub, the push, the Developer and the
Reviewer. Every assertion compares the whole answer of the plan and of the step.
"""

import copy
from unittest import mock

from llmtool import task_advance

import test_project_publish_advance_2793 as base
import test_project_review_repair_2793 as formal
import test_project_security_repair_2793 as security

CHAIN = task_advance.PROJECT_REPAIR_CHAIN_UNSUPPORTED
WAY_ON = (' Go on in a new Task: make it from the present target branch main and take the '
          'findings into its goal. After that this pull request can be closed.')
SECOND_FAILURE = (
    'The review of pull request #17 failed again ({}). The one repair of this pull request '
    'is used and nothing was merged. The findings are in the {}.' + WAY_ON)
NO_CHANGE = (
    'The one repair of pull request #17 ended without a usable change. The repair published '
    'nothing and nothing was merged. The findings are those of the review that failed before '
    'it.' + WAY_ON)


class _EndMixin:
    def assert_end(self, message):
        """Plan and step give the same refusal; nothing is started or stored."""
        extra = {} if message is None else {'message': message}
        before = copy.deepcopy(self.records)
        calls = [double.call_count for double in (self.delegate, self.push, self.dispatch)]
        planned = task_advance.plan_advance(task_id=base.TASK_ID, store=self.db)
        self.assertEqual(planned, dict(
            task_id=base.TASK_ID, plan=True, advisory=True, step='REFUSED',
            codes=[CHAIN], **extra))
        self.assertEqual(self.step(), dict(
            task_id=base.TASK_ID, step='REFUSED', result=None, next='REFUSED',
            codes=[CHAIN], acked=[], **extra))
        self.assertEqual(self.records, before)
        self.assertEqual([double.call_count for double in (
            self.delegate, self.push, self.dispatch)], calls)
        self.assertTrue(all(call[3] == 'GET' for call in self.calls))


class FormalRepairEndTests(_EndMixin, formal.ProjectRepairTests):
    # The chain has its own module; only its fixture is used here.
    test_one_repair_pass_and_merge_on_same_pull = None
    test_second_fail_and_extra_members_stop = None

    def test_second_formal_failure(self):
        self.republish()
        self.verdict('FAIL')
        self.assert_end(SECOND_FAILURE.format(
            'formal review version 2', 'review of the pull request'))
        # A stored result of another contract does not fit: the cause is not known.
        result = self.root['review_dispatch_claim'][-1]['review_result']
        with mock.patch.dict(result, contract_digest='c' * 64):
            self.assert_end(None)

    def test_repair_without_a_usable_change(self):
        self.assertEqual(self.step()['step'], 'REPAIR_REVIEW')
        claim, = self.root['review_repair_claims']
        developer = self.records[claim['repair_task_id']]['developer']
        for state, artifact, message in (
                ('DEVELOPER_UNAVAILABLE', None, NO_CHANGE),
                ('DEVELOPER_OUTPUT_REJECTED', None, NO_CHANGE),
                ('DEVELOPER_RESPONDED', '', NO_CHANGE),
                ('DEVELOPER_OUTCOME_UNKNOWN', None, None)):
            with self.subTest(state=state), mock.patch.dict(
                    developer, state=state, artifact=artifact, artifact_format='unified_diff'):
                self.assert_end(message)


class SecurityRepairEndTests(_EndMixin, security.ProjectSecurityRepairTests):
    # The chain has its own module; only its fixture is used here.
    test_whole_way_with_the_formal_review_required = None
    test_whole_way_with_the_formal_review_not_required = None
    test_a_second_fail_is_refused = None
    test_a_repair_that_does_not_fit_its_review_is_refused = None
    test_only_a_completed_bound_fail_starts_a_repair = None
    test_the_repair_command_does_the_same_repair = None

    def test_second_security_failure(self):
        self.setting.return_value = False
        self.repair_and_publish()
        self.security('FAIL')
        for required in (False, True):
            with self.subTest(required=required):
                self.setting.return_value = required
                self.assert_end(SECOND_FAILURE.format(
                    'security review version 92', 'stored result of that review'))
