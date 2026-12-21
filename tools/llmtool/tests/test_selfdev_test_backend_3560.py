"""Issue #3560 slice S1: explicit self-development test backend selection.

#4203: outside the settings converter the exact-head test place comes from the
deployment setting (or the default place), never from the old test backend
file. ``write_place_setting`` writes the deployment setting the tests use; the
old file's own validation is tested through the converter's legacy reader.
"""

import contextlib
import copy
import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import active_pm_inbox
from llmtool import merge_train_store
from llmtool import remote_test
from llmtool import selfdev_test_backend
from llmtool import settings_migration
from llmtool import task_advance
from llmtool import task_submission_cli
from llmtool.task_store import _json_bytes, external_action_refusal


TASK = '1' * 32
RUN = '2' * 32
HEAD = 'a' * 40
MAIN_SHA = 'e' * 40
PR_NUMBER = 17
REF = f'refs/pull/{PR_NUMBER}/head'
EXECUTOR_TASK = 'executor-1'


OLD_FILE_NAME = 'selfdev-test-backend.json'
# #4203: the hosted place write_place_setting names, as the converter does.
HOSTED_PLACE = 'suite'


def _write_owned_json(path, data):
    path.write_text(json.dumps(data), encoding='utf-8')
    path.chmod(0o600)


def write_place_setting(directory, backend):
    """#4203: choose the exact-head place in the deployment setting in directory.

    ``github-hosted`` writes the hosted workflow place and ``local`` the local
    place with its acknowledgement, as the settings converter writes them. EC2
    is the default place, so ``ec2`` writes nothing. Returns the path of the
    old file in directory, which is never written: tests patch it in as
    ``default_config_path`` so the deployment setting is read from directory.
    """
    root = Path(directory)
    if backend == selfdev_test_backend.BACKEND_CI:
        places = [{'id': HOSTED_PLACE, 'kind': 'ci', 'workflow': settings_migration.WORKFLOW}]
        tests = {'exact_head': [HOSTED_PLACE]}
    elif backend == selfdev_test_backend.BACKEND_LOCAL:
        places = [{'id': 'local', 'kind': 'local', 'capacity': 1,
                   'routes': {'claude': settings_migration.UNAVAILABLE}}]
        tests = {'exact_head': ['local'], 'local_risk_acknowledged': True}
    elif backend == selfdev_test_backend.BACKEND_SSH:
        return root / OLD_FILE_NAME
    else:
        raise ValueError(backend)
    _write_owned_json(root / 'places.json', {'places': places})
    _write_owned_json(root / 'deployment.json', {'roles': {}, 'tests': tests})
    return root / OLD_FILE_NAME


def _base_record(**changes):
    record = {
        'task_id': TASK,
        'run_id': RUN,
        'pm_session_id': 'pm-' + '3' * 32,
        'record_sha256': 'f' * 64,
        'developer': {
            'state': 'DEVELOPER_RESPONDED',
            'read_paths': ['tools/llmtool/tests/test_selfdev_test_backend_3560.py'],
            'write_paths': [],
        },
        'completion': {
            'executor_task_id': EXECUTOR_TASK,
            'state': 'WAITING_REVIEW',
            'evidence': {
                'common_dir': '/repo/.git',
                'result': {'result_head': HEAD},
            },
        },
        'review_dispatch_claim': [],
        'review_repair_claims': [],
        'completion_events': [],
        'remote_test_receipts': [],
        'remote_test_outcomes': [],
        'published_pr': {'pr': PR_NUMBER, 'head_sha': HEAD},
    }
    record.update(changes)
    return record


def _d6():
    return {
        'root': '/repo/task',
        'task_id': EXECUTOR_TASK,
        'result_head': HEAD,
        'recorded_result_head': HEAD,
        'registered_result_head': HEAD,
        'dirty': False,
    }


def _github():
    runs = [{'id': 1, 'head_sha': HEAD, 'name': 'check (Linux 3.14)',
             'status': 'completed', 'conclusion': 'success'}]
    pr = {
        'number': PR_NUMBER,
        'head': {'sha': HEAD},
        'state': 'open',
        'merged': False,
        'mergeable': True,
        'labels': [],
    }

    def get(path):
        if path == 'branches/main':
            return {'commit': {'sha': MAIN_SHA}}
        if path.startswith('compare/'):
            return {'status': 'ahead'}
        if path.startswith('commits/'):
            return {'total_count': len(runs), 'check_runs': copy.deepcopy(runs)}
        if path.endswith('/files?per_page=100'):
            return [{'filename': 'tools/llmtool/llmtool/selfdev_test_backend.py'}]
        if path.startswith('issues/'):
            return []
        if path == f'pulls/{PR_NUMBER}':
            return copy.deepcopy(pr)
        return []

    return get


class _FakeStore:
    def __init__(self, record):
        self.record = copy.deepcopy(record)

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise KeyError(task_id)
        return self.record

    def task_ids(self):
        return [self.record['task_id']]

    def advance_lease(self, _task_id):
        return contextlib.nullcontext()

    def check_external_action(self, _task_id):
        code = external_action_refusal(self.record)
        if code is not None:
            error = RuntimeError(code)
            error.task_store_error_code = code
            raise error

    def record_published_pr(self, _task_id, pr, head_sha):
        self.record['published_pr'] = {'pr': pr, 'head_sha': head_sha}
        return self.record['published_pr']

    def append_remote_test_receipt(self, _task_id, receipt):
        self.record['remote_test_receipts'].append(receipt)
        return receipt

    def append_remote_test_outcome(self, _task_id, outcome):
        counter = len(self.record['remote_test_outcomes'])
        self.record['remote_test_outcomes'].append(outcome)
        return {'outcome': outcome, 'counter': counter, 'created': True}

    def record_completion_event(self, task_id, **event):
        saved = dict(event, task_id=task_id, pm_session_id=self.record['pm_session_id'],
                     state='PENDING')
        self.record['completion_events'].append(saved)
        return {'event': saved, 'created': True}


def _run_advance(store, *, config_path):
    runner = lambda _root, _args: SimpleNamespace(returncode=0, stdout=b'')
    with patch.object(selfdev_test_backend, 'default_config_path', return_value=config_path), \
         patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
         patch.object(task_advance, '_review_outcomes', return_value=[]), \
         patch.object(merge_train_store, 'find_by_pr', return_value=None), \
         patch.object(active_pm_inbox, 'ack', return_value={'acknowledged_now': True}), \
         redirect_stdout(io.StringIO()):
        return task_advance.advance(
            task_id=TASK,
            store=store,
            pr_number=PR_NUMBER,
            cwd='/repo/task',
            github_get=_github(),
            publish_git_runner=runner,
            publish_gh_runner=runner,
            merge_gh_runner=runner,
        )


class SelfdevTestBackendValidationTests(unittest.TestCase):
    def test_absent_config_file_defaults_to_ec2(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_file = Path(tmp) / 'selfdev-test-backend.json'
            backend = selfdev_test_backend.read_backend(missing_file)
            self.assertEqual(backend, selfdev_test_backend.BACKEND_SSH)
            self.assertFalse(selfdev_test_backend.is_hosted_backend(backend))
            setting = selfdev_test_backend.read_setting(missing_file)
            self.assertEqual(setting, {'backend': selfdev_test_backend.BACKEND_SSH})

    def test_valid_backends_are_accepted(self):
        # #4203: the old file's own validation, through the converter's reader.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'selfdev-test-backend.json'
            for value, expected_hosted in (
                (selfdev_test_backend.BACKEND_SSH, False),
                (selfdev_test_backend.BACKEND_CI, True),
            ):
                with self.subTest(backend=value):
                    path.write_text(json.dumps({'backend': value}), encoding='utf-8')
                    setting = selfdev_test_backend.read_legacy_setting(path)
                    got = setting['backend']
                    self.assertEqual(got, value)
                    self.assertIs(selfdev_test_backend.is_hosted_backend(got), expected_hosted)
                    self.assertEqual(setting, {'backend': value})

    def test_setting_has_no_busy_limit_value(self):
        # Issue #3657: the busy limit is gone from the setting and the module.
        self.assertFalse(hasattr(selfdev_test_backend, 'DEFAULT_EC2_BUSY_LIMIT'))
        self.assertNotIn('DEFAULT_EC2_BUSY_LIMIT', selfdev_test_backend.__all__)
        self.assertFalse(hasattr(task_advance, 'REMOTE_TEST_BUSY_LIMIT'))
        self.assertFalse(hasattr(task_advance, '_remote_test_busy_count'))
        self.assertFalse(hasattr(task_advance, '_remote_test_busy_stop_result'))

    def test_old_backend_names_are_gone(self):
        # #4203 piece N2: names only; the values stay as on main.
        self.assertEqual(selfdev_test_backend.BACKEND_SSH, 'ec2')
        self.assertEqual(selfdev_test_backend.BACKEND_CI, 'github-hosted')
        for name in ('BACKEND_EC2', 'BACKEND_GITHUB_HOSTED'):
            self.assertNotIn(name, selfdev_test_backend.__all__)
            self.assertFalse(hasattr(selfdev_test_backend, name))

    def test_former_busy_limit_key_is_accepted_and_has_no_effect(self):
        # Issue #3657: a file written before still carries "ec2_busy_limit".
        # It is accepted with any value, never returned, and the selected
        # backend in the same file is honoured.
        values = (1, 5, 0, -1, None, '3', 2.5, True, [3], {'n': 3})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'selfdev-test-backend.json'
            for backend in (selfdev_test_backend.BACKEND_SSH,
                            selfdev_test_backend.BACKEND_CI):
                for value in values:
                    with self.subTest(backend=backend, value=value):
                        path.write_text(
                            json.dumps({'backend': backend, 'ec2_busy_limit': value}),
                            encoding='utf-8')
                        # #4203: read through the converter's legacy reader.
                        self.assertEqual(selfdev_test_backend.read_legacy_setting(path),
                                         {'backend': backend})

    def test_former_busy_limit_key_file_honours_backend_in_advance(self):
        # Issue #3657: advance runs the selected backend. #4203: the old file
        # (and its former busy key) is read only by the converter, so the
        # place is chosen in the deployment setting or is the default.
        captured = []

        def fake_run(args, *, store):
            captured.append(bool(getattr(args, 'hosted', False)))
            return {'result': 'PASS', 'code': 0}

        for backend, expected_hosted in (('ec2', False), ('github-hosted', True)):
            with self.subTest(backend=backend), tempfile.TemporaryDirectory() as tmp:
                path = write_place_setting(tmp, backend)
                captured.clear()
                store = _FakeStore(_base_record())
                with patch.object(task_submission_cli, 'run_task_remote_test',
                                  side_effect=fake_run):
                    result = _run_advance(store, config_path=path)
                self.assertEqual(result['step'], 'RUN_REMOTE_TEST')
                self.assertEqual(captured, [expected_hosted])

    def test_invalid_inputs_refuse_with_fixed_code_and_start_no_test(self):
        oversized = '{"backend":"' + ('a' * (selfdev_test_backend.MAX_CONFIG_BYTES + 64)) + '"}'
        cases = [
            ('missing_key', '{}'),
            ('null_value', '{"backend": null}'),
            ('wrong_type_int', '{"backend": 123}'),
            ('wrong_type_list', '{"backend": ["ec2"]}'),
            ('wrong_type_top_array', '["ec2"]'),
            # Issue #3560 slice S2 (R5): "local" is now a known backend, but
            # without the local-risk acknowledgement it still refuses.
            ('local_without_acknowledgement', '{"backend": "local"}'),
            ('unknown_value', '{"backend": "remote"}'),
            ('unknown_case', '{"backend": "EC2"}'),
            ('boolean_true', '{"backend": true}'),
            ('boolean_false', '{"backend": false}'),
            ('malformed_json', '{not-json'),
            ('duplicate_key', '{"backend": "ec2", "backend": "ec2"}'),
            ('nan_constant', '{"backend": NaN}'),
            ('extra_key', '{"backend": "ec2", "extra": 1}'),
            ('oversized_input', oversized),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            for name, raw_text in cases:
                with self.subTest(case=name):
                    path = Path(tmp) / f'{name}.json'
                    path.write_text(raw_text, encoding='utf-8')
                    # #4203: the old file's own validation, through the
                    # converter's legacy reader.
                    with self.assertRaises(selfdev_test_backend.SelfdevTestBackendError) as ctx:
                        selfdev_test_backend.read_legacy_setting(path)
                    self.assertEqual(
                        ctx.exception.code,
                        selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID,
                    )

                    # #4203: advance reads the deployment setting; the same
                    # text there is an invalid setting too.
                    setting_dir = Path(tmp) / name
                    setting_dir.mkdir()
                    (setting_dir / 'deployment.json').write_text(raw_text, encoding='utf-8')
                    path = setting_dir / OLD_FILE_NAME
                    store = _FakeStore(_base_record())
                    with patch.object(
                        task_submission_cli,
                        'run_task_remote_test',
                        side_effect=AssertionError('no test may start on invalid setting'),
                    ):
                        result = _run_advance(store, config_path=path)

                    self.assertEqual(result['step'], 'REFUSED')
                    self.assertEqual(
                        result['codes'],
                        [selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID],
                    )
                    self.assertEqual(store.record['remote_test_outcomes'], [])
                    self.assertEqual(store.record['remote_test_receipts'], [])

    def test_non_regular_or_unowned_file_refuses_with_fixed_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / 'target.json'
            target.write_text('{"backend": "ec2"}', encoding='utf-8')
            symlink_path = root / 'symlink.json'
            symlink_path.symlink_to(target)
            # #4203: the old file's own checks, through the converter's reader.
            with self.assertRaises(selfdev_test_backend.SelfdevTestBackendError) as ctx:
                selfdev_test_backend.read_legacy_setting(symlink_path)
            self.assertEqual(ctx.exception.code, selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID)

            dir_path = root / 'dir.json'
            dir_path.mkdir()
            with self.assertRaises(selfdev_test_backend.SelfdevTestBackendError) as ctx:
                selfdev_test_backend.read_legacy_setting(dir_path)
            self.assertEqual(ctx.exception.code, selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID)

            fake_stat = SimpleNamespace(
                st_mode=0o100600,
                st_uid=os.getuid() + 1,
                st_size=18,
            )
            with patch.object(Path, 'lstat', return_value=fake_stat):
                with self.assertRaises(selfdev_test_backend.SelfdevTestBackendError) as ctx:
                    selfdev_test_backend.read_legacy_setting(target)
                self.assertEqual(
                    ctx.exception.code,
                    selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID,
                )


class OldFileRetiredTests(unittest.TestCase):
    """#4203: without a deployment choice the old file never chooses the place."""

    def _old_file_shapes(self, root):
        """The old file present in several shapes, each next to no deployment setting."""
        shapes = {}
        for name, text in (('ec2', '{"backend": "ec2"}'),
                           ('hosted', '{"backend": "github-hosted"}'),
                           ('local', '{"backend": "local", "local_risk_acknowledged": true}'),
                           ('invalid', '{not-json')):
                (root / name).mkdir()
                path = root / name / OLD_FILE_NAME
                path.write_text(text, encoding='utf-8')
                shapes[name] = path
        (root / 'directory').mkdir()
        shapes['directory'] = root / 'directory' / OLD_FILE_NAME
        shapes['directory'].mkdir()
        (root / 'dangling').mkdir()
        shapes['dangling'] = root / 'dangling' / OLD_FILE_NAME
        shapes['dangling'].symlink_to(root / 'dangling' / 'missing.json')
        return shapes

    def test_absent_old_file_uses_the_default_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / OLD_FILE_NAME
            self.assertEqual(selfdev_test_backend.read_unpaired_setting(path),
                             {'backend': selfdev_test_backend.DEFAULT_BACKEND})
            self.assertEqual(selfdev_test_backend.read_setting(path),
                             {'backend': selfdev_test_backend.DEFAULT_BACKEND})

    def test_present_old_file_in_any_shape_refuses_the_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            for shape, path in self._old_file_shapes(Path(tmp)).items():
                with self.subTest(shape=shape):
                    for read in (selfdev_test_backend.read_setting,
                                 selfdev_test_backend.read_backend,
                                 selfdev_test_backend.read_unpaired_setting):
                        with self.assertRaises(
                                selfdev_test_backend.SelfdevTestBackendFileRetired) as ctx:
                            read(path)
                        self.assertEqual(
                            ctx.exception.code,
                            selfdev_test_backend.SELFDEV_TEST_BACKEND_FILE_RETIRED)

    def test_message_names_the_new_files_and_the_guide_without_converter(self):
        message = selfdev_test_backend.SelfdevTestBackendFileRetired().message
        self.assertIn('deployment.json tests.exact_head', message)
        self.assertIn('places.json', message)
        self.assertIn('docs/guides/settings-pair-move-procedure.md', message)
        self.assertNotIn('converter', message.lower())
        self.assertNotIn('settings_migration', message)
        self.assertNotIn(OLD_FILE_NAME, message)

    def test_present_old_file_stops_advance_at_the_test_step_and_runs_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            for shape, path in self._old_file_shapes(Path(tmp)).items():
                with self.subTest(shape=shape):
                    store = _FakeStore(_base_record())
                    with patch.object(
                        task_submission_cli,
                        'run_task_remote_test',
                        side_effect=AssertionError('no test may start with the old file'),
                    ), patch.object(task_advance, 'decide', return_value='RUN_REMOTE_TEST'):
                        result = _run_advance(store, config_path=path)
                    self.assertEqual(result['step'], 'REFUSED')
                    self.assertEqual(
                        result['codes'],
                        [selfdev_test_backend.SELFDEV_TEST_BACKEND_FILE_RETIRED])
                    self.assertEqual(result['result'], {
                        'message': selfdev_test_backend.RETIRED_FILE_MESSAGE})
                    self.assertEqual(store.record['remote_test_outcomes'], [])
                    self.assertEqual(store.record['remote_test_receipts'], [])

    def test_hosted_switch_instruction_names_the_deployment_setting(self):
        with tempfile.TemporaryDirectory() as tmp:
            for config_path in (None, Path(tmp) / OLD_FILE_NAME):
                with self.subTest(config_path=config_path):
                    with patch.object(selfdev_test_backend, 'default_config_path',
                                      return_value=Path(tmp) / OLD_FILE_NAME):
                        text = selfdev_test_backend.switch_to_hosted_instruction(config_path)
                    self.assertIn('deployment.json tests.exact_head', text)
                    self.assertNotIn(OLD_FILE_NAME, text)
                    self.assertNotIn(tmp, text)

    def test_ssh_switch_instruction_always_names_the_deployment_setting(self):
        expected = ('Select an SSH place first in deployment.json tests.exact_head '
                    'and run task advance again.')
        with tempfile.TemporaryDirectory() as tmp:
            for paired in (False, True):
                with self.subTest(paired=paired):
                    directory = Path(tmp) / ('paired' if paired else 'unpaired')
                    directory.mkdir()
                    if paired:
                        config_path = write_place_setting(directory, 'github-hosted')
                    else:
                        config_path = directory / OLD_FILE_NAME
                    text = selfdev_test_backend.switch_to_ssh_instruction(config_path)
                    self.assertEqual(text, expected)
                    self.assertIn('deployment.json tests.exact_head', text)
                    self.assertNotIn(OLD_FILE_NAME, text)
        self.assertFalse(hasattr(selfdev_test_backend, 'switch_to_ec2_instruction'))

    def test_pair_validation_still_reads_the_old_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / OLD_FILE_NAME
            path.write_text('{"backend": "github-hosted"}', encoding='utf-8')
            pair = settings_migration._legacy(root, preview=True)
            _write_owned_json(root / 'places.json', pair.files['places.json'])
            _write_owned_json(root / 'deployment.json', pair.files['deployment.json'])
            with patch.object(selfdev_test_backend, 'read_legacy_setting',
                              wraps=selfdev_test_backend.read_legacy_setting) as legacy:
                view = settings_migration.read_new_settings(root)
            legacy.assert_called_once_with(path)
            self.assertEqual(view.setting.tests.exact_head, ('suite',))


class TaskAdvanceBackendSelectionTests(unittest.TestCase):
    def test_advance_routes_default_ec2_and_hosted_with_same_head_ref_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            absent_path = Path(tmp) / 'absent.json'
            # #4203: EC2 is the default place; hosted is chosen in the
            # deployment setting.
            (Path(tmp) / 'ec2').mkdir()
            (Path(tmp) / 'hosted').mkdir()
            ec2_path = write_place_setting(Path(tmp) / 'ec2', 'ec2')
            hosted_path = write_place_setting(Path(tmp) / 'hosted', 'github-hosted')

            captured_calls = []

            def fake_run_task_remote_test(args, *, store):
                captured_calls.append({
                    'task_id': args.task_id,
                    'executor_task': args.executor_task,
                    'sha': args.sha,
                    'ref': args.ref,
                    'pr': args.pr,
                    'hosted': bool(getattr(args, 'hosted', False)),
                })
                return {'result': 'PASS', 'code': 0}

            for label, cfg_path, expected_hosted in (
                ('default_absent', absent_path, False),
                ('explicit_ec2', ec2_path, False),
                ('github_hosted', hosted_path, True),
            ):
                with self.subTest(mode=label):
                    captured_calls.clear()
                    store = _FakeStore(_base_record())
                    with patch.object(
                        task_submission_cli,
                        'run_task_remote_test',
                        side_effect=fake_run_task_remote_test,
                    ):
                        result = _run_advance(store, config_path=cfg_path)

                    self.assertEqual(result['step'], 'RUN_REMOTE_TEST')
                    self.assertEqual(len(captured_calls), 1)
                    self.assertEqual(
                        captured_calls[0],
                        {
                            'task_id': TASK,
                            'executor_task': EXECUTOR_TASK,
                            'sha': HEAD,
                            'ref': REF,
                            'pr': PR_NUMBER,
                            'hosted': expected_hosted,
                        },
                    )

    def test_advance_hosted_setting_reaches_hosted_runner_and_records_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            hosted_path = write_place_setting(tmp, 'github-hosted')

            store = _FakeStore(_base_record())
            hosted_calls = []

            def fake_run_hosted(hosted_store, task_id, _task, *, executor_task, sha, ref,
                                modules, **_kwargs):
                hosted_calls.append((task_id, executor_task, sha, ref, modules))
                receipt = {
                    'result': 'PASS',
                    'exit_code': 0,
                    'source_sha': sha,
                    'tree': 'c' * 40,
                    'fetch_head': sha,
                    'modules': list(modules),
                    'identity': {'uid': 1001},
                    'started_at': '2026-12-05T00:00:00Z',
                    'ended_at': '2026-12-05T00:00:01Z',
                    'elapsed_s': 1.0,
                    'ran_total': 1,
                    'final': ['OK'],
                    'failures': [],
                    'log_bytes': 0,
                    'log_sha256': 'd' * 64,
                    'remote_log_path': None,
                    'task_id': task_id,
                    'run_id': RUN,
                    'executor_task': executor_task,
                    'actions': {'run_id': 99},
                }
                receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
                hosted_store.append_remote_test_receipt(task_id, receipt)
                return receipt

            with patch.object(remote_test, 'read_d6_registration',
                              return_value=SimpleNamespace(result_sha=HEAD)), \
                 patch.object(remote_test, '_github_get',
                              return_value={'number': PR_NUMBER, 'head': {'sha': HEAD}}), \
                 patch.object(remote_test, '_config',
                              side_effect=AssertionError('EC2 _config must not be called')), \
                 patch.object(remote_test, '_run_hosted', side_effect=fake_run_hosted):
                result = _run_advance(store, config_path=hosted_path)

            self.assertEqual(result['step'], 'RUN_REMOTE_TEST')
            self.assertEqual(len(hosted_calls), 1)
            self.assertEqual(
                hosted_calls[0][:4],
                (TASK, EXECUTOR_TASK, HEAD, REF),
            )
            self.assertEqual(len(store.record['remote_test_receipts']), 1)
            self.assertEqual(
                task_advance.decide(store.record, _d6(), {'number': PR_NUMBER, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False}, {}),
                'DISPATCH_REVIEW',
            )


if __name__ == '__main__':
    unittest.main()
