"""#4139: the OpenCode command screen judges committed content, not checkout bytes.

A checkout that Git itself converts (line endings from .gitattributes) is the
same committed file and must still pass. A file whose checkout really differs,
and a tree entry that is not a regular file, still withhold the command tool.
No secrets: fixed, non-secret fixture text only (Owner #763 A).
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import opencode_direct_developer as odd

from test_opencode_host_commands_4139 import BASH
from test_opencode_several_hosts_4028 import _DONE, _RunCase


def _git(root, *args):
    return subprocess.run(
        ['git', *args], cwd=str(root), check=True, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True).stdout.strip()


def _commit(root, *, link=False):
    """Commit one small tree; return its head after materializing the checkout."""
    (root / '.gitattributes').write_text('*.txt text eol=crlf\n', encoding='utf-8')
    (root / 'source.py').write_text('VALUE = 1\n', encoding='utf-8')
    (root / 'notes.txt').write_text('first\nsecond\n', encoding='utf-8')
    _git(root, 'init', '-q')
    _git(root, 'config', 'user.name', 'llmtool test')
    _git(root, 'config', 'user.email', 'llmtool-test@example.invalid')
    _git(root, 'config', 'core.autocrlf', 'false')
    if link:
        os.symlink('source.py', root / 'linked')
    _git(root, 'add', '-A')
    _git(root, 'commit', '-q', '-m', 'screen fixture')
    # Git converts notes.txt to CRLF on this checkout, as .gitattributes says.
    (root / 'notes.txt').unlink()
    _git(root, 'checkout', '--', 'notes.txt')
    return _git(root, 'rev-parse', 'HEAD')


class ScreenTests(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.root = Path(handle.name).resolve()

    def test_converted_checkout_passes_and_a_real_change_fails(self):
        head = _commit(self.root)
        self.assertEqual((self.root / 'notes.txt').read_bytes(),
                         b'first\r\nsecond\r\n')
        self.assertIs(odd._command_sources_ok(str(self.root), head), True)
        (self.root / 'source.py').write_text('VALUE = 2\n', encoding='utf-8')
        self.assertIs(odd._command_sources_ok(str(self.root), head), False)

    def test_a_non_regular_tree_entry_fails(self):
        head = _commit(self.root, link=True)
        self.assertIs(odd._command_sources_ok(str(self.root), head), False)


class HostRunTests(_RunCase):
    def setUp(self):
        super().setUp()
        self.head = _commit(self.root)
        self.settings = []

    def _remote(self, **kwargs):
        self.calls.append(kwargs['host_entry']['host'])
        self.settings.append(kwargs['opencode_settings'])
        return _DONE

    def _run(self, **more):
        return super()._run(
            head_sha=self.head, read_paths=['notes.txt', 'src.py'], **more)

    def test_a_converted_checkout_gives_the_host_the_command_tool(self):
        result = self._run(remote_commands=True)
        self.assertEqual(result.commands, [])
        self.assertIsNone(result.commands_code)
        self.assertIn(BASH, self.settings[0]['permissions'])

    def test_a_real_local_change_withholds_the_tool_and_sets_the_code(self):
        (self.root / 'src.py').write_text('VALUE = 2\n', encoding='utf-8')
        result = self._run(remote_commands=True)
        self.assertIsNone(result.commands)
        self.assertEqual(result.commands_code, odd.COMMANDS_WITHHELD_CODE)
        self.assertNotIn(BASH, self.settings[0]['permissions'])

    def test_a_mac_run_or_the_setting_off_is_unchanged(self):
        with patch.object(odd, '_command_sources_ok', return_value=False) as screen:
            with self.assertRaises(odd.DirectOpenCodeError) as caught:
                self._run(host_entry=None, remote_commands=True)
            self.assertEqual(caught.exception.direct_opencode_code, 'MAC_REACHED')
            self.assertIsNone(caught.exception.commands_code)
            off = self._run(remote_commands=False)
        self.assertIsNone(off.commands)
        self.assertIsNone(off.commands_code)
        self.assertNotIn(BASH, self.settings[-1]['permissions'])
        screen.assert_not_called()


if __name__ == '__main__':
    unittest.main()
