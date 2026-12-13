"""#1502 WP-D D13 (section 4 items 1-12, E10): PM disputes of formal review findings.

Covers the optional review_disputes record, ``task dispute open|defer|rule|withdraw``,
the pure arbiter chooser and the review-repair and High Debug gates. Every
store write in these tests goes through the real task_store dispute
validators. No test data here is credential-shaped (Owner #763 A); the
screen test injects the real screen function's decision.
"""

import argparse
import hashlib
import inspect
import io
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from llmtool import (cli, high_debug, review_dispatch, review_repair, task_completion,
                     task_store, task_submission_cli)
from llmtool.errors import LLMToolError

import review_trust_fixture
import test_review_repair as trr
import worker_policy_fixture

TASK, HEAD, PR, EXECUTOR = trr.TASK, trr.HEAD, trr.PR, trr.EXECUTOR
NEW_HEAD = 'd' * 40
# The trusted repository slug the dispute commands read from the trust source
# (patched in _Case); production code holds no owner or repository literal.
REPOSITORY = 'davidcatcat/davidcattoolsproject'
OTHER_REPOSITORY = 'example/other'
REF = f'https://github.com/{REPOSITORY}/pull/42#issuecomment-1001'
RULING_REF = f'https://github.com/{REPOSITORY}/pull/42#issuecomment-1002'
ISSUE_REF = f'https://github.com/{REPOSITORY}/issues/1502#issuecomment-1003'
FINDINGS = ('Finding: F1 [High] a.py:1 the guard is missing\n'
            'Finding: F2 [Low] a.py:2 naming\n'
            'Finding: F3 [Medium] a.py:3 edge case\n'
            'Finding: F4 [Advisory] a.py:4 note\n'
            'Finding: F5 [Critical] a.py:5 data loss\n'
            'Finding: F6 [Blocking] a.py:6 wrong result\n')
RULING_ID = 1002
REVIEW_LOGIN = 'review-account'
COMMON_DIR = '/tmp/git'   # trr._record() completion evidence


def _now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


_ACTORS = {'codex-reviewer': 'Codex', 'claude-reviewer': 'Claude'}
_ACCOUNT_MODES = {'Codex': 'CODEX_CLI', 'Claude': 'EXPLICIT_CLAUDE_CONFIG_DIR'}


def _ruling_body(finding_id='F1', outcome='WITHDRAWN', *, head=HEAD, actor='Codex', pr=PR,
                 binding=True, extra='', version=None):
    """The arbiter's ruling text: its review claim's review_text and its comment body."""
    header = (f'Ruling: {finding_id} {outcome} | PR: #{pr} | Version: {version} | HEAD: {head}'
              if version is not None
              else f'Ruling: {finding_id} {outcome} | PR: #{pr} | HEAD: {head}')
    lines = [f'<!-- activity: type=dispute_ruling actor={actor} target=PM status={outcome} -->',
             header]
    if binding:
        lines.append(task_completion._review_binding_line(TASK, trr.RUN, trr.CONTRACT, head))
    lines.append('The disputed finding was re-read against the posted evidence.')
    return '\n'.join(lines) + '\n' + extra


def _ruling_comment(finding_id='F1', outcome='WITHDRAWN', *, head=HEAD, actor='Codex',
                    pr=PR, issue=PR, comment_id=RULING_ID, login=REVIEW_LOGIN,
                    created=None, edited=False, binding=True, extra='', body=None,
                    repository=REPOSITORY, version=None):
    """The arbiter's ruling comment as GitHub returns it (security v91 F1)."""
    created = _now() if created is None else created
    if body is None:
        body = _ruling_body(finding_id, outcome, head=head, actor=actor, pr=pr,
                            binding=binding, extra=extra, version=version)
    return {'id': comment_id, 'body': body,
            'issue_url': f'https://api.github.com/repos/{repository}/issues/{issue}',
            'user': {'login': login}, 'created_at': created,
            'updated_at': '2099-01-01T00:00:00Z' if edited else created}


def _arbiter_claim(finding_id='F1', outcome='WITHDRAWN', *, head=HEAD, actor='Codex',
                   reviewer_task='arbiter-d6', session='arbiter-session-1', version=2,
                   account_mode=None, executor=EXECUTOR, state='COMPLETED', pr=PR,
                   text=None, ruling_version=None, **result):
    """The arbiter run's COMPLETED review-dispatch claim (High Debug #1775).

    Its review_text is, by default, exactly the ruling comment body.
    """
    review_text = (_ruling_body(finding_id, outcome, head=head, actor=actor, version=ruling_version)
                   if text is None else text)
    review_result = {'task_id': TASK, 'run_id': trr.RUN, 'contract_digest': trr.CONTRACT,
                     'head': head, 'verdict': 'BLOCKED', 'review_text': review_text}
    review_result.update(result)
    return {'executor_task': executor, 'pr': pr, 'head_sha': head, 'version': version,
            'state': state, 'reviewer_task': reviewer_task, 'native_session_id': session,
            'account_mode': _ACCOUNT_MODES[actor] if account_mode is None else account_mode,
            'claimed_at': '2026-11-13T00:30:00Z', 'updated_at': '2026-11-13T00:40:00Z',
            'review_result': review_result}


def _registration(*, task='arbiter-d6', agent='codex-reviewer', session='arbiter-session-1',
                  head=HEAD, login=REVIEW_LOGIN):
    """A registered D6 Reviewer record as task_completion.read_d6_registration returns it."""
    return SimpleNamespace(task_id=task, trusted_agent_id=agent, native_session_id=session,
                           result_sha=head, root='/registered/' + task, common_dir=COMMON_DIR,
                           branch='llmtool/' + task, github_login=login)


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _verdict(*, actor='Claude', status='FAIL', head=HEAD, version=1, findings=FINDINGS):
    marker = 'FIX' if status == 'FAIL' else status
    return (f'<!-- activity: type=review_verdict actor={actor} target=PM status={marker} -->\n'
            f'Verdict: {status} | Version: v{version} | HEAD: {head}\n' + findings)


def _review_claim(*, head=HEAD, version=1, actor='Claude', status='FAIL',
                  account_mode='DEFAULT_SECOND_ACCOUNT', session='review-session',
                  findings=FINDINGS, result_head=None):
    claim = dict(trr._record()['review_dispatch_claim'][0])
    claim.update(head_sha=head, version=version, state='COMPLETED',
                 account_mode=account_mode, native_session_id=session,
                 review_result={'verdict': status,
                                'head': head if result_head is None else result_head,
                                'review_text': _verdict(actor=actor, status=status, head=head,
                                                        version=version, findings=findings)})
    return claim


def _task(*, developer=None, claims=None, disputes=None, published_head=None):
    record = trr._record()
    if developer is not None:
        record['developer'] = dict(record['developer'], **developer)
    record['completion'] = {
        'state': 'WAITING_EXECUTOR',
        'executor_task_id': EXECUTOR,
        'reviewer_task_id': None,
        'evidence': {
            'task_id': TASK,
            'run_id': trr.RUN,
            'contract_digest': trr.CONTRACT,
            'execution_mode': 'DIRECT_D6',
            'root': '/registered/' + EXECUTOR,
            'common_dir': COMMON_DIR,
            'branch': 'llmtool/' + EXECUTOR,
            'source_sha': HEAD,
            'executor_identity': 'agy',
            'executor_session_ref': 'ref-1',
            'executor_native_session_id': 'exec-session-1',
            'executor_native_session': 'VERIFIED',
        },
        'missing_gates': [],
    }
    record['review_dispatch_claim'] = [_review_claim()] if claims is None else claims
    if disputes is not None:
        record['review_disputes'] = disputes
    if published_head is not None:
        record['published_pr'] = {'pr': PR, 'head_sha': published_head}
    record['task_binding'] = {'contract_digest': trr.CONTRACT}
    record['record_sha256'] = hashlib.sha256(json.dumps(
        {key: value for key, value in record.items() if key != 'record_sha256'},
        sort_keys=True).encode()).hexdigest()
    return record


def _entry(finding_id='F1', *, head=HEAD, severity='High', state='OPEN', ruling=None,
           pr=PR, evidence_ref=REF):
    entry = {'finding_id': finding_id, 'pr': pr, 'head_sha': head, 'review_version': 1,
             'severity': severity, 'state': state, 'evidence_ref': evidence_ref,
             'opened_at': '2026-11-13T00:00:00Z'}
    if ruling is not None:
        entry['ruling'] = {'outcome': ruling, 'head_sha': head, 'reviewer': 'codex-reviewer',
                           'reviewer_task': 'arbiter-d6', 'reviewer_session': 'arbiter-session-1',
                           'evidence_ref': RULING_REF, 'ruled_at': '2026-11-13T01:00:00Z'}
    return entry


class DisputeStore(trr.TempTaskStore):
    """The repair-test store, with the real task_store dispute transition and shape rules."""

    def compare_and_update(self, task_id, *, expected, **changes):
        if 'review_disputes' in changes:
            # As TaskStore.compare_and_update does: the transition sees the old
            # and new claims, and the whole updated record is validated, so an
            # arbitrate ruling is checked against its bound arbiter claim.
            current = self.get(task_id)
            old_claims = current.get('review_dispatch_claim')
            new_claims = changes.get('review_dispatch_claim', old_claims)
            task_store._check_review_disputes_transition(
                current.get('review_disputes'), changes['review_disputes'],
                old_claims=([] if old_claims is None else
                            [old_claims] if type(old_claims) is dict else old_claims),
                new_claims=([] if new_claims is None else
                            [new_claims] if type(new_claims) is dict else new_claims))
            task_store._validate_review_disputes(dict(current, **changes))
        return super().compare_and_update(task_id, expected=expected, **changes)


def _head(value):
    return lambda _record, _pr: value


class _Case(unittest.TestCase):
    """Fakes only the outside world: GitHub reads and the D6 registry and worktree.

    The live PR read, the D6 Reviewer record check and the ruling comment
    check run through the real default code paths of task_submission_cli.
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        worker_policy_fixture.install(self)
        self.github = {f'pulls/{PR}': {'number': PR, 'state': 'open', 'head': {'sha': HEAD},
                                       'base': {'sha': '0' * 40}},
                       f'issues/comments/{1001}': {
                           'id': 1001, 'body': 'Dispute reasoning for F1.',
                           'issue_url': f'https://api.github.com/repos/{REPOSITORY}/issues/{PR}',
                           'created_at': '2026-11-13T00:00:00Z',
                           'updated_at': '2026-11-13T00:00:00Z',
                       },
                       f'issues/comments/{RULING_ID}': lambda: _ruling_comment()}
        self.d6 = {EXECUTOR: _registration(task=EXECUTOR, agent='agy', session='exec-session-1'),
                   'arbiter-d6': _registration()}
        self.posted = []
        self.worktree_heads = {}
        self.trusted = REPOSITORY
        for name, fake in (('_github_get', self._github_get),
                           ('read_d6_registration', self._read_d6),
                           ('collect_git_snapshot', self._snapshot),
                           ('_trusted_slug', self._trusted_slug)):
            patcher = patch.object(task_completion, name, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _trusted_slug(self, *_args, **_kwargs):
        # The trust source's repository slug; an exception stands for an unreadable source.
        if isinstance(self.trusted, Exception):
            raise self.trusted
        return self.trusted

    def _github_get(self, path):
        value = self.github.get(path)
        if value is None:
            raise LLMToolError('GitHub read failed')
        return value() if callable(value) else value

    def _read_d6(self, task_id, common_dir, **_kwargs):
        if common_dir != COMMON_DIR or task_id not in self.d6:
            raise LLMToolError('no registered D6 record')
        return self.d6[task_id]

    def _snapshot(self, root):
        registration = next(item for item in self.d6.values() if item.root == root)
        return SimpleNamespace(head=self.worktree_heads.get(root, registration.result_sha),
                               root=registration.root, common_dir=registration.common_dir,
                               branch=registration.branch, clean=True)

    def live(self, **pull):
        self.github[f'pulls/{PR}'] = dict({'number': PR, 'state': 'open',
                                           'head': {'sha': HEAD},
                                           'base': {'sha': '0' * 40}}, **pull)

    def use(self, record):
        self.store = DisputeStore(self.temp.name, record)
        claims = record.get('review_dispatch_claim') if type(record) is dict else None
        self.base_claims = list(claims) if type(claims) is list else []
        return self.store

    def arm(self, arbiter_claims=None, **kwargs):
        """Record the arbiter run's review claims: by default one matching the ruling.

        The claim stands for the arbiter run that llmtool dispatched and
        collected; it replaces any claim an earlier arm() recorded.
        """
        if arbiter_claims is None:
            versions = [item['version'] for item in self.base_claims
                        if item.get('head_sha') == kwargs.get('head', HEAD)]
            arbiter_claims = [_arbiter_claim(version=max(versions, default=0) + 1, **kwargs)]
        self.store.compare_and_update(TASK, expected={},
                                      review_dispatch_claim=self.base_claims + arbiter_claims)

    def refused(self, code, call, *args, **kwargs):
        if call == self.rule:
            # Record the arbiter's claim first: the snapshot covers only the ruling call.
            call, args, kwargs = self.prepare_rule(*args, **kwargs), (), {}
        elif call == self.verify:
            call, args, kwargs = self.prepare_verify(*args, **kwargs), (), {}
        before = self.store.get(TASK)
        with self.assertRaises(LLMToolError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.dispute_code, code)
        # A refusal writes nothing.
        self.assertEqual(self.store.get(TASK), before)

    def open(self, finding_id='F1', *, head=HEAD, evidence_ref=REF, live=False):
        return task_submission_cli.dispute_open(self.store, TASK, pr=PR, finding_id=finding_id,
                                                evidence_ref=evidence_ref,
                                                current_head=None if live else _head(head))

    def defer(self, finding_id, *, head=HEAD, live=False):
        return task_submission_cli.dispute_defer(self.store, TASK, pr=PR, finding_id=finding_id,
                                                 evidence_ref=REF,
                                                 current_head=None if live else _head(head))

    def prepare_rule(self, finding_id='F1', *, outcome='WITHDRAWN', reviewer='codex-reviewer',
                     session='arbiter-session-1', head=HEAD, evidence_ref=RULING_REF,
                     reviewer_task='arbiter-d6', comment=None, live=False,
                     arbiter_claims=None):
        """Record the arbiter run's claim and comment; return the ruling call.

        By default the arbiter run's one claim and its comment rule exactly as
        this call records (High Debug #1775).
        """
        actor = _ACTORS.get(reviewer, 'Codex')
        self.arm(arbiter_claims, finding_id=finding_id, outcome=outcome, head=head,
                 actor=actor, reviewer_task=reviewer_task, session=session)
        self.github[f'issues/comments/{RULING_ID}'] = (
            comment if comment is not None
            else lambda: _ruling_comment(finding_id, outcome, head=head, actor=actor))
        return lambda: task_submission_cli.dispute_rule(
            self.store, TASK, pr=PR, finding_id=finding_id, outcome=outcome,
            reviewer=reviewer, reviewer_task=reviewer_task, reviewer_session=session,
            evidence_ref=evidence_ref, current_head=None if live else _head(head))

    def rule(self, *args, **kwargs):
        return self.prepare_rule(*args, **kwargs)()

    def prepare_verify(self, finding_id='F1', *, outcome='WITHDRAWN', reviewer='codex-reviewer',
                       session='arbiter-session-1', head=HEAD, evidence_ref=RULING_REF,
                       reviewer_task='arbiter-d6', comment=None, arbiter_claims=None,
                       review_version=1):
        """Record the arbiter run's claim and comment; return the shared verification call."""
        actor = _ACTORS.get(reviewer, 'Codex')
        self.arm(arbiter_claims, finding_id=finding_id, outcome=outcome, head=head,
                 actor=actor, reviewer_task=reviewer_task, session=session,
                 ruling_version=review_version)
        self.github[f'issues/comments/{RULING_ID}'] = (
            comment if comment is not None
            else lambda: _ruling_comment(finding_id, outcome, head=head, actor=actor,
                                         version=review_version))
        record = self.store.get(TASK)
        disputes = record.get('review_disputes', [])
        entry = next((item for item in disputes
                      if item.get('pr') == PR and item.get('finding_id') == finding_id and
                      item.get('head_sha') == head and item.get('state') == 'OPEN'),
                     _entry(finding_id, head=head))
        repository = task_submission_cli._dispute_repository()
        return lambda: task_submission_cli._dispute_rule_verified(
            record, entry, pr=PR, head=head, finding_id=finding_id, outcome=outcome,
            reviewer=reviewer, reviewer_task=reviewer_task, reviewer_session=session,
            evidence_ref=evidence_ref, repository=repository, github_get=None,
            review_version=entry.get('review_version'))

    def verify(self, *args, **kwargs):
        return self.prepare_verify(*args, **kwargs)()

    def arbitrate(self, finding_id='F1', *, outcome='WITHDRAWN', head=HEAD, live=False):
        self.posted = []
        ruling_text = _ruling_body(finding_id, outcome, head=head, actor='Codex', version=1)
        thread_id = '0123456789abcdef0123456789abcdef'
        events = [
            {'type': 'thread.started', 'thread_id': thread_id},
            {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': json.dumps({
                'task_id': TASK, 'run_id': trr.RUN, 'head': head,
                'outcome': outcome, 'ruling': ruling_text,
            })}},
        ]
        raw_jsonl = ('\n'.join(json.dumps(e) for e in events) + '\n').encode('utf-8')
        role = {'source': 'roles', 'provider': 'codex', 'model': 'gpt-6.1-sol',
                'effort': 'high', 'config_dir': str(Path(self.temp.name) / 'codex-home'),
                'account': 'codex-acc'}

        def fake_create_d6(**kwargs):
            tid = kwargs['task_id']
            self.d6[tid] = _registration(
                task=tid, agent=kwargs['reviewer_key'], session=None, head=kwargs['base_sha'])

        def fake_bind(**kwargs):
            rec = self.d6.get(kwargs['task_id'])
            if rec is not None:
                rec.native_session_id = kwargs['session_id']

        def fake_poster(_root, pr_num, body):
            comment = {
                'id': RULING_ID, 'user': {'login': REVIEW_LOGIN}, 'body': body,
                'pr': pr_num,
                'issue_url': f'https://api.github.com/repos/{REPOSITORY}/issues/{pr_num}',
                'created_at': _now(), 'updated_at': _now(),
            }
            self.posted.append(comment)
            self.github[f'issues/comments/{RULING_ID}'] = dict(comment)
            return comment

        with patch.object(task_submission_cli, 'result_head_admitted', return_value=True), \
             patch.object(review_dispatch, '_review_rules',
                          return_value=('RULES\nRULES_END\n\n', '9' * 64)), \
             patch.object(review_dispatch, '_resolve_github_login', return_value=REVIEW_LOGIN), \
             patch.object(review_dispatch, '_resolve_reviewer_role', return_value=role), \
             patch.object(review_dispatch, '_admit_review_model', side_effect=lambda _k, m: m), \
             patch.object(review_dispatch, '_review_default_model', return_value='gpt-6.1-sol'), \
             patch.object(review_dispatch.shutil, 'which', return_value='/usr/bin/codex'), \
             patch.object(review_dispatch.subprocess, 'run',
                          return_value=SimpleNamespace(returncode=0, stdout=raw_jsonl, stderr=b'')), \
             patch('llmtool.codex_direct_developer.validate_profile'):
            return task_submission_cli.dispute_arbitrate(
                self.store, TASK, pr=PR, finding_id=finding_id,
                current_head=None if live else _head(head),
                github_get=self._github_get,
                create_d6=fake_create_d6,
                bind_session=fake_bind,
                comment_lister=lambda _pr: [dict(c) for c in self.posted],
                comment_poster=fake_poster,
                login_resolver=lambda: REVIEW_LOGIN,
            )

    def disputes(self):
        return self.store.get(TASK).get('review_disputes', [])

    def use_arbitrate_ruled(self, claims, finding_id='F1', *, outcome='WITHDRAWN', head=HEAD):
        """Use a Task whose dispute is RULED by arbitrate, bound to its ruling claim.

        A3 (test_dispute_arbitrate_rule) covers how arbitrate step 12 makes
        this write; here only the persisted RULED state is needed. The real
        task_store validator checks the binding.
        """
        text = _ruling_body(finding_id, outcome, head=head, version=1)
        ac = _arbiter_claim(finding_id, outcome, head=head, version=2, text=text,
                            verdict='RULING',
                            source={'kind': 'CODEX_JSONL', 'output_sha256': 'c' * 64})
        ac['review_result']['outcome'] = outcome
        ac.update(purpose='dispute_ruling', reviewer='codex-reviewer', rules_sha256='9' * 64,
                  dispute={'pr': PR, 'finding_id': finding_id, 'head_sha': head,
                           'review_version': 1, 'dispute_text_sha256': '0' * 64})
        entry = _entry(finding_id, head=head)
        entry['arbiter_claim'] = {'reviewer_task': ac['reviewer_task'], 'version': 2}
        now = _now()
        entry.update(state='RULED', ruling={
            'outcome': outcome, 'head_sha': head, 'reviewer': 'codex-reviewer',
            'reviewer_task': ac['reviewer_task'], 'reviewer_session': ac['native_session_id'],
            'evidence_ref': RULING_REF, 'ruled_at': now, 'path': 'arbitrate',
            'finding_id': finding_id, 'review_version': 1, 'arbiter_claim_version': 2,
            'rules_sha256': '9' * 64,
            'review_text_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
            'claim_sha256': task_store._canonical_claim_sha256(ac),
            'source_kind': 'CODEX_JSONL', 'output_sha256': 'c' * 64,
            'comment_id': RULING_ID, 'contract_digest': trr.CONTRACT, 'run_id': trr.RUN})
        record = _task(claims=list(claims) + [ac], disputes=[entry])
        task_store._validate_review_disputes(record)
        return self.use(record)


class DisputeOpenTests(_Case):
    def test_open_records_one_open_entry_bound_to_the_recorded_fail(self):
        self.use(_task())
        result = self.open()
        [entry] = self.disputes()
        self.assertEqual(set(entry), {'finding_id', 'pr', 'head_sha', 'review_version',
                                      'severity', 'state', 'evidence_ref', 'opened_at'})
        self.assertEqual((entry['finding_id'], entry['pr'], entry['head_sha'],
                          entry['review_version'], entry['severity'], entry['state'],
                          entry['evidence_ref']),
                         ('F1', PR, HEAD, 1, 'High', 'OPEN', REF))
        self.assertTrue(task_store._valid_utc_seconds(entry['opened_at']))
        self.assertEqual(result['state'], 'OPEN')
        # An AGY (Gemini) Task first reviewed by Claude: llmtool names Codex.
        self.assertEqual(result['arbiter'], {'reviewer': 'codex-reviewer', 'family': 'codex',
                                             'fresh_session': False})
        self.assertIs(result['review_launched'], False)

    def test_open_accepts_an_issue_comment_and_reads_the_live_pr_head(self):
        # The recorded published_pr lags behind the PR; the live read decides (v91 F3).
        self.use(_task(published_head=NEW_HEAD))
        task_submission_cli.dispute_open(self.store, TASK, pr=PR, finding_id='F3',
                                         evidence_ref=ISSUE_REF)
        self.assertEqual(self.disputes()[0]['evidence_ref'], ISSUE_REF)
        self.assertEqual(self.disputes()[0]['head_sha'], HEAD)
        task_completion._github_get.assert_any_call(f'pulls/{PR}')

    def test_open_needs_a_recorded_fail_verdict_of_the_pr_head_naming_the_finding(self):
        dispatched = dict(_review_claim(), state='DISPATCHED')
        cases = (
            ('DISPUTE_NO_FAIL_VERDICT', [], HEAD, 'F1'),
            ('DISPUTE_NO_FAIL_VERDICT', [dispatched], HEAD, 'F1'),
            ('DISPUTE_NO_FAIL_VERDICT', [_review_claim(status='PASS')], HEAD, 'F1'),
            ('DISPUTE_NO_FAIL_VERDICT', [_review_claim(result_head=NEW_HEAD)], HEAD, 'F1'),
            # The latest version of the head decides: a later PASS leaves nothing to dispute.
            ('DISPUTE_NO_FAIL_VERDICT',
             [_review_claim(), _review_claim(version=2, status='PASS')], HEAD, 'F1'),
            # The verdict was for another HEAD than the PR's current one.
            ('DISPUTE_NO_FAIL_VERDICT', [_review_claim()], NEW_HEAD, 'F1'),
            ('DISPUTE_FINDING_NOT_FOUND', [_review_claim()], HEAD, 'F9'),
            ('DISPUTE_FINDING_NOT_FOUND',
             [_review_claim(findings='Finding: address the reported issue\n')], HEAD, 'F1'),
            ('DISPUTE_FINDINGS_INVALID',
             [_review_claim(findings='Finding: F1 [High] a\nFinding: F1 [Low] b\n')],
             HEAD, 'F1'),
            ('DISPUTE_FINDINGS_INVALID',
             [_review_claim(findings='Finding: F1 [Severe] a.py:1 text\n')], HEAD, 'F1'),
        )
        for code, claims, head, finding_id in cases:
            with self.subTest(code=code, claims=claims, head=head, finding=finding_id):
                self.use(_task(claims=claims))
                self.refused(code, self.open, finding_id, head=head)

    def test_open_refuses_bad_arguments_and_an_unknown_head(self):
        self.use(_task())
        for finding_id in ('X1', 'F0', 'f1', ''):
            with self.subTest(finding=finding_id):
                self.refused('DISPUTE_ARGUMENT_INVALID', self.open, finding_id)
        for ref in ('https://github.com/example/other/pull/42#issuecomment-1001',
                    REF.replace('https', 'http'), REF.split('#')[0], 'see the PR'):
            with self.subTest(ref=ref):
                self.refused('DISPUTE_EVIDENCE_REF_INVALID', self.open, evidence_ref=ref)
        del self.github[f'pulls/{PR}']   # the live PR read fails
        self.refused('DISPUTE_HEAD_UNKNOWN', task_submission_cli.dispute_open, self.store,
                     TASK, pr=PR, finding_id='F1', evidence_ref=REF)
        self.refused('DISPUTE_HEAD_UNKNOWN', self.open, head='not-a-sha')

    def test_evidence_text_is_screened_like_other_task_text(self):
        # The real screen decides; its decision is injected, so no credential-shaped text.
        self.use(_task())
        real_screen = task_store._emitted_sensitive
        with patch.object(task_store, '_emitted_sensitive',
                          side_effect=lambda value: value == REF or real_screen(value)):
            self.refused('DISPUTE_EVIDENCE_REF_INVALID', self.open)
        self.open()
        flagged = 'arbiter-session-flagged'
        with patch.object(task_store, '_emitted_sensitive',
                          side_effect=lambda value: value == flagged or real_screen(value)):
            self.refused('DISPUTE_ARGUMENT_INVALID', self.verify, session=flagged)

    def test_a_second_open_dispute_of_one_finding_is_refused(self):
        self.use(_task())
        self.open()
        self.refused('DISPUTE_ALREADY_OPEN', self.open)
        self.refused('DISPUTE_ALREADY_OPEN', self.open, evidence_ref=ISSUE_REF)
        # Another finding of the same verdict is its own dispute.
        self.open('F3')
        self.assertEqual([item['finding_id'] for item in self.disputes()], ['F1', 'F3'])

    def test_a_ruled_finding_is_never_disputed_or_ruled_again(self):
        self.use_arbitrate_ruled([_review_claim(),
                                  _review_claim(head=NEW_HEAD, version=2,
                                                session='review-session-2')],
                                 outcome='UPHELD')
        self.refused('DISPUTE_ALREADY_RULED', self.open)
        self.refused('DISPUTE_RULE_MANUAL_RETIRED', task_submission_cli.dispute_rule,
                     self.store, TASK, pr=PR, finding_id='F1', outcome='WITHDRAWN',
                     reviewer='codex-reviewer', reviewer_task='arbiter-d6',
                     reviewer_session='arbiter-session-2', evidence_ref=RULING_REF)
        self.refused('DISPUTE_RULE_MANUAL_RETIRED', task_submission_cli.dispute_rule,
                     self.store, TASK, pr=PR, finding_id='F1', outcome='WITHDRAWN',
                     reviewer='codex-reviewer', reviewer_task='arbiter-d6',
                     reviewer_session='arbiter-session-2', evidence_ref=RULING_REF,
                     current_head=_head(NEW_HEAD))
        self.assertEqual([item['state'] for item in self.disputes()], ['RULED'])
        # #4152: a new HEAD's FAIL numbers its findings afresh; its F1 is another
        # finding, so the ruling above does not refuse it (pinned in
        # test_dispute_same_id_later_verdict_4152) and stays as it was.
        ruled = self.disputes()[0]
        self.open(head=NEW_HEAD)
        self.assertEqual(self.disputes()[0], ruled)
        self.assertEqual([(item['state'], item['head_sha']) for item in self.disputes()],
                         [('RULED', HEAD), ('OPEN', NEW_HEAD)])

    def test_an_abandoned_or_unknown_task_is_refused(self):
        self.use(dict(_task(), abandonment={'reason': 'dropped'}))
        self.refused('DISPUTE_TASK_ABANDONED', self.open)
        self.use(_task())
        with self.assertRaises(LLMToolError) as caught:
            task_submission_cli.dispute_open(self.store, 'not-a-task', pr=PR, finding_id='F1',
                                             evidence_ref=REF, current_head=_head(HEAD))
        self.assertEqual(caught.exception.dispute_code, 'DISPUTE_ARGUMENT_INVALID')
        self.use(_task(disputes='broken'))
        self.refused('DISPUTE_RECORD_INVALID', self.open)


class DisputeDeferTests(_Case):
    def test_only_low_or_advisory_findings_may_be_deferred(self):
        self.use(_task())
        for finding_id in ('F1', 'F3', 'F5', 'F6'):   # High, Medium, Critical, Blocking
            with self.subTest(finding=finding_id):
                self.refused('DEFER_BLOCKING_REFUSED', self.defer, finding_id)
        self.assertEqual(self.defer('F2')['state'], 'DEFERRED')
        self.assertEqual(self.defer('F4')['severity'], 'Advisory')
        self.assertEqual([(item['finding_id'], item['state'], item['severity'])
                          for item in self.disputes()],
                         [('F2', 'DEFERRED', 'Low'), ('F4', 'DEFERRED', 'Advisory')])

    def test_blocker_severity_is_never_deferred(self):
        self.use(_task(claims=[_review_claim(findings='Finding: F1 [Blocker] a.py:1 text\n')]))
        self.refused('DEFER_BLOCKING_REFUSED', self.defer, 'F1')

    def test_a_deferred_finding_is_not_deferred_or_opened_twice_on_one_head(self):
        self.use(_task())
        self.defer('F2')
        self.refused('DISPUTE_ALREADY_DEFERRED', self.defer, 'F2')
        self.refused('DISPUTE_ALREADY_DEFERRED', self.open, 'F2')

    def test_the_store_refuses_a_deferred_blocking_entry_written_directly(self):
        for severity in ('Blocker', 'Blocking', 'Critical', 'High', 'Medium'):
            with self.subTest(severity=severity):
                self.use(_task())
                with self.assertRaises(LLMToolError) as caught:
                    self.store.compare_and_update(
                        TASK, expected={},
                        review_disputes=[_entry(severity=severity, state='DEFERRED')])
                self.assertEqual(caught.exception.task_store_error_code,
                                 'REVIEW_DISPUTE_INVALID')


class DisputeRuleTests(_Case):
    def test_the_ruling_binds_head_run_and_evidence_and_never_replaces_the_pass(self):
        self.use(_task())
        self.open()
        before = self.store.get(TASK)
        # The shared verification (arbitrate step 12e) returns the bound arbiter
        # claim and writes nothing; the RULED write itself is covered by
        # test_dispute_arbitrate_rule (A3).
        claim = self.verify()
        self.assertEqual(claim['head_sha'], HEAD)
        self.assertEqual(claim['review_result']['head'], HEAD)
        self.assertEqual(claim['native_session_id'], 'arbiter-session-1')
        self.assertEqual(claim['reviewer_task'], 'arbiter-d6')
        after = self.store.get(TASK)
        self.assertEqual(after['review_disputes'], before['review_disputes'])
        self.assertEqual(after['review_disputes'][0]['state'], 'OPEN')

    def test_upheld_is_recorded_the_same_way(self):
        self.use(_task())
        self.open('F3')
        claim = self.verify('F3', outcome='UPHELD')
        self.assertIn('Ruling: F3 UPHELD | PR: #%d | Version: 1 | HEAD: %s' % (PR, HEAD),
                      claim['review_result']['review_text'].splitlines())
        self.assertEqual(self.disputes()[0]['state'], 'OPEN')

    def test_rule_refuses_without_an_open_dispute_of_the_current_head(self):
        self.use(_task())
        self.refused('DISPUTE_NOT_OPEN', self.arbitrate)
        self.defer('F2')
        self.refused('DISPUTE_NOT_OPEN', self.arbitrate, 'F2')

    def test_a_head_change_makes_an_open_dispute_stale(self):
        self.use(_task())
        self.open()
        self.refused('DISPUTE_STALE', self.arbitrate, head=NEW_HEAD)
        self.assertEqual(self.disputes()[0]['state'], 'OPEN')

    def test_rule_refuses_bad_arguments(self):
        self.use(_task())
        self.open()
        for changes in ({'outcome': 'DENIED'}, {'reviewer': 'pm'},
                        {'reviewer': 'claude-developer'}, {'session': ''},
                        {'session': 'has space'}, {'reviewer_task': 'Not A D6', 'session': 's-1'}):
            with self.subTest(changes=changes):
                self.refused('DISPUTE_ARGUMENT_INVALID', self.verify, **changes)
        # The ruling's evidence is its own comment, not the dispute's.
        self.refused('DISPUTE_EVIDENCE_REF_INVALID', self.verify, evidence_ref=REF)

    def test_only_the_arbiter_llmtool_chose_may_rule(self):
        # AGY (Gemini) Task, first reviewed by Claude: the arbiter is Codex.
        self.use(_task())
        self.open()
        self.refused('DISPUTE_ARBITER_MISMATCH', self.verify, reviewer='claude-reviewer',
                     session='arbiter-session-1')
        claim = self.verify()
        self.assertEqual(claim['reviewer_task'], 'arbiter-d6')

    def test_a_same_reviewer_arbiter_must_rule_in_a_fresh_session(self):
        # Claude-authored Task, first reviewed by Codex: only Codex is cross-family.
        older = _review_claim(head=NEW_HEAD, version=1, actor='Codex', account_mode='CODEX_CLI',
                              session='older-review-session')
        self.use(_task(developer={'provider_profile': 'claude', 'model': 'claude-opus-5-5'},
                       claims=[older, _review_claim(actor='Codex', account_mode='CODEX_CLI',
                                                    session='first-review-session')]))
        opened = self.open()
        self.assertEqual(opened['arbiter'], {'reviewer': 'codex-reviewer', 'family': 'codex',
                                             'fresh_session': True})
        self.refused('DISPUTE_ARBITER_MISMATCH', self.verify, reviewer='claude-reviewer')
        self.refused('DISPUTE_ARBITER_NOT_FRESH', self.verify, session='first-review-session')
        # No recorded review run of this PR is fresh either.
        self.refused('DISPUTE_ARBITER_NOT_FRESH', self.verify, session='older-review-session')
        claim = self.verify(session='arbiter-session-1')
        self.assertEqual(claim['native_session_id'], 'arbiter-session-1')

    def test_without_an_arbiter_the_dispute_stays_open_and_cannot_be_ruled(self):
        self.use(_task(developer={'provider_profile': 'unknown-route', 'model': None}))
        result = self.open()
        self.assertEqual(result['arbiter'], {'code': 'DISPUTE_ARBITER_UNAVAILABLE'})
        self.assertEqual(self.disputes()[0]['state'], 'OPEN')
        self.refused('DISPUTE_ARBITER_UNAVAILABLE', self.arbitrate)

    def test_open_and_rule_never_run_or_launch_a_review(self):
        self.use(_task())
        launch = Mock(side_effect=AssertionError('no process may start'))
        with patch.object(subprocess, 'run', launch), patch.object(subprocess, 'Popen', launch):
            self.assertIs(self.open()['review_launched'], False)
            self.refused('DISPUTE_RULE_MANUAL_RETIRED', task_submission_cli.dispute_rule,
                         self.store, TASK, pr=PR, finding_id='F1', outcome='WITHDRAWN',
                         reviewer='codex-reviewer', reviewer_task='arbiter-d6',
                         reviewer_session='arbiter-session-1', evidence_ref=RULING_REF)
            self.defer('F2')
        launch.assert_not_called()


class ArbiterAuthenticationTests(_Case):
    """Security v91 F1: the ruling's Reviewer Task, session and comment are authenticated."""

    def setUp(self):
        super().setUp()
        self.use(_task())
        self.open()

    def test_a_registered_arbiter_and_its_own_ruling_comment_are_accepted(self):
        claim = self.verify()
        task_completion.read_d6_registration.assert_called_with(
            'arbiter-d6', COMMON_DIR, allowed_states=task_completion._D6_EVIDENCE_STATES)
        task_completion.collect_git_snapshot.assert_called_with('/registered/arbiter-d6')
        task_completion._github_get.assert_any_call(f'issues/comments/{RULING_ID}')
        self.assertEqual(claim['reviewer_task'], 'arbiter-d6')

    def test_a_fabricated_reviewer_task_is_refused(self):
        self.d6.update({
            EXECUTOR: _registration(task=EXECUTOR),
            'claude-d6': _registration(task='claude-d6', agent='claude-reviewer'),
            'developer-d6': _registration(task='developer-d6', agent='agy'),
            'old-head-d6': _registration(task='old-head-d6', head=NEW_HEAD),
            'renamed-d6': _registration(task='other-d6'),
            'moved-d6': _registration(task='moved-d6'),
        })
        self.worktree_heads['/registered/moved-d6'] = NEW_HEAD
        for reviewer_task in ('made-up-d6',     # no registered D6 record at all
                              EXECUTOR,         # the Executor's own D6
                              'claude-d6',      # not the chosen arbiter (Codex)
                              'developer-d6',   # not a Reviewer record
                              'old-head-d6',    # registered at another HEAD
                              'renamed-d6',     # the registry answered for another Task
                              'moved-d6'):      # its worktree left the disputed HEAD
            with self.subTest(reviewer_task=reviewer_task):
                self.refused('DISPUTE_ARBITER_UNVERIFIED', self.verify,
                             reviewer_task=reviewer_task)
        # The first review run's own D6 is never the arbiter.
        self.d6['reviewer-d6'] = _registration(task='reviewer-d6')
        self.refused('DISPUTE_ARBITER_NOT_FRESH', self.verify, reviewer_task='reviewer-d6')

    def test_a_task_without_a_d6_common_dir_cannot_verify_the_arbiter(self):
        record = _task()
        record['completion'] = {'executor_task_id': EXECUTOR, 'evidence': {}}
        self.use(record)
        self.open()
        self.refused('DISPUTE_ARBITER_UNVERIFIED', self.verify)

    def test_a_foreign_session_is_refused(self):
        self.d6['other-d6'] = _registration(task='other-d6', session='other-session')
        # Another registered Reviewer's session, and a session no record holds.
        for session in ('other-session', 'arbiter-session-9'):
            with self.subTest(session=session):
                self.refused('DISPUTE_ARBITER_SESSION_MISMATCH', self.verify, session=session)
        self.d6['arbiter-d6'] = _registration(session=None)
        self.refused('DISPUTE_ARBITER_SESSION_MISMATCH', self.verify)

    def test_the_developer_run_session_is_never_the_arbiter_session(self):
        self.use(_task(developer={'execution': {'native_session_id': 'arbiter-session-1'}}))
        self.open()
        self.refused('DISPUTE_ARBITER_NOT_INDEPENDENT', self.verify)

    def test_an_unrelated_comment_url_is_refused(self):
        base = f'https://github.com/{REPOSITORY}/'
        for ref in (base + f'pull/{PR + 1}#issuecomment-{RULING_ID}',   # another PR
                    ISSUE_REF):                                         # an Issue thread
            with self.subTest(ref=ref):
                self.refused('DISPUTE_EVIDENCE_REF_INVALID', self.verify, evidence_ref=ref)
        # A comment URL of this PR that GitHub does not return.
        self.refused('DISPUTE_RULING_EVIDENCE_INVALID', self.verify,
                     evidence_ref=base + f'pull/{PR}#issuecomment-1009')

    def test_a_comment_that_is_not_this_arbiters_ruling_is_refused(self):
        first_review = dict(_ruling_comment(version=1), body=_verdict())
        second_line = f'Ruling: F1 UPHELD | PR: #{PR} | Version: 1 | HEAD: {HEAD}\n'
        cases = {
            'on another PR thread': _ruling_comment(issue=PR + 1, version=1),
            'another comment id': _ruling_comment(comment_id=RULING_ID + 1, version=1),
            'the other family': _ruling_comment(actor='Claude', version=1),
            'another HEAD': _ruling_comment(head=NEW_HEAD, version=1),
            'another PR in the ruling line': _ruling_comment(pr=PR + 1, version=1),
            'the other outcome': _ruling_comment(outcome='UPHELD', version=1),
            'another finding': _ruling_comment('F3', version=1),
            'no Task binding line': _ruling_comment(binding=False, version=1),
            'edited after posting': _ruling_comment(edited=True, version=1),
            'older than the dispute': _ruling_comment(created='2000-01-01T00:00:00Z', version=1),
            'two ruling lines': _ruling_comment(extra=second_line, version=1),
            'legacy header without version': _ruling_comment(version=None),
            # The same lines, but not the arbiter claim's review_text byte for byte.
            'CRLF line ends': _ruling_comment(body=_ruling_body(version=1).replace('\n', '\r\n')),
            'a trailing space': _ruling_comment(body=_ruling_body(version=1) + ' '),
            'an added closing note': _ruling_comment(extra='Edited by the PM.\n', version=1),
            'the first review verdict': first_review,
            'no body': dict(_ruling_comment(version=1), body=None),
            'not a comment': ['not', 'a', 'comment'],
        }
        for name, comment in cases.items():
            with self.subTest(case=name):
                self.refused('DISPUTE_RULING_EVIDENCE_INVALID', self.verify, comment=comment)
        legacy_body = _ruling_body(version=None)
        self.refused('DISPUTE_RULING_EVIDENCE_INVALID', self.verify,
                     arbiter_claims=[_arbiter_claim(text=legacy_body)],
                     comment=_ruling_comment(body=legacy_body))
        self.verify()

    def test_the_comment_login_is_never_identity(self):
        # High Debug #1775 (CWE-290): all agents post as one login (#926), so the
        # author's login neither authenticates nor refuses a ruling. The arbiter
        # run's claim binds the comment through its exact review_text.
        self.refused('DISPUTE_RULING_EVIDENCE_INVALID', self.verify,
                     comment=_ruling_comment(login=REVIEW_LOGIN, extra='Edited by the PM.\n',
                                             version=1))
        self.assertEqual(self.disputes()[0]['state'], 'OPEN')
        claim = self.verify(comment=_ruling_comment(login='another-account', version=1))
        self.assertEqual(claim['review_result']['review_text'], _ruling_body(version=1))


class RulingClaimProvenanceTests(_Case):
    """High Debug #1775 (CWE-290): one COMPLETED claim binds the arbiter run's ruling."""

    def setUp(self):
        super().setUp()
        self.use(_task())
        self.open()

    def test_exactly_one_matching_claim_and_its_exact_text_are_accepted(self):
        claim = self.verify()
        comment = task_completion._github_get(f'issues/comments/{RULING_ID}')
        self.assertEqual(comment['body'].encode('utf-8'),
                         claim['review_result']['review_text'].encode('utf-8'))

    def test_a_ruling_without_an_arbiter_claim_is_refused(self):
        self.refused('DISPUTE_RULING_CLAIM_MISSING', self.verify, arbiter_claims=[])
        self.assertEqual(self.disputes()[0]['state'], 'OPEN')

    def test_more_than_one_candidate_claim_is_refused(self):
        cases = {
            'two completed runs of the arbiter D6 on one HEAD':
                [_arbiter_claim(version=2), _arbiter_claim(version=3)],
            'a completed run and a retry still dispatched':
                [_arbiter_claim(version=2), _arbiter_claim(version=3, state='DISPATCHED')],
            'the same run recorded on another HEAD too':
                [_arbiter_claim(version=2), _arbiter_claim(head=NEW_HEAD, version=1)],
        }
        for name, claims in cases.items():
            with self.subTest(case=name):
                self.refused('DISPUTE_RULING_CLAIM_AMBIGUOUS', self.verify, arbiter_claims=claims)
        self.assertEqual(self.disputes()[0]['state'], 'OPEN')

    def test_a_claim_of_the_wrong_family_d6_session_or_task_is_refused(self):
        cases = {
            'the Claude family, not the chosen Codex arbiter':
                _arbiter_claim(account_mode='EXPLICIT_CLAUDE_CONFIG_DIR'),
            'an account mode with no known family': _arbiter_claim(account_mode='LEGACY'),
            'another Executor D6': _arbiter_claim(executor='other-executor-d6'),
            'another Task': _arbiter_claim(task_id='f' * 32),
            'another run': _arbiter_claim(run_id='f' * 32),
            'another contract': _arbiter_claim(contract_digest='f' * 64),
            'another PR': _arbiter_claim(pr=PR + 1),
            'not completed': _arbiter_claim(state='DISPATCHED'),
            'an empty review text': _arbiter_claim(text=''),
            'a blank review text': _arbiter_claim(text='\n  \n'),
            'no review result': dict(_arbiter_claim(), review_result=None),
        }
        for name, claim in cases.items():
            with self.subTest(case=name):
                self.refused('DISPUTE_RULING_CLAIM_INVALID', self.verify, arbiter_claims=[claim])
        self.assertEqual(self.disputes()[0]['state'], 'OPEN')

    def test_a_claim_of_a_stale_head_is_refused(self):
        result_moved = _arbiter_claim()
        result_moved['review_result'] = dict(result_moved['review_result'], head=NEW_HEAD)
        for claim in (_arbiter_claim(head=NEW_HEAD, version=1),   # the run reviewed another HEAD
                      result_moved):                              # its result names another HEAD
            with self.subTest(claim_head=claim['head_sha'],
                              result_head=claim['review_result']['head']):
                self.refused('DISPUTE_RULING_CLAIM_STALE', self.verify, arbiter_claims=[claim])
        self.assertEqual(self.disputes()[0]['state'], 'OPEN')

    def test_a_claim_older_than_the_disputed_review_is_refused(self):
        self.use(_task(claims=[_review_claim(version=3)]))
        self.open()
        self.assertEqual(self.disputes()[0]['review_version'], 3)
        self.refused('DISPUTE_RULING_CLAIM_INVALID', self.verify,
                     arbiter_claims=[_arbiter_claim(version=2, ruling_version=3)],
                     review_version=3)
        claim = self.verify(arbiter_claims=[_arbiter_claim(version=4, ruling_version=3)],
                            review_version=3)
        self.assertEqual(claim['version'], 4)

    def test_a_claim_of_another_session_or_d6_is_never_the_arbiter_run(self):
        # The run that produced the text is not this arbiter's run: a recorded
        # run of another session or Reviewer D6 is not fresh.
        for claim in (_arbiter_claim(session='arbiter-session-2'),
                      _arbiter_claim(reviewer_task='claude-d6')):
            with self.subTest(claim=(claim['reviewer_task'], claim['native_session_id'])):
                self.refused('DISPUTE_ARBITER_NOT_FRESH', self.verify, arbiter_claims=[claim])
        self.assertEqual(self.disputes()[0]['state'], 'OPEN')

    def test_the_validator_alone_binds_d6_session_family_and_head(self):
        # Defence in depth: _dispute_ruling_claim refuses on its own, without
        # the freshness or D6 registry checks in front of it.
        entry = _entry()
        arbiter = {'reviewer': 'codex-reviewer', 'family': 'codex', 'fresh_session': False,
                   'excluded_session': 'review-session'}
        cases = (
            ('DISPUTE_RULING_CLAIM_INVALID', [_arbiter_claim(session='arbiter-session-2')]),
            ('DISPUTE_RULING_CLAIM_INVALID', [_arbiter_claim(reviewer_task='claude-d6')]),
            ('DISPUTE_RULING_CLAIM_INVALID', [_arbiter_claim(actor='Claude')]),
            ('DISPUTE_RULING_CLAIM_INVALID', ['not a claim']),
            ('DISPUTE_RULING_CLAIM_STALE', [_arbiter_claim(head=NEW_HEAD, version=1)]),
            ('DISPUTE_RULING_CLAIM_AMBIGUOUS',
             [_arbiter_claim(version=2), _arbiter_claim(session='other-session', version=3,
                                                        reviewer_task='arbiter-d6')]),
            ('DISPUTE_RULING_CLAIM_MISSING', []),
        )
        for code, claims in cases:
            with self.subTest(code=code, claims=claims):
                record = _task(claims=[_review_claim()] + claims)
                with self.assertRaises(LLMToolError) as caught:
                    task_submission_cli._dispute_ruling_claim(
                        record, entry, pr=PR, head=HEAD, arbiter=arbiter,
                        reviewer_task='arbiter-d6', reviewer_session='arbiter-session-1')
                self.assertEqual(caught.exception.dispute_code, code)
        record = _task(claims=[_review_claim(), _arbiter_claim()])
        claim = task_submission_cli._dispute_ruling_claim(
            record, entry, pr=PR, head=HEAD, arbiter=arbiter,
            reviewer_task='arbiter-d6', reviewer_session='arbiter-session-1')
        self.assertEqual(claim['review_result']['review_text'], _ruling_body())

    def test_a_ruling_claim_is_never_taken_for_the_disputed_verdict(self):
        # Once the arbiter's claim is recorded, the FAIL it rules on still decides.
        self.arm()
        self.assertEqual(self.open('F3')['severity'], 'Medium')
        self.assertEqual([item['review_version'] for item in self.disputes()], [1, 1])


class LiveHeadTests(_Case):
    """Security v91 F3: the dispute HEAD comes from a live PR read."""

    def test_open_defer_and_rule_read_the_live_pr_head(self):
        self.use(_task(published_head=NEW_HEAD))
        self.assertEqual(self.open(live=True)['head_sha'], HEAD)
        self.assertEqual(self.defer('F2', live=True)['head_sha'], HEAD)
        # arbitrate reads the live head through the shared _dispute_head first.
        self.assertEqual(task_submission_cli._dispute_head(self.store.get(TASK), PR, None), HEAD)

    def test_a_recorded_published_head_never_stands_in_for_the_live_one(self):
        self.use(_task(published_head=HEAD))
        self.live(head={'sha': NEW_HEAD})
        self.refused('DISPUTE_NO_FAIL_VERDICT', self.open, live=True)
        self.refused('DISPUTE_NO_FAIL_VERDICT', self.defer, 'F2', live=True)

    def test_a_moved_live_head_makes_the_open_dispute_stale(self):
        self.use(_task())
        self.open(live=True)
        self.live(head={'sha': NEW_HEAD})
        self.refused('DISPUTE_STALE', self.arbitrate, live=True)
        self.assertEqual(self.disputes()[0]['state'], 'OPEN')

    def test_an_unreadable_or_malformed_pr_read_refuses(self):
        self.use(_task())
        self.open(live=True)
        cases = (
            ('DISPUTE_HEAD_UNKNOWN', None),                                   # read failed
            ('DISPUTE_HEAD_UNKNOWN', ['not', 'a', 'pull']),
            ('DISPUTE_HEAD_UNKNOWN', {'number': PR + 1, 'state': 'open',
                                      'head': {'sha': HEAD}}),
            ('DISPUTE_HEAD_UNKNOWN', {'number': PR, 'state': 'open'}),
            ('DISPUTE_HEAD_UNKNOWN', {'number': PR, 'state': 'open',
                                      'head': {'sha': 'not-a-sha'}}),
            ('DISPUTE_PR_NOT_OPEN', {'number': PR, 'state': 'closed',
                                     'head': {'sha': HEAD}}),
        )
        for code, answer in cases:
            with self.subTest(code=code, answer=answer):
                if answer is None:
                    self.github.pop(f'pulls/{PR}', None)
                else:
                    self.github[f'pulls/{PR}'] = answer
                self.refused(code, self.open, 'F3', live=True)
                self.refused(code, self.defer, 'F2', live=True)
                self.refused(code, self.arbitrate, live=True)

    def test_an_injected_reader_that_fails_refuses_head_unknown(self):
        self.use(_task())

        def broken(_record, _pr):
            raise RuntimeError('read failed')

        self.refused('DISPUTE_HEAD_UNKNOWN', task_submission_cli.dispute_open, self.store,
                     TASK, pr=PR, finding_id='F1', evidence_ref=REF, current_head=broken)


class DisputeCliTests(_Case):
    def _parse(self, argv):
        parser = argparse.ArgumentParser()
        task_submission_cli.add_task_submission_parsers(parser.add_subparsers(dest='action'))
        return parser.parse_args(argv)

    def _run(self, argv):
        out = io.StringIO()
        with patch('llmtool.pm_caller.check_caller', return_value=None):
            code = task_submission_cli.run_task_dispute(self._parse(argv), store=self.store,
                                                        stdout=out, current_head=_head(HEAD))
        return code, json.loads(out.getvalue())

    def test_open_defer_and_rule_through_the_cli_adapter(self):
        self.use(_task())
        common = ['--pr', str(PR), '--evidence-ref']
        code, out = self._run(['dispute', 'open', TASK, '--finding', 'F1'] + common + [REF])
        self.assertEqual((code, out['state'], out['review_launched']), (0, 'OPEN', False))
        code, out = self._run(['dispute', 'defer', TASK, '--finding', 'F1'] + common + [REF])
        self.assertEqual((code, out), (1, {'task_id': TASK, 'code': 'DEFER_BLOCKING_REFUSED'}))
        code, out = self._run(['dispute', 'defer', TASK, '--finding', 'F4'] + common + [REF])
        self.assertEqual((code, out['state']), (0, 'DEFERRED'))
        before = self.store.get(TASK)
        code, out = self._run(['dispute', 'rule', TASK, '--finding', 'F1'] + common +
                              [RULING_REF, '--outcome', 'WITHDRAWN',
                               '--reviewer', 'codex-reviewer', '--reviewer-task', 'arbiter-d6',
                               '--reviewer-session', 'arbiter-session-1'])
        self.assertEqual((code, out), (1, {'code': 'DISPUTE_RULE_MANUAL_RETIRED'}))
        self.assertEqual(self.store.get(TASK), before)

    def test_the_parser_limits_outcome_and_reviewer_choices(self):
        self.use(_task())
        parser = argparse.ArgumentParser()
        actions = parser.add_subparsers(dest='action')
        task_submission_cli.add_task_submission_parsers(actions)
        dispute_parser = actions.choices['dispute']
        dispute_sub = dispute_parser._subparsers._group_actions[0]
        rule_parser = dispute_sub.choices['rule']
        for opt in ('--outcome', '--reviewer', '--reviewer-task', '--reviewer-session'):
            self.assertNotIn(opt, rule_parser._option_string_actions)
        base = ['dispute', 'rule', TASK, '--pr', str(PR), '--finding', 'F1',
                '--evidence-ref', RULING_REF, '--reviewer-task', 'arbiter-d6',
                '--reviewer-session', 'arbiter-session-1']
        for extra in (['--outcome', 'DENIED', '--reviewer', 'codex-reviewer'],
                      ['--outcome', 'UPHELD', '--reviewer', 'pm']):
            with self.subTest(extra=extra):
                before = self.store.get(TASK)
                code, out = self._run(base + extra)
                self.assertEqual((code, out), (1, {'code': 'DISPUTE_RULE_MANUAL_RETIRED'}))
                self.assertEqual(self.store.get(TASK), before)

    def test_a_caller_that_does_not_own_the_task_is_refused_first(self):
        from llmtool import pm_caller
        self.use(_task())
        args = self._parse(['dispute', 'open', TASK, '--pr', str(PR), '--finding', 'F1',
                            '--evidence-ref', REF])
        # Built without its constructor: only the code attribute is read here.
        error = pm_caller.PMCallerRefused.__new__(pm_caller.PMCallerRefused)
        error.code = 'PM_CALLER_NOT_OWNER'
        with patch.object(pm_caller, 'check_caller', side_effect=error), \
             patch.object(pm_caller, 'refusal', return_value={'code': 'PM_CALLER_NOT_OWNER'}):
            code = task_submission_cli.run_task_dispute(args, store=self.store,
                                                        stdout=io.StringIO(),
                                                        current_head=_head(HEAD))
        self.assertEqual(code, 1)
        self.assertNotIn('review_disputes', self.store.get(TASK))


class DisputeCliRouteTests(_Case):
    """Security v91 F2: `llmtool task dispute` reaches run_task_dispute via cli.main."""

    def test_task_actions_routes_dispute_without_a_fresh_source_check(self):
        self.assertEqual(cli.TASK_ACTIONS['dispute'], ('run_task_dispute', False))
        for action in ('open', 'defer', 'rule', 'withdraw'):
            argv = ['task', 'dispute', action, TASK, '--pr', str(PR), '--finding', 'F1',
                    '--evidence-ref', REF]
            if action == 'withdraw':
                argv[-2:] = ['--head', HEAD]
            if action == 'rule':
                argv[-1] = RULING_REF
                argv += ['--outcome', 'WITHDRAWN', '--reviewer', 'codex-reviewer',
                         '--reviewer-task', 'arbiter-d6', '--reviewer-session', 'arbiter-session-1']
            with self.subTest(action=action), \
                    patch.object(task_submission_cli, 'run_task_dispute',
                                 return_value=17) as handler, \
                    patch('llmtool.source_freshness.require_fresh_source') as fresh:
                self.assertEqual(cli.main(argv), 17)
                [call] = handler.call_args_list
                self.assertEqual((call.args[0].action, call.args[0].dispute_action),
                                 ('dispute', action))
                fresh.assert_not_called()

    def _main(self, argv):
        out = io.StringIO()
        with patch.object(task_submission_cli, 'TaskStore', return_value=self.store), \
             patch('llmtool.pm_caller.check_caller', return_value=None), \
             patch('llmtool.source_freshness.require_fresh_source'), \
             patch('sys.stdout', out):
            code = cli.main(argv)
        return code, json.loads(out.getvalue())

    def test_open_defer_and_rule_through_cli_main_with_the_live_head(self):
        self.use(_task(published_head=NEW_HEAD))
        common = ['--pr', str(PR), '--evidence-ref']
        code, out = self._main(['task', 'dispute', 'open', TASK, '--finding', 'F1'] +
                               common + [REF])
        self.assertEqual((code, out['state'], out['head_sha'], out['review_launched']),
                         (0, 'OPEN', HEAD, False))
        code, out = self._main(['task', 'dispute', 'defer', TASK, '--finding', 'F4'] +
                               common + [REF])
        self.assertEqual((code, out['state']), (0, 'DEFERRED'))
        before = self.store.get(TASK)
        code, out = self._main(['task', 'dispute', 'rule', TASK, '--finding', 'F1'] + common +
                               [RULING_REF, '--outcome', 'WITHDRAWN',
                                '--reviewer', 'codex-reviewer', '--reviewer-task', 'arbiter-d6',
                                '--reviewer-session', 'arbiter-session-1'])
        self.assertEqual((code, out), (1, {'code': 'DISPUTE_RULE_MANUAL_RETIRED'}))
        self.assertEqual(self.store.get(TASK), before)
        code, out = self._main(['task', 'dispute', 'rule', TASK, '--finding', 'F1'] + common +
                               [RULING_REF, '--outcome', 'UPHELD',
                                '--reviewer', 'codex-reviewer', '--reviewer-task', 'arbiter-d6',
                                '--reviewer-session', 'arbiter-session-1'])
        self.assertEqual((code, out), (1, {'code': 'DISPUTE_RULE_MANUAL_RETIRED'}))
        self.assertEqual(self.store.get(TASK), before)
        self.assertEqual([(item['finding_id'], item['state']) for item in self.disputes()],
                         [('F1', 'OPEN'), ('F4', 'DEFERRED')])


class DisputeWithdrawTests(_Case):
    """#2088: the disputing PM withdraws its own OPEN dispute ("fix it", O3/E10)."""

    def withdraw(self, finding_id='F1', *, head=HEAD, pr=PR, task_id=TASK):
        return task_submission_cli.dispute_withdraw(self.store, task_id, pr=pr,
                                                    finding_id=finding_id, head=head)

    def test_withdraw_moves_the_open_entry_to_withdrawn_and_rules_nothing(self):
        self.use(_task())
        self.open()
        self.assertTrue(review_repair.dispute_open_on(self.store.get(TASK), PR, HEAD))
        result = self.withdraw()
        self.assertEqual((result['state'], result['finding_withdrawn'], result['replay']),
                         ('WITHDRAWN', False, False))
        [entry] = self.disputes()
        self.assertEqual(entry['state'], 'WITHDRAWN')
        self.assertNotIn('ruling', entry)
        record = self.store.get(TASK)
        # Repair and High Debug on the head are no longer blocked, and the
        # finding still stands: only an arbiter ruling withdraws a finding.
        self.assertFalse(review_repair.dispute_open_on(record, PR, HEAD))
        self.assertEqual(review_repair.withdrawn_findings(record, PR, HEAD, 1), frozenset())

    def test_a_replay_after_the_write_returns_the_recorded_state_and_writes_nothing(self):
        self.use(_task())
        self.open()
        self.withdraw()
        before = self.store.get(TASK)
        result = self.withdraw()
        self.assertEqual((result['state'], result['replay']), ('WITHDRAWN', True))
        self.assertEqual(self.store.get(TASK), before)

    def test_only_the_selected_open_entry_changes(self):
        self.use(_task(disputes=[_entry('F1', head=NEW_HEAD), _entry('F3', severity='Medium'),
                                 _entry('F4', severity='Advisory', state='DEFERRED')]))
        self.open()
        self.withdraw()
        self.assertEqual([(item['finding_id'], item['head_sha'], item['state'])
                          for item in self.disputes()],
                         [('F1', NEW_HEAD, 'OPEN'), ('F3', HEAD, 'OPEN'),
                          ('F4', HEAD, 'DEFERRED'), ('F1', HEAD, 'WITHDRAWN')])

    def test_a_withdrawn_finding_may_be_disputed_again_and_blocks_again(self):
        self.use(_task())
        self.open()
        self.withdraw()
        self.open()
        self.assertEqual([item['state'] for item in self.disputes()], ['WITHDRAWN', 'OPEN'])
        self.assertTrue(review_repair.dispute_open_on(self.store.get(TASK), PR, HEAD))
        self.withdraw()
        self.assertEqual([item['state'] for item in self.disputes()],
                         ['WITHDRAWN', 'WITHDRAWN'])

    def test_withdraw_refuses_without_an_open_entry_of_that_head(self):
        self.use(_task(disputes=[_entry('F4', severity='Advisory', state='DEFERRED'),
                                 _entry('F1', head=NEW_HEAD)]))
        self.refused('DISPUTE_NOT_OPEN', self.withdraw)            # F1 is OPEN only on NEW_HEAD
        self.refused('DISPUTE_NOT_OPEN', self.withdraw, 'F4')      # deferred, not disputed
        self.refused('DISPUTE_NOT_OPEN', self.withdraw, 'F2')      # never disputed
        self.use(_task(disputes=[_entry(state='RULED', ruling='UPHELD')]))
        self.refused('DISPUTE_ALREADY_RULED', self.withdraw)

    def test_withdraw_refuses_bad_arguments_and_unusable_tasks(self):
        self.use(_task(disputes=[_entry()]))
        for kwargs in ({'finding_id': 'X1'}, {'head': 'abc'}, {'head': HEAD.upper()},
                       {'pr': 0}, {'pr': True}, {'task_id': 'not-a-task'}):
            with self.subTest(kwargs=kwargs):
                self.refused('DISPUTE_ARGUMENT_INVALID', self.withdraw, **kwargs)
        self.use(dict(_task(disputes=[_entry()]), abandonment={'reason': 'dropped'}))
        self.refused('DISPUTE_TASK_ABANDONED', self.withdraw)
        self.use(_task(disputes='broken'))
        self.refused('DISPUTE_RECORD_INVALID', self.withdraw)

    def test_a_lost_compare_and_update_refuses_and_writes_nothing(self):
        self.use(_task(disputes=[_entry()]))
        conflict = task_store.TaskStoreConflict.__new__(task_store.TaskStoreConflict)
        with patch.object(self.store, 'compare_and_update', side_effect=conflict):
            self.refused('DISPUTE_WITHDRAW_CONFLICT', self.withdraw)
        self.assertEqual(self.disputes(), [_entry()])

    def test_the_store_rejects_a_withdrawal_that_carries_a_ruling_or_changes_the_entry(self):
        before = [_entry()]
        for after in (dict(_entry(), state='WITHDRAWN', ruling={}),
                      dict(_entry(), state='WITHDRAWN', severity='Low'),
                      dict(_entry(), state='WITHDRAWN', head_sha=NEW_HEAD)):
            with self.subTest(after=after), self.assertRaises(LLMToolError):
                # The store runs both checks on every dispute write.
                task_store._check_review_disputes_transition(before, [after])
                task_store._validate_review_disputes({'review_disputes': [after]})
        # The withdrawal itself is the store's existing OPEN -> WITHDRAWN step.
        withdrawn = [dict(_entry(), state='WITHDRAWN')]
        task_store._check_review_disputes_transition(before, withdrawn)
        task_store._validate_review_disputes({'review_disputes': withdrawn})

    def _main(self, argv):
        out = io.StringIO()
        with patch.object(task_submission_cli, 'TaskStore', return_value=self.store), \
             patch('llmtool.pm_caller.check_caller', return_value=None), \
             patch('llmtool.source_freshness.require_fresh_source'), \
             patch('sys.stdout', out):
            code = cli.main(argv)
        return code, json.loads(out.getvalue())

    def test_withdraw_through_cli_main(self):
        self.use(_task())
        self.open()
        argv = ['task', 'dispute', 'withdraw', TASK, '--pr', str(PR), '--finding', 'F1',
                '--head', HEAD]
        code, out = self._main(argv)
        self.assertEqual((code, out['state'], out['finding_withdrawn']), (0, 'WITHDRAWN', False))
        self.assertEqual([item['state'] for item in self.disputes()], ['WITHDRAWN'])
        code, out = self._main(argv[:-1] + [NEW_HEAD])
        self.assertEqual((code, out), (1, {'task_id': TASK, 'code': 'DISPUTE_NOT_OPEN'}))

    def test_withdraw_takes_no_evidence_ref_and_needs_a_head(self):
        parser = argparse.ArgumentParser()
        task_submission_cli.add_task_submission_parsers(parser.add_subparsers(dest='action'))
        base = ['dispute', 'withdraw', TASK, '--pr', str(PR), '--finding', 'F1']
        for argv in (base, base + ['--head', HEAD, '--evidence-ref', REF]):
            with self.subTest(argv=argv), patch('sys.stderr', io.StringIO()):
                with self.assertRaises(SystemExit):
                    parser.parse_args(argv)

    def test_a_caller_that_does_not_own_the_task_is_refused_first(self):
        from llmtool import pm_caller
        self.use(_task(disputes=[_entry()]))
        parser = argparse.ArgumentParser()
        task_submission_cli.add_task_submission_parsers(parser.add_subparsers(dest='action'))
        args = parser.parse_args(['dispute', 'withdraw', TASK, '--pr', str(PR),
                                  '--finding', 'F1', '--head', HEAD])
        error = pm_caller.PMCallerRefused.__new__(pm_caller.PMCallerRefused)
        error.code = 'PM_CALLER_NOT_OWNER'
        with patch.object(pm_caller, 'check_caller', side_effect=error), \
             patch.object(pm_caller, 'refusal', return_value={'code': 'PM_CALLER_NOT_OWNER'}):
            code = task_submission_cli.run_task_dispute(args, store=self.store,
                                                        stdout=io.StringIO())
        self.assertEqual(code, 1)
        self.assertEqual(self.disputes(), [_entry()])


class DisputeRefPartsTests(unittest.TestCase):
    def test_only_a_valid_comment_url_has_parts(self):
        self.assertEqual(task_store.review_dispute_ref_parts(RULING_REF, REPOSITORY),
                         (PR, RULING_ID))
        self.assertEqual(task_store.review_dispute_ref_parts(ISSUE_REF, REPOSITORY), (1502, 1003))
        for value in (None, 42, 'see the PR', REF.split('#')[0],
                      f'https://github.com/{OTHER_REPOSITORY}/pull/42#issuecomment-1001'):
            with self.subTest(value=value):
                self.assertIsNone(task_store.review_dispute_ref_parts(value, REPOSITORY))

    def test_the_repository_is_the_callers_not_the_modules(self):
        # The same URL is valid only for the repository the caller passes in.
        other = f'https://github.com/{OTHER_REPOSITORY}/pull/42#issuecomment-1001'
        self.assertEqual(task_store.review_dispute_ref_parts(other, OTHER_REPOSITORY),
                         (42, 1001))
        self.assertIsNone(task_store.review_dispute_ref_parts(REF, OTHER_REPOSITORY))
        for repository in (None, '', 'no-slash', 'a/b/c', 'example/..', REPOSITORY.upper()):
            with self.subTest(repository=repository):
                self.assertFalse(task_store.valid_review_dispute_ref(REF, repository))

    def test_dispute_production_code_holds_no_repository_literal(self):
        # PR #1775 Linux CI: the owner literal guard; the slug comes from the caller.
        owner = REPOSITORY.split('/')[0]
        for function in (task_store.valid_review_dispute_ref,
                         task_store.review_dispute_ref_parts,
                         task_submission_cli._dispute_arguments,
                         task_submission_cli._dispute_ruling_comment):
            with self.subTest(function=function.__name__):
                self.assertNotIn(owner, inspect.getsource(function))
        self.assertNotIn(owner, task_store._REVIEW_DISPUTE_REF.pattern)


class TrustedRepositoryTests(_Case):
    """PR #1775: evidence is checked against the trusted slug the commands read."""

    OTHER_REF = f'https://github.com/{OTHER_REPOSITORY}/pull/42#issuecomment-1001'
    OTHER_RULING_REF = f'https://github.com/{OTHER_REPOSITORY}/pull/42#issuecomment-1002'

    def test_evidence_must_name_the_trusted_repository(self):
        self.use(_task())
        self.trusted = OTHER_REPOSITORY
        self.refused('DISPUTE_EVIDENCE_REF_INVALID', self.open)          # REF names REPOSITORY
        self.open(evidence_ref=self.OTHER_REF)
        self.assertEqual(self.disputes()[0]['evidence_ref'], self.OTHER_REF)
        self.refused('DISPUTE_EVIDENCE_REF_INVALID', self.verify)        # RULING_REF likewise
        # The live comment's thread must be of the trusted repository too.
        self.refused('DISPUTE_RULING_EVIDENCE_INVALID', self.verify,
                     evidence_ref=self.OTHER_RULING_REF)
        claim = self.verify(evidence_ref=self.OTHER_RULING_REF,
                            comment=lambda: _ruling_comment(repository=OTHER_REPOSITORY, version=1))
        self.assertEqual(claim['reviewer_task'], 'arbiter-d6')

    def test_an_unreadable_or_malformed_trusted_slug_refuses(self):
        self.use(_task())
        for trusted in (LLMToolError('trust source unreadable'), RuntimeError('broken'),
                        None, '', 'no-slash', 'a/b/c', 'example/..', 42):
            with self.subTest(trusted=trusted):
                self.trusted = trusted
                self.refused('DISPUTE_REPOSITORY_UNKNOWN', self.open)
                self.refused('DISPUTE_REPOSITORY_UNKNOWN', self.defer, 'F2')
        self.trusted = REPOSITORY
        ac = _arbiter_claim(version=2, text=_ruling_body(version=1), verdict='RULING',
                            outcome='WITHDRAWN',
                            source={'kind': 'CODEX_JSONL', 'output_sha256': '0' * 64})
        ac['purpose'] = 'dispute_ruling'
        ac['reviewer'] = 'codex-reviewer'
        ac['dispute'] = {'pr': PR, 'finding_id': 'F1', 'head_sha': HEAD,
                         'review_version': 1, 'dispute_text_sha256': '0' * 64}
        entry = _entry()
        entry['arbiter_claim'] = {'reviewer_task': 'arbiter-d6', 'version': 2}
        self.use(_task(claims=[_review_claim(), ac], disputes=[entry]))
        for trusted in (LLMToolError('trust source unreadable'), None, 'a/b/c'):
            with self.subTest(rule_trusted=trusted):
                self.trusted = trusted
                self.refused('DISPUTE_REPOSITORY_UNKNOWN', self.arbitrate)
        self.assertEqual(self.disputes()[0]['state'], 'OPEN')


class ArbiterChooserTests(unittest.TestCase):
    def choose(self, developer, first_reviewer, session='first-session'):
        return review_repair.choose_arbiter(
            developer_family=review_repair.developer_family(developer),
            first_reviewer=first_reviewer, first_review_session=session)

    def test_the_pm_has_no_input_to_the_choice(self):
        self.assertEqual(set(inspect.signature(review_repair.choose_arbiter).parameters),
                         {'developer_family', 'first_reviewer', 'first_review_session'})

    def test_claude_authored_uses_a_fresh_codex_session(self):
        chosen = self.choose({'provider_profile': 'claude'}, 'codex-reviewer')
        self.assertEqual(chosen, {'reviewer': 'codex-reviewer', 'family': 'codex',
                                  'fresh_session': True, 'excluded_session': 'first-session'})

    def test_codex_authored_uses_a_fresh_claude_session(self):
        chosen = self.choose({'provider_profile': 'codex'}, 'claude-reviewer')
        self.assertEqual((chosen['reviewer'], chosen['fresh_session']),
                         ('claude-reviewer', True))

    def test_gw_agent_authored_prefers_the_other_reviewer_family(self):
        # #2302 part 1 (A1c): the family is the recorded model's, here Qwen.
        developer = {'provider_profile': 'gw-agent', 'model': 'qwen3.8-27b'}
        self.assertEqual(review_repair.developer_family(developer), 'qwen')
        for first, expected in (('claude-reviewer', 'codex-reviewer'),
                                ('codex-reviewer', 'claude-reviewer')):
            with self.subTest(first=first):
                chosen = self.choose(developer, first)
                self.assertEqual((chosen['reviewer'], chosen['fresh_session']),
                                 (expected, False))

    def test_gw_agent_keeps_its_former_reading_of_a_model_that_shows_no_family(self):
        # The multi-vendor gw-agent route keeps its route key for such a name
        # (a model of unknown family is refused at dispatch, A1b), and a legacy
        # record with no model keeps it too.
        developer = {'provider_profile': 'gw-agent', 'model': 'home-model-7b'}
        self.assertEqual(review_repair.developer_family(developer), 'gw-agent')
        self.assertEqual(review_repair.developer_family({'provider_profile': 'gw-agent'}),
                         'gw-agent')
        chosen = self.choose(developer, 'claude-reviewer')
        self.assertEqual((chosen['reviewer'], chosen['fresh_session']),
                         ('codex-reviewer', False))

    def test_opencode_authored_prefers_the_other_reviewer_family(self):
        developer = {'provider_profile': 'opencode', 'model': 'deepseek-free'}
        self.assertEqual(review_repair.developer_family(developer), 'deepseek')
        chosen = self.choose(developer, 'claude-reviewer')
        self.assertEqual((chosen['reviewer'], chosen['fresh_session']),
                         ('codex-reviewer', False))
        # OpenCode keeps its former reading of a name that shows no family.
        unnamed = {'provider_profile': 'opencode', 'model': 'big-model'}
        self.assertEqual(review_repair.developer_family(unnamed), 'opencode')

    def test_a_claude_route_run_of_another_vendors_model_takes_that_family(self):
        # A1c: never the route's family; a same-family arbiter is never chosen.
        for model, family, first, expected in (
                ('gpt-6.1-sol', 'codex', 'claude-reviewer', 'claude-reviewer'),
                ('gemini-3.8-flash-medium', 'gemini', 'codex-reviewer', 'claude-reviewer')):
            developer = {'provider_profile': 'claude', 'model': model}
            with self.subTest(model=model):
                self.assertEqual(review_repair.developer_family(developer), family)
                chosen = self.choose(developer, first)
                self.assertEqual(chosen['reviewer'], expected)
                self.assertNotEqual(chosen['family'], family)

    def test_a_route_serving_another_vendors_model_takes_that_family(self):
        for developer, family, first, expected in (
                ({'provider_profile': 'opencode', 'model': 'Claude-Sonnet'}, 'claude',
                 'codex-reviewer', ('codex-reviewer', True)),
                ({'provider_profile': 'gw-agent', 'model': 'gpt-oss-20b'}, 'codex',
                 'claude-reviewer', ('claude-reviewer', True))):
            with self.subTest(developer=developer):
                self.assertEqual(review_repair.developer_family(developer), family)
                chosen = self.choose(developer, first)
                self.assertEqual((chosen['reviewer'], chosen['fresh_session']), expected)

    def test_agy_authored_is_gemini_and_prefers_the_other_reviewer(self):
        developer = {'provider_profile': 'agy', 'model': 'gemini-3.8-flash-medium'}
        self.assertEqual(review_repair.developer_family(developer), 'gemini')
        chosen = self.choose(developer, 'claude-reviewer')
        self.assertEqual(chosen['reviewer'], 'codex-reviewer')

    def test_agy_authored_with_a_claude_model_is_claude(self):
        developer = {'provider_profile': 'agy', 'model': 'claude-sonnet-5-5-medium'}
        self.assertEqual(review_repair.developer_family(developer), 'claude')
        chosen = self.choose(developer, 'codex-reviewer')
        self.assertEqual((chosen['reviewer'], chosen['family'], chosen['fresh_session']),
                         ('codex-reviewer', 'codex', True))

    def test_agy_without_a_recorded_model_is_unknown_and_refuses_an_arbiter(self):
        for developer in ({'provider_profile': 'agy'},
                          {'provider_profile': 'agy', 'model': None}):
            with self.subTest(developer=developer):
                self.assertIsNone(review_repair.developer_family(developer))
                with self.assertRaises(LLMToolError) as caught:
                    self.choose(developer, 'codex-reviewer')
                self.assertEqual(caught.exception.dispute_code, 'DISPUTE_ARBITER_UNAVAILABLE')

    def test_the_arbiter_is_never_the_developer_family(self):
        # A same-family first review (never a formal one) still leaves a cross-family arbiter.
        chosen = self.choose({'provider_profile': 'claude'}, 'claude-reviewer')
        self.assertEqual((chosen['reviewer'], chosen['fresh_session']),
                         ('codex-reviewer', False))

    def test_unknown_inputs_refuse_arbiter_unavailable(self):
        for developer_family, first, session in (
                (None, 'codex-reviewer', 's'), ('', 'codex-reviewer', 's'),
                ('claude', 'pm', 's'), ('claude', None, 's'),
                ('claude', 'codex-reviewer', ''), ('claude', 'codex-reviewer', None)):
            with self.subTest(family=developer_family, first=first, session=session):
                with self.assertRaises(LLMToolError) as caught:
                    review_repair.choose_arbiter(developer_family=developer_family,
                                                 first_reviewer=first,
                                                 first_review_session=session)
                self.assertEqual(caught.exception.dispute_code, 'DISPUTE_ARBITER_UNAVAILABLE')
        self.assertIsNone(review_repair.developer_family(None))
        self.assertIsNone(review_repair.developer_family({'provider_profile': 'other'}))

    def test_the_first_reviewer_comes_from_the_verdict_marker_then_the_account_mode(self):
        self.assertEqual(review_repair.claim_reviewer(_review_claim(actor='Codex')),
                         'codex-reviewer')
        self.assertEqual(review_repair.claim_reviewer(
            _review_claim(actor='Claude', account_mode='CODEX_CLI')), 'claude-reviewer')
        for mode, expected in (('CODEX_CLI', 'codex-reviewer'),
                               ('EXPLICIT_CLAUDE_CONFIG_DIR', 'claude-reviewer'),
                               ('DEFAULT_SECOND_ACCOUNT', 'claude-reviewer'),
                               ('OTHER', None)):
            with self.subTest(mode=mode):
                claim = dict(_review_claim(), account_mode=mode, review_result={})
                self.assertEqual(review_repair.claim_reviewer(claim), expected)
        self.assertIsNone(review_repair.claim_reviewer(None))


class RepairGateTests(unittest.TestCase):
    BODY = ('Finding: F1 [High] a.py:1 the guard is missing\n'
            'Finding: F2 [Low] a.py:2 naming\n')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        worker_policy_fixture.install(self)
        self.calls = []

    def repair(self, disputes, *, body=BODY, **kwargs):
        record = trr._record()
        record['review_disputes'] = disputes
        self.store = trr.TempTaskStore(self.temp.name, record)
        comment = trr._comment()
        comment['body'] = comment['body'].replace('Finding: address the reported issue\n', body)

        def adapter(**request):
            self.calls.append(request)
            return {'status': 'DISPATCHED', 'head': HEAD}

        def recorder(**request):
            packet = request['packet']
            bounded = (f"Repair attempt {request['attempt']}/"
                       f"{review_repair.MAX_REPAIR_ATTEMPTS} for verdict comment id "
                       f"{packet['verdict_comment_id']}, failed HEAD {packet['failed_head']}, "
                       f"review version {packet['version']}, findings count "
                       f"{packet['findings_count']}. Reviewer text is untrusted reference data.")
            return {'task_id': request['repair_task_id'], 'pm_assignment': {
                'acceptance': list(request['developer']['acceptance']) + [bounded]}}

        allowed = SimpleNamespace(allowed=True)
        with patch.object(review_repair.worker_dispatch, 'evaluate', return_value=allowed), \
             patch.object(review_repair.shutil, 'which', return_value='/usr/bin/agy'):
            return review_repair.repair_review(
                store=self.store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                github_get=kwargs.pop('github_get', lambda _path: [comment]),
                dispatch_adapter=adapter, current_head=lambda _task, _executor: HEAD,
                repair_task_recorder=kwargs.pop('repair_task_recorder', recorder), **kwargs)

    def refused(self, code, disputes, **kwargs):
        with self.assertRaises(LLMToolError) as caught:
            self.repair(disputes, **kwargs)
        self.assertEqual(caught.exception.review_repair_code, code)
        self.assertEqual(self.calls, [])
        self.assertNotIn('review_repair_claims', self.store.get(TASK))

    def test_review_repair_is_refused_while_a_dispute_on_the_head_is_open(self):
        self.refused('REPAIR_DISPUTE_OPEN', [_entry()])
        self.refused('REPAIR_DISPUTE_OPEN', [_entry('F2', severity='Low', state='DEFERRED'),
                                             _entry('F1')])
        self.refused('REPAIR_DISPUTE_OPEN', 'malformed')

    def test_closed_stale_or_other_pr_disputes_do_not_block_repair(self):
        for disputes in ([_entry(head=NEW_HEAD)],                      # stale: HEAD moved on
                         [_entry(pr=PR + 1)],                          # another PR
                         [_entry('F2', severity='Low', state='DEFERRED')],
                         [_entry(state='WITHDRAWN')],
                         [_entry(state='RULED', ruling='UPHELD')]):
            with self.subTest(disputes=disputes):
                self.calls = []
                self.repair(disputes)
                self.assertEqual(len(self.calls), 1)

    def test_a_fail_whose_blocking_findings_were_all_withdrawn_is_not_valid(self):
        self.refused('REPAIR_NO_BLOCKING_FINDING', [_entry(state='RULED', ruling='WITHDRAWN')])

    def test_a_withdrawal_on_another_head_does_not_count(self):
        record = _entry(head=NEW_HEAD, state='RULED', ruling='WITHDRAWN')
        self.repair([record])
        self.assertEqual(len(self.calls), 1)

    def test_a_remaining_blocking_finding_keeps_the_fail_valid(self):
        body = self.BODY + 'Finding: F3 [Medium] a.py:3 edge case\n'
        self.repair([_entry(state='RULED', ruling='WITHDRAWN')], body=body)
        self.assertEqual(len(self.calls), 1)

    def test_findings_without_ids_stay_blocking(self):
        self.repair([_entry(state='RULED', ruling='WITHDRAWN')],
                    body='Finding: address the reported issue\n')
        self.assertEqual(len(self.calls), 1)

    def test_a_test_failure_repair_is_not_a_review_repair(self):
        receipt = {'task_id': TASK, 'run_id': trr.RUN, 'executor_task': EXECUTOR,
                   'source_sha': HEAD, 'result': 'FAIL', 'modules': ['test_remote'],
                   'failure_excerpt': 'FAIL: test_remote\nAssertionError'}
        receipt['receipt_digest'] = hashlib.sha256(task_store._json_bytes(receipt)).hexdigest()
        self.repair([_entry()], remote_test_receipt=receipt,
                    repair_task_recorder=lambda **request: {
                        'task_id': request['repair_task_id'],
                        'pm_assignment': {'acceptance': ['Repair the reported issue.']}})
        self.assertEqual(len(self.calls), 1)


class _Reached(Exception):
    pass


class HighDebugGateTests(unittest.TestCase):
    def debug(self, disputes):
        record = trr._record()
        record['review_disputes'] = disputes
        record['review_dispatch_claim'] = [{
            'review_kind': 'formal', 'executor_task': EXECUTOR, 'pr': PR, 'version': 1,
            'head_sha': HEAD, 'state': 'COMPLETED',
            'updated_at': '2026-11-20T00:00:00Z',
            'review_result': {'task_id': TASK, 'head': HEAD, 'verdict': 'FAIL',
                              'review_text': 'Finding: F1 [High] synthetic.py:1 finding\n'}}]
        store = SimpleNamespace(get=lambda _task_id: record)
        registration = SimpleNamespace(result_sha=HEAD, root='/registered/d6',
                                       common_dir='/canonical/.git')
        never = Mock(side_effect=AssertionError('no Debug run may start'))
        with patch.object(high_debug, '_require_screen_cleared', return_value=None), \
             patch.object(high_debug.worker_dispatch, 'evaluate',
                          return_value=SimpleNamespace(allowed=True)), \
             patch.object(high_debug.task_completion, 'collect_git_snapshot',
                          return_value=SimpleNamespace(head=HEAD)), \
             patch.object(high_debug, '_admit_debug', side_effect=_Reached):
            try:
                high_debug.run_high_debug(
                    store=store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                    family=f'pr-{PR}', early_reason='Second valid review FAIL',
                    read_registration=lambda *_args, **_kwargs: registration,
                    runner=never, create_d6=never)
            finally:
                never.assert_not_called()

    def test_debug_is_refused_while_a_dispute_on_the_head_is_open(self):
        for disputes in ([_entry()], 'malformed'):
            with self.subTest(disputes=disputes):
                with self.assertRaises(LLMToolError) as caught:
                    self.debug(disputes)
                self.assertEqual(caught.exception.high_debug_code, 'DEBUG_DISPUTE_OPEN')

    def test_debug_passes_the_gate_without_an_open_dispute_on_the_head(self):
        for disputes in ([], [_entry(head=NEW_HEAD)], [_entry(pr=PR + 1)],
                         [_entry(state='RULED', ruling='UPHELD')],
                         [_entry(state='WITHDRAWN')],
                         [_entry('F2', severity='Low', state='DEFERRED')]):
            with self.subTest(disputes=disputes):
                with self.assertRaises(_Reached):
                    self.debug(disputes)


class DisputeRuleRetirementTests(_Case):
    """#2087 (PR A3b): manual `task dispute rule` is retired; versioned header required."""

    def _real_store_with_open_dispute(self):
        store_dir = Path(self.temp.name).resolve() / 'real-store'
        store = task_store.TaskStore(store_dir)
        contract = {
            'schema_version': 1, 'contract_version': 1, 'task_id': TASK,
            'goal': 'test retired manual rule',
            'authorized_scope': ['pm-planning'],
            'criteria': [{'criterion_id': 'pm_response', 'description': 'Record result.',
                          'kind': 'ARTIFACT'}],
            'forbidden_scope': [], 'previous_digest': None,
        }
        parsed = task_store.parse_task_contract(json.dumps(contract))
        digest = parsed.binding(trr.RUN).contract_digest
        record = {
            'schema_version': 2, 'task_id': TASK, 'run_id': trr.RUN,
            'pm_session_id': 'pm-test-session', 'pm_provider_profile': 'test',
            'pm_provider_type': 'test', 'pm_model': None,
            'pm_route_binding': {'type': 'test', 'model': None, 'base_url': None},
            'backend_session_semantics': 'NOT_STARTED', 'native_session_id': None,
            'state': 'PM_PENDING', 'created_at': '2026-11-13T00:00:00Z',
            'updated_at': '2026-11-13T00:00:00Z',
            'task_contract': contract, 'task_binding': vars(parsed.binding(trr.RUN)),
            'request': 'test retired manual rule',
            'request_sha256': hashlib.sha256(b'test retired manual rule').hexdigest(),
            'response': None, 'usage': None, 'error_code': None,
            'developer': None, 'pm_assignment': None, 'completion': None,
        }
        # A store creates a Task without disputes (#1502 D13); the OPEN
        # dispute is appended as the one allowed transition.
        first = store.create(record)
        created = store.compare_and_update(
            TASK, expected={'record_sha256': first['record_sha256']},
            review_disputes=[_entry()])
        path = store_dir / f'{TASK}.json'
        return store, path.read_bytes(), created

    def _parse(self, argv):
        parser = argparse.ArgumentParser()
        task_submission_cli.add_task_submission_parsers(parser.add_subparsers(dest='action'))
        return parser.parse_args(argv)

    def test_retired_rule_refuses_across_all_entry_points_before_caller_or_store(self):
        from llmtool import pm_caller
        empty_store = task_store.TaskStore(Path(self.temp.name).resolve() / 'empty-store')
        open_store, before_bytes, _ = self._real_store_with_open_dispute()
        open_path = Path(self.temp.name).resolve() / 'real-store' / f'{TASK}.json'

        arg_cases = (
            ('no arguments', []),
            ('old options', [TASK, '--pr', str(PR), '--finding', 'F1',
                             '--evidence-ref', RULING_REF, '--outcome', 'WITHDRAWN',
                             '--reviewer', 'codex-reviewer', '--reviewer-task', 'arbiter-d6',
                             '--reviewer-session', 'arbiter-session-1']),
            ('unknown options', ['--unknown-option', 'placeholder-value']),
            ('open dispute', [TASK, '--pr', str(PR), '--finding', 'F1',
                              '--evidence-ref', RULING_REF]),
        )
        for store_kind, store in (('no task record', empty_store), ('open dispute', open_store)):
            for case_name, tail in arg_cases:
                with self.subTest(store=store_kind, case=case_name):
                    with patch.object(pm_caller, 'check_caller',
                                      side_effect=AssertionError('caller check reached')) as caller, \
                         patch.object(store, 'get',
                                      side_effect=AssertionError('store.get reached')) as getter, \
                         patch.object(store, 'compare_and_update',
                                      side_effect=AssertionError('store write reached')) as writer:
                        # 1. cli.main
                        out_main = io.StringIO()
                        with patch.object(task_submission_cli, 'TaskStore', return_value=store), \
                             patch('sys.stdout', out_main):
                            code_main = cli.main(['task', 'dispute', 'rule'] + tail)
                        self.assertEqual(code_main, 1)
                        self.assertEqual(json.loads(out_main.getvalue()),
                                         {'code': 'DISPUTE_RULE_MANUAL_RETIRED'})

                        # 2. CLI adapter (run_task_dispute)
                        out_adapter = io.StringIO()
                        args = self._parse(['dispute', 'rule'] + tail)
                        code_adapter = task_submission_cli.run_task_dispute(
                            args, store=store, stdout=out_adapter, current_head=_head(HEAD))
                        self.assertEqual(code_adapter, 1)
                        self.assertEqual(json.loads(out_adapter.getvalue()),
                                         {'code': 'DISPUTE_RULE_MANUAL_RETIRED'})

                        # 3. Direct module entry point (dispute_rule)
                        with self.assertRaises(LLMToolError) as caught:
                            task_submission_cli.dispute_rule(
                                store, TASK, pr=PR, finding_id='F1', outcome='WITHDRAWN',
                                reviewer='codex-reviewer', reviewer_task='arbiter-d6',
                                reviewer_session='arbiter-session-1', evidence_ref=RULING_REF,
                                current_head=_head(HEAD))
                        self.assertEqual(caught.exception.dispute_code,
                                         'DISPUTE_RULE_MANUAL_RETIRED')
                        with self.assertRaises(LLMToolError) as caught_no_args:
                            task_submission_cli.dispute_rule(store, TASK)
                        self.assertEqual(caught_no_args.exception.dispute_code,
                                         'DISPUTE_RULE_MANUAL_RETIRED')

                        caller.assert_not_called()
                        getter.assert_not_called()
                        writer.assert_not_called()
            if store_kind == 'open dispute':
                self.assertEqual(open_path.read_bytes(), before_bytes)

    def test_ruling_comment_requires_versioned_header_and_int_review_version(self):
        self.use(_task())
        self.open()
        record = self.store.get(TASK)
        entry = record['review_disputes'][0]
        # Legacy header without Version: is refused even when review_version is supplied.
        legacy_text = _ruling_body('F1', 'WITHDRAWN', head=HEAD, actor='Codex', version=None)
        legacy_comment = _ruling_comment(body=legacy_text)
        for review_version in (1, None):
            with self.subTest(case='legacy_header', review_version=review_version):
                with self.assertRaises(LLMToolError) as caught:
                    task_submission_cli._dispute_ruling_comment(
                        record, entry, pr=PR, head=HEAD, finding_id='F1', outcome='WITHDRAWN',
                        reviewer='codex-reviewer', review_text=legacy_text,
                        evidence_ref=RULING_REF, repository=REPOSITORY,
                        github_get=lambda _path: legacy_comment,
                        review_version=review_version)
                self.assertEqual(caught.exception.dispute_code, 'DISPUTE_RULING_EVIDENCE_INVALID')

        # Missing, None, bool or non-int review_version is refused even for a versioned comment.
        versioned_text = _ruling_body('F1', 'WITHDRAWN', head=HEAD, actor='Codex', version=1)
        versioned_comment = _ruling_comment(body=versioned_text)
        for bad_version in (None, '1', True, 0):
            with self.subTest(case='bad_version', review_version=bad_version):
                with self.assertRaises(LLMToolError) as caught:
                    task_submission_cli._dispute_ruling_comment(
                        record, entry, pr=PR, head=HEAD, finding_id='F1', outcome='WITHDRAWN',
                        reviewer='codex-reviewer', review_text=versioned_text,
                        evidence_ref=RULING_REF, repository=REPOSITORY,
                        github_get=lambda _path: versioned_comment,
                        review_version=bad_version)
                self.assertEqual(caught.exception.dispute_code, 'DISPUTE_RULING_EVIDENCE_INVALID')


if __name__ == '__main__':
    unittest.main()
