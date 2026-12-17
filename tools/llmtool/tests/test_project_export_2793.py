"""Offline export of a recorded project commit (#2793)."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from llmtool import project_git_network as network
from llmtool import project_git_runner as runner
from llmtool import project_publish as publish
from test_project_git_network_2793 import Fixture, ORIGIN, SLUG, _marker_program


class ProjectExportTests(unittest.TestCase):
    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.fx = Fixture(base.name)
        self.root = self.fx.worktree
        target = publish.ProjectTarget(self.fx.root, self.fx.common, SLUG,
                                       (ORIGIN,), 'example-project', 'task')
        self.export = publish.project_export_runner(target)
        self.sign_in = self.enterContext(mock.patch.object(network, '_signed_in'))
        self.addCleanup(self.sign_in.assert_not_called)
        self.execute = self.enterContext(mock.patch.object(
            runner, '_execute', wraps=runner._execute))

    def commit(self):
        self.fx.read('add', '-A')
        self.fx.read('commit', '-qm', 'fixture')
        return self.fx.read('rev-parse', 'HEAD')

    def test_older_commit_and_isolated_reads(self):
        (self.root / 'bin').mkdir()
        script = self.root / 'bin' / 'run'
        script.write_bytes(b'original\n')
        script.chmod(0o755)
        (self.root / 'link').symlink_to('bin/run')
        (self.root / '.gitattributes').write_text('README filter=marker\n')
        old = self.commit()
        script.write_bytes(b'changed\n')
        self.commit()
        (self.root / 'extra').touch()
        program = _marker_program(self.fx.bin / 'filter', self.fx.markers / 'ran')
        self.fx.read('config', 'filter.marker.smudge', str(program))
        self.fx.read('cat-file', '--filters', 'HEAD:README')
        self.assertEqual(self.fx.markers_left(), ['ran'])
        self.fx.clear_markers()

        with self.export(old) as path:
            tree = Path(path)
            self.assertEqual(set(p.relative_to(tree).as_posix() for p in tree.rglob('*')),
                             {'README', 'bin', 'bin/run', 'link', '.gitattributes'})
            self.assertEqual((tree / 'bin/run').read_bytes(), b'original\n')
            self.assertTrue((tree / 'bin/run').stat().st_mode & 0o100)
            self.assertFalse((tree / 'README').stat().st_mode & 0o100)
            self.assertEqual(os.readlink(tree / 'link'), 'bin/run')
            self.assertEqual(list(tree.parent.iterdir()), [tree])
            calls = self.execute.call_args_list
            self.assertEqual([call.args[1] for call in calls], [
                ('config', '--list', '-z', '--show-scope', '--includes'),
                ('cat-file', '-t', old), ('ls-tree', '-r', '-z', '--full-tree', old),
                ('archive', '--format=tar', old)])
            for call in calls:
                private, _, env = call.args
                self.assertEqual(private, env['GIT_DIR'])
                self.assertEqual(Path(private).parent, tree.parent)
                self.assertEqual(Path(env['HOME']).parent, Path(private))
                self.assertEqual(Path(env['TMPDIR']).parent, Path(private))
                self.assertEqual(env['GIT_ALTERNATE_OBJECT_DIRECTORIES'],
                                 str(self.fx.repo / '.git/objects'))
                self.assertNotIn('GH_CONFIG_DIR', env)
        self.assertFalse(tree.parent.exists())
        self.assertEqual(self.fx.markers_left(), [])

    def refused(self, commit):
        with self.assertRaises(runner.ProjectGitError) as caught:
            with self.export(commit):
                self.fail('unexpected export')
        self.assertEqual(caught.exception.code, network.EXPORT_FAILED)
        private = Path(self.execute.call_args.args[0])
        self.assertFalse(private.parent.exists())

    def test_private_setting(self):
        with mock.patch.object(network, 'PRIVATE_CONFIG',
                               network.PRIVATE_CONFIG + '\tfilemode = true\n'):
            self.refused(self.fx.head)
        self.assertEqual(self.execute.call_count, 1)

    def test_gitlink(self):
        self.fx.read('update-index', '--add', '--cacheinfo',
                     '160000,' + self.fx.head + ',nested')
        self.fx.read('commit', '-qm', 'gitlink')
        self.refused(self.fx.read('rev-parse', 'HEAD'))
        self.assertEqual(self.execute.call_count, 3)

    def test_archive_omission(self):
        (self.root / '.gitattributes').write_text('README export-ignore\n')
        self.refused(self.commit())
        self.assertEqual(self.execute.call_count, 4)

    def test_archive_blob_change(self):
        (self.root / '.gitattributes').write_text('README export-subst\n')
        (self.root / 'README').write_text('$Format:%H$\n')
        self.refused(self.commit())
        self.assertEqual(self.execute.call_count, 4)
