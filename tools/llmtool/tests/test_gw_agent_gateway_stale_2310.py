"""#2310: a gw-agent dispatch refuses a gateway other than the stated version and digest."""

import os
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch

from llmtool.developer_routes import gw_agent
from llmtool.errors import LLMToolError

import test_gw_agent_route_wiring as wiring


SOURCE = gw_agent.GATEWAY_SOURCE_DIR
PKG = SOURCE.name  # the gateway package directory name, never spelled here (gateway coupling guard)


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
        missing_source = self.base / 'no-source'
        with patch.object(gw_agent, 'GATEWAY_SOURCE_DIR', missing_source):
            return gw_agent.installed_gateway_stale(
                str(self.install) if package_path is None else package_path)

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

    def test_absent_install_or_unusable_setting_is_not_checked(self):
        self.assertFalse(self._stale(str(self.base / 'nowhere')))
        self.assertFalse(self._stale(''))
        self.assertFalse(self._stale(0))

    def test_tilde_path_expands_from_home(self):
        with patch.dict(os.environ, {'HOME': str(self.base)}):
            os.environ.pop('XDG_CONFIG_HOME', None)
            os.environ.pop('XDG_STATE_HOME', None)
            self.assertFalse(self._stale('~/install'))
            (self.install / PKG / 'cli.py').write_text('# old\n')
            self.assertTrue(self._stale('~/install'))

    def test_shipped_source_dir_is_the_repository_gateway(self):
        self.assertEqual(gw_agent.GATEWAY_SOURCE_DIR, SOURCE)

    def test_fixed_digest_and_version_match_checkout_gateway(self):
        source = gw_agent.GATEWAY_SOURCE_DIR
        if not source.is_dir():
            self.skipTest('gateway source folder is absent from this checkout')
        pyproject = source.parent / 'pyproject.toml'
        match = re.search(
            r'^\[project\]\s*$.*?^version\s*=\s*"([^"]+)"',
            pyproject.read_text(encoding='utf-8'), re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(match)
        self.assertEqual(gw_agent.GATEWAY_VERSION, match.group(1))
        self.assertEqual(gw_agent.GATEWAY_DIGEST, gw_agent._gateway_tree_digest(source))


class GatewayStaleDelegateTests(unittest.TestCase):
    """Real delegate path, real TaskStore and D6 record; only the model is fake."""

    def setUp(self):
        self.harness = wiring.GwAgentRealStoreTests(methodName='_delegate')
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.main_source = _copy_source(Path(temp.name) / PKG)

    def test_stale_refusal_without_source_refuses_before_task_change_or_model_call(self):
        missing = self.main_source.parent / 'missing-source'
        runner = Mock(side_effect=AssertionError('gateway run'))
        with patch.object(gw_agent, 'GATEWAY_DIGEST', '0' * 64), \
             patch('llmtool.task_submission_cli.GATEWAY_DIGEST', '0' * 64), \
             patch.object(gw_agent, 'GATEWAY_SOURCE_DIR', missing), \
             patch('llmtool.task_submission_cli.GATEWAY_SOURCE_DIR', missing):
            with self.assertRaises(LLMToolError) as raised:
                self.harness._delegate('stale-gateway.md', route_runner=runner)
            task_id = self.harness.task_id
        message = str(raised.exception)
        self.assertTrue(message.startswith('DEVELOPER_GW_AGENT_GATEWAY_STALE: '), message)
        self.assertIn(str(SOURCE.parent), message)
        self.assertIn(gw_agent.GATEWAY_VERSION, message)
        self.assertIn('0' * 64, message)
        self.assertNotIn('rsync', message)
        self.assertIn('gateway version ' + gw_agent.GATEWAY_VERSION +
                      ' has to be installed there', message)
        runner.assert_not_called()
        self.assertEqual(self.harness.server.requests, [])
        task = self.harness.store.get(task_id)
        self.assertEqual(task['state'], 'PM_RESPONDED')
        self.assertIsNone(task.get('developer'))

    def test_stale_refusal_with_changed_source_omits_copy_command(self):
        (self.main_source / 'contract.py').write_text(
            (self.main_source / 'contract.py').read_text() + '\n# newer\n')
        runner = Mock(side_effect=AssertionError('gateway run'))
        with patch.object(gw_agent, 'GATEWAY_DIGEST', '0' * 64), \
             patch('llmtool.task_submission_cli.GATEWAY_DIGEST', '0' * 64), \
             patch.object(gw_agent, 'GATEWAY_SOURCE_DIR', self.main_source), \
             patch('llmtool.task_submission_cli.GATEWAY_SOURCE_DIR', self.main_source):
            with self.assertRaises(LLMToolError) as raised:
                self.harness._delegate('stale-gateway.md', route_runner=runner)
        message = str(raised.exception)
        self.assertNotIn('rsync', message)
        self.assertIn('has to be installed there', message)
        runner.assert_not_called()

    def test_stale_refusal_with_matching_source_gives_copy_command(self):
        (self.main_source / 'contract.py').write_text(
            (self.main_source / 'contract.py').read_text() + '\n# newer\n')
        fixed_digest = gw_agent._gateway_tree_digest(self.main_source)
        runner = Mock(side_effect=AssertionError('gateway run'))
        with patch.object(gw_agent, 'GATEWAY_DIGEST', fixed_digest), \
             patch('llmtool.task_submission_cli.GATEWAY_DIGEST', fixed_digest), \
             patch.object(gw_agent, 'GATEWAY_SOURCE_DIR', self.main_source), \
             patch('llmtool.task_submission_cli.GATEWAY_SOURCE_DIR', self.main_source):
            with self.assertRaises(LLMToolError) as raised:
                self.harness._delegate('stale-gateway.md', route_runner=runner)
            task_id = self.harness.task_id
        message = str(raised.exception)
        self.assertTrue(message.startswith('DEVELOPER_GW_AGENT_GATEWAY_STALE: '), message)
        self.assertIn(str(SOURCE.parent), message)
        self.assertIn(gw_agent.GATEWAY_VERSION, message)
        self.assertIn(fixed_digest, message)
        self.assertIn('rsync -a --delete --exclude __pycache__', message)
        self.assertIn(str(self.main_source), message)
        self.assertNotIn('has to be installed there', message)
        runner.assert_not_called()
        self.assertEqual(self.harness.server.requests, [])
        task = self.harness.store.get(task_id)
        self.assertEqual(task['state'], 'PM_RESPONDED')
        self.assertIsNone(task.get('developer'))

    def test_matching_install_delegates_as_before(self):
        with patch.object(gw_agent, 'GATEWAY_SOURCE_DIR', self.main_source), \
             patch('llmtool.task_submission_cli.GATEWAY_SOURCE_DIR', self.main_source):
            code, task = self.harness._delegate('fresh-gateway.md')
        self.assertEqual(code, 0)
        self.assertEqual(task['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(task['developer']['changed_files'], ['fresh-gateway.md'])


if __name__ == '__main__':
    unittest.main()
