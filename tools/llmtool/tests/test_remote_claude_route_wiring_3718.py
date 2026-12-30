"""#3718 R-4 child 2: the Claude Developer route wired to the merged remote run.

Every host call goes through injected transports; no SSH, network or host
access happens. Every file written lives under one temporary directory: the
D6 stand-in, the route setting file and (through ``tempfile.tempdir``) the
remote run's host locks and the route's private directory.
"""

from __future__ import annotations

import ast
import base64
import contextlib
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from argparse import Namespace
from types import SimpleNamespace
from unittest import mock

from llmtool import remote_developer_run as rdr
from llmtool import skill_manifest
from llmtool import task_submission_cli as cli
from llmtool.developer_routes import RouteError, resolve_route_max_diff_bytes
from llmtool.developer_routes import base as routes_base
from llmtool.developer_routes import claude as claude_route
from llmtool.developer_routes.claude import ClaudeRoute

import review_trust_fixture
import worker_policy_fixture


MODEL = 'claude-test-1'
EFFORT = 'high'
HEAD = 'd' * 40
BRANCH = 'task-branch'
MAIN_PIN = '9' * 40
SESSION = '12345678-1234-4234-8234-123456789abc'
REMOTE_EXECUTABLE = '/usr/local/bin/claude'
REMOTE_CONFIG_DIR = '/srv/claude/alpha'
LOCAL_EXECUTABLE = '/usr/bin/claude'
STARTED = b'LLMTOOL_RUN_V1:STARTED\n'
ORIGINAL = b'original line\n'
CHANGED = b'changed line\n'
LOCAL_EDIT = b'local edit line\n'
_CARDS = {skill_manifest.COMMON_CORE_CARD_PATH: 'Common core rules.\n',
          skill_manifest.DEVELOPER_CARD_PATH: 'Developer card rules.\n'}


def setUpModule():
    review_trust_fixture.start_module()
    worker_policy_fixture.start_module()


def tearDownModule():
    worker_policy_fixture.stop_module()
    review_trust_fixture.stop_module()


def _host_entry(**overrides):
    entry = {'host': 'build-host.example', 'user': 'runner', 'repo_path': '/srv/repo',
             'executable': REMOTE_EXECUTABLE, 'config_dirs': {'acct-alpha': REMOTE_CONFIG_DIR}}
    entry.update(overrides)
    return entry


def _remote_setting():
    return json.dumps({'route': 'remote', 'host_entry': _host_entry()}).encode('utf-8')


def _expected_args(prompt):
    """The Claude CLI arguments after the executable, as ClaudeRoute builds them."""
    return ClaudeRoute({'executable': LOCAL_EXECUTABLE}).build_argv(
        LOCAL_EXECUTABLE, {'model': MODEL, 'effort': EFFORT, 'prompt': prompt})[1:]


def _stream(remote_dir, *, failed=False):
    events = [
        {'type': 'system', 'subtype': 'init'},
        {'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'name': 'Read', 'input': {'file_path': remote_dir + '/src.py'}},
            {'type': 'tool_use', 'name': 'Read',
             'input': {'file_path': '/opt/elsewhere/notes.txt'}},
            {'type': 'tool_use', 'name': 'Glob',
             'input': {'pattern': '*.py', 'path': remote_dir + '/other'}},
        ]}},
        {'type': 'result', 'subtype': 'error_during_execution' if failed else 'success',
         'is_error': failed, 'session_id': SESSION,
         'result': 'Stopped early.' if failed else 'Changed src.py.',
         'usage': {'input_tokens': 3, 'output_tokens': 2},
         'modelUsage': {MODEL: {'outputTokens': 2}}},
    ]
    return b''.join(json.dumps(event).encode('utf-8') + b'\n' for event in events)


def _payload(script):
    marker = "base64.b64decode('"
    start = script.index(marker) + len(marker)
    return json.loads(base64.b64decode(script[start:script.index("'", start)]).decode('utf-8'))


class _DirTransport:
    """Scripted host directory steps (prepare, collect, remove).

    As a real host, prepare says that it made a practice repository (#4950)
    exactly when its last word asks for one.
    """

    def __init__(self, *, entries=None, prepare=None, remove=None):
        self.entries = entries
        self.prepare = prepare
        self.remove = remove
        self.ops = []
        self.directory = None

    def __call__(self, argv, script, timeout):
        words = list(argv)[list(argv).index('python3') + 5:]
        op = words[0]
        self.ops.append(op)
        if op == 'prepare':
            self.directory = words[3]
            if isinstance(self.prepare, BaseException):
                raise self.prepare
            if self.prepare is not None:
                return subprocess.CompletedProcess(argv, self.prepare, b'', b'')
            reply = {'ok': True, 'directory': words[3], 'commit': words[5]}
            if words[8:] == ['practice']:
                reply['practice'] = True
        elif op == 'collect':
            entries = self.entries
            if entries is None:
                entries = [{'path': 'src.py', 'status': 'changed', 'kind': 'file',
                            'size': len(CHANGED), 'executable': False,
                            'content_b64': base64.b64encode(CHANGED).decode('ascii')}]
            reply = {'ok': True, 'entries': entries}
        elif op == 'remove':
            if isinstance(self.remove, BaseException):
                raise self.remove
            if self.remove == 'FAIL':
                return subprocess.CompletedProcess(argv, 1, b'', b'')
            reply = {'ok': True, 'state': self.remove or 'REMOVED'}
        else:
            raise AssertionError('unexpected host directory step')
        return subprocess.CompletedProcess(argv, 0, json.dumps(reply).encode('utf-8'), b'')


class _ProcessTransport:
    """Scripted remote CLI run.

    Every host hold check or cancel claim fails, unless ``cancel`` is set:
    then a cancel claim answers that the host's launch record was cancelled.
    A run in mode ``ok`` or ``failed`` carries the host's spawn frame ``S``,
    the only proof of a launch; ``uncertain`` stops before any spawn or
    non-spawn frame; ``drop`` loses the connection while the command may
    already have reached the host; ``refused`` is the host's own complete
    pre-spawn sandbox refusal.
    """

    def __init__(self, *, mode='ok', on_run=None, cancel=False):
        self.mode = mode
        self.on_run = on_run
        self.cancel = cancel
        self.runs = []
        self.host_checks = 0

    def __call__(self, argv, script, timeout):
        argv = list(argv)
        if argv[-1] != '-':
            self.host_checks += 1
            if self.cancel:
                return subprocess.CompletedProcess(
                    argv, 0, json.dumps({'ok': True, 'state': 'CANCELLED'}).encode('utf-8'), b'')
            return subprocess.CompletedProcess(argv, 255, b'', b'')
        payload = _payload(script)
        self.runs.append(payload)
        if self.mode == 'uncertain':
            return subprocess.CompletedProcess(argv, 0, STARTED + b'B boot-1\nT 0\n', b'')
        if self.mode == 'drop':
            raise OSError('connection dropped')
        if self.mode == 'refused':
            return subprocess.CompletedProcess(
                argv, 0, STARTED + b'B boot-1\nR SANDBOX_UNAVAILABLE\n', b'')
        if self.on_run is not None:
            self.on_run()
        out = _stream(payload['dir'], failed=self.mode == 'failed')
        frames = (STARTED + b'B boot-1\nS\n' + b'O %d\n' % len(out) + out + b'E 0\n' +
                  b'X 0\n')
        return subprocess.CompletedProcess(argv, 0, frames, b'')


class _CardGit:
    """In-memory role-card blobs at one main commit; no subprocess runs."""

    def __init__(self):
        self.blobs = {}
        for path, text in _CARDS.items():
            data = text.encode('utf-8')
            self.blobs[path] = (hashlib.sha1(data).hexdigest(), data)

    def __call__(self, _runner, repo_root, args):
        args = list(args)
        by_oid = dict(self.blobs.values())

        def ok(stdout, returncode=0):
            return SimpleNamespace(returncode=returncode, stdout=stdout)
        if args[:2] == ['rev-parse', '--show-toplevel']:
            return ok(str(repo_root).encode('utf-8'))
        if args[:3] == ['rev-parse', '--verify', '--quiet']:
            return ok(MAIN_PIN.encode('ascii'))
        if args[:2] == ['rev-parse', '--verify']:
            return ok(args[2].split('^')[0].encode('ascii'))
        if args[:2] == ['merge-base', '--is-ancestor']:
            return ok(b'', 0 if args[2] == MAIN_PIN else 1)
        if args[:1] == ['ls-tree']:
            path = args[-1]
            if path not in self.blobs:
                return ok(b'')
            return ok(('100644 blob ' + self.blobs[path][0] + '\t' + path + '\0').encode('utf-8'))
        if args[:2] == ['cat-file', '-s'] and args[2] in by_oid:
            return ok(str(len(by_oid[args[2]])).encode('ascii'))
        if args[:2] == ['cat-file', 'blob'] and args[2] in by_oid:
            return ok(by_oid[args[2]])
        return ok(b'', 1)


class _Store:
    def __init__(self, task):
        self.task = dict(task)
        self.writes = 0

    def task_ids(self):
        return [self.task['task_id']]

    def get(self, _task_id):
        return dict(self.task)

    def compare_and_update(self, _task_id, *, expected, **updates):
        self.writes += 1
        self.task.update(updates)
        return dict(self.task)

    def d6_bind_compare_and_update(self, task_id, *, executor_task_id, expected, **updates):
        return self.compare_and_update(task_id, expected=expected, **updates)

    def prepare_direct_dispatch(self, task_id, *, expected_developer, developer):
        return self.compare_and_update(
            task_id, expected={'developer': expected_developer},
            developer=dict(developer, dispatch_boundary='PREPARED'))

    def authorize_direct_spawn(self, task_id, *, expected_developer):
        return self.compare_and_update(
            task_id, expected={'developer': expected_developer},
            developer=dict(expected_developer, dispatch_boundary='STARTING'))

    def update(self, _task_id, **updates):
        self.writes += 1
        self.task.update(updates)
        return dict(self.task)


class _Run:
    """One Claude delegate run against a temporary D6 and injected transports."""

    def __init__(self, tmp, *, name='a', setting=None, route_runner=None,
                 dir_transport=None, process_transport=None, worktree_diff=None):
        self.tmp = tmp
        self.d6 = tmp / ('d6-' + name)
        self.d6.mkdir()
        (self.d6 / 'src.py').write_bytes(ORIGINAL)
        self.originals = {'src.py': ORIGINAL}
        self.setting_path = tmp / ('setting-' + name) / 'route-input.json'
        self.setting_path.parent.mkdir()
        if setting is not None:
            from test_settings_migration import write_routes
            write_routes(self.setting_path.parent, claude=setting)
        self.route_runner = route_runner
        self.dir_transport = dir_transport
        self.process_transport = process_transport
        task_id = (name * 32)[:32]
        self.store = _Store({
            'schema_version': 2, 'task_id': task_id, 'run_id': 'b' * 32,
            'state': 'PM_RESPONDED', 'response': 'PM response', 'request': 'Claude request',
            'task_binding': {'contract_digest': 'c' * 64},
            'pm_assignment': {'route': 'claude', 'risk': 'LOW', 'goal': 'Claude goal',
                              'acceptance': ['record the bounded result']},
            'pm_route_binding': {'type': 'openai-compatible', 'model': 'pm-model',
                                 'base_url': None},
            'developer': None, 'completion': None})
        snapshot = SimpleNamespace(root=str(self.d6), common_dir=str(tmp / 'common.git'),
                                   branch=BRANCH, head=HEAD, clean=True)
        registration = SimpleNamespace(
            task_id='executor-' + name, root=snapshot.root, common_dir=snapshot.common_dir,
            branch=BRANCH, result_sha=HEAD, source_sha=HEAD,
            trusted_agent_id='claude-developer', session_ref='session-ref',
            native_session_id=None)
        self.args = Namespace(
            task_id=task_id, provider='claude', mode='direct', background=False,
            owner_ref='https://github.com/davidcatcat/davidcattoolsproject/issues/289#issuecomment-1',
            context_stdin=False, selection_source='PM', acceptance=['record the bounded result'],
            egress_basis='Approved non-sensitive Task context.',
            executor_task=registration.task_id, cwd=snapshot.root,
            read_path=['src.py'], write_path=['src.py'], repair_packet=None)
        allowed = SimpleNamespace(allowed=True, reason_code='OWNER_ASSIGNMENT_MATCHED')
        local_boundary = SimpleNamespace(
            prepare=lambda *_a: ((), 'f' * 64),
            verify=lambda *_a, **_k: {'verified': True, 'policy_sha256': 'f' * 64})
        self.which = mock.Mock(return_value=LOCAL_EXECUTABLE)
        self.for_platform = mock.Mock(return_value=local_boundary)
        tree = {'files': {}, 'git_state': {'head': HEAD}}
        self.patches = [
            mock.patch.object(tempfile, 'tempdir', str(tmp / 'tmp')),
            mock.patch.object(cli.worker_dispatch, 'evaluate', return_value=allowed),
            mock.patch.object(cli.task_completion, 'validate_task_binding'),
            mock.patch.object(cli.task_completion, 'collect_git_snapshot', return_value=snapshot),
            mock.patch.object(cli.task_completion, 'bind_executor_task',
                              return_value=(registration, snapshot)),
            mock.patch.object(cli.task_completion, 'read_d6_registration',
                              return_value=registration),
            mock.patch.object(cli.task_completion, '_worktree_diff',
                              side_effect=worktree_diff or self._worktree_diff),
            mock.patch.object(cli, '_assignment_paths', return_value=(['src.py'], ['src.py'])),
            mock.patch.object(cli, '_direct_result_callback',
                              return_value={'state': 'WAITING_EXECUTOR',
                                            'executor_task_id': registration.task_id}),
            mock.patch.object(cli, '_remote_receipt_test_policy', return_value='LOCAL'),
            mock.patch.object(cli, 'load_route_config', return_value={
                'routes': {'claude': {'default_model': MODEL, 'allowed_models': [MODEL],
                                      'default_effort': EFFORT, 'denied_dirs': ['.claude'],
                                      'max_diff_bytes': resolve_route_max_diff_bytes('claude')}}}),
            mock.patch.object(cli.role_config, 'resolve_role', return_value={
                'model': None, 'effort': None, 'config_dir': '/tmp/claude-config',
                'account': 'acct-alpha'}),
            mock.patch.object(cli.shutil, 'which', self.which),
            mock.patch.object(cli, 'for_platform', self.for_platform),
            mock.patch.object(cli, '_task_view', return_value={}),
            mock.patch.object(cli, 'run_task_direct_result_event', return_value=0),
            mock.patch.object(cli.skill_manifest, '_run_git', _CardGit()),
            mock.patch.object(cli.task_completion, 'ensure_main_commit'),
            mock.patch.object(cli.skill_ledger, 'pin_dispatch', return_value=MAIN_PIN),
            mock.patch.object(cli.skill_ledger, 'record_card_delivery', return_value='receipt'),
            # The D6 stand-in is not a Git worktree: the tree snapshot and the
            # porcelain status are fixed values, the same before and after.
            mock.patch.object(cli, 'capture_snapshot', side_effect=lambda _root: tree),
            mock.patch.object(routes_base, '_git_status_paths', return_value=()),
        ]

    def _worktree_diff(self, root, _base):
        """A diff of the D6 as it is now, so the applied files are what is judged."""
        changed = []
        for base, _dirs, names in os.walk(root):
            for name in names:
                rel = (Path(base) / name).relative_to(root).as_posix()
                if (Path(base) / name).read_bytes() != self.originals.get(rel):
                    changed.append(rel)
        changed.extend(rel for rel in self.originals if not (Path(root) / rel).exists())
        changed = sorted(changed)
        raw = ''.join('diff --git a/%s b/%s\n' % (rel, rel) for rel in changed).encode('utf-8')
        return changed, raw

    @contextlib.contextmanager
    def active(self):
        (self.tmp / 'tmp').mkdir(exist_ok=True)
        with contextlib.ExitStack() as stack:
            for item in self.patches:
                stack.enter_context(item)
            yield

    def delegate(self):
        return cli.run_task_claude_delegate(
            self.args, store=self.store, route_runner=self.route_runner,
            route_setting_path=self.setting_path,
            remote_dir_transport=self.dir_transport,
            remote_process_transport=self.process_transport)

    def run(self):
        with self.active():
            return self.delegate()

    @property
    def developer(self):
        return self.store.task['developer']


def _local_runner(requests, *, error=None):
    """A stand-in for the local run_route: it edits the in-scope file in the D6,
    as a real Claude run would, so the delegate's own diff has a change to judge."""
    def runner(route, request, *, gate, **kwargs):
        requests.append((request, kwargs))
        if error is not None:
            raise error
        (Path(request['root']) / 'src.py').write_bytes(LOCAL_EDIT)
        return SimpleNamespace(session_id=SESSION, exit_code=0, stdout_sha256='e' * 64,
                               elapsed_ms=42, cleanup_status='CONFIRMED',
                               usage={'prompt_tokens': 3, 'completion_tokens': 2,
                                      'total_tokens': 5})
    return runner


def _never(*_args, **_kwargs):
    raise AssertionError('no host call is allowed here')


class _TmpCase(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.tmp = Path(handle.name).resolve()


class MacRouteTests(_TmpCase):
    def _assert_local_run(self, run, requests):
        self.assertEqual(run.run(), 0)
        self.assertEqual(len(requests), 1)
        request, kwargs = requests[0]
        self.assertEqual(request['executable'], LOCAL_EXECUTABLE)
        self.assertEqual(type(kwargs['boundary']).__name__, 'GatedBoundary')
        self.assertNotIn('runner', kwargs)
        run.for_platform.assert_called_once_with(denied_dirs=['.claude'], allow_claude_tmp=True)
        self.assertEqual(run.which.call_args_list.count(mock.call('claude')), 1)
        developer = run.developer
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        # The local run's own edit is what the delegate judged; nothing came
        # from a remote host.
        self.assertEqual(developer['artifact'], 'diff --git a/src.py b/src.py\n')
        self.assertEqual(developer['execution']['native_session_id'], SESSION)
        self.assertEqual((run.d6 / 'src.py').read_bytes(), LOCAL_EDIT)
        return request

    def test_no_setting_file_runs_on_the_mac_as_before(self):
        requests = []
        run = _Run(self.tmp, route_runner=_local_runner(requests),
                   dir_transport=_never, process_transport=_never)
        self.assertFalse(run.setting_path.exists())
        request = self._assert_local_run(run, requests)
        self.assertIn('Claude Developer', request['prompt'])

    def test_a_mac_setting_runs_on_the_mac_as_before(self):
        requests = []
        run = _Run(self.tmp, setting=b'{"route": "mac"}', route_runner=_local_runner(requests),
                   dir_transport=_never, process_transport=_never)
        self._assert_local_run(run, requests)

    def test_a_local_route_refusal_keeps_its_blocked_state(self):
        requests = []
        run = _Run(self.tmp, route_runner=_local_runner(
            requests, error=RouteError('CLAUDE_STATUS_FAILED')),
            dir_transport=_never, process_transport=_never)
        self.assertEqual(run.run(), 1)
        developer = run.developer
        self.assertEqual(developer['state'], 'BLOCKED')
        self.assertEqual(developer['error_code'], 'CLAUDE_STATUS_FAILED')
        self.assertEqual(developer['provider_type'], 'claude-cli')
        self.assertIsNone(developer['artifact'])
        self.assertEqual(len(requests), 1)


class SettingRefusalTests(_TmpCase):
    def _assert_refused(self, setting, code):
        """Leave the old route file beside a pair whose Claude route is the Mac."""
        from test_settings_migration import put_old_route
        run = _Run(self.tmp, setting={'route': 'mac'}, route_runner=_never,
                   dir_transport=_never, process_transport=_never)
        put_old_route(run.setting_path.parent, 'claude', setting)
        with self.assertRaises(cli.developer_place_selection.SettingsFilesRetired) as ctx:
            run.run()
        self.assertEqual(ctx.exception.code, code)
        self.assertIsNone(run.developer)
        # No provider call and no local run: no Claude lookup, no local boundary.
        self.assertNotIn(mock.call('claude'), run.which.call_args_list)
        run.for_platform.assert_not_called()

    def test_a_malformed_setting_is_stored_unavailable_under_its_own_code(self):
        self._assert_refused(b'{"route": ', 'SETTINGS_FILES_RETIRED')

    def test_an_invalid_host_entry_is_stored_unavailable_under_its_own_code(self):
        setting = json.dumps({'route': 'remote',
                              'host_entry': _host_entry(user='root')}).encode('utf-8')
        self._assert_refused(setting, 'SETTINGS_FILES_RETIRED')

    def test_a_mac_setting_with_an_extra_key_is_refused_not_run_on_the_mac(self):
        self._assert_refused(b'{"route": "mac", "fallback": true}',
                             'SETTINGS_FILES_RETIRED')


class RemoteRunTests(_TmpCase):
    def _remote(self, *, name='a', dir_transport=None, process_transport=None, **kwargs):
        dir_t = dir_transport or _DirTransport()
        proc_t = process_transport or _ProcessTransport()
        return _Run(self.tmp, name=name, setting=_remote_setting(), dir_transport=dir_t,
                    process_transport=proc_t, **kwargs), dir_t, proc_t

    def _assert_no_local_run(self, run):
        self.assertNotIn(mock.call('claude'), run.which.call_args_list)
        run.for_platform.assert_not_called()

    def test_an_accepted_remote_run_uses_the_same_arguments_and_is_judged_locally(self):
        requests = []
        mac = _Run(self.tmp, name='m', route_runner=_local_runner(requests),
                   dir_transport=_never, process_transport=_never)
        self.assertEqual(mac.run(), 0)
        mac_prompt = requests[0][0]['prompt']

        # The same Task on the remote host: same Task id, so the same prompt.
        run, dir_t, proc_t = self._remote(name='r')
        run.store.task['task_id'] = mac.store.task['task_id']
        run.args.task_id = mac.args.task_id
        self.assertEqual(run.run(), 0)
        self._assert_no_local_run(run)
        self.assertEqual(dir_t.ops, ['prepare', 'collect', 'remove'])
        self.assertEqual(len(proc_t.runs), 1)
        payload = proc_t.runs[0]
        self.assertEqual(payload['executable'], REMOTE_EXECUTABLE)
        self.assertEqual(payload['config_dir'], REMOTE_CONFIG_DIR)
        self.assertEqual(payload['dir'], dir_t.directory)
        self.assertEqual(payload['args'], _expected_args(mac_prompt))
        # The returned file was applied to the D6 and judged by the delegate's
        # own diff and write-scope check.
        self.assertEqual((run.d6 / 'src.py').read_bytes(), CHANGED)
        developer = run.developer
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(developer['artifact'], 'diff --git a/src.py b/src.py\n')
        self.assertEqual(developer['execution']['native_session_id'], SESSION)
        self.assertEqual(developer['execution']['cleanup_status'], 'CONFIRMED')
        self.assertEqual(developer['reported'], {'summary': 'Changed src.py.'})
        # The mapped stream reached the collector: the in-scope host read is
        # not counted; the unmapped and the out-of-scope ones are.
        self.assertEqual(developer['outside_reads'],
                         {'count': 2, 'targets': ['[outside-repo]', 'other']})

    def test_an_applied_file_outside_the_write_scope_fails_the_existing_check(self):
        def stray():
            (self.tmp / 'd6-a' / 'stray.txt').write_bytes(b'stray\n')
        run, _dir_t, _proc_t = self._remote(process_transport=_ProcessTransport(on_run=stray))
        self.assertEqual(run.run(), 1)
        self.assertEqual(run.developer['state'], 'BLOCKED')
        self.assertEqual(run.developer['error_code'], 'CLAUDE_WRITE_SCOPE_VIOLATION')

    def test_a_launched_run_with_a_known_failure_keeps_the_remote_code_as_blocked(self):
        run, dir_t, proc_t = self._remote(process_transport=_ProcessTransport(mode='failed'))
        self.assertEqual(run.run(), 1)
        self.assertEqual(len(proc_t.runs), 1)
        self.assertEqual(dir_t.ops, ['prepare', 'remove'])
        developer = run.developer
        self.assertEqual(developer['state'], 'BLOCKED')
        self.assertEqual(developer['error_code'], 'CLAUDE_STATUS_FAILED')
        self.assertEqual(developer['reported'], {'summary': 'Stopped early.'})
        self.assertEqual((run.d6 / 'src.py').read_bytes(), ORIGINAL)
        self._assert_no_local_run(run)

    def test_an_unavailable_host_ends_before_any_provider_call(self):
        dir_t = _DirTransport(prepare=255, remove='ALREADY_GONE')
        run, _dir_t, proc_t = self._remote(dir_transport=dir_t)
        self.assertEqual(run.run(), 1)
        self.assertEqual(dir_t.ops, ['prepare', 'remove'])
        self.assertEqual(proc_t.runs, [])
        self.assertEqual(run.developer['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(run.developer['error_code'], 'CONNECTION_FAILED')
        self.assertEqual(run.developer['error_cause'], cli.CLAUDE_REMOTE_D6_UNCHANGED)
        self._assert_no_local_run(run)

    def test_a_prepare_that_may_have_run_before_the_connection_dropped_is_unknown(self):
        dir_t = _DirTransport(prepare=subprocess.TimeoutExpired(['ssh'], 1),
                              remove=OSError('connection dropped'))
        run, _dir_t, proc_t = self._remote(dir_transport=dir_t)
        self.assertEqual(run.run(), 1)
        self.assertEqual(dir_t.ops, ['prepare', 'remove'])
        self.assertEqual(proc_t.runs, [])
        self.assertEqual(run.developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(run.developer['error_code'], rdr.REMOTE_REMOVAL_UNCONFIRMED)
        self.assertEqual(run.developer['error_cause'], cli.CLAUDE_REMOTE_D6_UNCHANGED)
        self._assert_no_local_run(run)

    def test_an_unconfirmed_removal_after_the_run_is_unknown(self):
        run, dir_t, _proc_t = self._remote(dir_transport=_DirTransport(remove='FAIL'))
        self.assertEqual(run.run(), 1)
        self.assertEqual(dir_t.ops, ['prepare', 'collect', 'remove'])
        self.assertEqual(run.developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(run.developer['error_code'], rdr.REMOTE_REMOVAL_UNCONFIRMED)
        # The collected file was applied before the removal failed; the
        # post-apply D6 checks judged it and their result is kept as the cause.
        self.assertEqual((run.d6 / 'src.py').read_bytes(), CHANGED)
        self.assertEqual(run.developer['error_cause'], cli.CLAUDE_REMOTE_D6_CHECK_PASSED)
        self.assertNotIn('error_cause_detail', run.developer)
        self.assertIsNone(run.developer['artifact'])
        self._assert_no_local_run(run)

    def test_an_unconfirmed_removal_keeps_the_first_fixed_code_as_cause_detail(self):
        run, dir_t, _proc_t = self._remote(
            dir_transport=_DirTransport(remove='FAIL'),
            process_transport=_ProcessTransport(mode='failed'))
        self.assertEqual(run.run(), 1)
        self.assertEqual(dir_t.ops, ['prepare', 'remove'])
        developer = run.developer
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], rdr.REMOTE_REMOVAL_UNCONFIRMED)
        self.assertEqual(developer['error_cause'], cli.CLAUDE_REMOTE_D6_UNCHANGED)
        self.assertEqual(developer['error_cause_detail'], 'CLAUDE_STATUS_FAILED')

    def test_an_unconfirmed_removal_without_a_valid_first_code_keeps_no_cause_detail(self):
        cases = (('missing', {}), ('empty', {'underlying_code': ''}),
                 ('text', {'underlying_code': 'not a code'}),
                 ('lower', {'underlying_code': 'remote_connection_lost'}))
        for name, extra in cases:
            with self.subTest(name=name):
                run, _dir_t, _proc_t = self._remote(name=name)
                remote = {'ok': False, 'code': rdr.REMOTE_REMOVAL_UNCONFIRMED,
                          'removal_confirmed': False, 'process_cleanup_confirmed': True,
                          'launch_state': rdr.LAUNCH_STATE_LAUNCHED, **extra}
                outcome = {'kind': claude_route.REMOTE_OUTCOME_UNKNOWN,
                           'code': rdr.REMOTE_REMOVAL_UNCONFIRMED,
                           'launch_state': rdr.LAUNCH_STATE_LAUNCHED,
                           'result': None, 'error': None, 'sandbox_evidence': None,
                           'remote': remote}
                run.patches.append(mock.patch.object(
                    cli, 'run_remote_claude', return_value=outcome))
                self.assertEqual(run.run(), 1)
                developer = run.developer
                self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
                self.assertEqual(developer['error_code'], rdr.REMOTE_REMOVAL_UNCONFIRMED)
                self.assertEqual(developer['error_cause'], cli.CLAUDE_REMOTE_D6_UNCHANGED)
                self.assertNotIn('error_cause_detail', developer)

    def test_an_applied_result_outside_the_scope_before_an_unconfirmed_removal(self):
        def stray():
            (self.tmp / 'd6-a' / 'stray.txt').write_bytes(b'stray\n')
        run, _dir_t, _proc_t = self._remote(
            dir_transport=_DirTransport(remove='FAIL'),
            process_transport=_ProcessTransport(on_run=stray))
        self.assertEqual(run.run(), 1)
        # The remote run's own state and code stay; the existing write-scope
        # check still ran on the applied D6 and its code is the cause.
        self.assertEqual(run.developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(run.developer['error_code'], rdr.REMOTE_REMOVAL_UNCONFIRMED)
        self.assertEqual(run.developer['error_cause'], 'CLAUDE_WRITE_SCOPE_VIOLATION')
        self.assertIsNone(run.developer['artifact'])

    def test_an_applied_result_too_large_before_an_unconfirmed_removal(self):
        run, _dir_t, _proc_t = self._remote(dir_transport=_DirTransport(remove='FAIL'))
        run.patches.append(mock.patch.object(cli, 'resolve_route_max_diff_bytes',
                                             return_value=1))
        self.assertEqual(run.run(), 1)
        self.assertEqual(run.developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(run.developer['error_code'], rdr.REMOTE_REMOVAL_UNCONFIRMED)
        self.assertEqual(run.developer['error_cause'], 'CLAUDE_OUTPUT_TOO_LARGE')

    def test_a_changed_d6_binding_before_an_unconfirmed_removal(self):
        run, _dir_t, _proc_t = self._remote(dir_transport=_DirTransport(remove='FAIL'))
        # The registry now names another D6 registration than the one bound.
        run.patches.append(mock.patch.object(cli.task_completion, 'read_d6_registration',
                                             return_value=SimpleNamespace(
                                                 task_id='executor-moved')))
        self.assertEqual(run.run(), 1)
        self.assertEqual(run.developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(run.developer['error_code'], rdr.REMOTE_REMOVAL_UNCONFIRMED)
        self.assertEqual(run.developer['error_cause'], 'CLAUDE_D6_BINDING_CHANGED')

    def test_a_d6_check_that_cannot_run_is_an_unknown_cause(self):
        def broken_diff(_root, _base):
            raise OSError('diff unavailable')
        run, _dir_t, _proc_t = self._remote(dir_transport=_DirTransport(remove='FAIL'),
                                            worktree_diff=broken_diff)
        self.assertEqual(run.run(), 1)
        self.assertEqual(run.developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(run.developer['error_code'], rdr.REMOTE_REMOVAL_UNCONFIRMED)
        self.assertEqual(run.developer['error_cause'], cli.CLAUDE_REMOTE_D6_CHECK_UNKNOWN)

    def test_an_uncertain_launch_is_unknown_and_then_holds_the_host(self):
        run, _dir_t, proc_t = self._remote(process_transport=_ProcessTransport(mode='uncertain'))
        self.assertEqual(run.run(), 1)
        self.assertEqual(len(proc_t.runs), 1)
        self.assertEqual(run.developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(run.developer['error_code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)

        # The next run on that host is held before any provider call.
        held, held_dir, held_proc = self._remote(name='b')
        self.assertEqual(held.run(), 1)
        self.assertEqual(held_dir.ops, [])
        self.assertEqual(held_proc.runs, [])
        self.assertEqual(held_proc.host_checks, 1)
        self.assertEqual(held.developer['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(held.developer['error_code'], rdr.REMOTE_HOST_HELD)
        self._assert_no_local_run(held)

    def test_an_unconfirmed_end_keeps_the_first_fixed_code_as_cause_detail(self):
        run, _dir_t, proc_t = self._remote(process_transport=_ProcessTransport(mode='uncertain'))
        self.assertEqual(run.run(), 1)
        self.assertEqual(len(proc_t.runs), 1)
        developer = run.developer
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertEqual(developer['error_cause'], cli.CLAUDE_REMOTE_D6_UNCHANGED)
        self.assertEqual(developer['error_cause_detail'], 'CLAUDE_TIMEOUT')

    def test_an_unconfirmed_end_without_a_valid_first_code_keeps_no_cause_detail(self):
        cases = (('missing', {}), ('empty', {'underlying_code': ''}),
                 ('text', {'underlying_code': 'not a code'}),
                 ('lower', {'underlying_code': 'remote_connection_lost'}))
        for name, extra in cases:
            with self.subTest(name=name):
                run, _dir_t, _proc_t = self._remote(name=name)
                remote = {'ok': False, 'code': rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED,
                          'removal_confirmed': True, 'process_cleanup_confirmed': False,
                          'launch_state': rdr.LAUNCH_STATE_LAUNCHED, **extra}
                outcome = {'kind': claude_route.REMOTE_OUTCOME_UNKNOWN,
                           'code': rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED,
                           'launch_state': rdr.LAUNCH_STATE_LAUNCHED,
                           'result': None, 'error': None, 'sandbox_evidence': None,
                           'remote': remote}
                run.patches.append(mock.patch.object(
                    cli, 'run_remote_claude', return_value=outcome))
                self.assertEqual(run.run(), 1)
                developer = run.developer
                self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
                self.assertEqual(developer['error_code'],
                                 rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
                self.assertEqual(developer['error_cause'], cli.CLAUDE_REMOTE_D6_UNCHANGED)
                self.assertNotIn('error_cause_detail', developer)

    def test_an_uncertain_launch_with_confirmed_cleanup_is_unknown_not_blocked(self):
        # The connection drops after the command may have reached the host;
        # the cancel claim then confirms cleanup and removal is confirmed. The
        # route reached its local launch point, but only the remote result's
        # launch state (UNCERTAIN) decides: unknown, under the remote code.
        proc_t = _ProcessTransport(mode='drop', cancel=True)
        run, dir_t, _proc_t = self._remote(process_transport=proc_t)
        self.assertEqual(run.run(), 1)
        self.assertEqual(len(proc_t.runs), 1)
        self.assertEqual(proc_t.host_checks, 1)
        self.assertEqual(dir_t.ops, ['prepare', 'remove'])
        developer = run.developer
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], 'REMOTE_CONNECTION_FAILED')
        self.assertEqual(developer['error_cause'], cli.CLAUDE_REMOTE_D6_UNCHANGED)
        self.assertIsNone(developer['artifact'])
        self._assert_no_local_run(run)

    def test_a_host_refusal_before_the_spawn_is_unavailable(self):
        # The host's own complete pre-spawn report: not launched, cleanup
        # confirmed, so unavailable under the remote code, though the route
        # reached its local launch point.
        proc_t = _ProcessTransport(mode='refused')
        run, dir_t, _proc_t = self._remote(process_transport=proc_t)
        self.assertEqual(run.run(), 1)
        self.assertEqual(len(proc_t.runs), 1)
        self.assertEqual(dir_t.ops, ['prepare', 'remove'])
        self.assertEqual(run.developer['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(run.developer['error_code'], 'REMOTE_SANDBOX_UNAVAILABLE')
        self.assertEqual(run.developer['error_cause'], cli.CLAUDE_REMOTE_D6_UNCHANGED)
        self._assert_no_local_run(run)

    def _revoke_after_dispatching(self, run):
        """Allow the first dispatch check, then deny once the run is dispatching."""
        allowed = SimpleNamespace(allowed=True, reason_code='OWNER_ASSIGNMENT_MATCHED')
        denied = SimpleNamespace(allowed=False, reason_code='OWNER_POLICY_DENIED')

        def evaluate(*_args, **_kwargs):
            developer = run.store.task.get('developer')
            if type(developer) is dict and developer.get('state') == 'DEVELOPER_DISPATCHING':
                return denied
            return allowed
        run.patches.append(mock.patch.object(cli.worker_dispatch, 'evaluate',
                                             side_effect=evaluate))

    def _assert_denied_before_any_host_call(self, run, dir_t, proc_t):
        self.assertEqual(run.run(), 1)
        self.assertEqual(dir_t.ops, [])
        self.assertEqual(proc_t.runs, [])
        self.assertEqual(proc_t.host_checks, 0)
        developer = run.developer
        self.assertEqual(developer['state'], 'BLOCKED')
        self.assertEqual(developer['error_code'], 'CLAUDE_DISPATCH_DENIED')
        self.assertEqual(developer['blocked_reason'], 'OWNER_DISPATCH_DENIED')
        self.assertIsNone(developer['artifact'])
        self.assertIsNone(developer['execution'])
        self._assert_no_local_run(run)

    def test_a_revoked_dispatch_reaches_no_host(self):
        run, dir_t, proc_t = self._remote()
        self._revoke_after_dispatching(run)
        self._assert_denied_before_any_host_call(run, dir_t, proc_t)

    def test_a_revoked_dispatch_does_not_inspect_a_held_host(self):
        first, _dir_t, _proc_t = self._remote(
            process_transport=_ProcessTransport(mode='uncertain'))
        self.assertEqual(first.run(), 1)
        self.assertEqual(first.developer['error_code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)

        # The host is now held; a revoked dispatch must not even run the
        # host's hold check over the process transport.
        run, dir_t, proc_t = self._remote(name='b')
        self._revoke_after_dispatching(run)
        self._assert_denied_before_any_host_call(run, dir_t, proc_t)

    def test_a_failing_dispatch_check_reaches_no_host(self):
        run, dir_t, proc_t = self._remote()
        allowed = SimpleNamespace(allowed=True, reason_code='OWNER_ASSIGNMENT_MATCHED')

        def evaluate(*_args, **_kwargs):
            developer = run.store.task.get('developer')
            if type(developer) is dict and developer.get('state') == 'DEVELOPER_DISPATCHING':
                raise OSError('policy unreadable')
            return allowed
        run.patches.append(mock.patch.object(cli.worker_dispatch, 'evaluate',
                                             side_effect=evaluate))
        self.assertEqual(run.run(), 1)
        self.assertEqual(dir_t.ops, [])
        self.assertEqual(proc_t.runs, [])
        self.assertEqual(proc_t.host_checks, 0)
        self.assertEqual(run.developer['state'], 'BLOCKED')
        self.assertEqual(run.developer['error_code'], 'CLAUDE_DISPATCH_DENIED')
        self._assert_no_local_run(run)

    def test_a_busy_host_ends_before_any_provider_call(self):
        busy, busy_dir, busy_proc = self._remote(name='b')
        outer_dir = _DirTransport(entries=[])
        other_d6 = self.tmp / 'outer-d6'
        other_d6.mkdir()
        statuses = []

        def inner(_runner, _mapper):
            statuses.append(busy.delegate())
            return 'outer run'

        with busy.active():
            outer = rdr.run_remote_developer(
                host_entry=_host_entry(), d6_root=other_d6, head_sha=HEAD, ref=BRANCH,
                write_paths=('src.py',), account_name='acct-alpha', run_fn=inner,
                dir_transport=outer_dir, process_transport=_never)
        self.assertTrue(outer['ok'], outer)
        self.assertEqual(statuses, [1])
        self.assertEqual(busy_dir.ops, [])
        self.assertEqual(busy_proc.runs, [])
        self.assertEqual(busy.developer['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(busy.developer['error_code'], rdr.REMOTE_HOST_BUSY)
        self._assert_no_local_run(busy)

    def test_a_role_without_the_hosts_account_is_unavailable_before_any_call(self):
        run, dir_t, proc_t = self._remote()
        run.patches.append(mock.patch.object(cli.role_config, 'resolve_role', return_value={
            'model': None, 'effort': None, 'config_dir': '/tmp/claude-config'}))
        self.assertEqual(run.run(), 1)
        self.assertEqual(dir_t.ops, [])
        self.assertEqual(proc_t.runs, [])
        self.assertEqual(run.developer['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(run.developer['error_code'], rdr.REMOTE_ACCOUNT_MISSING)


class RemoteOutcomeTests(unittest.TestCase):
    """remote_outcome classifies from the remote result's own launch_state."""

    def _kind(self, remote):
        return claude_route.remote_outcome(remote)

    def test_each_remote_result_gives_its_kind_under_the_remote_code(self):
        unknown, unavailable = (claude_route.REMOTE_OUTCOME_UNKNOWN,
                                claude_route.REMOTE_OUTCOME_UNAVAILABLE)
        launched, not_launched, uncertain = (rdr.LAUNCH_STATE_LAUNCHED,
                                             rdr.LAUNCH_STATE_NOT_LAUNCHED,
                                             rdr.LAUNCH_STATE_UNCERTAIN)
        clean = {'removal_confirmed': True, 'process_cleanup_confirmed': True}
        cases = [
            ({'ok': True, 'code': rdr.REMOTE_RUN_ACCEPTED, **clean, 'launch_state': launched},
             claude_route.REMOTE_OUTCOME_ACCEPTED),
            ({'ok': False, 'code': 'CLAUDE_STATUS_FAILED', **clean, 'launch_state': launched},
             claude_route.REMOTE_OUTCOME_FAILED),
            ({'ok': False, 'code': 'CONNECTION_FAILED', **clean, 'launch_state': not_launched},
             unavailable),
            ({'ok': False, 'code': 'REMOTE_SANDBOX_UNAVAILABLE', **clean,
              'launch_state': not_launched}, unavailable),
            # Pre-admission results name no process cleanup.
            ({'ok': False, 'code': rdr.REMOTE_HOST_BUSY, 'removal': None,
              'removal_confirmed': True, 'launch_state': not_launched}, unavailable),
            ({'ok': False, 'code': rdr.REMOTE_ACCOUNT_MISSING, 'removal': None,
              'removal_confirmed': True, 'launch_state': not_launched}, unavailable),
            # A held host: this run launched nothing; the cleanup flag is the
            # earlier holding run's.
            ({'ok': False, 'code': rdr.REMOTE_HOST_HELD, 'removal': None,
              'removal_confirmed': True, 'process_cleanup_confirmed': False,
              'launch_state': not_launched}, unavailable),
            # An uncertain launch is unknown, even with confirmed cleanup and
            # removal and an ordinary failure code.
            ({'ok': False, 'code': 'REMOTE_CONNECTION_FAILED', **clean,
              'launch_state': uncertain}, unknown),
            ({'ok': False, 'code': 'CLAUDE_STATUS_FAILED', **clean,
              'launch_state': uncertain}, unknown),
            ({'ok': True, 'code': rdr.REMOTE_RUN_ACCEPTED, **clean,
              'launch_state': uncertain}, unknown),
            # A missing or invalid launch state is unknown, before acceptance.
            ({'ok': True, 'code': rdr.REMOTE_RUN_ACCEPTED, **clean}, unknown),
            ({'ok': False, 'code': 'CONNECTION_FAILED', **clean}, unknown),
            ({'ok': False, 'code': 'CLAUDE_STATUS_FAILED', **clean,
              'launch_state': 'launched'}, unknown),
            ({'ok': False, 'code': 'CLAUDE_STATUS_FAILED', **clean, 'launch_state': True},
             unknown),
            # Any unconfirmed removal or cleanup is unknown, whatever the launch.
            ({'ok': False, 'code': rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED,
              'removal_confirmed': True, 'process_cleanup_confirmed': False,
              'launch_state': launched}, unknown),
            ({'ok': False, 'code': rdr.REMOTE_REMOVAL_UNCONFIRMED, 'removal_confirmed': False,
              'process_cleanup_confirmed': True, 'launch_state': not_launched}, unknown),
            ({'ok': False, 'code': 'CLAUDE_TIMEOUT', 'removal_confirmed': True,
              'process_cleanup_confirmed': False, 'launch_state': not_launched}, unknown),
            ({'ok': False, 'code': 'CLAUDE_TIMEOUT', 'removal_confirmed': True,
              'process_cleanup_confirmed': False, 'launch_state': launched}, unknown),
            ({'ok': True, 'code': rdr.REMOTE_RUN_ACCEPTED, 'removal_confirmed': True,
              'launch_state': launched}, unknown),
            # Contradictory results are unknown.
            ({'ok': True, 'code': rdr.REMOTE_RUN_ACCEPTED, **clean,
              'launch_state': not_launched}, unknown),
            ({'ok': True, 'code': 'CLAUDE_STATUS_FAILED', **clean, 'launch_state': launched},
             unknown),
        ]
        for remote, kind in cases:
            with self.subTest(code=remote['code'], launch_state=remote.get('launch_state'),
                              ok=remote['ok']):
                self.assertEqual(self._kind(remote), (kind, remote['code']))

    def test_a_prepare_that_may_have_run_is_judged_by_the_remote_result(self):
        # A prepare call may have run on the host before the connection
        # dropped: with removal unconfirmed the result is unknown; with
        # removal confirmed and no launch it is unavailable. The code stays
        # the remote run's own.
        self.assertEqual(
            self._kind({'ok': False, 'code': rdr.REMOTE_REMOVAL_UNCONFIRMED,
                        'removal': 'HOST_FAILED', 'removal_confirmed': False,
                        'process_cleanup_confirmed': True,
                        'launch_state': rdr.LAUNCH_STATE_NOT_LAUNCHED}),
            (claude_route.REMOTE_OUTCOME_UNKNOWN, rdr.REMOTE_REMOVAL_UNCONFIRMED))
        self.assertEqual(
            self._kind({'ok': False, 'code': 'CONNECTION_FAILED', 'removal': 'ALREADY_GONE',
                        'removal_confirmed': True, 'process_cleanup_confirmed': True,
                        'launch_state': rdr.LAUNCH_STATE_NOT_LAUNCHED}),
            (claude_route.REMOTE_OUTCOME_UNAVAILABLE, 'CONNECTION_FAILED'))

    def test_a_result_without_a_fixed_code_is_unknown(self):
        self.assertEqual(self._kind({'ok': False, 'code': 'not fixed', 'removal_confirmed': True,
                                     'launch_state': rdr.LAUNCH_STATE_NOT_LAUNCHED}),
                         (claude_route.REMOTE_OUTCOME_UNKNOWN,
                          claude_route.REMOTE_OUTCOME_CODE_INVALID))
        self.assertEqual(self._kind(None)[0], claude_route.REMOTE_OUTCOME_UNKNOWN)

    def test_run_remote_claude_reports_the_remote_launch_state(self):
        remote = {'ok': False, 'code': 'REMOTE_CONNECTION_FAILED', 'removal': 'REMOVED',
                  'removal_confirmed': True, 'process_cleanup_confirmed': True,
                  'launch_state': rdr.LAUNCH_STATE_UNCERTAIN}

        def fake_remote(*, run_fn, **_kwargs):
            # The route reaches its own launch point and the runner fails, as
            # a dropped connection does: that local fact decides nothing.
            def runner(_argv, _cwd, _env, _timeout):
                raise RouteError('REMOTE_CONNECTION_FAILED')
            try:
                run_fn(runner, lambda _path: None)
            except RouteError:
                pass
            return dict(remote)

        def fake_run_route(_route, request, *, gate, runner, boundary, snapshot):
            runner(['claude'], request['root'], {}, request['timeout'])
        request = {'root': '/local/d6', 'expected_head': HEAD, 'expected_branch': BRANCH,
                   'write_paths': ['src.py'], 'timeout': 5}
        with mock.patch.object(rdr, 'run_remote_developer', side_effect=fake_remote):
            outcome = claude_route.run_remote_claude(
                object(), request, host_entry=_host_entry(), account_name='acct-alpha',
                gate=lambda: True, snapshot=None, run_route_fn=fake_run_route)
        self.assertEqual(outcome['kind'], claude_route.REMOTE_OUTCOME_UNKNOWN)
        self.assertEqual(outcome['code'], 'REMOTE_CONNECTION_FAILED')
        self.assertEqual(outcome['launch_state'], rdr.LAUNCH_STATE_UNCERTAIN)
        self.assertEqual(outcome['error'].code, 'REMOTE_CONNECTION_FAILED')
        self.assertNotIn('launched', outcome)


class StreamMappingTests(unittest.TestCase):
    def test_only_read_tool_host_paths_change(self):
        remote_dir = '/tmp/llmtool-run-dir.' + '0' * 32 + '/files'

        def mapper(path):
            prefix = remote_dir + '/'
            return path[len(prefix):] if path.startswith(prefix) else None
        stream = _stream(remote_dir)
        mapped = claude_route.map_remote_stream(stream, mapper, '/local/d6')
        lines = mapped.split(b'\n')
        self.assertEqual(lines[0], stream.split(b'\n')[0])
        self.assertEqual(lines[2], stream.split(b'\n')[2])
        blocks = json.loads(lines[1])['message']['content']
        self.assertEqual([block['input'] for block in blocks], [
            {'file_path': '/local/d6/src.py'},
            {'file_path': claude_route.OUTSIDE_REPO_PLACEHOLDER},
            {'pattern': '*.py', 'path': '/local/d6/other'}])
        self.assertEqual(claude_route.map_remote_stream(b'not json\n', mapper, '/x'),
                         b'not json\n')

    def test_the_remote_boundary_never_probes_through_the_runner(self):
        decisions = [True, False]
        boundary = claude_route.RemoteRunBoundary(lambda: decisions.pop(0))
        prefix, digest = boundary.prepare('/local/d6', ('src.py',), ())
        self.assertEqual(prefix, ())
        self.assertEqual(boundary.verify('/local/d6', ('src.py',), runner=_never),
                         {'verified': True, 'policy_sha256': digest})
        self.assertEqual(boundary.verify('/local/d6', ('src.py',), runner=_never),
                         {'verified': False, 'policy_sha256': digest})


class StaticTests(unittest.TestCase):
    def test_the_claude_route_uses_no_private_name_of_another_module(self):
        source = Path(claude_route.__file__).read_text(encoding='utf-8')
        tree = ast.parse(source)
        modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level >= 1:
                modules.update(alias.asname or alias.name for alias in node.names)
                if node.module is not None:
                    self.assertTrue(all(not alias.name.startswith('_')
                                        for alias in node.names), node.module)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and
                    node.value.id in modules):
                self.assertFalse(node.attr.startswith('_'), node.attr)
        for name in ('remote_run_' + 'dir', 'remote_run_' + 'process'):
            self.assertNotIn(name, source)


if __name__ == '__main__':
    unittest.main()
