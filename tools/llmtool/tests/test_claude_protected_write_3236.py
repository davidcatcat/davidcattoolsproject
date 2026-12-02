"""#3236: the claude route refuses protected .claude write paths before launch."""

import tempfile
import unittest
from pathlib import Path

from llmtool.developer_routes import ClaudeRoute, RouteError
from llmtool.developer_routes.base import run_route

PROTECTED_CODE = 'CLAUDE_PROTECTED_WRITE'


class ClaudeProtectedWriteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.route = ClaudeRoute({'executable': 'claude'})

    def tearDown(self):
        self.temp.cleanup()

    def request(self, write_paths):
        return {'root': str(self.root), 'prompt': 'bounded prompt',
                'model': 'claude-opus-5-5', 'effort': 'high',
                'expected_branch': 'main', 'expected_head': 'a' * 40,
                'write_paths': list(write_paths),
                'executable': '/usr/bin/claude'}

    def test_claude_write_path_among_others_is_refused_with_named_code(self):
        for write_paths in (['source.py', '.claude/settings.json'],
                            ['.claude'],
                            ['nested/.claude/agent.md']):
            with self.subTest(write_paths=write_paths):
                with self.assertRaises(RouteError) as caught:
                    self.route.validate_request(self.request(write_paths))
                self.assertEqual(caught.exception.code, PROTECTED_CODE)

    def test_no_claude_write_path_passes_the_new_check(self):
        write_paths = ['source.py', 'docs/.claude.md', 'tools/agent.py']
        value = self.route.validate_request(self.request(write_paths))
        self.assertEqual(value['write_paths'], tuple(write_paths))

    def test_near_miss_component_name_is_not_refused(self):
        for write_paths in (['not.claude/settings.json'], ['not.claude'],
                            ['.claudex/file.py']):
            with self.subTest(write_paths=write_paths):
                value = self.route.validate_request(self.request(write_paths))
                self.assertEqual(value['write_paths'], tuple(write_paths))

    def test_refusal_happens_before_any_process_starts(self):
        launched = []

        def runner(*args):
            launched.append(args)
            return 0, b'', b''

        with self.assertRaises(RouteError) as caught:
            run_route(self.route, self.request(['.claude/settings.json']),
                      gate=lambda: True, runner=runner, boundary=None,
                      snapshot=lambda root: None)
        self.assertEqual(caught.exception.code, PROTECTED_CODE)
        self.assertEqual(launched, [])


if __name__ == '__main__':
    unittest.main()
