#!/usr/bin/env python3
"""Walk one project Task through an installed copy of llmtool, and report.

A person runs this on a test host, in an account without any llmtool file:

    python3 tools/llmtool/scripts/installed_copy_walk.py

The option --route chooses the Developer route of the walk: ``--route opencode``
(also without the option) or ``--route claude``. The allowed Worker, the allowed
AI provider of the project, the route of the Task and the start of the Developer
follow it.

It builds the package tree from this checkout with the build steps in
``tools/llmtool/npm``, puts it into a folder of its own and uses only that copy
from then on. Each step gives one line: name, state, exit code, fixed code.
The script reports and does not judge: exit code 0 means that the walk came to
its end, whatever the steps answered.

What is a stand-in: the AI programs and the GitHub program (small programs on
the search path) and GitHub's side of the repository (a bare Git repository on
the disk). What is not: llmtool. No module of it is replaced, no check is
switched off, and no trust file or settings file of llmtool's own repository is
made up. The settings that a user writes by hand are written as the install
guide says, with made-up names.

With ``--route claude`` llmtool also asks for an account folder of the Claude
Developer. Before the Developer starts, the script makes an empty private folder
inside its own work folder and names it in ``config.yaml``, as the run sheet lets
a user do by hand. Without the option and with ``--route opencode`` it makes
neither.

What is still not given: a sign-in and a write protection. No sign-in is made up,
copied or read, so the account folder stays empty. The write protection is
llmtool's own: on macOS it is used as it is, and on Linux llmtool has none for a
Claude Developer and refuses the start with BLOCKED_WRITE_ISOLATION. The line of
the step shows what llmtool answers.

With ``--until-push`` the walk also runs ``task advance`` once, up to the place
where a push would begin. It registers its project with the permission
``branch_push`` false and grants no consent for that operation, so llmtool
commits the change, records the result and then refuses with
PROJECT_PERMISSION_DENIED. The step ``advance-until-push`` is done only when that
is the answer, the worktree has exactly one new commit with the line of the
stand-in, and llmtool's record of the worktree names that commit. It shows the
local commit and its record. It does not show a push, a pull request or a local
check of the project: none of them is run. The option works with both routes.

llmtool reads the home folder of the account and not HOME for some of its
files, so a temporary HOME does not keep a walk apart from real settings. The
script therefore refuses to start where llmtool files exist.
"""

import argparse
import contextlib
import datetime
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
import uuid

DONE = 'done'
REFUSED = 'refused'
NOT_REACHED = 'not reached'
NOT_POSSIBLE = 'not possible here'

EXIT_END = 0
EXIT_NOT_STARTED = 2
EXIT_CLEAN_UP_INCOMPLETE = 3

NOTICE = (
    'This walk reports and does not judge.',
    'A step that is done here shows only that llmtool did not refuse it. It does '
    'not show that the step works with a real AI, with GitHub or in daily use.',
    'The AI programs, the GitHub program and GitHub are stand-ins.',
    'Each line: step | state | exit code | code. A code that starts with WALK_ '
    'comes from this script, every other code from llmtool.',
)

# The folders of llmtool in an account. The third is the sign-in folder of the
# AI account for the GitHub program, which the install guide lets a user make.
LLMTOOL_DIRS = ('.config/llmtool', '.local/state/llmtool', '.config/gh-ai')
# Their parents. The script takes away only those that it found absent.
PARENT_DIRS = ('.config', '.local/state', '.local')

PROJECT = 'walk-project'
SLUG = 'example-org/walk-project'
ORIGIN = 'https://github.com/' + SLUG + '.git'
OWNER_LOGIN = 'example-owner'
AI_LOGIN = 'example-ai'
AI_USER_ID = 1002
REPOSITORY_ID = 1003
# The Developer routes of the walk and the Worker of each. The name of the route
# is also the name of its AI provider and of its program.
WORKERS = {'opencode': 'opencode-developer', 'claude': 'claude-developer'}
DEFAULT_ROUTE = 'opencode'
CLAUDE_ACCOUNT = 'example-claude'
WORKTREE = 'walk-task'
BRANCH = 'walk/task'
CHANGED_FILE = 'NOTES.md'
CHANGED_LINE = 'A line from the stand-in.\n'

GIT = '/usr/bin/git'
SYSTEM_PATH = '/usr/bin:/bin:/usr/sbin:/sbin'
AI_PROGRAMS = ('opencode', 'claude', 'codex', 'agy')
COMMAND_LIMIT = 600
STOP_LIMIT = 10
OUTPUT_LIMIT = 4 * 1024 * 1024

# llmtool pushes with the system's own Git, over https only and with an
# environment built from nothing. No stand-in outside llmtool can take that call,
# and running it would use the network.
PUSH_NEEDS_NETWORK = 'WALK_PUSH_NEEDS_REAL_GITHUB'
NO_YAML_ARCHIVE = 'WALK_NO_PYYAML_ARCHIVE_GIVEN'
CODE_UNKNOWN = 'WALK_NO_FIXED_CODE'
# llmtool's answer to a push that the registered project does not permit.
PUSH_DENIED = 'PROJECT_PERMISSION_DENIED'
# llmtool puts this word into every view of a Task, so it is never a reason.
CONSTANT_IN_VIEW = 'EXECUTOR_EVIDENCE_NOT_ATTACHED'

_CODE = r'(?<![\w./@~-])([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)(?![\w/@-]|\.\w)'
# Where llmtool puts its fixed code, the surest place first.
_CODE_PLACES = tuple(re.compile(pattern, re.M) for pattern in (
    r'^llmtool: (?:[a-z -]+: )?' + _CODE,
    r'^STOP: [^\n]*\(' + _CODE + r'\)',
    r'"(?:code|error_code|reason)": *"' + _CODE + '"',
    r'"codes": *\[\s*"' + _CODE + '"',
    r'^' + _CODE,
    _CODE,
))

# The head of every stand-in for an AI program. The answer of the chosen route
# follows it, so only the program of that route does any work.
_STANDIN_AI = r'''#!%(python)s -I
"""Stand-in for an AI program. It asks no model and uses no network."""
import json, os, sys
name = os.path.basename(sys.argv[0])
if '--version' in sys.argv[1:]:
    print(name + ' v1.0.0' if name == 'opencode' else '1.0.0')
    sys.exit(0)
'''

_ANSWER_OPENCODE = r'''if name != 'opencode' or sys.argv[1:2] != ['run']:
    sys.exit(1)
sys.stdin.read()
with open(%(marker)r, 'w') as stream:
    stream.write('started\n')
with open(%(changed)r, 'a') as stream:
    stream.write(%(line)r)
def event(kind, **part):
    print(json.dumps({'type': kind, 'sessionID': 'ses_walk1',
                      'part': dict(part, type=kind.replace('_', '-'))}), flush=True)
event('step_start')
event('text', text='Changed: ' + %(changed)r + ' (one line). Self-review: none found. '
      'Read outside read_paths: none. Tests: not run. Unmet: none.')
event('step_finish', reason='stop', tokens={'input': 1, 'output': 1})
'''

# On macOS llmtool lets a Claude Developer write only the files of the Task, so
# the mark may be refused there. The changed line then shows the start.
_ANSWER_CLAUDE = r'''if name != 'claude' or sys.argv[1:2] != ['-p']:
    sys.exit(1)
import uuid
model = sys.argv[sys.argv.index('--model') + 1]
try:
    with open(%(marker)r, 'w') as stream:
        stream.write('started\n')
except OSError:
    pass
with open(%(changed)r, 'a') as stream:
    stream.write(%(line)r)
session = str(uuid.uuid4())
text = ('Changed: ' + %(changed)r + ' (one line). Self-review: none found. '
        'Read outside read_paths: none. Tests: not run. Unmet: none.')
usage = {'input_tokens': 1, 'output_tokens': 1}
for event in (
        {'type': 'system', 'subtype': 'init', 'model': model},
        {'type': 'assistant', 'message': {
            'role': 'assistant', 'model': model, 'content': [{'type': 'text', 'text': text}]}},
        {'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 1,
         'duration_ms': 1, 'result': text, 'usage': usage,
         'modelUsage': {model: {'inputTokens': 1, 'outputTokens': 1}}}):
    print(json.dumps(dict(event, session_id=session)), flush=True)
'''

_ANSWERS = {'opencode': _ANSWER_OPENCODE, 'claude': _ANSWER_CLAUDE}

_STANDIN_GH = r'''#!%(python)s -I
"""Stand-in for the GitHub program: two fixed reads, no network, no sign-in."""
import json, sys
args = sys.argv[1:]
if args[:1] == ['--version']:
    print('gh version 2.60.0 (2024-01-01)')
    sys.exit(0)
if args[:1] == ['api'] and 'user' in args:
    print(%(login)r if '.login' in args else
          json.dumps({'login': %(login)r, 'id': %(user_id)d}))
    sys.exit(0)
if args[:1] == ['api'] and 'repos/' + %(slug)r in args:
    print(json.dumps({'id': %(repository_id)d, 'full_name': %(slug)r}))
    sys.exit(0)
sys.exit(1)
'''

# Gives a command a terminal of its own, as a person at a keyboard has one.
_ON_TERMINAL = ('import fcntl, os, sys, termios; '
                'fcntl.ioctl(0, termios.TIOCSCTTY, 0); '
                'os.execv(sys.argv[1], sys.argv[1:])')


class NotStarted(Exception):
    """The walk does not start here; ``code`` says why."""

    def __init__(self, code, text):
        super().__init__(code)
        self.code = code
        self.text = text


class Interrupted(BaseException):
    """A signal asked the walk to stop."""

    def __init__(self, number):
        super().__init__(number)
        self.number = number


class Outcome:
    """What one step answered. ``exit_code`` is None when no command ended."""

    def __init__(self, state, exit_code=None, code=None):
        self.state = state
        self.exit_code = exit_code
        self.code = code


class Step:
    """One step: its name, the steps it needs, and what it runs.

    ``impossible`` holds the fixed reason of a step that stand-ins cannot serve.
    """

    def __init__(self, name, needs=(), run=None, impossible=None):
        self.name = name
        self.needs = needs
        self.run = run
        self.impossible = impossible


def account_home():
    """The home folder that the system records for this account; never HOME."""
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def check_account(home, user_ids):
    """Refuse as root and where the account has any folder of llmtool."""
    if 0 in user_ids:
        raise NotStarted('WALK_ROOT_REFUSED', 'Run it in a normal account, not as root.')
    if not home.is_absolute() or home == Path('/') or not home.is_dir():
        raise NotStarted('WALK_NO_HOME', 'This account has no home folder.')
    if any(os.path.lexists(home / name) for name in LLMTOOL_DIRS):
        raise NotStarted('WALK_ACCOUNT_HAS_LLMTOOL_FILES',
                         'This account has llmtool files. Use an account without any.')


def fixed_code(text):
    """The fixed code in the output of a command, or None.

    Only a code may leave this function: a word of capitals with an underscore
    that is no part of a path and is not the name of this account or host.
    """
    private = {name.upper() for name in (
        pwd.getpwuid(os.getuid()).pw_name, socket.gethostname(),
        socket.gethostname().split('.')[0]) if name}
    for place in _CODE_PLACES:
        for match in place.finditer(text):
            code = match.group(1)
            if len(code) <= 100 and code not in private:
                return code
    return None


def json_answers(text):
    """The JSON objects in the output of a command, one for each line, last first."""
    for line in reversed(text.splitlines()):
        try:
            value = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict):
            yield value


def first_missing_gate(text):
    """The first entry of ``missing_gates`` in the Developer part of a Task, or None."""
    for value in json_answers(text):
        for name in ('developer', 'direct_result_callback', 'missing_gates'):
            value = value.get(name) if isinstance(value, dict) else None
        if isinstance(value, list) and value:
            return str(value[0])
    return None


def format_line(name, outcome):
    """One report line. It holds only fixed words, a number and a code."""
    exit_code = '-' if outcome.exit_code is None else str(outcome.exit_code)
    return ' | '.join((name, outcome.state, 'exit ' + exit_code, outcome.code or '-'))


def run_steps(steps, say):
    """Try every step that can still be tried and say one line for each."""
    done = set()
    for step in steps:
        if step.impossible is not None:
            outcome = Outcome(NOT_POSSIBLE, code=step.impossible)
        elif not done.issuperset(step.needs):
            outcome = Outcome(NOT_REACHED)
        else:
            try:
                outcome = step.run()
            except Exception:  # The text may name a path, so it is not shown.
                outcome = Outcome(REFUSED, code='WALK_STEP_FAILED')
        if outcome.state == DONE:
            done.add(step.name)
        say(format_line(step.name, outcome))


class Signals:
    """Turn a stop signal into ``Interrupted``, but never between two actions
    that belong together (``held``) and never during the clean-up (``ignore``)."""

    NUMBERS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

    def __init__(self):
        self._holding = False
        self._pending = None
        self._before = {}

    def _stop(self, number, _frame):
        if self._holding:
            self._pending = number
        else:
            self.ignore()  # One stop is enough; a second must not end the clean-up.
            raise Interrupted(number)

    def install(self):
        for number in self.NUMBERS:
            if signal.getsignal(number) != signal.SIG_IGN:  # As under nohup.
                self._before[number] = signal.signal(number, self._stop)

    def ignore(self):
        for number in self._before:
            signal.signal(number, signal.SIG_IGN)

    def restore(self):
        for number, handler in self._before.items():
            signal.signal(number, handler)

    @contextlib.contextmanager
    def held(self):
        self._holding = True
        try:
            yield
        finally:
            self._holding = False
            number, self._pending = self._pending, None
            if number is not None:
                self._stop(number, None)


class Place:
    """What the walk makes in the account, and how it takes that away again."""

    def __init__(self, home):
        self.home = home
        self.work = home / ('llmtool-walk-' + secrets.token_hex(8))
        self._absent_parents = [name for name in PARENT_DIRS
                                if not os.path.lexists(home / name)]

    def make(self):
        self.work.mkdir(mode=0o700)

    def clean_up(self):
        """Take away what the walk made. True when nothing of it is left."""
        made = [self.work] + [self.home / name for name in LLMTOOL_DIRS]
        for path in made:
            _remove_tree(path)
        for name in self._absent_parents:
            with contextlib.suppress(OSError):
                (self.home / name).rmdir()  # Only an empty folder goes.
        return not any(os.path.lexists(path) for path in made)


def _remove_tree(path):
    if path.is_symlink():
        path.unlink()
        return
    for folder, _names, _files in os.walk(path):
        with contextlib.suppress(OSError):
            os.chmod(folder, stat.S_IRWXU)  # A folder may have been made read-only.
    shutil.rmtree(path, ignore_errors=True)


class Walk:
    """The commands of the walk, all of them against the installed copy."""

    def __init__(self, source, place, signals, pyyaml=None, route=DEFAULT_ROUTE,
                 *, until_push=False):
        self.route = route
        self.until_push = until_push
        self.worker = WORKERS[route]
        self.source = source
        self.home = place.home
        self.work = place.work
        self.signals = signals
        self.pyyaml = pyyaml
        self.tree = self.work / 'build' / 'tree'
        self.copy = self.work / 'installed' / 'llmtool'
        self.bin = self.work / 'bin'
        self.marker = self.work / 'ai-started'
        self.checkout = self.work / 'project' / 'main'
        self.workspace = self.work / 'project' / 'worktrees'
        self.tasks = self.workspace / 'tasks'
        self.config = self.home / '.config' / 'llmtool'
        self.pm_config = self.work / 'pm-config'
        self.claude_account = self.work / 'claude-account'
        self.pm_session = str(uuid.uuid4())
        self.base_sha = None
        self.task_id = None
        self.delegated = None
        # Built from nothing: no XDG folder, no llmtool switch, no sign-in and no
        # Git setting of the person who runs this reaches the copy.
        self.env = {'HOME': str(self.home), 'PATH': str(self.bin) + ':' + SYSTEM_PATH,
                    'TMPDIR': str(self.work / 'tmp'), 'LC_ALL': 'C.UTF-8', 'TERM': 'dumb',
                    'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
                    'GIT_TERMINAL_PROMPT': '0'}

    def steps(self):
        # It needs only a started Developer: a refused delivery-record is the
        # expected answer in a project, and a user goes on from there.
        until_push = (Step('advance-until-push', ('developer-start',),
                           self.advance_until_push),) if self.until_push else ()
        return (
            Step('build', (), self.build),
            Step('vendor-pyyaml', ('build',), self.vendor,
                 None if self.pyyaml else NO_YAML_ARCHIVE),
            Step('install', ('build',), self.install),
            Step('setup', ('install',), self.setup),
            Step('allow-worker', ('setup',), self.allow_worker),
            Step('git-project', (), self.git_project),
            Step('register-project', ('install', 'git-project'), self.register),
            Step('consent', ('register-project',), self.consent),
            Step('record-task', ('register-project',), self.record_task),
            Step('worktree', ('register-project',), self.worktree),
            Step('developer-start', ('record-task', 'worktree'), self.developer_start),
            Step('delivery-record', ('developer-start',), self.delivery_record),
            *until_push,
            Step('advance-to-pull-request', impossible=PUSH_NEEDS_NETWORK),
            Step('reviewer-start', ('advance-to-pull-request',)),
            Step('merge', ('advance-to-pull-request',)),
        )

    # Running commands.

    def command(self, argv, *, cwd=None, stdin='', env=None, answer=None):
        """Run one command to its end. Returns its exit code and its output.

        With ``answer`` the command gets a terminal, and the answer is typed once
        it has asked something.
        """
        argv = [str(part) for part in argv]
        master = slave = process = None
        output = self.work / 'output'
        try:
            with open(output, 'w+b') as stream:
                # Held, so that a signal never leaves a started command unknown.
                with self.signals.held():
                    given = subprocess.PIPE
                    if answer is not None:
                        master, slave = os.openpty()
                        given = slave
                        argv = [sys.executable, '-I', '-c', _ON_TERMINAL] + argv
                    process = subprocess.Popen(
                        argv, cwd=str(cwd or self.work), env=dict(self.env, **(env or {})),
                        stdin=given, stdout=stream if answer is None else slave,
                        stderr=subprocess.STDOUT if answer is None else slave,
                        start_new_session=True, umask=0o077)
                if answer is None:
                    process.communicate(stdin.encode(), timeout=COMMAND_LIMIT)
                else:
                    os.close(slave)
                    slave = None
                    self._type_answer(process, master, stream, answer)
                stream.seek(0)
                return process.returncode, stream.read(OUTPUT_LIMIT).decode('utf-8', 'replace')
        finally:
            if process is not None and process.returncode is None:
                _stop_process(process)
            for descriptor in (master, slave):
                if descriptor is not None:
                    os.close(descriptor)

    @staticmethod
    def _type_answer(process, master, stream, answer):
        end = time.monotonic() + COMMAND_LIMIT
        while time.monotonic() < end:
            ready, _, _ = select.select([master], [], [], 0.2)
            if ready:
                try:
                    data = os.read(master, 65536)
                except OSError:  # Linux: the other end of the terminal is closed.
                    data = b''
                if not data:
                    break
                stream.write(data)
                if answer is not None:
                    os.write(master, answer.encode() + b'\n')
                    answer = None
            elif process.poll() is not None:
                break
        process.wait(timeout=max(0, end - time.monotonic()))

    def python(self, *argv, **options):
        return self.command([sys.executable, '-I', '-B', *argv], **options)

    def llmtool(self, *argv, **options):
        """The installed copy, started as its launcher starts it."""
        return self.command([sys.executable, '-I', self.copy / 'python_bootstrap.py', *argv],
                            **options)

    def in_project(self, *argv, **options):
        """The copy for the project, called as the AI program of the PM calls it."""
        return self.llmtool(*argv, env={
            'LLMTOOL_PROJECT': PROJECT, 'CLAUDE_CONFIG_DIR': str(self.pm_config),
            'CLAUDE_CODE_SESSION_ID': self.pm_session}, **options)

    def git(self, *argv, cwd):
        status, text = self.command([GIT, *argv], cwd=cwd)
        if status != 0:
            raise RuntimeError('git')
        return text.strip()

    @staticmethod
    def answered(status, text, code=None):
        """The outcome of a command that says done with exit code 0."""
        if status == 0:
            return Outcome(DONE, status, code)
        return Outcome(REFUSED, status, fixed_code(text) or CODE_UNKNOWN)

    # The steps.

    def build(self):
        self.tree.parent.mkdir()
        status, text = self.python(self.source / 'npm' / 'build_tree.py', self.source, self.tree)
        return self.answered(status, text)

    def vendor(self):
        archive, digest = self.pyyaml
        status, text = self.python(
            self.source / 'npm' / 'vendor_yaml.py', archive, '--sha256', digest,
            '--vendor-dir', self.tree / 'python' / '_vendor')
        return self.answered(status, text)

    def install(self):
        npm = self.source / 'npm'
        for name in ('package.json', 'python_bootstrap.py'):
            shutil.copy(npm / name, self.tree / name)
        shutil.copytree(npm / 'bin', self.tree / 'bin')
        status, text = self.python(npm / 'pack_manifest.py', self.tree)
        if status == 0:
            shutil.copytree(self.tree, self.copy)
            status, text = self.llmtool('--version')
        return self.answered(status, text)

    def setup(self):
        given = self.work / 'setup.json'
        _write_json(given, _setup_document())
        planned, plan = self.llmtool('setup', '--plan', '--user-config', given, '--json')
        digest = re.search(r'"digest": *"([0-9a-f]{64})"', plan)
        if digest is None:
            return self.answered(planned or 1, plan)
        # A plan that cannot be applied may hold no code; the apply names one.
        status, text = self.llmtool('setup', '--apply', '--plan-digest', digest.group(1),
                                    '--user-config', given, '--json')
        if status == 0:
            workers = json.loads(self._policy().read_text(encoding='utf-8'))['workers']
            if any(row['dispatch'] != 'PAUSED' for row in workers.values()):
                return Outcome(REFUSED, status, 'WALK_WORKER_NOT_PAUSED')
        return self.answered(status, text)

    def _policy(self):
        return self.config / 'worker-dispatch.json'

    def allow_worker(self):
        """Write the local setting as its guide says and ask for its effect."""
        policy = json.loads(self._policy().read_text(encoding='utf-8'))
        policy['workers'][self.worker] = {
            'dispatch': 'ALLOWED', 'decided_by': 'User',
            'decided_at': datetime.date.today().isoformat(),
            'reason': 'Walk through an installed copy.', 'evidence': 'local-setting'}
        _write_json(self._policy(), policy)
        status, text = self.llmtool('dispatch-check', self.worker)
        return self.answered(status, text)

    def git_project(self):
        """Make the project, the bare repository that stands in for GitHub, and
        the two things that the install guide lets a user make by hand."""
        remote = self.work / 'github' / 'walk-project.git'
        for folder in (remote, self.checkout, self.tasks):
            folder.mkdir(parents=True)
        self.git('init', '--quiet', '--bare', '--initial-branch=main', '.', cwd=remote)
        self.git('init', '--quiet', '--initial-branch=main', '.', cwd=self.checkout)
        (self.checkout / CHANGED_FILE).write_text('A small project.\n', encoding='utf-8')
        self.git('add', CHANGED_FILE, cwd=self.checkout)
        self.git('-c', 'user.name=Example', '-c', 'user.email=example@example.invalid',
                 'commit', '--quiet', '-m', 'Start', cwd=self.checkout)
        self.git('push', '--quiet', remote, 'main', cwd=self.checkout)
        self.git('fetch', '--quiet', remote, 'main:refs/remotes/origin/main', cwd=self.checkout)
        self.git('remote', 'add', 'origin', ORIGIN, cwd=self.checkout)
        self.base_sha = self.git('rev-parse', 'HEAD', cwd=self.checkout)
        for name in ('.config/llmtool', '.config/gh-ai'):
            (self.home / name).mkdir(mode=0o700, parents=True, exist_ok=True)
        _write_json(self.config / 'owner-anchors.json', {
            'schema_version': 1, 'github_logins': {'owner': OWNER_LOGIN, 'ai': AI_LOGIN}})
        return Outcome(DONE)

    def register(self):
        given = self.work / 'project.json'
        _write_json(given, self._project_document())
        status, text = self.llmtool('project', 'register', PROJECT, '--plan', '--config', given)
        found = re.search(r'^plan_digest=([0-9a-f]{64})$', text, re.M)
        if status != 0 or found is None:
            return self.answered(status or 1, text)
        status, text = self.llmtool('project', 'register', PROJECT, '--apply', '--config', given,
                                    '--plan-digest', found.group(1))
        return self.answered(status, text)

    def _project_document(self):
        return {
            'canonical_root': str(self.checkout), 'workspace_root': str(self.workspace),
            'tasks_root': str(self.tasks),
            'repository': {'slug': SLUG, 'allowed_origins': [ORIGIN]},
            'target_branch': 'main',
            'github_identity': {'login': AI_LOGIN, 'user_id': AI_USER_ID},
            'permissions': {'worktree_write': True, 'branch_push': not self.until_push,
                            'pull_request_write': True, 'issue_write': True, 'merge': True},
            'ci_trust': None,
            'checks': [{'name': 'check', 'mode': 'local', 'command': ['true']}],
            'tools': {'git': None, 'gh_path': str(self.bin), 'lsof': None},
            'data_class': 'PUBLIC', 'allowed_providers': [self.route]}

    def consent(self):
        argv = ['consent', 'grant', PROJECT]
        pushes = () if self.until_push else ('branch_push',)
        for operation in (*pushes, 'pull_request_write', 'issue_write', 'merge'):
            argv += ['--operation', operation]
        status, text = self.llmtool(*argv, answer='yes ' + PROJECT)
        return self.answered(status, text)

    def record_task(self):
        response = {'schema_version': 1, 'summary': 'Add one line to the notes.',
                    'developer_assignment': {
                        'route': self.route, 'risk': 'LOW', 'goal': 'Add one line to the notes.',
                        'acceptance': ['The notes have one more line.']}}
        status, text = self.in_project(
            'task', 'record-pm', '--stdin-json', '--pm-session-id', self.pm_session,
            stdin=json.dumps({'request': 'Add one line to the notes.',
                              'response': json.dumps(response)}))
        if status == 0:
            self.task_id = json.loads(text)['task_id']
        return self.answered(status, text)

    def worktree(self):
        status, text = self.command([
            sys.executable, '-I',
            self.copy / 'python' / 'llmtool' / 'scripts' / 'd6_worktree_lifecycle.py',
            '--project', PROJECT, '--task-id', WORKTREE, '--agent-id', self.worker,
            '--session-ref', WORKTREE, '--lease-ref', WORKTREE, '--branch', BRANCH,
            '--base-sha', self.base_sha], cwd=self.checkout)
        return self.answered(status, text)

    def _give_claude_account(self):
        """The folder and the entry that the run sheet lets a user make by hand.

        The folder stays empty: the walk has no sign-in to put there.
        """
        self.claude_account.mkdir(mode=0o700)
        # A JSON string is also a quoted YAML string, whatever the path holds.
        folder = json.dumps(str(self.claude_account), ensure_ascii=False)
        with open(self.config / 'config.yaml', 'w', encoding='utf-8') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write('accounts:\n'
                         '  ' + CLAUDE_ACCOUNT + ':\n'
                         '    kind: claude\n'
                         '    config_dir: ' + folder + '\n'
                         'roles:\n'
                         '  ' + self.worker + ':\n'
                         '    account: ' + CLAUDE_ACCOUNT + '\n')

    def developer_start(self):
        """Done only when llmtool really started the stand-in for the AI."""
        if self.route == 'claude':
            self._give_claude_account()
        # llmtool starts a Claude Developer only in the direct mode; the OpenCode
        # route takes no mode.
        mode = ('--mode', 'direct') if self.route == 'claude' else ()
        status, text = self.in_project(
            'task', 'delegate', self.task_id, '--provider', self.route, *mode,
            '--selection-source', 'PM', '--executor-task', WORKTREE,
            '--read-path', CHANGED_FILE, '--write-path', CHANGED_FILE,
            '--acceptance', 'The notes have one more line.',
            '--egress-basis', 'A made-up public project.', cwd=self.tasks / WORKTREE)
        self.delegated = status, text
        if self._stand_in_started():
            return Outcome(DONE)  # The exit code belongs to the end of the run.
        return self.answered(status or 1, text)

    def _stand_in_started(self):
        """By its mark, or by its line where llmtool lets it write only that file."""
        if self.marker.exists():
            return True
        try:
            text = (self.tasks / WORKTREE / CHANGED_FILE).read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            return False
        return CHANGED_LINE in text

    def delivery_record(self):
        """The end of the run. llmtool names a missing record in its output, and
        else what the result still needs in ``missing_gates``."""
        status, text = self.delegated
        missing = re.search(r'\b[A-Z]+_SKILL_LEDGER_OUTCOME_UNKNOWN\b(?:: ' + _CODE + ')?', text)
        if missing is not None:
            return Outcome(REFUSED, status, missing.group(1) or 'SKILL_LEDGER_OUTCOME_UNKNOWN')
        gate = first_missing_gate(text)
        if gate is not None:
            return Outcome(REFUSED, status, fixed_code(gate) or CODE_UNKNOWN)
        outcome = self.answered(status, text)
        if outcome.code == CONSTANT_IN_VIEW:
            outcome.code = CODE_UNKNOWN
        return outcome

    def advance_until_push(self):
        """Done only when llmtool committed and recorded the change and then
        refused the push that the registered project does not permit."""
        status, text = self.in_project('task', 'advance', self.task_id)
        answer = next(json_answers(text), {})
        if answer.get('codes') == [PUSH_DENIED] and self._commit_recorded():
            return Outcome(DONE, status, PUSH_DENIED)
        return Outcome(REFUSED, status, fixed_code(text) or CODE_UNKNOWN)

    def _commit_recorded(self):
        """One new commit with the line of the stand-in, named by llmtool's record."""
        worktree = self.tasks / WORKTREE
        record = self.checkout / '.git' / 'llmtool-worktrees' / (WORKTREE + '.json')
        try:
            head = self.git('rev-parse', '--verify', 'HEAD', cwd=worktree)
            # One line for each new commit: the commit and its parents.
            new = self.git('rev-list', '--parents', self.base_sha + '..HEAD', cwd=worktree)
            notes = self.git('show', head + ':' + CHANGED_FILE, cwd=worktree)
            recorded = json.loads(record.read_text(encoding='utf-8'))['head_sha']
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            return False
        return (new == head + ' ' + self.base_sha and recorded == head and
                CHANGED_LINE.strip() in notes.splitlines())

    def make_stand_ins(self):
        """The programs, and the session file that the PM's AI program keeps for
        the folder it works in. Without that file no Task has a PM."""
        (self.work / 'tmp').mkdir(mode=0o700)
        folder = re.sub('[^A-Za-z0-9-]', '-', str(self.work))
        for path in (self.pm_config, self.pm_config / 'projects',
                     self.pm_config / 'projects' / folder):
            path.mkdir(mode=0o700)
        _write_json(path / (self.pm_session + '.jsonl'), {'type': 'stand-in'})
        self.bin.mkdir(mode=0o700)
        texts = dict.fromkeys(AI_PROGRAMS, (_STANDIN_AI + _ANSWERS[self.route]) % {
            'python': sys.executable, 'marker': str(self.marker),
            'changed': CHANGED_FILE, 'line': CHANGED_LINE})
        texts['gh'] = _STANDIN_GH % {
            'python': sys.executable, 'login': AI_LOGIN, 'user_id': AI_USER_ID,
            'slug': SLUG, 'repository_id': REPOSITORY_ID}
        for name, text in texts.items():
            path = self.bin / name
            path.write_text(text, encoding='utf-8')
            path.chmod(0o700)


def _stop_process(process):
    """End a command and its process group; llmtool ends what it started itself."""
    for number in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(OSError):
            os.killpg(process.pid, number)
        try:
            process.wait(timeout=STOP_LIMIT)
            return
        except subprocess.TimeoutExpired:
            continue


def _write_json(path, value):
    with open(path, 'w', encoding='utf-8') as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(value, stream)


def _setup_document():
    """The input of ``llmtool setup`` from the install guide, made-up names only."""
    def role(model):
        return {'default_model': model}

    return {
        'schema_version': 1,
        'repository': {'slug': SLUG, 'dispatch_issue': 1, 'dispatch_evidence_pr': 1},
        'policy': {'evidence_ref': ('https://github.com/' + SLUG + '/issues/' + '1' +
                                    '#issuecomment-1'),
                   'decided_at': datetime.date.today().isoformat()},
        'developer_routes': {
            'agy': {'default_model': 'gemini-example', 'default_effort': 'medium'},
            'claude': {'default_model': 'claude-example', 'default_effort': 'high'},
            'opencode': {'default_model': 'example-provider/claude-example',
                         'default_effort': 'medium'}},
        'roles': {'codex-reviewer': role('gpt-example'), 'claude-reviewer': role('claude-example'),
                  'agy-reviewer': role('claude-example'), 'codex-debug': role('gpt-example'),
                  'claude-debug': role('claude-example')},
        'single_ai_mode': False}


def walk(home, say, make_steps, user_ids=None):
    """Check the account, run the steps, and always take away what was made.

    ``make_steps(place, signals)`` prepares the walk and gives its steps.
    """
    try:
        check_account(home, user_ids or (os.getuid(), os.geteuid()))
    except NotStarted as refusal:
        say('not started: ' + refusal.code + '. ' + refusal.text)
        return EXIT_NOT_STARTED
    for line in NOTICE:
        say(line)
    signals = Signals()
    place = Place(home)
    result = EXIT_END
    try:
        try:
            signals.install()
            place.make()
            run_steps(make_steps(place, signals), say)
        finally:
            signals.ignore()
    except Interrupted as stop:
        result = 128 + stop.number
    except Exception:  # The text may name a path, so it is not shown.
        result = EXIT_NOT_STARTED
    finally:
        clean = place.clean_up()
        signals.restore()
    if result == EXIT_NOT_STARTED:
        say('not started: WALK_PREPARATION_FAILED.')
    elif result != EXIT_END:
        say('The walk was interrupted.')
    if not clean:
        say('clean-up incomplete: files of the walk are left in this account.')
        return result or EXIT_CLEAN_UP_INCOMPLETE
    say('The walk took away what it made.')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--route', choices=tuple(WORKERS), default=DEFAULT_ROUTE,
                        help='Developer route of the walk (default: %(default)s)')
    parser.add_argument('--until-push', action='store_true',
                        help='also run task advance once, in a project that permits no push: '
                             'up to the local commit and its record, without a push')
    parser.add_argument('--pyyaml-archive', type=Path,
                        help='PyYAML archive to put into the copy, as for a release build; '
                             'without it the copy uses the PyYAML of this Python')
    parser.add_argument('--pyyaml-sha256', help='SHA-256 of that archive')
    args = parser.parse_args(argv)
    if (args.pyyaml_archive is None) != (args.pyyaml_sha256 is None):
        parser.error('--pyyaml-archive and --pyyaml-sha256 belong together')
    pyyaml = None
    if args.pyyaml_archive is not None:
        pyyaml = args.pyyaml_archive.absolute(), args.pyyaml_sha256

    def make_steps(place, signals):
        source = Path(__file__).resolve().parents[1]
        prepared = Walk(source, place, signals, pyyaml, args.route,
                        until_push=args.until_push)
        prepared.make_stand_ins()
        return prepared.steps()

    def say(line):
        print(line, flush=True)

    os.umask(0o077)  # llmtool refuses folders that a group can write.
    return walk(account_home().resolve(), say, make_steps)


if __name__ == '__main__':
    sys.exit(main())
