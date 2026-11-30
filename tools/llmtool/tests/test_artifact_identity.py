"""Synthetic-value tests for the pure artifact identity comparison."""

import unittest

from llmtool import artifact_identity


def _record(**updates):
    value = {
        'name': 'example-package',
        'version': '1.2.3',
        'integrity': 'sha512-' + 'A' * 64,
    }
    value.update(updates)
    return value


class CheckArtifactIdentityTest(unittest.TestCase):
    def test_matching_identity_passes(self):
        self.assertEqual(
            artifact_identity.check_artifact_identity(_record(), _record()),
            artifact_identity.ARTIFACT_IDENTITY_MATCH)

    def test_missing_record_is_refused(self):
        self.assertEqual(
            artifact_identity.check_artifact_identity(None, _record()),
            artifact_identity.ARTIFACT_RECORD_MISSING)

    def test_unreadable_record_shape_is_refused(self):
        records = (
            'not-a-record',
            [],
            {},
            _record(extra='x'),
            {key: value for key, value in _record().items() if key != 'version'},
            _record(version=123),
            _record(name=''),
        )
        for record in records:
            with self.subTest(record=type(record).__name__):
                self.assertEqual(
                    artifact_identity.check_artifact_identity(record, _record()),
                    artifact_identity.ARTIFACT_RECORD_UNREADABLE)

    def test_mismatched_values_are_refused(self):
        observed_rows = (
            ('name', _record(name='other-package')),
            ('version', _record(version='9.9.9')),
            ('integrity', _record(integrity='sha512-' + 'B' * 64)),
        )
        for label, observed in observed_rows:
            with self.subTest(field=label):
                self.assertEqual(
                    artifact_identity.check_artifact_identity(_record(), observed),
                    artifact_identity.ARTIFACT_IDENTITY_MISMATCH)

    def test_unreadable_observed_identity_is_a_mismatch(self):
        observed_rows = (None, {}, _record(extra='x'), _record(integrity=0))
        for observed in observed_rows:
            with self.subTest(observed=type(observed).__name__):
                self.assertEqual(
                    artifact_identity.check_artifact_identity(_record(), observed),
                    artifact_identity.ARTIFACT_IDENTITY_MISMATCH)

    def test_refusal_shows_no_compared_values(self):
        record = _record(
            name='synthetic-record-name',
            version='1.2.3-recorded',
            integrity='sha512-' + 'C' * 64)
        observed = _record(
            name='synthetic-observed-name',
            version='9.8.7',
            integrity='sha512-' + 'D' * 64)
        refusal = artifact_identity.check_artifact_identity(record, observed)
        self.assertEqual(refusal, artifact_identity.ARTIFACT_IDENTITY_MISMATCH)
        for value in tuple(record.values()) + tuple(observed.values()):
            self.assertNotIn(value, refusal)


if __name__ == '__main__':
    unittest.main()
