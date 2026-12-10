"""#3965: end an OPEN Task as CLOSED after the Owner had its PR merged outside.

The fixtures hold only Task IDs, PR and comment numbers, SHAs and an example
repository URL. GitHub is supplied by an injected reader; no network is used.
"""

import argparse
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import task_advance, task_completion
from llmtool import task_submission_cli as cli
from llmtool.task_store import TaskStore, new_id, record_lineage

PR = 3965
HEAD = 'a' * 40
MERGE = 'b' * 40
OTHER = 'c' * 40
PM = 'pm-delivered-outside-test'
STAMP = '2026-02-02T03:04:05Z'
EARLIER = '2026-02-01T00:00:00Z'
SLUG = 'example/repository'
OWNER_REF = f'https://github.com/{SLUG}/issues/77#issuecomment-123456'


def comment(head=HEAD, pr=PR, url=OWNER_REF):
    return {'body': f'{task_advance._OWNER_ACCEPTANCE_MARKER}\nPR #{pr} at {head}',
            'html_url': url, 'created_at': STAMP, 'updated_at': STAMP,
            'user': {'login': 'owner', 'type': 'User'}}


def commit(head=HEAD):
    return {'commit': {'author': {'date': EARLIER}, 'committer': {'date': EARLIER}}}


class Reader:
    """The two GitHub reads of the command, with one overridable PR response."""

    def __init__(self, pr=None):
        self.pr = pr if pr is not None else {
            'number': PR, 'merged': True, 'merge_commit_sha': MERGE,
            'head': {'sha': HEAD}}

    def __call__(self, path):
        if path == f'pulls/{PR}':
            return self.pr
        if path == 'issues/comments/123456':
            return comment()
        if path == f'commits/{HEAD}':
            return commit()
        raise AssertionError('unexpected GitHub read')


class DeliveredOutsideCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')

    def task(self, session=PM):
        request = 'Bounded delivered-outside test Task.'
        record = cli._record(new_id(), new_id(), session, 'pm-profile', request,
                             state='PM_RESPONDED', provider_type='openai-compatible',
                             model='pm-model', backend='NO_NATIVE_SESSION_ID_EXPOSED',
                             request_sha=hashlib.sha256(request.encode()).hexdigest())
        record.update(pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                                        'base_url': None}, response='PM reply.')
        self.store.create(record)
        return record['task_id']

    def published(self, task_id=None, pr=PR, head=HEAD):
        task_id = self.task() if task_id is None else task_id
        self.store.record_published_pr(task_id, pr, head)
        return task_id

    def run_command(self, task_id, owner_ref=OWNER_REF, reader=None):
        out = io.StringIO()
        args = SimpleNamespace(task_id=task_id, owner_ref=owner_ref, pm_session=PM)
        with patch.object(task_completion, '_trusted_slug', return_value=SLUG), \
                patch.object(task_advance.github_identity, 'owner_login',
                             return_value='owner'), \
                patch.object(task_advance.github_identity, 'ai_login',
                             return_value='relay'):
            code = cli.run_task_delivered_outside(
                args, store=self.store, stdout=out,
                github_get=reader or Reader())
        return code, json.loads(out.getvalue())

    def digest(self, task_id):
        return self.store.get(task_id)['record_sha256']


class SuccessTests(DeliveredOutsideCase):
    def test_merged_published_head_ends_the_task_closed_with_readable_evidence(self):
        task_id = self.published()
        code, out = self.run_command(task_id)
        self.assertEqual(code, 0)
        self.assertEqual((out['state'], out['pr'], out['merge_sha'], out['owner_ref']),
                         ('CLOSED', PR, MERGE, OWNER_REF))
        record = self.store.get(task_id)
        self.assertEqual(record['lineage']['state'], 'CLOSED')
        self.assertEqual(record['lineage']['reason'],
                         f'delivered outside llmtool: PR #{PR} merged at {MERGE}; '
                         f'Owner reference {OWNER_REF}')
        event = record['completion_events'][-1]
        self.assertEqual((event['source'], event['issue_number'], event['merge_sha']),
                         ('GITHUB', PR, MERGE))
        shown = cli._task_view(record)
        self.assertEqual(shown['published_pr']['pr'], PR)
        self.assertEqual(shown['lineage']['state'], 'CLOSED')

    def test_last_child_closes_the_parked_root_when_an_earlier_sibling_stopped(self):
        root = self.task()
        record_lineage(self.store, root, {
            'lineage_id': root, 'kind': 'root', 'parent': None, 'replaces': [],
            'state': 'PARKED', 'reason': 'split', 'base_sha': None, 'recorded_at': STAMP})
        line = {'lineage_id': root, 'kind': 'child', 'parent': root, 'replaces': [],
                'state': 'OPEN', 'reason': None, 'base_sha': HEAD, 'recorded_at': STAMP}
        earlier = self.task()
        record_lineage(self.store, earlier, dict(line))
        record_lineage(self.store, earlier, dict(line, state='STOPPED',
                                                 reason='superseded'))
        child = self.published(self.task())
        record_lineage(self.store, child, dict(line, replaces=[earlier]))
        code, out = self.run_command(child)
        self.assertEqual(code, 0)
        self.assertEqual(out['root'], {'task_id': root, 'state': 'CLOSED',
                                       'owner_notice': None})
        self.assertEqual(self.store.get(earlier)['lineage']['state'], 'STOPPED')
        self.assertEqual(self.store.get(child)['lineage']['state'], 'CLOSED')
        self.assertEqual(self.store.get(root)['lineage']['state'], 'CLOSED')


class RefusalTests(DeliveredOutsideCase):
    def assert_refused(self, code, owner_ref=OWNER_REF, reader=None):
        task_id = self.published()
        before = self.digest(task_id)
        got, out = self.run_command(task_id, owner_ref=owner_ref, reader=reader)
        self.assertEqual((got, out), (1, {'code': code}))
        self.assertEqual(self.digest(task_id), before)

    def test_refuses_an_unmerged_published_pr(self):
        self.assert_refused('DELIVERED_OUTSIDE_NOT_MERGED', reader=Reader({
            'number': PR, 'merged': False, 'merge_commit_sha': None,
            'head': {'sha': HEAD}}))

    def test_refuses_a_merged_pr_whose_head_is_not_the_recorded_one(self):
        self.assert_refused('DELIVERED_OUTSIDE_HEAD_MISMATCH', reader=Reader({
            'number': PR, 'merged': True, 'merge_commit_sha': MERGE,
            'head': {'sha': OTHER}}))

    def test_refuses_a_missing_or_invalid_owner_reference(self):
        for owner_ref in (None, 'not-a-relayed-decision-link'):
            with self.subTest(owner_ref=owner_ref):
                self.assert_refused('DELIVERED_OUTSIDE_OWNER_REF_INVALID',
                                    owner_ref=owner_ref)

    def test_refuses_another_pm_session(self):
        task_id = self.published()
        before = self.digest(task_id)
        out = io.StringIO()
        args = SimpleNamespace(task_id=task_id, owner_ref=OWNER_REF,
                               pm_session='pm-someone-else')
        code = cli.run_task_delivered_outside(args, store=self.store, stdout=out,
                                              github_get=Reader())
        self.assertEqual((code, json.loads(out.getvalue())),
                         (1, {'code': 'DELIVERED_OUTSIDE_PM_SESSION_DENIED'}))
        self.assertEqual(self.digest(task_id), before)


class ParserTests(unittest.TestCase):
    def test_parser_registers_the_command(self):
        parser = argparse.ArgumentParser()
        actions = parser.add_subparsers(dest='action')
        cli.add_task_submission_parsers(actions)
        args = parser.parse_args(['delivered-outside', 'f' * 32,
                                  '--owner-ref', OWNER_REF, '--pm-session', PM])
        self.assertEqual((args.action, args.task_id, args.owner_ref, args.pm_session),
                         ('delivered-outside', 'f' * 32, OWNER_REF, PM))
        with self.assertRaises(SystemExit), patch('sys.stderr', new_callable=io.StringIO):
            parser.parse_args(['delivered-outside', 'f' * 32, '--pm-session', PM])


if __name__ == '__main__':
    unittest.main()
