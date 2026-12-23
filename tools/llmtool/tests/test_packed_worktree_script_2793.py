"""#2793: the packed D6 script makes project worktrees without its own trust.

The packed tree is built with the present npm build steps, the packed script is
started as a program of its own in isolated mode, and the home holding the
registered project is a temporary folder without llmtool's own trust file.

The script reads the account home with ``pwd.getpwuid``, not ``HOME``, so a
plain isolated child cannot be given the temporary home through the
environment. The direct script runs through a small wrapper that changes only
that one answer for the account's home (``pwd.getpwuid``) and then runs the
script. The CLI run starts the script itself from ``project worktree``, so a
temporary ``sitecustomize.py`` on ``PYTHONPATH`` gives the child the same one
answer; the isolated CLI parent ignores ``PYTHONPATH`` and is not affected.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_trust import TrustFixture


_TOOLS = Path(__file__).resolve().parents[1]
_NPM = _TOOLS / 'npm'
_PROJECT_ORIGIN = 'https://github.com/example/alpha.git'


def _load(module_name, path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_tree = _load('_build_tree_2793_packed', _NPM / 'build_tree.py')
pack_manifest = _load('_pack_manifest_2793_packed', _NPM / 'pack_manifest.py')

# Changes only pwd.getpwuid's home answer, then runs the target script as
# __main__. Arguments: home, fake site directory (or '-'), script, script args.
_CHILD_WRAPPER = (
    "import pwd, runpy, sys\n"
    "_real_getpwuid = pwd.getpwuid\n"
    "_temp_home = sys.argv[1]\n"
    "def _temp_home_getpwuid(uid):\n"
    "    entry = _real_getpwuid(uid)\n"
    "    return pwd.struct_passwd(tuple(entry[:5]) + (_temp_home,) + tuple(entry[6:]))\n"
    "pwd.getpwuid = _temp_home_getpwuid\n"
    "home = sys.argv[1]\n"
    "fake_site = sys.argv[2]\n"
    "script = sys.argv[3]\n"
    "if fake_site != '-':\n"
    "    sys.path.insert(0, fake_site)\n"
    "sys.argv = [script] + sys.argv[4:]\n"
    "runpy.run_path(script, run_name='__main__')\n"
)

_SITECUSTOMIZE_TEMPLATE = (
    "import pwd\n"
    "_real_getpwuid = pwd.getpwuid\n"
    "_home = %r\n"
    "def _temp_home_getpwuid(uid):\n"
    "    entry = _real_getpwuid(uid)\n"
    "    return pwd.struct_passwd(tuple(entry[:5]) + (_home,) + tuple(entry[6:]))\n"
    "pwd.getpwuid = _temp_home_getpwuid\n"
)


def _vendor_yaml_from_environment(vendor):
    spec = importlib.util.find_spec('yaml')
    if spec is None or not spec.submodule_search_locations:
        return False
    source = Path(list(spec.submodule_search_locations)[0])
    target = vendor / 'yaml'
    target.mkdir(parents=True)
    for path in sorted(source.glob('*.py')):
        shutil.copyfile(path, target / path.name)
    return True


def _git(cwd, *args):
    return subprocess.run(
        ['/usr/bin/git', *args], cwd=cwd, check=True,
        capture_output=True, text=True).stdout.strip()


class PackedWorktreeScriptTests(TrustFixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._build_temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._build_temp.cleanup)
        cls.tree = Path(cls._build_temp.name).resolve() / 'tree'
        build_tree.build_tree(_TOOLS, cls.tree)
        vendor = cls.tree / 'python' / '_vendor'
        _vendor_yaml_from_environment(vendor)
        shutil.copyfile(_NPM / 'python_bootstrap.py', cls.tree / 'python_bootstrap.py')
        shutil.copytree(_NPM / 'bin', cls.tree / 'bin')
        (cls.tree / 'package.json').write_text(
            json.dumps({'name': 'example-packed-worktree', 'version': '1.0.0'}),
            encoding='utf-8')
        digest = pack_manifest.write_manifest(cls.tree)
        if len(digest) != 64:
            raise AssertionError(digest)

    def setUp(self):
        super().setUp()
        if self.allow_root:
            self.skipTest('the D6 lifecycle refuses to run as root')
        self.base = self.home.parent
        self.repo = self.base / 'project' / 'alpha'
        self.workspace = self.base / 'project' / 'work'
        self.tasks = self.workspace / 'tasks'
        for directory in (self.repo, self.workspace, self.tasks):
            directory.mkdir(mode=0o700, parents=True)
        _git(self.repo, 'init', '-q', '-b', 'main')
        _git(self.repo, 'config', 'user.name', 'D6 test')
        _git(self.repo, 'config', 'user.email', 'd6@example.invalid')
        _git(self.repo, 'remote', 'add', 'origin', _PROJECT_ORIGIN)
        (self.repo / 'README.md').write_text('project\n', encoding='utf-8')
        _git(self.repo, 'add', 'README.md')
        _git(self.repo, 'commit', '-q', '-m', 'base')
        self.head = _git(self.repo, 'rev-parse', 'HEAD')
        self.register_project()
        self.assertFalse((self.trust_dir / 'trust.json').exists())

    def register_project(self):
        document = dict(
            self.data, project_id='alpha',
            canonical_root=str(self.repo),
            workspace_root=str(self.workspace),
            tasks_root=str(self.tasks),
            repository={'slug': 'example/alpha', 'allowed_origins': [_PROJECT_ORIGIN]},
            repository_identity={'host': 'github.com', 'repository_id': 12},
            root_identity={name: {'device': 1, 'inode': 2}
                           for name in ('canonical_root', 'git_dir')},
            target_branch='main',
            github_identity={'login': 'example', 'user_id': 3},
            permissions={name: False for name in (
                'worktree_write', 'branch_push', 'pull_request_write',
                'issue_write', 'merge')},
            checks=[], ci_trust=None)
        folder = self.trust_dir / 'projects' / 'alpha'
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        (self.trust_dir / 'projects').chmod(0o700)
        raw = json.dumps(document).encode('utf-8')
        (folder / 'trust.json').write_bytes(raw)
        (folder / 'trust.json').chmod(0o600)
        registry = self.trust_dir / 'registry.json'
        registry.write_text(json.dumps({
            'schema_version': 1,
            'projects': {'alpha': {'trust_sha256': hashlib.sha256(raw).hexdigest()}},
            'legacy_migration': None,
        }), encoding='utf-8')
        registry.chmod(0o600)

    def child_env(self):
        env = os.environ.copy()
        env['HOME'] = str(self.home)
        env.pop('XDG_CONFIG_HOME', None)
        env.pop('XDG_STATE_HOME', None)
        env.pop('PYTHONPATH', None)
        env.pop('LLMTOOL_PROJECT', None)
        env.pop('LLMTOOL_D6_TESTING', None)
        return env

    def create_args(self, task_id):
        return (
            '--project', 'alpha', '--task-id', task_id,
            '--agent-id', 'opencode-developer',
            '--session-ref', task_id, '--lease-ref', task_id,
            '--branch', 'test/' + task_id, '--base-sha', self.head)

    def run_script(self, script, *argv, fake_site=None):
        command = [
            sys.executable, '-I', '-B', '-c', _CHILD_WRAPPER,
            str(self.home), str(fake_site) if fake_site is not None else '-',
            str(script), *argv,
        ]
        return subprocess.run(
            command, cwd=str(self.base), env=self.child_env(),
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            check=False, timeout=300)

    def packed_script(self):
        return self.tree / 'python' / 'llmtool' / 'scripts' / 'd6_worktree_lifecycle.py'

    def run_packed_cli(self, *argv):
        site = self.base / 'cli-site'
        site.mkdir(mode=0o700)
        (site / 'sitecustomize.py').write_text(
            _SITECUSTOMIZE_TEMPLATE % str(self.home), encoding='utf-8')
        env = self.child_env()
        env['PYTHONPATH'] = str(site)
        return subprocess.run(
            [sys.executable, '-I', '-B', str(self.tree / 'python_bootstrap.py'), *argv],
            cwd=str(self.base), env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, check=False, timeout=300)

    def assert_worktree_made(self, task_id, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('D6_PROJECT_WORKTREE_READY task_id=' + task_id, result.stdout)
        root = self.tasks / task_id
        self.assertTrue((root / 'README.md').is_file())
        record = json.loads(
            (self.repo / '.git' / 'llmtool-worktrees' / (task_id + '.json'))
            .read_text(encoding='utf-8'))
        self.assertEqual((record['project_id'], record['state'], record['lock_state']),
                         ('alpha', 'ACTIVE', 'LOCKED'))

    def test_packed_script_makes_a_project_worktree(self):
        task_id = 'packed-script'
        result = self.run_script(self.packed_script(), *self.create_args(task_id))
        self.assert_worktree_made(task_id, result)

    def test_packed_llmtool_project_worktree_makes_a_project_worktree(self):
        task_id = 'packed-cli'
        result = self.run_packed_cli(
            'project', 'worktree', 'alpha', '--name', task_id,
            '--route', 'opencode-developer', '--branch', 'test/' + task_id,
            '--base-sha', self.head)
        self.assert_worktree_made(task_id, result)

    def test_another_llmtool_on_the_search_path_is_not_used(self):
        fake = self.base / 'fake-site'
        (fake / 'llmtool').mkdir(parents=True)
        marker = self.base / 'fake-llmtool-used'
        (fake / 'llmtool' / '__init__.py').write_text(
            'from pathlib import Path\n'
            'Path(%r).write_text("used")\n'
            'raise RuntimeError("wrong llmtool")\n' % str(marker),
            encoding='utf-8')
        (fake / 'yaml').mkdir()
        (fake / 'yaml' / '__init__.py').write_text(
            'raise RuntimeError("wrong yaml")\n', encoding='utf-8')
        task_id = 'packed-other-llmtool'
        result = self.run_script(
            self.packed_script(), *self.create_args(task_id), fake_site=fake)
        self.assert_worktree_made(task_id, result)
        self.assertFalse(marker.exists())

    def test_checkout_script_still_refuses_with_trust_missing(self):
        checkout_script = _TOOLS / 'scripts' / 'd6_worktree_lifecycle.py'
        result = self.run_script(checkout_script, *self.create_args('checkout-refused'))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, '')
        self.assertEqual(
            result.stderr,
            'STOP: D6 lifecycle rejected (TRUST_MISSING)\n')
        self.assertEqual(list(self.tasks.iterdir()), [])
        self.assertFalse((self.repo / '.git' / 'llmtool-worktrees').exists())


if __name__ == '__main__':
    unittest.main()
