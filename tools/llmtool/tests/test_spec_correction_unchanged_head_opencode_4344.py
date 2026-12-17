"""#4344 piece 3: the OpenCode route carries a spec correction's result.

An established spec correction original on the OpenCode route whose run changes
nothing, on a worktree whose head holds the lineage's committed result, records
that result as carried (the carried_result NO_RUN_CHANGES record of the Claude,
AGY and gw-agent routes), with OpenCode's own success status (SUCCEEDED). The
dispatch gate admits the write, and the result event and advance go on to tests
and review instead of refusing CONTINUATION_RESULT_EMPTY.

What stays as on main is pinned too: a repair Task that changes nothing, an
unchanged run with no reply, a second carried result on the same line (beyond
the gate's limit), and a store refusal of the carried result as sensitive,
which stops the run as it stops for an ordinary result.

Every delegate case drives the real run_task_opencode_delegate against a real
TaskStore in a temporary directory; the provider run is a stand-in returning a
DirectResult, and the Git/D6 seams are faked in memory.

Test data rule (Owner #763 A): no value here looks like a credential. The
sensitive refusal is injected (the store's output check is mocked to refuse a
plain marker word), and the tests check the word is stored nowhere.
"""

import contextlib
import dataclasses
import hashlib
import io
import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from llmtool import high_debug
from llmtool import repair_policy
from llmtool import task_store as task_store_module
from llmtool import task_submission_cli as cli
from llmtool import worker_dispatch as wd
from llmtool.opencode_direct_developer import DirectResult
from llmtool.task_store import TaskStore

import test_opencode_store_sensitive_3839 as oc
import test_spec_correction_unchanged_head_4344 as piece1

HEAD = oc._HEAD          # the launch head: the D6 head holding the committed result
BASE = '1' * 40          # the D6 base
PREDECESSOR = '4' * 32
REPLY = 'No change is needed; the code meets the corrected acceptance.'
DIFF = 'diff --git a/src.py b/src.py\n--- a/src.py\n+++ b/src.py\n@@ -1 +1 @@\n-before\n+after\n'
MARK = 'lantern'
MARK_DIFF = DIFF.replace('+after', '+colour = ' + MARK)
SUCCESS = 'SUCCEEDED'


def setUpModule():
    oc.setUpModule()
    piece1.setUpModule()


def tearDownModule():
    piece1.tearDownModule()
    oc.tearDownModule()


@dataclasses.dataclass(frozen=True)
class _Registration:
    task_id: str
    root: str
    common_dir: str = '/repo/.git'
    branch: str = 'task-branch'
    source_sha: str = BASE
    result_sha: str = HEAD
    native_session_id: object = None
    trusted_agent_id: str = 'opencode-developer'
    session_ref: str = 'session-ref'


def _psc_response():
    return piece1._psc_response(developer_assignment={
        'route': 'opencode', 'risk': 'LOW', 'goal': 'Update the sample value.',
        'acceptance': list(oc._ACCEPTANCE)})


def _task():
    record = oc._initial_task()
    record.update(continues=PREDECESSOR, response=_psc_response())
    return record


# A review repair reference; the delegate writes it on the Task when it binds.
REPAIR_PACKET = {
    'task': PREDECESSOR, 'pr': 1, 'executor_task': oc._EXECUTOR_ID,
    'failed_head': HEAD, 'version': 1, 'verdict_comment_id': 2, 'findings_count': 1,
    'reviewer_text_excerpt_untrusted_data': 'One finding.'}


def _carry_entries(record):
    return [item for item in record.get('dispatch_audit', [])
            if item.get('action') == 'COMMITTED_RESULT_CARRY']


class OpenCodeDelegateCarryTests(unittest.TestCase):
    def _run(self, *, reply=REPLY, carries_max=1, extra_patches=(),
             committed_diff=DIFF, result_fields=None, repair_packet=None):
        temp = tempfile.TemporaryDirectory(prefix='llmtool-opencode-4344-')
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        (base / 'd6').mkdir()
        store = TaskStore(base / 'store')
        store.create(_task())
        registration = _Registration(task_id=oc._EXECUTOR_ID, root=str(base / 'd6'))
        snapshot = SimpleNamespace(root=registration.root, common_dir=registration.common_dir,
                                   branch=registration.branch, head=HEAD)
        args = Namespace(
            task_id=oc._TASK_ID, provider='opencode', selection_source='PM',
            executor_task=oc._EXECUTOR_ID, read_path=['src.py'], write_path=['src.py'],
            acceptance=list(oc._ACCEPTANCE), egress_basis='Synthetic test context.',
            context_stdin=False, timeout=None, repair_packet=repair_packet)
        result = DirectResult(0, oc._SESSION, reply, None, 'UNKNOWN', 'a' * 64, 32,
                              'CONFIRMED', 'opencode v2.0.32', 10, 1, 'b' * 64,
                              **(result_fields or {}))

        def provider_run(**kwargs):
            # The stand-in for the provider run: authorize, record the launch,
            # change nothing and return the run's result.
            kwargs['spawn_authorization']()
            kwargs['launch_callback'](12345, oc._now_utc(), 12345)
            return result

        bases = []

        def worktree_diff(_root, diff_base):
            bases.append(diff_base)
            if diff_base == HEAD:
                return [], b''
            return ['src.py'], committed_diff.encode('utf-8')

        git = oc._CardGit(oc._CARDS)
        carry_git = Mock(return_value='')
        committed = Mock(return_value=['src.py'])
        event = Mock(return_value=0)
        patches = [
            # The pre-launch repair count (not under test) admits the claim.
            patch.object(cli, '_delegate_chain_gate',
                         side_effect=lambda _args, _store, _binding, claim: claim()),
            patch.object(cli, '_opencode_developer_profile', return_value=(oc._MODEL, 12)),
            patch.object(cli.task_completion, 'bind_executor_task',
                         return_value=(registration, snapshot)),
            patch.object(cli, '_bootstrap_registered_d6'),
            patch.object(cli, '_refresh_d6_binding_after_bootstrap', return_value=registration),
            patch.object(cli.task_completion, 'collect_git_snapshot', return_value=snapshot),
            patch.object(cli.task_completion, '_worktree_diff', side_effect=worktree_diff),
            patch.object(cli.task_completion, '_git', carry_git),
            patch.object(cli.task_completion, '_committed_changed_paths', committed),
            patch.object(cli.task_completion, 'read_d6_registration', return_value=registration),
            patch.object(cli, '_revision_sources', return_value={'src.py': 'before\n'}),
            patch.object(cli, '_assignment_paths', return_value=(['src.py'], ['src.py'])),
            patch.object(cli, '_bind_direct_native_session', return_value=False),
            patch.object(cli, 'run_task_direct_result_event', event),
            patch.object(cli.opencode_direct_developer, 'run', side_effect=provider_run),
            patch.object(cli.skill_manifest, '_run_git', git),
            patch.object(cli.source_freshness, '_fetch_origin_main', return_value=True),
            patch.object(cli.task_completion, 'ensure_main_commit'),
            patch.object(cli.skill_ledger, 'pin_dispatch', return_value=oc._MAIN_PIN),
            patch.object(cli.skill_ledger, 'record_card_delivery', return_value='receipt'),
            patch.object(repair_policy, 'committed_result_carries_max', return_value=carries_max),
            *extra_patches,
        ]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            status = cli.run_task_opencode_delegate(
                args, store=store, d6_binding=(registration, snapshot))
        return SimpleNamespace(status=status, store=store, record=store.get(oc._TASK_ID),
                               event=event, bases=bases, carry_git=carry_git.call_count,
                               committed=committed.call_count,
                               shown=stdout.getvalue() + stderr.getvalue())

    def _assert_main_answer(self, run):
        """The record main writes for an unchanged run with a reply."""
        developer = run.record['developer']
        self.assertEqual(run.status, 0)
        run.event.assert_called_once()
        self.assertEqual((developer['state'], developer['source_sha'], developer['artifact'],
                          developer['execution']['status']),
                         ('DEVELOPER_RESPONDED', HEAD, '', SUCCESS))
        self.assertNotIn('carried_result', developer['direct_result_callback']['evidence'])
        self.assertEqual([item for item in _carry_entries(run.record)
                          if item['decision'] != 'BLOCKED'], [])

    def test_spec_correction_original_records_the_carried_result(self):
        for name, fields in (('mac', None),
                             ('remote host', {'executed_on': 'REMOTE',
                                              'executed_host': 'host-one'})):
            with self.subTest(place=name):
                run = self._run(result_fields=fields)
                developer = run.record['developer']
                evidence = developer['direct_result_callback']['evidence']
                self.assertEqual(run.status, 0)
                run.event.assert_called_once_with(oc._TASK_ID, oc._EXECUTOR_ID,
                                                  store=run.store)
                self.assertEqual((developer['state'], developer['source_sha'],
                                  developer['artifact'], developer['artifact_sha256']),
                                 ('DEVELOPER_RESPONDED', BASE, DIFF,
                                  hashlib.sha256(DIFF.encode()).hexdigest()))
                self.assertEqual(evidence['carried_result'], {
                    'mode': 'NO_RUN_CHANGES', 'assignment_id': developer['assignment_id'],
                    'd6_base': BASE, 'carried_head': HEAD})
                self.assertEqual((evidence['source_sha'], evidence['result_head']),
                                 (BASE, HEAD))
                completion = run.record['completion']['evidence']
                self.assertEqual((completion['source_sha'], completion['result_head']),
                                 (BASE, HEAD))
                # The route's own success status and reply are kept.
                self.assertEqual(developer['execution']['status'], SUCCESS)
                self.assertEqual(developer['reported'], {'summary': REPLY})
                # The gate admitted it as the one carry.
                self.assertEqual([(item['worker_key'], item['decision'])
                                  for item in _carry_entries(run.record)],
                                 [('opencode-developer', 'ALLOWED')])
                self.assertEqual(run.bases, [HEAD, HEAD, BASE])

    def test_carried_result_goes_on_where_the_result_is_taken_and_in_advance(self):
        run = self._run()
        developer = run.record['developer']
        response = _psc_response()
        status, printed, _calls, _store = piece1._run_event(
            piece1._event_record(developer, response=response))
        self.assertEqual((status, printed), ('GATE_REACHED', ''))
        record = piece1._advance_record(developer, response=response)
        result, publish, store = piece1._run_advance(record)
        publish.assert_called_once()
        self.assertEqual(result['codes'], [])

    def test_repair_task_that_changes_nothing_records_the_main_answer(self):
        run = self._run(repair_packet=REPAIR_PACKET)
        self.assertIn('repair_packet', run.record)
        self._assert_main_answer(run)
        # Not a spec correction original: no Git call for the carry.
        self.assertEqual((run.bases, run.carry_git, run.committed), ([HEAD], 0, 0))

    def test_unchanged_run_with_no_reply_is_refused_as_on_main(self):
        run = self._run(reply='')
        developer = run.record['developer']
        self.assertEqual(run.status, 1)
        run.event.assert_not_called()
        self.assertEqual(developer['state'], 'DEVELOPER_OUTPUT_REJECTED')
        self.assertEqual(_carry_entries(run.record), [])

    def test_marker_reply_is_not_carried(self):
        self._assert_main_answer(
            self._run(reply='SPEC_MISMATCH: the acceptance names another file.'))

    def test_second_carry_on_the_line_is_refused_and_the_main_answer_written(self):
        # A carry write replayed after the line's one carry was admitted: the
        # gate refuses it against the stored audit (limit 1).
        writes = []
        real_compare = TaskStore.compare_and_update

        def compare(store_self, task_id, *, expected, **updates):
            developer = updates.get('developer')
            if (type(developer) is dict and
                    'carried_result' in developer['direct_result_callback']['evidence']):
                writes.append((store_self.get(task_id), dict(updates), dict(expected)))
            return real_compare(store_self, task_id, expected=expected, **updates)

        first = self._run(extra_patches=(
            patch.object(TaskStore, 'compare_and_update', autospec=True, side_effect=compare),))
        (before, changes, expected), = writes
        current = dict(before, dispatch_audit=list(first.record['dispatch_audit']))
        with patch.object(repair_policy, 'committed_result_carries_max', return_value=1):
            second = wd.authorize_task_store_change(current, changes, expected)
        self.assertEqual(second.dispatch_code, 'WORKER_COMMITTED_CARRY_LIMIT')

        # A carry the gate refuses this way leaves the route its main write.
        run = self._run(carries_max=0)
        self._assert_main_answer(run)
        self.assertEqual([(item['decision'], item['reason_code'])
                          for item in _carry_entries(run.record)],
                         [('BLOCKED', 'WORKER_COMMITTED_CARRY_LIMIT')])

    def test_sensitive_refusal_of_the_carry_stops_as_main_with_no_main_write(self):
        real = task_store_module._emitted_sensitive
        attempts = []
        real_compare = TaskStore.compare_and_update

        def compare(store_self, task_id, *, expected, **updates):
            developer = updates.get('developer')
            if type(developer) is dict:
                carried = 'carried_result' in developer['direct_result_callback']['evidence']
                attempts.append('carry' if carried else developer.get('state'))
            return real_compare(store_self, task_id, expected=expected, **updates)

        run = self._run(committed_diff=MARK_DIFF, extra_patches=(
            patch.object(task_store_module, '_emitted_sensitive',
                         side_effect=lambda text: MARK in text or real(text)),
            patch.object(high_debug, '_screen_hits', return_value=[('keyword_assign', 1)]),
            patch.object(TaskStore, 'compare_and_update', autospec=True, side_effect=compare)))
        developer = run.record['developer']
        self.assertEqual(run.status, 1)
        run.event.assert_not_called()
        # Main's sensitive stop (#3839): the text-free refusal record only.
        self.assertEqual((developer['state'], developer['error_code'],
                          developer['artifact'], developer['artifact_sha256']),
                         ('DEVELOPER_OUTPUT_REJECTED', 'DEVELOPER_OUTPUT_SENSITIVE', None, None))
        self.assertEqual(attempts[attempts.index('carry'):],
                         ['carry', 'DEVELOPER_OUTPUT_REJECTED'])
        self.assertNotIn(MARK, json.dumps(run.record) + run.shown)


if __name__ == '__main__':
    unittest.main()
