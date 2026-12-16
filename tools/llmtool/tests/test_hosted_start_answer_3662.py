"""#3662 P1: exercise the sender with a stand-in for gh, without starting a run."""

import io
import json
import os
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from llmtool import remote_test as rt


class HostedStartAnswerTests(unittest.TestCase):
    def check_answer(self, code, stdout, expected, stderr=b'', *, legacy=None):
        args = ('a' * 40, 'main', ['test_a', 'test_b'], 'b' * 32)
        legacy = legacy or ('DISPATCHED' if code == 0 else 'UNCONFIRMED')
        proc = mock.Mock()
        # Empty closed pipes give real selector readiness. Supply the bounded
        # chunks at read time so even oversized replies need no writer thread.
        chunks = {}
        for name, data in [('stdout', stdout), ('stderr', stderr)]:
            reader, writer = os.pipe()
            os.close(writer)
            stream = os.fdopen(reader, 'rb')
            self.addCleanup(stream.close)
            setattr(proc, name, stream)
            chunks[reader] = io.BytesIO(data)
        proc.wait.return_value = proc.poll.return_value = code
        if code is None:
            proc.wait.side_effect = [subprocess.TimeoutExpired('gh', 10), -9]
        output = io.StringIO()
        with (mock.patch.object(rt.ai_github_exec, 'verified_ai_env', return_value={}),
              mock.patch.object(rt.shutil, 'which', return_value='/bin/gh'),
              mock.patch.object(rt, '_trusted_slug', return_value='example/project'),
              mock.patch.object(rt.subprocess, 'Popen', return_value=proc) as popen,
              mock.patch.object(rt.os, 'read', side_effect=lambda fd, n: chunks[fd].read(n)),
              mock.patch.object(rt.os, 'killpg'),
              redirect_stdout(output), redirect_stderr(output)):
            result = rt._hosted_dispatch_answer(*args)
        self.assertEqual(output.getvalue(), '')
        self.assertEqual(result, (legacy, expected))
        self.assertEqual(rt._hosted_dispatch(*args, post=lambda *_: result), legacy)
        popen.assert_called_once()
        self.assertEqual(popen.call_args.args[0], [
            '/bin/gh', 'api', '--method', 'POST',
            '-H', 'Accept: application/vnd.github+json',
            '-H', 'X-GitHub-Api-Version: 2022-11-28',
            '--input', '-',
            'repos/example/project/actions/workflows/llmtool-remote-test.yml/dispatches',
        ])
        proc.stdin.write.assert_called_once()
        self.assertEqual(json.loads(proc.stdin.write.call_args.args[0]), {
            'ref': 'main', 'inputs': {'sha': args[0], 'ref': args[1],
                                      'modules': 'test_a test_b', 'nonce': args[3]},
        })

    def test_accepted(self):
        self.check_answer(0, b'{"workflow_run_id":42,"run_url":"discard","html_url":"discard"}',
                          ('ACCEPTED', None, 42), b'discard')
        for body in (b'', b'{}'):
            self.check_answer(0, body, ('ACCEPTED', None, None))

    def test_identity_and_unreadable_success(self):
        for value in (True, False, 0, -1, 1.5, '42', None, [], {}):
            with self.subTest(value=value):
                self.check_answer(0, json.dumps({'workflow_run_id': value}).encode(),
                                  ('NO_ANSWER', None, None))
        for body in (b'{"workflow_run_id":42', b'\xff', b'[]',
                     b'{"workflow_run_id":42,"workflow_run_id":43}'):
            self.check_answer(0, body, ('NO_ANSWER', None, None))

    def test_refusal_reasons_come_from_message(self):
        for message, reason in [
                ('This workflow is disabled.', 'WORKFLOW_DISABLED'),
                ('Not Found', 'WORKFLOW_NOT_FOUND'),
                ('No ref found for main', 'WORKFLOW_NOT_FOUND'),
                ('Unexpected inputs provided: discard', 'INPUT_REFUSED'),
                ("Required input 'discard' not provided", 'INPUT_REFUSED'),
                ('Resource not accessible by integration', 'OTHER')]:
            with self.subTest(reason=reason):
                body = json.dumps({'message': message, 'status': '422',
                                   'documentation_url': 'discard'}).encode()
                self.check_answer(1, body, ('REFUSED', reason, None))
        self.check_answer(1, b'{"message":"Not Found"}',
                          ('REFUSED', 'WORKFLOW_NOT_FOUND', None), b'gh: Not Found (HTTP 404)\n')

    def test_uncertain_failure_and_limits(self):
        unknown = ('NO_ANSWER', None, None)
        for code, body in [(1, b''), (1, b'{"message":"Not Found"}'),
                           (1, b'{"status":404}'), (1, b'{"status":422,"message":'),
                           (1, b'{"status":503,"message":"Not Found"}'),
                           (-9, b'{"status":404,"message":"Not Found"}'),
                           (None, b'{"workflow_run_id":42}')]:
            self.check_answer(code, body, unknown)
        large = b' ' * 65537
        self.check_answer(0, b'{}' + large, unknown, legacy='UNCONFIRMED')
        self.check_answer(0, b'', unknown, large, legacy='UNCONFIRMED')

    def test_legacy_stand_ins(self):
        for reply, expected in [(True, 'DISPATCHED'), (None, 'DISPATCHED'),
                                (False, 'UNCONFIRMED'), ('UNCONFIRMED', 'UNCONFIRMED')]:
            self.assertEqual(rt._hosted_dispatch(
                'a' * 40, 'main', ['test_a'], 'b' * 32, post=lambda *_: reply), expected)
