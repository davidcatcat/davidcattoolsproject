"""CLI wiring and installed-write gate tests for ``llmtool lifecycle`` (#2793)."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from llmtool import cli, source_freshness
from llmtool import lifecycle_backup as lb
from llmtool import lifecycle_inventory as li


def _snapshot(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob('*'))
        if path.is_file()
    }


class LifecycleCliWiringTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='llmtool-lcwire-test-')
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o700)
        self.cfg_dir = self.home / '.config' / 'llmtool'

    def _write_policy(self, schema_version: int, label: str) -> bytes:
        self.cfg_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {'schema_version': schema_version, 'label': label}
        ).encode('utf-8')
        (self.cfg_dir / li.POLICY_FILE).write_bytes(payload)
        return payload

    def _call_cli(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {'HOME': str(self.home)}, clear=True), \
                contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = cli.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_lifecycle_actions_run_from_cli_in_source_checkout(self):
        orig_policy = self._write_policy(1, 'synthetic-original')

        code, out, err = self._call_cli(['lifecycle', 'inventory'])
        self.assertEqual(code, 0)
        self.assertEqual(err, '')
        self.assertIn(li.POLICY_FILE, out)
        self.assertIn(li.STATE_VERSIONED, out)

        code, out, err = self._call_cli(['lifecycle', 'backup'])
        self.assertEqual(code, 0)
        self.assertEqual(err, '')
        backup_path = out.strip()
        self.assertTrue(Path(backup_path).is_dir())
        self.assertEqual(lb.check_backup_set(backup_path), lb.CHECK_OK)

        code, out, err = self._call_cli(['lifecycle', 'check', backup_path])
        self.assertEqual(code, 0)
        self.assertEqual(err, '')
        self.assertEqual(out, lb.CHECK_OK + '\n')

        self._write_policy(2, 'synthetic-updated')
        code, out, err = self._call_cli(['lifecycle', 'restore', backup_path])
        self.assertEqual(code, 0)
        self.assertEqual(err, '')
        pre_restore_path = out.strip()
        self.assertTrue(Path(pre_restore_path).is_dir())
        self.assertNotEqual(pre_restore_path, backup_path)
        self.assertEqual((self.cfg_dir / li.POLICY_FILE).read_bytes(), orig_policy)

    def test_non_fresh_install_refuses_backup_and_restore_and_writes_nothing(self):
        self._write_policy(1, 'synthetic-original')
        backup_path = lb.create_backup_set({}, str(self.home))
        refusal = 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'

        for argv in (
            ['lifecycle', 'backup'],
            ['lifecycle', 'restore', str(backup_path)],
        ):
            with self.subTest(argv=argv):
                before = _snapshot(self.base)
                with patch.object(source_freshness, 'install_state',
                                  return_value=refusal):
                    code, out, err = self._call_cli(argv)
                self.assertEqual(code, 1)
                self.assertEqual(out, '')
                self.assertEqual(err, 'llmtool: ' + refusal + '\n')
                self.assertEqual(_snapshot(self.base), before)

    def test_non_fresh_install_does_not_refuse_inventory_and_check(self):
        self._write_policy(1, 'synthetic-original')
        backup_path = lb.create_backup_set({}, str(self.home))
        refusal = 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'

        with patch.object(source_freshness, 'install_state',
                          return_value=refusal):
            code, out, err = self._call_cli(['lifecycle', 'inventory'])
            self.assertEqual(code, 0)
            self.assertEqual(err, '')
            self.assertIn(li.POLICY_FILE, out)

            code, out, err = self._call_cli(['lifecycle', 'check', str(backup_path)])
            self.assertEqual(code, 0)
            self.assertEqual(err, '')
            self.assertEqual(out, lb.CHECK_OK + '\n')


if __name__ == '__main__':
    unittest.main()
