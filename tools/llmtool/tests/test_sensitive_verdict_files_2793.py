import json
from pathlib import Path
import unittest

from llmtool import sensitive_paths


TARGET_PATHS = (
    'tools/llmtool/llmtool/same_family_verdict.py',
    'tools/llmtool/llmtool/single_ai_mode.py',
    'tools/llmtool/llmtool/formal_review_setting.py',
    'tools/llmtool/llmtool/reviewer_setting.py',
    'tools/llmtool/llmtool/reviewer_families.py',
    'tools/llmtool/llmtool/review_classify.py',
    'tools/llmtool/llmtool/project_check_store.py',
    'tools/llmtool/llmtool/project_check_step.py',
    'tools/llmtool/llmtool/project_remote_checks.py',
    'tools/llmtool/llmtool/remote_check_setting.py',
    'tools/llmtool/llmtool/project_merge_gate.py',
    'tools/llmtool/llmtool/merge_gate_decision.py',
    'tools/llmtool/llmtool/project_policy_gate.py',
)


class SensitiveVerdictFiles2793Tests(unittest.TestCase):
    def test_verdict_and_project_gate_files_are_exact_sensitive_entries(self):
        rules = json.loads(sensitive_paths._list_path().read_text(encoding='utf-8'))
        repository_root = Path(__file__).resolve().parents[3]
        for path in TARGET_PATHS:
            with self.subTest(path=path):
                self.assertIn(path, rules['exact'])
                self.assertTrue((repository_root / path).is_file())
                self.assertTrue(sensitive_paths.is_sensitive(path))
