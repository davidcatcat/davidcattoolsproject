"""#2793: not-found PM session refusals explain the usual causes and the way on."""

import tempfile
import unittest
import uuid
from pathlib import Path

from llmtool import active_pm_inbox
from llmtool.errors import LLMToolError


_CLAUDE_REFUSAL = 'Claude Code PM session was not found for this directory.'
_CODEX_REFUSAL = 'Codex PM session was not found for this directory.'


class PmSessionNotFoundTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.cwd = self.root / 'pm-root'
        self.cwd.mkdir()
        self.claude_dir = self.root / 'claude-config'
        self.claude_dir.mkdir()
        self.codex_dir = self.root / 'codex-config'
        (self.codex_dir / 'sessions').mkdir(parents=True)
        self.env = {'CLAUDE_CONFIG_DIR': str(self.claude_dir),
                    'CODEX_HOME': str(self.codex_dir)}

    def test_both_not_found_refusals_explain_causes_and_way_on_without_path_or_session(self):
        cases = (
            ('claude', active_pm_inbox.observe_claude_session, _CLAUDE_REFUSAL),
            ('codex', active_pm_inbox.observe_codex_session, _CODEX_REFUSAL),
        )
        for runtime, observe, refusal in cases:
            session = str(uuid.uuid4())
            with self.subTest(runtime=runtime), self.assertRaises(LLMToolError) as caught:
                observe(session, str(self.cwd), self.env)
            message = str(caught.exception)
            self.assertTrue(message.startswith(refusal + ' '), message)
            for phrase in (
                'another directory than the one in which the session was started',
                'another settings folder than the session has',
                'CLAUDE_CONFIG_DIR',
                'CODEX_HOME',
                'the directory where the session was started',
                'the settings folder of that session',
                'llmtool task record-pm',
                '--pm-session-id',
                '--pm-cwd',
            ):
                self.assertIn(phrase, message)
            self.assertNotIn(str(self.cwd), message)
            self.assertNotIn(str(self.root), message)
            self.assertNotIn(session, message)

    def test_link_in_path_keeps_its_own_message(self):
        target = self.root / 'real-projects'
        target.mkdir()

        linked_claude = self.root / 'claude-link'
        linked_claude.mkdir()
        (linked_claude / 'projects').symlink_to(target)
        with self.assertRaises(LLMToolError) as caught:
            active_pm_inbox.observe_claude_session(
                str(uuid.uuid4()), str(self.cwd),
                {'CLAUDE_CONFIG_DIR': str(linked_claude)})
        self.assertEqual(str(caught.exception),
                         'Claude Code PM session path is not a plain user path')

        linked_codex = self.root / 'codex-link'
        linked_codex.mkdir()
        (linked_codex / 'sessions').symlink_to(target)
        with self.assertRaises(LLMToolError) as caught:
            active_pm_inbox.observe_codex_session(
                str(uuid.uuid4()), str(self.cwd),
                {'CODEX_HOME': str(linked_codex)})
        self.assertEqual(str(caught.exception),
                         'Codex PM session path is not a plain user directory')


if __name__ == '__main__':
    unittest.main()
