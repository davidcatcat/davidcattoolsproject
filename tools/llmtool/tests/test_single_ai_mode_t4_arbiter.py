"""#3830 T4: the single-AI dispute arbiter choice and the ruling label.

Design note: docs/design/single-ai-mode-3830.md sections 3.3, 4.1, 4.3 and 8.

The mode is set by replacing its reader (``single_ai_mode.enabled``), never by
editing the repository policy.json. Whether a Reviewer key is ALLOWED is
replaced the same way. No credential-shaped string is used: the role account
is a plain label. No subprocess, no network.
"""

from contextlib import ExitStack
import inspect
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import (  # noqa: E402
    dispute_arbiter,
    review_repair,
    single_ai_mode,
    task_submission_cli,
    worker_dispatch,
)
from llmtool.errors import LLMToolError  # noqa: E402


TASK = 'a' * 32
RUN = 'b' * 32
CONTRACT = 'c' * 64
HEAD = 'd' * 40
PR = 42
VERSION = 1
ARBITER_VERSION = 2
REVIEWER_TASK = 'reviewer-0123456789abcdef0123'
SESSION = '00000000-0000-4000-8000-000000000001'
FINDING = 'F1'
THREAD = '0123456789abcdef0123456789abcdef'
BINDING = f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} contract={CONTRACT} head={HEAD}'
LABEL = 'LLMTOOL-SAME-FAMILY-REVIEW v1 author=claude reviewer=claude'
OTHER_LABEL = 'LLMTOOL-SAME-FAMILY-REVIEW v1 author=codex reviewer=codex'


def _decision(**allowed):
    def evaluate(key):
        return SimpleNamespace(allowed=bool(allowed.get(key, False)))
    return evaluate


class ChooseArbiterTests(unittest.TestCase):
    def _choose(self, *, mode, mapping=None, developer='claude',
                first='claude-reviewer', session='review-session-1'):
        mapping = {} if mapping is None else mapping
        with patch.object(single_ai_mode, 'enabled', return_value=mode), \
             patch.object(worker_dispatch, 'evaluate', side_effect=_decision(**mapping)):
            return review_repair.choose_arbiter(
                developer_family=developer, first_reviewer=first,
                first_review_session=session)

    def test_mode_off_choice_is_main(self):
        expected = (
            ('claude', 'claude-reviewer', 'codex-reviewer', 'codex', False),
            ('claude', 'codex-reviewer', 'codex-reviewer', 'codex', True),
            ('codex', 'claude-reviewer', 'claude-reviewer', 'claude', True),
            ('opencode', 'claude-reviewer', 'codex-reviewer', 'codex', False),
        )
        for developer, first, reviewer, family, fresh in expected:
            with self.subTest(developer=developer, first=first):
                self.assertEqual(
                    self._choose(mode=False, developer=developer, first=first),
                    {'reviewer': reviewer, 'family': family, 'fresh_session': fresh,
                     'excluded_session': 'review-session-1'})

    def test_the_pm_has_no_input_to_the_choice(self):
        self.assertEqual(
            set(inspect.signature(
                review_repair.choose_arbiter).parameters),
            {'developer_family', 'first_reviewer', 'first_review_session'})

    def test_mode_on_with_a_cross_family_arbiter_allowed_is_the_same_choice(self):
        all_allowed = {'claude-reviewer': True, 'codex-reviewer': True}
        for developer, first in (('claude', 'claude-reviewer'),
                                 ('claude', 'codex-reviewer'),
                                 ('opencode', 'claude-reviewer')):
            with self.subTest(developer=developer, first=first):
                self.assertEqual(
                    self._choose(mode=True, mapping=all_allowed,
                                 developer=developer, first=first),
                    self._choose(mode=False, developer=developer, first=first))

    def test_mode_on_falls_back_to_the_same_family_first_reviewer(self):
        self.assertEqual(
            self._choose(mode=True,
                         mapping={'claude-reviewer': True, 'codex-reviewer': False}),
            {'reviewer': 'claude-reviewer', 'family': 'claude',
             'fresh_session': True, 'excluded_session': 'review-session-1'})

    def test_mode_on_same_family_first_reviewer_not_allowed_refuses(self):
        with self.assertRaises(LLMToolError) as caught:
            self._choose(mode=True,
                         mapping={'claude-reviewer': False, 'codex-reviewer': False})
        self.assertEqual(caught.exception.dispute_code, 'DISPUTE_ARBITER_UNAVAILABLE')

    def test_mode_on_agy_first_reviewer_is_still_refused(self):
        with patch.object(single_ai_mode, 'enabled', return_value=True), \
             patch.object(worker_dispatch, 'evaluate',
                          side_effect=_decision(**{'claude-reviewer': True,
                                                   'codex-reviewer': True})):
            with self.assertRaises(LLMToolError) as caught:
                review_repair.choose_arbiter(
                    developer_family='claude', first_reviewer='agy-reviewer',
                    first_review_session='review-session-1')
        self.assertEqual(caught.exception.dispute_code, 'DISPUTE_ARBITER_UNAVAILABLE')


def _ruling_text(*, actor='Claude', outcome='UPHELD', label=None):
    lines = [
        f'<!-- activity: type=dispute_ruling actor={actor} target=PM status={outcome} -->',
        f'Ruling: {FINDING} {outcome} | PR: #{PR} | Version: {VERSION} | HEAD: {HEAD}',
        BINDING,
    ]
    if label is not None:
        lines.append(label)
    lines.append('Arbiter reasoning.')
    return '\n'.join(lines)


class RulingLabelTests(unittest.TestCase):
    def _refused(self, *, text, mode, families=None, same_family=False,
                 actor='Claude'):
        with patch.object(single_ai_mode, 'enabled', return_value=mode), \
             patch.object(single_ai_mode, 'same_family_allowed',
                          side_effect=lambda families_, key: (
                              mode and families_ is not None and
                              (key == 'claude-reviewer' and 'claude' in families_ or
                               key == 'codex-reviewer' and 'codex' in families_))):
            return dispute_arbiter.same_family_ruling_refused(
                text, actor=actor, same_family=same_family,
                writer_families=families)

    def test_labelled_same_family_ruling_counts_only_with_the_mode_on(self):
        self.assertIs(self._refused(
            text=_ruling_text(label=LABEL), mode=True,
            families=frozenset({'claude'})), False)
        self.assertIs(self._refused(
            text=_ruling_text(label=LABEL), mode=False,
            families=frozenset({'claude'})), True)

    def test_a_missing_or_foreign_label_is_refused(self):
        for text in (_ruling_text(), _ruling_text(label=OTHER_LABEL)):
            with self.subTest(text=text.splitlines()[-1]):
                self.assertIs(self._refused(
                    text=text, mode=True, families=frozenset({'claude'})), True)

    def test_a_cross_family_ruling_is_left_to_the_existing_checks(self):
        self.assertIs(self._refused(
            text=_ruling_text(), mode=True, families=frozenset({'codex'})), False)
        self.assertIs(self._refused(
            text=_ruling_text(label=OTHER_LABEL), mode=False,
            families=frozenset({'codex'})), False)

    def test_being_told_the_arbiter_shares_a_writer_family_is_enough(self):
        self.assertIs(self._refused(
            text=_ruling_text(label=LABEL), mode=True, same_family=True), False)
        self.assertIs(self._refused(
            text=_ruling_text(), mode=True, same_family=True), True)


def _codex_jsonl(payload):
    events = [
        {'type': 'thread.started', 'thread_id': THREAD},
        {'type': 'item.completed',
         'item': {'type': 'agent_message', 'text': json.dumps(payload)}},
    ]
    return ('\n'.join(json.dumps(event) for event in events) + '\n').encode('utf-8')


class CodexRulingTests(unittest.TestCase):
    def _parse(self, ruling, *, same_family, mode=True):
        raw = _codex_jsonl({'task_id': TASK, 'run_id': RUN, 'head': HEAD,
                            'outcome': 'UPHELD', 'ruling': ruling})
        with patch.object(single_ai_mode, 'enabled', return_value=mode):
            return dispute_arbiter.parse_codex_ruling(
                raw, task_id=TASK, run_id=RUN, contract_digest=CONTRACT,
                head=HEAD, finding_id=FINDING, pr=PR, review_version=VERSION,
                same_family=same_family)

    def test_a_labelled_same_family_codex_ruling_is_read(self):
        ruling = _ruling_text(actor='Codex', label=LABEL.replace('claude', 'codex'))
        self.assertEqual(self._parse(ruling, same_family=True)['outcome'], 'UPHELD')

    def test_an_unlabelled_or_foreign_same_family_codex_ruling_is_refused(self):
        for ruling in (_ruling_text(actor='Codex'),
                       _ruling_text(actor='Codex', label=LABEL)):
            with self.subTest(ruling=ruling.splitlines()[-1]):
                with self.assertRaises(LLMToolError) as caught:
                    self._parse(ruling, same_family=True)
                self.assertEqual(caught.exception.review_dispatch_code,
                                 'REVIEW_NOT_POSTED')
                self.assertEqual(caught.exception.review_failure_reason,
                                 dispute_arbiter.REVIEW_SAME_FAMILY_LABEL_MISSING)

    def test_mode_off_a_labelled_same_family_codex_ruling_counts_nowhere(self):
        ruling = _ruling_text(actor='Codex', label=LABEL.replace('claude', 'codex'))
        with self.assertRaises(LLMToolError) as caught:
            self._parse(ruling, same_family=True, mode=False)
        self.assertEqual(caught.exception.review_failure_reason,
                         dispute_arbiter.REVIEW_SAME_FAMILY_LABEL_MISSING)

    def test_a_cross_family_codex_ruling_needs_no_label(self):
        self.assertEqual(
            self._parse(_ruling_text(actor='Codex'), same_family=False)['outcome'],
            'UPHELD')


class _FakeStore:
    def __init__(self):
        self.calls = []

    def compare_and_update(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return None


def _claim():
    return {
        'purpose': 'dispute_ruling',
        'reviewer': 'claude-reviewer',
        'reviewer_task': REVIEWER_TASK,
        'native_session_id': SESSION,
        'state': 'DISPATCHED',
        'account_mode': 'ROLES',
        'account': 'reviewer-b',
        'pr': PR,
        'head_sha': HEAD,
        'version': ARBITER_VERSION,
        'dispute': {
            'pr': PR,
            'finding_id': FINDING,
            'head_sha': HEAD,
            'review_version': VERSION,
            'dispute_text_sha256': 'e' * 64,
        },
    }


def _entry(claim):
    return {
        'finding_id': FINDING,
        'pr': PR,
        'head_sha': HEAD,
        'review_version': VERSION,
        'state': 'OPEN',
        'arbiter_claim': {
            'reviewer_task': claim['reviewer_task'],
            'version': claim['version'],
        },
    }


def _task(claim):
    return {
        'task_id': TASK,
        'run_id': RUN,
        'task_binding': {'contract_digest': CONTRACT},
        'record_sha256': 'f' * 64,
        'review_dispatch_claim': [claim],
        'review_disputes': [_entry(claim)],
    }


class ClaudeRulingCollectionTests(unittest.TestCase):
    def _collect(self, *, ruling, families, mode=True):
        claim = _claim()
        task = _task(claim)
        store = _FakeStore()
        with ExitStack() as stack:
            stack.enter_context(patch.object(single_ai_mode, 'enabled',
                                             return_value=mode))
            stack.enter_context(patch.object(
                dispute_arbiter.task_completion, '_head_writer_families',
                return_value=frozenset(families)))
            stack.enter_context(patch.object(
                dispute_arbiter.role_config, 'resolve_role',
                return_value={'provider': 'claude', 'source': 'roles',
                              'config_dir': '/tmp/llmtool-t4-home',
                              'account': 'reviewer-b'}))
            stack.enter_context(patch.object(
                task_submission_cli, '_dispute_arbiter_d6_binding',
                return_value=SimpleNamespace(native_session_id=SESSION)))
            stack.enter_context(patch.object(
                dispute_arbiter.review_transcript, 'session_state',
                return_value='ENDED'))
            stack.enter_context(patch.object(
                dispute_arbiter, 'ruling_blocks',
                return_value=('1' * 64, [ruling])))
            stack.enter_context(patch.object(
                dispute_arbiter.review_transcript, 'claim_usage',
                return_value=None))
            stack.enter_context(patch.object(
                task_submission_cli, '_screen_text',
                side_effect=lambda text, limit: text))
            result = dispute_arbiter.collect_claude_ruling(
                store, task, task['review_disputes'][0], claim)
        return result, store

    def test_a_labelled_claude_ruling_for_a_claude_head_is_collected(self):
        result, store = self._collect(ruling=_ruling_text(label=LABEL),
                                      families={'claude'})
        self.assertEqual(result['review_result']['verdict'], 'RULING')
        self.assertEqual(result['review_result']['outcome'], 'UPHELD')
        self.assertEqual(len(store.calls), 1)

    def test_a_missing_or_foreign_label_records_no_ruling(self):
        for ruling in (_ruling_text(), _ruling_text(label=OTHER_LABEL)):
            with self.subTest(ruling=ruling.splitlines()[-1]):
                result, store = self._collect(ruling=ruling, families={'claude'})
                self.assertEqual(
                    result,
                    dispute_arbiter.DISPUTE_RULING_SAME_FAMILY_LABEL_MISSING)
                self.assertEqual(store.calls, [])

    def test_mode_off_a_labelled_claude_ruling_counts_nowhere(self):
        result, store = self._collect(ruling=_ruling_text(label=LABEL),
                                      families={'claude'}, mode=False)
        self.assertEqual(
            result, dispute_arbiter.DISPUTE_RULING_SAME_FAMILY_LABEL_MISSING)
        self.assertEqual(store.calls, [])

    def test_a_cross_family_claude_ruling_needs_no_label(self):
        result, store = self._collect(ruling=_ruling_text(), families={'codex'})
        self.assertEqual(result['review_result']['verdict'], 'RULING')
        self.assertEqual(len(store.calls), 1)


if __name__ == '__main__':
    unittest.main()
