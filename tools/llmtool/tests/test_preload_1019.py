"""#1019: long-running commands load the whole package before they run."""

import importlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch
import uuid

import llmtool
from llmtool import cli, preload, source_freshness, task_submission_cli
from llmtool.errors import LLMToolError

PACKAGE_DIR = Path(llmtool.__file__).resolve().parent
LOAD_ACTIONS = ('advance', 'delegate', 'drive', 'high-debug', 'remote-test', 'repair',
                'retry-start', 'review-dispatch')
MUST_NOT_LOAD = 'raise RuntimeError("excluded module was loaded")\n'


class FixturePackageCase(unittest.TestCase):
    """Point the load step at a small throwaway package."""

    def make_package(self, files):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        name = 'preload_fixture_' + uuid.uuid4().hex
        root = base / name
        files = {'__init__.py': '', **files}
        for relative, text in files.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')

        def forget():
            for module in list(sys.modules):
                if module == name or module.startswith(name + '.'):
                    del sys.modules[module]
            sys.path.remove(str(base))

        sys.path.insert(0, str(base))
        self.addCleanup(forget)
        importlib.invalidate_caches()
        for patcher in (patch.object(preload, '_PACKAGE', name),
                        patch.object(preload, '_PACKAGE_DIR', root)):
            patcher.start()
            self.addCleanup(patcher.stop)
        # The startup digest of the fixture, as if the command had just started.
        startup = patch.object(preload, '_STARTUP_DIGEST', preload.source_digest())
        startup.start()
        self.addCleanup(startup.stop)
        return name, root

    def assertPreloadRefused(self):
        with self.assertRaises(LLMToolError) as caught:
            preload.preload_package()
        self.assertEqual(str(caught.exception), 'LLMTOOL_PRELOAD_FAILED')
        self.assertEqual(caught.exception.completion_code, 'LLMTOOL_PRELOAD_FAILED')


class LoadStepTests(FixturePackageCase):
    def test_loads_every_module_and_subpackage_in_name_order(self):
        name, _root = self.make_package({
            'zeta.py': '', 'alpha.py': '', 'sub/__init__.py': '', 'sub/beta.py': '',
            'sub/deeper/__init__.py': '', 'sub/deeper/gamma.py': '',
            'not_a_package/script.py': MUST_NOT_LOAD,
        })
        expected = [name + suffix for suffix in (
            '.alpha', '.sub', '.sub.beta', '.sub.deeper', '.sub.deeper.gamma', '.zeta')]
        loaded = []
        real_import = importlib.import_module

        def recording(module):
            loaded.append(module)
            return real_import(module)

        with patch.object(preload.importlib, 'import_module', side_effect=recording):
            preload.preload_package()
        self.assertEqual(loaded, expected)
        for module in expected:
            self.assertIn(module, sys.modules)

    def test_excluded_modules_are_never_loaded(self):
        excluded = ['__main__', 'entrypoint', 'owner_ask_stop_hook', 'remote_test_part1',
                    'remote_test_part2', 'remote_test_part3', 'remote_test_part4',
                    'remote_test_part5']
        self.assertEqual(sorted(preload.EXCLUDED), excluded)
        files = {module + '.py': MUST_NOT_LOAD for module in excluded}
        files.update({'sub/__init__.py': '', 'sub/__main__.py': MUST_NOT_LOAD,
                      'kept.py': ''})
        name, _root = self.make_package(files)
        before = list(sys.path)
        preload.preload_package()
        self.assertEqual(preload.module_names(), [name + '.kept', name + '.sub'])
        for module in excluded + ['sub.__main__']:
            self.assertNotIn(name + '.' + module, sys.modules)
        self.assertEqual(sys.path, before)

    def test_load_failures_refuse(self):
        cases = {
            'import error': 'import preload_fixture_dependency_that_does_not_exist\n',
            'syntax error': 'def broken(:\n',
            'runtime error': 'raise RuntimeError("fixture")\n',
            'system exit': 'raise SystemExit(0)\n',
        }
        for label, text in cases.items():
            with self.subTest(label=label):
                self.make_package({'broken.py': text})
                self.assertPreloadRefused()

    def test_source_change_during_loading_refuses(self):
        cases = {
            'changed': "Path(__file__).with_name('late.py').write_text('VALUE = 2\\n')\n",
            'added': "Path(__file__).with_name('added.py').write_text('VALUE = 2\\n')\n",
            'removed': "Path(__file__).with_name('spare.py').unlink()\n",
        }
        for label, action in cases.items():
            with self.subTest(label=label):
                # The changing module imports "spare" before the action, so a
                # removed file causes no import failure: only the digest differs.
                name, _root = self.make_package({
                    'changer.py': 'from pathlib import Path\nfrom . import spare\n' + action,
                    'late.py': 'VALUE = 1\n', 'spare.py': ''})
                self.assertPreloadRefused()
                self.assertIn(name + '.changer', sys.modules)

    def test_source_change_between_startup_and_loading_refuses(self):
        name, root = self.make_package({'early.py': "VALUE = 'old'\n",
                                        'lazy.py': "VALUE = 'old'\n"})
        # A module imported at command startup, ahead of the load step.
        early = importlib.import_module(name + '.early')
        for module in ('early.py', 'lazy.py'):
            (root / module).write_text("VALUE = 'new on disk'\n")
        # The source is stable during the step; only the startup digest differs.
        self.assertPreloadRefused()
        self.assertEqual(early.VALUE, 'old')
        self.assertNotIn(name + '.lazy', sys.modules)

    def test_unreadable_package_source_refuses(self):
        _name, root = self.make_package({})
        with patch.object(preload, '_PACKAGE_DIR', root / 'absent'):
            self.assertPreloadRefused()

    def test_missing_startup_digest_refuses_without_loading(self):
        name, root = self.make_package({'lazy.py': ''})
        with patch.object(preload, '_PACKAGE_DIR', root / 'absent'):
            self.assertIsNone(preload._startup_digest())
        with patch.object(preload, '_STARTUP_DIGEST', None):
            self.assertPreloadRefused()
        self.assertNotIn(name + '.lazy', sys.modules)

    def test_digest_follows_source_content_and_names_only(self):
        _name, root = self.make_package({'one.py': 'VALUE = 1\n'})
        first = preload.source_digest()
        (root / 'notes.txt').write_text('not source\n')
        (root / '__pycache__').mkdir(exist_ok=True)
        (root / '__pycache__' / 'cached.py').write_text('VALUE = 9\n')
        self.assertEqual(preload.source_digest(), first)
        (root / 'one.py').write_text('VALUE = 2\n')
        second = preload.source_digest()
        self.assertNotEqual(second, first)
        (root / 'one.py').rename(root / 'two.py')
        self.assertNotEqual(preload.source_digest(), second)

    def _assert_running_action_keeps_loaded_code(self, action, handler_name):
        name, root = self.make_package({'lazy.py': "VALUE = 'loaded'\n"})
        module = name + '.lazy'
        self.assertNotIn(module, sys.modules)
        seen = []

        def handler(args):
            (root / 'lazy.py').write_text("VALUE = 'replaced on disk'\n")
            importlib.invalidate_caches()
            # The late import a running command would make.
            seen.append(importlib.import_module(module).VALUE)
            return 0

        args = SimpleNamespace(command='task', action=action)
        with patch.object(cli, 'parser_for_cli',
                          return_value=SimpleNamespace(parse_args=lambda _argv: args)), \
                patch.object(source_freshness, 'require_fresh_source', return_value='OK'), \
                patch.object(task_submission_cli, handler_name, side_effect=handler):
            self.assertEqual(cli.main([]), 0)
        self.assertEqual(seen, ['loaded'])
        self.assertIn('replaced on disk', (root / 'lazy.py').read_text())

    def test_running_command_keeps_loaded_code_after_a_file_is_replaced(self):
        self._assert_running_action_keeps_loaded_code('drive', 'run_task_drive')

    def test_running_remote_test_keeps_loaded_code_after_a_file_is_replaced(self):
        self._assert_running_action_keeps_loaded_code(
            'remote-test', 'run_task_remote_test_checked')


class RealPackageTests(unittest.TestCase):
    def test_remote_test_exclusions_match_the_part_loader(self):
        # A loaded part can load further parts, so follow every nested load.
        pending = ['remote_test']
        loaded_as_parts = set()
        while pending:
            source = (PACKAGE_DIR / (pending.pop() + '.py')).read_text(encoding='utf-8')
            named = set(re.findall(r"'(remote_test_part[0-9]+)\.py'", source))
            pending.extend(sorted(named - loaded_as_parts))
            loaded_as_parts.update(named)
        self.assertEqual(
            {module for module in preload.EXCLUDED
             if module.startswith('remote_test_part')},
            loaded_as_parts)
        for module in preload.EXCLUDED:
            self.assertTrue((PACKAGE_DIR / (module + '.py')).is_file(), module)

    def test_whole_package_loads_in_a_fresh_process(self):
        script = '\n'.join((
            'import json, sys',
            'from llmtool import preload',
            'before = list(sys.path)',
            'preload.preload_package()',
            'names = preload.module_names()',
            'print(json.dumps({',
            '    "missing": [n for n in names if n not in sys.modules],',
            '    "excluded": [n for n in preload.EXCLUDED if "llmtool." + n in sys.modules],',
            '    "subpackages": ["llmtool.providers.base" in names,',
            '                    "llmtool.developer_routes.base" in names],',
            '    "path_unchanged": before == sys.path}))',
        ))
        self.assertEqual(self.run_fresh(script), {
            'missing': [], 'excluded': [], 'subpackages': [True, True],
            'path_unchanged': True})

    def test_cli_takes_the_startup_digest_before_other_package_imports(self):
        script = '\n'.join((
            'import json, sys',
            'seen = []',
            'class Recorder:',
            '    def find_spec(self, name, path=None, target=None):',
            '        if name.split(".")[0] == "llmtool":',
            '            seen.append(name)',
            '        return None',
            'sys.meta_path.insert(0, Recorder())',
            'import llmtool.cli',
            'from llmtool import preload',
            'print(json.dumps({',
            '    "first": seen[:3],',
            '    "digest": preload._STARTUP_DIGEST == preload.source_digest()}))',
        ))
        self.assertEqual(self.run_fresh(script), {
            'first': ['llmtool', 'llmtool.cli', 'llmtool.preload'], 'digest': True})

    def test_importing_the_load_step_reads_no_other_package_module(self):
        script = '\n'.join((
            'import json, sys',
            'from llmtool import preload',
            'print(json.dumps(sorted(',
            '    n for n in sys.modules if n.split(".")[0] == "llmtool")))',
        ))
        self.assertEqual(self.run_fresh(script), ['llmtool', 'llmtool.preload'])

    def run_fresh(self, script):
        """Run a script against this package in a new process; return its JSON."""
        environment = dict(os.environ, PYTHONPATH=str(PACKAGE_DIR.parent),
                           PYTHONDONTWRITEBYTECODE='1')
        with tempfile.TemporaryDirectory() as working:
            result = subprocess.run(
                [sys.executable, '-c', script], cwd=working, env=environment,
                capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.splitlines()[-1])


class CliLoadStepTests(unittest.TestCase):
    def run_action(self, action, load):
        function_name, _fresh = cli.TASK_ACTIONS[action]
        args = SimpleNamespace(command='task', action=action)
        order = []
        output, errors = io.StringIO(), io.StringIO()

        def loading():
            order.append('load')
            load()

        with patch.object(cli, 'parser_for_cli',
                          return_value=SimpleNamespace(parse_args=lambda _argv: args)), \
                patch.object(source_freshness, 'require_fresh_source',
                             side_effect=lambda: order.append('fresh')), \
                patch.object(preload, 'preload_package', side_effect=loading), \
                patch.object(task_submission_cli, function_name,
                             side_effect=lambda _args: order.append('handler') or 0), \
                redirect_stdout(output), redirect_stderr(errors):
            code = cli.main([])
        return code, order, output.getvalue(), errors.getvalue()

    def test_listed_actions_load_after_fresh_source_and_before_the_handler(self):
        self.assertEqual(cli.PRELOAD_TASK_ACTIONS, frozenset(LOAD_ACTIONS))
        for action in LOAD_ACTIONS:
            with self.subTest(action=action):
                code, order, _out, _err = self.run_action(action, lambda: None)
                expected = ['load', 'handler']
                if cli.TASK_ACTIONS[action][1]:
                    expected.insert(0, 'fresh')
                self.assertEqual((code, order), (0, expected))

    def test_load_failure_refuses_each_listed_action_without_a_handler(self):
        def fail():
            raise preload._refusal()

        for action in LOAD_ACTIONS:
            with self.subTest(action=action):
                code, order, out, err = self.run_action(action, fail)
                self.assertEqual(code, 1)
                self.assertNotIn('handler', order)
                self.assertEqual(out, '')
                prefix = 'delegate refused: ' if action == 'delegate' else ''
                self.assertEqual(err, 'llmtool: ' + prefix + 'LLMTOOL_PRELOAD_FAILED\n')

    def test_other_task_actions_do_not_load(self):
        for action in sorted(set(cli.TASK_ACTIONS) - set(LOAD_ACTIONS)):
            with self.subTest(action=action):
                code, order, _out, _err = self.run_action(action, lambda: None)
                self.assertEqual(code, 0)
                self.assertNotIn('load', order)

    def test_stale_source_refuses_before_loading(self):
        stale = LLMToolError('LLMTOOL_SOURCE_STALE')
        stale.completion_code = 'LLMTOOL_SOURCE_STALE'
        args = SimpleNamespace(command='task', action='drive')
        with patch.object(cli, 'parser_for_cli',
                          return_value=SimpleNamespace(parse_args=lambda _argv: args)), \
                patch.object(source_freshness, 'require_fresh_source', side_effect=stale), \
                patch.object(preload, 'preload_package') as load, \
                redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main([]), 1)
        load.assert_not_called()


if __name__ == '__main__':
    unittest.main()
