"""#3830 T2: a labelled same-family formal verdict counts with the mode on.

Design note docs/design/single-ai-mode-3830.md sections 3.2, 4.3 and 4.5.
The two readers are ``review_result`` (recording) and
``task_completion.collect_github_evidence`` (completion evidence).

Tests set the mode by replacing the policy reader
(``repair_policy.load_policy``), never by editing the repository policy.json.
GitHub, the Reviewer D6 registry, Git and CI are replaced by fixed fakes. No
credential-shaped string is used. No subprocess, no network.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import repair_policy, review_result, task_completion
from llmtool.errors import LLMToolError


BASE = {
    'schema_version': 1, 'repair_max': 5, 'parent_debug_max': 3,
    'group_debug_max': 3, 'child_max': 3, 'replan_max': 1,
    'test_fail_max': 5, 'review_fail_max': 6,
    'waiting_notify_after_hours': 24,
}
TASK = '1' * 32
RUN = '2' * 32
CONTRACT = '3' * 64
HEAD = '4' * 40
PR = 7
EXECUTOR = 'executor-task'
STAMP = '2026-10-21T10:00:00Z'
ACCEPT = 'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT'
BINDING = (f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} '
           f'contract={CONTRACT} head={HEAD}')
SECURITY_BINDING = (f'LLMTOOL-SECURITY-REVIEW-BINDING v1 task={TASK} run={RUN} '
                    f'contract={CONTRACT} head={HEAD}')
FINDING = 'Finding: F1 [High] tools/example.py:1 placeholder finding'


def _label(author, reviewer):
    return f'LLMTOOL-SAME-FAMILY-REVIEW v1 author={author} reviewer={reviewer}'


def _marker(actor, status):
    return (f'<!-- activity: type=review_verdict actor={actor} '
            f'target=PM status={status} -->')


def _pass(actor, label=None, version=1):
    """A formal PASS; the label, when given, is line 5 (after the whole header)."""
    lines = [_marker(actor, 'PASS'), f'Verdict: PASS | Version: v{version} | HEAD: {HEAD}',
             ACCEPT, BINDING]
    if label is not None:
        lines.append(label)
    lines.append('Evidence: placeholder evidence.')
    return '\n'.join(lines)


def _fail(actor, label=None, marker_status='FAIL'):
    """A formal FAIL; the label, when given, is line 4 (after the whole header)."""
    lines = [_marker(actor, marker_status), f'Verdict: FAIL | Version: v1 | HEAD: {HEAD}',
             BINDING]
    if label is not None:
        lines.append(label)
    lines.append(FINDING)
    return '\n'.join(lines)


def _task(developer_profile, claims=()):
    return {'task_id': TASK, 'run_id': RUN, 'schema_version': 2,
            'pm_session_id': 'pm-session-placeholder',
            'task_binding': {'contract_digest': CONTRACT},
            'developer': {'provider_profile': developer_profile},
            'review_dispatch_claim': list(claims)}


def _mode(on):
    """Replace the policy reader: the mode on, off (False) or absent (None)."""
    policy = dict(BASE) if on is None else dict(BASE, single_ai_mode=on)
    return patch.object(repair_policy, 'load_policy', return_value=policy)


class _Store:
    def __init__(self, task):
        self.task = task
        self.events = []

    def get(self, task_id):
        return self.task

    def record_completion_event(self, task_id, **event):
        self.events.append(event)
        return {'created': True}


def _completed_claim(text, word, *, kind='formal', version=1):
    return {'review_kind': kind, 'version': version, 'executor_task': EXECUTOR,
            'pr': PR, 'head_sha': HEAD, 'state': 'COMPLETED',
            'reviewer': 'codex-reviewer', 'updated_at': STAMP,
            'review_result': {'task_id': TASK, 'run_id': RUN,
                              'contract_digest': CONTRACT, 'head': HEAD,
                              'verdict': word, 'review_text': text}}


def _record(developer, text, word, *, mode, kind='formal', version=1):
    """Record a COMPLETED claim's stored verdict; return (output, store) or the code."""
    store = _Store(_task(developer, [_completed_claim(text, word, kind=kind,
                                                      version=version)]))
    with _mode(mode):
        try:
            output = review_result.record_review_result(
                store=store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                version=version, kind=kind)
        except LLMToolError as error:
            return getattr(error, 'review_dispatch_code', None), store
    return output, store


SAME = {'author': 'codex', 'reviewer': 'codex'}


class RecordingTests(unittest.TestCase):
    """The review-result path, with a Codex Reviewer and a Codex-written head."""

    def test_mode_on_records_a_labelled_same_family_pass_and_fail(self):
        label = _label('codex', 'codex')
        output, store = _record('codex', _pass('Codex', label), 'PASS', mode=True)
        self.assertEqual(output['state'], 'REVIEW_PASS')
        self.assertEqual(output['same_family_review'], SAME)
        self.assertEqual(len(store.events), 1)
        output, store = _record('codex', _fail('Codex', label), 'FAIL', mode=True)
        self.assertEqual(output['state'], 'REVIEW_FAIL')
        self.assertEqual(output['same_family_review'], SAME)
        self.assertEqual(len(store.events), 1)

    def test_mode_on_refuses_a_same_family_verdict_without_a_valid_label(self):
        label = _label('codex', 'codex')
        cases = (
            ('PASS without label', _pass('Codex'), 'PASS'),
            ('FAIL without label', _fail('Codex'), 'FAIL'),
            ('PASS label in the other-verdict place',
             '\n'.join(_pass('Codex').split('\n')[:3] + [label] +
                       _pass('Codex').split('\n')[3:]), 'PASS'),
            ('FAIL label after the findings', _fail('Codex') + '\n' + label, 'FAIL'),
            ('PASS label with a wrong author family',
             _pass('Codex', _label('claude', 'codex')), 'PASS'),
            ('FAIL label with a wrong reviewer family',
             _fail('Codex', _label('codex', 'claude')), 'FAIL'),
        )
        for name, text, word in cases:
            with self.subTest(case=name):
                code, store = _record('codex', text, word, mode=True)
                self.assertEqual(code, 'REVIEW_RESULT_INVALID')
                self.assertEqual(store.events, [])

    def test_mode_off_refuses_a_labelled_same_family_verdict_as_an_unlabelled_one(self):
        label = _label('codex', 'codex')
        for mode in (False, None):
            for text, word in ((_pass('Codex', label), 'PASS'), (_pass('Codex'), 'PASS'),
                               (_fail('Codex', label), 'FAIL'), (_fail('Codex'), 'FAIL')):
                with self.subTest(mode=mode, text=text):
                    code, store = _record('codex', text, word, mode=mode)
                    self.assertEqual(code, 'REVIEW_RESULT_INVALID')
                    self.assertEqual(store.events, [])

    def test_cross_family_answers_are_the_same_in_both_modes_with_no_field(self):
        label = _label('codex', 'codex')
        for text, word, state in ((_pass('Codex'), 'PASS', 'REVIEW_PASS'),
                                  (_pass('Codex', label), 'PASS', 'REVIEW_PASS'),
                                  (_fail('Codex'), 'FAIL', 'REVIEW_FAIL')):
            with self.subTest(text=text):
                on, on_store = _record('claude', text, word, mode=True)
                off, off_store = _record('claude', text, word, mode=False)
                self.assertEqual(on, off)
                self.assertEqual(on['state'], state)
                self.assertNotIn('same_family_review', on)
                self.assertEqual(on_store.events, off_store.events)

    def test_mode_on_never_accepts_a_same_family_security_verdict(self):
        security = '\n'.join((
            '<!-- activity: type=security_review_verdict actor=Codex target=PM status=PASS -->',
            f'Verdict: PASS | Version: v91 | HEAD: {HEAD}', 'SECURITY ACCEPT',
            SECURITY_BINDING, _label('codex', 'codex'), 'Evidence: placeholder.'))
        code, store = _record('codex', security, 'PASS', mode=True,
                              kind='security', version=91)
        self.assertEqual(code, 'REVIEW_RESULT_INVALID')
        self.assertEqual(store.events, [])
        # The same text is a security PASS for a cross-family head.
        output, _ = _record('claude', security, 'PASS', mode=True,
                            kind='security', version=91)
        self.assertEqual(output['state'], 'REVIEW_PASS')
        self.assertNotIn('same_family_review', output)


SLUG = 'example-owner/example-repo'
CI = {'successful_checks': ['check'], 'required_checks': ['check'],
      'check_outcomes': {}, 'docs_only': False, 'workflow_path': 'ci.yml',
      'workflow_name': 'ci', 'workflow_id': 1, 'run_id': 1, 'run_attempt': 1,
      'run_number': 1, 'check_ids': [1]}


def _collect(developer, body, *, mode):
    """Gather completion evidence for one Claude Reviewer verdict comment."""
    pr = {'state': 'open', 'merged': False, 'head': {'sha': HEAD, 'ref': 'branch'},
          'base': {'repo': {'full_name': SLUG}}, 'user': {'login': 'author-user'}}
    comments = [{'id': 42, 'user': {'login': 'reviewer-user'}, 'body': body,
                 'created_at': STAMP, 'updated_at': STAMP}]
    answers = {f'pulls/{PR}': pr, f'pulls/{PR}/reviews?per_page=100': [],
               f'issues/{PR}/comments?per_page=100': comments}
    reviewer = SimpleNamespace(
        github_login='reviewer-user', trusted_agent_id='claude-reviewer',
        session_ref='reviewer-session', native_session_id='native-reviewer',
        root='/reviewer-root', common_dir='/common', branch='review/branch')
    snapshot = SimpleNamespace(common_dir='/common', branch='review/branch', head=HEAD)
    with _mode(mode), \
            patch.object(task_completion, '_resolve_ci_profile', return_value=None), \
            patch.object(task_completion, '_trusted_slug', return_value=SLUG), \
            patch.object(task_completion, '_github_get', side_effect=answers.__getitem__), \
            patch.object(task_completion, 'read_d6_registration', return_value=reviewer), \
            patch.object(task_completion, 'collect_git_snapshot', return_value=snapshot), \
            patch.object(task_completion, '_collect_ci_evidence', return_value=dict(CI)), \
            patch.object(task_completion, '_not_run_checks', return_value=()):
        return task_completion.collect_github_evidence(
            pr_number=PR, result_sha=HEAD, task_id=TASK, run_id=RUN,
            contract_digest=CONTRACT, executor_identity='claude',
            executor_session_ref='developer-session',
            executor_native_session_id='native-developer',
            reviewer_task_id='reviewer-task', common_dir='/common',
            task_record=_task(developer))


class CompletionTests(unittest.TestCase):
    """The completion evidence, with a Claude Reviewer."""

    def test_mode_on_a_labelled_same_family_pass_counts_and_says_so(self):
        result = _collect('claude', _pass('Claude', _label('claude', 'claude')), mode=True)
        self.assertEqual(result['missing_gates'], [])
        self.assertEqual(result['evidence']['formal_review_state'], 'ACCEPTED')
        self.assertEqual(result['evidence']['same_family_review'],
                         {'author': 'claude', 'reviewer': 'claude'})

    def test_mode_on_a_labelled_same_family_fail_is_a_fail_not_a_family_refusal(self):
        result = _collect('claude', _fail('Claude', _label('claude', 'claude'), 'FIX'),
                          mode=True)
        self.assertIn('FORMAL_REVIEW_NOT_ACCEPTED', result['missing_gates'])
        self.assertNotIn('REVIEW_DEVELOPER_FAMILY_UNSUPPORTED', result['missing_gates'])
        self.assertEqual(result['evidence']['formal_review_state'], 'UNVERIFIED')

    def test_mode_on_a_same_family_pass_without_a_valid_label_is_refused(self):
        label = _label('claude', 'claude')
        plain = _pass('Claude').split('\n')
        cases = (
            ('no label', _pass('Claude')),
            ('label in the other-verdict place', '\n'.join(plain[:3] + [label] + plain[3:])),
            ('label at the end', _pass('Claude') + '\n' + label),
            ('wrong author family', _pass('Claude', _label('codex', 'claude'))),
            ('wrong reviewer family', _pass('Claude', _label('claude', 'codex'))),
        )
        for name, body in cases:
            with self.subTest(case=name):
                result = _collect('claude', body, mode=True)
                self.assertIn('REVIEW_DEVELOPER_FAMILY_UNSUPPORTED', result['missing_gates'])
                self.assertEqual(result['evidence']['formal_review_state'], 'UNVERIFIED')
                self.assertNotIn('same_family_review', result['evidence'])

    def test_mode_off_refuses_a_labelled_same_family_pass_as_an_unlabelled_one(self):
        for mode in (False, None):
            labelled = _collect('claude', _pass('Claude', _label('claude', 'claude')),
                                mode=mode)
            unlabelled = _collect('claude', _pass('Claude'), mode=mode)
            with self.subTest(mode=mode):
                self.assertIn('REVIEW_DEVELOPER_FAMILY_UNSUPPORTED',
                              labelled['missing_gates'])
                self.assertEqual(labelled['missing_gates'], unlabelled['missing_gates'])
                self.assertNotIn('same_family_review', labelled['evidence'])

    def test_cross_family_evidence_is_the_same_in_both_modes_with_no_field(self):
        for body in (_pass('Claude'), _pass('Claude', _label('claude', 'claude')),
                     _fail('Claude', marker_status='FIX')):
            with self.subTest(body=body):
                on = _collect('codex', body, mode=True)
                off = _collect('codex', body, mode=False)
                self.assertEqual(on, off)
                self.assertNotIn('same_family_review', on['evidence'])
        self.assertEqual(_collect('codex', _pass('Claude'), mode=True)['missing_gates'], [])


if __name__ == '__main__':
    unittest.main()
