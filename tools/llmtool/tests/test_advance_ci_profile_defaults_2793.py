"""#2793 A13: pin task_advance default CI check/workflow values to ci_profile.default_profile."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import ci_profile  # noqa: E402
from llmtool import task_advance  # noqa: E402
from llmtool.ci_profile import CiProfileError, default_profile  # noqa: E402

HEAD = '1' * 40
PR = 41
TASK_ADVANCE_PATH = Path(__file__).resolve().parents[1] / 'llmtool' / 'task_advance.py'


class TestAdvanceDefaultProfileConstants(unittest.TestCase):
    def test_module_constants_match_default_profile(self):
        defaults = default_profile()
        self.assertEqual(task_advance._AI_LOOP_CHECK, defaults.ai_loop_check)
        self.assertEqual(task_advance._GATEWAY_CHECK, defaults.gateway_check)
        self.assertEqual(
            task_advance._LINUX_FLAG_CHECKS,
            (
                defaults.linux_code_check,
                defaults.docs_check,
                defaults.gateway_check,
                defaults.ai_loop_check,
            ),
        )
        self.assertEqual(task_advance._MAC_CHECK, defaults.macos_check)
        self.assertEqual(task_advance._DEFAULT_PROFILE, defaults)


class TestAdvanceColdLoad(unittest.TestCase):
    def test_cold_load_never_fails_when_default_profile_is_unavailable(self):
        for effect in (CiProfileError(), RuntimeError('broken profile')):
            with self.subTest(effect=type(effect).__name__):
                with mock.patch.object(ci_profile, 'default_profile', side_effect=effect):
                    reloaded = importlib.reload(task_advance)
                    try:
                        self.assertIsNone(reloaded._DEFAULT_PROFILE)
                        self.assertIsNone(reloaded._mac_capacity_cancel({}, HEAD, lambda _: None, PR))
                        self.assertEqual(
                            reloaded._route_ci_failure(
                                store=None,
                                record={},
                                task_id='t',
                                executor_task='e',
                                number=PR,
                                d6={'result_head': HEAD},
                                related={},
                                run={'name': 'x', 'id': 1, 'conclusion': 'failure'},
                                fail_code='MAC_CI_FAILED',
                                github_get=lambda _: None,
                                repair_review_call=lambda **_: None,
                            ),
                            ('REFUSED', [reloaded.MERGE_CI_PROFILE_INVALID], None),
                        )
                    finally:
                        pass
                # Restore normal module state after default_profile patch exits.
                restored = importlib.reload(task_advance)
                self.assertEqual(restored._DEFAULT_PROFILE, default_profile())

    def test_cold_load_none_then_restored_resolves_via_getattr(self):
        with mock.patch.object(ci_profile, 'default_profile', return_value=None):
            reloaded = importlib.reload(task_advance)
            self.assertIsNone(reloaded._DEFAULT_PROFILE)
        try:
            defaults = default_profile()
            self.assertEqual(reloaded._AI_LOOP_CHECK, defaults.ai_loop_check)
            self.assertEqual(reloaded._GATEWAY_CHECK, defaults.gateway_check)
            self.assertEqual(
                reloaded._LINUX_FLAG_CHECKS,
                (
                    defaults.linux_code_check,
                    defaults.docs_check,
                    defaults.gateway_check,
                    defaults.ai_loop_check,
                ),
            )
            self.assertEqual(reloaded._MAC_CHECK, defaults.macos_check)
        finally:
            importlib.reload(task_advance)


class TestAdvanceGatesDefaultProfile(unittest.TestCase):
    def test_required_linux_checks_uses_default_profile_in_linux_flags_order(self):
        defaults = default_profile()
        fake_classes = types.SimpleNamespace(linux_flags=lambda _data: (True, True, True, True))
        with mock.patch.object(task_advance, '_ci_path_classes', return_value=fake_classes):
            self.assertEqual(
                task_advance._required_linux_checks(['tools/llmtool/llmtool/a.py']),
                [
                    defaults.linux_code_check,
                    defaults.docs_check,
                    defaults.gateway_check,
                    defaults.ai_loop_check,
                ],
            )
            self.assertEqual(
                task_advance._required_linux_checks(['tools/llmtool/llmtool/a.py'], profile=defaults),
                [
                    defaults.linux_code_check,
                    defaults.docs_check,
                    defaults.gateway_check,
                    defaults.ai_loop_check,
                ],
            )

    def test_mac_capacity_cancel_uses_default_profile_with_and_without_explicit_profile(self):
        defaults = default_profile()
        run = {
            'id': 10,
            'name': defaults.macos_check,
            'details_url': 'https://github.com/o/r/actions/runs/55/job/66',
        }

        def make_github_get(workflow_path):
            def github_get(path):
                if path == f'pulls/{PR}/files?per_page=100':
                    return [{'filename': 'tools/llmtool/llmtool/a.py'}]
                if path == 'actions/runs/55':
                    return {'head_sha': HEAD, 'path': workflow_path}
                if path == 'actions/runs/55/jobs?per_page=100':
                    return {
                        'total_count': 3,
                        'jobs': [
                            {'id': 64, 'name': 'select', 'conclusion': 'cancelled', 'head_sha': HEAD},
                            {'id': 65, 'name': 'shards (1/3)', 'conclusion': 'skipped', 'head_sha': HEAD},
                            {
                                'id': 66,
                                'name': defaults.macos_check,
                                'conclusion': 'failure',
                                'head_sha': HEAD,
                                'steps': [{'name': 'Shard results', 'conclusion': 'failure'}],
                            },
                        ],
                    }
                raise LookupError(path)
            return github_get

        expected_workflow = f'.github/workflows/{defaults.macos_workflow_file}'
        for profile_arg in (task_advance._UNSET, defaults):
            kwargs = {} if profile_arg is task_advance._UNSET else {'profile': profile_arg}
            res = task_advance._mac_capacity_cancel(
                run, HEAD, make_github_get(expected_workflow), number=PR, **kwargs
            )
            self.assertIsNotNone(res)
            self.assertEqual(res[0], 'WAITING_ENV')
            self.assertEqual(res[1], ['CI_ENV_MAC_CAPACITY_CANCELLED'])
            self.assertIsNone(
                task_advance._mac_capacity_cancel(
                    run, HEAD, make_github_get('.github/workflows/other-mac-ci.yml'), number=PR, **kwargs
                )
            )


class TestNoCheckNameLiteralsInTaskAdvance(unittest.TestCase):
    def test_task_advance_has_no_check_name_or_mac_workflow_literals(self):
        defaults = default_profile()
        source = TASK_ADVANCE_PATH.read_text(encoding='utf-8')
        tree = ast.parse(source)
        literals = [
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        forbidden_checks = (
            defaults.linux_code_check,
            defaults.docs_check,
            defaults.gateway_check,
            defaults.ai_loop_check,
            defaults.macos_check,
        )
        for check_name in forbidden_checks:
            self.assertNotIn(check_name, literals)
        # Only MAC_CI_PR_PATHS (out of scope) may hold the Mac workflow path literal.
        mac_wf_path = f'.github/workflows/{defaults.macos_workflow_file}'
        self.assertEqual(literals.count(mac_wf_path), 1)
        self.assertIn(mac_wf_path, task_advance.MAC_CI_PR_PATHS)


if __name__ == '__main__':
    unittest.main()
