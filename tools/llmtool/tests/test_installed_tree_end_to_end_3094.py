"""End-to-end check of the installed freshness gate (A13.4, #3094).

The packed tree is built once per module run by npm/build_tree.py build_tree()
from the working tree and manifested by npm/pack_manifest.py write_manifest().
Each test copies that tree and runs llmtool/source_freshness.py
require_fresh_source() in a child process rooted at the packed python directory.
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
_NAME = 'llmtool-e2e-fixture'
_VERSION = '1.2.3'
_CHILD = (
    'from llmtool.errors import LLMToolError\n'
    'from llmtool.source_freshness import require_fresh_source\n'
    'try:\n'
    '    print(require_fresh_source())\n'
    'except LLMToolError as error:\n'
    '    print(error.completion_code)\n'
)


def _load(module_name, path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_tree = _load('_build_tree_3094', _NPM / 'build_tree.py')
pack_manifest = _load('_pack_manifest_3094', _NPM / 'pack_manifest.py')


class InstalledTreeEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._build_temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._build_temp.cleanup)
        cls.base_tree = Path(cls._build_temp.name).resolve() / 'tree'
        build_tree.build_tree(_TOOLS, cls.base_tree)
        (cls.base_tree / 'package.json').write_text(
            json.dumps({'name': _NAME, 'version': _VERSION}), encoding='utf-8'
        )
        written = pack_manifest.write_manifest(cls.base_tree)
        if len(written) != 64:
            raise AssertionError(written)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tree = Path(temp.name).resolve() / 'tree'
        shutil.copytree(self.base_tree, self.tree)

    def _gate_result(self):
        env = os.environ.copy()
        env.pop('LLMTOOL_ALLOW_STALE_SOURCE', None)
        env['PYTHONPATH'] = str(self.tree / 'python')
        proc = subprocess.run(
            [sys.executable, '-c', _CHILD],
            cwd=str(self.tree.parent),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        return proc.stdout.strip()

    def test_fresh_packed_tree_passes(self):
        self.assertEqual(self._gate_result(), 'FRESH')

    def test_changed_packed_python_file_is_refused(self):
        target = self.tree / 'python' / 'llmtool' / 'artifact_manifest.py'
        data = target.read_bytes()
        prefix = b'"""Build'
        self.assertTrue(data.startswith(prefix))
        # Same length and still valid Python; one byte in the docstring differs.
        target.write_bytes(b'"""build' + data[len(prefix):])
        self.assertEqual(
            self._gate_result(), 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'
        )

    def test_changed_metadata_version_is_refused(self):
        metadata_path = self.tree / 'python' / 'install-metadata.json'
        metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
        metadata['package_version'] = metadata['package_version'] + '.1'
        metadata_path.write_text(json.dumps(metadata), encoding='utf-8')
        self.assertEqual(
            self._gate_result(), 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'
        )


if __name__ == '__main__':
    unittest.main()
