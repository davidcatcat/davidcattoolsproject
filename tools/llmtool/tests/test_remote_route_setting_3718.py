"""#3718 R-4: the Developer route compatibility answer's own checks.

The old route file is no longer read (#4203). What stays is the path check of
the compatibility answer and the check of host entries.

No SSH, no network and no host access.
"""

from __future__ import annotations

import unittest
from unittest import mock

from llmtool import remote_route_setting as rrs


def _host_entry(**overrides):
    entry = {
        'host': 'build-host.example',
        'user': 'runner',
        'repo_path': '/srv/repo',
        'executable': '/usr/local/bin/claude',
        'config_dirs': {
            'acct-alpha': '/srv/claude/alpha',
            'acct-beta': '/srv/claude/beta',
        },
    }
    entry.update(overrides)
    return entry


class PathCheckTest(unittest.TestCase):
    def test_invalid_path_argument_is_refused(self):
        for bad in ('', 'relative/route-setting.json', None, 7, b'/tmp/x', '/tmp/a\x00b'):
            with self.subTest(bad=bad):
                self.assertEqual(rrs.read_route_setting(bad), {
                    'ok': False, 'code': rrs.ROUTE_SETTING_PATH_INVALID,
                    'route': None, 'host_entry': None})


class CompatibilityAnswerTest(unittest.TestCase):
    def test_remote_answer_has_no_old_keys_and_old_options_are_refused(self):
        choice = mock.Mock()
        choice.error = None
        choice.first.refusal = None
        choice.first.enabled = True
        choice.entries = [_host_entry()]
        choice.several = False
        choice.overflow_to_local = False
        with mock.patch('llmtool.developer_place_selection.select', return_value=choice):
            answer = rrs.read_route_setting('/tmp/deployment.json')
        self.assertEqual(answer, {
            'ok': True, 'code': rrs.ROUTE_SETTING_REMOTE,
            'route': rrs.ROUTE_REMOTE, 'host_entry': _host_entry()})
        self.assertNotIn('full_to_mac', answer)
        self.assertNotIn('remote_commands', answer)
        for option in ('full_to_mac', 'remote_commands'):
            with self.subTest(option=option):
                with self.assertRaises(TypeError):
                    rrs.read_route_setting('/tmp/deployment.json', **{option: True})


class HostEntryCheckTest(unittest.TestCase):
    def assertCheckRefused(self, value, code):
        with self.assertRaises(rrs._Refused) as caught:
            rrs._checked_entries(value)
        self.assertEqual(caught.exception.code, code)
        self.assertIn(code, rrs.REFUSAL_CODES)

    def test_valid_entries_are_fresh_copies_in_order(self):
        first, second = _host_entry(), _host_entry(host='second-host.example')
        entries = rrs._checked_entries([first, second])
        self.assertEqual(entries, [first, second])
        entries[0]['config_dirs']['acct-gamma'] = '/srv/claude/gamma'
        self.assertNotIn('acct-gamma', first['config_dirs'])

    def test_invalid_host_entry_is_refused(self):
        for bad in (
                _host_entry(host='-bad-host'),
                _host_entry(user='root'),
                _host_entry(repo_path='relative/repo'),
                _host_entry(executable='claude'),
                _host_entry(config_dirs={}),
                _host_entry(config_dirs={'acct-alpha': 'relative/cfg'}),
                _host_entry(port=2222),
                _host_entry(base='relative'),
                _host_entry(extra_key='unexpected'),
                {key: value for key, value in _host_entry().items() if key != 'host'},
                'build-host.example',
                ['build-host.example'],
                None,
        ):
            with self.subTest(bad=bad):
                self.assertCheckRefused([bad], rrs.ROUTE_SETTING_HOST_ENTRY_INVALID)

    def test_empty_list_and_repeated_host_are_refused(self):
        self.assertCheckRefused([], rrs.ROUTE_SETTING_SHAPE_INVALID)
        self.assertCheckRefused(
            [_host_entry(), _host_entry(user='other')],
            rrs.ROUTE_SETTING_HOST_REPEATED)


if __name__ == '__main__':
    unittest.main()
