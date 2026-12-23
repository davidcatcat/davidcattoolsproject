"""scripts/installed_copy_lifecycle_walk.py (#2793): order, refusals and checkout safety.

The lifecycle walk itself needs an empty account and is not run here. Stand-ins
take the place of its commands, and a temporary folder takes the place of the
account's home.
"""

import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

_SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'installed_copy_lifecycle_walk.py'
_SPEC = importlib.util.spec_from_file_location('_installed_copy_lifecycle_walk_2793', _SCRIPT)
walk = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(walk)

_USER = (1000, 1000)

STEP_NAMES = [
    'both-copies-built',
    'setup',
    'project-registered',
    'inventory',
    'backup',
    'check-backup',
    'uninstall-report-older',
    'newer-copy-in-place',
    'uninstall-report-newer',
    'project-still-listed',
    'manifest-moved-away',
    'backup-refused',
    'inventory-still-answers',
    'check-still-answers',
    'manifest-put-back',
    'older-copy-in-place',
    'restore-from-backup',
    'project-still-listed-after-restore',
    'settings-same-as-backup',
    'uninstall-report',
    'package-folder-taken-away',
    'settings-and-task-folder-still-there',
]


class InstalledCopyLifecycleWalkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / 'private-home'
        self.home.mkdir()
        self.lines = []

    def _walk(self, make_steps, user_ids=_USER):
        return walk.walk(self.home, self.lines.append, make_steps, user_ids)

    def _report(self):
        return [line for line in self.lines if line.count(' | ') == 3
                and line not in walk.NOTICE]

    def test_order_and_names_of_steps_with_stand_ins_for_the_commands(self):
        def make_steps(place, signals):
            prepared = walk.LifecycleWalk(_SCRIPT.parents[1], place, signals)
            prepared.make_stand_ins()
            steps = list(prepared.steps())
            for step in steps:
                step.run = lambda: walk.Outcome(walk.DONE, 0)
            return steps

        self.assertEqual(self._walk(make_steps), 0)
        self.assertEqual(self._report(),
                         [name + ' | done | exit 0 | -' for name in STEP_NAMES])
        self.assertIn('npm is not started', '\n'.join(self.lines))

    def test_a_step_that_differs_from_the_run_sheet_is_refused_and_goes_on(self):
        def make_steps(place, signals):
            prepared = walk.LifecycleWalk(_SCRIPT.parents[1], place, signals)
            prepared.llmtool = lambda *argv, **options: (0, '/made-up/backup\n')
            steps = list(prepared.steps())
            for step in steps:
                if step.name == 'backup-refused':
                    step.run = prepared.backup_refused
                else:
                    step.run = lambda: walk.Outcome(walk.DONE, 0)
            return steps

        self.assertEqual(self._walk(make_steps), 0)
        report = self._report()
        self.assertIn('backup-refused | refused | exit 0 | WALK_BACKUP_NOT_REFUSED',
                      report)
        index = report.index('backup-refused | refused | exit 0 | WALK_BACKUP_NOT_REFUSED')
        self.assertEqual(report[index + 1], 'inventory-still-answers | done | exit 0 | -')
        self.assertEqual(report[index + 2], 'check-still-answers | done | exit 0 | -')

        place = walk.Place(self.home)
        prepared = walk.LifecycleWalk(_SCRIPT.parents[1], place, walk.Signals())
        prepared.llmtool = lambda *argv, **options: (
            1, 'llmtool: LLMTOOL_ARTIFACT_IDENTITY_MISMATCH\n')
        outcome = prepared.backup_refused()
        self.assertEqual((outcome.state, outcome.exit_code, outcome.code),
                         (walk.DONE, 1, 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'))
        prepared.llmtool = lambda *argv, **options: (
            0, 'llmtool version: 9.9.9\n' + walk.VERIFIED_INSTALL + '\n')
        outcome = prepared.uninstall_report_older()
        self.assertEqual(outcome.state, walk.REFUSED)
        self.assertEqual(outcome.code, 'WALK_UNINSTALL_REPORT_VERSION_MISMATCH')

    def test_refuses_an_account_with_llmtool_files_and_keeps_them(self):
        def fail_steps(place, signals):
            raise AssertionError('steps must not start in this account')

        for name in walk.LLMTOOL_DIRS:
            with self.subTest(name=name):
                self.lines.clear()
                folder = self.home / name
                folder.parent.mkdir(parents=True, exist_ok=True)
                folder.symlink_to(self.home / 'absent')
                self.assertEqual(self._walk(fail_steps), walk.EXIT_NOT_STARTED)
                self.assertEqual(len(self.lines), 1)
                self.assertIn('WALK_ACCOUNT_HAS_LLMTOOL_FILES', self.lines[0])
                self.assertNotIn(str(self.home), self.lines[0])
                self.assertTrue(folder.is_symlink())
                folder.unlink()

    def test_build_copies_changes_only_the_built_trees_and_not_the_checkout(self):
        source = _SCRIPT.parents[1]
        npm = source / 'npm'
        tracked = [npm / 'package.json', source / 'pyproject.toml',
                   npm / 'python_bootstrap.py']
        tracked.extend(sorted(path for path in (npm / 'bin').rglob('*')
                              if path.is_file()))
        before = {path: hashlib.sha256(path.read_bytes()).hexdigest()
                  for path in tracked}

        place = walk.Place(self.home)
        place.make()
        self.addCleanup(place.clean_up)
        prepared = walk.LifecycleWalk(source, place, walk.Signals())
        manifest_versions = []

        def fake_python(*argv, **options):
            script = Path(str(argv[0]))
            if script.name == 'build_tree.py':
                tree = Path(str(argv[2]))
                (tree / 'python' / 'llmtool').mkdir(parents=True)
                (tree / 'package.json').write_text(
                    json.dumps({'name': 'llmtool-placeholder',
                                'version': '0.0.0-placeholder'}) + '\n',
                    encoding='utf-8')
                (tree / 'python' / 'pyproject.toml').write_text(
                    '[project]\nname = "llmtool"\nversion = "0.0.0-placeholder"\n',
                    encoding='utf-8')
                (tree / 'python' / 'llmtool' / '__init__.py').write_text(
                    '', encoding='utf-8')
                return 0, ''
            if script.name == 'pack_manifest.py':
                tree = Path(str(argv[1]))
                package = json.loads((tree / 'package.json').read_text(encoding='utf-8'))
                text = (tree / 'python' / 'pyproject.toml').read_text(encoding='utf-8')
                version_line = [line for line in text.splitlines()
                                if line.startswith('version =')][0]
                manifest_versions.append(
                    (package['version'], version_line.split('"')[1]))
                return 0, 'a' * 64 + '\n'
            raise AssertionError('unexpected command: ' + script.name)

        prepared.python = fake_python
        old_outcome = prepared._prepare_copy(
            prepared.old_tree, prepared.old_copy, walk.OLD_VERSION)
        new_outcome = prepared._prepare_copy(
            prepared.new_tree, prepared.new_copy, walk.NEW_VERSION)
        self.assertEqual((old_outcome.state, new_outcome.state), (walk.DONE, walk.DONE))
        self.assertEqual(manifest_versions,
                         [(walk.OLD_VERSION, walk.OLD_VERSION),
                          (walk.NEW_VERSION, walk.NEW_VERSION)])
        self.assertNotEqual(walk.OLD_VERSION, walk.NEW_VERSION)
        for copy_path, version in ((prepared.old_copy, walk.OLD_VERSION),
                                   (prepared.new_copy, walk.NEW_VERSION)):
            package = json.loads((copy_path / 'package.json').read_text(encoding='utf-8'))
            text = (copy_path / 'python' / 'pyproject.toml').read_text(encoding='utf-8')
            self.assertEqual(package['version'], version)
            self.assertIn('version = "' + version + '"', text)
        after = {path: hashlib.sha256(path.read_bytes()).hexdigest()
                 for path in tracked}
        self.assertEqual(after, before)


if __name__ == '__main__':
    unittest.main()
