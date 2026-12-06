"""#3680: a missing parent directory counts as absent in the OpenCode source screen."""

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from llmtool import opencode_direct_developer as ocd


NEW_PATH = 'newpkg/sub/mod.py'  # two directory levels below missing 'newpkg'


class OpenCodeMissingParentDir3680Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='llmtool-opencode-3680-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        (self.root / 'existing.py').write_text('x = 1\n', encoding='utf-8')

    def code(self, call):
        with self.assertRaises(ocd.DirectOpenCodeError) as caught:
            call()
        return caught.exception.direct_opencode_code

    def test_write_path_below_missing_directory_is_recorded_as_absent(self):
        self.assertFalse((self.root / 'newpkg').exists())
        read_paths = sorted(['existing.py', NEW_PATH])
        write_paths = [NEW_PATH]
        ocd._valid_paths(self.root, read_paths, write_paths)
        total, count, digest, entries = ocd._screen_sources(self.root, read_paths)
        self.assertEqual(count, 2)
        self.assertEqual(total, len(b'x = 1\n'))
        by_path = {entry['path']: entry for entry in entries}
        self.assertEqual(by_path[NEW_PATH], {'path': NEW_PATH, 'exists': False})
        existing = by_path['existing.py']
        self.assertEqual(existing['sha256'], hashlib.sha256(b'x = 1\n').hexdigest())
        self.assertEqual(existing['size'], len(b'x = 1\n'))
        expected = hashlib.sha256(json.dumps(
            entries, ensure_ascii=True, sort_keys=True, separators=(',', ':'),
            allow_nan=False).encode('ascii')).hexdigest()
        self.assertEqual(digest, expected)

    def test_missing_parent_matches_missing_final_file(self):
        (self.root / 'pkg').mkdir()
        _, _, _, final_missing = ocd._screen_sources(self.root, ['pkg/gone.py'])
        _, _, _, parent_missing = ocd._screen_sources(self.root, ['nopkg/a/gone.py'])
        self.assertEqual(final_missing, [{'path': 'pkg/gone.py', 'exists': False}])
        self.assertEqual(parent_missing, [{'path': 'nopkg/a/gone.py', 'exists': False}])

    def test_missing_middle_directory_below_existing_directory_is_absent(self):
        (self.root / 'pkg').mkdir()
        _, _, _, entries = ocd._screen_sources(self.root, ['pkg/new/deeper/mod.py'])
        self.assertEqual(entries, [{'path': 'pkg/new/deeper/mod.py', 'exists': False}])

    def test_run_is_not_refused_for_missing_parent_directory(self):
        # The screen passes and the run reaches the runtime lookup; no
        # OpenCode is started because no executable is found.
        with patch.object(ocd.shutil, 'which', return_value=None):
            code = self.code(lambda: ocd.run(
                root=self.root,
                read_paths=sorted(['existing.py', NEW_PATH]),
                write_paths=[NEW_PATH],
                prompt='bounded task prompt',
                prelaunch_validate=lambda: True,
                dispatch_store=object(),
                dispatch_task_id='a' * 32,
                timeout_seconds=5,
            ))
        self.assertEqual(code, 'OPENCODE_RUNTIME_UNAVAILABLE')

    def test_link_at_parent_component_still_refuses(self):
        (self.root / 'real').mkdir()
        (self.root / 'real' / 'sub').mkdir()
        (self.root / 'real' / 'sub' / 'mod.py').write_text('y = 2\n', encoding='utf-8')
        os.symlink(self.root / 'real', self.root / 'linked')
        path = 'linked/sub/mod.py'
        self.assertEqual(self.code(lambda: ocd._screen_sources(self.root, [path])),
                         'OPENCODE_SOURCE_UNAVAILABLE')
        self.assertEqual(self.code(lambda: ocd._valid_paths(self.root, [path], [path])),
                         'OPENCODE_SCOPE_INVALID')

    def test_link_at_parent_to_missing_target_still_refuses(self):
        os.symlink(self.root / 'nowhere', self.root / 'dangling')
        path = 'dangling/sub/mod.py'
        self.assertEqual(self.code(lambda: ocd._screen_sources(self.root, [path])),
                         'OPENCODE_SOURCE_UNAVAILABLE')

    def test_link_at_deeper_parent_component_still_refuses(self):
        (self.root / 'pkg').mkdir()
        (self.root / 'real').mkdir()
        os.symlink(self.root / 'real', self.root / 'pkg' / 'linked')
        path = 'pkg/linked/new/mod.py'
        self.assertEqual(self.code(lambda: ocd._screen_sources(self.root, [path])),
                         'OPENCODE_SOURCE_UNAVAILABLE')

    def test_non_directory_at_parent_component_still_refuses(self):
        (self.root / 'plain').write_text('z = 3\n', encoding='utf-8')
        path = 'plain/sub/mod.py'
        self.assertEqual(self.code(lambda: ocd._screen_sources(self.root, [path])),
                         'OPENCODE_SOURCE_UNAVAILABLE')


if __name__ == '__main__':
    unittest.main()
