"""#2680 P1-4k: collect_github_evidence takes kinds, versions and words from review_classify.

The reader in task_completion.collect_github_evidence accepts a structured
Codex or AGY PASS comment only when exactly one COMPLETED claim matches it.
The claim's kind, version and stored verdict word now come from
review_classify (classify_item_kind, classify_item_version,
classify_stored_verdict), and the comment's marker word, status word and
classifier outcome from classify_verdict_word.

Each row below records the result before (``old``) and after (``new``) this
change. Rows whose ``old`` and ``new`` differ are the visible changes:

- CHANGE-1: a stored ruling claim (purpose ``dispute_ruling``, no
  review_kind) at the comment version with a stored ``PASS``: accepted
  before (review_result.review_kind read it as formal), not accepted now
  (review_classify says ``ruling``, not ``formal``).
- CHANGE-2: a claim with another ``purpose`` value: accepted before, not now
  (``unknown``).
- CHANGE-3: a claim with a ``purpose`` and ``review_kind`` ``formal``:
  accepted before, not now (``unknown``).
- CHANGE-4: an unkinded claim whose version is ``True`` or ``1.0`` against a
  v1 comment: accepted before (both equal 1 and read as formal), not now
  (``unknown``).
- CHANGE-5: a ``review_kind`` that is a ``str`` subclass equal to ``formal``:
  accepted before, not now (``unknown``).
- CHANGE-6: ``review_kind`` ``formal`` with version ``True``: accepted before
  (``True == 1``), not now (version ``unknown``).
- CHANGE-7: a stored verdict that is a ``str`` subclass equal to ``PASS``:
  accepted before, not now (``unknown``).
- CHANGE-8: one recognised matching claim plus one claim review_classify
  answers ``unknown`` for, both at the comment version with ``PASS``: not
  accepted before (two matches), accepted now (the unknown claim is skipped
  by itself and does not change the result of the recognised claim).
- CHANGE-9: a comment classifier outcome that is a ``str`` subclass equal to
  ``REVIEW_PASS``: accepted before, not now (``unknown`` at the event outcome
  place). review_result._comment_verdict returns exact strings, so this is
  not reachable through the real classifier.

A structured PASS that is not accepted stays advisory and is skipped, so with
no other evidence completion refuses ``FORMAL_REVIEW_MISSING``.

GitHub, the D6 registry, Git, CI and the comment classifier
review_result._comment_verdict are replaced by test doubles; the claim
matching and the word classification run for real. No credential-shaped
string is used: the hex values are synthetic head, Task and digest ids.
"""

from __future__ import annotations

import copy
import unittest
from types import SimpleNamespace
from unittest import mock

from llmtool import review_classify, review_result, task_completion


SHA = 'a' * 40
PR_NUMBER = 12
SLUG = 'example-owner/example-repo'
TASK_ID = '1' * 32
RUN_ID = '2' * 32
DIGEST = '3' * 64
REVIEWER_TASK = 'reviewer-task'
REVIEWER_LOGIN = 'reviewer-user'
STAMP = '2026-12-01T10:00:00Z'
ACCEPTED = 'ACCEPTED'
MISSING = 'MISSING'
NOT_ACCEPTED = 'NOT_ACCEPTED'


class _Str(str):
    """A str subclass; review_classify accepts only an exact str."""


def _body(version=1, marker='PASS', status='PASS', actor='Codex'):
    binding = task_completion._review_binding_line(TASK_ID, RUN_ID, DIGEST, SHA)
    return '\n'.join((
        '<!-- activity: type=review_verdict actor=%s target=PM status=%s -->'
        % (actor, marker),
        'Verdict: %s | Version: v%d | HEAD: %s' % (status, version, SHA),
        'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT',
        binding))


def _claim(version=1, verdict='PASS', body=None, **changes):
    claim = {'pr': PR_NUMBER, 'head_sha': SHA, 'reviewer_task': REVIEWER_TASK,
             'version': version, 'state': 'COMPLETED',
             'review_result': {'task_id': TASK_ID, 'run_id': RUN_ID,
                               'contract_digest': DIGEST, 'head': SHA,
                               'verdict': verdict,
                               'review_text': _body(version) if body is None else body}}
    claim.update(changes)
    return claim


def _ruling_claim(version=1):
    return _claim(version, purpose='dispute_ruling', reviewer='claude-reviewer',
                  dispute={'pr': PR_NUMBER, 'finding_id': 'F1', 'head_sha': SHA,
                           'review_version': 1, 'dispute_text_sha256': 'c' * 64})


def _record(claims):
    return {'task_id': TASK_ID, 'run_id': RUN_ID,
            'developer': {'provider_profile': 'claude'},
            'task_binding': {'contract_digest': DIGEST},
            'review_dispatch_claim': claims}


def _ci():
    return {'successful_checks': ['ci'], 'required_checks': ['ci'],
            'check_outcomes': {}, 'docs_only': False, 'workflow_path': 'p',
            'workflow_name': 'n', 'workflow_id': 1, 'run_id': 2,
            'run_attempt': 1, 'run_number': 3, 'check_ids': [4]}


def _collect(claims, *, body=None, outcome='REVIEW_PASS'):
    """Run the real reader with doubles for GitHub, D6, Git, CI and the comment classifier."""
    comment = {'id': 7, 'user': {'login': REVIEWER_LOGIN},
               'body': _body() if body is None else body,
               'created_at': STAMP, 'updated_at': STAMP}
    responses = {
        f'pulls/{PR_NUMBER}': {
            'state': 'open', 'merged': False,
            'head': {'sha': SHA, 'ref': 'fix/branch'},
            'base': {'ref': 'main', 'repo': {'full_name': SLUG}},
            'user': {'login': 'author-user'}},
        f'pulls/{PR_NUMBER}/reviews?per_page=100': [],
        f'issues/{PR_NUMBER}/comments?per_page=100': [comment],
    }
    reviewer = SimpleNamespace(
        trusted_agent_id='codex-reviewer', session_ref='reviewer-session',
        native_session_id='native-reviewer', github_login=REVIEWER_LOGIN,
        root='/reviewer', common_dir='/common', branch='review/branch')
    snapshot = SimpleNamespace(common_dir='/common', branch='review/branch', head=SHA)
    verdict = mock.Mock(return_value=(None, None, outcome))
    with mock.patch.object(task_completion, '_resolve_ci_profile', return_value=None), \
            mock.patch.object(task_completion, '_trusted_slug', return_value=SLUG), \
            mock.patch.object(task_completion, '_github_get',
                              side_effect=lambda path: responses[path]), \
            mock.patch.object(task_completion, 'read_d6_registration',
                              return_value=reviewer), \
            mock.patch.object(task_completion, 'collect_git_snapshot',
                              return_value=snapshot), \
            mock.patch.object(task_completion, '_review_family_compatible',
                              return_value=True), \
            mock.patch.object(task_completion, '_collect_ci_evidence',
                              return_value=_ci()), \
            mock.patch.object(task_completion, '_not_run_checks', return_value=()), \
            mock.patch.object(review_result, '_comment_verdict', verdict):
        result = task_completion.collect_github_evidence(
            pr_number=PR_NUMBER, result_sha=SHA, task_id=TASK_ID, run_id=RUN_ID,
            contract_digest=DIGEST, executor_identity='executor-agent',
            executor_session_ref='executor-session',
            executor_native_session_id='native-executor',
            reviewer_task_id=REVIEWER_TASK, common_dir='/common',
            task_record=_record(claims))
    return result, verdict


def _state(result):
    """ACCEPTED, MISSING (the structured PASS was skipped) or NOT_ACCEPTED."""
    gates = result['missing_gates']
    if result['evidence']['formal_review_state'] == 'ACCEPTED' and gates == []:
        return ACCEPTED
    if gates == ['FORMAL_REVIEW_MISSING']:
        return MISSING
    if gates == ['FORMAL_REVIEW_NOT_ACCEPTED']:
        return NOT_ACCEPTED
    raise AssertionError('unexpected result: %r' % (gates,))


def _review_kind_before_2680(item):
    """A frozen copy of review_result.review_kind before it read review_classify."""
    if 'review_kind' in item:
        return item['review_kind'] if item['review_kind'] in ('formal', 'security') else None
    version = item.get('version')
    return None if type(version) is int and version >= 91 else 'formal'


def _old_match(claim, version):
    """The kind, version and word part of the match before this change."""
    return (_review_kind_before_2680(claim) == 'formal' and
            claim.get('version') == version and
            claim['review_result'].get('verdict') == 'PASS')


# (case, claims, comment version, old, new). The other match fields hold.
CLAIM_ROWS = (
    # Recognised claims: the same result as before.
    ('unkinded formal v1', [_claim()], 1, ACCEPTED, ACCEPTED),
    ('formal key v1', [_claim(review_kind='formal')], 1, ACCEPTED, ACCEPTED),
    ('formal key v95', [_claim(95, review_kind='formal')], 95, ACCEPTED, ACCEPTED),
    ('formal v1 beside a security v1 claim',
     [_claim(), _claim(review_kind='security')], 1, ACCEPTED, ACCEPTED),
    ('formal v1 beside a FIX claim at v2', [_claim(), _claim(2, 'FIX')], 1,
     ACCEPTED, ACCEPTED),
    ('formal v1 stored FIX', [_claim(verdict='FIX')], 1, MISSING, MISSING),
    ('formal v1 stored FAIL', [_claim(verdict='FAIL')], 1, MISSING, MISSING),
    ('formal v1 stored BLOCKED', [_claim(verdict='BLOCKED')], 1, MISSING, MISSING),
    ('security key v91', [_claim(91, review_kind='security')], 91, MISSING, MISSING),
    ('unkinded v91', [_claim(91)], 91, MISSING, MISSING),
    ('formal claim at another version', [_claim(2, body=_body(1))], 1,
     MISSING, MISSING),
    ('two recognised formal matches', [_claim(), _claim(review_kind='formal')], 1,
     MISSING, MISSING),
    # Unknown to review_classify before and after.
    ('unknown review_kind value', [_claim(review_kind='other')], 1, MISSING, MISSING),
    ('stored word in lower case', [_claim(verdict='pass')], 1, MISSING, MISSING),
    # Visible changes (see the module docstring).
    ('CHANGE-1 stored ruling claim', [_ruling_claim()], 1, ACCEPTED, MISSING),
    ('CHANGE-2 other purpose', [_claim(purpose='other')], 1, ACCEPTED, MISSING),
    ('CHANGE-3 purpose with review_kind formal',
     [_claim(purpose='other', review_kind='formal')], 1, ACCEPTED, MISSING),
    ('CHANGE-4 unkinded bool version', [_claim(True, body=_body(1))], 1,
     ACCEPTED, MISSING),
    ('CHANGE-4 unkinded float version', [_claim(1.0, body=_body(1))], 1,
     ACCEPTED, MISSING),
    ('CHANGE-5 str subclass review_kind', [_claim(review_kind=_Str('formal'))], 1,
     ACCEPTED, MISSING),
    ('CHANGE-6 formal key with bool version',
     [_claim(True, body=_body(1), review_kind='formal')], 1, ACCEPTED, MISSING),
    ('CHANGE-7 str subclass stored PASS', [_claim(verdict=_Str('PASS'))], 1,
     ACCEPTED, MISSING),
    ('CHANGE-8 recognised claim beside an other-purpose claim',
     [_claim(), _claim(purpose='other')], 1, MISSING, ACCEPTED),
    ('CHANGE-8 recognised claim beside a bool-version claim',
     [_claim(), _claim(True, body=_body(1))], 1, MISSING, ACCEPTED),
    ('CHANGE-8 unknown claim listed first',
     [_claim(review_kind=_Str('formal')), _claim()], 1, MISSING, ACCEPTED),
)


class ClaimClassificationTest(unittest.TestCase):
    def test_every_row_gives_the_new_result(self):
        for case, claims, version, _old, new in CLAIM_ROWS:
            with self.subTest(case=case):
                before = copy.deepcopy(claims)
                result, verdict = _collect(claims, body=_body(version))
                self.assertEqual(_state(result), new)
                self.assertEqual(claims, before)
                self.assertEqual(verdict.call_args.kwargs['version'], version)

    def test_the_old_column_is_the_old_kind_version_and_word_match(self):
        # Every other match field holds in every row, so the old result was
        # ACCEPTED exactly when one claim passed the old kind, version and
        # word test.
        for case, claims, version, old, _new in CLAIM_ROWS:
            with self.subTest(case=case):
                count = sum(1 for claim in claims if _old_match(claim, version))
                self.assertEqual(old, ACCEPTED if count == 1 else MISSING)

    def test_recognised_rows_behave_as_before(self):
        for case, claims, version, old, new in CLAIM_ROWS:
            if not case.startswith('CHANGE-'):
                with self.subTest(case=case):
                    self.assertEqual(old, new)

    def test_every_change_row_involves_a_claim_that_is_not_formal(self):
        for case, claims, _version, old, new in CLAIM_ROWS:
            if case.startswith('CHANGE-'):
                with self.subTest(case=case):
                    self.assertNotEqual(old, new)
                    self.assertTrue(any(
                        review_classify.classify_item_kind(claim) != 'formal' or
                        review_classify.classify_item_version(claim) ==
                        review_classify.UNKNOWN or
                        review_classify.classify_stored_verdict(claim) ==
                        review_classify.UNKNOWN for claim in claims))

    def test_an_unknown_claim_is_skipped_by_itself(self):
        unknown = (_claim(purpose='other'), _claim(True, body=_body(1)),
                   _claim(review_kind=_Str('formal')), _claim(verdict=_Str('PASS')))
        for claim in unknown:
            with self.subTest(claim=claim):
                alone, _ = _collect([copy.deepcopy(claim)])
                self.assertEqual(_state(alone), MISSING)
                beside, _ = _collect([copy.deepcopy(claim), _claim()])
                recognised, _ = _collect([_claim()])
                self.assertEqual(_state(beside), _state(recognised))
                self.assertEqual(beside, recognised)


class CommentWordTest(unittest.TestCase):
    def test_only_the_review_pass_outcome_is_accepted(self):
        # (outcome, old, new): old is ACCEPTED exactly when outcome == 'REVIEW_PASS'.
        rows = (('REVIEW_PASS', ACCEPTED, ACCEPTED),
                ('REVIEW_FAIL', MISSING, MISSING),
                ('REVIEW_BLOCKED', MISSING, MISSING),
                ('PASS', MISSING, MISSING),
                ('review_pass', MISSING, MISSING),
                (None, MISSING, MISSING),
                (_Str('REVIEW_PASS'), ACCEPTED, MISSING))  # CHANGE-9
        for outcome, old, new in rows:
            with self.subTest(outcome=outcome):
                self.assertEqual(old, ACCEPTED if outcome == 'REVIEW_PASS' else MISSING)
                result, _ = _collect([_claim()], outcome=outcome)
                self.assertEqual(_state(result), new)

    def test_a_standard_fix_or_fail_comment_is_a_disposition(self):
        for word in ('FIX', 'FAIL'):
            with self.subTest(word=word):
                result, verdict = _collect([_claim()], body=_body(marker=word, status=word))
                self.assertEqual(_state(result), NOT_ACCEPTED)
                self.assertEqual(result['evidence']['review_source'], 'PR_COMMENT')
                verdict.assert_not_called()

    def test_a_marker_and_status_mismatch_is_not_standard(self):
        for marker, status in (('PASS', 'FAIL'), ('PASS', 'FIX'), ('FIX', 'PASS')):
            with self.subTest(marker=marker, status=status):
                result, verdict = _collect(
                    [_claim()], body=_body(marker=marker, status=status))
                self.assertEqual(_state(result), NOT_ACCEPTED)
                verdict.assert_not_called()

    def test_a_padded_status_word_is_not_standard(self):
        body = _body().replace('Verdict: PASS |', 'Verdict: pass |')
        result, verdict = _collect([_claim()], body=body)
        self.assertEqual(_state(result), NOT_ACCEPTED)
        verdict.assert_not_called()


if __name__ == '__main__':
    unittest.main()
