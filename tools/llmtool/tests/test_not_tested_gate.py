"""Tests for the pure ``NOT_TESTED`` gate status builder."""

import unittest
from unittest import mock

from llmtool.merge_gate_decision import (
    MERGE_ALLOWED,
    MERGE_KIND_AUTOMATIC,
    MERGE_KIND_MANUAL,
    ConfiguredCheck,
    FormalPass,
    HumanAcceptance,
    decide_merge_gate,
)
from llmtool.not_tested_gate import build_not_tested_status
from llmtool.not_tested_record import NotTestedRecordError

PROJECT = 'demo-project'
HEAD = 'a' * 40
SCOPE = 'synthetic scope'
REASON = 'synthetic reason'


def _formal_pass():
    return FormalPass(passed=True, head=HEAD)


def _gate(status, merge_kind=MERGE_KIND_MANUAL,
          configured_checks=(), human_acceptance=None):
    return decide_merge_gate(
        merge_kind=merge_kind,
        project=PROJECT,
        head=HEAD,
        formal_pass=_formal_pass(),
        configured_checks=configured_checks,
        required_checks=(),
        not_tested=status,
        human_acceptance=human_acceptance,
    )


class NotTestedStatusTests(unittest.TestCase):
    def test_empty_checks_builds_active_status_from_record(self):
        with mock.patch('builtins.open', side_effect=AssertionError('I/O')):
            status = build_not_tested_status([], SCOPE, REASON)
        self.assertTrue(status.active)
        self.assertEqual(status.scope, SCOPE)
        self.assertEqual(status.reason, REASON)

    def test_empty_checks_automatic_merge_is_refused(self):
        status = build_not_tested_status([], SCOPE, REASON)
        decision = _gate(status, merge_kind=MERGE_KIND_AUTOMATIC)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.code, 'NOT_TESTED_AUTO_MERGE_FORBIDDEN')

    def test_empty_checks_manual_merge_accepts_authorized_human_acceptance(self):
        status = build_not_tested_status([], SCOPE, REASON)
        acceptance = HumanAcceptance(
            accepted=True, project=PROJECT, head=HEAD, authorized=True
        )
        decision = _gate(status, human_acceptance=acceptance)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.code, MERGE_ALLOWED)

    def test_empty_checks_manual_merge_without_acceptance_is_refused(self):
        status = build_not_tested_status([], SCOPE, REASON)
        decision = _gate(status)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.code, 'HUMAN_ACCEPTANCE_MISSING')

    def test_configured_checks_yield_inactive_status_and_no_record(self):
        checks = [ConfiguredCheck(name='unit', mode='local', tests=['test_x'])]
        with mock.patch(
            'llmtool.not_tested_gate.build_not_tested_record',
            side_effect=AssertionError('record built'),
        ):
            status = build_not_tested_status(checks, SCOPE, REASON)
        self.assertFalse(status.active)
        self.assertIsNone(status.scope)
        self.assertIsNone(status.reason)
        decision = _gate(status, configured_checks=checks)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.code, 'REQUIRED_CHECK_MISSING')

    def test_configured_checks_ignore_scope_and_reason(self):
        checks = [ConfiguredCheck(name='unit', mode='remote', tests=['test_y'])]
        status = build_not_tested_status(checks, '', '')
        self.assertFalse(status.active)

    def test_record_builder_scope_refusal_passes_through_without_values(self):
        marker = 'synthetic-value-marker'
        with mock.patch('builtins.open', side_effect=AssertionError('I/O')):
            with self.assertRaises(NotTestedRecordError) as caught:
                build_not_tested_status([], '   ', marker)
        self.assertEqual(caught.exception.code, 'NOT_TESTED_SCOPE_INVALID')
        self.assertEqual(str(caught.exception), 'NOT_TESTED_SCOPE_INVALID')
        self.assertNotIn(marker, str(caught.exception))

    def test_record_builder_reason_refusal_passes_through(self):
        with self.assertRaises(NotTestedRecordError) as caught:
            build_not_tested_status([], SCOPE, '')
        self.assertEqual(caught.exception.code, 'NOT_TESTED_REASON_INVALID')


if __name__ == '__main__':
    unittest.main()
