"""Tests for security-review FAIL repair lookup and policy integration (#3802).

No test here holds a credential-shaped string: all values are synthetic Task,
claim, event and finding shapes. Nothing writes outside a temporary directory,
runs a subprocess or touches the network.
"""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

from llmtool import repair_policy, review_repair, review_result
from llmtool.errors import LLMToolError

import review_trust_fixture
import worker_policy_fixture


TASK = 'a' * 32
RUN = 'b' * 32
HEAD = 'c' * 40
OTHER_HEAD = 'e' * 40
CONTRACT = 'd' * 64
EXECUTOR = 'executor-d6'
OTHER_EXECUTOR = 'other-d6'
PR = 42
OTHER_PR = 99
TEXT_HASH = '0123456789abcdef' * 4


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


class TempTaskStore:
    """Persistent TaskStore fake in a temporary directory."""

    def __init__(self, root, record):
        self.root = Path(root)
        records = record if isinstance(record, (list, tuple)) else [record]
        for index, item in enumerate(records):
            self._write_record(item, is_primary=(index == 0))

    def _write_record(self, item, is_primary=False):
        if is_primary:
            (self.root / 'task.json').write_text(json.dumps(item), encoding='utf-8')
        elif isinstance(item, dict) and 'task_id' in item:
            (self.root / f"{item['task_id']}.json").write_text(
                json.dumps(item), encoding='utf-8')

    def task_ids(self):
        ids = []
        primary = self.root / 'task.json'
        if primary.exists():
            data = json.loads(primary.read_text(encoding='utf-8'))
            if isinstance(data, dict) and 'task_id' in data:
                ids.append(data['task_id'])
        for p in sorted(self.root.glob('*.json')):
            if p.stem != 'task' and p.stem not in ids:
                ids.append(p.stem)
        return ids

    def get(self, task_id):
        path = self.root / f'{task_id}.json'
        if path.exists():
            return json.loads(path.read_text(encoding='utf-8'))
        primary = self.root / 'task.json'
        if primary.exists():
            data = json.loads(primary.read_text(encoding='utf-8'))
            if isinstance(data, dict) and data.get('task_id') == task_id:
                return data
        raise KeyError(task_id)

    def compare_and_update(self, task_id, *, expected, **changes):
        record = self.get(task_id)
        if any(record.get(key) != value for key, value in expected.items()):
            raise RuntimeError('conflict')
        record.update(changes)
        record['record_sha256'] = _record_sha(record)
        path = self.root / f'{task_id}.json'
        if not path.exists():
            path = self.root / 'task.json'
        path.write_text(json.dumps(record), encoding='utf-8')
        return record


def _record_sha(record):
    return hashlib.sha256(json.dumps(
        {key: value for key, value in record.items() if key != 'record_sha256'},
        sort_keys=True).encode('utf-8')).hexdigest()


def _security_verdict_text(*, version=91, head=HEAD, status='FAIL',
                           finding='Finding: F1 [High] tools/llmtool/llmtool/review_repair.py:10 fix security check'):
    marker = 'FIX' if status == 'FAIL' else status
    lines = [
        f'<!-- activity: type=security_review_verdict actor=Codex target=PM status={marker} -->',
        f'Verdict: {status} | Version: v{version} | HEAD: {head}',
    ]
    if status == 'PASS':
        lines.append('SECURITY ACCEPT')
    elif finding:
        lines.append(finding)
    lines.append(
        f'LLMTOOL-SECURITY-REVIEW-BINDING v1 task={TASK} run={RUN} '
        f'contract={CONTRACT} head={head}')
    return '\n'.join(lines) + '\n'


def _formal_comment(*, version=1, head=HEAD, status='FAIL', comment_id=9,
                    finding='Finding: F1 [High] tools/llmtool/llmtool/review_repair.py:10 fix formal check'):
    marker = 'FIX' if status == 'FAIL' else status
    lines = [
        f'<!-- activity: type=review_verdict actor=Claude target=PM status={marker} -->',
        f'Verdict: {status} | Version: v{version} | HEAD: {head}',
    ]
    if status == 'PASS':
        lines.append('FORMAL SECURITY/FUNCTIONAL/QA ACCEPT')
        lines.append(
            f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} '
            f'contract={CONTRACT} head={head}')
    elif finding:
        lines.append(finding)
    return {
        'id': comment_id,
        'body': '\n'.join(lines) + '\n',
        'created_at': '2026-10-27T01:00:00Z',
        'updated_at': '2026-10-27T01:00:00Z',
    }


def _security_claim(*, version=91, head=HEAD, pr=PR, executor=EXECUTOR,
                    status='FAIL', finding=None, state='COMPLETED'):
    kwargs = {'version': version, 'head': head, 'status': status}
    if finding is not None:
        kwargs['finding'] = finding
    body = _security_verdict_text(**kwargs)
    return {
        'executor_task': executor,
        'pr': pr,
        'head_sha': head,
        'version': version,
        'review_kind': 'security',
        'state': state,
        'reviewer_task': 'reviewer-sec-d6',
        'native_session_id': 'sec-session',
        'account_mode': 'CODEX_CLI',
        'claimed_at': '2026-10-27T00:00:00Z',
        'updated_at': '2026-10-27T01:00:00Z',
        'review_result': {
            'task_id': TASK,
            'run_id': RUN,
            'contract_digest': CONTRACT,
            'head': head,
            'verdict': status,
            'review_text': body,
        },
    }


def _formal_claim(*, version=1, head=HEAD, pr=PR, executor=EXECUTOR,
                  status='PASS', comment_id=9):
    body = _formal_comment(
        version=version, head=head, status=status, comment_id=comment_id)['body']
    return {
        'executor_task': executor,
        'pr': pr,
        'head_sha': head,
        'version': version,
        'review_kind': 'formal',
        'state': 'COMPLETED',
        'reviewer_task': 'reviewer-d6',
        'native_session_id': 'formal-session',
        'account_mode': 'DEFAULT_SECOND_ACCOUNT',
        'claimed_at': '2026-10-27T00:00:00Z',
        'updated_at': '2026-10-27T00:30:00Z',
        'review_result': {
            'task_id': TASK,
            'run_id': RUN,
            'contract_digest': CONTRACT,
            'head': head,
            'verdict': status,
            'review_text': body,
        },
    }


def _security_event(*, version=91, head=HEAD, outcome='REVIEW_FAIL',
                    received_at='2026-10-27T01:01:00Z', prefix='secreview-'):
    event_id = review_result.verdict_event_id(
        TASK, RUN, head, version, outcome, 0, kind='security')
    return {
        'event_id': event_id,
        'source': 'REVIEWER',
        'state': 'PENDING',
        'source_sha': head,
        'session_id': prefix + event_id,
        'received_at': received_at,
    }


def _formal_event(*, version=2, head=HEAD, outcome='REVIEW_FAIL', comment_id=10,
                  received_at='2026-10-27T01:02:00Z'):
    event_id = review_result.verdict_event_id(
        TASK, RUN, head, version, outcome, comment_id, kind='formal')
    return {
        'event_id': event_id,
        'source': 'REVIEWER',
        'state': 'PENDING',
        'source_sha': head,
        'session_id': 'review-' + event_id,
        'received_at': received_at,
    }


def _ruling_claim(**changes):
    claim = {
        'purpose': 'dispute_ruling',
        'executor_task': EXECUTOR,
        'pr': PR,
        'head_sha': HEAD,
        'reviewer': 'claude-reviewer',
        'version': 1,
        'state': 'COMPLETED',
        'dispute': {
            'pr': PR,
            'finding_id': 'F1',
            'head_sha': HEAD,
            'review_version': 1,
            'dispute_text_sha256': TEXT_HASH,
        },
    }
    claim.update(changes)
    return claim


def _task_record(*, claims=None, events=None, repair_claims=None, kind=None):
    record = {
        'task_id': TASK,
        'run_id': RUN,
        'task_binding': {'contract_digest': CONTRACT},
        'developer': {
            'assignment_id': 'f' * 32,
            'provider_profile': 'agy',
            'model': 'gemini-test',
            'owner_assignment_ref': None,
            'selection_source': 'PM',
            'read_paths': ['tools/llmtool/llmtool/review_repair.py'],
            'write_paths': ['tools/llmtool/llmtool/review_repair.py'],
            'acceptance': ['Repair the reported issue.'],
            'egress_basis': 'Task authorized source files only.',
            'state': 'DEVELOPER_RESPONDED',
        },
        'completion': {
            'executor_task_id': EXECUTOR,
            'evidence': {'common_dir': '/tmp/git'},
        },
        'pm_assignment': {
            'route': 'agy',
            'risk': 'LOW',
            'goal': 'Repair the issue.',
            'acceptance': ['Repair the reported issue.'],
        },
        'pm_provenance': {
            'pm_native_session_id': '12345678-1234-1234-1234-123456789abc',
            'pm_cwd': '/repo',
        },
        'pm_session_id': 'pm-session-1',
        'review_dispatch_claim': claims if claims is not None else [],
        'completion_events': events if events is not None else [],
        'record_sha256': '0' * 64,
    }
    if repair_claims is not None:
        record['review_repair_claims'] = repair_claims
    if kind is not None:
        record['lineage'] = {'kind': kind, 'root': TASK}
    record['record_sha256'] = _record_sha(record)
    return record


class SecurityFailRepairTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.calls = []
        self.runtime_path_patch = patch.object(
            review_repair.shutil, 'which', return_value='/usr/bin/codex')
        self.runtime_path_patch.start()
        worker_policy_fixture.install(self)

    def tearDown(self):
        self.runtime_path_patch.stop()
        self.temp.cleanup()

    def _repair(self, store, *, github_get=None, **kwargs):
        def adapter(**request):
            self.calls.append(request)
            return {'status': 'DISPATCHED', 'head': HEAD}

        def recorder(**request):
            return {
                'task_id': request['repair_task_id'],
                'pm_assignment': {
                    'acceptance': list(request['developer']['acceptance']) + ['Repair'],
                },
            }

        decision = type('Decision', (), {'allowed': True})()
        evaluate_patch = (
            nullcontext()
            if isinstance(review_repair.worker_dispatch.evaluate, Mock) else
            patch.object(review_repair.worker_dispatch, 'evaluate', return_value=decision)
        )
        if github_get is None:
            def github_get(_path):
                raise AssertionError('security-only repair must not read GitHub comments')
        with evaluate_patch, \
             patch.object(review_repair.shutil, 'which', return_value='/usr/bin/codex'):
            return review_repair.repair_review(
                store=store,
                task_id=TASK,
                executor_task=EXECUTOR,
                pr_number=PR,
                github_get=github_get,
                dispatch_adapter=adapter,
                current_head=lambda _task, _executor: HEAD,
                repair_task_recorder=recorder,
                **kwargs,
            )

    def test_security_only_fail_after_formal_pass_builds_packet_and_launches_repair(self):
        record = _task_record(
            claims=[_formal_claim(version=1, status='PASS'), _security_claim(version=91)],
            events=[_security_event(version=91)],
        )
        store = TempTaskStore(self.temp.name, record)
        result = self._repair(store)
        self.assertEqual(len(self.calls), 1)
        packet = self.calls[0]['packet']
        self.assertEqual(packet['task'], TASK)
        self.assertEqual(packet['pr'], PR)
        self.assertEqual(packet['executor_task'], EXECUTOR)
        self.assertEqual(packet['failed_head'], HEAD)
        self.assertEqual(packet['version'], 91)
        self.assertEqual(packet['verdict_comment_id'], 0)
        self.assertEqual(packet['findings_count'], 1)
        self.assertIn('Verdict: FAIL | Version: v91', packet['reviewer_text_excerpt_untrusted_data'])
        self.assertEqual(result['next_action'], 'review-dispatch --version 92')
        saved_claim = store.get(TASK)['review_repair_claims'][0]
        self.assertEqual(saved_claim['version'], 91)
        self.assertEqual(saved_claim['family'], f'pr-{PR}')
        self.assertEqual(saved_claim['state'], 'DISPATCHED')

    def test_both_formal_and_security_fail_pending_picks_newest_event(self):
        claims = [
            _formal_claim(version=2, status='FAIL', comment_id=10),
            _security_claim(version=91, status='FAIL'),
        ]
        comments = [_formal_comment(version=2, status='FAIL', comment_id=10)]

        with self.subTest('security event newer'):
            self.calls.clear()
            record = _task_record(
                claims=claims,
                events=[
                    _formal_event(version=2, comment_id=10, received_at='2026-10-27T01:00:00Z'),
                    _security_event(version=91, received_at='2026-10-27T02:00:00Z'),
                ],
            )
            store = TempTaskStore(self.temp.name, record)
            result = self._repair(store, github_get=lambda _path: comments)
            self.assertEqual(self.calls[0]['packet']['version'], 91)
            self.assertEqual(result['next_action'], 'review-dispatch --version 92')

        with self.subTest('formal event newer'):
            self.calls.clear()
            record = _task_record(
                claims=claims,
                events=[
                    _security_event(version=91, received_at='2026-10-27T01:00:00Z'),
                    _formal_event(version=2, comment_id=10, received_at='2026-10-27T02:00:00Z'),
                ],
            )
            store = TempTaskStore(self.temp.name, record)
            result = self._repair(store, github_get=lambda _path: comments)
            self.assertEqual(self.calls[0]['packet']['version'], 2)
            self.assertEqual(result['next_action'], 'review-dispatch --version 3')

    def test_security_fail_shares_review_limit_and_rca_refusals(self):
        policy = repair_policy.load_policy()

        with self.subTest('requires debug after threshold'):
            prior = [
                {'executor_task': EXECUTOR, 'pr': PR,
                 'head_sha': f'{index:040x}', 'version': index + 1,
                 'attempt': index + 1, 'family': f'pr-{PR}', 'state': 'DISPATCHED',
                 'repair_task_id': f'{index + 10:032x}', 'comment_id': index + 1}
                for index in range(repair_policy.REVIEW_REPAIRS_WITHOUT_DEBUG)
            ]
            record = _task_record(
                claims=[_security_claim(version=91)],
                events=[_security_event(version=91)],
                repair_claims=prior,
            )
            store = TempTaskStore(self.temp.name, record)
            with self.assertRaises(LLMToolError) as caught:
                self._repair(store)
            self.assertEqual(caught.exception.review_repair_code, 'REPAIR_DEBUG_REQUIRED')

        with self.subTest('at repair_max escalates by lineage kind'):
            for kind, code in (('root', 'REPAIR_SPLIT_REQUIRED'),
                               ('child', 'REPAIR_PM_DECIDE_REQUIRED'),
                               ('replan', 'REPAIR_FAILED_FINAL_REQUIRED')):
                prior = [
                    {'executor_task': EXECUTOR, 'pr': PR,
                     'head_sha': f'{index:040x}', 'version': 91 + index,
                     'attempt': index + 1, 'family': f'pr-{PR}', 'state': 'DISPATCHED',
                     'repair_task_id': f'{index + 20:032x}', 'comment_id': 0}
                    for index in range(policy['repair_max'])
                ]
                record = _task_record(
                    claims=[_security_claim(version=91)],
                    events=[_security_event(version=91)],
                    repair_claims=prior,
                    kind=kind,
                )
                store = TempTaskStore(self.temp.name, record)
                with self.assertRaises(LLMToolError) as caught:
                    self._repair(store)
                self.assertEqual(caught.exception.review_repair_code, code)

        with self.subTest('non-blocking security finding refused'):
            record = _task_record(
                claims=[_security_claim(
                    version=91,
                    finding='Finding: F1 [Low] tools/llmtool/llmtool/review_repair.py:10 minor note')],
                events=[_security_event(version=91)],
            )
            store = TempTaskStore(self.temp.name, record)
            with self.assertRaises(LLMToolError) as caught:
                self._repair(store)
            self.assertEqual(caught.exception.review_repair_code, 'REPAIR_NO_BLOCKING_FINDING')

        with self.subTest('pm_guidance attached to security packet'):
            record = _task_record(
                claims=[_security_claim(version=91)],
                events=[_security_event(version=91)],
            )
            store = TempTaskStore(self.temp.name, record)
            self._repair(store, pm_guidance='Check input bounds before updating state.')
            self.assertEqual(
                self.calls[0]['packet']['pm_guidance'],
                'Check input bounds before updating state.')

    def test_ruling_unknown_and_other_scope_security_claims_are_skipped(self):
        cases = (
            ('ruling', _ruling_claim()),
            ('unknown kind', {'review_kind': 'other', 'executor_task': EXECUTOR,
                              'pr': PR, 'head_sha': HEAD, 'version': 91, 'state': 'COMPLETED'}),
            ('unkinded v95', {'executor_task': EXECUTOR, 'pr': PR,
                              'head_sha': HEAD, 'version': 95, 'state': 'COMPLETED'}),
            ('other executor', _security_claim(version=91, executor=OTHER_EXECUTOR)),
            ('other pr', _security_claim(version=91, pr=OTHER_PR)),
            ('other head', _security_claim(version=91, head=OTHER_HEAD)),
            ('not completed', _security_claim(version=91, state='DISPATCHED')),
        )
        for name, bad_claim in cases:
            with self.subTest(alone=name):
                record = _task_record(
                    claims=[bad_claim],
                    events=[_security_event(version=91)],
                )
                store = TempTaskStore(self.temp.name, record)
                with self.assertRaises(LLMToolError) as caught:
                    self._repair(store, github_get=lambda _path: [])
                self.assertEqual(
                    caught.exception.review_repair_code, 'REVIEW_FAIL_EVENT_MISSING')

            with self.subTest(alongside_valid=name):
                self.calls.clear()
                valid = _security_claim(version=92)
                record = _task_record(
                    claims=[bad_claim, valid],
                    events=[_security_event(version=92)],
                )
                store = TempTaskStore(self.temp.name, record)
                self._repair(store)
                self.assertEqual(self.calls[0]['packet']['version'], 92)


if __name__ == '__main__':
    unittest.main()
