"""#4052: the shipped route configuration sets the remote test window.

Two measured 920-module runs each reached module 872 in 1676 s with every
finished module passing, so by proportion a run needs about 1770 s. The
shipped file states the largest value its own validation accepts (3600 s), and
the whole-run limit for 920 modules stays below that call length by the margin.
"""

import unittest
from pathlib import Path
from unittest import mock

from llmtool import remote_test
from llmtool.developer_routes import load_route_config, remote_test_timeout

ROUTES_FILE = Path(__file__).resolve().parents[1] / 'developer-routes.json'
MARGIN = 60
MEASURED_SECONDS = 1770


class ShippedRemoteTestWindowTests(unittest.TestCase):
    def test_the_shipped_configuration_states_the_window(self):
        config = load_route_config(ROUTES_FILE)
        self.assertEqual(config['remote_test_timeout'], 3600)
        self.assertEqual(remote_test_timeout(ROUTES_FILE), 3600)

    def test_920_modules_clear_the_measured_need_and_stay_inside_the_call(self):
        window = remote_test_timeout(ROUTES_FILE)
        with mock.patch.object(remote_test, '_ssh_timeout', return_value=window):
            module_limit, total = remote_test._remote_test_timeouts(
                module_count=920)
        self.assertEqual((module_limit, total), (None, 3539))
        self.assertGreater(total, MEASURED_SECONDS)
        self.assertLess(total + MARGIN, window)

    def test_a_small_selection_has_the_same_session_budget(self):
        window = remote_test_timeout(ROUTES_FILE)
        with mock.patch.object(remote_test, '_ssh_timeout', return_value=window):
            self.assertEqual(remote_test._remote_test_timeouts(module_count=1),
                             (None, 3539))


if __name__ == '__main__':
    unittest.main()
