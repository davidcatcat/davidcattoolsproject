"""Tests for the pure external write consent gate."""

import builtins
import os
import unittest
from unittest.mock import patch

from llmtool.external_write_authorization import (
    ALLOWED_OPERATIONS,
    REFUSE_MALFORMED_RECORD,
    REFUSE_OPERATION_NOT_LISTED,
    REFUSE_PROJECT_MISMATCH,
    REFUSE_TRUST_MISMATCH,
    RESULT_ALLOWED,
)
from llmtool.external_write_gate import (
    REFUSE_CONSENT_MISSING,
    gate_external_write,
)
from llmtool.write_operation_class import REFUSE_UNKNOWN_ACTION

_DIGEST_A = 'a' * 64
_DIGEST_B = 'b' * 64
_PROJECT_A = 'proj-alpha'
_PROJECT_B = 'proj-beta'


def _make_record(
    project_id=_PROJECT_A,
    trust_sha256=_DIGEST_A,
    operations=None,
    confirmed=True,
):
    return {
        'project_id': project_id,
        'trust_sha256': trust_sha256,
        'operations': (
            list(sorted(ALLOWED_OPERATIONS))
            if operations is None
            else operations
        ),
        'confirmed': confirmed,
    }


class ExternalWriteGateTests(unittest.TestCase):
    def test_table_driven_write_actions_and_refusals(self):
        cases = [
            # Every write action class allowed with matching consent record.
            ('git_push', _PROJECT_A, _DIGEST_A, _make_record(operations=['branch_push']), RESULT_ALLOWED),
            ('pr_create', _PROJECT_A, _DIGEST_A, _make_record(operations=['pull_request_write']), RESULT_ALLOWED),
            ('pr_edit', _PROJECT_A, _DIGEST_A, _make_record(operations=['pull_request_write']), RESULT_ALLOWED),
            ('pr_comment', _PROJECT_A, _DIGEST_A, _make_record(operations=['pull_request_write']), RESULT_ALLOWED),
            ('issue_create', _PROJECT_A, _DIGEST_A, _make_record(operations=['issue_write']), RESULT_ALLOWED),
            ('issue_edit', _PROJECT_A, _DIGEST_A, _make_record(operations=['issue_write']), RESULT_ALLOWED),
            ('issue_comment', _PROJECT_A, _DIGEST_A, _make_record(operations=['issue_write']), RESULT_ALLOWED),
            ('pr_merge', _PROJECT_A, _DIGEST_A, _make_record(operations=['merge']), RESULT_ALLOWED),
            # Unknown and read-only actions refuse with REFUSE_UNKNOWN_ACTION, even with no record.
            ('fetch', _PROJECT_A, _DIGEST_A, None, REFUSE_UNKNOWN_ACTION),
            ('view', _PROJECT_A, _DIGEST_A, _make_record(), REFUSE_UNKNOWN_ACTION),
            ('list', _PROJECT_A, _DIGEST_A, None, REFUSE_UNKNOWN_ACTION),
            ('unknown_action', _PROJECT_A, _DIGEST_A, _make_record(), REFUSE_UNKNOWN_ACTION),
            ('', _PROJECT_A, _DIGEST_A, _make_record(), REFUSE_UNKNOWN_ACTION),
            (None, _PROJECT_A, _DIGEST_A, _make_record(), REFUSE_UNKNOWN_ACTION),
            # Missing record for a write action refuses with REFUSE_CONSENT_MISSING.
            ('git_push', _PROJECT_A, _DIGEST_A, None, REFUSE_CONSENT_MISSING),
            ('pr_merge', _PROJECT_A, _DIGEST_A, None, REFUSE_CONSENT_MISSING),
            # Lapsed trust digest refuses with REFUSE_TRUST_MISMATCH.
            ('git_push', _PROJECT_A, _DIGEST_B, _make_record(trust_sha256=_DIGEST_A), REFUSE_TRUST_MISMATCH),
            # Wrong project refuses with REFUSE_PROJECT_MISMATCH.
            ('git_push', _PROJECT_B, _DIGEST_A, _make_record(project_id=_PROJECT_A), REFUSE_PROJECT_MISMATCH),
            # Operation not listed in record refuses with REFUSE_OPERATION_NOT_LISTED.
            ('pr_merge', _PROJECT_A, _DIGEST_A, _make_record(operations=['branch_push']), REFUSE_OPERATION_NOT_LISTED),
            # Malformed or unconfirmed record refuses with REFUSE_MALFORMED_RECORD.
            ('git_push', _PROJECT_A, _DIGEST_A, {}, REFUSE_MALFORMED_RECORD),
            ('git_push', _PROJECT_A, _DIGEST_A, _make_record(confirmed=False), REFUSE_MALFORMED_RECORD),
        ]
        for action, project_key, trust_sha256, record, expected in cases:
            with self.subTest(action=action, expected=expected):
                result = gate_external_write(
                    action, project_key, trust_sha256, record
                )
                self.assertEqual(result, expected)

    def test_missing_record_never_yields_allowed(self):
        for action in (
            'git_push',
            'pr_create',
            'pr_edit',
            'pr_comment',
            'issue_create',
            'issue_edit',
            'issue_comment',
            'pr_merge',
        ):
            with self.subTest(action=action):
                result = gate_external_write(action, _PROJECT_A, _DIGEST_A, None)
                self.assertEqual(result, REFUSE_CONSENT_MISSING)
                self.assertNotEqual(result, RESULT_ALLOWED)

    def test_returns_check_external_write_result_unchanged(self):
        sentinel = 'sentinel_check_result'
        record = _make_record()
        with patch(
            'llmtool.external_write_gate.check_external_write',
            return_value=sentinel,
        ) as mocked_check:
            result = gate_external_write('git_push', _PROJECT_A, _DIGEST_A, record)
        self.assertIs(result, sentinel)
        mocked_check.assert_called_once_with(
            record, _PROJECT_A, _DIGEST_A, 'branch_push'
        )

    def test_refusals_show_no_input_values(self):
        secret_action = 'sentinel_unknown_op_xyz'
        secret_project = 'sentinel_project_xyz'
        secret_digest = 'c' * 64
        refusals = [
            gate_external_write(secret_action, secret_project, secret_digest, None),
            gate_external_write('git_push', secret_project, secret_digest, None),
            gate_external_write(
                'git_push',
                secret_project,
                secret_digest,
                _make_record(project_id='other-proj', trust_sha256=_DIGEST_A),
            ),
            gate_external_write(
                'git_push',
                secret_project,
                _DIGEST_A,
                _make_record(project_id='other-proj', trust_sha256=_DIGEST_A),
            ),
            gate_external_write(
                'pr_merge',
                secret_project,
                _DIGEST_A,
                _make_record(
                    project_id=secret_project,
                    trust_sha256=_DIGEST_A,
                    operations=['branch_push'],
                ),
            ),
        ]
        for refusal in refusals:
            self.assertNotIn(secret_action, refusal)
            self.assertNotIn(secret_project, refusal)
            self.assertNotIn(secret_digest, refusal)

    def test_no_io_performed(self):
        record = _make_record()
        with (
            patch.object(builtins, 'open', side_effect=AssertionError('no file I/O')),
            patch.object(os, 'listdir', side_effect=AssertionError('no dir I/O')),
        ):
            self.assertEqual(
                gate_external_write('git_push', _PROJECT_A, _DIGEST_A, record),
                RESULT_ALLOWED,
            )
            self.assertEqual(
                gate_external_write('view', _PROJECT_A, _DIGEST_A, None),
                REFUSE_UNKNOWN_ACTION,
            )
            self.assertEqual(
                gate_external_write('git_push', _PROJECT_A, _DIGEST_A, None),
                REFUSE_CONSENT_MISSING,
            )


if __name__ == '__main__':
    unittest.main()
