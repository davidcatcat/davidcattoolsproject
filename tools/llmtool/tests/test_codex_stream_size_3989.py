"""Codex direct stdout is bounded by the longest event line (#3989)."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from llmtool import codex_direct_developer as direct


THREAD = '12345678-1234-4234-8234-123456789abc'
FINAL = dict(status='DONE', summary='updated', tests=['checked'],
             self_review='reviewed', blocked_reason=None)


def line(event):
    return json.dumps(event).encode() + b'\n'


PREFIX = (line(dict(type='thread.started', thread_id=THREAD))
          + line(dict(type='item.started', item=dict(type='command_execution')))
          + line(dict(type='turn.completed', usage=dict(input_tokens=7, output_tokens=5))))
FILL = line(dict(type='item.completed', item=dict(type='command_execution',
                                                 aggregated_output='x' * 4096)))
COUNT = 1024
LAST = line(dict(type='item.completed',
                 item=dict(type='agent_message', text=json.dumps(FINAL)))).rstrip(b'\n')
USAGE = dict(prompt_tokens=7, completion_tokens=5, total_tokens=12, tool_calls=1)


class CodexStreamSizeTests(unittest.TestCase):
    def run_stream(self, tail, exit_code=0):
        script = (
            'import sys\n'
            'out = sys.stdout.buffer\n'
            f'out.write({PREFIX!r})\n'
            f'for i in range({COUNT}): out.write({FILL!r})\n'
            f'out.write({tail!r})\n'
            'out.flush()\n'
            f'sys.exit({exit_code})\n')
        with tempfile.TemporaryDirectory() as root, \
                patch.object(direct.shutil, 'which', return_value=sys.executable), \
                patch.object(direct, '_argv', return_value=[sys.executable, '-c', script]), \
                patch.object(direct.worker_dispatch, 'authorize_dispatch'):
            return direct.run(root=root, prompt='stream test', model='test',
                              reasoning_effort='medium', dispatch_store=object(),
                              dispatch_task_id='stream-test', timeout=60)

    def test_large_stream_preserves_result_and_digest_without_final_lf(self):
        result = self.run_stream(LAST)
        raw = PREFIX + FILL * COUNT + LAST
        self.assertGreater(len(raw), 4 * 1024 * 1024)
        self.assertEqual(result.stdout_sha256, hashlib.sha256(raw).hexdigest())
        self.assertEqual(result.thread_id, THREAD)
        self.assertEqual(result.usage, USAGE)
        self.assertEqual(result.final_message, json.dumps(FINAL))
        self.assertEqual(dict(status=result.status, summary=result.summary,
                              tests=list(result.tests), self_review=result.self_review,
                              blocked_reason=result.blocked_reason), FINAL)

    def test_timeout_and_host_interrupt_keep_large_stream_observations(self):
        size = len(PREFIX) + len(FILL) * COUNT
        digest = hashlib.sha256(PREFIX + FILL * COUNT).hexdigest()

        class StopAfterOutput(direct._EventStream):
            received = 0

            def feed(self, chunk):
                super().feed(chunk)
                self.received += len(chunk)
                if self.received == size:
                    raise stop

        with patch.object(direct, '_EventStream', StopAfterOutput):
            stop = subprocess.TimeoutExpired('codex', 60)
            with self.assertRaises(direct.DirectCodexError) as caught:
                self.run_stream(b'')
            error = caught.exception
            self.assertEqual(error.direct_codex_code, 'CODEX_TIMEOUT')
            self.assertEqual(error.native_session_id, THREAD)
            self.assertEqual(error.usage, USAGE)
            self.assertEqual(error.stdout_sha256, digest)

            stop = KeyboardInterrupt()
            with self.assertRaises(KeyboardInterrupt) as interrupted:
                self.run_stream(b'')
            facts = interrupted.exception._llmtool_direct_codex_execution
            self.assertEqual(facts['native_session_id'], THREAD)
            self.assertEqual(facts['usage'], USAGE)
            self.assertEqual(facts['stdout_sha256'], digest)

    def test_nonzero_exit_uses_newest_report(self):
        exhausted = line(dict(rate_limits=dict(primary=dict(used_percent=100))))
        newer = line(dict(item=dict(rate_limits=dict(primary=dict(used_percent=10)))))
        for tail, expected in ((exhausted + FILL, 'CODEX_QUOTA_EXHAUSTED'),
                               (exhausted + newer, 'CODEX_EXIT_NONZERO')):
            with self.assertRaises(direct.DirectCodexError) as caught:
                self.run_stream(tail, exit_code=1)
            self.assertEqual(caught.exception.direct_codex_code, expected)
