"""#2960: prelaunch refusal when write_paths intersects d6_worktree_lifecycle.BOOTSTRAP_SOURCES."""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from llmtool import task_completion  # noqa: E402
from llmtool import task_submission_cli as cli  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402


ROUTES = ('opencode', 'agy', 'claude', 'gw-agent')
BOOTSTRAP_SAMPLE = 'tools/llmtool/pyproject.toml'
NORMAL_READ = ['src/app.py', BOOTSTRAP_SAMPLE]
NORMAL_WRITE = ['src/app.py']


def _load_lifecycle_bootstrap_sources():
    lifecycle_path = ROOT / 'scripts' / 'd6_worktree_lifecycle.py'
    spec = importlib.util.spec_from_file_location(
        '_test_d6_worktree_lifecycle', lifecycle_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.BOOTSTRAP_SOURCES


class BootstrapWriteRefusalTests(unittest.TestCase):
    def test_non_bootstrap_write_and_bootstrap_read_are_unchanged(self):
        for route in (None, *ROUTES):
            with self.subTest(route=route):
                read_out, write_out = cli._assignment_paths(
                    list(NORMAL_READ), list(NORMAL_WRITE), route=route)
                self.assertEqual(read_out, sorted(NORMAL_READ))
                self.assertEqual(write_out, sorted(NORMAL_WRITE))

                plain_read = ['b.py', 'a.py']
                plain_write = ['b.py']
                read_plain, write_plain = cli._assignment_paths(
                    plain_read, plain_write, route=route)
                self.assertEqual(read_plain, ['a.py', 'b.py'])
                self.assertEqual(write_plain, ['b.py'])

    def test_assignment_paths_refuses_every_lifecycle_bootstrap_source(self):
        bootstrap_sources = _load_lifecycle_bootstrap_sources()
        for path in sorted(bootstrap_sources):
            for route in (None, *ROUTES):
                with self.subTest(path=path, route=route):
                    with self.assertRaises(LLMToolError) as caught:
                        cli._assignment_paths(
                            [path, 'src/app.py'], [path], route=route)
                    self.assertEqual(
                        getattr(caught.exception, 'code', None),
                        'BOOTSTRAP_SOURCE_WRITE_REFUSED')
                    self.assertIs(
                        getattr(caught.exception, 'prelaunch_refusal', None),
                        True)

    def test_assignment_paths_uses_lifecycle_module_set_directly(self):
        custom_path = 'custom/bootstrap_target.txt'
        fake_module = SimpleNamespace(BOOTSTRAP_SOURCES=frozenset((custom_path,)))
        fake_loader = SimpleNamespace(exec_module=lambda _mod: None)
        fake_spec = SimpleNamespace(loader=fake_loader)
        with patch.object(cli.importlib.util, 'spec_from_file_location',
                          return_value=fake_spec), \
             patch.object(cli.importlib.util, 'module_from_spec',
                          return_value=fake_module):
            with self.assertRaises(LLMToolError) as caught:
                cli._assignment_paths([custom_path], [custom_path], route=None)
            self.assertEqual(
                getattr(caught.exception, 'code', None),
                'BOOTSTRAP_SOURCE_WRITE_REFUSED')
            read_out, write_out = cli._assignment_paths(
                [BOOTSTRAP_SAMPLE], [BOOTSTRAP_SAMPLE], route=None)
            self.assertEqual(read_out, [BOOTSTRAP_SAMPLE])
            self.assertEqual(write_out, [BOOTSTRAP_SAMPLE])

    def test_assignment_paths_fails_closed_when_lifecycle_cannot_load(self):
        with patch.object(cli.importlib.util, 'spec_from_file_location',
                          return_value=None):
            with self.assertRaises(LLMToolError) as caught:
                cli._assignment_paths(['src/app.py'], ['src/app.py'], route=None)
            self.assertEqual(
                getattr(caught.exception, 'code', None),
                'BOOTSTRAP_SOURCES_UNAVAILABLE')
            self.assertIs(getattr(caught.exception, 'prelaunch_refusal', None), True)

        def fail_exec(_mod):
            raise OSError('unreadable lifecycle')

        bad_spec = SimpleNamespace(loader=SimpleNamespace(exec_module=fail_exec))
        with patch.object(cli.importlib.util, 'spec_from_file_location',
                          return_value=bad_spec), \
             patch.object(cli.importlib.util, 'module_from_spec',
                          return_value=SimpleNamespace()):
            with self.assertRaises(LLMToolError) as caught:
                cli._assignment_paths(['src/app.py'], ['src/app.py'], route='agy')
            self.assertEqual(
                getattr(caught.exception, 'code', None),
                'BOOTSTRAP_SOURCES_UNAVAILABLE')
            self.assertIs(getattr(caught.exception, 'prelaunch_refusal', None), True)

        empty_spec = SimpleNamespace(loader=SimpleNamespace(exec_module=lambda _mod: None))
        with patch.object(cli.importlib.util, 'spec_from_file_location',
                          return_value=empty_spec), \
             patch.object(cli.importlib.util, 'module_from_spec',
                          return_value=SimpleNamespace(BOOTSTRAP_SOURCES=frozenset())):
            with self.assertRaises(LLMToolError) as caught:
                cli._assignment_paths(['src/app.py'], ['src/app.py'], route='opencode')
            self.assertEqual(
                getattr(caught.exception, 'code', None),
                'BOOTSTRAP_SOURCES_UNAVAILABLE')
            self.assertIs(getattr(caught.exception, 'prelaunch_refusal', None), True)

    def test_route_delegates_refuse_bootstrap_write_before_launch(self):
        class FakeStore:
            def __init__(self, route):
                self.task = {
                    'task_id': 't' * 32,
                    'run_id': 'r' * 32,
                    'schema_version': 2,
                    'state': 'PM_RESPONDED',
                    'request': 'req',
                    'response': 'resp',
                    'developer': None,
                    'task_binding': {'contract_digest': 'c' * 64},
                    'pm_assignment': {
                        'route': route,
                        'risk': 'LOW',
                        'goal': 'g',
                        'acceptance': ['ok'],
                    },
                }

            def get(self, _task_id):
                return self.task

            def _forbid_write(self, *_args, **_kwargs):
                raise AssertionError('prelaunch refusal must not write to store')

            d6_bind_compare_and_update = _forbid_write
            compare_and_update = _forbid_write
            update = _forbid_write
            prepare_direct_dispatch = _forbid_write
            authorize_direct_spawn = _forbid_write

        def make_args(route):
            return SimpleNamespace(
                task_id='t' * 32,
                provider=route,
                mode='direct' if route != 'opencode' else 'proposal',
                context_stdin=False,
                selection_source='PM',
                executor_task='d6-1',
                read_path=[BOOTSTRAP_SAMPLE, 'src/app.py'],
                write_path=[BOOTSTRAP_SAMPLE],
                acceptance=['ok'],
                egress_basis='public repo',
                data_class='PUBLIC_REPO',
                owner_ref=None,
                timeout=None,
                reassign_from=None,
            )

        delegates = (
            ('opencode', cli.run_task_opencode_delegate, 'opencode-developer'),
            ('agy', cli.run_task_agy_delegate, 'agy-developer'),
            ('claude', cli.run_task_claude_delegate, 'claude-developer'),
            ('gw-agent', cli.run_task_gw_agent_delegate, 'gw-agent-developer'),
        )
        for route, fn, agent in delegates:
            with self.subTest(route=route):
                reg = SimpleNamespace(
                    task_id='d6-1', trusted_agent_id=agent, session_ref='ref',
                    native_session_id='ses-1', root='/tmp/r', common_dir='/tmp/c',
                    branch='b', source_sha='a' * 40, result_sha='a' * 40,
                )
                snap = SimpleNamespace(
                    head='a' * 40, root='/tmp/r', common_dir='/tmp/c',
                    branch='b', clean=True,
                )
                store = FakeStore(route)
                with patch.object(cli, '_delegate_d6_binding', return_value=(reg, snap)), \
                     patch.object(task_completion, 'validate_task_binding', return_value=None), \
                     patch.object(cli.worker_dispatch, 'evaluate',
                                  return_value=SimpleNamespace(
                                      allowed=True, reason_code='OWNER_POLICY_ALLOWED')), \
                     patch.object(cli.worker_availability, 'gw_agent_refusal', return_value=None), \
                     patch('llmtool.gw_agent_sessions.sweep_quietly', return_value=None):
                    with self.assertRaises(LLMToolError) as caught:
                        fn(make_args(route), store=store)
                    self.assertEqual(
                        getattr(caught.exception, 'code', None),
                        'BOOTSTRAP_SOURCE_WRITE_REFUSED')
                    self.assertIs(
                        getattr(caught.exception, 'prelaunch_refusal', None),
                        True)


if __name__ == '__main__':
    unittest.main()
