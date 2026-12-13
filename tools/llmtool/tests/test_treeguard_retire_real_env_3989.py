"""D6 retirement of a TreeGuard-made tree holding a real virtual environment.

The environment sits under the rebuildable ``tools/llmtool/.venv/`` and holds
a file named like pip's bundled public certificate list, a name the backup's
credential-name rule matches. Its content is a synthetic placeholder.
"""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import venv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_d6_treeguard_create_3989 import TreeGuardFixture, _git, lifecycle  # noqa: E402

VENV = "tools/llmtool/.venv"
BUNDLE = VENV + "/lib/site-packages/pip/_vendor/certifi/cacert.pem"


class RealEnvironmentRetireTests(TreeGuardFixture, unittest.TestCase):
    task = "venv-retire-test"

    def prepare(self, tracked=()):
        """A merged task tree with a real ignored venv; ``tracked`` files are committed."""
        self._write_setting('{"schema_version":1,"operations":["create","retire"]}')
        self.root = self._create(self.task, self.setting)[0]
        (self.root / ".gitignore").write_text(VENV + "/\n")
        for name in tracked:
            (self.root / name).write_text("synthetic placeholder\n")
        _git(self.root, "add", ".gitignore", *tracked)
        _git(self.root, "commit", "-m", "task changes")
        self.head = _git(self.root, "rev-parse", "HEAD")
        _git(self.source, "merge", "--ff-only", "test/" + self.task)
        _git(self.source, "update-ref", "refs/remotes/origin/main", "HEAD")
        venv.create(self.root / VENV, with_pip=False)
        bundle = self.root / BUNDLE
        bundle.parent.mkdir(parents=True, exist_ok=True)
        bundle.write_text("synthetic placeholder\n")
        self.before = dict(self._record(self.task), state="INTEGRATED", head_sha=self.head)
        (self.registry / (self.task + ".json")).write_text(json.dumps(self.before))
        self.guard_record = self.source / ".git" / "treeguard" / (self.task + ".json")
        backups = tempfile.TemporaryDirectory()
        self.addCleanup(backups.cleanup)
        self.backup_root = Path(backups.name)

    def retire(self, execute=True):
        output = io.StringIO()
        with patch.object(lifecycle, "_live_pids", return_value=[]), \
                patch.object(lifecycle, "BACKUP_ROOT", self.backup_root), \
                contextlib.redirect_stdout(output):
            lifecycle.retire_worktrees(canonical_root=self.source, task_ids=[self.task],
                                       execute=execute, treeguard_setting_path=self.setting)
        return json.loads(output.getvalue())

    def directories(self):
        return sorted(path.name for path in self.registry.iterdir() if path.is_dir())

    def assert_kept(self, directories):
        self.assertEqual(self._record(self.task), self.before)
        self.assertTrue((self.root / BUNDLE).is_file())
        self.assertEqual(json.loads(self.guard_record.read_text())["state"], "ACTIVE")
        self.assertEqual(self.directories(), directories)

    def test_named_environment_is_retired_without_backing_it_up(self):
        self.prepare()
        dry = self.retire(execute=False)
        self.assertEqual((dry["result"], dry["treeguard_plan"]["code"]),
                         ("RETIRE_READY", "RETIRE_ALLOWED"), dry)
        result = self.retire()
        self.assertEqual(result["result"], "REMOVED", result)
        self.assertFalse(self.root.exists())
        self.assertEqual(self._record(self.task)["state"], "REMOVED")
        self.assertEqual(json.loads(self.guard_record.read_text())["state"], "RETIRED")
        with tarfile.open(Path(result["treeguard_backup"]) / "untracked.tar") as archive:
            self.assertEqual([name for name in archive.getnames()
                              if name.startswith(VENV + "/")], [])

    def test_credential_name_outside_named_paths_blocks_dry_run_and_execute_alike(self):
        self.prepare(tracked=["server.pem"])
        directories = self.directories()
        for execute in (False, True):
            with self.subTest(execute=execute):
                result = self.retire(execute=execute)
                self.assertEqual(result["result"], "BLOCKED", result)
                self.assertIn("CREDENTIAL_PATH", result["reasons"])
                self.assert_kept(directories)

    def test_blocked_execute_leaves_no_new_directory(self):
        self.prepare()
        directories = self.directories()
        real = subprocess.run
        refused = subprocess.CompletedProcess([], 1, b'{"kind":"refused","code":"RETIRE_REFUSED",'
                                                     b'"reasons":["STALE_PLAN"]}')
        for reply, reason in ((refused, "STALE_PLAN"),
                              (subprocess.TimeoutExpired(["treeguard"], 600),
                               lifecycle.TREEGUARD_RETIRE_TIMEOUT)):
            def runner(argv, **kwargs):
                if "retire-execute" not in argv:
                    return real(argv, **kwargs)
                if isinstance(reply, BaseException):
                    raise reply
                return reply

            with self.subTest(reason=reason), patch.object(subprocess, "run", side_effect=runner):
                result = self.retire()
                self.assertIn(reason, result["reasons"])
                self.assertNotIn("treeguard_backup", result)
                self.assert_kept(directories)
                self.assertEqual(list(self.backup_root.iterdir()), [])

    def test_stop_after_backup_keeps_it_outside_the_registry(self):
        self.prepare()
        entries = sorted(path.name for path in self.registry.iterdir())
        real = subprocess.run
        # TreeGuard wrote the backup, then its post-backup gate refused.
        refused = subprocess.CompletedProcess([], 1, b'{"kind":"refused","code":"RETIRE_REFUSED",'
                                                     b'"reasons":["STALE_PLAN"]}')

        def runner(argv, **kwargs):
            if "retire-execute" not in argv:
                return real(argv, **kwargs)
            backup = Path(argv[argv.index("--backup-to") + 1])
            backup.mkdir()
            (backup / "manifest.json").write_text('{"synthetic": true}')
            return refused

        with patch.object(subprocess, "run", side_effect=runner):
            result = self.retire()
        self.assertEqual(result["result"], "BLOCKED", result)
        self.assertIn("STALE_PLAN", result["reasons"])
        self.assertEqual(sorted(path.name for path in self.registry.iterdir()), entries)
        backup = Path(result["treeguard_backup"])
        self.assertIn(self.backup_root, backup.parents)
        self.assertEqual((backup / "manifest.json").read_text(), '{"synthetic": true}')
        self.assert_kept(self.directories())


if __name__ == "__main__":
    unittest.main()
