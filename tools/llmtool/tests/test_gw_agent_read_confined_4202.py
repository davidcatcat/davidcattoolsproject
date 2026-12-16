"""Gateway launch and read evidence with a temporary home and a sandbox stand-in."""

import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import github_identity, task_submission_cli as cli
from llmtool.developer_routes import base, write_boundary


class GatewayReadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / 'repo'
        git = self.root / '.git'
        git.mkdir(parents=True)
        self.package = self.home / 'installed'
        (self.package / 'api_agent_gateway').mkdir(parents=True, mode=0o700)
        self.package.chmod(0o700)
        self.gh = Path(github_identity.ai_gh_config_dir(self.home))
        self.denied = {self.gh, self.home / '.ssh', self.home / '.config/llmtool'}
        for path in self.denied:
            path.mkdir(parents=True)
            (path / 'existing').write_bytes(b'unchanged')
        self.snapshot = SimpleNamespace(root=str(self.root), branch='topic',
                                        head='a' * 40, clean=True)
        for patch in (
                mock.patch.dict(os.environ, {'HOME': str(self.home)}, clear=True),
                mock.patch.object(Path, 'home', return_value=self.home),
                mock.patch('subprocess.check_output', return_value=os.fsencode(git)),
                mock.patch.object(base.task_completion, 'collect_git_snapshot',
                                  return_value=self.snapshot),
                mock.patch.object(base, '_git_status_paths', return_value=[])):
            patch.start()
            self.addCleanup(patch.stop)

        config = cli.load_route_config()
        config['routes']['gw-agent']['package_path'] = str(self.package)
        provider = {'model': 'gw', 'base_url': 'https://example.invalid'}
        with mock.patch.object(cli, 'load_route_config', return_value=config), \
             mock.patch.object(cli, '_gw_agent_endpoint', return_value=(provider, None)), \
             mock.patch.object(cli.gateway_profiles, 'load_gateway_profile', return_value={}), \
             mock.patch.object(cli.trust, 'load_trust',
                               return_value=SimpleNamespace(canonical_root=self.root)), \
             mock.patch.object(cli, 'for_platform', return_value=self.sandbox()), \
             mock.patch.object(cli, 'cleanup_audit_copies'), \
             mock.patch.object(cli, 'run_route', return_value=SimpleNamespace(status='DONE')) as run:
            cli._gw_agent_probe_call()
        self.route, self.request = run.call_args.args
        self.boundary = run.call_args.kwargs['boundary']

    def sandbox(self):
        return write_boundary.for_platform('darwin', executable=sys.executable)

    def contents(self):
        return {path: {item.name: item.read_bytes() if item.is_file() else None
                       for item in path.iterdir()} for path in self.denied | {self.package}}

    def test_probe_and_run_keep_denials_without_markers(self):
        self.assertNotIn('allow_commands', self.request['task'])
        before = self.contents()
        missing = self.home / '.codex'
        for paths in ([], ['out']):
            boundary = self.route.configure_boundary(self.boundary)
            prefix, digest = boundary.prepare(self.root, paths)
            for directory in self.denied | {missing}:
                self.assertIn(f'(deny file-read* (subpath "{directory}"))', prefix[-1])
            reads = []

            def runner(argv, *_):
                if 'os.O_DIRECTORY' in argv[-2]:
                    reads.append((Path(argv[-1]), self.contents()))
                    rc = 0 if Path(argv[-1]) == self.package else 3
                else:
                    rc = 3 if ('touch(exist_ok=False)' in argv[-1] or
                               'gw-agent-tmp-not-hex' in argv[-1]) else 0
                return rc, b'', b''

            proof = boundary.verify(self.root, paths, runner=runner)
            self.assertTrue(proof['verified'])
            self.assertTrue(proof['reads_confined'])
            self.assertEqual(proof['policy_sha256'], digest)
            self.assertCountEqual([path for path, _ in reads], self.denied | {self.package})
            self.assertTrue(all(contents == before for _, contents in reads))
            self.assertEqual(self.contents(), before)
            self.assertFalse(missing.exists())
            self.assertFalse(self.route._allow_commands)

    def test_existing_sign_in_directory_requires_explicit_denial(self):
        boundary = self.route.configure_boundary(self.boundary)
        boundary.prepare(self.root, [])
        for gh_rc in (0, 1):
            def runner(argv, *_):
                if 'os.O_DIRECTORY' in argv[-2]:
                    path = Path(argv[-1])
                    rc = gh_rc if path == self.gh else (0 if path == self.package else 3)
                else:
                    rc = 3 if 'touch(exist_ok=False)' in argv[-1] else 0
                return rc, b'', b''

            proof = boundary.verify(self.root, [], runner=runner)
            self.assertFalse(proof['reads_confined'])
            self.assertFalse(proof['verified'])

    def assert_blocked(self, boundary, reason):
        launch = mock.Mock()
        runner = mock.Mock()
        request = dict(self.request, write_paths=['out'],
                       task=dict(self.request['task'], write_paths=['out']))
        with self.assertRaises(base.RouteError) as caught:
            base.run_route(self.route, request, gate=lambda: True, runner=runner,
                           boundary=boundary, snapshot=lambda root: {}, on_launch=launch)
        self.assertEqual(caught.exception.code, 'BLOCKED_WRITE_ISOLATION')
        self.assertEqual(caught.exception.blocked_reason, reason)
        launch.assert_not_called()
        runner.assert_not_called()
        self.assertFalse(self.route._allow_commands)

    def test_bad_policy_and_unsupported_platform_do_not_fall_back(self):
        for location in ('relative', str(self.package)):
            with mock.patch.dict(os.environ, {'CODEX_HOME': location}):
                self.assert_blocked(self.boundary, 'BOUNDARY_PREPARATION_FAILED')
        self.assert_blocked(write_boundary.for_platform('linux'), 'BOUNDARY_PREPARATION_FAILED')

    def test_write_only_boundary_cannot_authorize_launch(self):
        legacy = mock.Mock(spec=write_boundary.WriteBoundary)
        legacy.prepare.return_value = ([], 'a' * 64)
        legacy.verify.return_value = {'verified': True, 'policy_sha256': 'a' * 64}
        self.assert_blocked(legacy, 'UNSUPPORTED_BOUNDARY')
        legacy.prepare.assert_not_called()
        legacy.verify.assert_not_called()

    def test_verified_alone_cannot_authorize_launch(self):
        claims = dict(verified=True, writes_confined=True, reads_confined=True, git_protected=True)
        for missing in ('writes_confined', 'reads_confined', 'git_protected'):
            proof = dict(claims)
            del proof[missing]

            def verify(boundary, *args, **kwargs):
                return dict(proof, policy_sha256=boundary._prepared[6])

            with mock.patch.object(write_boundary.SandboxExecBoundary, 'verify', verify):
                self.assert_blocked(self.boundary, 'BOUNDARY_UNVERIFIED')
