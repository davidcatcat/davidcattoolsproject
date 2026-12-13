"""Opt-in shell commands through the gateway's normal request and audit path."""
import json
import os
import signal
import time
from pathlib import Path
from unittest.mock import patch

from helpers import GatewayCase, reply, tool_call
from api_agent_gateway.agent import SYSTEM_PROMPT
from api_agent_gateway.screen import PLACEHOLDER, Screener
from api_agent_gateway.tools import TOOL_SCHEMAS


class CommandTests(GatewayCase):
    def test_default_cannot_invoke_or_authorize_commands(self):
        task = self.task()
        self.server.script = [reply(tool_call('run_command', command='echo unexpected'))]
        code, result, _ = self.run_task(task)
        self.assertEqual(code, 0)
        self.assertNotIn('commands', result)
        first, second = self.server.requests
        self.assertEqual(first['tools'], TOOL_SCHEMAS)
        self.assertEqual(len(first['tools']), 5)
        self.assertEqual(first['messages'][0]['content'], SYSTEM_PROMPT)
        self.assertEqual(json.loads(second['messages'][-1]['content'])['error'], 'UNKNOWN_TOOL')
        _, result, _ = self.run_task(self.task(allow_commands=True), auth=self.auth_for(None, task))
        self.assertEqual(result['code'], 'RUN_AUTHORIZATION_INVALID')

    def test_exit_output_cap_and_ordered_records(self):
        task = self.task(allow_commands=True)
        task['budgets']['max_tool_result_bytes'] = 256
        commands = ['cat src/util.py', 'echo diagnostic >&2; exit 7', "printf '%02048d' 1"]
        self.server.script = [reply(*(tool_call('run_command', command=c) for c in commands))]
        code, result, audit = self.run_task(task)
        self.assertEqual(code, 0)
        self.assertEqual(result['commands'], commands)
        first, second = self.server.requests
        self.assertIn('run_command', [s['function']['name'] for s in first['tools']])
        self.assertNotIn('no shell', first['messages'][0]['content'])
        contents = [m['content'] for m in second['messages'] if m['role'] == 'tool']
        self.assertTrue(all(len(c.encode()) <= 256 for c in contents))
        ok, failed, large = map(json.loads, contents)
        self.assertEqual((ok['exit_code'], ok['output']), (0, self.files['src/util.py']))
        self.assertEqual((failed['exit_code'], failed['output']), (7, 'diagnostic\n'))
        self.assertTrue(large['truncated'])
        self.assertTrue(large['output'].startswith('000'))
        self.assert_audit_ok(audit, result)
        log = Path(audit).read_text()
        self.assertNotIn('X = 1', log)
        ends = [r for r in map(json.loads, log.splitlines()) if r.get('event') == 'command_end']
        self.assertEqual([r['command'] for r in ends], commands)
        self.assertEqual([r['exit_code'] for r in ends], [0, 7, 0])
        self.assertTrue(all('output' not in r for r in ends))

    def test_screen_output_before_serialization(self):
        # The existing literal screen accepts ordinary prose, including newlines.
        phrase = 'blue garden\nbench'
        Path(self.repo, 'src/util.py').write_text(phrase)
        self.server.script = [reply(tool_call('run_command', command='cat src/util.py'))]
        with patch('api_agent_gateway.cli.Screener', return_value=Screener([phrase])):
            code, _, _ = self.run_task(self.task(allow_commands=True))
        self.assertEqual(code, 0)
        self.assertNotIn('blue garden', self.server.all_text())
        self.assertEqual(json.loads(self.server.requests[1]['messages'][-1]['content'])['output'], PLACEHOLDER)

    def test_deadlines_stop_process_group(self):
        # The child blocks opening the FIFO until the group is killed.
        os.mkfifo(Path(self.repo, 'tests/block'))
        for wall in (True, False):
            with self.subTest(wall=wall):
                task = self.task(allow_commands=True)
                task['budgets']['max_wall_seconds'] = 5 if wall else 60
                ready = Path(self.repo, 'tests/ready')
                ready.unlink(missing_ok=True)
                now = time.time()

                def clock():
                    return now + (10 if ready.exists() else 0)

                command = 'cat < tests/block & echo $$ > tests/leader; touch tests/ready; wait'
                self.server.script = [reply(tool_call('run_command', command=command, timeout_seconds=8))]
                with patch('os.killpg', wraps=os.killpg) as kill:
                    code, result, audit = self.run_task(task, clock=clock)
                kill.assert_called_once_with(int(self.read('tests/leader')), signal.SIGKILL)
                self.assertEqual(result['commands'], [command])
                self.assert_audit_ok(audit, result)
                if wall:
                    self.assertEqual((code, result['code']), (6, 'WALL_TIME_EXCEEDED'))
                else:
                    self.assertEqual(code, 0)
                    msg = self.server.requests[-1]['messages'][-1]
                    self.assertTrue(json.loads(msg['content'])['timed_out'])
