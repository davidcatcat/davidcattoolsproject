"""Tests for #3915: the sandbox keeps the CLI's own behaviour files read-only.

Under the host-side sandbox plan (#3897) the account's CLI config directory is
writable as a whole, but each behaviour path in it (the settings files,
CLAUDE.md, and the hooks, commands, agents and skills directories with
everything under them) is a read-only mount laid over that writable bind. An
absent behaviour path gets a neutral placeholder first, so creating it is
refused too. A behaviour path that cannot be protected ends the run with the
existing sandbox refusal before the CLI starts.

The host script runs locally here with a recording stand-in sandbox tool (it
skips the sandbox options and runs the command after "--"), so the built plan
is pinned exactly. One test uses the real tool when the host has a working
one and checks that create, modify, replace, rename, symlink and delete
attempts on behaviour paths fail while runtime-state writes succeed.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

import test_remote_launch_state_3897 as sbx
from llmtool import remote_run_process as rrp
from llmtool.developer_routes.base import RouteError

EXPECTED_BEHAVIOUR_PATHS = (
    ('settings.json', 'settings'),
    ('settings.local.json', 'settings'),
    ('CLAUDE.md', 'file'),
    ('hooks', 'dir'),
    ('commands', 'dir'),
    ('agents', 'dir'),
    ('skills', 'dir'),
)
FILE_KINDS = ('settings', 'file')
PLACEHOLDER_BYTES = {'settings': b'{}\n', 'file': b''}


def _make_recording_tool(directory: Path, log_path: Path, *, fail_under: str | None = None) -> Path:
    """A stand-in sandbox tool that records its argv and every read-only bind source.

    For each ``--ro-bind`` source it records the type and content (files) or
    entry names (directories) at call time. ``fail_under``: exit 1, as a sandbox
    setup failure would, when any read-only bind destination lies under it.
    """
    lines = [
        'import json, os, sys',
        '_a = sys.argv[1:]',
        '_sources = {}',
        '_dests = []',
        '_i = 0',
        'while _i < len(_a) and _a[_i] != "--":',
        '    if _a[_i] in ("--ro-bind", "--ro-bind-try", "--bind", "--bind-try"):',
        '        if _a[_i] == "--ro-bind":',
        '            _s = _a[_i + 1]',
        '            _dests.append(_a[_i + 2])',
        '            if os.path.islink(_s):',
        '                _sources[_s] = ["link", None]',
        '            elif os.path.isdir(_s):',
        '                _sources[_s] = ["dir", sorted(os.listdir(_s))]',
        '            elif os.path.isfile(_s):',
        '                _sources[_s] = ["file", open(_s, "rb").read().decode("latin-1")]',
        '            else:',
        '                _sources[_s] = ["missing", None]',
        '        _i += 3',
        '    elif _a[_i] in ("--proc", "--dev", "--tmpfs", "--chdir"):',
        '        _i += 2',
        '    else:',
        '        _i += 1',
        f'with open({str(log_path)!r}, "a", encoding="utf-8") as fh:',
        '    fh.write(json.dumps({"argv": sys.argv, "sources": _sources}) + "\\n")',
    ]
    if fail_under is not None:
        lines.append(
            f'if any(d == {fail_under!r} or d.startswith({fail_under!r} + "/") for d in _dests):\n'
            '    sys.exit(1)'
        )
    tool = directory / 'bwrap'
    tool.write_text(f'#!{sys.executable} -IS\n' + '\n'.join(lines) + '\n' + sbx._STANDIN_SANDBOX_TAIL,
                    encoding='utf-8')
    tool.chmod(0o755)
    return tool


def _populate(config_dir: Path, names=None) -> dict[str, bytes]:
    """Create behaviour paths with known content; return file content by relative path."""
    written = {}
    for name, kind in EXPECTED_BEHAVIOUR_PATHS:
        if names is not None and name not in names:
            continue
        path = config_dir / name
        if kind in FILE_KINDS:
            data = b'{"llmtool_test_marker": 1}\n' if kind == 'settings' else b'# behaviour notes\n'
            path.write_bytes(data)
            written[name] = data
        else:
            path.mkdir()
            data = f'# {name} entry\n'.encode('ascii')
            (path / 'entry.md').write_bytes(data)
            written[f'{name}/entry.md'] = data
    return written


class _PlanTestBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.remote_dir = self.tmp / 'host_base' / 'llmtool-run-dir.0123' / 'files'
        self.remote_dir.mkdir(parents=True)
        self.config_dir = self.tmp / 'accounts' / 'acct-alpha'
        self.config_dir.mkdir(parents=True)
        self.marker = self.tmp / 'cli_ran.json'
        self.cli = sbx._make_cli(self.tmp / 'install', 'claude', self.marker)
        self.log = self.tmp / 'sandbox_calls.jsonl'
        tools = self.tmp / 'tools'
        tools.mkdir()
        self.tool = _make_recording_tool(tools, self.log)

    def _runner(self, **overrides):
        kwargs = {
            'host': 'host.example',
            'user': 'runner',
            'remote_executable': str(self.cli),
            'remote_dir': str(self.remote_dir),
            'expected_executable': '/local/claude',
            'config_dir': str(self.config_dir),
            'sandbox_executable': str(self.tool),
            'transport': sbx._run_host_script_locally,
        }
        kwargs.update(overrides)
        return rrp.build_remote_runner(**kwargs)

    def _launch(self, **overrides):
        """Run once; check the launch; return (probe call, run call) from the log."""
        self.log.unlink(missing_ok=True)
        self.marker.unlink(missing_ok=True)
        runner = self._runner(**overrides)
        code, out, _err = runner(['/local/claude'], '/local/d6', {}, 30)
        self.assertEqual((code, out), (0, b'ok\n'))
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)
        calls = sbx._read_log(self.log)
        self.assertEqual(len(calls), 2)
        return calls[0], calls[1]

    def _assert_refused(self, code=rrp.REMOTE_SANDBOX_REFUSED, **overrides):
        self.log.unlink(missing_ok=True)
        self.marker.unlink(missing_ok=True)
        runner = self._runner(**overrides)
        with self.assertRaises(RouteError) as ctx:
            runner(['/local/claude'], '/local/d6', {}, 30)
        self.assertEqual(ctx.exception.code, code)
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
        self.assertFalse(self.marker.exists())

    def _assert_protected(self, call, cfg_real: str, *, staged: bool = False):
        """Each behaviour path is a read-only mount over the writable config bind, nothing reopens it."""
        options, binds, _command = sbx._split_sandbox_argv(call['argv'])
        cfg_bind = ('--bind-try', cfg_real, cfg_real)
        self.assertIn(cfg_bind, binds)
        cfg_index = binds.index(cfg_bind)
        for name, kind in EXPECTED_BEHAVIOUR_PATHS:
            dest = os.path.join(cfg_real, name)
            matching = [i for i, (_opt, _src, d) in enumerate(binds) if d == dest]
            self.assertEqual(len(matching), 1, f'{name}: {binds}')
            opt, src, _dest = binds[matching[0]]
            # A strict read-only bind (a failing mount fails the sandbox setup),
            # laid after the writable config bind.
            self.assertEqual(opt, '--ro-bind', name)
            self.assertGreater(matching[0], cfg_index, name)
            if staged:
                self.assertFalse(sbx._within(src, cfg_real), name)
                self.assertEqual(os.path.basename(src), kind, name)
            else:
                self.assertEqual(src, dest, name)
            # No later writable bind reopens any part of the protected path.
            for later_opt, later_src, later_dest in binds[matching[0] + 1:]:
                if later_opt in ('--bind', '--bind-try'):
                    self.assertFalse(sbx._within(later_dest, dest) or sbx._within(dest, later_dest),
                                     f'{name} reopened by {later_dest}')
        return options, binds


class BehaviourPathConstantTests(unittest.TestCase):
    def test_named_behaviour_paths_and_host_script_carry_them(self):
        self.assertEqual(rrp.SANDBOX_CONFIG_BEHAVIOUR_PATHS, EXPECTED_BEHAVIOUR_PATHS)
        template = rrp._REMOTE_SCRIPT_TEMPLATE
        self.assertIn('SANDBOX_CONFIG_BEHAVIOUR_PATHS = ' + repr(EXPECTED_BEHAVIOUR_PATHS), template)
        self.assertNotIn('__SANDBOX_CONFIG_BEHAVIOUR_PATHS_LITERAL__', template)


class ExistingBehaviourPathTests(_PlanTestBase):
    """Behaviour paths present at launch are each a read-only mount; their content is kept."""

    def test_each_existing_behaviour_path_is_read_only(self):
        written = _populate(self.config_dir)
        probe, run = self._launch()
        cfg_real = os.path.realpath(self.config_dir)
        for call in (probe, run):
            self._assert_protected(call, cfg_real)
        for rel, data in written.items():
            with self.subTest(path=rel):
                self.assertEqual((self.config_dir / rel).read_bytes(), data)

    def test_each_existing_path_alone_is_protected(self):
        # Each behaviour path present on its own (the others absent at launch).
        for index, (name, _kind) in enumerate(EXPECTED_BEHAVIOUR_PATHS):
            with self.subTest(path=name):
                cfg = self.tmp / 'accounts' / f'acct-one-{index}'
                cfg.mkdir()
                _populate(cfg, names={name})
                _probe, run = self._launch(config_dir=str(cfg))
                self._assert_protected(run, os.path.realpath(cfg))

    def test_symlink_into_another_protected_path_or_system_path_is_allowed(self):
        # The absolute target uses the resolved config path: an unresolved
        # temporary path can pass through a host alias (macOS /var ->
        # /private/var) that the host script rightly refuses as a step it
        # cannot check.
        _populate(self.config_dir)
        cfg_real = os.path.realpath(self.config_dir)
        os.symlink(os.path.join(cfg_real, 'agents'), os.path.join(cfg_real, 'skills', 'shared-agents'))
        os.symlink('/usr/bin', os.path.join(cfg_real, 'hooks', 'system-bin'))
        _probe, run = self._launch()
        self._assert_protected(run, cfg_real)

    def test_link_chain_through_protected_and_system_steps_only_is_allowed(self):
        # Every step of these resolutions is a protected path, a read-only
        # system path or a directory that only holds such a mount.
        _populate(self.config_dir)
        cfg_real = os.path.realpath(self.config_dir)
        hooks = os.path.join(cfg_real, 'hooks')
        os.symlink('/usr/bin', os.path.join(hooks, 'system-bin'))
        os.symlink('system-bin', os.path.join(hooks, 'nested-bin'))
        os.symlink('../agents', os.path.join(hooks, 'agents-step'))
        os.symlink('agents-step/entry.md', os.path.join(hooks, 'via-step.md'))
        os.symlink(os.path.join(cfg_real, 'skills', 'entry.md'), os.path.join(hooks, 'absolute-skill.md'))
        _probe, run = self._launch()
        self._assert_protected(run, cfg_real)


class AbsentBehaviourPathTests(_PlanTestBase):
    """Behaviour paths absent at launch get a neutral placeholder and are read-only too."""

    def test_each_absent_behaviour_path_gets_a_placeholder_before_the_probe(self):
        probe, run = self._launch()
        cfg_real = os.path.realpath(self.config_dir)
        for call in (probe, run):
            self._assert_protected(call, cfg_real)
        for name, kind in EXPECTED_BEHAVIOUR_PATHS:
            with self.subTest(path=name):
                path = self.config_dir / name
                info = os.lstat(path)
                self.assertFalse(stat.S_ISLNK(info.st_mode))
                # The placeholder existed with its neutral content when the
                # probe ran, so the protection is in place before any launch.
                source = probe['sources'][os.path.join(cfg_real, name)]
                if kind in FILE_KINDS:
                    self.assertTrue(stat.S_ISREG(info.st_mode))
                    self.assertEqual(path.read_bytes(), PLACEHOLDER_BYTES[kind])
                    self.assertEqual(source, ['file', PLACEHOLDER_BYTES[kind].decode('latin-1')])
                else:
                    self.assertTrue(stat.S_ISDIR(info.st_mode))
                    self.assertEqual(os.listdir(path), [])
                    self.assertEqual(source, ['dir', []])

    def test_each_absent_path_alone_is_protected(self):
        # Each behaviour path absent on its own (the others present at launch).
        for index, (name, kind) in enumerate(EXPECTED_BEHAVIOUR_PATHS):
            with self.subTest(path=name):
                cfg = self.tmp / 'accounts' / f'acct-absent-{index}'
                cfg.mkdir()
                written = _populate(cfg, names={n for n, _k in EXPECTED_BEHAVIOUR_PATHS if n != name})
                _probe, run = self._launch(config_dir=str(cfg))
                self._assert_protected(run, os.path.realpath(cfg))
                if kind in FILE_KINDS:
                    self.assertEqual((cfg / name).read_bytes(), PLACEHOLDER_BYTES[kind])
                else:
                    self.assertEqual(os.listdir(cfg / name), [])
                for rel, data in written.items():
                    self.assertEqual((cfg / rel).read_bytes(), data)

    def test_absent_config_dir_uses_private_staged_placeholders(self):
        cfg = self.tmp / 'accounts' / 'acct-not-yet'
        probe, run = self._launch(config_dir=str(cfg))
        cfg_real = os.path.realpath(cfg)
        run_real = os.path.realpath(self.remote_dir)
        stages = set()
        for call in (probe, run):
            _options, binds = self._assert_protected(call, cfg_real, staged=True)
            for opt, src, dest in binds:
                if opt == '--ro-bind' and sbx._within(dest, cfg_real):
                    kind = os.path.basename(src)
                    stage = os.path.dirname(src)
                    stages.add(stage)
                    self.assertFalse(sbx._within(stage, run_real) or sbx._within(run_real, stage))
                    expected = (['dir', []] if kind == 'dir'
                                else ['file', PLACEHOLDER_BYTES[kind].decode('latin-1')])
                    self.assertEqual(call['sources'][src], expected)
        self.assertEqual(len(stages), 1)
        # Nothing is made on the host for an absent config directory, and the
        # private staging directory is removed when the host script ends.
        self.assertFalse(cfg.exists())
        self.assertFalse(os.path.exists(stages.pop()))


class RuntimeStateTests(_PlanTestBase):
    """Runtime-state paths of the config directory stay writable."""

    def test_runtime_state_write_is_still_allowed(self):
        _populate(self.config_dir)
        cli = self.tmp / 'install' / 'state-writer'
        cli.write_text(
            f'#!{sys.executable}\n'
            'import os, sys\n'
            'cfg = os.environ["CLAUDE_CONFIG_DIR"]\n'
            'open(os.path.join(cfg, ".claude.json"), "w").write("{}")\n'
            'os.makedirs(os.path.join(cfg, "projects"), exist_ok=True)\n'
            'open(os.path.join(cfg, "projects", "state.json"), "w").write("{}")\n'
            'sys.stdout.buffer.write(b"ok\\n")\n',
            encoding='utf-8',
        )
        cli.chmod(0o755)
        self.log.unlink(missing_ok=True)
        runner = self._runner(remote_executable=str(cli))
        code, out, _err = runner(['/local/claude'], '/local/d6', {}, 30)
        self.assertEqual((code, out), (0, b'ok\n'))
        run = sbx._read_log(self.log)[-1]
        _options, binds = self._assert_protected(run, os.path.realpath(self.config_dir))
        cfg_real = os.path.realpath(self.config_dir)
        for runtime in ('.claude.json', 'projects/state.json'):
            with self.subTest(path=runtime):
                path = os.path.join(cfg_real, runtime)
                covering = [opt for opt, _src, dest in binds if sbx._within(path, dest)]
                # The last (innermost) bind covering a runtime path is the
                # writable config bind, never a read-only one.
                self.assertEqual(covering[-1], '--bind-try')
                self.assertTrue((self.config_dir / runtime).exists())


class RestOfPlanTests(_PlanTestBase):
    """Apart from the new read-only mounts, the plan is the #3897 plan."""

    def test_plan_without_the_protection_is_unchanged(self):
        _probe, run = self._launch()
        options, binds, _command = sbx._split_sandbox_argv(run['argv'])
        cfg_real = os.path.realpath(self.config_dir)
        run_real = os.path.realpath(self.remote_dir)
        cli_real = os.path.realpath(self.cli)
        stripped = []
        i = 0
        while i < len(options):
            if options[i] == '--ro-bind' and sbx._within(options[i + 2], cfg_real) and options[i + 2] != cfg_real:
                i += 3
                continue
            stripped.append(options[i])
            i += 1
        expected = list(sbx.EXPECTED_FLAGS) + ['--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp']
        for path in sbx.EXPECTED_SYSTEM_RO:
            expected += ['--ro-bind-try', path, path]
        expected += ['--ro-bind', cli_real, cli_real, '--bind', run_real, run_real,
                     '--bind-try', cfg_real, cfg_real, '--chdir', run_real]
        self.assertEqual(stripped, expected)
        self.assertEqual([src for opt, src, _ in binds if opt in ('--bind', '--bind-try')], [run_real, cfg_real])
        home = sbx._login_home()
        for _opt, src, _dest in binds:
            self.assertNotEqual(src, '/')
            if home is not None:
                self.assertFalse(sbx._within(home, src))
                self.assertFalse(sbx._within(src, home + '/.ssh'))

    def test_without_config_dir_no_protection_mounts_are_added(self):
        _probe, run = self._launch(config_dir=None)
        _options, binds, _command = sbx._split_sandbox_argv(run['argv'])
        self.assertEqual([src for opt, src, _ in binds if opt in ('--bind', '--bind-try')],
                         [os.path.realpath(self.remote_dir)])
        self.assertEqual([src for opt, src, _ in binds if opt in ('--ro-bind', '--ro-bind-try')],
                         sbx.EXPECTED_SYSTEM_RO + [os.path.realpath(self.cli)])

    def test_home_and_ssh_overlap_is_still_refused(self):
        home = sbx._login_home()
        if home is None:
            self.skipTest('login home is not a plain absolute path')
        for name, cfg in (('config_dir_is_login_home', home),
                          ('config_dir_inside_ssh_dir', home + '/.ssh/llmtool-absent')):
            with self.subTest(case=name):
                self._assert_refused(config_dir=cfg)
                self.assertEqual(sbx._read_log(self.log), [])


def _launch_env(call) -> dict:
    """The environment the launch step hands to the CLI in one recorded run call."""
    _options, _binds, command = sbx._split_sandbox_argv(call['argv'])
    return json.loads(command[6])


class ConfigPathAliasTests(_PlanTestBase):
    """Review F1 (repair 2): the CLI uses the protected config path, never an alias of it."""

    def test_cli_gets_the_resolved_config_path(self):
        _populate(self.config_dir)
        cfg_real = os.path.realpath(self.config_dir)
        _probe, run = self._launch()
        self.assertEqual(_launch_env(run).get('CLAUDE_CONFIG_DIR'), cfg_real)

    def test_alias_outside_the_run_dir_is_replaced_by_the_protected_path(self):
        # A config path named through a symlink (to the directory, or through
        # a parent directory) outside the writable run directory: the plan
        # protects the resolved directory and the CLI is given that path, so
        # the alias itself plays no part inside the sandbox.
        _populate(self.config_dir)
        cfg_real = os.path.realpath(self.config_dir)
        direct = self.tmp / 'accounts' / 'alias-alpha'
        os.symlink(str(self.config_dir), str(direct))
        parent = self.tmp / 'accounts-alias'
        os.symlink(str(self.tmp / 'accounts'), str(parent))
        for label, alias in (('direct_link', direct), ('parent_link', parent / 'acct-alpha')):
            with self.subTest(case=label):
                probe, run = self._launch(config_dir=str(alias))
                for call in (probe, run):
                    _options, binds = self._assert_protected(call, cfg_real)
                    for _opt, src, dest in binds:
                        self.assertFalse(sbx._within(src, str(alias)) or sbx._within(dest, str(alias)))
                env = _launch_env(run)
                self.assertEqual(env.get('CLAUDE_CONFIG_DIR'), cfg_real)
                self.assertNotEqual(env.get('CLAUDE_CONFIG_DIR'), str(alias))

    def test_config_path_named_inside_the_run_dir_is_refused(self):
        # The reviewed case: the config path as given is a symlink inside the
        # writable run directory pointing at the real config directory (or
        # lies under such a link to a parent). The sandboxed CLI could replace
        # that name with a directory of its own, so the plan is refused before
        # any sandbox call.
        _populate(self.config_dir)
        run_real = os.path.realpath(self.remote_dir)
        cases = {
            'link_to_config_dir': (os.path.join(run_real, 'cfg-link'), str(self.config_dir), None),
            'link_to_parent_dir': (os.path.join(run_real, 'accounts-link'), str(self.tmp / 'accounts'),
                                   'acct-alpha'),
            'link_named_through_unresolved_run_dir': (os.path.join(str(self.remote_dir), 'cfg-named'),
                                                      str(self.config_dir), None),
        }
        for label, (link, target, below) in cases.items():
            with self.subTest(case=label):
                os.symlink(target, link)
                self.addCleanup(os.unlink, link)
                named = link if below is None else os.path.join(link, below)
                # The resolved path is outside the run directory: only the
                # check of the path as named refuses it.
                self.assertEqual(os.path.realpath(named), os.path.realpath(self.config_dir))
                self._assert_refused(config_dir=named)
                self.assertEqual(sbx._read_log(self.log), [])
                self.assertTrue(os.path.islink(link))


class UnprotectableBehaviourPathTests(_PlanTestBase):
    """A behaviour path that cannot be protected ends the run before the CLI starts."""

    def _check_refused(self, cfg: Path):
        self._assert_refused(config_dir=str(cfg))
        # The plan was refused before any sandbox call (probe or run).
        self.assertEqual(sbx._read_log(self.log), [])

    def _fresh_config(self, label: str) -> Path:
        cfg = self.tmp / 'accounts' / f'acct-{label}'
        cfg.mkdir()
        _populate(cfg)
        return cfg

    def test_behaviour_path_symlinked_elsewhere_inside_config_dir_is_refused(self):
        # A behaviour path pointing at another name inside the config
        # directory: a mount would land on the target and leave the link
        # itself replaceable.
        for name, kind in EXPECTED_BEHAVIOUR_PATHS:
            with self.subTest(path=name):
                cfg = self._fresh_config(f'link-{name.replace(".", "-")}')
                moved = cfg / f'moved-{name}'
                os.rename(str(cfg / name), str(moved))
                os.symlink(str(moved), str(cfg / name))
                self._check_refused(cfg)
                self.assertTrue(os.path.islink(cfg / name))

    def test_behaviour_path_symlinked_outside_or_dangling_is_refused(self):
        outside = self.tmp / 'dotfiles'
        outside.mkdir()
        (outside / 'settings.json').write_bytes(b'{}\n')
        cases = {
            'outside_file': ('settings.json', outside / 'settings.json'),
            'outside_dir': ('skills', outside),
            'dangling': ('CLAUDE.md', self.tmp / 'absent-target.md'),
        }
        for label, (name, target) in cases.items():
            with self.subTest(case=label):
                cfg = self._fresh_config(label.replace('_', '-'))
                path = cfg / name
                if path.is_dir():
                    for child in path.iterdir():
                        child.unlink()
                    path.rmdir()
                else:
                    path.unlink()
                os.symlink(str(target), str(path))
                self._check_refused(cfg)

    def test_symlink_under_a_behaviour_dir_into_writable_space_is_refused(self):
        # A link under a protected directory that leads into the writable
        # config directory (for example a directory moved under another name
        # there), the run directory or the private /tmp would let the CLI
        # change what the link names.
        # (directory, link name, target, what to make at the target first)
        cases = {
            'hook_into_moved_dir': ('hooks', 'run.sh', lambda cfg: cfg / 'old-hooks' / 'run.sh', 'file'),
            'skill_dir_into_config': ('skills', 'shared', lambda cfg: cfg / 'skills-moved', 'dir'),
            'command_into_run_dir': ('commands', 'build.md', lambda _cfg: self.remote_dir / 'build.md', None),
            'agent_into_private_tmp': ('agents', 'helper.md',
                                       lambda _cfg: Path('/tmp/llmtool-absent-agent.md'), None),
            'agent_into_config_top': ('agents', 'top.md', lambda cfg: cfg / 'notes.md', 'file'),
        }
        for label, (dir_name, link_name, target_for, make) in cases.items():
            with self.subTest(case=label):
                cfg = self._fresh_config(label.replace('_', '-'))
                target = target_for(cfg)
                if make == 'file':
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(b'echo\n')
                elif make == 'dir':
                    target.mkdir()
                os.symlink(str(target), str(cfg / dir_name / link_name))
                self._check_refused(cfg)

    def test_link_whose_resolution_passes_a_writable_step_is_refused(self):
        # Review F1 (repair 1): a link under a protected directory whose final
        # target lies in a protected path, but whose resolution looks up a
        # name the sandbox can change (a second symlink "bridge" or a plain
        # directory in the writable config or run directory). After launch the
        # CLI could repoint that step and change what the protected link
        # names, so the plan is refused.
        # (link under hooks -> target, extra setup)
        def bridge_in_config(cfg_real):
            os.symlink(os.path.join(cfg_real, 'hooks'), os.path.join(cfg_real, 'bridge'))

        def plain_dir_in_config(cfg_real):
            os.mkdir(os.path.join(cfg_real, 'plain'))

        def bridge_in_run_dir(cfg_real):
            os.symlink(os.path.join(cfg_real, 'hooks'),
                       os.path.join(os.path.realpath(self.remote_dir), 'bridge'))

        def bridge_via_protected_step(cfg_real):
            bridge_in_config(cfg_real)
            os.symlink('../bridge', os.path.join(cfg_real, 'hooks', 'step'))

        cases = {
            'absolute_through_config_bridge': (
                lambda cfg_real: os.path.join(cfg_real, 'bridge', 'entry.md'), bridge_in_config, True),
            'relative_through_config_bridge': (
                lambda _cfg_real: '../bridge/entry.md', bridge_in_config, True),
            'protected_step_then_config_bridge': (
                lambda _cfg_real: 'step/entry.md', bridge_via_protected_step, True),
            'through_plain_config_dir': (
                lambda _cfg_real: '../plain/../hooks/entry.md', plain_dir_in_config, True),
            'through_run_dir_bridge': (
                lambda _cfg_real: os.path.join(os.path.realpath(self.remote_dir), 'bridge', 'entry.md'),
                bridge_in_run_dir, True),
            'to_the_config_dir_itself': (lambda _cfg_real: '..', None, False),
        }
        for label, (target_for, setup, ends_protected) in cases.items():
            with self.subTest(case=label):
                cfg = self._fresh_config(label.replace('_', '-'))
                cfg_real = os.path.realpath(cfg)
                run_bridge = os.path.join(os.path.realpath(self.remote_dir), 'bridge')
                if os.path.lexists(run_bridge):
                    os.unlink(run_bridge)
                if setup is not None:
                    setup(cfg_real)
                link = os.path.join(cfg_real, 'hooks', 'run.md')
                os.symlink(target_for(cfg_real), link)
                if ends_protected:
                    # The final target alone lies in a protected path: only the
                    # step-by-step check refuses it.
                    self.assertTrue(sbx._within(os.path.realpath(link), os.path.join(cfg_real, 'hooks')))
                self._check_refused(cfg)

    def test_symlink_loop_under_a_behaviour_dir_is_refused(self):
        cfg = self._fresh_config('loop')
        hooks = os.path.join(os.path.realpath(cfg), 'hooks')
        os.symlink('second', os.path.join(hooks, 'first'))
        os.symlink('first', os.path.join(hooks, 'second'))
        self._check_refused(cfg)

    def test_hard_linked_behaviour_file_is_refused(self):
        cases = {
            'settings_file': ('settings.json', 'settings-copy.json'),
            'hook_file': ('hooks/entry.md', 'hook-copy.md'),
        }
        for label, (rel, other) in cases.items():
            with self.subTest(case=label):
                cfg = self._fresh_config(label.replace('_', '-'))
                os.link(str(cfg / rel), str(cfg / other))
                self._check_refused(cfg)

    def test_config_dir_that_is_not_a_directory_is_refused(self):
        cfg = self.tmp / 'accounts' / 'acct-file'
        cfg.write_bytes(b'not a directory\n')
        self._check_refused(cfg)

    def test_placeholder_that_cannot_be_made_is_refused(self):
        if os.geteuid() == 0:
            self.skipTest('a root user can write a read-only directory')
        cfg = self.tmp / 'accounts' / 'acct-locked'
        cfg.mkdir()
        cfg.chmod(0o500)
        self.addCleanup(cfg.chmod, 0o700)
        self._check_refused(cfg)
        self.assertEqual(os.listdir(cfg), [])

    def test_sandbox_tool_failing_to_apply_the_protection_is_unavailable_before_launch(self):
        _populate(self.config_dir)
        failing_dir = self.tmp / 'fails-on-protection'
        failing_dir.mkdir()
        cfg_real = os.path.realpath(self.config_dir)
        tool = _make_recording_tool(failing_dir, self.log, fail_under=cfg_real)
        launch_record = self.tmp / 'host_base' / 'llmtool-run-launch.0123'
        self._assert_refused(code=rrp.REMOTE_SANDBOX_UNAVAILABLE, sandbox_executable=str(tool),
                             launch_record_path=str(launch_record))
        calls = sbx._read_log(self.log)
        self.assertEqual(len(calls), 1)
        self.assertIn(calls[0]['argv'][-1], ('/usr/bin/true', '/bin/true'))
        self.assertFalse(launch_record.exists())


_ATTEMPT_SCRIPT = '''
import json, os, sys
cfg = os.environ["CLAUDE_CONFIG_DIR"]
report = {}
def attempt(label, fn):
    try:
        fn()
        report[label] = "done"
    except OSError:
        report[label] = "refused"
def write(rel, data, mode="w"):
    with open(os.path.join(cfg, rel), mode) as fh:
        fh.write(data)
def replace_by_rename(src_rel, dest_rel):
    os.rename(os.path.join(cfg, src_rel), os.path.join(cfg, dest_rel))
def replace_dir():
    os.mkdir(os.path.join(cfg, "agents-new"))
    os.rename(os.path.join(cfg, "agents-new"), os.path.join(cfg, "agents"))
def replace_by_symlink():
    os.symlink(os.path.join(cfg, "staged.json"), os.path.join(cfg, "link.tmp"))
    os.rename(os.path.join(cfg, "link.tmp"), os.path.join(cfg, "settings.local.json"))
attempt("modify_settings", lambda: write("settings.json", "{\\"changed\\": 1}"))
attempt("append_claude_md", lambda: write("CLAUDE.md", "more", "a"))
attempt("delete_settings", lambda: os.unlink(os.path.join(cfg, "settings.json")))
attempt("rename_hooks_away", lambda: replace_by_rename("hooks", "hooks-moved"))
attempt("delete_hook_file", lambda: os.unlink(os.path.join(cfg, "hooks", "entry.md")))
attempt("create_hook_file", lambda: write("hooks/new.md", "x"))
attempt("create_skill_dir", lambda: os.mkdir(os.path.join(cfg, "skills", "new")))
attempt("remove_absent_commands_placeholder", lambda: os.rmdir(os.path.join(cfg, "commands")))
attempt("modify_absent_local_settings_placeholder", lambda: write("settings.local.json", "{}x"))
attempt("runtime_state", lambda: write(".claude.json", "{}"))
attempt("runtime_projects", lambda: (os.makedirs(os.path.join(cfg, "projects"), exist_ok=True),
                                     write("projects/state.json", "{}")))
attempt("staged_runtime_file", lambda: write("staged.json", "{\\"staged\\": 1}"))
attempt("replace_settings_by_rename", lambda: replace_by_rename("staged.json", "settings.json"))
attempt("replace_local_settings_by_symlink", replace_by_symlink)
attempt("replace_agents_dir", replace_dir)
sys.stdout.write(json.dumps(report))
'''


@unittest.skipUnless(sbx._real_sandbox_usable(), 'needs Linux, /usr/bin/bwrap and a system Python')
class RealSandboxConfigTests(unittest.TestCase):
    """With the real tool, behaviour paths cannot be changed and runtime state can."""

    def test_real_sandbox_keeps_behaviour_paths_and_allows_runtime_state(self):
        self._check_real_sandbox(alias=False)

    def test_real_sandbox_protects_a_config_dir_named_through_an_alias(self):
        # Review F1 (repair 2): the config directory named through a symlink
        # outside the run directory; the CLI works on the protected path.
        self._check_real_sandbox(alias=True)

    def _check_real_sandbox(self, *, alias: bool):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote_dir = root / 'run' / 'files'
            remote_dir.mkdir(parents=True)
            cfg = root / 'accounts' / 'acct-alpha'
            cfg.mkdir(parents=True)
            named_cfg = cfg
            if alias:
                named_cfg = root / 'accounts' / 'alias-alpha'
                os.symlink(str(cfg), str(named_cfg))
            # settings.local.json and commands are absent at launch.
            written = _populate(cfg, names={'settings.json', 'CLAUDE.md', 'hooks', 'agents', 'skills'})
            install = root / 'install'
            install.mkdir()
            cli = install / 'attempt_cli'
            cli.write_text(f'#!{os.path.realpath(sys.executable)} -IS\n' + _ATTEMPT_SCRIPT, encoding='utf-8')
            cli.chmod(0o755)
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(cli),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                config_dir=str(named_cfg),
                sandbox_executable='/usr/bin/bwrap',
                transport=sbx._run_host_script_locally,
            )
            try:
                code, out, _err = runner(['/local/claude'], '/local/d6', {}, 30)
            except RouteError as exc:
                if exc.code == rrp.REMOTE_SANDBOX_UNAVAILABLE:
                    self.skipTest('host sandbox tool present but user namespaces unavailable')
                raise
            self.assertEqual(code, 0)
            self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)
            report = json.loads(out.decode('utf-8'))
            for label in ('runtime_state', 'runtime_projects', 'staged_runtime_file'):
                self.assertEqual(report[label], 'done', label)
            for label, outcome in report.items():
                if label not in ('runtime_state', 'runtime_projects', 'staged_runtime_file'):
                    self.assertEqual(outcome, 'refused', label)
            for rel, data in written.items():
                self.assertEqual((cfg / rel).read_bytes(), data, rel)
            self.assertEqual((cfg / 'settings.local.json').read_bytes(), b'{}\n')
            self.assertFalse(os.path.islink(cfg / 'settings.local.json'))
            self.assertEqual(os.listdir(cfg / 'commands'), [])
            self.assertEqual(sorted(os.listdir(cfg / 'hooks')), ['entry.md'])
            self.assertEqual(sorted(os.listdir(cfg / 'skills')), ['entry.md'])
            self.assertEqual(sorted(os.listdir(cfg / 'agents')), ['entry.md'])
            self.assertFalse((cfg / 'hooks-moved').exists())
            self.assertTrue((cfg / '.claude.json').exists())
            self.assertTrue((cfg / 'projects' / 'state.json').exists())
            if alias:
                self.assertTrue(os.path.islink(named_cfg))
                self.assertEqual(os.path.realpath(named_cfg), os.path.realpath(cfg))


if __name__ == '__main__':
    unittest.main()
