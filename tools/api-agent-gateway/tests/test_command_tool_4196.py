"""Opt-in shell commands through the gateway's normal request and audit path."""
import json
import os
import signal
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

from helpers import GatewayCase, reply, tool_call
from api_agent_gateway.agent import COMMAND_PROMPT, SYSTEM_PROMPT
from api_agent_gateway.command_test_guard import PROMPT_RULE, REFUSAL_CODE, REFUSAL_MESSAGE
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

    def test_test_runner_starts_refused_without_process(self):
        refused = [
            'python3 -m unittest tests.test_app',  # stdlib runner as module
            'python3 -Bm unittest discover -s tests',
            'pytest -q tests',  # pytest as program
            '/usr/bin/python3 -m pytest',  # pytest as module
            'make check', 'make -C tools/llmtool test', 'make',  # repo test/check targets
            'python3 tests/test_app.py', 'python3 src/app_test.py',  # test file to interpreter
            "python3 -c 'import unittest; unittest.main()'",  # program text bringing in unittest
            'cd src && python3 -m unittest',  # inside longer shell lines
            'PYTHONPATH=src python3 -m pytest -x',
            'echo start; pytest tests 2>&1 | tail -n 5',
            'ls || env A=1 timeout 60 python3 -m unittest',
            "sh -c 'make test'",
            'python3 \\\n-m unittest',  # backslash-newline continuation, as the shell reads it
            'make -C tools/llmtool -j 4', 'make -sj 4',  # job count is not a target: default target
            'cd . # select directory\npython3 -m unittest',  # a comment ends at the line end
            "python3 -c 'import os\nimport unittest'",  # a quoted newline stays in its word
            # Command text nested in a word, run by the shell (security review v93 F1):
            'output="$(python3 -m unittest 2>&1)"',  # quoted substitution in an assignment
            'echo "result: $(pytest -q)"',  # $( ) inside double quotes in an argument
            'echo "ran `make check`"',  # backtick form inside double quotes
            'cat <(python3 -m pytest)',  # process substitution
            'eval "python3 -m unittest"',  # command string handed to eval
            "bash <<< 'python3 -m unittest'",  # command string handed to a shell as input
            "echo 'pytest -q' | sh",
            "python3 <<< 'import unittest'",  # program text on the command line, as input
        ]
        allowed = ['grep -n import tests/test_app.py', 'cat tests/test_app.py', 'ls tests',
                   'grep -rn import tests', 'grep -n import \\\ntests/test_app.py',
                   'ls tests # python3 -m unittest', 'head -n 1 "$(ls tests/test_app.py)"']
        # Split into replies that stay within the gateway's per-reply tool call cap.
        batches = [refused[:9], refused[9:19], refused[19:], allowed]
        self.server.script = [reply(*(tool_call('run_command', command=c) for c in batch))
                              for batch in batches]
        with patch('api_agent_gateway.agent.subprocess.Popen', wraps=subprocess.Popen) as popen:
            code, result, audit = self.run_task(self.task(allow_commands=True))
        self.assertEqual(code, 0)
        # The patch is module-wide, so the CLI's own Git calls are counted too; keep shell starts.
        shells = [c.args[0][2] for c in popen.call_args_list if c.args[0][:2] == ['/bin/sh', '-c']]
        self.assertEqual(shells, allowed)
        self.assertEqual(result['commands'], allowed)
        tool_msgs = [json.loads(m['content']) for m in self.server.requests[-1]['messages']
                     if m['role'] == 'tool']
        self.assertEqual(tool_msgs[:len(refused)],
                         [{'error': REFUSAL_CODE, 'message': REFUSAL_MESSAGE}] * len(refused))
        self.assertEqual([m['output'] for m in tool_msgs[len(refused):][:2]],
                         ['1:' + self.files['tests/test_app.py'], self.files['tests/test_app.py']])
        self.assertTrue(all(m['exit_code'] == 0 for m in tool_msgs[len(refused):]))
        self.assert_audit_ok(audit, result)
        records = [json.loads(line) for line in Path(audit).read_text().splitlines()]
        calls = [r for r in records if r.get('tool') == 'run_command' and 'event' not in r]
        self.assertEqual([(r['ok'], r['code']) for r in calls],
                         [(False, REFUSAL_CODE)] * len(refused) + [(True, None)] * len(allowed))
        self.assertEqual([r['command'] for r in records if r.get('event') == 'command_end'], allowed)

    def test_heredoc_llmtool_coverage_tox_nox_refused_and_allowed(self):
        refused = [
            "python3 <<EOF\nimport unittest\nunittest.main()\nEOF",
            "python3 <<'EOF'\nimport pytest\nEOF",
            "python3 <<-'EOF'\n\timport unittest\n\tEOF",
            "sh <<EOF\npytest -q\nEOF",
            "bash <<-\"EOF\"\n\tpython3 -m unittest\n\tEOF",
            'llmtool check',
            'python3 -m llmtool check',
            'python3 tools/llmtool/llmtool.py check',
            'coverage run -m unittest',
            'tox -q',
            'nox -s tests',
        ]
        allowed = [
            "cat <<'EOF'\npython3 -m unittest\nEOF",
            "python3 <<EOF\nprint('ok')\nEOF",
            "sh <<-'EOF'\n\techo ok\n\tEOF",
            'llmtool task show',
            'python3 -m llmtool task show',
            'python3 tools/llmtool/llmtool.py task show',
            'coverage report',
        ]
        batches = ([refused[i:i + 8] for i in range(0, len(refused), 8)]
                   + [allowed[i:i + 8] for i in range(0, len(allowed), 8)])
        self.server.script = [reply(*(tool_call('run_command', command=c) for c in batch))
                              for batch in batches]
        with patch('api_agent_gateway.agent.subprocess.Popen', wraps=subprocess.Popen) as popen:
            code, result, audit = self.run_task(self.task(allow_commands=True))
        self.assertEqual(code, 0)
        shells = [c.args[0][2] for c in popen.call_args_list if c.args[0][:2] == ['/bin/sh', '-c']]
        self.assertEqual(shells, allowed)
        self.assertEqual(result['commands'], allowed)
        tool_msgs = [json.loads(m['content']) for m in self.server.requests[-1]['messages']
                     if m['role'] == 'tool']
        self.assertEqual(tool_msgs[:len(refused)],
                         [{'error': REFUSAL_CODE, 'message': REFUSAL_MESSAGE}] * len(refused))
        self.assertTrue(all('error' not in m for m in tool_msgs[len(refused):]))
        self.assert_audit_ok(audit, result)
        records = [json.loads(line) for line in Path(audit).read_text().splitlines()]
        calls = [r for r in records if r.get('tool') == 'run_command' and 'event' not in r]
        self.assertEqual([(r['ok'], r['code']) for r in calls[:len(refused)]],
                         [(False, REFUSAL_CODE)] * len(refused))
        self.assertEqual(len(calls), len(refused) + len(allowed))
        self.assertTrue(all(r['code'] != REFUSAL_CODE for r in calls[len(refused):]))
        self.assertEqual([r['command'] for r in records if r.get('event') == 'command_end'], allowed)

    def test_prompt_rule_only_with_command_tool(self):
        self.assertIn(PROMPT_RULE, COMMAND_PROMPT)
        self.assertNotIn(PROMPT_RULE, SYSTEM_PROMPT)
        self.assertNotIn('test', SYSTEM_PROMPT)
        self.run_task(self.task(allow_commands=True))
        self.assertEqual(self.server.requests[0]['messages'][0]['content'], COMMAND_PROMPT)
