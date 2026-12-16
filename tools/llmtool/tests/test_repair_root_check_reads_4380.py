"""Count real store reads for the repair ROOT guard, without timing it."""
import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from llmtool import task_advance, task_store, task_submission_cli, trust
from llmtool.cli import parser_for_cli


class RepairRootReadsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': '', 'CODEX_THREAD_ID': ''})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(trust.PROJECT_ENV, None)
        self.store = task_store.TaskStore(Path(temp.name).resolve() / 'tasks').for_command()
        self.session = str(uuid4())
        self.plain = 'a' * 32
        self.repair = 'b' * 32
        self.root = 'f' * 32
        self.create(self.plain)
        self.create(self.repair)
        self.create(self.root, self.repair)

    def create(self, task_id, repair_id=None):
        request = 'Synthetic repair ROOT check'
        record = task_submission_cli._record(
            task_id, task_store.new_id(), 'pm-' + self.session, 'pm', request,
            request_sha=hashlib.sha256(request.encode()).hexdigest())
        if repair_id is not None:
            record['review_repair_claims'] = [{
                'executor_task': 'repair-check', 'pr': 17, 'head_sha': 'a' * 40,
                'version': 1, 'attempt': 1, 'family': 'pr-17', 'state': 'CLAIMED',
                'repair_task_id': repair_id, 'comment_id': None,
                'packet_sha256': hashlib.sha256(b'packet').hexdigest(),
                'claimed_at': '2026-12-16T00:00:00Z',
            }]
        self.store.create(record)

    def test_only_matching_root_gets_a_full_read(self):
        for index in range(32):
            self.create(f'{index:032x}', task_store.new_id() if index % 2 else None)
        for task_id in (self.plain, self.repair):
            with self.subTest(task_id=task_id), \
                    patch.object(self.store, '_read_raw_at', wraps=self.store._read_raw_at) as raw, \
                    patch.object(self.store, '_validated_read',
                                 wraps=self.store._validated_read) as full:
                refusal = task_submission_cli._repair_root_task_refusal(self.store, task_id)
                self.assertEqual(raw.call_count, 34)
                validated = [call.args[0]['task_id'] for call in full.call_args_list]
                if task_id == self.plain:
                    self.assertIsNone(refusal)
                    self.assertEqual(validated, [])
                else:
                    self.assertEqual(refusal['codes'], ['REPAIR_ROOT_TASK_REQUIRED'])
                    self.assertEqual(refusal['root_task_id'], self.root)
                    self.assertEqual(validated, [self.root])

    def assert_advance_refused(self):
        args = parser_for_cli().parse_args([
            'task', 'advance', self.repair, '--pm-session', self.session])
        out = io.StringIO()
        with patch.object(task_advance, 'advance') as advance, redirect_stdout(out):
            code = task_submission_cli.run_task_advance(args, store=self.store)
        advance.assert_not_called()
        self.assertNotEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())['codes'], ['REPAIR_COUNT_UNAVAILABLE'])

    def test_unreadable_root_stops_advance(self):
        (self.store.root / (self.root + '.json')).chmod(0o644)
        self.assert_advance_refused()

    def test_malformed_claim_stops_advance_even_with_valid_digest(self):
        record = self.store.get(self.root)
        record['review_repair_claims'][0]['attempt'] = 0
        record['record_sha256'] = task_store._digest(record)
        (self.store.root / (self.root + '.json')).write_bytes(task_store._json_bytes(record))
        self.assert_advance_refused()
