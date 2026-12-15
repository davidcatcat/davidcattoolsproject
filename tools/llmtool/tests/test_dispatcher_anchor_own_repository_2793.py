"""#2793: the dispatcher's own-code anchor is llmtool's own repository.

The anchor (root, allowed origins, and the helper and lifecycle sources read
from them) comes from ``load_own_repository_trust`` whatever project is
selected; the selected project's trust, root and origins are never used.
All values are synthetic; no credential-shaped data is used.
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch

from llmtool import task_submission_cli as submission_cli
from llmtool import trust as trust_module
from llmtool.opencode_direct_developer import DirectOpenCodeError

HELPER_REL = 'tools/llmtool/scripts/d6_worktree_env.py'
LIFECYCLE_REL = 'tools/llmtool/scripts/d6_worktree_lifecycle.py'
DISPATCHER_REL = 'tools/llmtool/llmtool/task_submission_cli.py'
OWN_ORIGINS = ('https://github.com/example-org/llmtool-own.git',)
PROJECT_ORIGINS = ('https://github.com/example-org/example-project.git',)


def _repository(root, origin, label):
    for relative in (HELPER_REL, LIFECYCLE_REL, DISPATCHER_REL):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'# {label} {Path(relative).name}\n', encoding='utf-8')
    for argv in (['init', '-b', 'main'],
                 ['config', 'user.name', 'Anchor Fixture'],
                 ['config', 'user.email', 'anchor@example.invalid'],
                 ['remote', 'add', 'origin', origin],
                 ['add', 'tools'],
                 ['commit', '-m', label + ' fixture']):
        subprocess.run(['/usr/bin/git', *argv], cwd=root, check=True,
                       capture_output=True)


def _config(root, origins, slug):
    repository = MappingProxyType({'slug': slug, 'allowed_origins': origins,
                                   'approval_refs': ()})
    return trust_module.TrustConfig(
        1, str(root), str(root.parent / 'workspace'),
        str(root.parent / 'workspace' / 'tasks'), repository,
        MappingProxyType({}), MappingProxyType({}), 'a' * 64, 'b' * 64)


class DispatcherAnchorOwnRepositoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(os.path.realpath(temp.name))
        self.own_root = base / 'llmtool-own'
        self.project_root = base / 'example-project'
        self.own_root.mkdir()
        self.project_root.mkdir()
        _repository(self.own_root, OWN_ORIGINS[0], 'own')
        _repository(self.project_root, PROJECT_ORIGINS[0], 'project')
        self.own = _config(self.own_root, OWN_ORIGINS, 'example-org/llmtool-own')
        self.project = _config(self.project_root, PROJECT_ORIGINS,
                               'example-org/example-project')
        self.registration = type('Registration', (), {
            'root': str(self.own_root), 'task_id': 'anchor-test',
            'env2_approved_tooling_sha': None})()
        self._start(patch.object(
            submission_cli, '__file__', str(self.own_root / DISPATCHER_REL)))

    def _start(self, patcher):
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def _selection(self, project):
        self._start(patch.dict(os.environ))
        if project:
            os.environ[trust_module.PROJECT_ENV] = 'example-project'
        else:
            os.environ.pop(trust_module.PROJECT_ENV, None)
        # The project-aware loader would return the selected project's trust.
        return self._start(patch.object(
            submission_cli.trust, 'load_trust',
            return_value=self.project if project else self.own))

    def test_project_selected_anchor_is_own_repository(self):
        project_loader = self._selection(project=True)
        argvs = []
        real_run = subprocess.run

        def run(argv, *args, **kwargs):
            argvs.append(list(argv))
            return real_run(argv, *args, **kwargs)

        with patch.object(submission_cli, 'load_own_repository_trust',
                          return_value=self.own) as own_loader, \
                patch.object(submission_cli.subprocess, 'run', side_effect=run):
            anchor = submission_cli._dispatcher_trust_anchor()
            helper_root, helper = submission_cli._trusted_d6_helper_source()
            lifecycle_root, lifecycle = submission_cli._trusted_d6_helper_source(
                source_rel=LIFECYCLE_REL)
        self.assertNotEqual(self.project_root, self.own_root)
        self.assertNotEqual(PROJECT_ORIGINS, OWN_ORIGINS)
        self.assertEqual(anchor, (self.own_root, OWN_ORIGINS))
        self.assertEqual((helper_root, lifecycle_root), (self.own_root, self.own_root))
        self.assertEqual(helper, (self.own_root / HELPER_REL).read_bytes())
        self.assertEqual(lifecycle, (self.own_root / LIFECYCLE_REL).read_bytes())
        self.assertEqual(own_loader.call_count, 3)
        project_loader.assert_not_called()
        self.assertTrue(argvs)
        for argv in argvs:
            self.assertEqual(argv[0], '/usr/bin/git')
            self.assertEqual(argv[argv.index('-C') + 1], str(self.own_root))
            self.assertFalse(any(str(self.project_root) in part for part in argv))

    def test_no_project_anchor_is_own_trust_as_on_main(self):
        self._selection(project=False)
        with patch.object(submission_cli, 'load_own_repository_trust',
                          return_value=self.own):
            anchor = submission_cli._dispatcher_trust_anchor()
            root, helper = submission_cli._trusted_d6_helper_source()
            subprocess.run(['/usr/bin/git', 'remote', 'set-url', 'origin',
                            PROJECT_ORIGINS[0]], cwd=self.own_root, check=True,
                           capture_output=True)
            with self.assertRaises(DirectOpenCodeError) as raised:
                submission_cli._bootstrap_registered_d6(self.registration)
        self.assertEqual(anchor, (self.own_root, OWN_ORIGINS))
        self.assertEqual(root, self.own_root)
        self.assertEqual(helper, (self.own_root / HELPER_REL).read_bytes())
        self.assertEqual(raised.exception.direct_opencode_code,
                         'ENV_BOOTSTRAP_DISPATCHER_IDENTITY')

    def test_unreadable_own_trust_refuses_before_any_git_command(self):
        for project in (False, True):
            for code in ('TRUST_MISSING', 'TRUST_MALFORMED'):
                with self.subTest(project=project, code=code):
                    project_loader = self._selection(project=project)
                    with patch.object(submission_cli, 'load_own_repository_trust',
                                      side_effect=trust_module.TrustError(code)), \
                            patch.object(submission_cli.subprocess, 'run') as run:
                        with self.assertRaises(DirectOpenCodeError) as raised:
                            submission_cli._bootstrap_registered_d6(self.registration)
                        bound = submission_cli._bind_codex_native_session(
                            self.registration, 'thread-1')
                    self.assertEqual(raised.exception.direct_opencode_code, code)
                    self.assertNotIn(str(self.own_root.parent), str(raised.exception))
                    self.assertEqual(bound, code)
                    run.assert_not_called()
                    if project:
                        project_loader.assert_not_called()


if __name__ == '__main__':
    unittest.main()
