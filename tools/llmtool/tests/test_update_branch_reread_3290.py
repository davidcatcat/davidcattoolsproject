"""#3290: ``task update-branch`` re-reads the PR head before HEAD_UNCHANGED.

What runs for real: run_task_update_branch, the claim scan, pm_caller's session
resolution and the head re-read loop. What is injected: the Task store (a small
in-memory fake), the ``gh`` runner (a fake that records every call and replays
scripted ``pr view`` replies), the environment mapping, and the pause function
(replaced so no test sleeps). No network, no real ``gh``, no real Task store.

Test data (Owner #763 A): SHA digests of fixed prose only. No credential-shaped
strings.
"""

import hashlib
import io
import json
import subprocess
import unittest
from argparse import Namespace
from unittest.mock import patch

from llmtool import task_update_branch

PR = 3290
REPO = 'example-owner/example-repo'
PM_SESSION = 'pm-reread-fixture'
TASK_ID = 'a' * 32
OLD_HEAD = hashlib.sha1(b'reread fixture old head').hexdigest()
MID_HEAD = hashlib.sha1(b'reread fixture middle head').hexdigest()
NEW_HEAD = hashlib.sha1(b'reread fixture new head').hexdigest()
UNREADABLE = 'not a head'


class FakeStore:
    """Read-only store holding one Task owned by the caller and tied to the PR."""

    def task_ids(self):
        return [TASK_ID]

    def get(self, task_id):
        return {'task_id': task_id, 'pm_session_id': PM_SESSION,
                'published_pr': {'pr': PR, 'head_sha': OLD_HEAD}}


class FakeGh:
    """Records every gh call; ``view_heads`` are returned in order by pr view.

    A scripted value of ``None`` makes that view exit non-zero.
    """

    def __init__(self, view_heads):
        self.calls = []
        self.view_heads = list(view_heads)

    def __call__(self, args):
        self.calls.append(list(args))
        if args[:2] == ['pr', 'view']:
            head = self.view_heads.pop(0) if self.view_heads else UNREADABLE
            if head is None:
                return subprocess.CompletedProcess(['gh', *args], 1, stdout=b'', stderr=b'')
            return subprocess.CompletedProcess(
                ['gh', *args], 0, stdout=(head + '\n').encode(), stderr=b'')
        if args[:2] == ['pr', 'update-branch']:
            return subprocess.CompletedProcess(['gh', *args], 0, stdout=b'', stderr=b'')
        raise AssertionError('unexpected gh call: ' + ' '.join(args))

    def views(self):
        return [call for call in self.calls if call[:2] == ['pr', 'view']]

    def update_calls(self):
        return [call for call in self.calls if call[:2] == ['pr', 'update-branch']]


def _run(gh):
    """Run the command with the pause replaced; return (status, result, pauses)."""
    out = io.StringIO()
    pauses = []
    args = Namespace(pr=PR, pm_session=PM_SESSION)
    with patch.object(task_update_branch, '_pause', side_effect=pauses.append):
        status = task_update_branch.run_task_update_branch(
            args, store=FakeStore(), gh_runner=gh, stdout=out, environ={},
            repo_slug=REPO)
    lines = out.getvalue().splitlines()
    assert len(lines) == 1, lines
    return status, json.loads(lines[0]), pauses


class RereadTests(unittest.TestCase):
    def assert_one_update_and_repo_bound(self, gh):
        self.assertEqual(len(gh.update_calls()), 1)
        self.assertEqual(gh.update_calls()[0],
                         ['pr', 'update-branch', str(PR), '--repo', REPO])
        for call in gh.calls:
            with self.subTest(call=call):
                self.assertEqual(call[call.index('--repo') + 1], REPO)

    def test_the_count_and_pause_are_named_module_values(self):
        self.assertIsInstance(task_update_branch._REREAD_COUNT, int)
        self.assertGreaterEqual(task_update_branch._REREAD_COUNT, 1)
        total = task_update_branch._REREAD_COUNT * task_update_branch._REREAD_PAUSE_SECONDS
        self.assertLessEqual(total, 10)
        self.assertTrue(callable(task_update_branch._pause))

    def test_a_head_that_moves_on_the_second_reread_is_ok(self):
        # old read, first read after update, re-read 1 (still old), re-read 2 (moved)
        gh = FakeGh([OLD_HEAD, OLD_HEAD, OLD_HEAD, NEW_HEAD])
        status, result, pauses = _run(gh)
        self.assertEqual(status, 0)
        self.assertEqual(result, {'pr': PR, 'old_head': OLD_HEAD,
                                  'new_head': NEW_HEAD,
                                  'code': 'UPDATE_BRANCH_OK'})
        self.assertEqual(len(gh.views()), 4)
        self.assertEqual(len(pauses), 2)
        self.assert_one_update_and_repo_bound(gh)

    def test_a_head_that_moves_at_once_is_ok_without_a_pause(self):
        gh = FakeGh([OLD_HEAD, NEW_HEAD])
        status, result, pauses = _run(gh)
        self.assertEqual(status, 0)
        self.assertEqual(result['code'], 'UPDATE_BRANCH_OK')
        self.assertEqual(len(gh.views()), 2)
        self.assertEqual(pauses, [])
        self.assert_one_update_and_repo_bound(gh)

    def test_a_head_that_never_moves_is_unchanged_after_the_bounded_count(self):
        count = task_update_branch._REREAD_COUNT
        gh = FakeGh([OLD_HEAD] * (2 + count + 5))
        status, result, pauses = _run(gh)
        self.assertEqual(status, 0)
        self.assertEqual(result, {'pr': PR, 'old_head': OLD_HEAD,
                                  'new_head': OLD_HEAD,
                                  'code': 'UPDATE_BRANCH_HEAD_UNCHANGED'})
        # old read + first read after the update + the bounded re-reads
        self.assertEqual(len(gh.views()), 2 + count)
        self.assertEqual(len(pauses), count)
        self.assertTrue(all(p == task_update_branch._REREAD_PAUSE_SECONDS
                            for p in pauses))
        self.assert_one_update_and_repo_bound(gh)

    def test_an_unreadable_reread_ends_with_unchanged_and_the_last_readable_head(self):
        for bad in (UNREADABLE, '', None):
            with self.subTest(bad=bad):
                gh = FakeGh([OLD_HEAD, OLD_HEAD, bad, NEW_HEAD])
                status, result, pauses = _run(gh)
                self.assertEqual(status, 0)
                self.assertEqual(result['code'], 'UPDATE_BRANCH_HEAD_UNCHANGED')
                self.assertEqual(result['old_head'], OLD_HEAD)
                self.assertEqual(result['new_head'], OLD_HEAD)
                self.assertNotIn(NEW_HEAD, json.dumps(result))
                self.assertEqual(len(gh.views()), 3)
                self.assertEqual(len(pauses), 1)
                self.assert_one_update_and_repo_bound(gh)

    def test_an_unreadable_first_read_after_the_update_stays_unknown_after(self):
        gh = FakeGh([OLD_HEAD, UNREADABLE, NEW_HEAD])
        status, result, pauses = _run(gh)
        self.assertEqual(status, 1)
        self.assertEqual(result['code'], 'UPDATE_BRANCH_HEAD_UNKNOWN_AFTER')
        self.assertIsNone(result['new_head'])
        self.assertEqual(len(gh.views()), 2)
        self.assertEqual(pauses, [])
        self.assert_one_update_and_repo_bound(gh)

    def test_the_two_read_script_gives_unchanged_with_equal_heads(self):
        # The #3215 case: only two head reads are scripted (old, old).
        gh = FakeGh([OLD_HEAD, OLD_HEAD])
        status, result, _pauses = _run(gh)
        self.assertEqual(status, 0)
        self.assertEqual(result['code'], 'UPDATE_BRANCH_HEAD_UNCHANGED')
        self.assertEqual(result['old_head'], result['new_head'])
        self.assertEqual(len(gh.update_calls()), 1)

    def test_a_head_that_moves_to_a_different_head_each_read_stops_at_the_first_move(self):
        gh = FakeGh([OLD_HEAD, OLD_HEAD, MID_HEAD, NEW_HEAD])
        status, result, pauses = _run(gh)
        self.assertEqual(status, 0)
        self.assertEqual(result['code'], 'UPDATE_BRANCH_OK')
        self.assertEqual(result['new_head'], MID_HEAD)
        self.assertEqual(len(gh.views()), 3)
        self.assertEqual(len(pauses), 1)


if __name__ == '__main__':
    unittest.main()
