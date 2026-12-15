"""Exercise the host script with a stand-in clock and no child processes."""

import hashlib
import json
import math
import os
import re
import subprocess
import textwrap
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

from llmtool import remote_test


class SessionDeadlineTests(unittest.TestCase):
    def run_script(self, status):
        script = remote_test._REMOTE_SCRIPT
        sha = 'a' * 40
        modules = ['test_first', 'test_second']
        argv = ['-', sha, sha, '/srv/repo', 'python3', '1739', *modules]
        clock = mock.Mock(return_value=0)
        budgets = []

        def run(command, **kwargs):
            self.assertIn('-v', command)
            budgets.append(int(command[command.index('--kill-after=2s') + 1]))
            if len(budgets) == 1:
                clock.return_value = 240
                return subprocess.CompletedProcess(
                    command, 0, b'', b'Ran 1 test in 240s\n\nOK\n')
            progress = (b'test_done (test_second.Case) ... ok\n'
                        b'test_wait (test_second.Case.test_wait) ... ')
            if status == 1:
                progress += b'FAIL\nRan 2 tests in 1s\nFAILED (failures=1)\n'
            else:
                clock.return_value += budgets[-1]
            return subprocess.CompletedProcess(command, status, b'', progress)

        # Retain argument validation, both command wrappers, the test loop
        # and receipt construction. Omit host setup and filesystem operations.
        source = '\n'.join((
            script[script.index('if len(sys.argv)'):script.index('def open_lock')],
            script[script.index('def final_line'):script.index('try: lock_fd')],
            'work="/srv/work"',
            textwrap.dedent(script[script.index('            stage="tests"'):
                                   script.index('        finally:\n            if work:')]),
            script[script.index('ended=datetime'):script.index('if len(raw)>32768')],
        ))
        state = dict(sys=SimpleNamespace(argv=argv), re=re, math=math, os=os,
                     time=SimpleNamespace(monotonic=clock), datetime=datetime,
                     timezone=timezone, json=json, hashlib=hashlib,
                     subprocess=SimpleNamespace(run=run, PIPE=subprocess.PIPE,
                                                TimeoutExpired=subprocess.TimeoutExpired),
                     mark=mock.Mock(), mark_module=mock.Mock(), failed_outputs=[])
        exec(compile(source, '<session deadline>', 'exec'), state)
        receipt = remote_test._validate_remote_receipt(
            state['raw'], sha=sha, modules=modules)
        self.assertIsNotNone(receipt)
        return budgets, receipt

    def test_slow_module_finishes_and_next_failure_stays_fail(self):
        budgets, receipt = self.run_script(1)
        self.assertGreater(budgets[0], 240)
        self.assertEqual(budgets[1], budgets[0] - 240)
        self.assertEqual(receipt['final'][0], 'OK')
        self.assertEqual(receipt['result'], 'FAIL')
        self.assertEqual(receipt['failures'], ['test_second'])

    def test_timeout_identifies_last_started_test_after_term_or_kill(self):
        for status in (124, 137, -9):
            with self.subTest(status=status):
                _, receipt = self.run_script(status)
                self.assertEqual((receipt['result'], receipt['exit_code']), ('TIMEOUT', 124))
                self.assertEqual(receipt['failures'], ['test_second'])
                self.assertEqual(receipt['failure_excerpt'], 'TIMEOUT test_second Case test_wait')
