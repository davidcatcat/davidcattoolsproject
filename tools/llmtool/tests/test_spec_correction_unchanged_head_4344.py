"""#4344: a spec-correction original carrying a committed result at an unchanged head.

A spec-correction original (PM_SPEC_CORRECTION, judged by
task_submission_cli._is_psc_original) on the Claude route whose result is the
carried committed result of its lineage (carried_result mode NO_RUN_CHANGES)
is accepted when its result arrives (run_task_direct_result_event) and is not
refused by task_advance.advance, which takes its ordinary next step for that
head.

Every other empty or carried continuation stays refused with
CONTINUATION_RESULT_EMPTY and next_commands ['new continuation', 'abandon'] at
both places: an empty diff on a spec-correction original, a carried result on a
continuation that is not a spec-correction original, and any case where the
recogniser cannot tell.
"""
import contextlib
import io
import json
import unittest
from unittest.mock import patch

from llmtool import task_advance, task_submission_cli

import test_task_advance as advance_fixture


def setUpModule():
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()


HEAD = advance_fixture.HEAD
PREDECESSOR = '4' * 32
TASK_ID = '5' * 32
OTHER_ID = '6' * 32


def _psc_response(**overrides):
    value = {
        'schema_version': 1,
        'summary': 'Spec correction.',
        'developer_assignment': {
            'route': 'claude',
            'risk': 'LOW',
            'goal': 'Replace wrong spec on unchanged branch.',
            'acceptance': ['Acceptance item.'],
        },
    }
    value.update(overrides)
    return json.dumps(value)


def _carried_developer(**changes):
    developer = {
        'state': 'DEVELOPER_RESPONDED',
        'provider_profile': 'claude',
        'artifact_format': 'unified_diff',
        'artifact': 'diff --git a/x b/x\n',
        'execution': {'status': 'DONE', 'process_exit_code': 0},
        'write_paths': ['allowed.txt'],
        'direct_result_callback': {
            'evidence': {
                'carried_result': {
                    'mode': 'NO_RUN_CHANGES',
                    'd6_base': 'b' * 40,
                    'carried_head': HEAD,
                },
            },
        },
    }
    developer.update(changes)
    return developer


def _empty_diff_developer(**changes):
    developer = {
        'state': 'DEVELOPER_RESPONDED',
        'provider_profile': 'claude',
        'artifact_format': 'unified_diff',
        'artifact': '',
        'execution': {'status': 'DONE', 'process_exit_code': 0},
        'write_paths': ['allowed.txt'],
    }
    developer.update(changes)
    return developer


def _advance_record(developer, *, task_id=TASK_ID, continues=PREDECESSOR,
                    response=None, repair_packet=None):
    changes = {'task_id': task_id, 'developer': developer}
    if continues is not None:
        changes['continues'] = continues
    record = advance_fixture.base_record(**changes)
    if response is not None:
        record['response'] = response
    if repair_packet is not None:
        record['repair_packet'] = repair_packet
    return record


def _event_record(developer, *, task_id=TASK_ID, continues=PREDECESSOR,
                  response=None, repair_packet=None):
    record = {
        'task_id': task_id,
        'schema_version': 2,
        'state': 'PM_RESPONDED',
        'run_id': 'run-4344',
        'pm_route_binding': {'route': 'fixed'},
        'task_binding': {'contract_digest': 'd' * 64},
        'developer': developer,
    }
    if continues is not None:
        record['continues'] = continues
    if response is not None:
        record['response'] = response
    if repair_packet is not None:
        record['repair_packet'] = repair_packet
    return record


class _AdvanceStore:
    def __init__(self, record, *, extra_records=None):
        self.records = {record['task_id']: record}
        if extra_records:
            self.records.update(extra_records)
        self.writes = []

    def task_ids(self):
        return list(self.records)

    def get(self, task_id):
        return self.records[task_id]

    def record_published_pr(self, *args):
        self.writes.append(args)


class _NoListAdvanceStore:
    """A store without task_ids, so the PSC recogniser cannot scan claims."""

    def __init__(self, record):
        self.record = record
        self.writes = []

    def get(self, _task_id):
        return self.record

    def record_published_pr(self, *args):
        self.writes.append(args)


class _FailingWriteEventStore:
    def __init__(self, record, *, extra_records=None, task_ids_error=None):
        self.records = {record['task_id']: record}
        if extra_records:
            self.records.update(extra_records)
        self.task_ids_error = task_ids_error
        self.writes = []

    def task_ids(self):
        if self.task_ids_error is not None:
            raise self.task_ids_error
        return list(self.records)

    def get(self, task_id):
        return self.records[task_id]

    def __getattr__(self, name):
        def write(*_args, **_kwargs):
            self.writes.append(name)
            raise AssertionError('store write ' + name)
        return write


class _GateReached(Exception):
    pass


def _run_advance(record, *, store=None, extra_records=None):
    store = store or _AdvanceStore(record, extra_records=extra_records)
    binding = {
        'root': '/d6',
        'common_dir': '/canonical/.git',
        'branch': 'feat/task',
        'task_id': '3' * 32,
        'result_head': HEAD,
        'recorded_result_head': None,
        'dirty': True,
        'state': 'DIRTY',
    }
    with patch.object(task_advance, '_d6_snapshot', return_value=binding), \
         patch.object(task_advance, '_review_outcomes', return_value=[]), \
         patch.object(task_advance, '_publish_task',
                      return_value={'pr': 17, 'head': HEAD}) as publish:
        result = task_advance.advance(
            task_id=record['task_id'],
            store=store,
            publish_git_runner=lambda *_args: None,
            publish_gh_runner=lambda *_args: None,
            record_result_call=lambda **_kwargs: None,
        )
    return result, publish, store


def _run_event(record, *, extra_records=None, task_ids_error=None):
    store = _FailingWriteEventStore(
        record, extra_records=extra_records, task_ids_error=task_ids_error)
    out = io.StringIO()
    with patch.object(task_submission_cli.skill_gate, 'check_completion',
                      side_effect=_GateReached) as gate, \
         patch.object(task_submission_cli.task_completion,
                      'collect_executor_worktree_result') as collect, \
         patch.object(task_submission_cli, '_direct_result_tests') as tests, \
         patch.object(task_submission_cli, '_resume_reviewer_handoff') as handoff, \
         patch.object(task_submission_cli, '_persist_direct_callback') as persist, \
         contextlib.redirect_stdout(out):
        try:
            status = task_submission_cli.run_task_direct_result_event(
                record['task_id'], 'executor-d6', store=store)
        except _GateReached:
            status = 'GATE_REACHED'
    calls = {
        'gate': gate,
        'collect': collect,
        'tests': tests,
        'handoff': handoff,
        'persist': persist,
    }
    return status, out.getvalue(), calls, store


def _assert_refused_both(testcase, adv_record, evt_record, *,
                         adv_store=None, extra_records=None, task_ids_error=None):
    adv_result, publish, store = _run_advance(
        adv_record, store=adv_store, extra_records=extra_records)
    publish.assert_not_called()
    testcase.assertEqual(store.writes, [])
    testcase.assertEqual(adv_result['step'], 'REFUSED')
    testcase.assertEqual(adv_result['codes'], [task_advance.CONTINUATION_RESULT_EMPTY])
    testcase.assertEqual(
        adv_result['result']['next_commands'], ['new continuation', 'abandon'])

    status, printed, calls, evt_store = _run_event(
        evt_record, extra_records=extra_records, task_ids_error=task_ids_error)
    testcase.assertEqual(status, 1)
    shown = json.loads(printed)
    testcase.assertEqual(shown['step'], 'REFUSED')
    testcase.assertEqual(shown['codes'], [task_advance.CONTINUATION_RESULT_EMPTY])
    testcase.assertEqual(
        shown['result']['next_commands'], ['new continuation', 'abandon'])
    testcase.assertEqual(
        shown, task_advance._continuation_empty_refusal(evt_record['task_id']))
    for name, call in calls.items():
        with testcase.subTest(step=name):
            call.assert_not_called()
    testcase.assertEqual(evt_store.writes, [])


class SpecCorrectionUnchangedHeadTests(unittest.TestCase):
    def test_carried_spec_correction_original_accepted_at_result_and_advance(self):
        response = _psc_response()
        status, printed, _calls, _store = _run_event(
            _event_record(_carried_developer(), response=response))
        self.assertEqual((status, printed), ('GATE_REACHED', ''))

        adv_record = _advance_record(_carried_developer(), response=response)
        result, publish, store = _run_advance(adv_record)
        publish.assert_called_once()
        self.assertEqual(store.writes, [(adv_record['task_id'], 17, HEAD)])
        self.assertEqual(result, {'task_id': adv_record['task_id'], 'codes': [],
                                  'pr': 17, 'head': HEAD})

    def test_empty_diff_on_spec_correction_original_is_refused_at_both_places(self):
        response = _psc_response()
        for profile in ('claude', 'agy', 'opencode', 'codex', 'gw-agent'):
            with self.subTest(profile=profile):
                _assert_refused_both(
                    self,
                    _advance_record(
                        _empty_diff_developer(provider_profile=profile),
                        response=response),
                    _event_record(
                        _empty_diff_developer(provider_profile=profile),
                        response=response),
                )

    def test_carried_result_on_repair_continuation_is_refused_at_both_places(self):
        response = _psc_response()
        claimed_by = {
            OTHER_ID: {
                'task_id': OTHER_ID,
                'review_repair_claims': [{'repair_task_id': TASK_ID}],
            },
        }
        _assert_refused_both(
            self,
            _advance_record(_carried_developer(), response=response),
            _event_record(_carried_developer(), response=response),
            extra_records=claimed_by,
        )

    def test_carried_result_with_repair_packet_is_refused_at_both_places(self):
        _assert_refused_both(
            self,
            _advance_record(
                _carried_developer(), response=_psc_response(), repair_packet='{}'),
            _event_record(
                _carried_developer(), response=_psc_response(), repair_packet='{}'),
        )

    def test_carried_result_without_psc_response_is_refused_at_both_places(self):
        bad_response = _psc_response(
            developer_assignment={
                'route': 'claude', 'risk': 'OTHER', 'goal': 'G.', 'acceptance': ['a'],
            })
        for response in (None, 'not json', bad_response):
            with self.subTest(response=response):
                _assert_refused_both(
                    self,
                    _advance_record(_carried_developer(), response=response),
                    _event_record(_carried_developer(), response=response),
                )

    def test_carried_result_when_recogniser_cannot_tell_is_refused_at_both_places(self):
        response = _psc_response()
        adv_record = _advance_record(_carried_developer(), response=response)
        evt_record = _event_record(_carried_developer(), response=response)

        # Unscannable store: no task_ids on advance store; task_ids raises on event store.
        _assert_refused_both(
            self,
            adv_record,
            evt_record,
            adv_store=_NoListAdvanceStore(adv_record),
            task_ids_error=RuntimeError('store unreadable'),
        )

        # Malformed review_repair_claims on another Task in the store.
        malformed = {
            OTHER_ID: {
                'task_id': OTHER_ID,
                'review_repair_claims': 'malformed',
            },
        }
        _assert_refused_both(
            self,
            adv_record,
            evt_record,
            extra_records=malformed,
        )


if __name__ == '__main__':
    unittest.main()
