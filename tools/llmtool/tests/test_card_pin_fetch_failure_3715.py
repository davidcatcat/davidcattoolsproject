"""#3715: a failed card-pin fetch is named as its own refusal cause."""

import hashlib
import subprocess
import unittest
from types import SimpleNamespace
from unittest import mock

from llmtool import skill_manifest, source_freshness, task_submission_cli
from llmtool.errors import LLMToolError
from llmtool.skill_manifest import SkillManifestError

PINNED = 'a' * 40
TASK = {'task_id': 'b' * 32, 'run_id': 'c' * 32}
REGISTRATION = SimpleNamespace(root='/work/d6')
NOT_ON_MAIN = skill_manifest.SKILL_MANIFEST_COMMIT_NOT_ON_MAIN
NOT_LOCAL = skill_manifest.SKILL_MANIFEST_COMMIT_NOT_LOCAL


def _built():
    text = 'common core card'
    return {
        'schema_version': 1,
        'commit': PINNED,
        'role': 'developer',
        'route': 'opencode-developer',
        'cards': [{
            'path': '.claude/skills/role-cards/common-core.md',
            'sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
            'size': len(text),
            'text': text,
        }],
        'prefix_size': len(text),
        'cards_sha256': 'd' * 64,
    }


class CardPinFetchTests(unittest.TestCase):
    def _run(self, builds, fetched, ensured=False):
        with mock.patch.object(task_submission_cli.skill_ledger, 'pin_dispatch',
                               return_value=PINNED), \
                mock.patch.object(task_submission_cli.task_completion,
                                  'ensure_main_commit', return_value=ensured), \
                mock.patch.object(task_submission_cli.skill_manifest,
                                  'build_role_cards', side_effect=builds), \
                mock.patch.object(task_submission_cli.source_freshness,
                                  '_fetch_origin_main', return_value=fetched) as fetch:
            try:
                value = task_submission_cli._developer_card_prefix(
                    TASK, REGISTRATION, 'opencode')
            except LLMToolError as exc:
                return None, exc, fetch
        return value, None, fetch

    def test_failed_fetch_has_its_own_code_and_no_fetch_detail(self):
        value, exc, fetch = self._run(
            [SkillManifestError(NOT_LOCAL), SkillManifestError(NOT_LOCAL)], False)
        self.assertIsNone(value)
        self.assertEqual(exc.code, task_submission_cli.SKILL_MANIFEST_FETCH_FAILED)
        self.assertEqual(str(exc), task_submission_cli.SKILL_MANIFEST_FETCH_FAILED)
        self.assertNotIn(REGISTRATION.root, str(exc))
        self.assertEqual(fetch.call_count, 1)

    def test_successful_fetch_off_main_keeps_not_on_main(self):
        value, exc, fetch = self._run(
            [SkillManifestError(NOT_ON_MAIN), SkillManifestError(NOT_ON_MAIN)], True)
        self.assertIsNone(value)
        self.assertEqual(exc.code, NOT_ON_MAIN)
        self.assertEqual(str(exc), NOT_ON_MAIN)
        self.assertEqual(fetch.call_count, 1)

    def test_successful_fetch_missing_object_reads_as_not_on_main(self):
        value, exc, fetch = self._run(
            [SkillManifestError(NOT_LOCAL), SkillManifestError(NOT_LOCAL)], True)
        self.assertIsNone(value)
        self.assertEqual(exc.code, NOT_ON_MAIN)
        self.assertEqual(fetch.call_count, 1)

    def test_unconfirmed_fetch_result_keeps_not_on_main(self):
        value, exc, fetch = self._run(
            [SkillManifestError(NOT_LOCAL), SkillManifestError(NOT_LOCAL)], None)
        self.assertIsNone(value)
        self.assertEqual(exc.code, NOT_ON_MAIN)
        self.assertEqual(fetch.call_count, 1)

    def test_successful_fetch_present_pins_the_cards(self):
        value, exc, fetch = self._run(
            [SkillManifestError(NOT_ON_MAIN), _built()], True)
        self.assertIsNone(exc)
        prefix, digest = value
        self.assertIn('REQUIRED_SKILL_BEGIN path=', prefix)
        self.assertEqual(digest, hashlib.sha256(prefix.encode('utf-8')).hexdigest())
        self.assertEqual(fetch.call_count, 1)

    def test_local_pin_off_main_fetches_and_keeps_not_on_main(self):
        value, exc, fetch = self._run(
            [SkillManifestError(NOT_ON_MAIN), SkillManifestError(NOT_ON_MAIN)], True,
            ensured=True)
        self.assertIsNone(value)
        self.assertEqual(exc.code, NOT_ON_MAIN)
        self.assertEqual(fetch.call_count, 1)

    def test_local_pin_off_main_with_failed_fetch_reports_fetch_failure(self):
        value, exc, fetch = self._run(
            [SkillManifestError(NOT_ON_MAIN), SkillManifestError(NOT_ON_MAIN)], False,
            ensured=True)
        self.assertIsNone(value)
        self.assertEqual(exc.code, task_submission_cli.SKILL_MANIFEST_FETCH_FAILED)
        self.assertEqual(str(exc), task_submission_cli.SKILL_MANIFEST_FETCH_FAILED)
        self.assertNotIn(REGISTRATION.root, str(exc))
        self.assertEqual(fetch.call_count, 1)


class FetchHelperTests(unittest.TestCase):
    def _fetch(self, popen):
        with mock.patch.object(source_freshness.github_identity, 'ai_github_env',
                               return_value={}), \
                mock.patch.object(source_freshness.subprocess, 'Popen', popen):
            return source_freshness._fetch_origin_main('/work/d6')

    def test_start_error_reports_failure(self):
        self.assertIs(self._fetch(mock.Mock(side_effect=OSError)), False)

    def test_nonzero_exit_reports_failure(self):
        process = mock.Mock(returncode=1)
        process.communicate.return_value = ('fetch output', 'fetch error')
        self.assertIs(self._fetch(mock.Mock(return_value=process)), False)

    def test_zero_exit_reports_success_without_output(self):
        process = mock.Mock(returncode=0)
        process.communicate.return_value = ('fetch output', 'fetch error')
        result = self._fetch(mock.Mock(return_value=process))
        self.assertIs(result, True)
        self.assertNotIsInstance(result, str)

    def test_stopped_fetch_reports_failure(self):
        process = mock.Mock(returncode=-9)
        process.communicate.side_effect = [
            subprocess.TimeoutExpired('git', 1), ('fetch output', 'fetch error')]
        with mock.patch.object(source_freshness.os, 'killpg') as killpg:
            result = self._fetch(mock.Mock(return_value=process))
        self.assertIs(result, False)
        killpg.assert_called_once()

    def test_no_reported_exit_code_is_not_a_failure(self):
        process = SimpleNamespace(communicate=lambda **kwargs: ('', ''))
        self.assertIs(self._fetch(mock.Mock(return_value=process)), True)

    def test_non_integer_exit_code_is_not_a_failure(self):
        process = mock.Mock(returncode=mock.Mock())
        process.communicate.return_value = ('', '')
        self.assertIs(self._fetch(mock.Mock(return_value=process)), True)


if __name__ == '__main__':
    unittest.main()
