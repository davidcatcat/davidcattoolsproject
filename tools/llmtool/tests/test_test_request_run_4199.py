"""One supervisor request with SSH replaced at the transport boundary."""

import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from llmtool import remote_run_dir as dirs
from llmtool import test_request_record as record
from llmtool import test_request_run as runner


_TRACE_LAUNCHES = """
import json, subprocess, sys
class TracedProcess(subprocess.Popen):
    def __init__(self, args, **kwargs):
        print(json.dumps(args), file=sys.stderr)
        super().__init__(args, **kwargs)
subprocess.Popen = TracedProcess
"""


def file_entry(name, content, status='added'):
    return dict(path=name, status=status, kind='file', size=len(content),
                executable=False, content_b64=base64.b64encode(content).decode())


def command(text, status=0, cwd='.'):
    return dict(argv=[sys.executable, '-c',
                      'import sys; print(sys.argv[1]); sys.exit(int(sys.argv[2]))',
                      text, str(status)], cwd=cwd)


class RequestTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.sha = 'a' * 40
        self.source = '/tmp/llmtool-run-dir.' + 'b' * 32 + '/files'
        self.entries = [file_entry('old', b'changed', 'changed'),
                        file_entry('sub/new', b'added'),
                        dict(path='gone', status='removed', kind='file', size=1)]
        self.calls = []
        self.fail = None
        self.options = dict(
            head_sha=self.sha, directory=self.source,
            run_place=dict(user='worker', host='source.example', repo_path='/repo'),
            test_place=dict(user='tester', host='tests.example', repo_path='/mirror',
                            base=str(self.base)),
            write_paths=['old', 'sub/new', 'gone'], test_commands=[command('done')],
            timeout=60, limit=100, dirs=dirs, summarize=record.summarize_test_request,
            run_transport=self.transport, test_transport=self.transport)

    def transport(self, argv, script, timeout):
        target = argv[argv.index('--') + 1]
        args = argv[argv.index('-') + 1:]
        op = args[0]
        self.calls.append((target, op))
        if op == 'collect':
            self.collection = args[2:6]
            reply = dict(ok=True, entries=self.entries)
            if self.fail == op:
                reply = dict(ok=False, code='COLLECT_FAILED')
        elif op == 'prepare':
            self.work = Path(args[3])
            self.commit = args[4:6]
            self.work.mkdir(parents=True, mode=0o700)
            (self.work / 'base').write_bytes(b'original')
            (self.work / 'old').write_bytes(b'old')
            (self.work / 'gone').write_bytes(b'x')
            reply = dict(ok=True, directory=str(self.work), commit=args[5])
            if self.fail == op:
                reply = dict(ok=False, code='PREPARE_FAILED')
        elif op == 'tests':
            if self.fail == op:
                raise OSError
            # Run the actual stdin program against the simulated checkout.
            process = subprocess.run([sys.executable, '-I', '-', *args],
                                     input=(_TRACE_LAUNCHES + script).encode(),
                                     capture_output=True, timeout=timeout)
            self.launched = [json.loads(line) for line in process.stderr.splitlines()]
            return process
        elif op == 'remove' and Path(args[3]) == self.work:
            shutil.rmtree(self.work.parent)
            reply = dict(ok=True, state='REMOVED')
        else:
            raise AssertionError(op)
        return subprocess.CompletedProcess(argv, 0, json.dumps(reply).encode())

    def request(self, **options):
        return runner.run_test_request(**(self.options | options))

    def check_calls(self, *operations):
        self.assertEqual(self.calls, [('worker@source.example', 'collect')] +
                         [('tester@tests.example', op) for op in operations])
        self.assertEqual(self.collection, ['/tmp', self.source, '/repo', self.sha])
        self.assertEqual(list(self.base.iterdir()), [])

    def test_tree_and_order_and_record(self):
        inspect = dict(cwd='.', argv=[sys.executable, '-c', """
from pathlib import Path
print(Path('base').read_text(), Path('old').read_text(), Path('gone').exists())
"""])
        read = dict(cwd='sub', argv=[sys.executable, '-c',
                                     "from pathlib import Path; print(Path('new').read_text())"])
        response, pair = self.request(test_commands=[inspect, read])
        self.check_calls('prepare', 'tests', 'remove')
        self.assertEqual(self.commit, ['/mirror', self.sha])
        self.assertEqual(self.launched, [inspect['argv'], read['argv']])
        output = b'original changed False\nadded\n'
        self.assertEqual(response, dict(exit_code=0, excerpt=output.decode()))
        self.assertEqual(pair, (0, hashlib.sha256(output).hexdigest()))
        self.assertTrue(record.validate_test_request_record(
            record.build_test_request_record([pair])))

    def test_stop_on_failure_and_screen_only_tail(self):
        commands = [command('first'), command('second', 7), command('third')]
        with mock.patch.object(runner, '_screen', return_value='screened') as screen:
            response, pair = self.request(test_commands=commands, limit=4)
        self.check_calls('prepare', 'tests', 'remove')
        screen.assert_called_once_with('ond\n')
        self.assertEqual(self.launched, [c['argv'] for c in commands[:2]])
        self.assertEqual(response, dict(exit_code=7, excerpt='screened'))
        self.assertEqual(pair, (7, hashlib.sha256(b'first\nsecond\n').hexdigest()))

    def test_sensitive_excerpt_withheld(self):
        with mock.patch.object(runner.test_output_excerpts, '_emitted_json_sensitive',
                               return_value=True) as check:
            response, _ = self.request()
        check.assert_called_once_with('done\n')
        self.assertEqual(response, dict(exit_code=0, excerpt=''))
        self.check_calls('prepare', 'tests', 'remove')

    def test_refusals_never_contact_test_place_or_remove_source(self):
        for options, code in [
                (dict(write_paths=['old']), 'REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS'),
                (dict(max_file_bytes=2), 'ANSWER_MALFORMED'),
                (dict(max_entries=1), 'ANSWER_MALFORMED')]:
            with self.subTest(options=options):
                self.calls.clear()
                self.assertEqual(self.request(**options), (code, None))
                self.check_calls()
        self.calls.clear()
        self.fail = 'collect'
        self.assertEqual(self.request(), ('COLLECT_FAILED', None))
        self.check_calls()

    def test_history_allowance_does_not_relax_the_set_screen(self):
        history = dict(log=b'log data', diff=b'diff data')
        self.entries.extend(file_entry('.llmtool-history/' + name, data)
                            for name, data in history.items())
        self.assertEqual(self.request(history_files=history, max_file_bytes=6),
                         ('REMOTE_RESULT_FILE_TOO_LARGE', None))
        self.check_calls()

    def test_prepare_and_execution_errors_clean_up(self):
        for op, code, steps in [('prepare', 'PREPARE_FAILED', ['prepare']),
                                ('tests', 'CONNECTION_FAILED', ['prepare', 'tests'])]:
            with self.subTest(op=op):
                self.calls.clear()
                self.fail = op
                self.assertEqual(self.request(), (code, None))
                self.check_calls(*steps, 'remove')

    def test_only_offer_names_this_runner(self):
        own = Path(runner.__file__).resolve()
        self.assertEqual([p for p in own.parent.rglob('*.py')
                          if p != own and own.stem in p.read_text(encoding='utf-8')],
                         [own.with_name('test_request_offer.py')])
