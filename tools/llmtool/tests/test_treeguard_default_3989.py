"""TreeGuard defaults and rollback through the D6 setting files."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_d6_treeguard_create_3989 import TreeGuardFixture, lifecycle  # noqa: E402


class TreeGuardDefaultTests(TreeGuardFixture, unittest.TestCase):
    def test_no_file_creates_and_marks_like_all_four(self):
        operations = ["create", "retire", "rebind", "reconcile"]
        with patch.object(lifecycle, "TREEGUARD_SETTING_PATH", self.setting), \
                patch.object(lifecycle, "TREEGUARD_SETTING_ALTERNATE_PATH", self.absent_setting):
            self.assertEqual(lifecycle._treeguard_operations(), dict.fromkeys(operations, True))
            self._create("default-create", None)
            self.assertIs(self._record("default-create")["treeguard_created"], True)
            self.assertTrue((self.source / ".git/treeguard/default-create.json").is_file())
            self._write_setting(json.dumps({"schema_version": 1, "operations": operations}))
            self.assertEqual(lifecycle._treeguard_operations(), dict.fromkeys(operations, True))

    def test_empty_and_partial_settings_override_default(self):
        self._write_setting('{"schema_version":1,"operations":["create","retire"]}')
        with patch.object(lifecycle, "TREEGUARD_SETTING_PATH", self.absent_setting), \
                patch.object(lifecycle, "TREEGUARD_SETTING_ALTERNATE_PATH", self.setting):
            self.assertEqual(lifecycle._treeguard_operations(), {
                "create": True, "retire": True, "rebind": False, "reconcile": False})
            self.assertEqual(lifecycle._treeguard_operations(self.local_setting), {
                "create": False, "retire": False, "rebind": False, "reconcile": False})
