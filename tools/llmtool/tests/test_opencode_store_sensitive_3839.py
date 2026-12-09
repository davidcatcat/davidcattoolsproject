"""#3839: an OpenCode result the store refuses as sensitive is recorded like Claude's.

Every case drives the real run_task_opencode_delegate path against a real
TaskStore in a temporary directory, with the OpenCode provider, Git/D6 seams
and skill ledger faked in memory.

Test data rule (Owner #763 A): no value here looks like a credential. The diff
is plain code. The store's output check and the rule-and-line locator are
injected (mocked) to report one hit, and the plain marker word in the added
line stands for the refused text; the tests check that it is stored nowhere.
"""

import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from argparse import Namespace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import high_debug
from llmtool import skill_manifest
from llmtool import task_completion
from llmtool import task_store as task_store_module
from llmtool import task_submission_cli as submission_cli
from llmtool.errors import LLMToolError
from llmtool.opencode_direct_developer import DirectResult
from llmtool.task_store import TaskStore, new_id
from llmtool.task_verification import AcceptanceCriterion, CriterionKind, TaskContract

try:
    import review_trust_fixture
    import worker_policy_fixture
    from test_claude_route_wiring import _CardGit
except ImportError:
    from tests import review_trust_fixture
    from tests import worker_policy_fixture
    from tests.test_claude_route_wiring import _CardGit


def setUpModule():
    review_trust_fixture.start_module()
    worker_policy_fixture.start_module()


def tearDownModule():
    worker_policy_fixture.stop_module()
    review_trust_fixture.stop_module()


_MAIN_PIN = '9' * 40
_CARDS = {
    skill_manifest.COMMON_CORE_CARD_PATH: 'Common core rules.\n',
    skill_manifest.DEVELOPER_CARD_PATH: 'Developer card rules.\n',
}
_TASK_ID = 'a' * 32
_RUN_ID = 'b' * 32
_PM_SESSION_ID = 'pm-' + 'c' * 32
_EXECUTOR_ID = 'executor-d6'
_HEAD = 'd' * 40
_MODEL = 'opencode/sample-model-free'
_SESSION = 'ses_Abc123'
_ACCEPTANCE = ['focused change is present']

_MARK = 'lantern'
_DIFF = (
    'diff --git a/src.py b/src.py\n'
    '--- a/src.py\n'
    '+++ b/src.py\n'
    '@@ -1 +1 @@\n'
    '-before\n'
    '+colour = ' + _MARK + '\n'
)
_CLEAN_DIFF = (
    'diff --git a/src.py b/src.py\n'
    '--- a/src.py\n'
    '+++ b/src.py\n'
    '@@ -1 +1 @@\n'
    '-before\n'
    '+after\n'
)
# Output line 6 of _DIFF is its only added line.
_HIT_LINE = 6
_RULE = 'keyword_assign'
_REF = 'https://github.com/example/project/issues/3839#issuecomment-1'
_RECORD_KEYS = {'code', 'source', 'hits', 'omitted', 'bytes', 'recorded_at',
                'disposition', 'total', 'hits_sha256', 'source_sha256', 'd6',
                'refusal_id'}


class _InjectedFailure(LLMToolError):
    pass


def _now_utc():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _initial_task():
    contract = TaskContract(
        schema_version=1,
        task_id=_TASK_ID,
        contract_version=1,
        previous_digest=None,
        goal='Update the sample value.',
        authorized_scope=('src.py',),
        forbidden_scope=(),
        criteria=(AcceptanceCriterion(
            criterion_id='c1',
            kind=CriterionKind.ARTIFACT,
            description=_ACCEPTANCE[0],
        ),),
    )
    request = 'Update the sample value.'
    response = 'Route the change to OpenCode.'
    stamp = _now_utc()
    return {
        'schema_version': 2,
        'task_id': _TASK_ID,
        'run_id': _RUN_ID,
        'pm_session_id': _PM_SESSION_ID,
        'pm_provider_profile': 'claude',
        'pm_provider_type': 'claude-cli',
        'pm_model': None,
        'pm_route_binding': {'type': 'claude-cli', 'model': None, 'base_url': None},
        'backend_session_semantics': 'EPHEMERAL_SINGLE_CALL',
        'native_session_id': None,
        'state': 'PM_RESPONDED',
        'created_at': stamp,
        'updated_at': stamp,
        'task_contract': contract.to_dict(),
        'task_binding': contract.binding(_RUN_ID).to_dict(),
        'request': request,
        'request_sha256': hashlib.sha256(request.encode('utf-8')).hexdigest(),
        'response': response,
        'usage': None,
        'error_code': None,
        'developer': None,
        'pm_assignment': {
            'schema_version': 1,
            'route': 'opencode',
            'risk': 'LOW',
            'goal': 'Update the sample value.',
            'acceptance': list(_ACCEPTANCE),
        },
        'record_sha256': None,
    }


class OpenCodeStoreSensitiveTests(unittest.TestCase):
    def _run(self, *, diff=_DIFF, extra_patches=(), expect_error=None,
             text='', stderr_excerpt=None):
        temp = tempfile.TemporaryDirectory(prefix='llmtool-opencode-3839-')
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        store_root = base / 'store'
        d6_root = base / 'd6'
        d6_root.mkdir()
        store = TaskStore(store_root)
        store.create(_initial_task())

        registration = SimpleNamespace(
            task_id=_EXECUTOR_ID,
            root=str(d6_root),
            common_dir='/repo/.git',
            branch='task-branch',
            trusted_agent_id='opencode-developer',
            session_ref='session-ref',
            native_session_id=None,
            source_sha=_HEAD,
        )
        snapshot = SimpleNamespace(
            root=registration.root,
            common_dir=registration.common_dir,
            branch=registration.branch,
            head=_HEAD,
        )
        args = Namespace(
            task_id=_TASK_ID,
            provider='opencode',
            selection_source='PM',
            executor_task=_EXECUTOR_ID,
            read_path=['src.py'],
            write_path=['src.py'],
            acceptance=list(_ACCEPTANCE),
            egress_basis='Synthetic test context.',
            context_stdin=False,
            timeout=None,
            repair_packet=None,
        )
        result = DirectResult(
            0, _SESSION, text, None, 'UNKNOWN', 'a' * 64, 32,
            'CONFIRMED', 'opencode v2.0.32', 10, 1, 'b' * 64,
            stderr_excerpt=stderr_excerpt,
        )

        def provider_run(**kwargs):
            kwargs['spawn_authorization']()
            kwargs['launch_callback'](12345, _now_utc(), 12345)
            return result

        stdout = io.StringIO()
        stderr = io.StringIO()
        git = _CardGit(_CARDS)
        patches = [
            patch.object(submission_cli, '_opencode_developer_profile',
                         return_value=(_MODEL, 12)),
            patch.object(submission_cli.task_completion, 'bind_executor_task',
                         return_value=(registration, snapshot)),
            patch.object(submission_cli, '_bootstrap_registered_d6'),
            patch.object(submission_cli, '_refresh_d6_binding_after_bootstrap',
                         return_value=registration),
            patch.object(submission_cli.task_completion, 'collect_git_snapshot',
                         return_value=snapshot),
            patch.object(submission_cli.task_completion, '_worktree_diff',
                         return_value=(['src.py'], diff.encode('utf-8'))),
            patch.object(submission_cli, '_revision_sources',
                         return_value={'src.py': 'before\n'}),
            patch.object(submission_cli, '_assignment_paths',
                         return_value=(['src.py'], ['src.py'])),
            patch.object(submission_cli, '_bind_direct_native_session',
                         return_value=False),
            patch.object(submission_cli, 'run_task_direct_result_event',
                         return_value=0),
            patch.object(submission_cli.opencode_direct_developer, 'run',
                         side_effect=provider_run),
            patch.object(submission_cli.skill_manifest, '_run_git', git),
            patch.object(submission_cli.source_freshness, '_fetch_origin_main',
                         return_value=True),
            patch.object(submission_cli.task_completion, 'ensure_main_commit'),
            patch.object(submission_cli.skill_ledger, 'pin_dispatch',
                         return_value=_MAIN_PIN),
            patch.object(submission_cli.skill_ledger, 'record_card_delivery',
                         return_value='receipt'),
            *extra_patches,
        ]
        status = None
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            if expect_error is not None:
                with self.assertRaises(expect_error):
                    submission_cli.run_task_opencode_delegate(
                        args, store=store, d6_binding=(registration, snapshot))
            else:
                status = submission_cli.run_task_opencode_delegate(
                    args, store=store, d6_binding=(registration, snapshot))
        return status, store, stdout.getvalue(), stderr.getvalue()

    def _refused_run(self, *, extra_patches=(), expect_error=None):
        """One real run whose diff the store's output check refuses."""
        real = task_store_module._emitted_sensitive

        def screen(text):
            return _MARK in text or real(text)

        return self._run(
            diff=_DIFF,
            extra_patches=(
                patch.object(task_store_module, '_emitted_sensitive', side_effect=screen),
                patch.object(high_debug, '_screen_hits', return_value=[(_RULE, 1)]),
                *extra_patches,
            ),
            expect_error=expect_error,
        )

    def _record(self, store):
        path = high_debug._screen_location(_TASK_ID, 'developer-output', store.root)
        raw = path.read_text(encoding='utf-8')
        return path, raw, json.loads(raw)

    def test_refused_diff_ends_like_the_claude_route(self):
        status, store, printed, _stderr = self._refused_run()
        self.assertEqual(status, 1)
        developer = store.get(_TASK_ID)['developer']
        self.assertEqual((developer['state'], developer['error_code']),
                         ('DEVELOPER_OUTPUT_REJECTED', 'DEVELOPER_OUTPUT_SENSITIVE'))
        self.assertEqual(developer['provider_type'], 'opencode-cli')
        self.assertEqual(developer['model'], _MODEL)
        self.assertEqual(developer['execution']['status'], 'SUCCEEDED')
        self.assertIsNone(developer['artifact'])
        self.assertIsNone(developer['artifact_sha256'])
        view = json.loads(printed.strip().splitlines()[-1])
        self.assertEqual((view['developer']['state'], view['developer']['error_code']),
                         ('DEVELOPER_OUTPUT_REJECTED', 'DEVELOPER_OUTPUT_SENSITIVE'))

        _path, _raw, record = self._record(store)
        self.assertEqual(set(record), _RECORD_KEYS)
        self.assertEqual((record['code'], record['source']),
                         ('DEVELOPER_OUTPUT_SENSITIVE', 'DEVELOPER_OUTPUT'))
        self.assertEqual(record['hits'], [[_RULE, _HIT_LINE]])
        self.assertEqual((record['total'], record['omitted']), (1, 0))
        self.assertEqual(record['d6'], _EXECUTOR_ID)
        self.assertEqual(record['source_sha256'],
                         hashlib.sha256(_DIFF.encode('utf-8')).hexdigest())
        self.assertIsNone(record['disposition'])

    def test_refused_text_is_stored_nowhere(self):
        status, store, printed, stderr = self._refused_run()
        self.assertEqual(status, 1)
        self.assertFalse((Path(store.root) / 'rejected-developer-output').exists())
        record = store.get(_TASK_ID)
        self.assertNotIn('rejected_output_capture', record['developer'])
        shown = [json.dumps(record), printed, stderr]
        base = Path(store.root).parent
        files = [path for path in base.rglob('*')
                 if path.is_file() and 'd6' not in path.relative_to(base).parts[:1]]
        self.assertTrue(files)
        for path in files:
            shown.append(path.read_bytes().decode('utf-8', 'replace'))
        for text in shown:
            self.assertNotIn(_MARK, text)
            self.assertNotIn('colour', text)

    def test_sensitive_refusal_drops_provider_reply_and_stderr(self):
        # #3839: the OpenCode result path keeps no provider text on a sensitive
        # refusal, and none reaches the printed view or a diagnostic capture.
        real = task_store_module._emitted_sensitive

        def screen(text):
            return _MARK in text or real(text)

        reply = 'Developer reply ' + _MARK
        stderr = 'Developer stderr ' + _MARK
        status, store, printed, captured_stderr = self._run(
            diff=_DIFF, text=reply, stderr_excerpt=stderr,
            extra_patches=(
                patch.object(task_store_module, '_emitted_sensitive', side_effect=screen),
                patch.object(high_debug, '_screen_hits', return_value=[(_RULE, 1)]),
            ))
        self.assertEqual(status, 1)
        developer = store.get(_TASK_ID)['developer']
        self.assertEqual((developer['state'], developer['error_code']),
                         ('DEVELOPER_OUTPUT_REJECTED', 'DEVELOPER_OUTPUT_SENSITIVE'))
        for name in ('reported', 'stderr_excerpt'):
            self.assertNotIn(name, developer)
        shown = [json.dumps(store.get(_TASK_ID)), printed, captured_stderr]
        base = Path(store.root).parent
        files = [path for path in base.rglob('*')
                 if path.is_file() and 'd6' not in path.relative_to(base).parts[:1]]
        for path in files:
            shown.append(path.read_bytes().decode('utf-8', 'replace'))
        for value in shown:
            self.assertNotIn(_MARK, value)

    def test_new_assignment_is_refused_until_the_disposition_is_recorded(self):
        _status, store, _printed, _stderr = self._refused_run()
        args = Namespace(task_id=new_id(), executor_task=_EXECUTOR_ID)
        with self.assertRaises(LLMToolError) as raised:
            submission_cli._check_delegate_repair_cap(args, store)
        self.assertEqual(
            str(raised.exception),
            'DELEGATE_SCREEN_DISPOSITION_REQUIRED: Task ' + _TASK_ID +
            ' family=developer-output rules=' + _RULE + ' lines=' + str(_HIT_LINE))
        with self.assertRaises(LLMToolError):
            submission_cli._check_developer_screen_disposition(
                store, _TASK_ID, store.get(_TASK_ID)['developer'])

        high_debug.record_screen_disposition(
            _TASK_ID, 'developer-output', [(_RULE, _HIT_LINE)],
            'FALSE_POSITIVE', _REF, root=store.root)
        self.assertIsNone(submission_cli._check_developer_screen_disposition(
            store, _TASK_ID, store.get(_TASK_ID)['developer']))

    def test_unsaved_refusal_keeps_the_prior_record(self):
        _status, store, _printed, _stderr = self._refused_run(
            extra_patches=(
                patch.object(submission_cli, '_persist_developer_output_rejection',
                             side_effect=_InjectedFailure('injected')),
            ),
            expect_error=_InjectedFailure,
        )
        developer = store.get(_TASK_ID)['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_DISPATCHING')
        self.assertIsNone(developer['error_code'])
        self.assertEqual(developer['execution']['status'], 'RUNNING')
        self.assertIsNone(developer['artifact'])

    def test_store_refusal_for_another_reason_is_unchanged(self):
        for code in ('TASK_STORE_INVALID', None):
            with self.subTest(code=code):
                real_compare = TaskStore.compare_and_update

                def fail_final_write(store_self, task_id, *, expected, **updates):
                    dev = updates.get('developer')
                    if type(dev) is dict and dev.get('state') == 'DEVELOPER_RESPONDED':
                        err = _InjectedFailure('injected store error')
                        if code is not None:
                            err.task_store_error_code = code
                        raise err
                    return real_compare(store_self, task_id, expected=expected, **updates)

                _status, store, _printed, _stderr = self._run(
                    diff=_CLEAN_DIFF,
                    extra_patches=(
                        patch.object(TaskStore, 'compare_and_update', autospec=True,
                                     side_effect=fail_final_write),
                    ),
                    expect_error=_InjectedFailure,
                )
                developer = store.get(_TASK_ID)['developer']
                self.assertEqual(developer['state'], 'DEVELOPER_DISPATCHING')
                self.assertIsNone(developer['error_code'])
                self.assertEqual(developer['execution']['status'], 'RUNNING')
                self.assertIsNone(developer['artifact'])
                path = high_debug._screen_location(_TASK_ID, 'developer-output', store.root)
                self.assertFalse(path.exists())

    def test_accepted_result_is_recorded_as_before(self):
        real = task_store_module._emitted_sensitive
        status, store, _printed, _stderr = self._run(
            diff=_CLEAN_DIFF,
            extra_patches=(
                patch.object(task_store_module, '_emitted_sensitive',
                             side_effect=lambda text: _MARK in text or real(text)),
            ),
        )
        self.assertEqual(status, 0)
        developer = store.get(_TASK_ID)['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertIsNone(developer['error_code'])
        self.assertEqual(developer['artifact'], _CLEAN_DIFF)
        path = high_debug._screen_location(_TASK_ID, 'developer-output', store.root)
        self.assertFalse(path.exists())


if __name__ == '__main__':
    unittest.main()
