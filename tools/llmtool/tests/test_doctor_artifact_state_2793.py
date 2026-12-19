"""doctor install_mode reports the installed artifact state as a status (#2793).

The install decision and source_freshness.install_state are injected, so no
install metadata, digest or identity value appears in these tests.
"""

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import doctor
from llmtool.install_mode import InstallMode


class DoctorArtifactStateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        fake_pkg = base / 'repo/tools/llmtool/llmtool'
        fake_pkg.mkdir(parents=True)
        self.fake_doctor = fake_pkg / 'doctor.py'
        self.fake_doctor.write_text('', encoding='utf-8')
        self.data_dir = base / 'data'

    def _check(self, mode, state):
        """Run _check_install_mode with mode decided and install_state injected."""
        with ExitStack() as stack:
            stack.enter_context(patch.object(doctor, '__file__', str(self.fake_doctor)))
            stack.enter_context(patch('llmtool.doctor.sysconfig.get_path',
                                      return_value=str(self.data_dir)))
            stack.enter_context(patch('llmtool.install_mode.decide_install_mode',
                                      return_value=SimpleNamespace(mode=mode)))
            reader = stack.enter_context(patch('llmtool.source_freshness.install_state',
                                               side_effect=state))
            return doctor._check_install_mode(), reader

    def _assert_unchanged(self, res, code):
        self.assertEqual(
            (res['name'], res['code'], res['status'], res['requiredness'], res['remediation']),
            ('install_mode', code, 'PASS', 'required', ''))

    def test_installed_fresh(self):
        res, _ = self._check(InstallMode.INSTALLED, lambda: 'FRESH')
        self._assert_unchanged(res, 'INSTALL_MODE_INSTALLED')
        self.assertEqual(res['details'], {'mode': 'installed', 'artifact_state': 'FRESH'})

    def test_installed_artifact_code(self):
        res, _ = self._check(InstallMode.INSTALLED,
                             lambda: 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH')
        self._assert_unchanged(res, 'INSTALL_MODE_INSTALLED')
        self.assertEqual(res['details'], {
            'mode': 'installed', 'artifact_state': 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'})

    def test_installed_failing_or_other_state_is_unknown(self):
        def failing():
            raise OSError('unreadable')

        for label, state in (('failure', failing), ('none', lambda: None),
                             ('other', lambda: 'stale tree')):
            with self.subTest(label):
                res, _ = self._check(InstallMode.INSTALLED, state)
                self._assert_unchanged(res, 'INSTALL_MODE_INSTALLED')
                self.assertEqual(res['details'], {
                    'mode': 'installed',
                    'artifact_state': 'LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN'})

    def test_source_mode_has_no_artifact_state(self):
        res, reader = self._check(InstallMode.SOURCE, lambda: 'FRESH')
        self._assert_unchanged(res, 'INSTALL_MODE_SOURCE')
        self.assertEqual(res['details'], {'mode': 'source'})
        reader.assert_not_called()


if __name__ == '__main__':
    unittest.main()
