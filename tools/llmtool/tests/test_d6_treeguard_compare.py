"""Read-only D6 registry vs TreeGuard identity comparison tests."""

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS / "scripts"))

import d6_treeguard_compare as compare  # noqa: E402


_ENV = dict(os.environ)
_ENV.update({
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_TERMINAL_PROMPT": "0",
})


def _git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=str(cwd), check=True, env=_ENV,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ).stdout.strip()


def _snapshot(root):
    """Every file under root as (relative path -> mode, content digest)."""
    result = {}
    for base, directories, files in os.walk(str(root)):
        directories.sort()
        for name in sorted(files):
            path = Path(base) / name
            relative = str(path.relative_to(root))
            if path.is_symlink():
                result[relative] = ("symlink", os.readlink(path))
                continue
            info = path.stat()
            result[relative] = (
                stat.S_IMODE(info.st_mode),
                hashlib.sha256(path.read_bytes()).hexdigest(),
            )
    return result


class D6TreeGuardCompareTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")
        _git(self.repo, "symbolic-ref", "HEAD", "refs/heads/main")
        _git(self.repo, "commit", "-q", "--allow-empty", "-m", "base")
        self.base = _git(self.repo, "rev-parse", "HEAD")
        self.common = Path(_git(
            self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        self.registry = self.common / "llmtool-worktrees"
        self.registry.mkdir(mode=0o700)

    def _worktree(self, name):
        worktree = self.root / name
        _git(self.repo, "worktree", "add", "-q", "-b", "branch-" + name,
             str(worktree), self.base)
        os.chmod(worktree, 0o700)
        _git(self.repo, "worktree", "lock", str(worktree))
        return worktree

    def _record(self, task_id, worktree, **overrides):
        info = worktree.lstat()
        record = {
            "task_id": task_id,
            "root_realpath": str(worktree.resolve()),
            "physical_identity": {
                "device": info.st_dev,
                "inode": info.st_ino,
                "uid": info.st_uid,
                "mode": "0o700",
            },
            "branch": _git(worktree, "branch", "--show-current"),
            "head_sha": _git(worktree, "rev-parse", "HEAD"),
            "lock_state": "LOCKED",
            "state": "ACTIVE",
            "git_common_dir": str(self.common),
        }
        record.update(overrides)
        return record

    def _write_record(self, filename, record):
        path = self.registry / (filename + ".json")
        path.write_text(json.dumps(record), encoding="utf-8")
        os.chmod(path, 0o600)
        return path

    def test_reports_agree_differ_and_uncomparable_on_temporary_repositories(self):
        agreeing = self._worktree("agree")
        self._write_record("a-agree", self._record("task-agree", agreeing))

        differing = self._worktree("differ")
        self._write_record("b-differ", self._record(
            "task-differ", differing, head_sha="f" * 40))

        gone = self._record("task-gone", agreeing)
        gone["root_realpath"] = str(self.root / "gone")
        self._write_record("c-gone", gone)

        report = compare.collect_comparison(registry_dir=self.registry)

        self.assertEqual(report["agree"], 1)
        self.assertEqual(report["differ"], 1)
        self.assertEqual(report["uncomparable"], 1)
        self.assertEqual(report["differences"], [
            {"task_id": "task-differ", "reasons": ["HEAD_MISMATCH"]},
        ])
        self.assertEqual(report["uncomparable_items"], [
            {"task_id": "task-gone", "reasons": ["WORKTREE_GONE"]},
        ])

    def test_run_changes_no_registry_worktree_or_git_file(self):
        worktree = self._worktree("stable")
        self._write_record("a-stable", self._record("task-stable", worktree))

        before = _snapshot(self.root)
        report = compare.collect_comparison(registry_dir=self.registry)
        after = _snapshot(self.root)

        self.assertEqual(report["agree"], 1)
        self.assertEqual(after, before)

    def test_one_unreadable_record_does_not_stop_the_rest(self):
        broken = self.registry / "a-broken.json"
        broken.write_text("{not json", encoding="utf-8")
        os.chmod(broken, 0o600)
        worktree = self._worktree("good")
        self._write_record("b-good", self._record("task-good", worktree))

        report = compare.collect_comparison(registry_dir=self.registry)

        self.assertEqual(report["agree"], 1)
        self.assertEqual(report["differ"], 0)
        self.assertEqual(report["uncomparable"], 1)
        self.assertEqual(report["uncomparable_items"], [
            {"task_id": "a-broken", "reasons": ["D6_REGISTRY_INVALID"]},
        ])


if __name__ == "__main__":
    unittest.main()
