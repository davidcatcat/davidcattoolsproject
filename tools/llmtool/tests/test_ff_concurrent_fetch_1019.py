"""#1019: a failed fetch does not stop the installed checkout following main.

A concurrent fetch can fail although the exact commit the remote named has
already arrived locally. These tests drive the fast-forward with a fake git
runner only: no network, no real repository, no credential-shaped data
(Owner #763 A).
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

root_dir = str(Path(__file__).resolve().parents[1])
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)

from llmtool import task_advance

LOCAL = '1' * 40
TARGET = '2' * 40
MAIN_REF = 'refs/heads/main'


class _Proc:
    def __init__(self, returncode=0, stdout=b''):
        self.returncode = returncode
        self.stdout = stdout


class _Runner:
    """A fake git runner for one clean fast-forward of LOCAL to TARGET."""

    def __init__(self, *, fetch_ok=True, target_present=True, listed=None):
        self.calls = []
        self.fetch_ok = fetch_ok
        self.target_present = target_present
        self.listed = listed
        self.main = LOCAL

    def __call__(self, _root, args):
        self.calls.append(list(args))
        if args == ['symbolic-ref', '-q', 'HEAD']:
            return _Proc(0, MAIN_REF.encode() + b'\n')
        if args == ['rev-parse', '--verify', f'{MAIN_REF}^{{commit}}']:
            return _Proc(0, self.main.encode() + b'\n')
        if args == ['status', '--porcelain=v1', '-z', '--untracked-files=all']:
            return _Proc(0, b'')
        if args == ['ls-remote', '--heads', 'origin', MAIN_REF]:
            listed = (self.listed if self.listed is not None
                      else f'{TARGET}\t{MAIN_REF}\n'.encode())
            return _Proc(0, listed)
        if args[:1] == ['fetch']:
            return _Proc(0 if self.fetch_ok else 128)
        if args[:2] == ['cat-file', '-e']:
            return _Proc(0 if self.target_present else 1)
        if args[:2] == ['merge-base', '--is-ancestor']:
            return _Proc(0 if args[2:] == [LOCAL, TARGET] else 1)
        if args[:5] == ['diff', '--no-renames', '--name-only', '-z', '--diff-filter=A']:
            return _Proc(0, b'')
        if args[:3] == ['read-tree', '-m', '-u']:
            return _Proc(0)
        if args[:1] == ['update-ref']:
            self.main = args[-2]
            return _Proc(0)
        raise AssertionError(f'unexpected git command: {args}')


class ConcurrentFetchTests(unittest.TestCase):
    def drive(self, **runner_options):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = os.path.realpath(tmp.name)
        os.mkdir(os.path.join(root, '.git'))
        runner = _Runner(**runner_options)
        reason = task_advance._fast_forward_installed_checkout(root, runner)
        return reason, runner

    @staticmethod
    def mutations(runner):
        return [args for args in runner.calls
                if args and args[0] in ('fetch', 'read-tree', 'update-ref')]

    def test_a_failed_fetch_still_follows_main_when_the_named_commit_is_present(self):
        reason, runner = self.drive(fetch_ok=False, target_present=True)
        self.assertIsNone(reason)
        self.assertEqual(runner.main, TARGET)
        self.assertIn(['cat-file', '-e', f'{TARGET}^{{commit}}'], runner.calls)
        self.assertEqual([args for args in runner.calls if args and args[0] == 'fetch'],
                         [['fetch', '--no-auto-gc', '--no-tags', 'origin', MAIN_REF]])
        update_refs = [args for args in runner.calls if args and args[0] == 'update-ref']
        self.assertEqual(len(update_refs), 1)
        self.assertEqual(update_refs[0][-2:], [TARGET, LOCAL])

    def test_a_failed_fetch_without_the_named_commit_leaves_main_as_it_was(self):
        reason, runner = self.drive(fetch_ok=False, target_present=False)
        self.assertEqual(reason, 'FETCH_FAILED')
        self.assertEqual(runner.main, LOCAL)
        self.assertEqual([args for args in self.mutations(runner)
                          if args[0] in ('read-tree', 'update-ref')], [])
        self.assertEqual(len([args for args in self.mutations(runner)
                              if args[0] == 'fetch']), 1)

    def test_no_named_commit_leaves_main_as_it_was(self):
        reason, runner = self.drive(listed=b'')
        self.assertEqual(reason, 'FETCH_FAILED')
        self.assertEqual(runner.main, LOCAL)
        self.assertEqual(self.mutations(runner), [])


if __name__ == '__main__':
    unittest.main()
