"""#1019, #3572: implicit formal Reviewer selection.

An author route mapped by policy.json formal_reviewer_by_author_route is tried
first; otherwise the first eligible formal_reviewer_order key is selected
(Codex-first for non-Claude authors under #3572).
"""

import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import repair_policy as rp
from llmtool import review_dispatch, task_completion, worker_availability
from llmtool.errors import LLMToolError

ORDER = ['codex-reviewer', 'claude-reviewer']
# #3572: the shipped policy maps gw-agent to codex-reviewer.
# Owner 2026-12-12 (#289): it maps codex to claude-reviewer.
MAPPING = {'gw-agent': 'codex-reviewer', 'codex': 'claude-reviewer'}
GOOD = {'schema_version': 1, 'repair_max': 5, 'parent_debug_max': 3,
        'group_debug_max': 3, 'child_max': 3, 'replan_max': 1,
        'test_fail_max': 5, 'review_fail_max': 6,
        'waiting_notify_after_hours': 24}
EVEN_PR, ODD_PR = 40, 41
CLAUDE_AUTHORS = (
    {'provider_profile': 'claude'},
    {'provider_profile': 'agy', 'model': 'claude-sonnet-5-5-medium'},
    {'provider_profile': 'gw-agent', 'model': 'claude-opus-5-5'},
)
NON_CLAUDE_AUTHORS = (
    {'provider_profile': 'agy', 'model': 'gemini-2.5-pro'},
    {'provider_profile': 'opencode'},
    {'provider_profile': 'company-gw'},
)


def _task(developer, pr=None):
    task = {'task_id': '1' * 32, 'developer': dict(developer)}
    if pr is not None:
        task['published_pr'] = {'pr': pr, 'head_sha': 'a' * 40}
    return task


class _SelectionCase(unittest.TestCase):
    def _select(self, task, requested=None, *, denied=(), quota_blocked=(),
                order=ORDER, mapping=MAPPING):
        def policy(_task_record, reviewer_key):
            return SimpleNamespace(allowed=reviewer_key not in denied,
                                   reason_code='PAUSED')
        store = object() if quota_blocked else None
        with patch.object(rp, 'formal_reviewer_order', return_value=order), \
                patch.object(rp, 'formal_reviewer_by_author_route',
                             return_value=dict(mapping)), \
                patch.object(worker_availability, 'fresh_quota_fail',
                             side_effect=lambda _store, key: key in quota_blocked), \
                patch.object(review_dispatch, '_policy', side_effect=policy):
            return review_dispatch._select_reviewer(task, requested, store=store)

    def _refused(self, code, task, requested=None, **options):
        with self.assertRaises(LLMToolError) as caught:
            self._select(task, requested, **options)
        self.assertEqual(caught.exception.review_dispatch_code, code)


class SpreadTests(_SelectionCase):
    def test_claude_authored_task_always_gets_codex_reviewer(self):
        for developer in CLAUDE_AUTHORS:
            for pr in (None, EVEN_PR, ODD_PR):
                with self.subTest(developer=developer, pr=pr):
                    self.assertEqual(self._select(_task(developer, pr)),
                                     'codex-reviewer')

    def test_non_claude_author_alternates_by_pr_number_parity(self):
        # #3572: non-Claude authors prefer codex-reviewer for every PR number.
        for developer in NON_CLAUDE_AUTHORS:
            for pr in (EVEN_PR, ODD_PR, EVEN_PR + 2, ODD_PR + 2):
                with self.subTest(developer=developer, pr=pr):
                    self.assertEqual(self._select(_task(developer, pr)),
                                     'codex-reviewer')

    def test_the_same_pr_keeps_one_lane_across_re_reviews(self):
        task = _task(NON_CLAUDE_AUTHORS[0], ODD_PR)
        first = self._select(task)
        task['published_pr']['head_sha'] = 'b' * 40
        self.assertEqual(self._select(task), first)

    def test_the_index_follows_the_policy_order(self):
        # #3572: codex-reviewer takes precedence over claude-reviewer when
        # eligible, even when formal_reviewer_order lists Claude first; when
        # codex-reviewer is ineligible, selection falls back to claude-reviewer.
        order = ['claude-reviewer', 'codex-reviewer']
        task = NON_CLAUDE_AUTHORS[0]
        self.assertEqual(self._select(_task(task, EVEN_PR), order=order),
                         'codex-reviewer')
        self.assertEqual(self._select(_task(task, ODD_PR), order=order),
                         'codex-reviewer')
        self.assertEqual(
            self._select(_task(task, EVEN_PR), order=order,
                         denied=('codex-reviewer',)),
            'claude-reviewer')

    def test_a_lane_that_is_not_allowed_gives_the_other(self):
        for denied, expected in (('codex-reviewer', 'claude-reviewer'),
                                 ('claude-reviewer', 'codex-reviewer')):
            for pr in (None, EVEN_PR, ODD_PR):
                with self.subTest(denied=denied, pr=pr):
                    self.assertEqual(
                        self._select(_task(NON_CLAUDE_AUTHORS[0], pr), denied=(denied,)),
                        expected)

    def test_no_recorded_pr_number_keeps_the_first_eligible_key(self):
        for published in (None, {}, {'pr': None}, {'pr': '41'}, {'pr': True},
                          {'pr': 0}, [ODD_PR]):
            with self.subTest(published=published):
                task = dict(_task(NON_CLAUDE_AUTHORS[0]), published_pr=published)
                self.assertEqual(self._select(task), 'codex-reviewer')
        self.assertEqual(self._select(_task(NON_CLAUDE_AUTHORS[0])), 'codex-reviewer')

    def test_an_explicit_request_wins(self):
        for pr in (None, EVEN_PR, ODD_PR):
            for developer in (*NON_CLAUDE_AUTHORS, {'provider_profile': 'gw-agent'}):
                for requested in ('claude-reviewer', 'codex-reviewer', 'agy-reviewer'):
                    with self.subTest(developer=developer, pr=pr, requested=requested):
                        self.assertEqual(
                            self._select(_task(developer, pr), requested), requested)

    def test_agy_reviewer_is_never_chosen_implicitly_by_the_repository_policy(self):
        allowed = SimpleNamespace(allowed=True, reason_code='ALLOWED')
        for developer in (*CLAUDE_AUTHORS, *NON_CLAUDE_AUTHORS,
                          {'provider_profile': 'codex'},
                          {'provider_profile': 'gw-agent'}):
            for pr in (None, EVEN_PR, ODD_PR):
                with self.subTest(developer=developer, pr=pr), \
                        patch.object(review_dispatch, '_policy', return_value=allowed):
                    self.assertNotEqual(
                        review_dispatch._select_reviewer(_task(developer, pr)),
                        'agy-reviewer')

    def test_agy_reviewer_in_the_order_is_never_an_implicit_candidate(self):
        # #3572: test formal_reviewer_order without the gw-agent->codex-reviewer
        # mapping overriding order=['agy-reviewer'] for Claude-model gw-agent.
        for order in (['agy-reviewer', 'codex-reviewer', 'claude-reviewer'],
                      ['codex-reviewer', 'agy-reviewer', 'claude-reviewer'],
                      ['codex-reviewer', 'claude-reviewer', 'agy-reviewer'],
                      ['agy-reviewer']):
            for developer in (*CLAUDE_AUTHORS, *NON_CLAUDE_AUTHORS):
                for pr in (None, EVEN_PR, ODD_PR, EVEN_PR + 1, ODD_PR + 1):
                    with self.subTest(order=order, developer=developer, pr=pr):
                        task = _task(developer, pr)
                        if order == ['agy-reviewer']:
                            self._refused('REVIEWER_NOT_ALLOWED', task,
                                          order=order, mapping={})
                        else:
                            self.assertNotEqual(
                                self._select(task, order=order, mapping={}),
                                'agy-reviewer')

    def test_agy_reviewer_in_the_order_leaves_the_spread_over_the_other_keys(self):
        # #3572: agy-reviewer is skipped and the first eligible key
        # (codex-reviewer) wins for all PRs.
        order = ['agy-reviewer', 'codex-reviewer', 'claude-reviewer']
        for pr in (EVEN_PR, ODD_PR):
            with self.subTest(pr=pr):
                self.assertEqual(
                    self._select(_task(NON_CLAUDE_AUTHORS[0], pr), order=order),
                    'codex-reviewer')
        self.assertEqual(
            self._select(_task(NON_CLAUDE_AUTHORS[0]), order=order), 'codex-reviewer')

    def test_existing_refusal_codes_are_unchanged(self):
        for pr in (None, EVEN_PR, ODD_PR):
            with self.subTest(pr=pr):
                self._refused('REVIEWER_NOT_ALLOWED', _task(NON_CLAUDE_AUTHORS[0], pr),
                              denied=tuple(ORDER))
                self._refused('REVIEWER_NOT_ALLOWED', _task(CLAUDE_AUTHORS[0], pr),
                              denied=('codex-reviewer',))
                self._refused('REVIEWER_NOT_ALLOWED', _task(NON_CLAUDE_AUTHORS[0], pr),
                              'codex-reviewer', denied=('codex-reviewer',))
                self._refused('REVIEWER_SAME_FAMILY', _task(CLAUDE_AUTHORS[0], pr),
                              'claude-reviewer')
                self._refused('REVIEWER_INVALID', _task(NON_CLAUDE_AUTHORS[0], pr),
                              'other-reviewer')
                self._refused('REVIEWER_FAMILY_UNSUPPORTED',
                              _task({'provider_profile': 'unknown'}, pr))


class AuthorRouteMappingTests(_SelectionCase):
    def test_gw_agent_task_gets_claude_reviewer(self):
        # #3572: shipped mapping sends gw-agent to codex-reviewer.
        for profile in ('gw-agent', 'company-gw-agent'):
            for pr in (None, EVEN_PR, ODD_PR):
                with self.subTest(profile=profile, pr=pr):
                    self.assertEqual(
                        self._select(_task({'provider_profile': profile}, pr)),
                        'codex-reviewer')

    def test_repository_policy_maps_gw_agent_to_claude_reviewer(self):
        # #3572: shipped policy maps gw-agent to codex-reviewer.
        self.assertEqual(rp.formal_reviewer_by_author_route(), MAPPING)
        allowed = SimpleNamespace(allowed=True, reason_code='ALLOWED')
        with patch.object(review_dispatch, '_policy', return_value=allowed):
            self.assertEqual(review_dispatch._select_reviewer(
                _task({'provider_profile': 'gw-agent'}, EVEN_PR)), 'codex-reviewer')

    def test_mapped_lane_not_allowed_falls_back_to_the_spread(self):
        # #3572: mapped codex-reviewer denied falls back to claude-reviewer.
        for pr in (None, EVEN_PR, ODD_PR):
            with self.subTest(pr=pr):
                self.assertEqual(
                    self._select(_task({'provider_profile': 'gw-agent'}, pr),
                                 denied=('codex-reviewer',)),
                    'claude-reviewer')
        self._refused('REVIEWER_NOT_ALLOWED', _task({'provider_profile': 'gw-agent'}),
                      denied=tuple(ORDER))

    def test_mapping_applies_without_a_reviewer_order(self):
        # #3572: mapping applies without formal_reviewer_order.
        self.assertEqual(
            self._select(_task({'provider_profile': 'gw-agent'}), order=None),
            'codex-reviewer')

    def test_claude_authored_task_is_never_affected_by_the_mapping(self):
        for developer in CLAUDE_AUTHORS:
            for pr in (None, EVEN_PR, ODD_PR):
                with self.subTest(developer=developer, pr=pr):
                    task = _task(developer, pr)
                    self.assertEqual(self._select(task), 'codex-reviewer')
                    self.assertEqual(self._select(task, mapping={}), 'codex-reviewer')

    def test_claude_model_gw_agent_keeps_mapped_codex_when_order_has_only_claude(self):
        # #3572: a Claude-model gw-agent Task keeps the mapped codex-reviewer
        # even when formal_reviewer_order lists only claude-reviewer.
        task = _task({'provider_profile': 'gw-agent', 'model': 'claude-opus-5-5'},
                     EVEN_PR)
        self.assertEqual(
            self._select(task, order=['claude-reviewer'],
                         mapping={'gw-agent': 'codex-reviewer'}),
            'codex-reviewer')

    def test_codex_developer_task_gets_claude_reviewer_never_codex_reviewer(self):
        # Owner 2026-12-12 (#289): the shipped policy maps codex to claude-reviewer.
        codex = {'provider_profile': 'codex'}
        allowed = SimpleNamespace(allowed=True, reason_code='ALLOWED')
        for pr in (None, EVEN_PR, ODD_PR):
            with self.subTest(pr=pr):
                with patch.object(review_dispatch, '_policy', return_value=allowed):
                    self.assertEqual(
                        review_dispatch._select_reviewer(_task(codex, pr)),
                        'claude-reviewer')
                for order in (None, ORDER, ['codex-reviewer']):
                    self.assertNotEqual(self._select(_task(codex, pr), order=order),
                                        'codex-reviewer')
                self._refused('REVIEWER_NOT_ALLOWED', _task(codex, pr),
                              denied=('claude-reviewer',))
                self._refused(worker_availability.REFUSAL_CODE, _task(codex, pr),
                              quota_blocked=('claude-reviewer',))

    def test_a_mapping_never_selects_agy_reviewer(self):
        self.assertEqual(
            self._select(_task({'provider_profile': 'gw-agent'}),
                         mapping={'gw-agent': 'agy-reviewer'}),
            'codex-reviewer')


class AuthorRouteMappingPolicyTests(unittest.TestCase):
    def _write(self, value):
        handle, path = tempfile.mkstemp(suffix='.json')
        with os.fdopen(handle, 'w') as stream:
            stream.write(json.dumps(value))
        self.addCleanup(os.unlink, path)
        return path

    def _refuses(self, value):
        path = self._write(dict(GOOD, formal_reviewer_by_author_route=value))
        with self.assertRaises(LLMToolError) as caught:
            rp.load_policy(path)
        self.assertEqual(str(caught.exception), 'POLICY_INVALID')

    def test_valid_map_loads_and_absent_key_gives_an_empty_map(self):
        for value in (MAPPING, {'claude': 'codex-reviewer'},
                      {'codex': 'claude-reviewer', 'opencode': 'codex-reviewer'}):
            with self.subTest(value=value):
                path = self._write(dict(GOOD, formal_reviewer_by_author_route=value))
                self.assertEqual(rp.formal_reviewer_by_author_route(path), value)
        self.assertEqual(rp.formal_reviewer_by_author_route(self._write(GOOD)), {})

    def test_same_family_mapping_refuses_at_policy_load(self):
        for value in ({'claude': 'claude-reviewer'}, {'claude': 'agy-reviewer'},
                      {'codex': 'codex-reviewer'},
                      {'gw-agent': 'claude-reviewer', 'claude': 'claude-reviewer'}):
            with self.subTest(value=value):
                self._refuses(value)

    def test_malformed_map_refuses_at_policy_load(self):
        for value in ({}, [], ['gw-agent'], 'claude-reviewer', None, 1,
                      {'other': 'claude-reviewer'},
                      {'company-gw-agent': 'claude-reviewer'},
                      {'gw-agent': 'other-reviewer'}, {'gw-agent': None},
                      {'gw-agent': ['claude-reviewer']},
                      {'gw-agent': {'reviewer': 'claude-reviewer'}}):
            with self.subTest(value=value):
                self._refuses(value)

    def test_route_names_and_same_family_pairs_match_the_family_check(self):
        self.assertEqual(rp.AUTHOR_ROUTE_NAMES, task_completion._REVIEW_AUTHOR_ROUTES)
        expected = {
            (route, key)
            for route in ('claude', 'codex')
            for key in rp.FORMAL_REVIEWER_KEYS
            if review_dispatch._reviewer_family(key) == route}
        self.assertEqual(rp.SAME_FAMILY_ROUTE_REVIEWERS, expected)


class CodexFirstNonClaudeTests(_SelectionCase):
    """#3572: implicit selection for non-Claude routes prefers codex-reviewer."""

    ROUTES = (
        {'provider_profile': 'agy', 'model': 'gemini-2.5-pro'},
        {'provider_profile': 'opencode'},
        {'provider_profile': 'gw-agent'},
    )

    def _select_shipped(self, task, requested=None, *, denied=(), quota_blocked=()):
        def policy(_task_record, reviewer_key):
            return SimpleNamespace(allowed=reviewer_key not in denied,
                                   reason_code='PAUSED')
        store = object() if quota_blocked else None
        with patch.object(worker_availability, 'fresh_quota_fail',
                          side_effect=lambda _store, key: key in quota_blocked), \
                patch.object(review_dispatch, '_policy', side_effect=policy):
            return review_dispatch._select_reviewer(task, requested, store=store)

    def test_shipped_policy_returns_codex_for_every_pr_and_no_pr(self):
        for developer in self.ROUTES:
            for pr in (None, 1, 2, EVEN_PR, ODD_PR, 100, 101):
                with self.subTest(developer=developer, pr=pr):
                    self.assertEqual(
                        self._select_shipped(_task(developer, pr)),
                        'codex-reviewer')

    def test_ineligible_codex_falls_back_to_claude_for_each_non_claude_route(self):
        for developer in self.ROUTES:
            for reason, kwargs in (
                    ('denied', {'denied': ('codex-reviewer',)}),
                    ('quota', {'quota_blocked': ('codex-reviewer',)})):
                for pr in (None, EVEN_PR, ODD_PR):
                    with self.subTest(developer=developer, reason=reason, pr=pr):
                        self.assertEqual(
                            self._select_shipped(_task(developer, pr), **kwargs),
                            'claude-reviewer')

    def test_both_ineligible_returns_existing_refusal_codes_unchanged(self):
        cases = (
            (('codex-reviewer', 'claude-reviewer'), (), 'REVIEWER_NOT_ALLOWED'),
            (('claude-reviewer',), ('codex-reviewer',),
             worker_availability.REFUSAL_CODE),
            (('codex-reviewer',), ('claude-reviewer',),
             worker_availability.REFUSAL_CODE),
            ((), ('codex-reviewer', 'claude-reviewer'),
             worker_availability.REFUSAL_CODE),
        )
        for developer in self.ROUTES:
            for denied, quota_blocked, code in cases:
                for pr in (None, EVEN_PR, ODD_PR):
                    with self.subTest(developer=developer, denied=denied,
                                      quota_blocked=quota_blocked, pr=pr):
                        with self.assertRaises(LLMToolError) as caught:
                            self._select_shipped(
                                _task(developer, pr), denied=denied,
                                quota_blocked=quota_blocked)
                        self.assertEqual(caught.exception.review_dispatch_code, code)

    def test_claude_author_explicit_request_and_agy_never_implicit(self):
        for pr in (None, EVEN_PR, ODD_PR):
            for developer in CLAUDE_AUTHORS:
                with self.subTest(case='claude-author', developer=developer, pr=pr):
                    self.assertEqual(
                        self._select_shipped(_task(developer, pr)),
                        'codex-reviewer')
            for developer in self.ROUTES:
                for requested in ('codex-reviewer', 'claude-reviewer', 'agy-reviewer'):
                    with self.subTest(case='explicit', developer=developer, pr=pr,
                                      requested=requested):
                        self.assertEqual(
                            self._select_shipped(_task(developer, pr), requested),
                            requested)
                with self.subTest(case='agy-not-implicit', developer=developer, pr=pr):
                    chosen = self._select(
                        _task(developer, pr),
                        denied=('codex-reviewer',),
                        order=['agy-reviewer', 'codex-reviewer', 'claude-reviewer'],
                        mapping={'gw-agent': 'agy-reviewer'})
                    self.assertEqual(chosen, 'claude-reviewer')

    def test_codex_takes_precedence_over_reversed_order_and_claude_mapping(self):
        # #3572: non-Claude routes get codex-reviewer whenever eligible even
        # when formal_reviewer_order is absent or lists claude-reviewer first,
        # or when formal_reviewer_by_author_route maps gw-agent to claude-reviewer.
        reversed_order = ['claude-reviewer', 'codex-reviewer']
        claude_map = {'gw-agent': 'claude-reviewer'}
        for developer in self.ROUTES:
            for order in (None, ORDER, reversed_order):
                for mapping in ({}, MAPPING, claude_map):
                    for pr in (None, EVEN_PR, ODD_PR):
                        with self.subTest(developer=developer, order=order,
                                          mapping=mapping, pr=pr):
                            self.assertEqual(
                                self._select(_task(developer, pr),
                                             order=order, mapping=mapping),
                                'codex-reviewer')
                            self.assertEqual(
                                self._select(_task(developer, pr),
                                             denied=('codex-reviewer',),
                                             order=order, mapping=mapping),
                                'claude-reviewer')
                            self.assertEqual(
                                self._select(_task(developer, pr),
                                             quota_blocked=('codex-reviewer',),
                                             order=order, mapping=mapping),
                                'claude-reviewer')

    def test_absent_order_without_mapping_keeps_existing_refusal_codes(self):
        cases = (
            (('codex-reviewer', 'claude-reviewer'), (), 'REVIEWER_NOT_ALLOWED'),
            (('claude-reviewer',), ('codex-reviewer',),
             worker_availability.REFUSAL_CODE),
            (('codex-reviewer',), ('claude-reviewer',),
             worker_availability.REFUSAL_CODE),
            ((), ('codex-reviewer', 'claude-reviewer'),
             worker_availability.REFUSAL_CODE),
        )
        for developer in self.ROUTES:
            for denied, quota_blocked, code in cases:
                for pr in (None, EVEN_PR, ODD_PR):
                    with self.subTest(developer=developer, denied=denied,
                                      quota_blocked=quota_blocked, pr=pr):
                        self._refused(
                            code, _task(developer, pr),
                            denied=denied, quota_blocked=quota_blocked,
                            order=None, mapping={})


if __name__ == '__main__':
    unittest.main()
