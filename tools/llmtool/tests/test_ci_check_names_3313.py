"""Issue #3313: default CI check names come from ci_profile.default_profile()."""

import unittest

from llmtool import ci_profile, merge_train_eligibility, task_completion


class CiCheckNamesTests(unittest.TestCase):
    def test_task_completion_mac_check_matches_default_profile(self):
        profile = ci_profile.default_profile()
        self.assertEqual(task_completion._MAC_CHECK, profile.macos_check)
        self.assertEqual(task_completion._MAC_CHECK, 'check (macOS 3.13)')

    def test_merge_train_eligibility_unused_literals_removed_and_profile_matches(self):
        self.assertFalse(hasattr(merge_train_eligibility, 'LINUX_CHECK'))
        self.assertFalse(hasattr(merge_train_eligibility, 'MACOS_CHECK'))
        profile = ci_profile.default_profile()
        self.assertEqual(profile.linux_code_check, 'check (Linux 3.14)')
        self.assertEqual(profile.macos_check, 'check (macOS 3.13)')
