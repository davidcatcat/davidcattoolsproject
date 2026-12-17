"""#2793: mac_full_due.RUNS comes from runs_path, so the address is written once."""

import inspect
import unittest

from llmtool import ci_profile
from llmtool import mac_full_due as due


class RunsOneDefinitionTest(unittest.TestCase):
    def test_runs_equals_runs_path_for_default_profile(self):
        default = ci_profile.default_profile()
        self.assertEqual(due.RUNS, due.runs_path(default.macos_workflow_file))

    def test_runs_value_unchanged_from_main(self):
        self.assertEqual(
            due.RUNS,
            'actions/workflows/llmtool-mac-ci.yml'
            '/runs?branch=main&event=workflow_dispatch&per_page=50')

    def test_query_text_written_once_in_module(self):
        source = inspect.getsource(due)
        self.assertEqual(source.count('/runs?branch=main&event=workflow_dispatch'), 1)


if __name__ == '__main__':
    unittest.main()
