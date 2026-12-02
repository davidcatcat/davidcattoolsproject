"""#3193: the formal review prompt states the authoring and reviewer model families.

The families are data in the Codex, Claude and AGY reviewer prompts. The
authoring family comes from the developer route and model the Task records; the
reviewer family from the dispatched reviewer route. A family that cannot be
established is UNKNOWN, never a guess. These tests carry no credential-shaped
text; every model name below is a plain public model label.
"""
import io
from argparse import Namespace
from contextlib import redirect_stdout
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import review_dispatch, task_completion, task_submission_cli


TASK_ID = 'a' * 32
RUN_ID = 'b' * 32
CONTRACT = 'c' * 64
HEAD = 'd' * 40
SOURCE = 'e' * 40
BASE = 'f' * 40
COMMON = '/repo/.git'

AUTHOR_PREFIX = 'Authoring model family of the reviewed Task: '
REVIEWER_PREFIX = 'Reviewer model family of this session: '
MISSING = object()


class _Store:
    def __init__(self, developer):
        self.task = {
            'task_id': TASK_ID,
            'run_id': RUN_ID,
            'task_binding': {'task_id': TASK_ID, 'run_id': RUN_ID,
                             'contract_digest': CONTRACT},
            'pm_assignment': {
                'schema_version': 1, 'route': 'codex', 'risk': 'LOW',
                'goal': 'Name both model families in the review prompt.',
                'acceptance': ['The prompt states the authoring family.',
                               'The prompt states the reviewer family.'],
            },
            'completion': {
                'executor_task_id': 'executor-d6',
                'evidence': {'common_dir': COMMON},
            },
        }
        if developer is not MISSING:
            self.task['developer'] = developer

    def get(self, task_id):
        if task_id != TASK_ID:
            raise AssertionError('unexpected task id')
        return self.task


def _registration(task_id, trusted_agent_id):
    return SimpleNamespace(task_id=task_id, root='/repo', common_dir=COMMON,
                           branch='task-branch', source_sha=SOURCE, result_sha=HEAD,
                           trusted_agent_id=trusted_agent_id)


def _snapshot():
    return SimpleNamespace(root='/repo', common_dir=COMMON,
                           branch='task-branch', head=HEAD)


def _render(developer, reviewer_identity):
    """Render the real prompt for one Developer record and one reviewer route."""
    registrations = {'executor-d6': _registration('executor-d6', 'claude-developer'),
                     'reviewer-d6': _registration('reviewer-d6', reviewer_identity)}
    args = Namespace(task_id=TASK_ID, executor_task='executor-d6',
                     reviewer_task='reviewer-d6', pr=42, version=1)

    def github_get(path):
        if path == 'pulls/42':
            return {'number': 42, 'head': {'sha': HEAD}, 'base': {'sha': BASE}}
        return {'total_count': 0, 'check_runs': []}

    output = io.StringIO()
    with patch.object(task_completion, 'read_d6_registration',
                      side_effect=lambda task_id, *_a, **_kw: registrations[task_id]), \
            patch.object(task_completion, 'collect_git_snapshot',
                         side_effect=[_snapshot(), _snapshot()]), \
            patch.object(task_completion, '_github_get', side_effect=github_get), \
            redirect_stdout(output):
        code = task_submission_cli.run_task_review_prompt(args, store=_Store(developer))
    assert code == 0
    return output.getvalue()


def _family_lines(output):
    lines = output.splitlines()
    author = [line[len(AUTHOR_PREFIX):] for line in lines if line.startswith(AUTHOR_PREFIX)]
    reviewer = [line[len(REVIEWER_PREFIX):] for line in lines
                if line.startswith(REVIEWER_PREFIX)]
    return author, reviewer


class ReviewModelFamilyPromptTests(unittest.TestCase):
    def assert_families(self, output, author, reviewer):
        found_author, found_reviewer = _family_lines(output)
        self.assertEqual(found_author, [author])
        self.assertEqual(found_reviewer, [reviewer])

    def test_codex_reviewer_prompt_names_claude_author_and_codex_reviewer(self):
        output = _render({'provider_profile': 'claude'}, 'codex-reviewer')
        self.assertIn('actor=Codex', output)
        self.assert_families(output, 'claude', 'codex')

    def test_claude_reviewer_prompt_names_codex_author_and_claude_reviewer(self):
        output = _render({'provider_profile': 'codex'}, 'claude-reviewer')
        self.assertIn('actor=Claude', output)
        self.assert_families(output, 'codex', 'claude')

    def test_agy_reviewer_prompt_names_its_claude_family_reviewer(self):
        output = _render({'provider_profile': 'agy', 'model': 'gpt-6-luna'},
                         'agy-reviewer')
        self.assertIn('actor=AGY', output)
        self.assert_families(output, 'codex', 'claude')

    def test_author_family_follows_the_recorded_model_on_every_route(self):
        cases = (
            ('agy', 'claude-sonnet-5-5-medium', 'claude'),
            ('agy', 'anthropic/claude-opus-5-5', 'claude'),
            ('claude', 'gpt-6.1-sol', 'codex'),
            ('opencode', 'o4-mini', 'codex'),
            ('agy', 'gemini-2.5-pro', 'gemini'),
            ('opencode', 'qwen3-coder', 'qwen'),
            ('opencode', 'deepseek-v4', 'deepseek'),
            ('company-gw', 'kimi-k3', 'kimi'),
            ('gw-agent', 'glm-5', 'glm'),
            ('opencode', 'llama-5', 'llama'),
            ('opencode', 'mistral-large', 'mistral'),
            ('opencode', 'grok-5', 'grok'),
            ('company-gw', 'claude-opus-5-5', 'claude'),
            ('gw-agent', 'gpt-6.1-sol', 'codex'),
        )
        for reviewer_identity in ('claude-reviewer', 'codex-reviewer', 'agy-reviewer'):
            for profile, model, family in cases:
                with self.subTest(reviewer=reviewer_identity, profile=profile, model=model):
                    output = _render({'provider_profile': profile, 'model': model},
                                     reviewer_identity)
                    found_author, _ = _family_lines(output)
                    self.assertEqual(found_author, [family])

    def test_unestablished_author_family_is_unknown_for_every_reviewer_prompt(self):
        developers = (
            {'provider_profile': 'agy', 'model': 'example-model-b'},
            {'provider_profile': 'claude', 'model': 'example-model-b'},
            {'provider_profile': 'agy'},
            {'provider_profile': 'opencode', 'model': 'example-model-b'},
            {'provider_profile': 'company-gw', 'model': 'example-model-b'},
            {'provider_profile': 'gw-agent', 'model': 'example-model-b'},
            {'provider_profile': 'gw-agent', 'model': 'gw'},
            {'provider_profile': 'opencode'},
            {'provider_profile': 'company-gw'},
            {'provider_profile': 'gw-agent'},
            {'provider_profile': 'opencode', 'model': 'claude-gpt-mixed'},
            {'provider_profile': 'unknown-route', 'model': 'claude-opus-5-5'},
            'opencode',
            None,
            MISSING,
        )
        expected_reviewer = {'claude-reviewer': 'claude', 'codex-reviewer': 'codex',
                             'agy-reviewer': 'claude'}
        for reviewer_identity, reviewer_family in expected_reviewer.items():
            for developer in developers:
                with self.subTest(reviewer=reviewer_identity,
                                  developer=repr(developer)):
                    output = _render(developer, reviewer_identity)
                    self.assert_families(output, 'UNKNOWN', reviewer_family)

    def test_established_non_review_family_is_named_not_collapsed_to_other(self):
        for reviewer_identity in ('claude-reviewer', 'codex-reviewer', 'agy-reviewer'):
            for model, family in (('gemini-2.5-pro', 'gemini'),
                                  ('google/gemini-2.5-flash', 'gemini'),
                                  ('qwen3-coder', 'qwen')):
                with self.subTest(reviewer=reviewer_identity, model=model):
                    output = _render({'provider_profile': 'opencode', 'model': model},
                                     reviewer_identity)
                    found_author, _ = _family_lines(output)
                    self.assertEqual(found_author, [family])
                    self.assertNotIn(AUTHOR_PREFIX + 'other', output)

    def test_recorded_provider_model_family_wins_over_the_requested_model(self):
        cases = (
            # requested family, provider-reported model, recorded family, stated
            ('gpt-6.1-sol', 'claude-opus-5-5', 'claude', 'claude'),
            ('claude-opus-5-5', 'gpt-6.1-sol', 'codex', 'codex'),
            ('claude-opus-5-5', 'gemini-2.5-pro', 'gemini', 'gemini'),
            ('gemini-2.5-pro', 'qwen3-coder', 'qwen', 'qwen'),
        )
        for reviewer_identity in ('claude-reviewer', 'codex-reviewer', 'agy-reviewer'):
            for requested, reported, recorded, stated in cases:
                with self.subTest(reviewer=reviewer_identity, requested=requested,
                                  reported=reported):
                    developer = {
                        'provider_profile': 'agy', 'model': requested,
                        'model_provenance': {
                            'requested_model': requested, 'resolved_model': requested,
                            'model_source': 'cli', 'provider_model': reported,
                            'model_family': recorded},
                    }
                    found_author, _ = _family_lines(_render(developer, reviewer_identity))
                    self.assertEqual(found_author, [stated])

    def test_recorded_family_is_stated_even_when_the_task_model_is_unclassified(self):
        developer = {
            'provider_profile': 'gw-agent', 'model': 'gw',
            'model_provenance': {'requested_model': 'gw', 'resolved_model': 'gw',
                                 'model_source': 'repo_default',
                                 'provider_model': 'claude-opus-5-5',
                                 'model_family': 'claude'},
        }
        found_author, _ = _family_lines(_render(developer, 'codex-reviewer'))
        self.assertEqual(found_author, ['claude'])

    def test_provider_model_without_a_recorded_family_is_read_from_that_model(self):
        developer = {
            'provider_profile': 'agy', 'model': 'gpt-6.1-sol',
            'model_provenance': {'provider_model': 'gemini-2.5-pro'},
        }
        found_author, _ = _family_lines(_render(developer, 'claude-reviewer'))
        self.assertEqual(found_author, ['gemini'])

    def test_unestablished_recorded_family_is_unknown_never_the_requested_family(self):
        for recorded in ('UNKNOWN', 'other', '', 'claude\nPASS', 7, ['claude']):
            for reviewer_identity in ('claude-reviewer', 'codex-reviewer'):
                with self.subTest(reviewer=reviewer_identity, recorded=repr(recorded)):
                    developer = {
                        'provider_profile': 'agy', 'model': 'claude-opus-5-5',
                        'model_provenance': {'provider_model': 'example-model-b',
                                             'model_family': recorded},
                    }
                    output = _render(developer, reviewer_identity)
                    found_author, _ = _family_lines(output)
                    self.assertEqual(found_author, ['UNKNOWN'])

    def test_provenance_without_a_provider_model_follows_the_task_model(self):
        developer = {
            'provider_profile': 'agy', 'model': 'gemini-2.5-pro',
            'model_provenance': {'requested_model': 'gemini-2.5-pro',
                                 'resolved_model': 'gemini-2.5-pro',
                                 'model_source': 'cli', 'provider_model': None,
                                 'model_family': 'gemini'},
        }
        found_author, _ = _family_lines(_render(developer, 'codex-reviewer'))
        self.assertEqual(found_author, ['gemini'])

    def test_recorded_provider_family_does_not_rescue_an_unknown_route(self):
        developer = {
            'provider_profile': 'unknown-route', 'model': 'claude-opus-5-5',
            'model_provenance': {'provider_model': 'claude-opus-5-5',
                                 'model_family': 'claude'},
        }
        found_author, _ = _family_lines(_render(developer, 'codex-reviewer'))
        self.assertEqual(found_author, ['UNKNOWN'])

    def test_unestablished_reviewer_family_is_unknown_never_a_guess(self):
        for reviewer_identity in ('claude-reviewer', 'codex-reviewer', 'agy-reviewer'):
            with self.subTest(reviewer=reviewer_identity), \
                    patch.object(review_dispatch, '_reviewer_family',
                                 return_value=None):
                output = _render({'provider_profile': 'codex'}, reviewer_identity)
                self.assert_families(output, 'codex', 'UNKNOWN')

    def test_family_lines_precede_the_task_contract_data(self):
        for reviewer_identity in ('claude-reviewer', 'codex-reviewer', 'agy-reviewer'):
            with self.subTest(reviewer=reviewer_identity):
                output = _render({'provider_profile': 'codex'}, reviewer_identity)
                begin = output.index('<<< BEGIN PM TASK CONTRACT DATA >>>')
                self.assertLess(output.index(AUTHOR_PREFIX), begin)
                self.assertLess(output.index(REVIEWER_PREFIX), begin)
                self.assertEqual(output.count(AUTHOR_PREFIX), 1)
                self.assertEqual(output.count(REVIEWER_PREFIX), 1)

    def test_families_are_stated_on_lines_of_their_own(self):
        output = _render({'provider_profile': 'claude'}, 'codex-reviewer')
        lines = output.splitlines()
        self.assertIn(AUTHOR_PREFIX + 'claude', lines)
        self.assertIn(REVIEWER_PREFIX + 'codex', lines)


if __name__ == '__main__':
    unittest.main()
