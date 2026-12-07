"""A1 adapter interface tests for treeguard.policy (issue #2787).

Found by standard-library unittest discovery of this directory without a
package marker file. Uses only the standard library, starts no process,
needs no Git executable, no network and no file, and creates no file or
directory anywhere (so nothing in the source tree or home directory).
"""

import sys
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE.parent) not in sys.path:
    sys.path.insert(0, str(_HERE.parent))

from treeguard.policy import (  # noqa: E402
    REASON_DEFAULT_DENY,
    REASON_POLICY_NOT_DECISION,
    REASON_POLICY_RAISED,
    Decision,
    DefaultDenyPolicy,
    EvidenceContext,
    EvidenceContextError,
    Policy,
    evaluate_policy,
)

CONTEXT = EvidenceContext('owner/repo', 'worktree-a', 'HEAD123', 'commit')


class EvidenceContextTests(unittest.TestCase):
    def test_carries_repository_worktree_head_and_action_as_strings(self):
        for value, part in (
                ('owner/repo', CONTEXT.repository),
                ('worktree-a', CONTEXT.worktree),
                ('HEAD123', CONTEXT.head),
                ('commit', CONTEXT.action)):
            self.assertIs(type(value), str)
            self.assertEqual(value, part)

    def test_cannot_be_changed_after_it_is_built(self):
        with self.assertRaises(Exception):
            CONTEXT.repository = 'other/repo'
        with self.assertRaises(Exception):
            CONTEXT.action = None
        self.assertEqual(CONTEXT.repository, 'owner/repo')
        self.assertEqual(CONTEXT.action, 'commit')
        self.assertEqual(CONTEXT, CONTEXT)

    def test_missing_part_is_refused_in_a_defined_way(self):
        parts = dict(repository='r', worktree='w', head='h', action='a')
        for name in ('repository', 'worktree', 'head', 'action'):
            with self.subTest(part=name):
                args = dict(parts)
                del args[name]
                with self.assertRaises(EvidenceContextError):
                    EvidenceContext(**args)
                kwargs = dict(parts)
                kwargs[name] = None
                with self.assertRaises(EvidenceContextError):
                    EvidenceContext(**kwargs)
        with self.assertRaises(EvidenceContextError):
            EvidenceContext()

    def test_empty_part_is_refused(self):
        parts = dict(repository='r', worktree='w', head='h', action='a')
        for name in parts:
            with self.subTest(part=name):
                bad = dict(parts)
                bad[name] = ''
                with self.assertRaises(EvidenceContextError):
                    EvidenceContext(**bad)

    def test_non_string_part_is_refused(self):
        parts = dict(repository='r', worktree='w', head='h', action='a')
        for name in parts:
            with self.subTest(part=name):
                for bad_value in (None, 123, b'bytes', ['x'], object()):
                    bad = dict(parts)
                    bad[name] = bad_value
                    with self.assertRaises(EvidenceContextError):
                        EvidenceContext(**bad)


class DecisionTests(unittest.TestCase):
    def test_allowed_value(self):
        decision = Decision(True, 'ALLOWED_REASON')
        self.assertIs(decision.allowed, True)
        self.assertIs(decision.denied, False)

    def test_denied_value(self):
        decision = Decision(False, 'DENIED_REASON')
        self.assertIs(decision.allowed, False)
        self.assertIs(decision.denied, True)

    def test_carries_a_stable_upper_case_reason_string(self):
        decision = Decision(False, 'DENIED_REASON')
        self.assertIs(type(decision.reason), str)
        self.assertEqual(decision.reason, 'DENIED_REASON')
        self.assertEqual(decision.reason, decision.reason.upper())

    def test_lower_case_reason_is_refused(self):
        with self.assertRaises(ValueError):
            Decision(False, 'denied reason')
        with self.assertRaises(ValueError):
            Decision(True, 'mixedCase')

    def test_missing_or_empty_reason_is_refused(self):
        with self.assertRaises(ValueError):
            Decision(False)
        with self.assertRaises(ValueError):
            Decision(False, '')
        with self.assertRaises(ValueError):
            Decision(False, None)
        with self.assertRaises(ValueError):
            Decision(False, 7)

    def test_non_bool_allowed_is_refused(self):
        for bad in (None, 'yes', 0, 1, 'False'):
            with self.subTest(value=bad):
                with self.assertRaises(TypeError):
                    Decision(bad, 'REASON')

    def test_cannot_be_changed_after_it_is_built(self):
        decision = Decision(False, 'DENIED_REASON')
        with self.assertRaises(Exception):
            decision.allowed = True
        self.assertIs(decision.allowed, False)

    def test_a_decision_is_a_value_of_that_type_only(self):
        class _SubDecision(Decision):
            def __init__(self):
                super().__init__(True, 'SUB_DECISION')

        sub = _SubDecision()
        self.assertIsInstance(sub, Decision)
        self.assertIs(type(sub), _SubDecision)
        policy = lambda context: sub  # noqa: E731
        result = evaluate_policy(policy, CONTEXT)
        self.assertIs(result.allowed, False)
        self.assertEqual(result.reason, REASON_POLICY_NOT_DECISION)


class PolicyInterfaceTests(unittest.TestCase):
    def test_policy_is_the_interface_a_policy_implements(self):
        self.assertIsInstance(DefaultDenyPolicy(), Policy)

    def test_default_policy_is_denied_with_one_fixed_reason(self):
        policy = DefaultDenyPolicy()
        contexts = [
            CONTEXT,
            EvidenceContext('owner/other', 'wt-b', 'HEAD456', 'merge'),
            EvidenceContext('solo/repo', 'wt-c', 'HEAD789', 'push'),
        ]
        for context in contexts:
            with self.subTest(repository=context.repository):
                result = policy.evaluate(context)
                self.assertIs(type(result), Decision)
                self.assertIs(result.allowed, False)
                self.assertEqual(result.reason, REASON_DEFAULT_DENY)
        first = policy.evaluate(CONTEXT)
        second = policy.evaluate(CONTEXT)
        self.assertEqual(first.reason, second.reason)

    def test_reasons_are_plain_strings_defined_in_this_module(self):
        import treeguard.policy as policy_module

        for name in ('REASON_DEFAULT_DENY',
                     'REASON_POLICY_NOT_DECISION',
                     'REASON_POLICY_RAISED'):
            reason = getattr(policy_module, name)
            self.assertIs(type(reason), str)
            self.assertTrue(reason)
            self.assertEqual(reason, reason.upper())
        self.assertEqual(policy_module.REASON_DEFAULT_DENY,
                         REASON_DEFAULT_DENY)

    def test_unimplemented_policy_interface_raises(self):
        class _UnimplementedPolicy(Policy):
            pass

        with self.assertRaises(NotImplementedError):
            _UnimplementedPolicy().evaluate(CONTEXT)


class EvaluatePolicyTests(unittest.TestCase):
    def assert_denied_with(self, result, reason):
        self.assertIs(type(result), Decision)
        self.assertIs(result.allowed, False)
        self.assertEqual(result.reason, reason)

    def test_non_decision_answers_are_denied_with_their_own_reason(self):
        for answer in (True, False, {'allowed': True}, 'yes', None, 0):
            with self.subTest(answer=answer):
                policy = lambda context, answer=answer: answer  # noqa: E731
                self.assert_denied_with(evaluate_policy(policy, CONTEXT),
                                        REASON_POLICY_NOT_DECISION)

    def test_a_raising_policy_is_denied_with_its_own_reason(self):
        def _boom(context):
            raise RuntimeError('synthetic')

        self.assert_denied_with(evaluate_policy(_boom, CONTEXT),
                                REASON_POLICY_RAISED)

        def _boom_again(context):
            raise ValueError('synthetic')

        self.assert_denied_with(evaluate_policy(_boom_again, CONTEXT),
                                REASON_POLICY_RAISED)

    def test_every_raising_policy_is_denied_with_its_own_reason(self):
        for raised in (RuntimeError('synthetic'), ValueError('synthetic'),
                       SystemExit(1), KeyboardInterrupt(),
                       GeneratorExit()):
            def _raises(context, raised=raised):
                raise raised

            with self.subTest(raised=type(raised).__name__):
                self.assert_denied_with(evaluate_policy(_raises, CONTEXT),
                                        REASON_POLICY_RAISED)

        class _SystemExitPolicy(Policy):
            def evaluate(self, context):
                raise SystemExit(1)

        self.assert_denied_with(evaluate_policy(_SystemExitPolicy(), CONTEXT),
                                REASON_POLICY_RAISED)

    def test_only_an_allowed_decision_value_gives_an_allowed_result(self):
        def _allow(context):
            return Decision(True, 'ALLOWED_BY_POLICY')

        result = evaluate_policy(_allow, CONTEXT)
        self.assertIs(type(result), Decision)
        self.assertIs(result.allowed, True)
        self.assertEqual(result.reason, 'ALLOWED_BY_POLICY')

    def test_a_denied_decision_value_from_the_policy_is_kept(self):
        def _deny(context):
            return Decision(False, 'DENIED_BY_POLICY')

        result = evaluate_policy(_deny, CONTEXT)
        self.assertIs(result.allowed, False)
        self.assertEqual(result.reason, 'DENIED_BY_POLICY')

    def test_default_policy_instance_runs_through_evaluate_policy(self):
        self.assert_denied_with(evaluate_policy(DefaultDenyPolicy(), CONTEXT),
                                REASON_DEFAULT_DENY)

    def test_a_policy_implementation_instance_allows(self):
        class _AllowingPolicy(Policy):
            def evaluate(self, context):
                return Decision(True, 'ALLOWED_BY_POLICY_INSTANCE')

        policy = _AllowingPolicy()
        self.assertIsInstance(policy, Policy)
        result = evaluate_policy(policy, CONTEXT)
        self.assertIs(type(result), Decision)
        self.assertIs(result.allowed, True)
        self.assertEqual(result.reason, 'ALLOWED_BY_POLICY_INSTANCE')

    def test_a_policy_implementation_instance_denies(self):
        class _DenyingPolicy(Policy):
            def evaluate(self, context):
                return Decision(False, 'DENIED_BY_POLICY_INSTANCE')

        result = evaluate_policy(_DenyingPolicy(), CONTEXT)
        self.assertIs(result.allowed, False)
        self.assertEqual(result.reason, 'DENIED_BY_POLICY_INSTANCE')

    def test_a_policy_implementation_instance_that_raises_is_denied(self):
        class _RaisingPolicy(Policy):
            def evaluate(self, context):
                raise RuntimeError('synthetic')

        self.assert_denied_with(evaluate_policy(_RaisingPolicy(), CONTEXT),
                                REASON_POLICY_RAISED)

    def test_evaluate_policy_works_for_any_callable_policy(self):
        def _plain_function_policy(context):
            self.assertIs(context, CONTEXT)
            return Decision(True, 'ALLOWED_BY_PLAIN_FUNCTION')

        result = evaluate_policy(_plain_function_policy, CONTEXT)
        self.assertIs(result.allowed, True)
        self.assertEqual(result.reason, 'ALLOWED_BY_PLAIN_FUNCTION')
        self.assert_denied_with(
            evaluate_policy(DefaultDenyPolicy().evaluate, CONTEXT),
            REASON_DEFAULT_DENY)


if __name__ == '__main__':
    unittest.main()
