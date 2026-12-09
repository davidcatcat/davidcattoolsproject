"""Tests for tools/llmtool/scripts/ec2_timeout_report.py."""

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
_SCRIPT_PATH = _LLMTOOL_ROOT / 'scripts' / 'ec2_timeout_report.py'


def _load_script_module():
    spec = importlib.util.spec_from_file_location('ec2_timeout_report', _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_ec2_timeout_report = _load_script_module()


def _make_receipt(
    *,
    task_id,
    result,
    started_at,
    ended_at,
    elapsed_s,
    modules,
    final,
    remote_log_path='/var/log/llmtool-remote/run.log',
    failure_excerpt=None,
):
    receipt = {
        'result': result,
        'exit_code': 0 if result == 'PASS' else 1 if result == 'FAIL' else 124,
        'source_sha': 'a' * 40,
        'tree': 'b' * 40,
        'fetch_head': 'a' * 40,
        'modules': modules,
        'identity': {'uid': 1000},
        'started_at': started_at,
        'ended_at': ended_at,
        'elapsed_s': elapsed_s,
        'ran_total': 10,
        'final': final,
        'failures': ['test_fail_mod'] if result == 'FAIL' else [],
        'log_bytes': 128,
        'log_sha256': 'c' * 64,
        'remote_log_path': remote_log_path,
        'task_id': task_id,
        'run_id': '1' * 32,
        'executor_task': 'd6-task-1',
        'pm_session': 'pm-session-1',
        'command_digest': 'd' * 64,
        'receipt_digest': 'e' * 64,
    }
    if failure_excerpt is not None:
        receipt['failure_excerpt'] = failure_excerpt
    return receipt


def _write_task(state_dir, task_id, receipts, *, extra=None):
    record = {
        'schema_version': 2,
        'task_id': task_id,
        'run_id': '1' * 32,
        'remote_test_receipts': receipts,
    }
    if extra:
        record.update(extra)
    path = state_dir / f'{task_id}.json'
    path.write_text(json.dumps(record), encoding='utf-8')
    return path


class Ec2TimeoutReportTest(unittest.TestCase):
    def _run_main(self, state_dir):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = _ec2_timeout_report.main(['--state-dir', str(state_dir)])
        self.assertEqual(code, 0)
        return stdout.getvalue()

    def test_reports_only_timeout_receipts_and_grouped_totals(self):
        task_pass = 'a' * 32
        task_t1 = 'b' * 32
        task_t2 = 'c' * 32
        task_t3 = 'd' * 32

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            # Dotfile sidecar should be ignored, not counted as unreadable.
            (state_dir / '.worker-availability.json').write_text(
                '{"schema_version": 1}', encoding='utf-8'
            )

            # Task with PASS and FAIL only -> must not appear in report.
            _write_task(state_dir, task_pass, [
                _make_receipt(
                    task_id=task_pass,
                    result='PASS',
                    started_at='2026-12-01T00:00:00Z',
                    ended_at='2026-12-01T00:01:00Z',
                    elapsed_s=60,
                    modules=['test_alpha', 'test_beta'],
                    final=['OK', 'OK'],
                    remote_log_path='/var/log/llmtool-remote/pass-secret-path.log',
                ),
                _make_receipt(
                    task_id=task_pass,
                    result='FAIL',
                    started_at='2026-12-01T00:02:00Z',
                    ended_at='2026-12-01T00:03:00Z',
                    elapsed_s=60,
                    modules=['test_fail_mod'],
                    final=['FAILED (failures=1)'],
                    remote_log_path='/var/log/llmtool-remote/fail-secret-path.log',
                    failure_excerpt='FAIL_EXCERPT_SENTINEL',
                ),
            ])

            # Task with 1 PASS and 1 TIMEOUT (real producer appends 'TIMEOUT' to final).
            _write_task(state_dir, task_t1, [
                _make_receipt(
                    task_id=task_t1,
                    result='PASS',
                    started_at='2026-12-01T01:00:00Z',
                    ended_at='2026-12-01T01:00:30Z',
                    elapsed_s=30,
                    modules=['test_fast'],
                    final=['OK'],
                ),
                _make_receipt(
                    task_id=task_t1,
                    result='TIMEOUT',
                    started_at='2026-12-01T01:05:00Z',
                    ended_at='2026-12-01T01:10:45Z',
                    elapsed_s=345,
                    modules=['test_one', 'test_slow_two', 'test_three'],
                    final=['OK (skipped=1)', 'TIMEOUT'],
                ),
            ])

            # Task with TIMEOUT where running module is also test_slow_two, band: 600s-1199s.
            _write_task(state_dir, task_t2, [
                _make_receipt(
                    task_id=task_t2,
                    result='TIMEOUT',
                    started_at='2026-12-01T02:00:00Z',
                    ended_at='2026-12-01T02:11:00Z',
                    elapsed_s=660,
                    modules=['test_slow_two', 'test_after'],
                    final=[],
                ),
            ])

            # Task with TIMEOUT on last module (appended 'TIMEOUT' in final), band: <60s.
            _write_task(state_dir, task_t3, [
                _make_receipt(
                    task_id=task_t3,
                    result='TIMEOUT',
                    started_at='2026-12-01T03:00:00Z',
                    ended_at='2026-12-01T03:00:45Z',
                    elapsed_s=45,
                    modules=['test_m1', 'test_m2', 'test_hang_three'],
                    final=['OK', 'OK (skipped=2)', 'TIMEOUT'],
                ),
            ])

            # Task with TIMEOUT and producer 'NO_FINAL' sentinel, band: 60s-299s.
            task_t4 = '1' * 31 + 'a'
            _write_task(state_dir, task_t4, [
                _make_receipt(
                    task_id=task_t4,
                    result='TIMEOUT',
                    started_at='2026-12-01T03:30:00Z',
                    ended_at='2026-12-01T03:31:00Z',
                    elapsed_s=60,
                    modules=['test_hang_three'],
                    final=['NO_FINAL'],
                ),
            ])

            output = self._run_main(state_dir)

            self.assertIn('TIMEOUT receipts: 4', output)
            self.assertIn('Unreadable records: 0', output)

            # PASS/FAIL task must not be reported.
            self.assertNotIn(task_pass, output)

            # Each TIMEOUT receipt's details must appear, excluding the running module from finished.
            self.assertIn(
                f'- task_id={task_t1} started_at=2026-12-01T01:05:00Z '
                'ended_at=2026-12-01T01:10:45Z elapsed_s=345 planned=3 '
                'running_module=test_slow_two '
                'finished=[test_one: OK (skipped=1)]',
                output,
            )
            self.assertIn(
                f'- task_id={task_t2} started_at=2026-12-01T02:00:00Z '
                'ended_at=2026-12-01T02:11:00Z elapsed_s=660 planned=2 '
                'running_module=test_slow_two finished=[(none)]',
                output,
            )
            self.assertIn(
                f'- task_id={task_t3} started_at=2026-12-01T03:00:00Z '
                'ended_at=2026-12-01T03:00:45Z elapsed_s=45 planned=3 '
                'running_module=test_hang_three '
                'finished=[test_m1: OK, test_m2: OK (skipped=2)]',
                output,
            )
            self.assertIn(
                f'- task_id={task_t4} started_at=2026-12-01T03:30:00Z '
                'ended_at=2026-12-01T03:31:00Z elapsed_s=60 planned=1 '
                'running_module=test_hang_three finished=[(none)]',
                output,
            )

            # Grouped totals by running module and elapsed-time band.
            self.assertIn('- test_slow_two: 2', output)
            self.assertIn('- test_hang_three: 2', output)
            self.assertIn('- <60s: 1', output)
            self.assertIn('- 60s-299s: 1', output)
            self.assertIn('- 300s-599s: 1', output)
            self.assertIn('- 600s-1199s: 1', output)

    def test_output_omits_log_path_failure_excerpt_and_free_text(self):
        task_id = 'e' * 32
        log_path_sentinel = '/var/log/llmtool-remote/do-not-print-log-path.log'
        excerpt_sentinel = 'DO_NOT_PRINT_FAILURE_EXCERPT_TEXT'
        request_sentinel = 'DO_NOT_PRINT_REQUEST_FREE_TEXT'
        response_sentinel = 'DO_NOT_PRINT_RESPONSE_FREE_TEXT'

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _write_task(
                state_dir,
                task_id,
                [
                    _make_receipt(
                        task_id=task_id,
                        result='TIMEOUT',
                        started_at='2026-12-01T04:00:00Z',
                        ended_at='2026-12-01T04:25:00Z',
                        elapsed_s=1500,
                        modules=['test_one', 'test_two'],
                        final=['OK'],
                        remote_log_path=log_path_sentinel,
                        failure_excerpt=excerpt_sentinel,
                    ),
                ],
                extra={
                    'request': request_sentinel,
                    'response': response_sentinel,
                },
            )

            output = self._run_main(state_dir)

            self.assertIn(task_id, output)
            self.assertIn('- >=1200s: 1', output)
            self.assertNotIn(log_path_sentinel, output)
            self.assertNotIn(excerpt_sentinel, output)
            self.assertNotIn(request_sentinel, output)
            self.assertNotIn(response_sentinel, output)

    def test_unreadable_and_malformed_records_are_counted_and_skipped(self):
        good_id = 'f' * 32
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            # 1. Invalid JSON
            (state_dir / ('1' * 32 + '.json')).write_text('{not valid json', encoding='utf-8')
            # 2. Invalid UTF-8 bytes
            (state_dir / ('2' * 32 + '.json')).write_bytes(b'\xff\xfe\x00\x01')
            # 3. Valid JSON but not a dict
            (state_dir / ('3' * 32 + '.json')).write_text('[1, 2, 3]', encoding='utf-8')
            # 4. Valid dict with non-list remote_test_receipts
            (state_dir / ('4' * 32 + '.json')).write_text(
                json.dumps({'task_id': '4' * 32, 'remote_test_receipts': 'bad'}),
                encoding='utf-8',
            )
            # 5. Malformed TIMEOUT receipt with arbitrary task_id, module, or final free text
            _write_task(state_dir, '5' * 32, [
                _make_receipt(
                    task_id='/var/log/malformed-task-id.log',
                    result='TIMEOUT',
                    started_at='2026-12-01T05:00:00Z',
                    ended_at='2026-12-01T05:02:00Z',
                    elapsed_s=120,
                    modules=['test_only'],
                    final=[],
                ),
            ])
            _write_task(state_dir, '6' * 32, [
                _make_receipt(
                    task_id='6' * 32,
                    result='TIMEOUT',
                    started_at='2026-12-01T05:00:00Z',
                    ended_at='2026-12-01T05:02:00Z',
                    elapsed_s=120,
                    modules=['/var/log/malformed-module.log'],
                    final=[],
                ),
            ])
            _write_task(state_dir, '7' * 32, [
                _make_receipt(
                    task_id='7' * 32,
                    result='TIMEOUT',
                    started_at='2026-12-01T05:00:00Z',
                    ended_at='2026-12-01T05:02:00Z',
                    elapsed_s=120,
                    modules=['test_only'],
                    final=['MALFORMED_FINAL_FREE_TEXT'],
                ),
            ])
            _write_task(state_dir, '8' * 32, [
                _make_receipt(
                    task_id='8' * 32,
                    result='TIMEOUT',
                    started_at='2026-12-01T05:00:00Z',
                    ended_at='2026-12-01T05:02:00Z',
                    elapsed_s=120,
                    modules=['test_only'],
                    final=['OK (arbitrary=1)'],
                ),
            ])
            # 6. Valid record with one valid TIMEOUT receipt
            _write_task(state_dir, good_id, [
                _make_receipt(
                    task_id=good_id,
                    result='TIMEOUT',
                    started_at='2026-12-01T05:00:00Z',
                    ended_at='2026-12-01T05:02:00Z',
                    elapsed_s=120,
                    modules=['test_only'],
                    final=[],
                ),
            ])

            output = self._run_main(state_dir)

            self.assertIn('TIMEOUT receipts: 1', output)
            self.assertIn('Unreadable records: 8', output)
            self.assertIn(f'task_id={good_id}', output)
            self.assertIn('- 60s-299s: 1', output)
            self.assertNotIn('/var/log/malformed-task-id.log', output)
            self.assertNotIn('/var/log/malformed-module.log', output)
            self.assertNotIn('MALFORMED_FINAL_FREE_TEXT', output)
            self.assertNotIn('OK (arbitrary=1)', output)

    def test_null_remote_test_receipts_is_counted_and_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / ('a' * 32 + '.json')).write_text(
                json.dumps({'task_id': 'a' * 32, 'remote_test_receipts': None}),
                encoding='utf-8',
            )
            output = self._run_main(state_dir)
            self.assertIn('TIMEOUT receipts: 0', output)
            self.assertIn('Unreadable records: 1', output)

    def test_absent_or_empty_remote_test_receipts_is_not_unreadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / ('b' * 32 + '.json')).write_text(
                json.dumps({'task_id': 'b' * 32}), encoding='utf-8')
            (state_dir / ('c' * 32 + '.json')).write_text(
                json.dumps({'task_id': 'c' * 32, 'remote_test_receipts': []}),
                encoding='utf-8')
            output = self._run_main(state_dir)
            self.assertIn('TIMEOUT receipts: 0', output)
            self.assertIn('Unreadable records: 0', output)

    def test_prior_no_final_and_error_or_failed_lines_are_reported_safely(self):
        task_no_final = 'a' * 31 + '1'
        task_error_failed = 'a' * 31 + '2'
        error_free_text = 'SECRET_ERROR_EXCERPT_TEXT'
        failed_prefix_text = 'SECRET_FAILED_PREFIX_TEXT'

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _write_task(state_dir, task_no_final, [
                _make_receipt(
                    task_id=task_no_final,
                    result='TIMEOUT',
                    started_at='2026-12-01T07:00:00Z',
                    ended_at='2026-12-01T07:02:00Z',
                    elapsed_s=120,
                    modules=['test_first', 'test_second'],
                    final=['NO_FINAL', 'NO_FINAL'],
                ),
            ])
            _write_task(state_dir, task_error_failed, [
                _make_receipt(
                    task_id=task_error_failed,
                    result='TIMEOUT',
                    started_at='2026-12-01T08:00:00Z',
                    ended_at='2026-12-01T08:02:00Z',
                    elapsed_s=120,
                    modules=['test_err', 'test_fail_line', 'test_fail_counts', 'test_hung'],
                    final=[
                        f'ERROR: {error_free_text}',
                        f'{failed_prefix_text} FAILED',
                        'FAILED (failures=1, skipped=2)',
                        'TIMEOUT',
                    ],
                ),
            ])

            output = self._run_main(state_dir)

            self.assertIn('TIMEOUT receipts: 2', output)
            self.assertIn('Unreadable records: 0', output)
            self.assertIn(
                f'- task_id={task_no_final} started_at=2026-12-01T07:00:00Z '
                'ended_at=2026-12-01T07:02:00Z elapsed_s=120 planned=2 '
                'running_module=test_second finished=[test_first: NO_FINAL]',
                output,
            )
            self.assertIn(
                f'- task_id={task_error_failed} started_at=2026-12-01T08:00:00Z '
                'ended_at=2026-12-01T08:02:00Z elapsed_s=120 planned=4 '
                'running_module=test_hung '
                'finished=[test_err: ERROR, test_fail_line: FAILED, '
                'test_fail_counts: FAILED (failures=1, skipped=2)]',
                output,
            )
            self.assertNotIn(error_free_text, output)
            self.assertNotIn(failed_prefix_text, output)
            self.assertIn('- test_second: 1', output)
            self.assertIn('- test_hung: 1', output)

    def test_ok_suffix_final_is_normalized_and_counted(self):
        task_id = 'c' * 31 + '1'
        prefix_spaced = 'CUSTOM_OK_PREFIX_TEXT'
        prefix_compact = 'COMPACT_PREFIX'

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _write_task(state_dir, task_id, [
                _make_receipt(
                    task_id=task_id,
                    result='TIMEOUT',
                    started_at='2026-12-01T10:00:00Z',
                    ended_at='2026-12-01T10:02:00Z',
                    elapsed_s=120,
                    modules=['test_alpha', 'test_beta'],
                    final=[f'{prefix_spaced} OK', 'NO_FINAL'],
                ),
                _make_receipt(
                    task_id=task_id,
                    result='TIMEOUT',
                    started_at='2026-12-01T11:00:00Z',
                    ended_at='2026-12-01T11:05:00Z',
                    elapsed_s=300,
                    modules=['test_gamma', 'test_delta'],
                    final=[f'{prefix_compact}OK'],
                ),
            ])

            output = self._run_main(state_dir)

            self.assertIn('TIMEOUT receipts: 2', output)
            self.assertIn('Unreadable records: 0', output)
            self.assertIn(
                f'- task_id={task_id} started_at=2026-12-01T10:00:00Z '
                'ended_at=2026-12-01T10:02:00Z elapsed_s=120 planned=2 '
                'running_module=test_beta finished=[test_alpha: OK]',
                output,
            )
            self.assertIn(
                f'- task_id={task_id} started_at=2026-12-01T11:00:00Z '
                'ended_at=2026-12-01T11:05:00Z elapsed_s=300 planned=2 '
                'running_module=test_delta finished=[test_gamma: OK]',
                output,
            )
            self.assertNotIn(prefix_spaced, output)
            self.assertNotIn(prefix_compact, output)
            self.assertIn('- test_beta: 1', output)
            self.assertIn('- test_delta: 1', output)
            self.assertIn('- 60s-299s: 1', output)
            self.assertIn('- 300s-599s: 1', output)

    def test_mixed_valid_and_malformed_record_contributes_no_receipt(self):
        mixed_id = 'b' * 31 + '1'
        missing_task_id = 'b' * 31 + '2'

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _write_task(state_dir, mixed_id, [
                _make_receipt(
                    task_id=mixed_id,
                    result='TIMEOUT',
                    started_at='2026-12-01T09:00:00Z',
                    ended_at='2026-12-01T09:02:00Z',
                    elapsed_s=120,
                    modules=['test_should_not_appear'],
                    final=['TIMEOUT'],
                ),
                'not-a-dict',
            ])
            (state_dir / f'{missing_task_id}.json').write_text(
                json.dumps({
                    'schema_version': 2,
                    'remote_test_receipts': [
                        _make_receipt(
                            task_id=missing_task_id,
                            result='TIMEOUT',
                            started_at='2026-12-01T09:00:00Z',
                            ended_at='2026-12-01T09:02:00Z',
                            elapsed_s=120,
                            modules=['test_missing_record_task_id'],
                            final=['TIMEOUT'],
                        ),
                    ],
                }),
                encoding='utf-8',
            )

            output = self._run_main(state_dir)

            self.assertIn('TIMEOUT receipts: 0', output)
            self.assertIn('Unreadable records: 2', output)
            self.assertNotIn(mixed_id, output)
            self.assertNotIn(missing_task_id, output)
            self.assertNotIn('test_should_not_appear', output)
            self.assertNotIn('test_missing_record_task_id', output)

    def test_script_writes_nothing_to_state_dir_or_missing_dir(self):
        task_id = '0' * 32
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / 'state'
            state_dir.mkdir(mode=0o700)
            _write_task(state_dir, task_id, [
                _make_receipt(
                    task_id=task_id,
                    result='TIMEOUT',
                    started_at='2026-12-01T06:00:00Z',
                    ended_at='2026-12-01T06:01:00Z',
                    elapsed_s=60,
                    modules=['test_a', 'test_b'],
                    final=['OK'],
                ),
            ])

            before = {
                path.name: (path.stat().st_size, path.stat().st_mtime_ns, path.read_bytes())
                for path in sorted(state_dir.iterdir())
            }

            proc = subprocess.run(
                [sys.executable, str(_SCRIPT_PATH), '--state-dir', str(state_dir)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn(f'task_id={task_id}', proc.stdout)

            after = {
                path.name: (path.stat().st_size, path.stat().st_mtime_ns, path.read_bytes())
                for path in sorted(state_dir.iterdir())
            }
            self.assertEqual(before, after)

            missing_dir = root / 'does-not-exist'
            missing_output = self._run_main(missing_dir)
            self.assertFalse(missing_dir.exists())
            self.assertIn('TIMEOUT receipts: 0', missing_output)
            self.assertIn('Unreadable records: 0', missing_output)


if __name__ == '__main__':
    unittest.main()
