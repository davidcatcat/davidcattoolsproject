"""#3420: test-evidence docs-only classification agrees with the CI classifier.

The table uses synthetic repository paths only. It covers the path shapes the
two classifiers must answer the same way: Markdown directly under
tools/llmtool/, Markdown under a tools/llmtool/ subdirectory (code jobs),
docs/, skills Markdown, a skills Python file, the root rule files, a non-Markdown
file, an empty list and malformed paths.
"""

import unittest

from llmtool import task_completion
from llmtool import task_completion_part3


CASES = (
    ('top-level tools/llmtool markdown', ['tools/llmtool/README.md'], True),
    ('tools/llmtool subdirectory markdown', ['tools/llmtool/tests/README.md'], False),
    ('tools/llmtool/llmtool markdown', ['tools/llmtool/llmtool/README.md'], False),
    ('docs markdown', ['docs/guide.md'], True),
    ('skills markdown', ['.claude/skills/ai-team-delivery/SKILL.md'], True),
    ('skills python', ['.claude/skills/ai-team-delivery/helper.py'], False),
    ('AGENTS.md', ['AGENTS.md'], True),
    ('CLAUDE.md', ['CLAUDE.md'], True),
    ('non-markdown file', ['src/module.py'], False),
    ('empty list', [], False),
    ('absolute malformed path', ['/docs/guide.md'], False),
    ('parent-escape malformed path', ['../docs/guide.md'], False),
    ('empty-component malformed path', ['docs//guide.md'], False),
    ('mixed docs and subdirectory markdown',
     ['docs/guide.md', 'tools/llmtool/tests/README.md'], False),
    ('mixed docs and AGENTS.md', ['docs/guide.md', 'AGENTS.md'], True),
)


class DocsOnlyClassifiersAgreeTests(unittest.TestCase):
    def test_case_table_gives_one_answer_from_both_classifiers(self):
        for label, paths, expected in CASES:
            with self.subTest(label=label, paths=paths):
                ci_answer = task_completion._docs_only_ci(paths)
                evidence_answer = task_completion_part3._docs_only(paths)
                self.assertEqual(ci_answer, expected)
                self.assertEqual(evidence_answer, ci_answer)


if __name__ == '__main__':
    unittest.main()
