"""Table-driven tests for the pure artifact freshness decision."""

import unittest
from unittest import mock

from llmtool import artifact_freshness, artifact_identity, install_mode


IDENTITY_RESULTS = (
    artifact_identity.ARTIFACT_IDENTITY_MATCH,
    artifact_identity.ARTIFACT_RECORD_MISSING,
    artifact_identity.ARTIFACT_RECORD_UNREADABLE,
    artifact_identity.ARTIFACT_IDENTITY_MISMATCH,
)

INSTALLED_IDENTITY_STATUS = {
    artifact_identity.ARTIFACT_IDENTITY_MATCH: artifact_freshness.FRESH,
    artifact_identity.ARTIFACT_RECORD_MISSING:
        artifact_freshness.LLMTOOL_ARTIFACT_RECORD_MISSING,
    artifact_identity.ARTIFACT_RECORD_UNREADABLE:
        artifact_freshness.LLMTOOL_ARTIFACT_RECORD_UNREADABLE,
    artifact_identity.ARTIFACT_IDENTITY_MISMATCH:
        artifact_freshness.LLMTOOL_ARTIFACT_IDENTITY_MISMATCH,
}

INSTALL_MODE_REFUSALS = tuple(sorted(install_mode.ARTIFACT_ERROR_CODES))


def _install_outcomes():
    yield (
        'source',
        install_mode.InstallDecision(mode=install_mode.InstallMode.SOURCE),
        artifact_freshness.SOURCE_FRESHNESS_CHECK_REQUIRED,
    )
    yield (
        'installed',
        install_mode.InstallDecision(mode=install_mode.InstallMode.INSTALLED),
        None,
    )
    for code in INSTALL_MODE_REFUSALS:
        yield code, code, code


class ArtifactFreshnessTest(unittest.TestCase):
    def test_every_install_mode_outcome_and_identity_result(self):
        for name, install_result, fixed_status in _install_outcomes():
            for identity_result in IDENTITY_RESULTS:
                with self.subTest(install_mode=name, identity=identity_result):
                    status = artifact_freshness.decide_artifact_freshness(
                        install_result, identity_result
                    )
                    if fixed_status is not None:
                        expected = fixed_status
                    else:
                        expected = INSTALLED_IDENTITY_STATUS[identity_result]
                    self.assertEqual(status, expected)

    def test_fresh_requires_an_identity_match(self):
        for name, install_result, _ in _install_outcomes():
            for identity_result in IDENTITY_RESULTS:
                with self.subTest(install_mode=name, identity=identity_result):
                    status = artifact_freshness.decide_artifact_freshness(
                        install_result, identity_result
                    )
                    if status == artifact_freshness.FRESH:
                        self.assertEqual(
                            identity_result,
                            artifact_identity.ARTIFACT_IDENTITY_MATCH,
                        )

    def test_installed_mode_never_returns_a_source_code(self):
        installed = install_mode.InstallDecision(
            mode=install_mode.InstallMode.INSTALLED
        )
        for identity_result in IDENTITY_RESULTS:
            with self.subTest(identity=identity_result):
                status = artifact_freshness.decide_artifact_freshness(
                    installed, identity_result
                )
                self.assertFalse(status.startswith('LLMTOOL_SOURCE_'))
        for code in INSTALL_MODE_REFUSALS:
            with self.subTest(refusal=code):
                status = artifact_freshness.decide_artifact_freshness(
                    code, artifact_identity.ARTIFACT_IDENTITY_MATCH
                )
                self.assertFalse(status.startswith('LLMTOOL_SOURCE_'))

    def test_unrecognized_inputs_fail_closed(self):
        installed = install_mode.InstallDecision(
            mode=install_mode.InstallMode.INSTALLED
        )
        self.assertEqual(
            artifact_freshness.decide_artifact_freshness(
                installed, 'UNKNOWN_IDENTITY_RESULT'
            ),
            artifact_freshness.LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN,
        )
        self.assertEqual(
            artifact_freshness.decide_artifact_freshness(
                'NOT_AN_INSTALL_CODE', artifact_identity.ARTIFACT_IDENTITY_MATCH
            ),
            artifact_freshness.LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN,
        )

    def test_function_performs_no_io(self):
        def unexpected_io(*args, **kwargs):
            raise AssertionError('unexpected I/O')

        targets = (
            'builtins.open',
            'os.open',
            'os.stat',
            'os.listdir',
            'os.scandir',
            'subprocess.run',
        )
        patches = [mock.patch(target, side_effect=unexpected_io)
                   for target in targets]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

        for _, install_result, _ in _install_outcomes():
            for identity_result in IDENTITY_RESULTS:
                artifact_freshness.decide_artifact_freshness(
                    install_result, identity_result
                )


if __name__ == '__main__':
    unittest.main()
