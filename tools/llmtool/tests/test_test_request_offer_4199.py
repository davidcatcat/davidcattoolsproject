"""Host request wiring with temporary settings and stand-in host transports."""

import hashlib
from unittest.mock import patch

from llmtool import opencode_direct_developer as direct
from llmtool import remote_developer_run, remote_run_dir, remote_run_test_request, remote_test
from llmtool import task_completion, task_store, task_submission_cli as cli
from llmtool import test_request_commands, test_request_offer, test_request_record, test_request_run

import test_opencode_remote_route_3987 as opencode
import test_remote_claude_route_wiring_3718 as claude
from test_developer_place_selection_4198 import (
    DIGEST, _ProofTransport, _deploy_tests, _put, _with_records)
from test_in_run_prompt_4199 import (
    MAIN_CLAUDE_COMMANDS, MAIN_OPENCODE, NO_TESTS, OPENCODE_OVERRIDE, _CommandTransport,
    _with_config)

setUpModule = claude.setUpModule
tearDownModule = claude.tearDownModule

READ = ['src.py', 'tools/llmtool/tests/test_alpha.py']
WRITE = ['src.py']
PAIRS = [(2, hashlib.sha256(b'failed').hexdigest()), (0, hashlib.sha256(b'ok').hexdigest())]
REQUEST = ('Do not run tests inside the run directory. If a command tool is available, '
           "you may request this Task's listed tests with /tmp/llmtool-tests/request-tests "
           '(no arguments). It returns the exit status and a short excerpt. '
           'Report what you requested and what came back. ')


class OfferTests(claude._TmpCase):
    def _dispatch(self, route, name, *, failed=False, listed=True, legacy=False,
                  pairs=PAIRS, busy=False, refuse=False, **settings):
        calls = []
        original = remote_developer_run.run_remote_developer

        def host(**kwargs):
            calls.append(dict(kwargs))
            if busy and len(calls) == 1:
                return dict(ok=False, code='REMOTE_HOST_BUSY', launch_state='NOT_LAUNCHED',
                            removal_confirmed=True)
            results = pairs
            if refuse:
                channel = remote_run_test_request.Requests(kwargs['request_tests'])
                with patch.object(test_request_run, 'run_test_request',
                                  return_value=('COLLECT_FAILED', None)):
                    status, text, digest = channel.answer('/work/current', 19)
                self.assertEqual((status, text), (1, b'COLLECT_FAILED'))
                results = [(status, digest)]
            if route == 'claude':
                # Exercise the usual scripted launch and D6 apply. Supply the
                # supervisor report independently of the SSH channel.
                kwargs.pop('request_tests', None)
                result = original(**kwargs)
                if failed:
                    result.update(ok=False, code='CLAUDE_STATUS_FAILED')
            else:
                result = dict(ok=not failed, launch_state='LAUNCHED',
                              code='OPENCODE_PROVIDER_FAILED' if failed else 'REMOTE_RUN_ACCEPTED',
                              process_cleanup_confirmed=True,
                              result=dict(exit_code=0, session_id=opencode._SESSION,
                                          text='Updated fixture.'))
                if 'required_points' in kwargs:
                    result['sandbox_evidence'] = dict(
                        writes=True, reads=True, git=True, network=True, digest=DIGEST)
            result['test_requests'] = dict(count=len(results), results=results)
            return result

        if route == 'claude':
            run = claude._Run(self.tmp, name=name, dir_transport=claude._DirTransport(),
                              process_transport=_CommandTransport() if legacy else _ProofTransport())
            if legacy:
                _with_config(run, 'on')
                run.setting_path.write_bytes(claude._remote_setting())
            dispatch = run.run
        else:
            run = opencode._Dispatch(self.tmp, name=name)
            if legacy:
                _put(run.setting_path, dict(route='remote', host_entry=opencode._host_entry(),
                                            remote_commands='on'))
            # Keep the delegate's fake registry and use the actual adapter on
            # a temporary source tree, with a matching committed blob.
            root = run.setting_path.parent / 'work'
            root.mkdir()
            data = b'pass\n'
            (root / 'src.py').write_bytes(data)
            oid = hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()
            tree = f'100644 blob {oid}\tsrc.py\0'.encode()
            adapter = direct.run

            def invoke(**kwargs):
                run.prompts.append(kwargs['prompt'])
                return adapter(**dict(kwargs, root=root))

            run.store.authorize_direct_spawn = lambda task_id, **kw: run.store.get(task_id)
            run.patches.extend([
                patch.object(direct, 'run', invoke),
                patch.object(direct.worker_dispatch, 'authorize_dispatch'),
                patch.object(task_completion, '_git', return_value=tree),
                patch.object(cli, '_remote_receipt_test_policy', return_value='LOCAL'),
            ])
            dispatch = run.dispatch
        if not legacy:
            _with_records(run, self.tmp / ('records-' + name))
            _deploy_tests(run, route, **settings)
        run.patches.append(patch.object(cli, '_assignment_paths',
                                        return_value=(READ if listed else WRITE, WRITE)))
        with patch.object(remote_developer_run, 'run_remote_developer', side_effect=host):
            status = dispatch()
        developer = run.store.task['developer']
        self.assertEqual(status, int(failed), developer.get('error_code'))
        prompt = (run.process_transport.runs[0]['args'][-1] if route == 'claude'
                  else run.prompts[0])
        return calls, developer, prompt

    def _check_callback(self, call, developer, test_host):
        callback = call['request_tests']
        reply = ({'exit_code': 2, 'excerpt': 'failed'}, PAIRS[0])
        with patch.object(test_request_run, 'run_test_request', return_value=reply) as runner:
            self.assertIs(callback(directory='/work/current', timeout=37), reply)
            runner.assert_called_once_with(
                directory='/work/current', timeout=37, head_sha=developer['source_sha'],
                write_paths=WRITE, run_place=call['host_entry'],
                test_place=dict(user='runner', host=test_host, repo_path='/srv/repo'),
                test_commands=test_request_commands.test_request_commands({'developer': developer}),
                dirs=remote_run_dir, limit=remote_test._FAILURE_EXCERPT_LIMIT,
                summarize=test_request_record.summarize_test_request,
                run_transport=call['dir_transport'], test_transport=call['dir_transport'])

    def test_each_host_and_both_terminal_outcomes(self):
        for route, name in [('claude', 'a'), ('opencode', 'b')]:
            for failed in (False, True):
                with self.subTest(route=route, failed=failed):
                    calls, developer, prompt = self._dispatch(
                        route, name + str(int(failed)), failed=failed, busy=route == 'opencode',
                        commands=('first', 'second'), exact_head=('second',))
                    self.assertEqual(len(calls), 2 if route == 'opencode' else 1)
                    for call in calls:
                        self._check_callback(call, developer, 'second-host.example')
                    if route == 'claude':
                        self.assertIn('build what you need. ' + REQUEST + 'Do not use Git', prompt)
                    else:
                        self.assertIn('inside the run directory. ' + REQUEST + OPENCODE_OVERRIDE,
                                      prompt)
                    if failed:
                        self.assertEqual(developer['error_code'], 'CLAUDE_STATUS_FAILED'
                                         if route == 'claude' else 'OPENCODE_PROVIDER_FAILED')
                    self.assertEqual(developer['test_requests'],
                                     test_request_record.build_test_request_record(PAIRS))
                    task_store._check_developer_test_requests(developer)

    def test_old_settings_in_run_and_no_listed_module(self):
        for route, name in [('claude', 'c'), ('opencode', 'd')]:
            for index, settings in enumerate([dict(legacy=True), dict(in_run=('first',)),
                                              dict(listed=False), dict(exact_head=None)]):
                with self.subTest(route=route, settings=settings):
                    calls, developer, prompt = self._dispatch(route, name + str(index), **settings)
                    self.assertNotIn('request_tests', calls[0])
                    self.assertNotIn('test_requests', developer)
                    self.assertNotIn('/tmp/llmtool-tests/request-tests', prompt)
                    expected = MAIN_CLAUDE_COMMANDS if route == 'claude' else MAIN_OPENCODE
                    self.assertIn(expected if index < 2 else NO_TESTS, prompt)

    def test_only_second_host_offers_and_no_requests_leaves_field_absent(self):
        for route, name in [('claude', 'e'), ('opencode', 'f')]:
            with self.subTest(route=route):
                calls, developer, prompt = self._dispatch(
                    route, name, pairs=[], busy=True, commands=('second',))
                self.assertNotIn('request_tests', calls[0])
                self._check_callback(calls[1], developer, 'first-host.example')
                self.assertIn(REQUEST, prompt)
                self.assertNotIn('test_requests', developer)

    def test_refusal_does_not_end_run_or_advertise_on_mixed_destinations(self):
        for route, name in [('claude', 'aa'), ('opencode', 'bb')]:
            with self.subTest(route=route):
                _, developer, prompt = self._dispatch(
                    route, name, commands=('first', 'second'), in_run=('second',), refuse=True)
                self.assertIn(NO_TESTS, prompt)
                self.assertNotIn(REQUEST, prompt)
                self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
                self.assertEqual(developer['test_requests']['results'][0]['exit_code'], 1)

    def test_incomplete_or_invalid_reports_are_omitted(self):
        for raw in [dict(count=1, results=[]), dict(count=1, results=[(True, PAIRS[0][1])])]:
            self.assertIsNone(test_request_offer.reported({'test_requests': raw}, True))
