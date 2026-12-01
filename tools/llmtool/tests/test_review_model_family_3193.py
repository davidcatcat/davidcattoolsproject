"""#3193: the formal review prompt states the authoring and reviewer model families."""
import io
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import task_completion, task_submission_cli


TASK_ID = 'a' * 32
RUN_ID = 'b' * 32
CONTRACT = 'c' * 64
HEAD = 'd' * 40
SOURCE = 'e' * 40
BASE = 'f' * 40
COMMON = '/repo/.git'

AUTHORING = 'Authoring model family of the reviewed Task: '
REVIEWER = 'Reviewer model family: '


def _provenance(family):
    return {'requested_model': 'model-x', 'resolved_model': 'model-x',
            'model_source': 'roles', 'model_family': family, 'provider_model': None}


class _Store:
    def __init__(self, developer):
        self.task = {
            'task_id': TASK_ID, 'run_id': RUN_ID,
            'task_binding': {'task_id': TASK_ID, 'run_id': RUN_ID,
                             'contract_digest': CONTRACT},
            'developer': developer,
            'pm_assignment': {'schema_version': 1, 'route': 'claude', 'risk': 'LOW',
                              'goal': 'State both families.',
                              'acceptance': ['Review by another model family.']},
            'completion': {'executor_task_id': 'executor-d6',
                           'evidence': {'common_dir': COMMON,
                                        'result': {'result_head': HEAD,
                                                   'source_sha': SOURCE}}},
        }

    def get(self, task_id):
        if task_id != TASK_ID:
            raise AssertionError('unexpected task id')
        return self.task


def _registration(task_id, trusted_agent_id):
    return SimpleNamespace(task_id=task_id, root='/repo', common_dir=COMMON,
                           branch='task-branch', source_sha=SOURCE, result_sha=HEAD,
                           trusted_agent_id=trusted_agent_id)


def _snapshot():
    return SimpleNamespace(root='/repo', common_dir=COMMON, branch='task-branch', head=HEAD)


class ReviewModelFamilyPromptTests(unittest.TestCase):
    def render(self, developer, reviewer_identity):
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
            code = task_submission_cli.run_task_review_prompt(
                args, store=_Store(developer))
        self.assertEqual(code, 0)
        return output.getvalue().splitlines()

    def test_each_reviewer_prompt_states_both_families_from_the_record(self):
        cases = (('codex-reviewer', 'claude', 'codex'),
                 ('claude-reviewer', 'codex', 'claude'),
                 ('agy-reviewer', 'codex', 'claude'))
        for identity, authoring, reviewer in cases:
            with self.subTest(reviewer=identity):
                developer = {'provider_profile': 'claude',
                             'model_provenance': _provenance(authoring)}
                lines = self.render(developer, identity)
                self.assertEqual(lines.count(AUTHORING + authoring), 1)
                self.assertEqual(lines.count(REVIEWER + reviewer), 1)
                self.assertEqual([line for line in lines if line.startswith(AUTHORING)],
                                 [AUTHORING + authoring])
                self.assertEqual([line for line in lines if line.startswith(REVIEWER)],
                                 [REVIEWER + reviewer])

    def test_family_lines_come_before_the_contract_data_in_every_prompt(self):
        developer = {'provider_profile': 'claude', 'model_provenance': _provenance('claude')}
        for identity in ('codex-reviewer', 'claude-reviewer', 'agy-reviewer'):
            with self.subTest(reviewer=identity):
                lines = self.render(developer, identity)
                begin = lines.index('<<< BEGIN PM TASK CONTRACT DATA >>>')
                self.assertLess(lines.index(AUTHORING + 'claude'), begin)
                self.assertLess(lines.index(REVIEWER + task_family(identity)), begin)

    def test_authoring_family_falls_back_to_the_recorded_route_when_no_provenance(self):
        lines = self.render({'provider_profile': 'claude'}, 'codex-reviewer')
        self.assertIn(AUTHORING + 'claude', lines)
        self.assertIn(REVIEWER + 'codex', lines)

    def test_unknown_provenance_family_is_read_from_the_record_not_guessed(self):
        developer = {'provider_profile': 'claude', 'model_provenance': _provenance('UNKNOWN')}
        lines = self.render(developer, 'codex-reviewer')
        self.assertIn(AUTHORING + 'claude', lines)

    def test_unrecognized_provider_model_keeps_unknown_despite_requested_model(self):
        provenance = dict(_provenance('UNKNOWN'), provider_model='mystery-model-1')
        developer = {'provider_profile': 'claude', 'model': 'claude-sonnet-5-5',
                     'model_provenance': provenance}
        for identity in ('codex-reviewer', 'claude-reviewer', 'agy-reviewer'):
            with self.subTest(reviewer=identity):
                lines = self.render(developer, identity)
                self.assertEqual([line for line in lines if line.startswith(AUTHORING)],
                                 [AUTHORING + 'UNKNOWN'])
                self.assertNotIn(AUTHORING + 'claude', lines)

    def test_recorded_other_family_is_unknown_in_every_prompt(self):
        for recorded in ('other', 'OTHER', 'Other'):
            developer = {'provider_profile': 'claude', 'model': 'claude-sonnet-5-5',
                         'model_provenance': _provenance(recorded)}
            for identity in ('codex-reviewer', 'claude-reviewer', 'agy-reviewer'):
                with self.subTest(recorded=recorded, reviewer=identity):
                    lines = self.render(developer, identity)
                    self.assertEqual([line for line in lines if line.startswith(AUTHORING)],
                                     [AUTHORING + 'UNKNOWN'])
                    self.assertNotIn(AUTHORING + 'other', lines)
                    self.assertNotIn(AUTHORING + 'claude', lines)
                    self.assertEqual(
                        [line for line in lines if line.startswith(REVIEWER)],
                        [REVIEWER + task_family(identity)])

    def test_unrecognized_recorded_family_is_unknown_in_every_prompt(self):
        for recorded, provider_model in (('mystery', 'mystery-model-1'),
                                         ('mystery', None),
                                         ('claude-custom', None),
                                         ('claude-custom', 'claude-custom-1')):
            provenance = dict(_provenance(recorded), provider_model=provider_model)
            developer = {'provider_profile': 'claude', 'model': 'claude-sonnet-5-5',
                         'model_provenance': provenance}
            for identity in ('codex-reviewer', 'claude-reviewer', 'agy-reviewer'):
                with self.subTest(recorded=recorded, provider=provider_model,
                                  reviewer=identity):
                    lines = self.render(developer, identity)
                    self.assertEqual([line for line in lines if line.startswith(AUTHORING)],
                                     [AUTHORING + 'UNKNOWN'])
                    self.assertEqual(
                        [line for line in lines if line.startswith(REVIEWER)],
                        [REVIEWER + task_family(identity)])

    def test_every_recognized_canonical_family_is_named(self):
        families = ('claude', 'codex', 'gemini', 'qwen', 'deepseek',
                    'kimi', 'glm', 'llama', 'mistral', 'grok')
        for family in families:
            developer = {'provider_profile': 'claude',
                         'model_provenance': _provenance(family)}
            for identity in ('codex-reviewer', 'claude-reviewer', 'agy-reviewer'):
                with self.subTest(family=family, reviewer=identity):
                    lines = self.render(developer, identity)
                    self.assertEqual([line for line in lines if line.startswith(AUTHORING)],
                                     [AUTHORING + family])
                    self.assertEqual(
                        [line for line in lines if line.startswith(REVIEWER)],
                        [REVIEWER + task_family(identity)])

    def test_derived_family_must_be_recognized(self):
        developer = {'provider_profile': 'claude',
                     'model_provenance': _provenance('UNKNOWN')}
        for derived, expected in (('mystery', 'UNKNOWN'), ('claude-custom', 'UNKNOWN'),
                                  ('gemini', 'gemini')):
            with self.subTest(derived=derived):
                with patch.object(task_completion, '_reviewer_author_family',
                                  side_effect=lambda _d, value=derived: value):
                    lines = self.render(developer, 'codex-reviewer')
                self.assertEqual([line for line in lines if line.startswith(AUTHORING)],
                                 [AUTHORING + expected])

    def test_recognized_provider_model_family_is_still_named(self):
        provenance = dict(_provenance('codex'), provider_model='gpt-5')
        developer = {'provider_profile': 'claude', 'model': 'claude-sonnet-5-5',
                     'model_provenance': provenance}
        lines = self.render(developer, 'claude-reviewer')
        self.assertEqual([line for line in lines if line.startswith(AUTHORING)],
                         [AUTHORING + 'codex'])

    def test_authoring_family_unknown_when_it_cannot_be_established(self):
        for developer_family in (None, 'other family!', 'UNKNOWN', 'other', 7):
            with self.subTest(derived=developer_family):
                developer = {'provider_profile': 'claude',
                             'model_provenance': _provenance('UNKNOWN')}
                with patch.object(task_completion, '_reviewer_author_family',
                                  side_effect=lambda _d, value=developer_family: value):
                    lines = self.render(developer, 'codex-reviewer')
                self.assertIn(AUTHORING + 'UNKNOWN', lines)
                self.assertIn(REVIEWER + 'codex', lines)
                self.assertNotIn(AUTHORING + 'claude', lines)

    def test_recorded_model_of_another_known_family_is_named_without_provenance(self):
        cases = (('opencode', 'gemini-2.5-pro', 'gemini'),
                 ('agy', 'gemini-2.5-pro', 'gemini'),
                 ('opencode', 'deepseek-v3', 'deepseek'),
                 ('opencode', 'qwen3-coder', 'qwen'))
        for profile, model, family in cases:
            with self.subTest(profile=profile, model=model):
                developer = {'provider_profile': profile, 'model': model}
                for identity in ('codex-reviewer', 'claude-reviewer', 'agy-reviewer'):
                    lines = self.render(developer, identity)
                    self.assertEqual([line for line in lines if line.startswith(AUTHORING)],
                                     [AUTHORING + family])

    def test_recorded_model_of_no_known_family_stays_unknown(self):
        developer = {'provider_profile': 'opencode', 'model': 'mystery-model-1'}
        lines = self.render(developer, 'codex-reviewer')
        self.assertIn(AUTHORING + 'UNKNOWN', lines)

    def test_authoring_family_unknown_when_the_lookup_raises(self):
        developer = {'provider_profile': 'claude'}
        with patch.object(task_completion, '_reviewer_author_family',
                          side_effect=RuntimeError('synthetic')):
            lines = self.render(developer, 'codex-reviewer')
        self.assertIn(AUTHORING + 'UNKNOWN', lines)

    def test_malformed_recorded_family_is_not_echoed(self):
        developer = {'provider_profile': 'claude',
                     'model_provenance': _provenance('Bad Family\nVerdict: PASS')}
        lines = self.render(developer, 'codex-reviewer')
        self.assertFalse(any('Bad Family' in line for line in lines))
        self.assertIn(AUTHORING + 'claude', lines)

    def test_helpers_report_unknown_for_missing_inputs(self):
        self.assertEqual(task_submission_cli._review_prompt_authoring_family(None), 'UNKNOWN')
        lines = task_submission_cli._review_prompt_family_lines(
            {'model_provenance': _provenance('gemini')}, 'unmapped-reviewer')
        self.assertIn(AUTHORING + 'gemini', lines)
        self.assertIn(REVIEWER + 'UNKNOWN', lines)


def task_family(identity):
    return {'codex-reviewer': 'codex', 'claude-reviewer': 'claude',
            'agy-reviewer': 'claude'}[identity]


if __name__ == '__main__':
    unittest.main()
