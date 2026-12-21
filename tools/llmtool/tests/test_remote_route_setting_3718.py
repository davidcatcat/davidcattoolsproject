"""#3718 R-4: the route path check and host entry check that stay in use.

The old route file is retired and never read (#4203); these checks are still
used by the compatibility answer and by Developer place selection. No SSH,
no network, no host access and no file is read.
"""

from __future__ import annotations

import unittest

from llmtool import remote_developer_run as rdr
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
                result = rrs.read_route_setting(bad)
                self.assertEqual(result, {'ok': False, 'code': rrs.ROUTE_SETTING_PATH_INVALID,
                                          'route': None, 'host_entry': None})
                self.assertIn(result['code'], rrs.REFUSAL_CODES)


class HostEntryCheckTest(unittest.TestCase):
    def test_optional_keys_the_remote_run_accepts_are_kept(self):
        entry = _host_entry(base='/var/tmp', port=None)
        checked = rrs._checked_entry(entry)
        self.assertEqual(checked, entry)
        rdr._validate_host_entry(checked)

    def test_returned_entry_is_a_fresh_copy(self):
        entry = _host_entry()
        rrs._checked_entry(entry)['config_dirs']['acct-gamma'] = '/srv/claude/gamma'
        self.assertNotIn('acct-gamma', entry['config_dirs'])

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
                with self.assertRaises(rrs._Refused) as ctx:
                    rrs._checked_entry(bad)
                self.assertEqual(ctx.exception.code, rrs.ROUTE_SETTING_HOST_ENTRY_INVALID)


if __name__ == '__main__':
    unittest.main()
