"""Exact-head settings and persistence with isolated settings and injected runners."""

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from llmtool import main_incident_store, remote_test, settings_migration, task_advance, task_store
from llmtool import selfdev_test_backend as backend

try:
    from tests import test_ec2_test_line_3657 as line
    from tests import test_selfdev_local_backend_3560 as local
except ImportError:
    import test_ec2_test_line_3657 as line
    import test_selfdev_local_backend_3560 as local


def machine(label):
    return dict(host=label + '.example', user='testrunner',
                repo_path='/srv/build', python='/usr/bin/python3')


def place(name, **values):
    return dict(id=name, kind='ssh' if values else 'local', capacity=1,
                routes={'claude': settings_migration.UNAVAILABLE}, **values)


class ExactHeadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, HOME=temp.name, XDG_STATE_HOME=str(Path(temp.name) / 'state'))
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        self.root = backend.default_config_path().parent
        self.root.mkdir(parents=True)
        self.store = line.Store()
        self.store.task['completion']['executor_task_id'] = 'd6-task'
        self.transport = Mock(return_value=line.reply(line.receipt_bytes()))

    def write(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data), encoding='utf-8')
        path.chmod(0o600)

    def pair(self, places, order, **settings):
        self.write('places.json', {'places': places})
        self.write('deployment.json', {'roles': {}, 'tests': dict(exact_head=order, **settings)})

    def attempt(self, **options):
        with patch.object(remote_test, 'read_d6_registration',
                          return_value=SimpleNamespace(result_sha=line.SHA)):
            return remote_test.run_remote_test(
                self.store.task['task_id'], executor_task='d6-task', sha=line.SHA,
                ref='refs/pull/425/head', modules=('test_remote_test',),
                store=self.store, transport=self.transport, **options)

    def test_unpaired_old_settings_stop_every_test_backend_before_launch(self):
        from llmtool import task_submission_cli
        for name in settings_migration.RETIRED:
            with self.subTest(name=name), patch.object(remote_test, '_run_local') as local_run, \
                    patch.object(remote_test, '_run_hosted') as hosted_run:
                path = self.root / name
                path.symlink_to(self.root / 'absent')
                for options in ({}, {'hosted': True}, {'local': True}):
                    result = self.attempt(**options)
                    self.assertEqual(result['code'], 'SETTINGS_FILES_RETIRED')
                    self.assertFalse(result['persisted'])
                refusal = task_submission_cli._remote_test_host_refusal('task', 'ec2-1')
                self.assertEqual(refusal['codes'], ['SETTINGS_FILES_RETIRED'])
                abandoned = task_submission_cli._abandon_hosted_start(SimpleNamespace(), None)
                self.assertEqual(abandoned['code'], 'SETTINGS_FILES_RETIRED')
                local_run.assert_not_called()
                hosted_run.assert_not_called()
                self.transport.assert_not_called()
                path.unlink()

    def test_first_and_next_ssh_follow_exact_head_and_write_only_ids(self):
        order = ['test-4', 'west', 'test-1']
        self.pair([place('test-1', **machine('one')), place('test-4', **machine('four')),
                   place('west', **machine('two'))], order)
        default, hosts = remote_test._hosts_config()
        self.assertEqual((default, list(hosts)), ('test-4', order))
        self.assertEqual(remote_test._select_host(name='ec2-4')[0], default)
        self.transport.side_effect = [OSError('offline'), line.reply(line.receipt_bytes())]
        first = self.attempt()
        self.assertEqual(first['outcome']['host'], default)
        self.assertIn('testrunner@four.example', self.transport.call_args.args[0])
        second = self.attempt()
        self.assertEqual((second['host'], second['result']), ('west', 'PASS'))
        self.assertIn('testrunner@two.example', self.transport.call_args.args[0])
        self.assertTrue(main_incident_store._host_name('west'))
        task_store._validate_remote_test_receipts(self.store.task)
        task_store._validate_remote_test_outcomes(self.store.task)
        summary = task_advance._remote_test_receipt_summary(self.store.task, line.SHA)
        self.assertEqual(summary['host'], 'west')
        for private in ('four.example', 'two.example', 'testrunner', '/srv/build', '/usr/bin/python3'):
            self.assertNotIn(private, json.dumps([first, second, summary, self.store.task]))

    def test_old_attempt_and_alias_are_one_place_on_repeat(self):
        self.pair([place('ec2-1', **machine('one'))], ['ec2-1'])
        self.transport.side_effect = OSError('offline')
        self.assertEqual(self.attempt()['outcome']['host'], 'ec2-1')
        self.pair([place('test-1', **machine('one')), place('test-2', **machine('two'))],
                  ['test-1', 'test-2'])
        old = self.store.task['remote_test_outcomes'][0]
        self.assertEqual(task_advance.remote_test_host_name(old), 'test-1')
        self.assertEqual(self.attempt()['outcome']['host'], 'test-2')
        task_store._validate_remote_test_outcomes(self.store.task)
        self.assertEqual(old['host'], 'ec2-1')

    def test_legacy_single_and_multiple_keep_default_order_and_receipts(self):
        for config, order, default in (
                (machine('one'), ['ec2-1'], 'ec2-1'),
                ({'default': 'ec2-4', 'hosts': [dict(machine('one'), name='ec2-1'),
                                               dict(machine('four'), name='ec2-4')]},
                 ['ec2-1', 'ec2-4'], 'ec2-4')):
            self.write('remote-test.json', config)
            name, hosts = task_store.read_legacy_remote_test_hosts(self.root / 'remote-test.json')
            self.assertEqual((name, list(hosts)), (default, order))
            (self.root / 'remote-test.json').unlink()
            self.pair([place(key, **entry) for key, entry in hosts.items()],
                      [default] + [key for key in order if key != default])
            self.assertEqual(backend.read_backend(), 'ec2')
            self.assertEqual(self.attempt()['host'], default)
        task_store._validate_remote_test_receipts(self.store.task)

    def test_hosted_pending_repeats_once_then_waits(self):
        self.pair([dict(id='suite', kind='ci', workflow=settings_migration.WORKFLOW)], ['suite'])
        self.assertEqual(backend.read_backend(), 'github-hosted')
        with patch.object(remote_test, '_hosted_start',
                          return_value=('OUTCOME', 'UNAVAILABLE', 'HOSTED_PENDING')):
            for step in ('RUN_REMOTE_TEST', 'WAITING_OWNER'):
                self.assertEqual(self.attempt()['outcome']['host'], 'suite')
                self.assertEqual(task_advance._pre_review_action(
                    self.store.task, {'result_head': line.SHA}, {}, {}, line.SHA), step)
        self.transport.assert_not_called()
        task_store._validate_remote_test_outcomes(self.store.task)
        self.assertIn('tests.exact_head', backend.switch_to_ssh_instruction())

    def test_acknowledged_local_advance_records_checked_id(self):
        self.pair([place('desk')], ['desk'], local_risk_acknowledged=True)
        store = local._FakeStore(local._base_record())
        calls, comments = [], []
        result = local._run_advance(store, config_path=backend.default_config_path(),
                                    check=local._standin(calls, summary=local._summary()),
                                    comments=comments)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result['result']['backend'], 'local')
        self.assertEqual(store.record['remote_test_receipts'][0]['host'], 'desk')
        task_store._validate_remote_test_receipts(store.record)
        self.assertIn('desk', comments[0])

    def test_incomplete_invalid_and_conflicting_pair_never_run(self):
        self.write('remote-test.json', machine('one'))
        self.write('places.json', {'places': [place('desk')]})
        with patch.object(remote_test, '_run_local') as run_local, \
                patch.object(remote_test, '_run_hosted') as run_hosted:
            for ack in (None, False, True):
                if ack is not None:
                    self.pair([place('desk')], ['desk'], local_risk_acknowledged=ack)
                with self.assertRaises(backend.SelfdevTestBackendError):
                    backend.read_setting()
                result = self.attempt()
                self.assertEqual(result['code'], backend.SELFDEV_TEST_BACKEND_INVALID)
                self.assertNotIn('one.example', json.dumps(result))
            run_local.assert_not_called()
            run_hosted.assert_not_called()
            self.transport.assert_not_called()
