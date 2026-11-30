"""Tests for pure installation-mode decision logic (Issue #2793)."""

import unittest

from llmtool import install_mode
from llmtool.errors import LLMToolError
from llmtool.install_mode import (
    ARTIFACT_DIGEST_MISMATCH,
    ARTIFACT_ERROR_CODES,
    ARTIFACT_METADATA_CONFLICT,
    ARTIFACT_METADATA_INVALID,
    ARTIFACT_METADATA_MISSING,
    ARTIFACT_VERSION_MISMATCH,
    InstallDecision,
    InstallMode,
    decide_install_mode,
)


SYNTHETIC_DIGEST = 'a' * 64
OTHER_DIGEST = 'b' * 64
SYNTHETIC_GIT_SHA = 'c' * 40


def _installed_metadata(**overrides):
    data = {
        'schema_version': 1,
        'mode': 'installed',
        'package_name': 'example-pkg',
        'package_version': '1.2.3',
        'artifact_digest': SYNTHETIC_DIGEST,
        'install_origin': 'npm',
    }
    data.update(overrides)
    return data


def _source_metadata(**overrides):
    data = {
        'schema_version': 1,
        'mode': 'source',
    }
    data.update(overrides)
    return data


class InstallModeDecisionTests(unittest.TestCase):
    def assertRefuses(self, expected_code, *args, **kwargs):
        with self.assertRaises(LLMToolError) as caught:
            decide_install_mode(*args, **kwargs)
        code = getattr(caught.exception, 'completion_code', None)
        self.assertEqual(code, expected_code)
        self.assertTrue(code.startswith('LLMTOOL_ARTIFACT_'))
        self.assertIn(code, ARTIFACT_ERROR_CODES)
        self.assertNotIn(code, ('OK', 'STALE'))
        self.assertIn(expected_code, str(caught.exception))

    def test_explicit_source_metadata_selects_source_mode(self):
        for has_git_dir in (None, True, False):
            with self.subTest(has_git_dir=has_git_dir):
                decision = decide_install_mode(_source_metadata(), has_git_dir=has_git_dir)
                self.assertEqual(decision, InstallDecision(mode=InstallMode.SOURCE))
                self.assertEqual(decision.mode, 'source')

    def test_source_metadata_accepts_optional_checkout_fields(self):
        decision = decide_install_mode(
            _source_metadata(checkout_root='synthetic/checkout', git_head=SYNTHETIC_GIT_SHA),
            has_git_dir=True,
        )
        self.assertEqual(decision, InstallDecision(mode=InstallMode.SOURCE))

    def test_explicit_installed_metadata_selects_installed_mode(self):
        for has_git_dir in (None, False):
            with self.subTest(has_git_dir=has_git_dir):
                decision = decide_install_mode(
                    _installed_metadata(),
                    has_git_dir=has_git_dir,
                    expected_version='1.2.3',
                    expected_digest=SYNTHETIC_DIGEST,
                )
                self.assertEqual(
                    decision,
                    InstallDecision(
                        mode=InstallMode.INSTALLED,
                        package_name='example-pkg',
                        package_version='1.2.3',
                        artifact_digest=SYNTHETIC_DIGEST,
                        install_origin='npm',
                    ),
                )
                self.assertEqual(decision.mode, 'installed')

    def test_installed_metadata_allows_omitted_optional_origin(self):
        metadata = _installed_metadata()
        del metadata['install_origin']
        decision = decide_install_mode(metadata, has_git_dir=False)
        self.assertEqual(decision.mode, InstallMode.INSTALLED)
        self.assertIsNone(decision.install_origin)

    def test_missing_git_dir_alone_never_selects_installed_mode(self):
        self.assertRefuses(ARTIFACT_METADATA_MISSING, None, has_git_dir=False)
        self.assertRefuses(ARTIFACT_METADATA_MISSING, {}, has_git_dir=False)
        decision = decide_install_mode(_source_metadata(), has_git_dir=False)
        self.assertEqual(decision.mode, InstallMode.SOURCE)
        self.assertNotEqual(decision.mode, InstallMode.INSTALLED)

    def test_missing_metadata_fields_refuse_with_missing_code(self):
        cases = (
            ('none', None),
            ('empty', {}),
            ('missing schema_version', {'mode': 'source'}),
            ('missing mode', {'schema_version': 1}),
            ('missing package_name', {k: v for k, v in _installed_metadata().items() if k != 'package_name'}),
            ('missing package_version', {k: v for k, v in _installed_metadata().items() if k != 'package_version'}),
            ('missing artifact_digest', {k: v for k, v in _installed_metadata().items() if k != 'artifact_digest'}),
            ('none package_name', _installed_metadata(package_name=None)),
            ('none package_version', _installed_metadata(package_version=None)),
            ('none artifact_digest', _installed_metadata(artifact_digest=None)),
        )
        for label, payload in cases:
            with self.subTest(case=label):
                self.assertRefuses(ARTIFACT_METADATA_MISSING, payload)

    def test_invalid_metadata_refuses_with_invalid_code(self):
        cases = (
            ('list', ['installed']),
            ('string', 'installed'),
            ('schema_version bool', _source_metadata(schema_version=True)),
            ('schema_version wrong int', _source_metadata(schema_version=2)),
            ('schema_version str', _source_metadata(schema_version='1')),
            ('unknown mode', _source_metadata(mode='editable')),
            ('empty mode', _source_metadata(mode='')),
            ('empty package_name', _installed_metadata(package_name='')),
            ('padded package_name', _installed_metadata(package_name=' example-pkg ')),
            ('non-str package_version', _installed_metadata(package_version=123)),
            ('uppercase digest', _installed_metadata(artifact_digest='A' * 64)),
            ('short digest', _installed_metadata(artifact_digest='a' * 63)),
            ('non-hex digest', _installed_metadata(artifact_digest='z' * 64)),
            ('bad git_head', _source_metadata(git_head='z' * 40)),
            ('extra source field', _source_metadata(extra='value')),
            ('extra installed field', _installed_metadata(extra='value')),
            ('non-str source key', {**_source_metadata(), 1: 'x'}),
            ('non-str installed key', {**_installed_metadata(), 1: 'x'}),
            ('mixed non-str source keys', {**_source_metadata(), None: 'x', 'extra': 'y'}),
        )
        for label, payload in cases:
            with self.subTest(case=label):
                self.assertRefuses(ARTIFACT_METADATA_INVALID, payload)

    def test_invalid_keyword_arguments_refuse_with_invalid_code(self):
        self.assertRefuses(ARTIFACT_METADATA_INVALID, _source_metadata(), has_git_dir='false')
        self.assertRefuses(ARTIFACT_METADATA_INVALID, _source_metadata(), has_git_dir=1)
        self.assertRefuses(ARTIFACT_METADATA_INVALID, _installed_metadata(), expected_version='')
        self.assertRefuses(ARTIFACT_METADATA_INVALID, _installed_metadata(), expected_digest='bad')

    def test_contradictory_metadata_refuses_with_conflict_code(self):
        self.assertRefuses(ARTIFACT_METADATA_CONFLICT, _installed_metadata(), has_git_dir=True)
        self.assertRefuses(
            ARTIFACT_METADATA_CONFLICT,
            _installed_metadata(checkout_root='synthetic/checkout'),
        )
        self.assertRefuses(
            ARTIFACT_METADATA_CONFLICT,
            _installed_metadata(git_head=SYNTHETIC_GIT_SHA),
        )
        for field_name, field_value in (
            ('package_name', 'example-pkg'),
            ('package_version', '1.2.3'),
            ('artifact_digest', SYNTHETIC_DIGEST),
            ('install_origin', 'wheel'),
        ):
            with self.subTest(source_with=field_name):
                self.assertRefuses(
                    ARTIFACT_METADATA_CONFLICT,
                    _source_metadata(**{field_name: field_value}),
                )

    def test_version_and_digest_mismatches_refuse_distinctly(self):
        self.assertRefuses(
            ARTIFACT_VERSION_MISMATCH,
            _installed_metadata(),
            expected_version='2.0.0',
        )
        self.assertRefuses(
            ARTIFACT_DIGEST_MISMATCH,
            _installed_metadata(),
            expected_digest=OTHER_DIGEST,
        )

    def test_error_codes_constant_exposes_all_artifact_codes(self):
        self.assertEqual(
            install_mode.ARTIFACT_ERROR_CODES,
            frozenset((
                'LLMTOOL_ARTIFACT_METADATA_MISSING',
                'LLMTOOL_ARTIFACT_METADATA_INVALID',
                'LLMTOOL_ARTIFACT_METADATA_CONFLICT',
                'LLMTOOL_ARTIFACT_VERSION_MISMATCH',
                'LLMTOOL_ARTIFACT_DIGEST_MISMATCH',
            )),
        )


if __name__ == '__main__':
    unittest.main()
