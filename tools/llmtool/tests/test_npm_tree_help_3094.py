"""#3094: llmtool --help runs from a built and manifested tree alone.

The tree is built from this repository's working tree by npm/build_tree.py
build_tree() and manifested by npm/pack_manifest.py write_manifest(). The
command line entry (llmtool.entrypoint main, as npm/python_bootstrap.py starts
it) then runs in a child Python whose module search path holds only the tree's
python directory, its _vendor folder and the standard library, from a working
directory outside the repository. At start the entry loads policy.json through
llmtool/repair_policy_limits.py policy_path(), so the tree must carry
python/policy.json.
"""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


_TOOLS = Path(__file__).resolve().parents[1]
_NPM = _TOOLS / 'npm'
_NAME = 'llmtool-help-fixture'
_VERSION = '1.2.3'
# -I ignores PYTHONPATH and user site; -S drops site-packages. The child adds
# only the tree's python directory and its _vendor folder, like
# npm/python_bootstrap.py _run().
_CHILD = (
    'import sys\n'
    'core, vendor = sys.argv[1], sys.argv[2]\n'
    'sys.path[0:0] = [core, vendor]\n'
    'from llmtool.entrypoint import main\n'
    "sys.argv = ['llmtool', '--help']\n"
    'raise SystemExit(main())\n'
)


def _load(module_name, path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_tree = _load('_build_tree_help_3094', _NPM / 'build_tree.py')
pack_manifest = _load('_pack_manifest_help_3094', _NPM / 'pack_manifest.py')


def _vendor_yaml_from_environment(vendor):
    """Copy the test environment's pure-Python PyYAML files into vendor."""
    spec = importlib.util.find_spec('yaml')
    if spec is None or not spec.submodule_search_locations:
        return False
    source = Path(list(spec.submodule_search_locations)[0])
    target = vendor / 'yaml'
    target.mkdir(parents=True)
    for path in sorted(source.glob('*.py')):
        shutil.copyfile(path, target / path.name)
    return True


class TreeHelpTests(unittest.TestCase):
    def test_help_exits_zero_from_built_tree_outside_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            tree = base / 'tree'
            written = build_tree.build_tree(_TOOLS, tree)
            self.assertIn('python/policy.json', written)
            self.assertIn('python/pyproject.toml', written)

            vendor = tree / 'python' / '_vendor'
            if not (vendor.is_dir() and any(vendor.iterdir())):
                if not _vendor_yaml_from_environment(vendor):
                    self.skipTest('PyYAML is not available in the test environment')

            (tree / 'package.json').write_text(
                json.dumps({'name': _NAME, 'version': _VERSION}), encoding='utf-8'
            )
            digest = pack_manifest.write_manifest(tree)
            self.assertEqual(len(digest), 64, digest)

            work = base / 'work'
            work.mkdir()
            env = os.environ.copy()
            env.pop('PYTHONPATH', None)
            env.pop('LLMTOOL_ALLOW_STALE_SOURCE', None)
            proc = subprocess.run(
                [sys.executable, '-I', '-S', '-c', _CHILD,
                 str(tree / 'python'), str(vendor)],
                cwd=str(work),
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=300,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])


if __name__ == '__main__':
    unittest.main()
