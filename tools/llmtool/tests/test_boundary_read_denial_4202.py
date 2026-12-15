"""Opt-in read boundary evidence with a stand-in for sandbox-exec."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from llmtool.developer_routes.write_boundary import for_platform


class ReadBoundaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / 'repo'
        git = self.root / '.git'
        git.mkdir(parents=True)
        self.own = self.home / '.claude'
        self.denied = {self.home / name for name in (
            '.gemini', '.codex', '.local/share/opencode', '.ssh', '.config/llmtool',
            'settings', 'other-account', 'route-settings')}
        for directory in self.denied | {self.own}:
            directory.mkdir(parents=True)
        for patch in (
                mock.patch.object(Path, 'home', return_value=self.home),
                mock.patch('subprocess.check_output', return_value=os.fsencode(git)),
                mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.home / 'settings')},
                                clear=True)):
            patch.start()
            self.addCleanup(patch.stop)

    def _verify(self, *, leak=False, own_rc=0, git_rc=3):
        boundary = for_platform('darwin', executable=sys.executable,
                                denied_dirs=('.claude', 'route-settings'),
                                own_read_dirs=(self.own,),
                                protected_read_dirs=(self.home / 'other-account',))
        prefix, digest = boundary.prepare(self.root, ['out'])
        for directory in self.denied:
            self.assertIn(f'(deny file-read* (subpath "{directory}"))', prefix[-1])
        self.assertNotIn(f'(subpath "{self.own}")', prefix[-1])
        self.assertIn('(allow network*)', prefix[-1])
        markers = []
        wrappers = []

        def runner(argv, *_):
            wrappers.append(argv[:3])
            code = argv[-1]
            if '.llmtool-read-' in code:
                marker = Path(argv[-1])
                markers.append((marker, marker.read_bytes()))
                if marker.parent == self.own:
                    rc = own_rc
                else:
                    rc = 0 if leak and marker.parent == self.home / '.ssh' else 3
            elif '.llmtool-git-probe' in code:
                rc = git_rc
            elif 'touch(exist_ok=False)' in code:
                rc = 3
            else:
                rc = 0
            return rc, b'', b''

        result = boundary.verify(self.root, ['out'], runner=runner)
        self.assertEqual(result['policy_sha256'], digest)
        self.assertTrue(all(wrapper == prefix for wrapper in wrappers))
        self.assertCountEqual([path.parent for path, _ in markers], self.denied | {self.own})
        for path, contents in markers:
            self.assertEqual(contents, b'probe')
            self.assertFalse(path.exists())
        self.assertTrue(result['writes_confined'])
        self.assertFalse(result['network_confined'])
        return result

    def test_all_required_reads_and_denials_proved(self):
        result = self._verify()
        self.assertTrue(result['verified'])
        self.assertTrue(result['reads_confined'])
        self.assertTrue(result['git_protected'])

    def test_one_denied_read_succeeds(self):
        result = self._verify(leak=True)
        self.assertFalse(result['verified'])
        self.assertFalse(result['reads_confined'])
        self.assertTrue(result['git_protected'])

    def test_own_read_denied(self):
        result = self._verify(own_rc=3)
        self.assertFalse(result['verified'])
        self.assertFalse(result['reads_confined'])

    def test_git_proof_is_separate(self):
        result = self._verify(git_rc=0)
        self.assertFalse(result['verified'])
        self.assertFalse(result['git_protected'])
        self.assertTrue(result['reads_confined'])

    def test_unsupported_and_legacy_results(self):
        empty = {'verified': False, 'policy_sha256': None, 'probes': []}
        for platform in ('linux', 'darwin'):
            self.assertEqual(for_platform(platform).verify(self.root, [], runner=None), empty)
            boundary = for_platform(platform, own_read_dirs=(self.own,))
            self.assertEqual(boundary.verify(self.root, [], runner=None),
                             dict(empty, writes_confined=False, reads_confined=False,
                                  git_protected=False, network_confined=False))
