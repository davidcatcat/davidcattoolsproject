"""#2310: a gw-agent dispatch refuses a gateway other than the stated version and digest."""

import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from llmtool.developer_routes import gw_agent
from llmtool.errors import LLMToolError

from released_gateway import GATEWAY_PACKAGE as SOURCE
import test_gw_agent_route_wiring as wiring


PKG = SOURCE.name


def _copy_source(target):
    shutil.copytree(SOURCE, target, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    return target


class InstalledGatewayStaleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.install = self.base / 'install'
        _copy_source(self.install / PKG)

    def _stale(self, package_path=None):
        return gw_agent.installed_gateway_stale(
            str(self.install) if package_path is None else package_path)

    def test_ci_installs_the_wheel_in_the_gateway_install_command(self):
        requirements = Path(__file__).resolve().parents[1] / 'requirements-ci.txt'
        wheel = shlex.split(gw_agent.gateway_install_command(str(self.install)))[-1]
        self.assertIn(wheel, requirements.read_text(encoding='utf-8').splitlines())

    def test_identical_copy_is_not_stale(self):
        self.assertFalse(self._stale())

    def test_changed_file_is_stale(self):
        (self.install / PKG / 'contract.py').write_text('# old\n')
        self.assertTrue(self._stale())

    def test_missing_or_extra_file_is_stale(self):
        (self.install / PKG / 'extra.py').write_text('x = 1\n')
        self.assertTrue(self._stale())
        (self.install / PKG / 'extra.py').unlink()
        (self.install / PKG / 'contract.py').unlink()
        self.assertTrue(self._stale())

    def test_bytecode_caches_are_ignored(self):
        cache = self.install / PKG / '__pycache__'
        cache.mkdir()
        (cache / 'cli.cpython-313.pyc').write_bytes(b'cache')
        self.assertFalse(self._stale())

    def test_symlink_in_install_counts_as_stale(self):
        link = self.install / PKG / 'link.py'
        os.symlink(self.install / PKG / 'cli.py', link)
        self.assertTrue(self._stale())

    def test_missing_install_is_stale_but_invalid_settings_are_left_to_route(self):
        self.assertTrue(self._stale(str(self.base / 'nowhere')))
        self.assertFalse(self._stale(''))
        self.assertFalse(self._stale(0))

    def test_tilde_path_expands_from_home(self):
        with wiring.isolated_home(self.base):
            self.assertFalse(self._stale('~/install'))
            (self.install / PKG / 'cli.py').write_text('# old\n')
            self.assertTrue(self._stale('~/install'))


class GatewayStaleDelegateTests(unittest.TestCase):
    """Exercise the real pre-mutation gate without downloading a wheel."""

    def setUp(self):
        self.harness = wiring.GwAgentRealStoreTests(methodName='_delegate')
        self.addCleanup(self.harness.doCleanups)
        self.harness.setUp()

    def _assert_refusal(self, configured, expected):
        self.harness.gateway_root = configured
        runner = Mock(side_effect=AssertionError('gateway run'))
        with self.assertRaises(LLMToolError) as raised:
            self.harness._delegate('stale-gateway.md', route_runner=runner)
        message, command = str(raised.exception).split('\n')
        self.assertTrue(message.startswith('DEVELOPER_GW_AGENT_GATEWAY_STALE: '), message)
        self.assertIn('gateway version 0.2.1', message)
        self.assertIn('fc9801cc0c5d9cb52848478b0a1a15ee706e8eb03b37e620e50a783b84e23d69', message)
        self.assertNotIn('rsync', message)
        self.assertNotIn(str(SOURCE), message)
        wheel = ('https://github.com/davidcatcat/api-agent-gateway/releases/download/v0.2.1/'
                 f'{PKG}-0.2.1-py3-none-any.whl'
                 '#sha256=6a1a92d0eec2ced7e84a1c2427668d18964809df00a8db27169322367b8f755d')
        self.assertEqual(shlex.split(command), [
            sys.executable, '-m', 'pip', 'install', '--upgrade', '--no-deps',
            '--target', str(expected), wheel])
        runner.assert_not_called()
        self.assertEqual(self.harness.server.requests, [])
        task = self.harness.store.get(self.harness.task_id)
        self.assertEqual(task['state'], 'PM_RESPONDED')
        self.assertIsNone(task.get('developer'))

    def test_first_install_expands_tilde_without_owner(self):
        with patch.object(gw_agent.github_identity, 'owner_login',
                          side_effect=gw_agent.github_identity.GitHubIdentityError()) as lookup:
            self._assert_refusal('~/install', self.harness.base / 'install')
        lookup.assert_not_called()

    def test_replacing_old_install_preserves_spaces_with_other_owner(self):
        install = self.harness.base / 'gateway install'
        package = _copy_source(install / PKG)
        (package / 'cli.py').write_text('# old\n', encoding='utf-8')
        with patch.object(gw_agent.github_identity, 'owner_login', return_value='other-owner') as lookup:
            self._assert_refusal(install, install)
        lookup.assert_not_called()

    def test_release_digest_is_accepted(self):
        self.assertEqual(gw_agent._gateway_tree_digest(SOURCE), gw_agent.GATEWAY_DIGEST)
        self.assertFalse(gw_agent.installed_gateway_stale(str(SOURCE.parent)))

    def test_previous_release_0_2_0_digest_is_refused(self):
        install = self.harness.base / 'install-0.2.0'
        _copy_source(install / PKG)
        with patch.object(gw_agent, '_gateway_tree_digest', return_value=(
                'f7324c01561154dcd443fd4169ca3f457565ff7884bbafdb6712ebe9f2f9720c')):
            self._assert_refusal(install, install)

    def test_matching_install_delegates_as_before(self):
        code, task = self.harness._delegate('fresh-gateway.md')
        self.assertEqual(code, 0)
        self.assertEqual(task['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(task['developer']['changed_files'], ['fresh-gateway.md'])


if __name__ == '__main__':
    unittest.main()
