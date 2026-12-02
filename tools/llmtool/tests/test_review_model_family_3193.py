"""#3193: the formal review prompt states the authoring and reviewer model families."""
import io
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from unittest.mock import patch

from llmtool import task_completion, task_submission_cli
from test_task_review_prompt import (BASE, HEAD, TASK_ID, FakeStore, registration,
                                     snapshot)

AUTHORING = 'Authoring model family of the reviewed Task: '
REVIEWER = 'Reviewer model family: '


def render(developer, reviewer_identity):
    """Render the review prompt for a Task whose Developer record is `developer`."""
    store = FakeStore()
    if developer is None:
        del store.task['developer']
    else:
        store.task['developer'] = developer
    registrations = {'executor-d6': registration('executor-d6'),
                     'reviewer-d6': registration('reviewer-d6', reviewer_identity)}
    args = Namespace(task_id=TASK_ID, executor_task='executor-d6',
                     reviewer_task='reviewer-d6', pr=42, version=1)
    output = io.StringIO()
    with patch.object(task_completion, 'read_d6_registration',
                      side_effect=lambda task_id, *_a, **_kw: registrations[task_id]), \
            patch.object(task_completion, 'collect_git_snapshot',
                         side_effect=[snapshot(), snapshot()]), \
            patch.object(task_completion, '_github_get', return_value={
                'number': 42, 'head': {'sha': HEAD}, 'base': {'sha': BASE}}), \
            patch.object(task_submission_cli, '_review_ci_lines', return_value=[]), \
            patch.object(task_submission_cli, '_review_ec2_line', return_value=''), \
            redirect_stdout(output):
        code = task_submission_cli.run_task_review_prompt(args, store=store)
    assert code == 0
    return output.getvalue().splitlines()


class ReviewModelFamilyTests(unittest.TestCase):
    def assert_families(self, lines, authoring, reviewer):
        self.assertEqual([line for line in lines if line.startswith(AUTHORING)],
                         [AUTHORING + authoring])
        self.assertEqual([line for line in lines if line.startswith(REVIEWER)],
                         [REVIEWER + reviewer])
        # Both lines are llmtool-owned data and precede the PM contract section.
        contract = lines.index('<<< BEGIN PM TASK CONTRACT DATA >>>')
        self.assertLess(lines.index(AUTHORING + authoring), contract)
        self.assertLess(lines.index(REVIEWER + reviewer), contract)

    def test_codex_reviewer_prompt_states_claude_author_and_codex_reviewer(self):
        lines = render({'provider_profile': 'claude'}, 'codex-reviewer')
        self.assert_families(lines, 'claude', 'codex')

    def test_claude_reviewer_prompt_states_codex_author_and_claude_reviewer(self):
        lines = render({'provider_profile': 'codex'}, 'claude-reviewer')
        self.assert_families(lines, 'codex', 'claude')

    def test_agy_reviewer_prompt_states_the_claude_family_for_the_agy_route(self):
        lines = render({'provider_profile': 'codex'}, 'agy-reviewer')
        self.assert_families(lines, 'codex', 'claude')

    def test_recorded_model_decides_the_authoring_family_not_the_route(self):
        developer = {'provider_profile': 'agy', 'model': 'claude-sonnet-5-5-medium'}
        lines = render(developer, 'codex-reviewer')
        self.assert_families(lines, 'claude', 'codex')

    def test_authoring_family_is_unknown_when_it_cannot_be_established(self):
        cases = (
            ('no developer record', None),
            ('agy route with no model', {'provider_profile': 'agy'}),
            ('agy model of no known family', {'provider_profile': 'agy',
                                              'model': 'unrecognised-model'}),
            ('unknown route', {'provider_profile': 'no-such-route'}),
            ('malformed record', {'provider_profile': ['claude']}),
        )
        for name, developer in cases:
            for reviewer_identity, family in (('codex-reviewer', 'codex'),
                                              ('claude-reviewer', 'claude'),
                                              ('agy-reviewer', 'claude')):
                with self.subTest(case=name, reviewer=reviewer_identity):
                    lines = render(developer, reviewer_identity)
                    self.assert_families(lines, 'UNKNOWN', family)

    def test_unknown_reviewer_family_is_stated_as_unknown(self):
        store = FakeStore(provider_profile='claude')
        lines = task_submission_cli._review_family_lines(store.task, 'unregistered')
        self.assertEqual(lines, (AUTHORING + 'claude', REVIEWER + 'UNKNOWN'))
        lines = task_submission_cli._review_family_lines(store.task, None)
        self.assertEqual(lines, (AUTHORING + 'claude', REVIEWER + 'UNKNOWN'))

    def test_a_failing_family_read_is_unknown_never_a_guess(self):
        store = FakeStore(provider_profile='claude')
        with patch.object(task_completion, '_reviewer_author_family',
                          side_effect=RuntimeError('synthetic')):
            lines = task_submission_cli._review_family_lines(store.task, 'codex-reviewer')
        self.assertEqual(lines, (AUTHORING + 'UNKNOWN', REVIEWER + 'codex'))

    def test_a_non_dict_task_gives_unknown_authoring_family(self):
        lines = task_submission_cli._review_family_lines(None, 'claude-reviewer')
        self.assertEqual(lines, (AUTHORING + 'UNKNOWN', REVIEWER + 'claude'))


if __name__ == '__main__':
    unittest.main()
