"""Tests for ``llmtool.external_write_authorization.check_external_write``.

Synthetic values only: project keys, digests and operations are made up.
No file, environment or network access; every check is called directly on
the real function.
"""

import unittest

from llmtool import external_write_authorization as ewa

DIGEST_A = 'a' * 64
DIGEST_B = 'b' * 64
PROJECT = 'synthetic-project'
OTHER_PROJECT = 'synthetic-other-project'


def record(project=PROJECT, digest=DIGEST_A, operations=None,
           confirmed=True, **extra):
    """Build a well-formed synthetic authorization record."""
    if operations is None:
        operations = ['branch_push', 'issue_write']
    built = {
        'project_id': project,
        'trust_sha256': digest,
        'operations': operations,
        'confirmed': confirmed,
    }
    built.update(extra)
    return built


class CheckExternalWriteAllowedTest(unittest.TestCase):
    def test_confirmed_record_for_same_project_and_digest_is_allowed(self):
        result = ewa.check_external_write(
            record(), PROJECT, DIGEST_A, 'branch_push')
        self.assertEqual(result, ewa.RESULT_ALLOWED)

    def test_every_listed_operation_is_allowed_in_turn(self):
        operations = ('branch_push', 'pull_request_write',
                      'issue_write', 'merge')
        for operation in operations:
            result = ewa.check_external_write(
                record(operations=list(operations)),
                PROJECT, DIGEST_A, operation)
            self.assertEqual(result, ewa.RESULT_ALLOWED, operation)

    def test_digests_are_case_sensitive_hex(self):
        result = ewa.check_external_write(
            record(digest='C' * 64), PROJECT, DIGEST_A, 'branch_push')
        self.assertEqual(result, ewa.REFUSE_MALFORMED_RECORD)


class CheckExternalWriteMalformedTest(unittest.TestCase):
    def assertMalformed(self, record, note=''):
        result = ewa.check_external_write(record, PROJECT, DIGEST_A,
                                          'branch_push')
        self.assertEqual(result, ewa.REFUSE_MALFORMED_RECORD, note)
        # A fixed refusal code never echoes any value from the inputs.
        for value in (PROJECT, OTHER_PROJECT, DIGEST_A, DIGEST_B,
                      'branch_push'):
            self.assertNotIn(value, result, note)

    def test_non_dict_record_is_malformed(self):
        self.assertMalformed(None, 'None record')
        self.assertMalformed('a record', 'str record')
        self.assertMalformed(['project_id'], 'list record')
        self.assertMalformed(('project_id',), 'tuple record')

    def test_missing_key_is_malformed(self):
        built = record()
        del built['confirmed']
        self.assertMalformed(built, 'missing confirmed')
        built = record()
        del built['operations']
        self.assertMalformed(built, 'missing operations')

    def test_extra_key_is_malformed(self):
        self.assertMalformed(record(revision=7), 'extra key')

    def test_keys_are_an_exact_set_and_order_free(self):
        built = {
            'trust_sha256': DIGEST_A,
            'operations': ['branch_push'],
            'confirmed': True,
            'project_id': PROJECT,
        }
        result = ewa.check_external_write(built, PROJECT, DIGEST_A,
                                          'branch_push')
        self.assertEqual(result, ewa.RESULT_ALLOWED)

    def test_confirmed_not_boolean_true_is_malformed(self):
        self.assertMalformed(record(confirmed=False), 'confirmed False')
        self.assertMalformed(record(confirmed=1), 'confirmed 1')
        self.assertMalformed(record(confirmed='true'), 'confirmed str')

    def test_project_id_wrong_type_is_malformed(self):
        self.assertMalformed(record(project=7), 'int project_id')
        self.assertMalformed(record(project=None), 'None project_id')

    def test_trust_digest_wrong_type_or_shape_is_malformed(self):
        self.assertMalformed(record(digest=None), 'None digest')
        self.assertMalformed(record(digest=9), 'int digest')
        self.assertMalformed(record(digest='abc123'), 'short digest')
        self.assertMalformed(record(digest='g' * 64), 'non-hex digest')

    def test_operations_wrong_type_or_empty_is_malformed(self):
        self.assertMalformed(record(operations='branch_push'),
                             'str operations')
        self.assertMalformed(record(operations=('branch_push',)),
                             'tuple operations')
        self.assertMalformed(record(operations=[]), 'empty operations')
        built = record()
        built['operations'] = None
        self.assertMalformed(built, 'None operations')

    def test_operation_not_in_allowed_set_is_malformed(self):
        self.assertMalformed(
            record(operations=['branch_push', 'deploy']),
            'unknown operation in record')
        self.assertMalformed(
            record(operations=['branch_push', 3]), 'non-str operation')

    def test_malformed_wins_over_mismatched_project_and_digest(self):
        built = record()
        del built['confirmed']
        result = ewa.check_external_write(built, OTHER_PROJECT, DIGEST_B,
                                          'branch_push')
        self.assertEqual(result, ewa.REFUSE_MALFORMED_RECORD)


class CheckExternalWriteTrustTest(unittest.TestCase):
    def test_lapsed_record_with_older_digest_is_refused(self):
        result = ewa.check_external_write(
            record(digest=DIGEST_B), PROJECT, DIGEST_A, 'branch_push')
        self.assertEqual(result, ewa.REFUSE_TRUST_MISMATCH)

    def test_digest_compare_is_case_sensitive(self):
        result = ewa.check_external_write(
            record(), PROJECT, DIGEST_A.upper(), 'branch_push')
        self.assertEqual(result, ewa.REFUSE_TRUST_MISMATCH)

    def test_mismatched_current_digest_is_refused(self):
        result = ewa.check_external_write(
            record(), PROJECT, DIGEST_B, 'branch_push')
        self.assertEqual(result, ewa.REFUSE_TRUST_MISMATCH)


class CheckExternalWriteProjectTest(unittest.TestCase):
    def test_other_project_is_refused(self):
        result = ewa.check_external_write(
            record(), OTHER_PROJECT, DIGEST_A, 'branch_push')
        self.assertEqual(result, ewa.REFUSE_PROJECT_MISMATCH)

    def test_trust_mismatch_wins_over_project_mismatch(self):
        result = ewa.check_external_write(
            record(digest=DIGEST_B), OTHER_PROJECT, DIGEST_A, 'branch_push')
        self.assertEqual(result, ewa.REFUSE_TRUST_MISMATCH)

    def test_non_string_project_key_is_refused(self):
        for key in (None, 7, ['x']):
            result = ewa.check_external_write(
                record(), key, DIGEST_A, 'branch_push')
            self.assertEqual(result, ewa.REFUSE_PROJECT_MISMATCH, key)

    def test_project_check_is_exact_string_equality(self):
        result = ewa.check_external_write(
            record(), PROJECT + '-suffix', DIGEST_A, 'branch_push')
        self.assertEqual(result, ewa.REFUSE_PROJECT_MISMATCH)


class CheckExternalWriteOperationTest(unittest.TestCase):
    def test_operation_not_in_record_is_refused(self):
        result = ewa.check_external_write(
            record(operations=['branch_push']), PROJECT, DIGEST_A,
            'pull_request_write')
        self.assertEqual(result, ewa.REFUSE_OPERATION_NOT_LISTED)

    def test_non_string_operation_class_is_refused(self):
        result = ewa.check_external_write(record(), PROJECT, DIGEST_A, 7)
        self.assertEqual(result, ewa.REFUSE_OPERATION_NOT_LISTED)
        result = ewa.check_external_write(record(), PROJECT, DIGEST_A, None)
        self.assertEqual(result, ewa.REFUSE_OPERATION_NOT_LISTED)

    def test_project_mismatch_wins_over_unlisted_operation(self):
        result = ewa.check_external_write(
            record(operations=['branch_push']), OTHER_PROJECT, DIGEST_A,
            'issue_write')
        self.assertEqual(result, ewa.REFUSE_PROJECT_MISMATCH)


class ResultCodeTest(unittest.TestCase):
    def test_result_codes_are_fixed_strings(self):
        for code in (ewa.RESULT_ALLOWED, ewa.REFUSE_MALFORMED_RECORD,
                     ewa.REFUSE_TRUST_MISMATCH,
                     ewa.REFUSE_PROJECT_MISMATCH,
                     ewa.REFUSE_OPERATION_NOT_LISTED):
            self.assertIsInstance(code, str)

    def test_result_codes_are_all_distinct(self):
        codes = [ewa.RESULT_ALLOWED, ewa.REFUSE_MALFORMED_RECORD,
                 ewa.REFUSE_TRUST_MISMATCH, ewa.REFUSE_PROJECT_MISMATCH,
                 ewa.REFUSE_OPERATION_NOT_LISTED]
        self.assertEqual(len(set(codes)), len(codes))

    def test_every_possible_outcome_is_a_fixed_code(self):
        outcomes = set()
        for sample, digest in (
                (record(), DIGEST_A),
                (record(), DIGEST_B),
                (record(digest=DIGEST_B), DIGEST_A),
                ({'project_id': PROJECT}, DIGEST_A),
                (None, DIGEST_A)):
            for key in (PROJECT, OTHER_PROJECT):
                for operation in ('branch_push', 'deploy', None, 7):
                    outcomes.add(
                        ewa.check_external_write(sample, key, digest,
                                                 operation))
        self.assertEqual(
            outcomes,
            {ewa.RESULT_ALLOWED, ewa.REFUSE_MALFORMED_RECORD,
             ewa.REFUSE_TRUST_MISMATCH, ewa.REFUSE_PROJECT_MISMATCH,
             ewa.REFUSE_OPERATION_NOT_LISTED})


if __name__ == '__main__':
    unittest.main()
