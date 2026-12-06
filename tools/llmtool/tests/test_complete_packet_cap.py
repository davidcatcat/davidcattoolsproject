"""`task complete` screens the completion packet at the bound of its PM path.

A live-runtime PM reads the persisted evidence and is sent no request, so the
16 KiB bound of a provider PM request does not apply to it (as #2718 did for
the direct result). What runs for real: _completion_packet_limit,
_active_pm_runtime and _screen_text. No store, D6, Git, provider or network.

Test data (Owner #763 A): plain English prose only.
"""

import ast
import inspect
import textwrap
import unittest

from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError


def _active_task():
    return {'pm_provenance': {'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False},
            'backend_session_semantics': 'ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL'}


def _provider_task():
    return {'pm_provenance': {'source': 'PROVIDER', 'provider_invoked': True},
            'backend_session_semantics': 'STATELESS_FULL_HISTORY'}


def _text(size):
    """Plain prose of exactly ``size`` bytes."""
    return ('plain note ' * (size // 11 + 1))[:size - 1] + '.'


class CompletionPacketLimitTests(unittest.TestCase):

    def test_provider_pm_keeps_the_request_bound(self):
        self.assertEqual(cli.PROVIDER_PM_COMPLETION_PACKET_MAX_BYTES, 16 * 1024)
        self.assertEqual(cli._completion_packet_limit(_provider_task()),
                         cli.PROVIDER_PM_COMPLETION_PACKET_MAX_BYTES)

    def test_live_runtime_pm_gets_the_store_side_bound(self):
        self.assertEqual(cli._completion_packet_limit(_active_task()),
                         cli.ACTIVE_PM_PACKET_MAX_BYTES)
        self.assertGreater(cli.ACTIVE_PM_PACKET_MAX_BYTES,
                           cli.PROVIDER_PM_COMPLETION_PACKET_MAX_BYTES)

    def test_a_task_that_is_not_fully_a_live_runtime_task_keeps_the_request_bound(self):
        for change in ({'pm_provenance': None},
                       {'pm_provenance': {'source': 'ACTIVE_PM_RUNTIME',
                                          'provider_invoked': True}},
                       {'backend_session_semantics': 'STATELESS_FULL_HISTORY'}):
            with self.subTest(change=sorted(change)):
                task = dict(_active_task(), **change)
                self.assertEqual(cli._completion_packet_limit(task),
                                 cli.PROVIDER_PM_COMPLETION_PACKET_MAX_BYTES)

    def test_packet_over_the_request_bound_passes_for_a_live_runtime_pm_only(self):
        content = _text(cli.PROVIDER_PM_COMPLETION_PACKET_MAX_BYTES + 1)
        self.assertEqual(
            cli._screen_text(content, cli._completion_packet_limit(_active_task())), content)
        with self.assertRaises(LLMToolError):
            cli._screen_text(content, cli._completion_packet_limit(_provider_task()))

    def test_live_runtime_pm_is_still_bounded(self):
        with self.assertRaises(LLMToolError):
            cli._screen_text(_text(cli.ACTIVE_PM_PACKET_MAX_BYTES + 1),
                             cli._completion_packet_limit(_active_task()))

    def test_task_complete_screens_the_packet_at_that_bound(self):
        tree = ast.parse(textwrap.dedent(inspect.getsource(cli.run_task_complete)))
        limits = [ast.unparse(node.args[1]) for node in ast.walk(tree)
                  if isinstance(node, ast.Call) and
                  isinstance(node.func, ast.Name) and node.func.id == '_screen_text' and
                  len(node.args) == 2 and ast.unparse(node.args[0]) == 'content']
        self.assertEqual(limits, ['_completion_packet_limit(task)'])


if __name__ == '__main__':
    unittest.main()
