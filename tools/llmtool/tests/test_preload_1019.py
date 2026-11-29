"""Long-running commands load the whole package before they act (#1019)."""

from contextlib import redirect_stderr, redirect_stdout
import importlib
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

import llmtool
from llmtool import cli, merge_train_cli, preload
from llmtool.errors import LLMToolError


CODE = 'LLMTOOL_PRELOAD_FAILED'
LISTED_ACTIONS = ('advance', 'delegate', 'drive', 'high-debug', 'repair', 'retry-start',
                  'review-dispatch')
# A module that records its own load on the fixture package.
_RECORD = 'import sys\nsys.modules[__name__.partition(".")[0]].LOADED.append(__name__)\n'
_REWRITE = ('from pathlib import Path\n'
            'Path(__file__).with_name({!r}).write_text("VALUE = 2\\n", encoding="utf-8")\n')
_TARGET = 'def value():\n    return {!r}\n'
_RUNNER = 'def run():\n    from . import target\n    return target.value()\n'

# Runs in a fresh interpreter; prints names and booleans only.
_REAL_PACKAGE_SCRIPT = '''
import json, os, signal, sys
from llmtool import preload

def state():
    return {'search_path': list(sys.path), 'directory': os.getcwd(),
            'signals': [signal.getsignal(number)
                        for number in sorted(signal.valid_signals())]}

before = state()
names = preload.preload_package()
after = state()
print(json.dumps({
    'changed': [key for key in before if before[key] != after[key]],
    'missing': [name for name in names if 'llmtool.' + name not in sys.modules],
    'excluded_loaded': sorted(
        name for name in sys.modules if name.startswith('llmtool.')
        and preload.exclusion_reason(name[len('llmtool.'):])),
    'count': len(names)}))
'''


class _FixtureCase(unittest.TestCase):
    def make_package(self, files):
        """Write and import a throwaway package; return (package, root)."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        name = 'preload_fixture_' + uuid.uuid4().hex
        root = Path(temporary.name) / name
        for relative, source in dict({'__init__.py': 'LOADED = []\n'}, **files).items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding='utf-8')

        def forget():
            sys.path.remove(temporary.name)
            for loaded in list(sys.modules):
                if loaded == name or loaded.startswith(name + '.'):
                    del sys.modules[loaded]

        sys.path.insert(0, temporary.name)
        self.addCleanup(forget)
        importlib.invalidate_caches()
        return importlib.import_module(name), root

    def assertPreloadRefused(self, package):
        with self.assertRaises(LLMToolError) as caught:
            preload.preload_package(package)
        self.assertEqual(str(caught.exception), CODE)
        self.assertEqual(caught.exception.completion_code, CODE)


class PreloadPackageTest(_FixtureCase):
    def test_loads_every_module_and_subpackage_in_name_order(self):
        package, _ = self.make_package({
            'beta.py': _RECORD, 'alpha.py': _RECORD, 'sub/__init__.py': _RECORD,
            'sub/gamma.py': _RECORD, 'sub/deep/__init__.py': _RECORD,
            'sub/deep/delta.py': _RECORD, 'data/not_a_module.py': 'raise RuntimeError\n'})
        names = preload.preload_package(package)
        expected = ['alpha', 'beta', 'sub', 'sub.deep', 'sub.deep.delta', 'sub.gamma']
        self.assertEqual(names, expected)
        self.assertEqual(package.LOADED,
                         [package.__name__ + '.' + name for name in expected])

    def test_excluded_modules_are_never_loaded(self):
        excluded = ('__main__', 'entrypoint', 'owner_ask_stop_hook', 'remote_test_part1',
                    'remote_test_part12', 'sub.__main__')
        files = {name.replace('.', '/') + '.py': 'raise RuntimeError\n' for name in excluded}
        files.update({'sub/__init__.py': '', 'remote_test.py': _RECORD})
        package, _ = self.make_package(files)
        self.assertEqual(preload.preload_package(package), ['remote_test', 'sub'])
        for name in excluded:
            with self.subTest(name=name):
                self.assertNotIn(package.__name__ + '.' + name, sys.modules)
                self.assertTrue(preload.exclusion_reason(name))

    def test_real_package_names_cover_subpackages_and_skip_exclusions(self):
        root = Path(llmtool.__file__).parent
        names = preload.module_names(root)
        self.assertEqual(names, sorted(names))
        for name in ('cli', 'remote_test', 'task_completion_part1', 'developer_routes',
                     'developer_routes.claude', 'providers.openai'):
            self.assertIn(name, names)
        parts = [path.stem for path in root.glob('remote_test_part*.py')]
        self.assertIn('remote_test_part1', parts)
        for name in ['__main__', 'entrypoint', 'owner_ask_stop_hook', *parts]:
            with self.subTest(name=name):
                self.assertNotIn(name, names)
                self.assertTrue(preload.exclusion_reason(name))

    def test_real_package_loads_without_process_side_effects(self):
        source = str(Path(llmtool.__file__).resolve().parent.parent)
        inherited = os.environ.get('PYTHONPATH')
        search = source if not inherited else source + os.pathsep + inherited
        result = subprocess.run(
            [sys.executable, '-B', '-c', _REAL_PACKAGE_SCRIPT], cwd=source,
            env=dict(os.environ, PYTHONPATH=search), capture_output=True, text=True,
            timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertGreater(report.pop('count'), 0)
        self.assertEqual(report, {'changed': [], 'missing': [], 'excluded_loaded': []})

    def test_load_failure_refuses(self):
        sources = ('raise RuntimeError\n', 'raise SystemExit(0)\n', 'def (\n',
                   'import preload_fixture_absent_module\n')
        for source in sources:
            with self.subTest(source=source):
                package, _ = self.make_package({'broken.py': source, 'later.py': _RECORD})
                self.assertPreloadRefused(package)
                self.assertEqual(package.LOADED, [])

    def test_source_change_during_loading_refuses(self):
        # An edited module, an added module, and an excluded part file.
        cases = (('zeta.py', {'zeta.py': 'VALUE = 1\n'}),
                 ('added.py', {}),
                 ('remote_test_part1.py', {'remote_test_part1.py': 'VALUE = 1\n'}))
        for changed, files in cases:
            with self.subTest(changed=changed):
                package, root = self.make_package(
                    dict(files, **{'alpha.py': _REWRITE.format(changed)}))
                self.assertPreloadRefused(package)
                self.assertEqual((root / changed).read_text(encoding='utf-8'), 'VALUE = 2\n')

    def test_unreadable_source_refuses_before_loading(self):
        package, _ = self.make_package({'alpha.py': _RECORD})
        with patch.object(preload, 'source_digest', side_effect=OSError):
            self.assertPreloadRefused(package)
        self.assertEqual(package.LOADED, [])

    def test_digest_covers_content_and_paths(self):
        _, root = self.make_package({'alpha.py': 'VALUE = 1\n'})
        first = preload.source_digest(root)
        self.assertEqual(preload.source_digest(root), first)
        (root / 'alpha.py').write_text('VALUE = 2\n', encoding='utf-8')
        second = preload.source_digest(root)
        self.assertNotEqual(second, first)
        (root / 'alpha.py').rename(root / 'beta.py')
        self.assertNotEqual(preload.source_digest(root), second)


class PreloadCommandTest(_FixtureCase):
    def _main(self, args, *patches):
        """Run ``cli.main`` on parsed ``args``; return (exit, stdout, stderr)."""
        out, err = StringIO(), StringIO()
        parser = SimpleNamespace(parse_args=lambda _argv: args)
        started = [patch.object(cli, 'parser_for_cli', return_value=parser), *patches]
        for item in started:
            item.start()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main([])
        finally:
            for item in reversed(started):
                item.stop()
        return code, out.getvalue(), err.getvalue()

    def _task(self, action, events, *patches):
        function_name = cli.TASK_ACTIONS[action][0]

        def handler(_args):
            events.append('handler')
            return 0

        return self._main(
            SimpleNamespace(command='task', action=action),
            patch('llmtool.source_freshness.require_fresh_source',
                  side_effect=lambda: events.append('fresh')),
            patch.object(cli.task_submission_cli, function_name, side_effect=handler),
            *patches)

    def test_only_listed_task_actions_preload_after_the_fresh_source_check(self):
        self.assertEqual(cli.PRELOAD_TASK_ACTIONS, frozenset(LISTED_ACTIONS))
        for action, (_function_name, fresh) in cli.TASK_ACTIONS.items():
            with self.subTest(action=action):
                events = []
                code, _, _ = self._task(action, events, patch.object(
                    preload, 'preload_package',
                    side_effect=lambda: events.append('preload')))
                expected = (['fresh'] if fresh else []) + (
                    ['preload'] if action in LISTED_ACTIONS else []) + ['handler']
                self.assertEqual((code, events), (0, expected))

    def test_stale_source_refuses_before_preload(self):
        error = LLMToolError('LLMTOOL_SOURCE_STALE')
        load, handler = Mock(), Mock()
        code, _, _ = self._main(
            SimpleNamespace(command='task', action='drive'),
            patch('llmtool.source_freshness.require_fresh_source', side_effect=error),
            patch.object(preload, 'preload_package', load),
            patch.object(cli.task_submission_cli, 'run_task_drive', handler))
        self.assertEqual(code, 1)
        load.assert_not_called()
        handler.assert_not_called()

    def test_load_failure_refuses_each_task_command_before_its_handler(self):
        package, _ = self.make_package({'broken.py': 'raise RuntimeError\n'})
        for action in LISTED_ACTIONS:
            with self.subTest(action=action):
                events = []
                code, out, err = self._task(
                    action, events, patch.object(preload, 'llmtool', package))
                prefix = 'delegate refused: ' if action == 'delegate' else ''
                self.assertEqual((code, out, err),
                                 (1, '', 'llmtool: ' + prefix + CODE + '\n'))
                self.assertNotIn('handler', events)

    def test_running_command_keeps_the_loaded_code(self):
        package, root = self.make_package(
            {'runner.py': _RUNNER, 'target.py': _TARGET.format('old')})
        seen = []

        def handler(_args):
            (root / 'target.py').write_text(
                _TARGET.format('replaced'), encoding='utf-8')
            runner = importlib.import_module(package.__name__ + '.runner')
            seen.append(runner.run())
            return 0

        code, _, _ = self._main(
            SimpleNamespace(command='task', action='repair'),
            patch('llmtool.source_freshness.require_fresh_source'),
            patch.object(preload, 'llmtool', package),
            patch.object(cli.task_submission_cli, 'run_task_repair', side_effect=handler))
        self.assertEqual((code, seen), (0, ['old']))
        self.assertIn('replaced', (root / 'target.py').read_text(encoding='utf-8'))

    def test_without_the_load_step_a_late_import_reads_the_replaced_file(self):
        package, root = self.make_package(
            {'runner.py': _RUNNER, 'target.py': _TARGET.format('old')})
        runner = importlib.import_module(package.__name__ + '.runner')
        (root / 'target.py').write_text(_TARGET.format('replaced'), encoding='utf-8')
        self.assertEqual(runner.run(), 'replaced')

    def _train(self, train_action, *patches):
        values = {'command': 'task', 'action': 'train', 'train_action': train_action}
        if train_action != 'build':
            values['train_id'] = 'train-0001'
        return self._main(
            SimpleNamespace(**values),
            patch('llmtool.source_freshness.require_fresh_source'), *patches)

    def test_train_build_merge_and_close_preload_before_the_step(self):
        for train_action in ('build', 'merge', 'close'):
            with self.subTest(train_action=train_action):
                events = []
                code, _, _ = self._train(
                    train_action,
                    patch.object(preload, 'preload_package',
                                 side_effect=lambda: events.append('preload')),
                    patch.object(merge_train_cli, 'run_task_train',
                                 side_effect=lambda _args: events.append('step') or 0))
                self.assertEqual((code, events), (0, ['preload', 'step']))

    def test_train_status_does_not_preload(self):
        load, step = Mock(), Mock(return_value=0)
        code, _, _ = self._train(
            'status', patch.object(preload, 'preload_package', load),
            patch.object(merge_train_cli, 'run_task_train', step))
        self.assertEqual(code, 0)
        load.assert_not_called()
        step.assert_called_once()

    def test_train_load_failure_prints_the_train_refusal(self):
        package, _ = self.make_package({'broken.py': 'raise RuntimeError\n'})
        for train_action in ('build', 'merge', 'close'):
            with self.subTest(train_action=train_action):
                step = Mock()
                code, out, err = self._train(
                    train_action, patch.object(preload, 'llmtool', package),
                    patch.object(merge_train_cli, 'run_task_train', step))
                self.assertEqual((code, err), (1, ''))
                self.assertEqual(len(out.splitlines()), 1, out)
                value = json.loads(out)
                self.assertEqual(
                    (value['step'], value['codes'], value['result'], value['task_id']),
                    ('REFUSED', [CODE], None, None))
                self.assertEqual(value.get('train_id'),
                                 None if train_action == 'build' else 'train-0001')
                step.assert_not_called()


if __name__ == '__main__':
    unittest.main()
