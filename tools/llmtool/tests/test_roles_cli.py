"""#3316: pins `llmtool roles` (roles_cli.role_lines / run_roles).

`role_config` is replaced by an in-memory double for the whole module, so no
real user config, trust data or account data is read. The double is a plain
object; its callables are bound into the double with MagicMock so the
``environ=`` / ``home=`` keyword arguments can be asserted.

Pinned behaviour:
* known plus configured roles, listed sorted;
* a configured legacy alias whose new id is already known is not listed
  twice (the new id is resolved under its own id; the alias is not listed
  as a separate role);
* a configured-roles read error still lists the known roles;
* a resolve error with a valid code shows that code; a missing or invalid
  ``role_config_code`` shows ROLE_CONFIG_INVALID;
* an empty or non-str field shows ``-``;
* a missing provider falls back to ROUTE_ROLES;
* run_roles writes one line per role and exits 1 when any role failed,
  0 otherwise.
"""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from llmtool import developer_routes, roles_cli
from llmtool.errors import LLMToolError


def _code_error(code=None, has_attr=True):
    """LLMToolError carrying a role_config_code (unless has_attr is False)."""
    exc = LLMToolError('configuration problem (double)')
    if has_attr:
        exc.role_config_code = code
    return exc


def _patch_roles(monkey=()):
    """Replace roles_cli.role_config with an in-memory double.

    monkey is a tuple of (name, value) pairs overriding double attributes;
    configured_roles and resolve_role are Mocks so their call arguments can
    be asserted.
    """
    double = MagicMock(name='role_config_double')
    double.KNOWN_ROLES = frozenset({'reviewer', 'writer'})
    double.ROUTE_ROLES = {'writer': 'writer-route'}
    double.LEGACY_ROLE_ALIASES = {}
    double.configured_roles = MagicMock(name='configured_roles', return_value=[])
    double.resolve_role = MagicMock(name='resolve_role')
    for name, value in monkey:
        setattr(double, name, value)
    return double


class RoleLinesTest(unittest.TestCase):
    def setUp(self):
        self._real_role_config = roles_cli.role_config

    def tearDown(self):
        roles_cli.role_config = self._real_role_config

    def test_known_plus_configured_roles_are_listed_sorted(self):
        roles_cli.role_config = _patch_roles((
            ('LEGACY_ROLE_ALIASES', {'planner': 'writer'}),
            ('configured_roles', MagicMock(name='configured_roles',
                                            return_value=['planner', 'writer', 'coder'])),
        ))
        roles_cli.role_config.resolve_role.side_effect = lambda name, **kw: {
            'provider': 'p-' + name,
            'account': 'acct-' + name,
            'model': 'model-' + name,
            'effort': 'effort-' + name,
            'source': 'config',
            'model_source': 'explicit',
        }
        lines, failed = roles_cli.role_lines(environ={'HOME': 'x'},
                                             home='fake-home')
        self.assertFalse(failed)
        self.assertEqual([line.split('\t')[0] for line in lines],
                         ['coder', 'reviewer', 'writer'])
        coder = lines[0].split('\t')
        self.assertEqual(coder, ['coder', 'p-coder', 'acct-coder',
                                 'model-coder', 'effort-coder', 'config',
                                 'explicit'])
        # configured_roles is called with the home value, and resolve_role
        # with the environ and home keyword arguments.
        roles_cli.role_config.configured_roles.assert_called_once_with(
            'fake-home')
        roles_cli.role_config.resolve_role.assert_any_call(
            'coder', environ={'HOME': 'x'}, home='fake-home')
        self.assertEqual(len(roles_cli.role_config.resolve_role.mock_calls), 3)

    def test_legacy_alias_whose_new_id_is_known_is_not_listed_twice(self):
        roles_cli.role_config = _patch_roles((
            ('LEGACY_ROLE_ALIASES', {'planner': 'writer'}),
            ('configured_roles', MagicMock(name='configured_roles',
                                           return_value=['planner'])),
        ))
        roles_cli.role_config.resolve_role.side_effect = lambda name, **kw: {
            'provider': 'p-' + name,
            'account': 'acct-' + name,
            'model': 'model-' + name,
            'effort': 'effort-' + name,
            'source': 'config',
            'model_source': 'explicit',
        }
        lines, failed = roles_cli.role_lines(environ=None, home=None)
        self.assertFalse(failed)
        # 'planner' is a legacy alias for the already-known id 'writer': it is
        # not listed as a second role, and the new id appears exactly once,
        # resolved under its own id (not under the alias).
        self.assertEqual(len(roles_cli.role_config.resolve_role.mock_calls), 2)
        listed = [line.split('\t')[0] for line in lines]
        self.assertNotIn('planner', listed)
        self.assertEqual(listed.count('writer'), 1)
        writers = [line.split('\t') for line in lines
                   if line.split('\t')[0] == 'writer']
        self.assertEqual(writers[0],
                         ['writer', 'p-writer', 'acct-writer',
                          'model-writer', 'effort-writer', 'config',
                          'explicit'])
        # A configured name that is neither known nor a legacy alias is
        # still listed and resolved.
        roles_cli.role_config = _patch_roles((
            ('LEGACY_ROLE_ALIASES', {}),
            ('configured_roles', MagicMock(name='configured_roles',
                                           return_value=['coder'])),
        ))
        roles_cli.role_config.resolve_role.side_effect = lambda name, **kw: {
            'provider': 'p-' + name}
        lines, failed = roles_cli.role_lines(environ=None, home=None)
        self.assertFalse(failed)
        self.assertEqual([line.split('\t')[0] for line in lines],
                         ['coder', 'reviewer', 'writer'])

    def test_configured_roles_read_error_still_lists_known_roles(self):
        roles_cli.role_config = _patch_roles((
            ('configured_roles', MagicMock(name='configured_roles',
                                           side_effect=LLMToolError(
                                               'cannot read configuration'))),
        ))
        roles_cli.role_config.resolve_role.side_effect = lambda name, **kw: {
            'provider': 'p-' + name}
        lines, failed = roles_cli.role_lines(environ=None, home=None)
        self.assertFalse(failed)
        self.assertEqual([line.split('\t')[0] for line in lines],
                         ['reviewer', 'writer'])
        # The read error does not surface in the lines; only the known
        # roles are resolved.
        self.assertEqual(len(roles_cli.role_config.resolve_role.mock_calls), 2)

    def test_resolve_error_with_valid_code_shows_that_code(self):
        roles_cli.role_config = _patch_roles((
            ('resolve_role', MagicMock(name='resolve_role',
                                       side_effect=_code_error('ROLE_UNKNOWN'))),
        ))
        lines, failed = roles_cli.role_lines(environ=None, home=None)
        self.assertTrue(failed)
        self.assertEqual(lines,
                         ['reviewer\tERROR\tROLE_UNKNOWN',
                          'writer\tERROR\tROLE_UNKNOWN'])

    def test_resolve_error_with_missing_code_shows_role_config_invalid(self):
        roles_cli.role_config = _patch_roles((
            ('resolve_role', MagicMock(name='resolve_role',
                                       side_effect=_code_error(
                                           has_attr=False))),
        ))
        lines, failed = roles_cli.role_lines(environ=None, home=None)
        self.assertTrue(failed)
        self.assertEqual(lines,
                         ['reviewer\tERROR\tROLE_CONFIG_INVALID',
                          'writer\tERROR\tROLE_CONFIG_INVALID'])

    def test_resolve_error_with_invalid_code_shows_role_config_invalid(self):
        for bad in (None, 42, 'bad code', '', 'ROLE CONFIG INVALID',
                    'a' * 65, 'ROLE_UNKNOWN\n',
                    'xROLE_CONFIG_INVALID_ROLExROLE_CONFIG_INVALID_ROLEx'
                    'ROLE_CONFIG_INVALID_ROLExROLE_CONFIG_INVALID_ROLEx'
                    'ROLE_CONFIG_INVALID_ROLExROLE_CONFIG_INVALID_'):
            roles_cli.role_config = _patch_roles((
                ('resolve_role', MagicMock(name='resolve_role',
                                           side_effect=_code_error(bad))),
            ))
            lines, failed = roles_cli.role_lines(environ=None, home=None)
            self.assertTrue(failed, bad)
            self.assertEqual(
                lines,
                ['reviewer\tERROR\tROLE_CONFIG_INVALID',
                 'writer\tERROR\tROLE_CONFIG_INVALID'],
                bad)

    def test_empty_or_non_str_field_shows_dash(self):
        roles_cli.role_config = _patch_roles((
            ('ROUTE_ROLES', {}),
            ('resolve_role', MagicMock(name='resolve_role', return_value={
                'provider': None,          # falls back; see provider test
                'account': '',             # empty string -> '-'
                'model': 7,                # non-str -> '-'
                'effort': '',
                'source': None,
                # model_source absent entirely -> '-'
            })),
        ))
        lines, failed = roles_cli.role_lines(environ=None, home=None)
        self.assertFalse(failed)
        for line in lines:
            cells = line.split('\t')
            self.assertEqual(len(cells), 7)
            self.assertEqual(cells[1], '-')  # no ROUTE_ROLES entry
            self.assertEqual(cells[2], '-')  # empty account
            self.assertEqual(cells[3], '-')  # int model
            self.assertEqual(cells[4], '-')  # empty effort
            self.assertEqual(cells[5], '-')  # None source
            self.assertEqual(cells[6], '-')  # missing model_source

    def test_provider_falls_back_to_route_roles(self):
        routes = {'writer': 'writer-route', 'reviewer': 'reviewer-route'}
        roles_cli.role_config = _patch_roles((
            ('ROUTE_ROLES', routes),
        ))
        roles_cli.role_config.resolve_role.side_effect = lambda name, **kw: {
            'provider': None,  # missing -> ROUTE_ROLES fallback
        }
        lines, failed = roles_cli.role_lines(environ=None, home=None)
        self.assertFalse(failed)
        self.assertEqual(
            {line.split('\t')[0]: line.split('\t')[1] for line in lines},
            {'reviewer': 'reviewer-route', 'writer': 'writer-route'})
        # A resolved provider wins over the ROUTE_ROLES fallback.
        roles_cli.role_config = _patch_roles((
            ('ROUTE_ROLES', routes),
            ('resolve_role', MagicMock(name='resolve_role', return_value={
                'provider': 'resolved-provider'})),
        ))
        lines, failed = roles_cli.role_lines(environ=None, home=None)
        self.assertFalse(failed)
        for line in lines:
            self.assertEqual(line.split('\t')[1], 'resolved-provider')


class RunRolesTest(unittest.TestCase):
    def setUp(self):
        self._real_role_config = roles_cli.role_config

    def tearDown(self):
        roles_cli.role_config = self._real_role_config

    def test_run_roles_writes_one_line_per_role_and_exits_zero(self):
        roles_cli.role_config = _patch_roles()
        roles_cli.role_config.resolve_role.side_effect = lambda name, **kw: {
            'provider': 'p-' + name,
            'account': 'acct-' + name,
            'model': 'model-' + name,
            'effort': 'effort-' + name,
            'source': 'config',
            'model_source': 'explicit',
        }
        stream = io.StringIO()
        code = roles_cli.run_roles(object(), environ={'HOME': 'x'},
                                   home='fake-home', stdout=stream)
        self.assertEqual(code, 0)
        self.assertEqual(
            stream.getvalue(),
            'reviewer\tp-reviewer\tacct-reviewer\tmodel-reviewer'
            '\teffort-reviewer\tconfig\texplicit\n'
            'writer\tp-writer\tacct-writer\tmodel-writer'
            '\teffort-writer\tconfig\texplicit\n')
        # run_roles forwards the environ and home keywords to role_lines.
        roles_cli.role_config.configured_roles.assert_called_once_with(
            'fake-home')
        roles_cli.role_config.resolve_role.assert_any_call(
            'reviewer', environ={'HOME': 'x'}, home='fake-home')

    def test_run_roles_exits_one_when_any_role_failed(self):
        roles_cli.role_config = _patch_roles((
            ('resolve_role', MagicMock(name='resolve_role',
                                       side_effect=_code_error('ROLE_UNKNOWN'))),
        ))
        stream = io.StringIO()
        code = roles_cli.run_roles(object(), environ=None, home=None,
                                   stdout=stream)
        self.assertEqual(code, 1)
        self.assertEqual(stream.getvalue(),
                         'reviewer\tERROR\tROLE_UNKNOWN\n'
                         'writer\tERROR\tROLE_UNKNOWN\n')


class RunRolesRouteConfigTest(unittest.TestCase):
    def test_good_file_without_gw_agent_route_reports_route_not_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()
            sample_dir = root / 'plain sample folder'
            sample_dir.mkdir()
            routes_file = sample_dir / 'developer-routes.json'
            routes_file.write_text(
                json.dumps({
                    'schema_version': 1,
                    'routes': {
                        'agy': {
                            'executable': 'agy',
                            'default_model': 'gemini-4-hydrogen-medium',
                            'default_effort': 'medium',
                            'denied_dirs': ['.gemini'],
                            'state_dirs': {'policy': 'private-temp-only'},
                        },
                    },
                    'roles': {
                        'codex-reviewer': {'allowed_models': ['gpt-6.1-sol']},
                        'claude-reviewer': {'allowed_models': ['claude-sonnet-5-5']},
                        'agy-reviewer': {'allowed_models': ['claude-sonnet-5-5-medium']},
                        'codex-debug': {'allowed_models': ['gpt-6.1-sol']},
                        'claude-debug': {'allowed_models': ['claude-opus-5-6']},
                    },
                }),
                encoding='utf-8',
            )
            stream = io.StringIO()
            with patch.dict(os.environ, {}, clear=True), patch.object(
                developer_routes, '_default_route_config_path', return_value=routes_file
            ):
                code = roles_cli.run_roles(
                    object(), environ={}, home=home, stdout=stream
                )
        self.assertEqual(code, 1)
        output = stream.getvalue()
        rows = {line.split('\t')[0]: line.split('\t') for line in output.splitlines()}
        self.assertEqual(
            rows['gw-agent-developer'],
            ['gw-agent-developer', 'ERROR', 'ROUTE_NOT_CONFIGURED'],
        )
        self.assertEqual(
            rows['agy-developer'],
            ['agy-developer', 'agy', '-', 'gemini-4-hydrogen-medium',
             'medium', 'repo_default', 'repo_default'],
        )
        self.assertNotIn(str(root), output)
        self.assertNotIn('plain sample folder', output)


if __name__ == '__main__':
    unittest.main()
