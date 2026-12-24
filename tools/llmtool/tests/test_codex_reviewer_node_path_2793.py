"""#2793: the Codex Reviewer search path also reaches node when it is elsewhere."""

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import review_dispatch

TASK = {'task_id': 'a' * 32, 'run_id': 'b' * 32,
        'task_binding': {'contract_digest': 'c' * 64}}
HEAD = 'd' * 40
CODEX = '/opt/codex/bin/codex'


class CodexReviewerNodePathTests(unittest.TestCase):
    def dispatch(self, node):
        def which(name):
            if name == 'codex':
                return CODEX
            if name == 'node':
                return node
            return None

        result = SimpleNamespace(returncode=0, stdout=b'', stderr=b'')
        with patch.object(review_dispatch.shutil, 'which', side_effect=which), \
                patch.object(review_dispatch.subprocess, 'run', return_value=result) as run:
            review_dispatch._dispatch_codex(
                reviewer_root='/repo/reviewer-d6', prompt='review prompt',
                task=TASK, head=HEAD, parser=lambda raw, **_: raw)
        return run.call_args.kwargs['env']

    def test_node_in_another_folder_is_added_after_existing_folders(self):
        with patch.dict(os.environ, {'LLMTOOL_CALLER_SENTINEL': '1'}):
            env = self.dispatch('/usr/local/bin/node')
        self.assertEqual(env['PATH'],
                         '/opt/codex/bin:/usr/bin:/bin:/usr/local/bin')
        self.assertNotIn('LLMTOOL_CALLER_SENTINEL', env)

    def test_node_in_the_same_folder_is_not_added_twice(self):
        self.assertEqual(self.dispatch('/opt/codex/bin/node')['PATH'],
                         '/opt/codex/bin:/usr/bin:/bin')

    def test_missing_node_leaves_the_search_path_unchanged(self):
        self.assertEqual(self.dispatch(None)['PATH'],
                         '/opt/codex/bin:/usr/bin:/bin')

    def test_relative_node_folder_is_never_added(self):
        self.assertEqual(self.dispatch('relative-bin/node')['PATH'],
                         '/opt/codex/bin:/usr/bin:/bin')

    def test_stand_in_codex_runs_stand_in_node_from_another_folder(self):
        with tempfile.TemporaryDirectory(prefix='codex-node-path-') as tmp:
            root = Path(tmp)
            codex_dir = root / 'codex-bin'
            node_dir = root / 'node-bin'
            codex_dir.mkdir()
            node_dir.mkdir()
            node = node_dir / 'node'
            node.write_text("#!/bin/sh\nprintf '%s' 'node-standin-output'\n",
                            encoding='utf-8')
            node.chmod(0o755)
            codex = codex_dir / 'codex'
            # Pick the last node on PATH so a host-installed node earlier on the
            # short path cannot answer for the stand-in node in node_dir.
            codex.write_text(
                '#!/bin/sh\n'
                'found=\n'
                'old_ifs=$IFS\n'
                'IFS=:\n'
                'for dir in $PATH; do\n'
                '    if [ -x "$dir/node" ]; then found="$dir/node"; fi\n'
                'done\n'
                'IFS=$old_ifs\n'
                '[ -n "$found" ] || exit 127\n'
                'exec "$found" "$@"\n',
                encoding='utf-8')
            codex.chmod(0o755)

            def which(name):
                if name == 'codex':
                    return str(codex)
                if name == 'node':
                    return str(node)
                return None

            with patch.object(review_dispatch.shutil, 'which', side_effect=which):
                output = review_dispatch._dispatch_codex(
                    reviewer_root=str(root), prompt='review prompt', task=TASK,
                    head=HEAD, parser=lambda raw, **_: raw.decode('utf-8'))
        self.assertEqual(output, 'node-standin-output')


if __name__ == '__main__':
    unittest.main()
