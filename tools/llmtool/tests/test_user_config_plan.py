"""Tests for the read-only per-user configuration plan (#3094 part C-1a).

Every test uses a temporary HOME and a temporary directory outside it.  No
test starts a process or uses the network.  All fixture values are synthetic:
the repository slug, model names, gateway host and references are invented,
and no credential-shaped value appears (the gw-agent ``auth_env`` is always
``None``).
"""

import ast
import contextlib
import copy
import hashlib
import inspect
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from llmtool import developer_routes, policy_template, user_config_apply as uca
from llmtool import user_config_plan as ucp
from llmtool import config_override, resource_locator, worker_dispatch
from llmtool.config_override import ConfigOverrideError
from llmtool.developer_routes import RouteError, gw_agent, load_route_config
from llmtool.developer_routes.base import ROUTE_LIMIT_KEYS
from llmtool.user_config_paths import UserConfigDirError

REPOSITORY = {'slug': 'example/synthetic', 'dispatch_issue': 7,
              'dispatch_evidence_pr': 8}
EVIDENCE = 'https://github.com/example/synthetic/issues/7'
DECIDED_AT = '2026-01-01'
AGY_MODEL = 'gemini-synthetic-model'
AGY_MODEL_NEW = 'gemini-synthetic-newer'
CLAUDE_MODEL = 'claude-synthetic-model'
CLAUDE_MODEL_NEW = 'claude-synthetic-newer'
OPENCODE_MODEL = 'synthetic/opencode-model'
OPENCODE_MODEL_NEW = 'synthetic/opencode-newer'
ROLE_MODELS = {
    'codex-reviewer': 'gpt-synthetic-reviewer',
    'claude-reviewer': 'claude-synthetic-reviewer',
    'agy-reviewer': 'claude-synthetic-agy-reviewer',
    'codex-debug': 'gpt-synthetic-debug',
    'claude-debug': 'claude-synthetic-debug',
}
ROLE_TIMEOUT = 10800
GW_MODEL = 'qwen-synthetic'
BASE_URL = 'https://gateway.example.invalid/v1'
BASE_URL_NEW = 'https://gateway-two.example.invalid/v1'
AUTH_REF = 'synthetic authorization é "quoted"'
DATA_CLASS_MAP = {'SYNTHETIC': 'synthetic', 'PUBLIC_REPO': 'public_repo'}
LIMITS = {'default_timeout': 600, 'max_timeout': 1200, 'max_diff_bytes': 4096,
          'max_task_paths': 64, 'max_prompt_bytes': 4096}
ALL_WORKERS = worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS
PATTERNS = worker_dispatch._build_reference_patterns(dict(REPOSITORY))
_DELETE = object()

WRONG_TYPE = {
    ucp.OBJECT: [],
    ucp.STRING: 7,
    ucp.NULLABLE_STRING: 7,
    ucp.INTEGER: '7',
    ucp.STRING_LIST: 'x',
}


# -- fixtures ------------------------------------------------------------------

def gw_profile(**changes):
    profile = {
        'auth_env': None,
        'adapter': 'openai-chat-tools',
        'base_url': BASE_URL,
        'context_cap_tokens': 4096,
        'max_output_tokens': 1024,
        'allowed_data_classes': ['SYNTHETIC'],
        'model': GW_MODEL,
    }
    profile.update(changes)
    return profile


def claude_input(default_model=CLAUDE_MODEL, default_effort='high', limits=None):
    entry = {'default_model': default_model, 'default_effort': default_effort}
    if limits is not None:
        entry['limits'] = dict(limits)
    return entry


def opencode_input(default_model=OPENCODE_MODEL, default_effort='medium',
                   limits=None):
    entry = {'default_model': default_model, 'default_effort': default_effort}
    if limits is not None:
        entry['limits'] = dict(limits)
    return entry


def roles_input(timeout=ROLE_TIMEOUT):
    roles = {}
    for role, model in ROLE_MODELS.items():
        entry = {'default_model': model}
        if timeout is not None:
            entry['timeout'] = timeout
        roles[role] = entry
    return roles


def plan_input(agy_model=AGY_MODEL, effort='low', limits=None, gw=None,
               claude=None, opencode=None, roles=None):
    agy = {'default_model': agy_model, 'default_effort': effort}
    if limits is not None:
        agy['limits'] = dict(limits)
    routes = {'agy': agy}
    if gw is not None:
        routes['gw-agent'] = {'profile': gw}
    if claude is not None:
        routes['claude'] = claude
    if opencode is not None:
        routes['opencode'] = opencode
    document = {
        'schema_version': 1,
        'repository': dict(REPOSITORY),
        'policy': {'evidence_ref': EVIDENCE, 'decided_at': DECIDED_AT},
        'developer_routes': routes,
    }
    if roles is not None:
        document['roles'] = roles
    return document


def full_input():
    """An input holding every declared key at every level."""
    return plan_input(limits=LIMITS,
                      claude=claude_input(limits=LIMITS),
                      opencode=opencode_input(limits=LIMITS),
                      roles=roles_input(),
                      gw=gw_profile(data_class_map=dict(DATA_CLASS_MAP)))


def encode(document):
    return json.dumps(document, sort_keys=True).encode('utf-8')


def agy_entry(**changes):
    entry = {'executable': 'agy', 'default_model': AGY_MODEL,
             'default_effort': 'low', 'denied_dirs': ['.gemini'],
             'state_dirs': {'policy': 'private-temp-only'}}
    entry.update(changes)
    return entry


def gw_route():
    profile = gw_profile()
    profile['extra_setting'] = 'kept-value'
    return {
        'package_path': '~/synthetic-gateway',
        'default_model': GW_MODEL,
        'allowed_models': [GW_MODEL],
        'default_effort': 'low',
        'profile_name': 'synthetic',
        'profile': profile,
        'authorization_ref': AUTH_REF,
        'allowed_data_classes': ['SYNTHETIC'],
        'budgets': {'max_turns': 10, 'max_input_tokens': 1000,
                    'max_output_tokens': 1000, 'max_wall_seconds': 10800,
                    'max_tool_result_bytes': 4096, 'max_sent_bytes': 4096},
    }


def routes_document(with_gw=True):
    """A routes override the loader accepts, with keys the input never sets."""
    routes = {
        'agy': agy_entry(),
        'claude': {'executable': 'claude', 'default_model': 'claude-synthetic-1',
                   'default_effort': 'high', 'denied_dirs': ['.claude'],
                   'state_dirs': {'policy': 'private-temp-only'}},
    }
    if with_gw:
        routes['gw-agent'] = gw_route()
    return {'schema_version': 1, 'routes': routes, 'remote_test_timeout': 1800}


def policy_document(decided_at='2025-06-01'):
    return policy_template.build_all_paused_policy(dict(REPOSITORY), EVIDENCE,
                                                   decided_at)


def parse_policy(raw):
    return worker_dispatch._parse_policy(raw, PATTERNS)


def snapshot(root):
    found = {}
    for path in sorted(Path(root).rglob('*')):
        info = path.lstat()
        relative = str(path.relative_to(root))
        if stat.S_ISLNK(info.st_mode):
            found[relative] = ('link', os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            found[relative] = ('dir', stat.S_IMODE(info.st_mode))
        elif stat.S_ISREG(info.st_mode):
            try:
                content = path.read_bytes()
            except PermissionError:
                content = None  # a mode 000 fixture: its metadata still counts
            found[relative] = ('file', stat.S_IMODE(info.st_mode),
                               info.st_mtime_ns, info.st_ctime_ns, content)
        else:
            found[relative] = ('other', info.st_mode, info.st_mtime_ns,
                               info.st_ctime_ns)
    return found


def declared_paths(field, prefix=()):
    for name, child in field.fields.items():
        path = prefix + (name,)
        yield path, child
        if child.kind == ucp.OBJECT:
            yield from declared_paths(child, path)


def object_paths(field, prefix=()):
    yield prefix
    for name, child in field.fields.items():
        if child.kind == ucp.OBJECT:
            yield from object_paths(child, prefix + (name,))


def mutate(document, path, value):
    target = document
    for name in path[:-1]:
        target = target[name]
    if value is _DELETE:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return document


def has_path(document, path):
    target = document
    for name in path:
        if type(target) is not dict or name not in target:
            return False
        target = target[name]
    return True


class PlanTestBase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.mkdtemp(prefix='llmtool-user-config-plan-')
        self.addCleanup(shutil.rmtree, temp, True)
        # Resolve the macOS /var -> /private/var symlink so that every path
        # the tests compare is the one the resolver names.
        self.home = Path(temp).resolve()
        self.config_dir = self.home / '.config' / 'llmtool'
        self.make_config_dir()
        outside = tempfile.mkdtemp(prefix='llmtool-user-config-outside-')
        self.addCleanup(shutil.rmtree, outside, True)
        self.outside = Path(outside).resolve()
        self._loads = 0

    def make_config_dir(self):
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.config_dir.parent.chmod(0o755)
        self.config_dir.chmod(0o700)

    def reset_config_dir(self):
        shutil.rmtree(self.config_dir)
        self.make_config_dir()

    def write(self, name, raw, mode=0o600):
        path = self.config_dir / name
        path.write_bytes(raw)
        path.chmod(mode)
        return raw

    def write_policy(self, document=None, raw=None, mode=0o600):
        if raw is None:
            document = policy_document() if document is None else document
            raw = json.dumps(document, indent=4).encode('ascii')
        return self.write(ucp.POLICY_FILE, raw, mode)

    def write_routes(self, document=None, raw=None, mode=0o600):
        if raw is None:
            document = routes_document() if document is None else document
            raw = json.dumps(document, indent=4, ensure_ascii=True).encode('ascii')
        return self.write(ucp.ROUTES_FILE, raw, mode)

    def plan(self, document=None, raw=None, env=None, home=None):
        if raw is None:
            raw = encode(plan_input() if document is None else document)
        return ucp.build_user_config_plan(
            raw, env={} if env is None else env,
            home=str(self.home) if home is None else home)

    def load_routes(self, raw):
        """Pass planned bytes to the real route loader (file outside HOME)."""
        self._loads += 1
        path = self.outside / 'routes-{}.json'.format(self._loads)
        path.write_bytes(raw)
        return load_route_config(str(path))

    def assertRefused(self, code, check_unchanged=True, **kwargs):
        before = snapshot(self.home)
        with self.assertRaises(Exception) as caught:
            self.plan(**kwargs)
        self.assertEqual(getattr(caught.exception, 'code', None), code,
                         repr(caught.exception))
        if check_unchanged:
            self.assertEqual(snapshot(self.home), before)
        return caught.exception


# -- plan contents ---------------------------------------------------------------

class PlanContentTest(PlanTestBase):
    def test_absent_files_are_created(self):
        plan = self.plan()
        self.assertEqual(tuple(item.name for item in plan.files), ucp.PLANNED_FILES)
        policy, routes = plan.files
        self.assertEqual((policy.state, policy.action, policy.current_sha256),
                         ('absent', 'create', None))
        self.assertEqual(policy.planned_sha256,
                         hashlib.sha256(policy.planned_bytes).hexdigest())
        parsed = parse_policy(policy.planned_bytes)
        self.assertEqual(set(parsed['workers']), ALL_WORKERS)
        self.assertEqual({entry['dispatch'] for entry in parsed['workers'].values()},
                         {'PAUSED'})
        self.assertEqual((routes.state, routes.action, routes.current_sha256),
                         ('absent', 'create', None))
        config = self.load_routes(routes.planned_bytes)
        self.assertEqual(set(config['routes']), {'agy'})
        self.assertEqual(config['routes']['agy']['default_model'], AGY_MODEL)
        self.assertIn('file=worker-dispatch.json state=absent action=create',
                      plan.text)
        self.assertIn('file=developer-routes.json state=absent action=create',
                      plan.text)

    def test_missing_directory_is_planned_and_not_created(self):
        shutil.rmtree(self.config_dir)
        before = snapshot(self.home)
        plan = self.plan()
        self.assertEqual([item.action for item in plan.files], ['create', 'create'])
        self.assertFalse(self.config_dir.exists())
        self.assertEqual(snapshot(self.home), before)

    def test_existing_policy_is_kept_never_replaced(self):
        raw = self.write_policy()
        plan = self.plan()
        policy = plan.files[0]
        self.assertEqual((policy.state, policy.action), ('present', 'keep'))
        self.assertEqual(policy.planned_bytes, raw)
        self.assertEqual(policy.current_sha256, policy.planned_sha256)
        self.assertEqual(policy.current_sha256, hashlib.sha256(raw).hexdigest())
        self.assertIn('file=worker-dispatch.json state=present action=keep',
                      plan.text)

    def test_policy_with_allowed_entry_is_kept_as_is(self):
        document = policy_document()
        document['workers']['codex-developer']['dispatch'] = 'ALLOWED'
        raw = self.write_policy(document)
        policy = self.plan().files[0]
        self.assertEqual(policy.action, 'keep')
        self.assertEqual(policy.planned_bytes, raw)

    def test_routes_with_same_values_are_kept_with_own_bytes(self):
        raw = self.write_routes()
        self.assertIn(b'\\u00e9', raw)
        routes = self.plan().files[1]
        self.assertEqual((routes.state, routes.action), ('present', 'keep'))
        self.assertEqual(routes.planned_bytes, raw)
        self.assertEqual(routes.changed_fields, ())
        self.assertFalse(routes.reformats_existing)

    def test_routes_update_keeps_every_untouched_value(self):
        document = routes_document()
        raw = self.write_routes(document)
        self.assertIn(b'\\u00e9', raw)
        self.assertIn(b'    "routes"', raw)
        plan = self.plan(plan_input(agy_model=AGY_MODEL_NEW,
                                    limits={'max_diff_bytes': 4096}))
        routes = plan.files[1]
        self.assertEqual((routes.state, routes.action), ('present', 'update'))
        self.assertEqual(routes.current_sha256, hashlib.sha256(raw).hexdigest())
        self.assertEqual(routes.changed_fields,
                         ('routes.agy.default_model', 'routes.agy.max_diff_bytes'))
        self.assertTrue(routes.reformats_existing)
        self.assertIn('file=developer-routes.json state=present action=update '
                      'changes=routes.agy.default_model,routes.agy.max_diff_bytes '
                      'reformat=yes', plan.text)
        expected = copy.deepcopy(document)
        expected['routes']['agy']['default_model'] = AGY_MODEL_NEW
        expected['routes']['agy']['max_diff_bytes'] = 4096
        planned = json.loads(routes.planned_bytes.decode('utf-8'))
        self.assertEqual(planned, expected)
        self.assertEqual(planned['routes']['gw-agent']['authorization_ref'], AUTH_REF)
        self.assertEqual(planned['routes']['gw-agent']['profile']['extra_setting'],
                         'kept-value')
        self.assertEqual(self.load_routes(routes.planned_bytes)['routes']['agy']
                         ['default_model'], AGY_MODEL_NEW)

    def test_update_of_file_in_planner_form_reports_no_reformat(self):
        document = routes_document()
        raw = (json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False)
               + '\n').encode('utf-8')
        self.write_routes(raw=raw)
        plan = self.plan(plan_input(agy_model=AGY_MODEL_NEW))
        routes = plan.files[1]
        self.assertEqual(routes.action, 'update')
        self.assertFalse(routes.reformats_existing)
        self.assertIn('reformat=no', plan.text)

    def test_gw_agent_profile_update_keeps_unknown_profile_key(self):
        self.write_routes()
        profile = gw_profile(base_url=BASE_URL_NEW,
                             data_class_map=dict(DATA_CLASS_MAP))
        routes = self.plan(plan_input(gw=profile)).files[1]
        self.assertEqual(routes.action, 'update')
        self.assertEqual(routes.changed_fields,
                         ('routes.gw-agent.profile.base_url',
                          'routes.gw-agent.profile.data_class_map'))
        planned = json.loads(routes.planned_bytes.decode('utf-8'))
        expected = gw_route()['profile']
        expected.update(base_url=BASE_URL_NEW, data_class_map=DATA_CLASS_MAP)
        self.assertEqual(planned['routes']['gw-agent']['profile'], expected)
        self.load_routes(routes.planned_bytes)

    def test_gw_agent_profile_without_route_is_refused(self):
        self.write_routes(routes_document(with_gw=False))
        self.assertRefused(ucp.USER_CONFIG_PLAN_ROUTE_ABSENT,
                           document=plan_input(gw=gw_profile()))
        self.reset_config_dir()
        self.assertRefused(ucp.USER_CONFIG_PLAN_ROUTE_ABSENT,
                           document=plan_input(gw=gw_profile()))

    def test_planned_routes_the_loader_refuses_give_no_plan(self):
        self.assertRefused('ROUTE_CONFIG_INVALID',
                           document=plan_input(agy_model='Gemini-Not-Lower'))
        self.assertRefused('ROUTE_CONFIG_INVALID',
                           document=plan_input(limits={'default_timeout': 600}))
        self.write_routes()
        self.assertRefused('ROUTE_CONFIG_INVALID',
                           document=plan_input(effort='extreme'))

    def test_invalid_policy_reference_is_refused(self):
        document = plan_input()
        document['policy']['evidence_ref'] = 'https://example.invalid/elsewhere'
        self.assertRefused(ucp.USER_CONFIG_PLAN_INPUT_INVALID, document=document)
        document = plan_input()
        document['policy']['decided_at'] = '2026-13-40'
        self.assertRefused(ucp.USER_CONFIG_PLAN_INPUT_INVALID, document=document)

    def test_every_plan_is_accepted_by_the_real_loaders(self):
        def empty():
            pass

        def existing():
            self.write_policy()
            self.write_routes()

        scenarios = (
            ('empty', empty, plan_input()),
            ('empty-limits', empty, plan_input(limits=LIMITS)),
            ('existing-keep', existing, plan_input()),
            ('existing-model', existing, plan_input(agy_model=AGY_MODEL_NEW)),
            ('existing-limits', existing, plan_input(limits=LIMITS)),
            ('existing-profile', existing, full_input()),
        )
        for name, prepare, document in scenarios:
            with self.subTest(name):
                self.reset_config_dir()
                prepare()
                plan = self.plan(document)
                policy, routes = plan.files
                parsed = parse_policy(policy.planned_bytes)
                self.assertTrue(all(entry['dispatch'] == 'PAUSED'
                                    for entry in parsed['workers'].values()))
                self.load_routes(routes.planned_bytes)

    def padded_routes(self, pad):
        """A routes document whose kept, unknown profile value has ``pad`` bytes."""
        document = routes_document()
        document['routes']['gw-agent']['profile']['extra_setting'] = 'x' * pad
        return document

    def test_planned_routes_stay_within_the_resolver_limit(self):
        # Review F1 (v2), with the resolver's limit (v3): an accepted existing
        # file near the per-user override resolver's limit can grow past it
        # when an update adds fields or reindents it.  Such an update gives
        # USER_OVERRIDE_INVALID and no plan; an update of exactly the limit is
        # planned and then read back through the resolver.
        limit = resource_locator.MAX_RESOURCE_BYTES
        update = plan_input(agy_model=AGY_MODEL_NEW)

        def compact(document):
            return json.dumps(document, separators=(',', ':'),
                              ensure_ascii=True).encode('ascii')

        def planned_size(document):
            expected = copy.deepcopy(document)
            expected['routes']['agy']['default_model'] = AGY_MODEL_NEW
            return len(ucp._planner_bytes(expected))

        exact_pad = limit - planned_size(self.padded_routes(0))
        self.assertEqual(planned_size(self.padded_routes(exact_pad)), limit)
        for pad, fits in ((exact_pad, True), (exact_pad + 1, False)):
            with self.subTest(pad=pad):
                self.reset_config_dir()
                raw = self.write_routes(raw=compact(self.padded_routes(pad)))
                self.assertLessEqual(len(raw), limit)
                # The existing file is accepted: unchanged values keep it.
                kept = self.plan().files[1]
                self.assertEqual((kept.action, kept.planned_bytes), ('keep', raw))
                if not fits:
                    self.assertRefused('USER_OVERRIDE_INVALID', document=update)
                    continue
                routes = self.plan(update).files[1]
                self.assertEqual(routes.action, 'update')
                self.assertEqual(len(routes.planned_bytes), limit)
                self.load_routes(routes.planned_bytes)
                # The per-user resolver accepts the planned bytes in place.
                self.reset_config_dir()
                self.write_routes(raw=routes.planned_bytes)
                again = self.plan(update).files[1]
                self.assertEqual((again.action, again.planned_bytes),
                                 ('keep', routes.planned_bytes))

    def test_created_routes_over_the_resolver_limit_are_refused(self):
        planned = self.plan().files[1].planned_bytes
        with mock.patch.object(resource_locator, 'MAX_RESOURCE_BYTES',
                               len(planned)):
            self.assertEqual(self.plan().files[1].planned_bytes, planned)
        with mock.patch.object(resource_locator, 'MAX_RESOURCE_BYTES',
                               len(planned) - 1):
            self.assertRefused('USER_OVERRIDE_INVALID')

    def test_created_policy_over_the_policy_reader_limit_is_refused(self):
        planned = self.plan().files[0].planned_bytes
        with mock.patch.object(worker_dispatch, 'MAX_POLICY_BYTES',
                               len(planned)):
            self.assertEqual(self.plan().files[0].planned_bytes, planned)
        with mock.patch.object(worker_dispatch, 'MAX_POLICY_BYTES',
                               len(planned) - 1):
            self.assertRefused('WORKER_POLICY_INVALID')

    def test_plan_covers_exactly_the_two_files(self):
        for name in ('registry.json', 'registry.lock', 'profiles.json',
                     'progress.json', 'trust.json'):
            self.write(name, b'{}')
        plan = self.plan()
        self.assertEqual(tuple(item.name for item in plan.files),
                         ('worker-dispatch.json', 'developer-routes.json'))
        for name in ('registry', 'lock', 'profiles', 'progress', 'trust'):
            self.assertNotIn(name, plan.text)

    def test_building_writes_nothing_and_starts_no_process(self):
        self.write_routes()
        self.write('registry.lock', b'')
        before = snapshot(self.home)

        def refuse(*args, **kwargs):
            raise AssertionError('process or network use')

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(subprocess, 'Popen', refuse))
            stack.enter_context(mock.patch.object(os, 'system', refuse))
            for name in ('fork', 'posix_spawn', 'posix_spawnp'):
                if hasattr(os, name):
                    stack.enter_context(mock.patch.object(os, name, refuse))
            for name in ('socket', 'create_connection', 'getaddrinfo'):
                stack.enter_context(mock.patch.object(socket, name, refuse))
            plan = self.plan(plan_input(agy_model=AGY_MODEL_NEW))
        self.assertEqual([item.action for item in plan.files], ['create', 'update'])
        self.assertEqual(snapshot(self.home), before)

    def test_text_names_environment_variables_only(self):
        self.write_routes()
        plan = self.plan(plan_input(agy_model=AGY_MODEL_NEW),
                         env={'XDG_CONFIG_HOME': str(self.config_dir)})
        self.assertIn('config_dir_from=XDG_CONFIG_HOME', plan.text)
        self.assertEqual(plan.config_dir_from, 'XDG_CONFIG_HOME')
        self.assertNotIn('/', plan.text)
        self.assertNotIn(str(self.config_dir), plan.text)
        for value in (AGY_MODEL_NEW, GW_MODEL, BASE_URL, 'gateway.example'):
            self.assertNotIn(value, plan.text)
        plan = self.plan()
        self.assertIn('config_dir_from=HOME', plan.text)
        self.assertNotIn('/', plan.text)
        self.assertIn('plan_digest=' + plan.plan_digest, plan.text)

    def test_unusable_directory_is_refused(self):
        # The directory rules and codes of the real per-user override resolver.
        self.assertRefused('xdg-config-home-not-absolute',
                           env={'XDG_CONFIG_HOME': 'relative/config'})
        self.assertRefused('xdg-config-home-not-absolute',
                           env={'XDG_CONFIG_HOME': ''})
        self.assertRefused('CONFIG_ENV_INVALID', home='relative-home')
        self.assertRefused('CONFIG_ENV_INVALID', home='')
        self.assertRefused('CONFIG_ENV_INVALID', env=['not', 'a', 'mapping'])
        self.assertRefused(ucp.USER_CONFIG_PLAN_DIR_INVALID,
                           env={'XDG_CONFIG_HOME': '/synthetic\x00config'})

    def test_plan_is_deterministic(self):
        self.write_routes()
        document = plan_input(agy_model=AGY_MODEL_NEW, limits=LIMITS)
        first, second = self.plan(document), self.plan(document)
        self.assertEqual(first, second)


# -- added routes and role models ------------------------------------------------

class NewRoutesAndRolesTest(PlanTestBase):
    def test_new_file_can_add_claude_route(self):
        routes = self.plan(plan_input(claude=claude_input(
            limits={'max_diff_bytes': 4096}))).files[1]
        self.assertEqual((routes.state, routes.action), ('absent', 'create'))
        planned = json.loads(routes.planned_bytes.decode('utf-8'))
        self.assertEqual(set(planned['routes']), {'agy', 'claude'})
        self.assertNotIn('opencode', planned['routes'])
        self.assertNotIn('roles', planned)
        entry = self.load_routes(routes.planned_bytes)['routes']['claude']
        self.assertEqual(entry['executable'], 'claude')
        self.assertEqual(entry['default_model'], CLAUDE_MODEL)
        self.assertEqual(entry['default_effort'], 'high')
        self.assertEqual(entry['denied_dirs'], ['.claude'])
        self.assertEqual(entry['state_dirs'], {'policy': 'private-temp-only'})
        self.assertEqual(entry['max_diff_bytes'], 4096)

    def test_new_file_can_add_opencode_route(self):
        routes = self.plan(plan_input(opencode=opencode_input())).files[1]
        self.assertEqual((routes.state, routes.action), ('absent', 'create'))
        planned = json.loads(routes.planned_bytes.decode('utf-8'))
        self.assertEqual(set(planned['routes']), {'agy', 'opencode'})
        entry = self.load_routes(routes.planned_bytes)['routes']['opencode']
        self.assertEqual(entry, {
            'executable': 'opencode',
            'default_model': OPENCODE_MODEL,
            'default_effort': 'medium',
        })

    def test_new_file_with_all_five_roles_is_accepted(self):
        routes = self.plan(plan_input(roles=roles_input())).files[1]
        self.assertEqual((routes.state, routes.action), ('absent', 'create'))
        planned = json.loads(routes.planned_bytes.decode('utf-8'))
        self.assertEqual(set(planned['roles']), set(ROLE_MODELS))
        config = self.load_routes(routes.planned_bytes)
        self.assertEqual(config['roles'], {
            role: {'default_model': model, 'timeout': ROLE_TIMEOUT}
            for role, model in ROLE_MODELS.items()
        })

    def test_existing_file_updates_one_field_and_keeps_unknown_keys(self):
        document = routes_document()
        document['routes']['claude']['allowed_models'] = ['claude-synthetic-1']
        document['roles'] = {
            role: {'allowed_models': [model]}
            for role, model in ROLE_MODELS.items()
        }
        self.write_routes(document)
        routes = self.plan(plan_input(
            claude=claude_input(default_model=CLAUDE_MODEL_NEW),
            roles={'claude-reviewer': {'default_model': CLAUDE_MODEL_NEW}}))
        routes = routes.files[1]
        self.assertEqual((routes.state, routes.action), ('present', 'update'))
        self.assertEqual(routes.changed_fields,
                         ('roles.claude-reviewer.default_model',
                          'routes.claude.default_model'))
        planned = json.loads(routes.planned_bytes.decode('utf-8'))
        self.assertEqual(planned['remote_test_timeout'], 1800)
        self.assertEqual(
            planned['routes']['gw-agent']['profile']['extra_setting'],
            'kept-value')
        self.assertEqual(planned['routes']['claude']['allowed_models'],
                         ['claude-synthetic-1'])
        self.assertEqual(planned['routes']['claude']['default_effort'], 'high')
        self.assertEqual(planned['routes']['claude']['default_model'],
                         CLAUDE_MODEL_NEW)
        for role, entry in planned['roles'].items():
            expected = {'allowed_models': [ROLE_MODELS[role]]}
            if role == 'claude-reviewer':
                expected['default_model'] = CLAUDE_MODEL_NEW
            self.assertEqual(entry, expected, role)
        self.load_routes(routes.planned_bytes)

    def test_roles_need_all_five_only_when_file_has_none(self):
        too_few = {'claude-reviewer': {'default_model': CLAUDE_MODEL}}
        self.assertRefused(ucp.USER_CONFIG_PLAN_INPUT_INVALID,
                           document=plan_input(roles=too_few))
        self.write_routes()
        self.assertRefused(ucp.USER_CONFIG_PLAN_INPUT_INVALID,
                           document=plan_input(roles=too_few))
        routes = self.plan(plan_input(roles=roles_input(timeout=None))).files[1]
        self.assertEqual((routes.state, routes.action), ('present', 'update'))
        planned = json.loads(routes.planned_bytes.decode('utf-8'))
        self.assertEqual(planned['roles'], {
            role: {'default_model': model}
            for role, model in ROLE_MODELS.items()
        })
        self.load_routes(routes.planned_bytes)

    def test_models_the_loader_refuses_give_no_plan(self):
        cases = (
            ('claude', plan_input(
                claude=claude_input(default_model='Claude-Not-Lower'))),
            ('opencode', plan_input(
                opencode=opencode_input(default_model='not-a-valid-id'))),
            ('role', plan_input(roles={
                **roles_input(),
                'claude-reviewer': {'default_model': 'gpt-synthetic-reviewer'},
            })),
        )
        for name, document in cases:
            with self.subTest(name):
                self.assertRefused('ROUTE_CONFIG_INVALID', document=document)

    def test_unknown_key_in_new_part_is_refused(self):
        documents = []
        claude = plan_input(claude=claude_input())
        claude['developer_routes']['claude']['other'] = 'x'
        documents.append(claude)
        opencode = plan_input(opencode=opencode_input())
        opencode['developer_routes']['opencode']['other'] = 'x'
        documents.append(opencode)
        roles = plan_input(roles={'unknown-role': {'default_model': CLAUDE_MODEL}})
        documents.append(roles)
        role_entry = plan_input(roles=roles_input())
        role_entry['roles']['claude-reviewer']['other'] = 'x'
        documents.append(role_entry)
        for document in documents:
            with self.subTest(document=document):
                self.assertRefused(ucp.USER_CONFIG_PLAN_INPUT_INVALID,
                                   document=document)

    def test_plan_and_apply_with_new_parts_read_back_by_loader(self):
        document = plan_input(claude=claude_input(),
                              opencode=opencode_input(),
                              roles=roles_input())
        plan = self.plan(document)
        result = uca.apply_user_config_plan(
            encode(document), plan.plan_digest, env={}, home=str(self.home))
        self.assertEqual(tuple(item.name for item in result.files),
                         ucp.PLANNED_FILES)
        self.assertEqual(tuple(item.action for item in result.files),
                         ('created', 'created'))
        self.assertEqual((self.config_dir / ucp.ROUTES_FILE).read_bytes(),
                         plan.files[1].planned_bytes)
        with mock.patch.dict(os.environ, {'HOME': str(self.home)},
                             clear=False):
            os.environ.pop('XDG_CONFIG_HOME', None)
            os.environ.pop('XDG_STATE_HOME', None)
            config = load_route_config()
        self.assertEqual(set(config['routes']), {'agy', 'claude', 'opencode'})
        self.assertEqual(config['roles'], {
            role: {'default_model': model, 'timeout': ROLE_TIMEOUT}
            for role, model in ROLE_MODELS.items()
        })
        policy = parse_policy(
            (self.config_dir / ucp.POLICY_FILE).read_bytes())
        self.assertEqual({entry['dispatch']
                          for entry in policy['workers'].values()}, {'PAUSED'})


# -- existing files judged by their real loaders ---------------------------------

class ExistingFileTest(PlanTestBase):
    @contextlib.contextmanager
    def changing_during_read(self, path):
        target = path.stat().st_ino
        real_read = os.read
        state = {'changed': False}

        def racing(fd, size):
            data = real_read(fd, size)
            if not state['changed']:
                try:
                    inode = os.fstat(fd).st_ino
                except OSError:
                    inode = None
                if inode == target:
                    state['changed'] = True
                    info = os.stat(path)
                    os.utime(path, ns=(info.st_atime_ns,
                                       info.st_mtime_ns + 10 ** 9))
            return data

        with mock.patch.object(os, 'read', racing):
            yield
        self.assertTrue(state['changed'])

    def test_policy_link_is_refused(self):
        target = self.outside / 'policy.json'
        target.write_bytes(json.dumps(policy_document()).encode('ascii'))
        (self.config_dir / ucp.POLICY_FILE).symlink_to(target)
        self.assertRefused('WORKER_POLICY_INVALID')

    def test_policy_with_second_link_is_refused(self):
        self.write_policy()
        os.link(self.config_dir / ucp.POLICY_FILE, self.outside / 'second-link')
        self.assertRefused('WORKER_POLICY_INVALID')

    def test_malformed_policy_is_refused(self):
        self.write_policy(raw=b'{"schema_version": 1')
        self.assertRefused('WORKER_POLICY_INVALID')

    def test_policy_for_another_repository_is_refused(self):
        other = policy_template.build_all_paused_policy(
            {'slug': 'example/other', 'dispatch_issue': 3,
             'dispatch_evidence_pr': 4},
            'https://github.com/example/other/issues/3')
        self.write_policy(other)
        self.assertRefused('WORKER_POLICY_INVALID')

    def test_policy_changing_during_read_is_refused(self):
        self.write_policy()
        with self.changing_during_read(self.config_dir / ucp.POLICY_FILE):
            self.assertRefused('WORKER_POLICY_CHANGED', check_unchanged=False)

    @contextlib.contextmanager
    def policy_removed_during_read(self, step):
        """Remove the policy inside the real reader just before ``step``.

        ``step`` is ``first-lstat``, ``open`` or ``final-lstat`` of
        ``worker_dispatch._read_policy_file``; the file exists before the
        reader starts, so this is a disappearance during the read.
        """
        path = self.config_dir / ucp.POLICY_FILE
        real_reader = worker_dispatch._read_policy_file
        real_lstat = Path.lstat
        real_open = os.open
        state = {'inside': False, 'lstats': 0, 'removed': False}

        def remove_once():
            if not state['removed']:
                state['removed'] = True
                os.unlink(path)

        def reader(target):
            state['inside'] = True
            try:
                return real_reader(target)
            finally:
                state['inside'] = False

        def lstat(self_path, *args, **kwargs):
            if state['inside'] and self_path == path:
                state['lstats'] += 1
                if ((step == 'first-lstat' and state['lstats'] == 1) or
                        (step == 'final-lstat' and state['lstats'] == 2)):
                    remove_once()
            return real_lstat(self_path, *args, **kwargs)

        def opener(target, *args, **kwargs):
            if (state['inside'] and step == 'open' and
                    os.fspath(target) == os.fspath(path)):
                remove_once()
            return real_open(target, *args, **kwargs)

        with mock.patch.object(worker_dispatch, '_read_policy_file', reader), \
                mock.patch.object(Path, 'lstat', lstat), \
                mock.patch.object(os, 'open', opener):
            yield
        self.assertTrue(state['removed'])

    def test_policy_removed_during_read_is_refused_not_planned(self):
        # Review F1: a policy present when planning starts and removed at any
        # point inside the real reader is a change during the read, never an
        # absent file with a create plan.
        for step in ('first-lstat', 'open', 'final-lstat'):
            with self.subTest(step=step):
                self.write_policy()
                with self.policy_removed_during_read(step):
                    self.assertRefused('WORKER_POLICY_CHANGED',
                                       check_unchanged=False)
                self.assertFalse((self.config_dir / ucp.POLICY_FILE).exists())

    def test_policy_absent_before_read_is_still_planned_as_create(self):
        reader = mock.Mock(side_effect=AssertionError('reader called'))
        with mock.patch.object(worker_dispatch, '_read_policy_file', reader):
            policy = self.plan().files[0]
        self.assertEqual((policy.state, policy.action), ('absent', 'create'))
        reader.assert_not_called()

    def test_policy_without_read_permission_is_refused(self):
        self.write_policy(mode=0o000)
        self.assertRefused('WORKER_POLICY_INVALID')

    def test_routes_link_is_refused(self):
        target = self.outside / 'routes.json'
        target.write_bytes(json.dumps(routes_document()).encode('ascii'))
        target.chmod(0o600)
        (self.config_dir / ucp.ROUTES_FILE).symlink_to(target)
        self.assertRefused('USER_OVERRIDE_INVALID')

    def test_routes_without_read_permission_are_refused(self):
        self.write_routes(mode=0o000)
        self.assertRefused('USER_OVERRIDE_INVALID')

    def test_malformed_routes_are_refused(self):
        self.write_routes(raw=b'{"schema_version": 1')
        self.assertRefused('ROUTE_CONFIG_INVALID')

    def test_routes_changing_during_read_are_refused(self):
        self.write_routes()
        with self.changing_during_read(self.config_dir / ucp.ROUTES_FILE):
            self.assertRefused('USER_OVERRIDE_INVALID', check_unchanged=False)

    def test_routes_removed_after_the_resolver_check_are_refused(self):
        # The resolver names the file; the bytes are read again with the same
        # reader.  A file gone by then changed during the read: never absent.
        path = self.config_dir / ucp.ROUTES_FILE
        self.write_routes()
        real_check = config_override._check_user_override
        calls = []

        def check_then_remove(*args, **kwargs):
            found = real_check(*args, **kwargs)
            calls.append(found)
            os.unlink(path)
            return found

        with mock.patch.object(config_override, '_check_user_override',
                               check_then_remove):
            self.assertRefused('USER_OVERRIDE_INVALID', check_unchanged=False)
        self.assertEqual(calls, [path])

    # -- the same rules as the real per-user override resolver (review v3) --

    def make_shipped_default(self):
        shipped = self.outside / 'shipped'
        shipped.mkdir(exist_ok=True)
        (shipped / ucp.ROUTES_FILE).write_bytes(
            json.dumps(routes_document()).encode('ascii'))
        return shipped

    def resolver_verdict(self, shipped):
        """What the route loader's real per-user resolution does with the file."""
        try:
            path, source = config_override.resolve_config_resource(
                {}, self.home, ucp.ROUTES_FILE, (shipped,))
        except ConfigOverrideError as error:
            return ('refused', error.code)
        if source == config_override.SHIPPED_DEFAULT:
            return ('absent', None)
        try:
            load_route_config(str(path))
        except RouteError as error:
            return ('refused', error.code)
        return ('present', None)

    def plan_verdict(self):
        before = snapshot(self.home)
        try:
            routes = self.plan().files[1]
        except ucp.UserConfigPlanError as error:
            verdict = ('refused', error.code)
        except (ConfigOverrideError, RouteError) as error:
            verdict = ('refused', error.code)
        else:
            verdict = (routes.state, None)
        self.assertEqual(snapshot(self.home), before)
        return verdict

    def test_routes_are_judged_exactly_as_the_real_resolver_judges_them(self):
        """Never stricter and never looser than the per-user override resolver."""
        limit = resource_locator.MAX_RESOURCE_BYTES
        compact = json.dumps(routes_document()).encode('ascii')
        at_limit = compact[:-1] + b' ' * (limit - len(compact)) + b'}'
        over_limit = compact[:-1] + b' ' * (limit - len(compact) + 1) + b'}'
        self.assertEqual((len(at_limit), len(over_limit)), (limit, limit + 1))
        path = self.config_dir / ucp.ROUTES_FILE

        def regular(mode=0o600, raw=compact, dir_mode=0o700, parent_mode=0o755):
            def prepare():
                self.write_routes(raw=raw, mode=mode)
                self.config_dir.chmod(dir_mode)
                self.config_dir.parent.chmod(parent_mode)
            return prepare

        def second_link():
            self.write_routes(raw=compact)
            os.link(path, self.outside / 'second-link-{}'.format(id(path)))

        def file_link():
            target = self.outside / 'routes-target.json'
            target.write_bytes(compact)
            target.chmod(0o600)
            path.symlink_to(target)

        def directory_link():
            real = self.outside / 'real-config'
            real.mkdir(mode=0o700)
            (real / ucp.ROUTES_FILE).write_bytes(compact)
            shutil.rmtree(self.config_dir)
            self.config_dir.symlink_to(real)

        def fifo():
            os.mkfifo(path, 0o600)

        def directory_entry():
            path.mkdir(mode=0o700)

        def absent_directory():
            shutil.rmtree(self.config_dir)

        variants = (
            ('private', regular(), ('present', None)),
            ('group-world-writable-file', regular(mode=0o666), ('present', None)),
            ('readable-directory', regular(dir_mode=0o755), ('present', None)),
            ('writable-ancestor', regular(parent_mode=0o775), ('present', None)),
            ('second-hard-link', second_link, ('present', None)),
            ('exactly-at-limit', regular(raw=at_limit), ('present', None)),
            ('over-limit', regular(raw=over_limit),
             ('refused', 'USER_OVERRIDE_INVALID')),
            ('no-read-permission', regular(mode=0o000),
             ('refused', 'USER_OVERRIDE_INVALID')),
            ('file-symlink', file_link, ('refused', 'USER_OVERRIDE_INVALID')),
            ('directory-symlink', directory_link,
             ('refused', 'USER_OVERRIDE_INVALID')),
            ('fifo', fifo, ('refused', 'USER_OVERRIDE_INVALID')),
            ('directory-entry', directory_entry,
             ('refused', 'USER_OVERRIDE_INVALID')),
            ('loader-refuses', regular(raw=b'{"schema_version": 1}'),
             ('refused', 'ROUTE_CONFIG_INVALID')),
            ('absent-file', lambda: None, ('absent', None)),
            ('absent-directory', absent_directory, ('absent', None)),
        )
        shipped = self.make_shipped_default()
        for name, prepare, expected in variants:
            with self.subTest(name):
                if os.path.islink(self.config_dir):
                    self.config_dir.unlink()
                    self.make_config_dir()
                else:
                    self.make_config_dir()
                    self.reset_config_dir()
                prepare()
                resolver = self.resolver_verdict(shipped)
                self.assertEqual(resolver, expected)
                self.assertEqual(self.plan_verdict(), resolver)

    def test_routes_plan_follows_the_route_loader(self):
        """A file the loader accepts gets a plan; one it refuses gets its code."""
        unknown_key = routes_document()
        unknown_key['unknown_setting'] = 1
        variants = (
            ('minimal', {'schema_version': 1, 'routes': {'agy': agy_entry()}}, True),
            ('full', routes_document(), True),
            ('limits', {'schema_version': 1,
                        'routes': {'agy': agy_entry(**LIMITS)}}, True),
            ('unknown-top-level-key', unknown_key, False),
            ('bad-model', {'schema_version': 1, 'routes': {
                'agy': agy_entry(default_model='Not Valid')}}, False),
            ('agy-missing', {'schema_version': 1, 'routes': {}}, False),
            ('timeout-without-pair', {'schema_version': 1, 'routes': {
                'agy': agy_entry(default_timeout=600)}}, False),
            ('boolean-limit', {'schema_version': 1, 'routes': {
                'agy': agy_entry(max_diff_bytes=True)}}, False),
        )
        for name, document, expected in variants:
            with self.subTest(name):
                self.reset_config_dir()
                raw = self.write_routes(document)
                try:
                    self.load_routes(raw)
                    accepted = True
                except RouteError:
                    accepted = False
                self.assertEqual(accepted, expected)
                if accepted:
                    routes = self.plan().files[1]
                    self.assertEqual(routes.state, 'present')
                else:
                    self.assertRefused('ROUTE_CONFIG_INVALID')

    def test_policy_plan_follows_the_policy_loader(self):
        """A policy the real reader and parser accept is kept; else refused."""
        allowed = policy_document()
        allowed['workers']['claude-developer']['dispatch'] = 'ALLOWED'
        missing = policy_document()
        del missing['workers']['agy']
        bad_date = policy_document()
        bad_date['workers']['agy']['decided_at'] = '2026-02-30'
        unknown = policy_document()
        unknown['note'] = 'x'
        variants = (
            ('template', policy_document(), 0o600, True),
            ('allowed-entry', allowed, 0o600, True),
            # The policy reader checks no mode bits; a file it accepts is kept.
            ('group-writable', policy_document(), 0o664, True),
            ('missing-worker', missing, 0o600, False),
            ('bad-date', bad_date, 0o600, False),
            ('unknown-key', unknown, 0o600, False),
        )
        for name, document, mode, expected in variants:
            with self.subTest(name):
                self.reset_config_dir()
                raw = self.write_policy(document, mode=mode)
                try:
                    parse_policy(worker_dispatch._read_policy_file(
                        self.config_dir / ucp.POLICY_FILE))
                    accepted = True
                except (OSError, ValueError, RuntimeError):
                    accepted = False
                self.assertEqual(accepted, expected)
                if accepted:
                    policy = self.plan().files[0]
                    self.assertEqual(policy.action, 'keep')
                    self.assertEqual(policy.planned_bytes, raw)
                else:
                    self.assertRefused('WORKER_POLICY_INVALID')


# -- input boundary ----------------------------------------------------------------

def table_rows():
    rows = []
    for path, field in declared_paths(ucp.INPUT_DECLARATION):
        if field.required:
            rows.append(('missing', path, _DELETE))
        if field.kind != ucp.NULLABLE_STRING:
            rows.append(('null', path, None))
        rows.append(('wrong-type', path, WRONG_TYPE[field.kind]))
        if field.kind == ucp.INTEGER:
            rows.append(('boolean', path, True))
    for path in object_paths(ucp.INPUT_DECLARATION):
        rows.append(('undeclared', path + ('undeclared_key',), 'x'))
    return rows


class InputTableTest(PlanTestBase):
    def setUp(self):
        super().setUp()
        # Existing files make any write visible in the snapshot.
        self.write_policy()
        self.write_routes()

    def test_full_input_holds_every_declared_key_and_is_valid(self):
        document = full_input()
        for path, _field in declared_paths(ucp.INPUT_DECLARATION):
            self.assertTrue(has_path(document, path), path)
        self.assertEqual(ucp._validate_input(encode(document)), document)
        self.plan(document)

    def test_every_declared_object_is_closed(self):
        for path in object_paths(ucp.INPUT_DECLARATION):
            field = ucp.INPUT_DECLARATION
            for name in path:
                field = field.fields[name]
            self.assertTrue(field.fields, path)

    def test_table_generated_from_the_declaration(self):
        rows = table_rows()
        self.assertGreater(len(rows), 40)
        for kind, path, value in rows:
            with self.subTest(kind=kind, path='.'.join(path)):
                document = mutate(full_input(), path, value)
                self.assertRefused(ucp.USER_CONFIG_PLAN_INPUT_INVALID,
                                   raw=encode(document))

    def test_bounds_and_strict_json(self):
        too_deep = full_input()
        too_deep['developer_routes']['gw-agent']['profile']['data_class_map'][
            'SYNTHETIC'] = {'a': {}}
        raw = encode(full_input())
        too_large = raw[:-1] + b' ' * (ucp.MAX_INPUT_BYTES - len(raw) + 1) + b'}'
        self.assertEqual(len(too_large), ucp.MAX_INPUT_BYTES + 1)
        rows = (
            ('too-deep', encode(too_deep), ucp.USER_CONFIG_PLAN_INPUT_TOO_DEEP),
            ('too-deep-array', b'[' * 50 + b']' * 50,
             ucp.USER_CONFIG_PLAN_INPUT_TOO_DEEP),
            ('too-large', too_large, ucp.USER_CONFIG_PLAN_INPUT_TOO_LARGE),
            ('not-json', b'{"schema_version": 1,', ucp.USER_CONFIG_PLAN_INPUT_NOT_JSON),
            ('empty', b'', ucp.USER_CONFIG_PLAN_INPUT_NOT_JSON),
            ('not-utf-8', b'\xff\xfe', ucp.USER_CONFIG_PLAN_INPUT_NOT_JSON),
            ('byte-order-mark', b'\xef\xbb\xbf' + raw,
             ucp.USER_CONFIG_PLAN_INPUT_NOT_JSON),
            ('duplicate-key', b'{"schema_version": 1, "schema_version": 1}',
             ucp.USER_CONFIG_PLAN_INPUT_NOT_JSON),
            ('non-finite', b'{"schema_version": NaN}',
             ucp.USER_CONFIG_PLAN_INPUT_NOT_JSON),
            ('not-an-object', b'[]', ucp.USER_CONFIG_PLAN_INPUT_INVALID),
            ('float-for-int', raw.replace(b'"dispatch_issue": 7',
                                          b'"dispatch_issue": 7.0'),
             ucp.USER_CONFIG_PLAN_INPUT_INVALID),
            ('schema-version', raw.replace(b'"schema_version": 1',
                                           b'"schema_version": 2'),
             ucp.USER_CONFIG_PLAN_INPUT_INVALID),
        )
        for name, data, code in rows:
            with self.subTest(name):
                self.assertNotEqual(data, raw)
                self.assertRefused(code, raw=data)
        before = snapshot(self.home)
        with self.assertRaises(ucp.UserConfigPlanError) as caught:
            ucp.build_user_config_plan(raw.decode('utf-8'), env={},
                                       home=str(self.home))
        self.assertEqual(caught.exception.code, ucp.USER_CONFIG_PLAN_INPUT_INVALID)
        self.assertEqual(snapshot(self.home), before)

    def test_deepest_declared_input_is_within_the_bound(self):
        self.assertTrue(ucp._depth_within(encode(full_input()).decode('utf-8'),
                                          ucp.MAX_INPUT_DEPTH))
        self.assertFalse(ucp._depth_within(encode(full_input()).decode('utf-8'),
                                           ucp.MAX_INPUT_DEPTH - 1))


# -- declarations match the modules that define the keys ------------------------

def _constant(node):
    if isinstance(node, getattr(ast, 'Index', ())):
        node = node.value
    if isinstance(node, ast.Constant) and type(node.value) is str:
        return node.value
    return None


def _is_profile(node):
    return ((isinstance(node, ast.Name) and node.id == 'profile') or
            (isinstance(node, ast.Subscript) and _constant(node.slice) == 'profile'))


def _profile_keys(root):
    keys = set()
    for node in ast.walk(root):
        key = None
        if isinstance(node, ast.Subscript) and _is_profile(node.value):
            key = _constant(node.slice)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and
              node.func.attr == 'get' and _is_profile(node.func.value) and node.args):
            key = _constant(node.args[0])
        elif (isinstance(node, ast.Compare) and len(node.ops) == 1 and
              isinstance(node.ops[0], (ast.In, ast.NotIn)) and
              _is_profile(node.comparators[0])):
            key = _constant(node.left)
        if key is not None:
            keys.add(key)
    return keys


def profile_keys_read():
    """The profile keys GwAgentRoute.__init__ and the route loader read."""
    tree = ast.parse(Path(gw_agent.__file__).read_text(encoding='utf-8'))
    route = next(node for node in tree.body
                 if isinstance(node, ast.ClassDef) and node.name == 'GwAgentRoute')
    init = next(node for node in route.body
                if isinstance(node, ast.FunctionDef) and node.name == '__init__')
    loader = ast.parse(Path(developer_routes.__file__).read_text(encoding='utf-8'))
    return _profile_keys(init) | _profile_keys(loader)


class DeclarationTest(PlanTestBase):
    def test_route_limit_keys_match_the_route_module(self):
        self.assertEqual(set(ucp.ROUTE_LIMITS_DECLARATION), set(ROUTE_LIMIT_KEYS))
        for name, field in ucp.ROUTE_LIMITS_DECLARATION.items():
            self.assertEqual((field.kind, field.required), (ucp.INTEGER, False), name)

    def test_route_limit_types_match_the_route_loader(self):
        document = {'schema_version': 1, 'routes': {'agy': agy_entry(**LIMITS)}}
        self.load_routes(json.dumps(document).encode('ascii'))
        for name in ucp.ROUTE_LIMITS_DECLARATION:
            for wrong in (WRONG_TYPE[ucp.INTEGER], True, None):
                with self.subTest(name=name, value=wrong):
                    changed = copy.deepcopy(document)
                    changed['routes']['agy'][name] = wrong
                    with self.assertRaises(RouteError):
                        self.load_routes(json.dumps(changed).encode('ascii'))

    def test_profile_keys_match_the_gw_agent_route(self):
        self.assertEqual(set(ucp.GW_AGENT_PROFILE_DECLARATION), profile_keys_read())
        self.assertEqual(
            set(ucp.GW_AGENT_PROFILE_DECLARATION['data_class_map'].fields),
            set(gw_agent._GATEWAY_DATA_CLASS))

    def route_config(self, profile):
        package = self.outside / 'gateway'
        (package / 'api_agent_gateway').mkdir(parents=True, exist_ok=True)
        package.chmod(0o755)
        (package / 'api_agent_gateway').chmod(0o755)
        return {'package_path': str(package), 'profile': profile,
                'profile_name': 'synthetic',
                'authorization_ref': 'synthetic authorization',
                'default_model': GW_MODEL, 'allowed_data_classes': ['SYNTHETIC']}

    def test_profile_types_match_the_gw_agent_route(self):
        valid = gw_profile(data_class_map=dict(DATA_CLASS_MAP))
        gw_agent.GwAgentRoute(self.route_config(valid))
        for name, field in ucp.GW_AGENT_PROFILE_DECLARATION.items():
            wrong_values = [WRONG_TYPE[field.kind]]
            if field.kind == ucp.INTEGER:
                wrong_values.append(True)
            if field.kind != ucp.NULLABLE_STRING:
                wrong_values.append(None)
            for wrong in wrong_values:
                with self.subTest(name=name, value=wrong):
                    profile = copy.deepcopy(valid)
                    profile[name] = wrong
                    with self.assertRaises(RouteError):
                        gw_agent.GwAgentRoute(self.route_config(profile))
            with self.subTest(name=name, missing=True):
                profile = copy.deepcopy(valid)
                del profile[name]
                if field.required:
                    with self.assertRaises(RouteError):
                        gw_agent.GwAgentRoute(self.route_config(profile))
                else:
                    gw_agent.GwAgentRoute(self.route_config(profile))


# -- exit boundary ---------------------------------------------------------------------

def entry_calls():
    """Return ``(calls, constructions)`` named in the public entry's source.

    ``constructions`` are the calls that build the refusal being raised;
    every other call, in the body and in the handlers, is in ``calls``.
    """
    tree = ast.parse(inspect.getsource(ucp.build_user_config_plan))
    function = tree.body[0]
    raised = {id(node.exc) for node in ast.walk(function)
              if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)}
    calls, constructions, handler_calls = set(), set(), set()
    for node in ast.walk(function):
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                raise AssertionError('entry call is not a plain name')
            (constructions if id(node) in raised else calls).add(node.func.id)
        if isinstance(node, ast.ExceptHandler):
            for inner in ast.walk(node):
                if isinstance(inner, ast.Call) and id(inner) not in raised:
                    handler_calls.add(inner.func.id)
    return calls, constructions, handler_calls


class ExitBoundaryTest(PlanTestBase):
    ERRORS = (
        lambda: RuntimeError('unexpected'),
        lambda: KeyError('unexpected'),
        lambda: OSError('unexpected'),
        lambda: ucp.UserConfigPlanError('NOT_A_KNOWN_CODE'),
        lambda: ConfigOverrideError('NOT_A_KNOWN_CODE'),
        lambda: RouteError('NOT_A_KNOWN_CODE'),
        # Not a known type, even with a code the closed set holds.
        lambda: UserConfigDirError('xdg-config-home-not-absolute'),
        lambda: resource_locator.ResourceLocatorError('USER_OVERRIDE_INVALID'),
    )

    def run_entry(self, raw):
        try:
            ucp.build_user_config_plan(raw, env={}, home=str(self.home))
        except Exception as error:  # the result under test
            return error
        return None

    def test_every_direct_call_gets_both_injections(self):
        calls, _constructions, handler_calls = entry_calls()
        self.assertIn('_validate_input', calls)
        self.assertIn('_build_plan', calls)
        self.assertTrue(handler_calls)
        self.assertLessEqual(handler_calls, calls)
        valid, invalid = encode(plan_input()), b'not json'
        injected_calls = set()
        for name in sorted(calls):
            self.assertTrue(callable(getattr(ucp, name)), name)
            for make_error in self.ERRORS:
                with self.subTest(call=name, error=type(make_error()).__name__):
                    invoked = []

                    def injected(*args, **kwargs):
                        invoked.append(name)
                        raise make_error()

                    with mock.patch.object(ucp, name, injected):
                        result = self.run_entry(valid)
                        if not invoked:
                            # A handler call runs only when the body raises.
                            result = self.run_entry(invalid)
                    self.assertTrue(invoked, name)
                    self.assertIsInstance(result, ucp.UserConfigPlanError)
                    self.assertEqual(result.code, ucp.USER_CONFIG_PLAN_FAILED)
                    injected_calls.add(name)
        self.assertEqual(injected_calls, calls)

    def test_only_the_refusal_construction_is_excluded(self):
        _calls, constructions, _handler_calls = entry_calls()
        self.assertEqual(constructions, {'UserConfigPlanError'})
        function = ast.parse(inspect.getsource(ucp.build_user_config_plan)).body[0]
        raises = [node for node in ast.walk(function)
                  if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)]
        self.assertEqual(len(raises), 1)
        argument = raises[0].exc.args[0]
        self.assertIsInstance(argument, ast.Name)
        self.assertEqual(argument.id, 'USER_CONFIG_PLAN_FAILED')

    def test_known_code_leaves_unchanged(self):
        for error in (ConfigOverrideError('USER_OVERRIDE_INVALID'),
                      ConfigOverrideError('CONFIG_ENV_INVALID'),
                      RouteError('ROUTE_CONFIG_INVALID'),
                      ucp.UserConfigPlanError(ucp.USER_CONFIG_PLAN_ROUTE_ABSENT)):
            with self.subTest(code=error.code):
                def injected(*args, **kwargs):
                    raise error

                with mock.patch.object(ucp, '_build_plan', injected):
                    self.assertIs(self.run_entry(encode(plan_input())), error)

    def test_closed_set_holds_own_and_called_codes(self):
        self.assertEqual(ucp.PASSTHROUGH_CODES, ucp.OWN_CODES | ucp.CALLED_CODES)
        self.assertIn(ucp.USER_CONFIG_PLAN_FAILED, ucp.PASSTHROUGH_CODES)


# -- digest ----------------------------------------------------------------------------

class DigestTest(PlanTestBase):
    BASE = ('user config plan', 1, 'a' * 64, 'b' * 64,
            (('worker-dispatch.json', None, 'c' * 64),
             ('developer-routes.json', 'd' * 64, 'e' * 64)))

    def digest(self, command=None, version=None, input_sha256=None,
               identity=None, files=None):
        base = self.BASE
        return ucp._plan_digest(
            base[0] if command is None else command,
            base[1] if version is None else version,
            base[2] if input_sha256 is None else input_sha256,
            base[3] if identity is None else identity,
            base[4] if files is None else files)

    def changed_file(self, index, position, value):
        files = [list(item) for item in self.BASE[4]]
        files[index][position] = value
        return tuple(tuple(item) for item in files)

    def test_digest_is_over_hashes_and_names_only(self):
        self.write_routes()
        raw = encode(plan_input(agy_model=AGY_MODEL_NEW))
        plan = self.plan(raw=raw)
        payload = {
            'command': ucp.COMMAND,
            'format_version': ucp.PLAN_FORMAT_VERSION,
            'input_sha256': hashlib.sha256(raw).hexdigest(),
            'config_dir_identity': hashlib.sha256(
                os.fsencode(str(self.config_dir))).hexdigest(),
            'files': [{'name': item.name, 'current_sha256': item.current_sha256,
                       'planned_sha256': item.planned_sha256}
                      for item in plan.files],
        }
        encoded = json.dumps(payload, sort_keys=True,
                             separators=(',', ':')).encode('ascii')
        self.assertEqual(plan.plan_digest, hashlib.sha256(encoded).hexdigest())
        self.assertIsNone(payload['files'][0]['current_sha256'])

    def test_command_name_changes_the_digest(self):
        self.assertNotEqual(self.digest(), self.digest(command='other command'))
        first = self.plan().plan_digest
        with mock.patch.object(ucp, 'COMMAND', 'other command'):
            self.assertNotEqual(self.plan().plan_digest, first)

    def test_format_version_changes_the_digest(self):
        self.assertNotEqual(self.digest(), self.digest(version=2))
        first = self.plan().plan_digest
        with mock.patch.object(ucp, 'PLAN_FORMAT_VERSION', 2):
            self.assertNotEqual(self.plan().plan_digest, first)

    def test_directory_identity_changes_the_digest(self):
        self.assertNotEqual(self.digest(), self.digest(identity='f' * 64))
        other = self.home / 'other-config'
        other.mkdir()
        other.chmod(0o700)
        first = self.plan(env={'XDG_CONFIG_HOME': str(self.config_dir)})
        second = self.plan(env={'XDG_CONFIG_HOME': str(other)})
        self.assertEqual([item.planned_bytes for item in first.files],
                         [item.planned_bytes for item in second.files])
        self.assertNotEqual(first.plan_digest, second.plan_digest)

    def test_input_bytes_change_the_digest(self):
        self.assertNotEqual(self.digest(), self.digest(input_sha256='f' * 64))
        document = plan_input()
        first = self.plan(raw=json.dumps(document).encode('utf-8'))
        second = self.plan(raw=json.dumps(document, indent=1).encode('utf-8'))
        self.assertEqual(first.files, second.files)
        self.assertNotEqual(first.plan_digest, second.plan_digest)

    def test_file_name_changes_the_digest(self):
        for index in (0, 1):
            with self.subTest(index=index):
                self.assertNotEqual(
                    self.digest(),
                    self.digest(files=self.changed_file(index, 0, 'other.json')))

    def test_file_current_bytes_change_the_digest(self):
        for index, value in ((0, 'f' * 64), (1, None), (1, 'f' * 64)):
            with self.subTest(index=index, value=value):
                self.assertNotEqual(
                    self.digest(),
                    self.digest(files=self.changed_file(index, 1, value)))
        document = policy_document()
        self.write_policy(raw=json.dumps(document, indent=4).encode('ascii'))
        first = self.plan()
        self.write_policy(raw=json.dumps(document, indent=2).encode('ascii'))
        second = self.plan()
        self.assertNotEqual(first.files[0].current_sha256,
                            second.files[0].current_sha256)
        self.assertNotEqual(first.plan_digest, second.plan_digest)

    def test_file_planned_bytes_change_the_digest(self):
        for index in (0, 1):
            with self.subTest(index=index):
                self.assertNotEqual(
                    self.digest(),
                    self.digest(files=self.changed_file(index, 2, 'f' * 64)))
        self.write_routes()
        first = self.plan(plan_input(agy_model=AGY_MODEL_NEW))
        second = self.plan(plan_input(agy_model='gemini-synthetic-third'))
        self.assertEqual(first.files[1].current_sha256,
                         second.files[1].current_sha256)
        self.assertNotEqual(first.plan_digest, second.plan_digest)


if __name__ == '__main__':
    unittest.main()
