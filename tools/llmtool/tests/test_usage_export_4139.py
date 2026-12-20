"""#4139: read-only per-Task usage export pinned against a real TaskStore.

Fixtures are synthetic records in a temporary TaskStore and contain no
credential-shaped values (Owner #763 A). The tests pin usage_export.main,
usage_export.build_rows and TaskStore.scan_records behaviour without timing
assertions.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from llmtool import task_store  # noqa: E402
from llmtool import usage_export  # noqa: E402

START = '2026-12-09T10:00:00Z'
END = '2026-12-09T11:00:00Z'
RUN_ID = 'b' * 32
TASK_ONE = '1' * 32
TASK_TWO = '2' * 32

REQUEST_TEXT = 'SYNTHETIC-REQUEST-TEXT-DO-NOT-EXPORT'
RESPONSE_TEXT = 'SYNTHETIC-RESPONSE-TEXT-DO-NOT-EXPORT'
REPORT_TEXT = 'SYNTHETIC-REPORT-TEXT-DO-NOT-EXPORT'
ACCOUNT_TEXT = 'synthetic-account-sentinel'
PATH_TEXT = 'synthetic/path/sentinel.py'
D6_TEXT = 'synthetic-d6-root-sentinel'
SESSION_TEXT = 'dev-synthetic-session-sentinel'
ACCEPTANCE_TEXT = 'SYNTHETIC-ACCEPTANCE-TEXT-DO-NOT-EXPORT'

_UNSET = object()


def _usage(prompt=1, completion=2, **extra):
    usage = {'prompt_tokens': prompt, 'completion_tokens': completion,
             'total_tokens': prompt + completion}
    usage.update(extra)
    return usage


def _developer(*, created_at, usage=_UNSET):
    used = _usage(5, 7, cached_prompt_tokens=2) if usage is _UNSET else usage
    source = 'CLI_REPORTED' if type(used) is dict else 'UNKNOWN'
    return {
        'assignment_id': 'c' * 32,
        'selection_source': 'PM',
        'state': 'DEVELOPER_OUTCOME_UNKNOWN',
        'provider_profile': 'codex',
        'provider_type': 'codex-cli',
        'model': 'synthetic-dev-model',
        'backend_session_semantics': 'NO_NATIVE_SESSION_ID_EXPOSED',
        'session_id': SESSION_TEXT,
        'source_sha': 'd' * 40,
        'source_sha_binding': 'UNVERIFIED_CALLER_INPUT',
        'read_paths': [PATH_TEXT],
        'write_paths': [PATH_TEXT],
        'acceptance': [ACCEPTANCE_TEXT],
        'context_sha256': 'e' * 64,
        'egress_basis': 'synthetic-egress-label',
        'input_bytes': 10,
        'max_tokens': None,
        'artifact_format': 'unified_diff',
        'artifact': None,
        'artifact_sha256': None,
        'usage': used,
        'error_code': 'CODEX_TIMEOUT',
        'created_at': created_at,
        'execution': {
            'status': 'UNKNOWN',
            'native_session_id': None,
            'process_exit_code': None,
            'stdout_sha256': None,
            'elapsed_ms': None,
            'cleanup_status': 'UNKNOWN',
            'usage_source': source,
            'source_bytes': None,
            'source_file_count': None,
            'source_manifest_sha256': None,
        },
    }


def _claim(*, updated_at, usage=_UNSET, usage_unknown=None):
    item = {
        'executor_task': 'dev-task-synthetic',
        'pr': 1,
        'head_sha': 'f' * 40,
        'version': 1,
        'state': 'UNKNOWN',
        'reviewer_task': None,
        'native_session_id': None,
        'account_mode': 'ROLES',
        'claimed_at': updated_at,
        'updated_at': updated_at,
        'account': ACCOUNT_TEXT,
        'review_kind': 'formal',
        'reviewer_route': 'claude-reviewer',
    }
    if usage is _UNSET:
        if usage_unknown is not None:
            item['usage_unknown'] = {'reason': usage_unknown}
        else:
            item['usage'] = _usage(3, 4)
    else:
        item['usage'] = usage
    return item


def _high_debug(*, recorded_at, usage=_UNSET, reason=None,
                status='RCA_CONFIRMED'):
    item = {
        'family': 'synthetic-family',
        'failed_corrections': 2,
        'early_reason': None,
        'examined_sha': '1' * 40,
        'd6': D6_TEXT,
        'model_requested': 'synthetic-hd-requested-model',
        'model_observed': 'synthetic-hd-observed-model',
        'effort_observed': 'high',
        'status': status,
        'report_sha256': hashlib.sha256(REPORT_TEXT.encode('utf-8')).hexdigest(),
        'report': REPORT_TEXT,
        'usage': 'UNKNOWN' if usage is _UNSET else usage,
        'recorded_at': recorded_at,
    }
    if reason is not None:
        item['usage_reason'] = reason
    return item


def _record(task_id, *, updated_at, usage=_UNSET, request=REQUEST_TEXT,
            response=RESPONSE_TEXT, developer=None, claims=None,
            high_debug=None):
    contract_raw = {
        'schema_version': 1,
        'task_id': task_id,
        'contract_version': 1,
        'previous_digest': None,
        'goal': 'synthetic goal',
        'authorized_scope': [PATH_TEXT],
        'forbidden_scope': [],
        'criteria': [{'criterion_id': 'a1', 'kind': 'DETERMINISTIC_CHECK',
                      'description': 'synthetic criterion'}],
    }
    contract = task_store.parse_task_contract(
        json.dumps(contract_raw, ensure_ascii=True, separators=(',', ':')))
    binding = contract.binding(RUN_ID)
    record = {
        'schema_version': 2,
        'task_id': task_id,
        'run_id': RUN_ID,
        'pm_session_id': 'pm-11111111-1111-4111-8111-111111111111',
        'pm_provider_profile': 'claude',
        'pm_provider_type': 'claude-cli',
        'pm_model': 'synthetic-pm-model',
        'backend_session_semantics': 'EPHEMERAL_SINGLE_CALL',
        'native_session_id': None,
        'state': 'PM_RESPONDED',
        'created_at': '2026-12-09T09:00:00Z',
        'updated_at': updated_at,
        'task_contract': contract_raw,
        'task_binding': dict(vars(binding)),
        'request': request,
        'request_sha256': hashlib.sha256(request.encode('utf-8')).hexdigest(),
        'response': response,
        'usage': _usage(1, 2) if usage is _UNSET else usage,
        'error_code': None,
        'developer': developer,
        'pm_assignment': None,
    }
    if claims is not None:
        record['review_dispatch_claim'] = claims
    if high_debug is not None:
        record['high_debug'] = high_debug
    record['record_sha256'] = task_store._digest(record)
    return record


def _snapshot(root):
    state = {}
    for directory, _names, files in os.walk(str(root)):
        for name in files:
            path = os.path.join(directory, name)
            info = os.lstat(path)
            with open(path, 'rb') as stream:
                data = stream.read()
            state[path] = (info.st_mode, data)
    return state


class UsageExportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / 'tasks'
        self.root.mkdir(mode=0o700)

    def seed(self, *records):
        store = task_store.TaskStore(root=self.root)
        for record in records:
            store._write(record, create=True)
        return store

    def run_cli(self, store, argv=None, *, stdout=None, stderr=None):
        out = io.StringIO() if stdout is None else stdout
        err = io.StringIO() if stderr is None else stderr
        code = usage_export.main(
            ['--start', START, '--end', END] if argv is None else argv,
            store=store, stdout=out, stderr=err)
        return code, out.getvalue(), err.getvalue()

    def rows(self, out):
        return list(csv.DictReader(io.StringIO(out)))

    def test_all_four_roles_reported_unknown_and_no_sensitive_text(self):
        reported = _record(
            TASK_ONE,
            updated_at='2026-12-09T10:30:00Z',
            usage=_usage(10, 20, cached_prompt_tokens=3,
                         reasoning_tokens=4, tool_calls=1,
                         served_model='synthetic-pm-served'),
            developer=_developer(
                created_at='2026-12-09T10:05:00Z',
                usage=_usage(5, 7, cached_prompt_tokens=2)),
            claims=[_claim(
                updated_at='2026-12-09T10:10:00Z',
                usage=_usage(3, 4, served_model='synthetic-review-served'))],
            high_debug=[_high_debug(
                recorded_at='2026-12-09T10:20:00Z',
                usage=_usage(8, 9, reasoning_tokens=1))])
        unknown = _record(
            TASK_TWO,
            updated_at='2026-12-09T10:40:00Z',
            usage=None,
            developer=_developer(
                created_at='2026-12-09T10:41:00Z', usage=None),
            claims=[_claim(
                updated_at='2026-12-09T10:42:00Z',
                usage_unknown='USAGE_ABSENT')],
            high_debug=[_high_debug(
                recorded_at='2026-12-09T10:43:00Z',
                reason='PROVIDER_USAGE_ABSENT', status='RUN_FAILED')])
        store = self.seed(reported, unknown)
        before = _snapshot(self.root)

        code, out, err = self.run_cli(store)

        self.assertEqual((code, err), (0, ''))
        self.assertEqual(_snapshot(self.root), before)
        rows = {(row['task_id'], row['role']): row for row in self.rows(out)}
        self.assertEqual(set(rows), {
            (TASK_ONE, 'pm'), (TASK_ONE, 'developer'),
            (TASK_ONE, 'reviewer'), (TASK_ONE, 'high_debug'),
            (TASK_TWO, 'pm'), (TASK_TWO, 'developer'),
            (TASK_TWO, 'reviewer'), (TASK_TWO, 'high_debug'),
        })

        self.assertEqual(rows[(TASK_ONE, 'pm')], {
            'day': '2026-12-09', 'task_id': TASK_ONE, 'role': 'pm',
            'provider_or_route': 'claude', 'model': 'synthetic-pm-served',
            'prompt_tokens': '10', 'completion_tokens': '20',
            'total_tokens': '30', 'cached_prompt_tokens': '3',
            'reasoning_tokens': '4', 'tool_calls': '1',
            'usage_state': 'REPORTED', 'usage_reason': '',
            'entry_state': 'PM_RESPONDED',
        })
        self.assertEqual(rows[(TASK_ONE, 'developer')], {
            'day': '2026-12-09', 'task_id': TASK_ONE, 'role': 'developer',
            'provider_or_route': 'codex', 'model': 'synthetic-dev-model',
            'prompt_tokens': '5', 'completion_tokens': '7',
            'total_tokens': '12', 'cached_prompt_tokens': '2',
            'reasoning_tokens': '', 'tool_calls': '',
            'usage_state': 'REPORTED', 'usage_reason': '',
            'entry_state': 'DEVELOPER_OUTCOME_UNKNOWN',
        })
        self.assertEqual(rows[(TASK_ONE, 'reviewer')], {
            'day': '2026-12-09', 'task_id': TASK_ONE, 'role': 'reviewer',
            'provider_or_route': 'claude-reviewer',
            'model': 'synthetic-review-served',
            'prompt_tokens': '3', 'completion_tokens': '4',
            'total_tokens': '7', 'cached_prompt_tokens': '',
            'reasoning_tokens': '', 'tool_calls': '',
            'usage_state': 'REPORTED', 'usage_reason': '',
            'entry_state': 'UNKNOWN',
        })
        self.assertEqual(rows[(TASK_ONE, 'high_debug')], {
            'day': '2026-12-09', 'task_id': TASK_ONE, 'role': 'high_debug',
            'provider_or_route': '',
            'model': 'synthetic-hd-observed-model',
            'prompt_tokens': '8', 'completion_tokens': '9',
            'total_tokens': '17', 'cached_prompt_tokens': '',
            'reasoning_tokens': '1', 'tool_calls': '',
            'usage_state': 'REPORTED', 'usage_reason': '',
            'entry_state': 'RCA_CONFIRMED',
        })

        for role, reason, entry_state in (
                ('pm', '', 'PM_RESPONDED'),
                ('developer', '', 'DEVELOPER_OUTCOME_UNKNOWN'),
                ('reviewer', 'USAGE_ABSENT', 'UNKNOWN'),
                ('high_debug', 'PROVIDER_USAGE_ABSENT', 'RUN_FAILED')):
            row = rows[(TASK_TWO, role)]
            self.assertEqual(row['usage_state'], 'UNKNOWN')
            self.assertEqual(row['usage_reason'], reason)
            self.assertEqual(row['entry_state'], entry_state)
            for field in usage_export.USAGE_TOKEN_FIELDS:
                self.assertEqual(row[field], '')

        for forbidden in (REQUEST_TEXT, RESPONSE_TEXT, REPORT_TEXT,
                          ACCOUNT_TEXT, PATH_TEXT, D6_TEXT, SESSION_TEXT,
                          ACCEPTANCE_TEXT):
            self.assertNotIn(forbidden, out)
        self.assertNotIn('/', out)
        self.assertNotIn('@', out)

    def test_window_bounds_are_inclusive_and_entry_times_place_rows(self):
        at_start = _record(
            TASK_ONE, updated_at=START,
            developer=_developer(created_at=START),
            claims=[_claim(updated_at=START)],
            high_debug=[_high_debug(recorded_at=START)])
        at_end = _record(
            TASK_TWO, updated_at=END,
            developer=_developer(created_at=END),
            claims=[_claim(updated_at=END)],
            high_debug=[_high_debug(recorded_at=END)])
        before = _record(
            '3' * 32, updated_at='2026-12-09T09:59:59Z',
            developer=_developer(created_at='2026-12-09T09:59:59Z'),
            claims=[_claim(updated_at='2026-12-09T09:59:59Z')],
            high_debug=[_high_debug(recorded_at='2026-12-09T09:59:59Z')])
        after = _record(
            '4' * 32, updated_at='2026-12-09T11:00:01Z',
            developer=_developer(created_at='2026-12-09T11:00:01Z'),
            claims=[_claim(updated_at='2026-12-09T11:00:01Z')],
            high_debug=[_high_debug(recorded_at='2026-12-09T11:00:01Z')])
        mixed = _record(
            '5' * 32, updated_at='2026-12-09T08:00:00Z',
            developer=_developer(created_at=START),
            claims=[_claim(updated_at=END)],
            high_debug=[_high_debug(recorded_at='2026-12-09T10:30:00Z')])
        high_debug_out = _record(
            '6' * 32, updated_at=START, high_debug=[
                _high_debug(recorded_at='2026-12-09T08:00:00Z')])
        store = self.seed(at_start, at_end, before, after, mixed,
                          high_debug_out)

        code, out, err = self.run_cli(store)

        self.assertEqual((code, err), (0, ''))
        got = {(row['task_id'], row['role']) for row in self.rows(out)}
        for task_id in (TASK_ONE, TASK_TWO):
            self.assertEqual({role for tid, role in got if tid == task_id}, {
                'pm', 'developer', 'reviewer', 'high_debug'})
        for task_id in ('3' * 32, '4' * 32):
            self.assertEqual(
                {role for tid, role in got if tid == task_id}, set())
        self.assertEqual(
            {role for tid, role in got if tid == '5' * 32},
            {'developer', 'reviewer', 'high_debug'})
        self.assertEqual(
            {role for tid, role in got if tid == '6' * 32}, {'pm'})

    def test_bad_window_refused_with_fixed_code_and_no_output(self):
        store = self.seed(_record(TASK_ONE, updated_at='2026-12-09T10:30:00Z'))
        cases = [
            (['--start', START], usage_export.ARGS_INVALID),
            (['--start', START, '--end', END, '--extra', 'x'],
             usage_export.ARGS_INVALID),
            (['--start', '2026-12-09 10:00:00', '--end', END],
             usage_export.WINDOW_TIME_INVALID),
            (['--start', END, '--end', START],
             usage_export.WINDOW_ORDER_INVALID),
            (['--start', START, '--end', START],
             usage_export.WINDOW_ORDER_INVALID),
        ]
        for argv, expected in cases:
            with self.subTest(argv=argv):
                code, out, err = self.run_cli(store, argv)
                self.assertNotEqual(code, 0)
                self.assertEqual((code, out), (2, ''))
                self.assertEqual(err, expected + '\n')
                self.assertIn(expected, usage_export.REFUSALS)

    def test_unreadable_store_refused_with_fixed_code_and_no_output(self):
        class UnreadableStore:
            def scan_records(self):
                raise OSError('synthetic unreadable store')

        code, out, err = self.run_cli(UnreadableStore())
        self.assertEqual(
            (code, out, err),
            (2, '', usage_export.TASK_STORE_UNREADABLE + '\n'))
        self.assertIn(usage_export.TASK_STORE_UNREADABLE,
                      usage_export.REFUSALS)

    def test_unreadable_record_skipped_and_counted_on_stderr(self):
        store = self.seed(_record(TASK_ONE, updated_at='2026-12-09T10:30:00Z'))
        bad_id = '9' * 32
        bad_path = self.root / (bad_id + '.json')
        bad_path.write_text('{not json', encoding='utf-8')
        bad_path.chmod(0o600)

        code, out, err = self.run_cli(store)

        self.assertEqual(code, 0)
        self.assertEqual(len(err.splitlines()), 1)
        self.assertEqual(
            err, usage_export.SKIPPED_RECORDS_CODE + '=1\n')
        rows = self.rows(out)
        self.assertEqual({row['task_id'] for row in rows}, {TASK_ONE})
        self.assertNotIn(bad_id, out)

    def test_scanned_records_only_use_the_store_scan_interface(self):
        class CallsOnly:
            def __init__(self, entries):
                self.entries = entries
                self.calls = []

            def scan_records(self):
                self.calls.append('scan_records')
                return self.entries

            def __getattr__(self, name):
                raise AssertionError('unexpected store attribute: ' + name)

        record = _record(TASK_ONE, updated_at='2026-12-09T10:30:00Z')
        store = CallsOnly([(TASK_ONE, record, None)])
        code, out, err = self.run_cli(store)
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(store.calls, ['scan_records'])
        self.assertEqual([row['role'] for row in self.rows(out)], ['pm'])


if __name__ == '__main__':
    unittest.main()
