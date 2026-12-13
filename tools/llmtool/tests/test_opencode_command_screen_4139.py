"""#4139: the OpenCode command-tool screen judges the committed content.

The host run is given the committed blobs. A checkout that differs only by
Git's own ``eol=crlf`` conversion is therefore still the same content, while a
real local change, or an entry that is not a regular file, still withholds the
command tool and leaves a fixed code on the run's outcome.

The repositories are temporary, local Git repositories; no SSH, network, host
access or provider process is involved. Fixed, non-secret values only
(Owner #763 A).
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from llmtool import opencode_direct_developer as odd

_FILE = b"print('hello')\n"
_CHANGED = b"print('hello')\r\nprint('changed')\r\n"


def _git(root, *args):
    """Run one local test Git command, with no user or system configuration."""
    environment = {
        'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
        'HOME': str(root),
        'GIT_CONFIG_GLOBAL': '/dev/null',
        'GIT_CONFIG_NOSYSTEM': '1',
    }
    return subprocess.run(
        ['git', '-c', 'user.name=Screen Test',
         '-c', 'user.email=screen@example.invalid', *args],
        cwd=root, env=environment, check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class CheckoutScreenTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='opencode-screen-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / '.gitattributes').write_bytes(b'*.py text eol=crlf\n')
        (self.root / 'src.py').write_bytes(_FILE)
        _git(self.root, 'init', '-q')
        _git(self.root, 'add', '-A')
        _git(self.root, 'commit', '-q', '-m', 'initial')
        self.head = _git(self.root, 'rev-parse', 'HEAD').stdout.decode('ascii').strip()
        self._recheckout()

    def _recheckout(self):
        source = self.root / 'src.py'
        if source.is_symlink() or source.exists():
            source.unlink()
        _git(self.root, 'checkout', '--', 'src.py')

    def test_a_crlf_checkout_of_an_lf_commit_passes_and_gets_the_tool(self):
        self.assertEqual((self.root / 'src.py').read_bytes(),
                         b"print('hello')\r\n")
        self.assertTrue(odd._command_sources_ok(str(self.root), self.head))
        self.assertEqual(
            odd._command_tool_status(
                str(self.root), self.head, hosts=('host.example',),
                remote_commands=True),
            (True, None))

    def test_a_real_change_still_fails_beside_the_new_check(self):
        (self.root / 'src.py').write_bytes(_CHANGED)
        self.assertFalse(odd._command_sources_ok(str(self.root), self.head))
        self.assertEqual(
            odd._command_tool_status(
                str(self.root), self.head, hosts=('host.example',),
                remote_commands=True),
            (False, odd.COMMAND_TOOL_WITHHELD))
        self._recheckout()
        self.assertTrue(odd._command_sources_ok(str(self.root), self.head))

    def test_an_entry_that_is_not_a_regular_file_still_fails(self):
        source = self.root / 'src.py'
        source.unlink()
        os.symlink('elsewhere.py', source)
        self.assertFalse(odd._command_sources_ok(str(self.root), self.head))
        self.assertEqual(
            odd._command_tool_status(
                str(self.root), self.head, hosts=('host.example',),
                remote_commands=True),
            (False, odd.COMMAND_TOOL_WITHHELD))


class MainBehaviourTests(unittest.TestCase):
    def test_a_mac_run_and_a_run_with_the_setting_off_are_as_main(self):
        # No named host and the setting off never call the screen.
        self.assertEqual(
            odd._command_tool_status('/nonexistent', None, hosts=(),
                                     remote_commands=True),
            (False, None))
        self.assertEqual(
            odd._command_tool_status('/nonexistent', None,
                                     hosts=('host.example',),
                                     remote_commands=False),
            (False, None))


if __name__ == '__main__':
    unittest.main()
