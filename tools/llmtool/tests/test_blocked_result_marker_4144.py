"""Claude Developer stop markers take precedence over a deliverable diff."""

import contextlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from llmtool import start_failure, task_advance, task_status, worker_availability
import test_claude_route_wiring as wiring


setUpModule = wiring.setUpModule
tearDownModule = wiring.tearDownModule


class ClaudeBlockedResultTests(unittest.TestCase):
    def test_marker_stops_delivery_and_advance_leaves_edits_for_pm(self):
        for marker in ('BLOCKED:', 'SPEC_MISMATCH:'):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as root:
                reply = marker + ' Item two needs another file.'
                cli, store, args, registration, _, _, _, patches, runner = (
                    wiring.ClaudeRouteWiringTests()._setup(root=root))
                edited = Path(registration.root) / 'src.py'

                def stopped(route, request, **kwargs):
                    result = runner(route, request, **kwargs)
                    edited.write_text('partial = True\n', encoding='utf-8')
                    route.parsed_cli_result = {'type': 'result', 'result': reply}
                    return result

                with contextlib.ExitStack() as stack:
                    for item in patches:
                        stack.enter_context(item)
                    status = cli.run_task_claude_delegate(args, store=store, route_runner=stopped)
                    cli.run_task_direct_result_event.assert_not_called()
                self.assertEqual(status, 1)
                record = store.get(args.task_id)
                developer = record['developer']
                self.assertEqual(developer['state'], 'BLOCKED')
                self.assertEqual(developer['execution']['status'], 'BLOCKED')
                self.assertEqual(developer['error_code'], 'CLAUDE_BLOCKED_RESULT')
                self.assertIsNone(developer['artifact'])
                self.assertIsNone(developer['artifact_sha256'])
                self.assertEqual(developer['reported'], {'summary': reply})
                self.assertEqual(task_status.derive_state(record), 'BLOCKED')
                self.assertFalse(start_failure.record_checks(record).start_failure)
                self.assertFalse(start_failure.is_account_side_failure(developer))
                self.assertFalse(worker_availability.route_failure(record))
                self.assertEqual(edited.read_text(encoding='utf-8'), 'partial = True\n')

                outside = Mock(side_effect=AssertionError('unexpected external action'))
                d6 = {'root': root, 'dirty': True, 'result_head': developer['source_sha']}
                with patch.object(task_advance, '_d6_snapshot', return_value=d6):
                    result = task_advance.advance(
                        task_id=args.task_id, store=store, publish_git_runner=outside,
                        publish_gh_runner=outside, github_get=outside)
                outside.assert_not_called()
                self.assertEqual(result['step'], 'DEVELOPER_ATTENTION')
                cli._attach_advance_no_change_reply(result, store, args.task_id)
                self.assertEqual(result['developer_reported']['summary'], reply)
                self.assertEqual(edited.read_text(encoding='utf-8'), 'partial = True\n')

    def test_later_marker_and_partial_work_prose_still_deliver(self):
        reply = 'Changed src.py. Partial result.\nBLOCKED: item two is still blocked.'
        _, status, developer = wiring.ClaudeRouteWiringTests()._run_with_reply(reply)
        self.assertEqual(status, 0)
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertTrue(developer['artifact'])
        self.assertEqual(developer['reported'], {'summary': reply})
