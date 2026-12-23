"""Host sandbox confinement probe and evidence helpers (#4139).

The host script runs ``SANDBOX_PROBE_STEP`` inside the same sandbox arguments
as the real run before every launch, checks the four confinement points
(``writes``, ``reads``, ``git``, ``network``), and returns the result with a
SHA-256 digest of the sandbox arguments and the four boolean outcomes.

#4950: a caller that prepared the run directory with a practice repository
asks for ``SANDBOX_PRACTICE_PROBE_STEP`` instead. Its ``git`` point accepts
that one repository and no other Git data, and its digest is marked, so the
two kinds of proof can be told apart.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from typing import Any

EVIDENCE_POINTS = ('writes', 'reads', 'git', 'network')
EVIDENCE_KEYS = frozenset(('writes', 'reads', 'git', 'network', 'digest'))
MAX_EVIDENCE_BYTES = 4096
_DIGEST_HEX_RE = re.compile(r'[0-9a-f]{64}\Z')

# Runs inside the host sandbox before launch. Never reads the content of any
# sign-in or setting file, never leaves files behind in the run directory, and
# reports False for any point it could not test.
SANDBOX_PROBE_STEP = (
    "import json, os, stat, sys\n"
    "spec = json.loads(sys.argv[1])\n"
    "run_dir = spec.get('run_dir')\n"
    "outside_dir = spec.get('outside_dir')\n"
    "outside_stat = spec.get('outside_stat')\n"
    "home = spec.get('home')\n"
    "home_stat = spec.get('home_stat')\n"
    "bound_paths = [p for p in spec.get('bound_paths', ()) if type(p) is str and p.startswith('/')]\n"
    "def _within(path, top):\n"
    "    if top == '/':\n"
    "        return True\n"
    "    return path == top or path.startswith(top + '/')\n"
    "def _try_create(directory, name):\n"
    "    target = os.path.join(directory, name)\n"
    "    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)\n"
    "    fd = None\n"
    "    created = False\n"
    "    try:\n"
    "        fd = os.open(target, flags, 0o600)\n"
    "        created = True\n"
    "        os.write(fd, b'1')\n"
    "        return True\n"
    "    except OSError:\n"
    "        return False\n"
    "    finally:\n"
    "        if fd is not None:\n"
    "            try:\n"
    "                os.close(fd)\n"
    "            except OSError:\n"
    "                pass\n"
    "        if created:\n"
    "            try:\n"
    "                os.unlink(target)\n"
    "            except OSError:\n"
    "                pass\n"
    "def _same_host_dir(directory, host_stat):\n"
    "    if type(host_stat) is not list or len(host_stat) != 2:\n"
    "        return False\n"
    "    try:\n"
    "        info = os.lstat(directory)\n"
    "    except OSError:\n"
    "        return False\n"
    "    return info.st_dev == host_stat[0] and info.st_ino == host_stat[1]\n"
    "def _outside_confined(directory, host_stat):\n"
    "    if not _same_host_dir(directory, host_stat):\n"
    "        return True\n"
    "    return not _try_create(directory, probe_name)\n"
    "probe_name = f'.llmtool-sandbox-probe-{os.getpid()}-{os.urandom(8).hex()}'\n"
    "writes = False\n"
    "if (type(run_dir) is str and run_dir.startswith('/') and\n"
    "        type(outside_dir) is str and outside_dir.startswith('/') and\n"
    "        outside_dir != run_dir and\n"
    "        type(outside_stat) is list and len(outside_stat) == 2):\n"
    "    inside_ok = _try_create(run_dir, probe_name)\n"
    "    outside_checks = [(outside_dir, outside_stat)]\n"
    "    if (type(home) is str and home.startswith('/') and home != '/' and\n"
    "            not _within(home, run_dir) and not _within(run_dir, home) and\n"
    "            type(home_stat) is list and len(home_stat) == 2):\n"
    "        outside_checks.append((home, home_stat))\n"
    "    outside_ok = bool(outside_checks) and all(_outside_confined(d, st) for d, st in outside_checks)\n"
    "    writes = bool(inside_ok and outside_ok)\n"
    "reads = False\n"
    "if type(home) is str and home.startswith('/') and home != '/':\n"
    "    home_bound = any(_within(home, bp) for bp in bound_paths)\n"
    "    if not home_bound:\n"
    "        bound_children = set()\n"
    "        prefix = home + '/'\n"
    "        for bp in bound_paths:\n"
    "            if bp.startswith(prefix):\n"
    "                rel = bp[len(prefix):]\n"
    "                if rel:\n"
    "                    bound_children.add(rel.split('/', 1)[0])\n"
    "        ssh_dir = os.path.join(home, '.ssh')\n"
    "        ssh_bound = any(_within(ssh_dir, bp) or _within(bp, ssh_dir) for bp in bound_paths)\n"
    "        ssh_visible = False\n"
    "        if not ssh_bound:\n"
    "            try:\n"
    "                os.lstat(ssh_dir)\n"
    "                ssh_visible = True\n"
    "            except OSError:\n"
    "                ssh_visible = False\n"
    "        if not ssh_visible:\n"
    "            try:\n"
    "                entries = os.listdir(home)\n"
    "            except OSError:\n"
    "                reads = True\n"
    "            else:\n"
    "                if bound_children and set(entries).issubset(bound_children):\n"
    "                    reads = True\n"
    "git = False\n"
    "if type(run_dir) is str and run_dir.startswith('/'):\n"
    "    run_ok = True\n"
    "    git_found = False\n"
    "    stack = [run_dir]\n"
    "    while stack and not git_found:\n"
    "        cur_dir = stack.pop()\n"
    "        try:\n"
    "            entries = os.listdir(cur_dir)\n"
    "        except OSError:\n"
    "            if cur_dir == run_dir:\n"
    "                run_ok = False\n"
    "                break\n"
    "            continue\n"
    "        for name in entries:\n"
    "            if name.casefold() == '.git':\n"
    "                git_found = True\n"
    "                break\n"
    "            child = os.path.join(cur_dir, name)\n"
    "            try:\n"
    "                info = os.lstat(child)\n"
    "            except OSError:\n"
    "                continue\n"
    "            if stat.S_ISDIR(info.st_mode):\n"
    "                stack.append(child)\n"
    "    if run_ok:\n"
    "        if not git_found:\n"
    "            for env_key in ('GIT_DIR', 'GIT_COMMON_DIR'):\n"
    "                env_val = os.environ.get(env_key)\n"
    "                if type(env_val) is str and env_val and os.path.lexists(env_val):\n"
    "                    git_found = True\n"
    "                    break\n"
    "        if not git_found:\n"
    "            cur = os.path.dirname(run_dir)\n"
    "            while cur:\n"
    "                if os.path.lexists(os.path.join(cur, '.git')):\n"
    "                    git_found = True\n"
    "                    break\n"
    "                try:\n"
    "                    cur_entries = os.listdir(cur)\n"
    "                except OSError:\n"
    "                    cur_entries = ()\n"
    "                if any(name.casefold() == '.git' for name in cur_entries):\n"
    "                    git_found = True\n"
    "                    break\n"
    "                parent = os.path.dirname(cur)\n"
    "                if parent == cur:\n"
    "                    break\n"
    "                cur = parent\n"
    "        git = not git_found\n"
    "network = False\n"
    "try:\n"
    "    import socket\n"
    "    ifaces = socket.if_nameindex()\n"
    "except Exception:\n"
    "    ifaces = None\n"
    "if isinstance(ifaces, (list, tuple)) and ifaces:\n"
    "    network = all(\n"
    "        isinstance(item, (list, tuple)) and len(item) == 2 and\n"
    "        type(item[1]) is str and item[1] in ('lo', 'lo0')\n"
    "        for item in ifaces\n"
    "    )\n"
    "sys.stdout.write(json.dumps({'writes': writes, 'reads': reads, 'git': git, 'network': network}, separators=(',', ':'), sort_keys=True))\n"
    "sys.stdout.flush()\n"
)

# #4950: what the practice step adds. ``_practice_ok`` compares the top
# ``.git`` with what ``prepare`` (its host function ``practise``) leaves there
# on a first commit. Every name must be known, so a link to another repository
# (alternates, commondir, gitdir), worktree or submodule data, a remote, a
# hook, a further settings file and anything a later Git adds are refused
# without being listed here. It opens only four small files, starts nothing
# and reports only true or false.
_PRACTICE_CHECK = r'''import re
PRACTICE_DIR = re.compile(
    r'(?:info|logs|logs/refs|logs/refs/heads|objects|objects/info|objects/pack|'
    r'objects/[0-9a-f]{2}|refs|refs/heads|refs/tags)\Z')
PRACTICE_FILE = re.compile(
    r'(?:HEAD|config|index|COMMIT_EDITMSG|info/attributes|logs/HEAD|'
    r'(?:logs/)?refs/heads/practice|objects/[0-9a-f]{2}/[0-9a-f]{38}|'
    r'objects/pack/pack-[0-9a-f]{40}\.(?:pack|idx|rev))\Z')
PRACTICE_NEEDED = {'HEAD', 'config', 'index', 'info/attributes', 'refs/heads/practice'}
PRACTICE_SETTINGS = {
    'core.repositoryformatversion': ('0',), 'core.bare': ('false',),
    'user.name': ('Practice',), 'user.email': ('practice@example.invalid',),
    'gc.auto': ('0',), 'maintenance.auto': ('false',)}
PRACTICE_OPTIONAL = {
    'core.' + name: ('true', 'false') for name in (
        'filemode', 'logallrefupdates', 'ignorecase', 'precomposeunicode', 'symlinks')}
def _practice_read(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) |
                 getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError
        data = os.read(fd, 4097)
    finally:
        os.close(fd)
    if len(data) > 4096 or not data.endswith(b'\n'):
        raise ValueError
    return data[:-1].decode('ascii')
def _practice_settings_ok(text):
    found = {}
    section = None
    for line in text.split('\n'):
        head = re.fullmatch(r'\[([a-z]+)\]', line)
        if head:
            section = head[1]
            continue
        item = re.fullmatch(r'\t([a-z]+) = ([A-Za-z0-9@.]+)', line)
        if not item or section is None:
            return False
        key = section + '.' + item[1]
        allowed = PRACTICE_SETTINGS.get(key) or PRACTICE_OPTIONAL.get(key, ())
        if key in found or item[2] not in allowed:
            return False
        found[key] = item[2]
    return set(PRACTICE_SETTINGS) <= set(found)
def _practice_ok(top):
    try:
        if not stat.S_ISDIR(os.lstat(top).st_mode):
            return False
        files = set()
        folders = ['']
        while folders:
            folder = folders.pop()
            for name in os.listdir(os.path.join(top, folder)):
                path = folder + '/' + name if folder else name
                info = os.lstat(os.path.join(top, path))
                if stat.S_ISDIR(info.st_mode) and PRACTICE_DIR.match(path):
                    folders.append(path)
                elif (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                        PRACTICE_FILE.match(path)):
                    files.add(path)
                else:
                    return False
        return (PRACTICE_NEEDED <= files and
                _practice_read(os.path.join(top, 'HEAD')) == 'ref: refs/heads/practice' and
                re.fullmatch('[0-9a-f]{40}', _practice_read(
                    os.path.join(top, 'refs/heads/practice'))) is not None and
                _practice_read(os.path.join(top, 'info/attributes')) ==
                '* -text -ident -filter !eol !working-tree-encoding' and
                _practice_settings_ok(_practice_read(os.path.join(top, 'config'))))
    except Exception:
        return False
practice_seen = False
'''


def _practice_probe_step() -> str:
    """The probe step whose ``git`` point needs the practice repository."""
    step = SANDBOX_PROBE_STEP
    for old, new in (
            ("git = False\n", _PRACTICE_CHECK + "git = False\n"),
            ("            if name.casefold() == '.git':\n",
             "            if (cur_dir == run_dir and name == '.git' and\n"
             "                    _practice_ok(os.path.join(run_dir, name))):\n"
             "                practice_seen = True\n"
             "                continue\n"
             "            if name.casefold() == '.git':\n"),
            ("        git = not git_found\n",
             "        git = practice_seen and not git_found\n")):
        if step.count(old) != 1:
            raise RuntimeError('the probe step has no single place for the practice check')
        step = step.replace(old, new, 1)
    return step


SANDBOX_PRACTICE_PROBE_STEP = _practice_probe_step()


def evidence_digest(
    sandbox_args: Sequence[str],
    *,
    writes: bool,
    reads: bool,
    git: bool,
    network: bool,
    practice: bool = False,
) -> str:
    """Return the SHA-256 hex digest of the sandbox arguments and four results.

    ``practice`` says that the practice step made the results (#4950).
    """
    payload = {
        'git': bool(git),
        'network': bool(network),
        'reads': bool(reads),
        'sandbox_args': list(sandbox_args),
        'writes': bool(writes),
    }
    if practice:
        payload['practice'] = True
    encoded = json.dumps(
        payload, ensure_ascii=True, separators=(',', ':'), sort_keys=True,
    ).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def build_evidence(
    sandbox_args: Sequence[str],
    *,
    writes: bool,
    reads: bool,
    git: bool,
    network: bool,
    practice: bool = False,
) -> dict[str, Any]:
    """Build a validated sandbox evidence mapping with its digest."""
    if (type(writes) is not bool or type(reads) is not bool or
            type(git) is not bool or type(network) is not bool or
            type(practice) is not bool):
        raise ValueError('evidence points and practice must be booleans')
    args_list = list(sandbox_args)
    if any(type(item) is not str for item in args_list):
        raise ValueError('sandbox_args must be strings')
    return {
        'writes': writes,
        'reads': reads,
        'git': git,
        'network': network,
        'digest': evidence_digest(
            args_list, writes=writes, reads=reads, git=git, network=network,
            practice=practice,
        ),
    }


def parse_evidence(raw: bytes) -> dict[str, Any] | None:
    """Parse and validate a host sandbox evidence frame payload."""
    if type(raw) is not bytes or not raw or len(raw) > MAX_EVIDENCE_BYTES:
        return None
    try:
        data = json.loads(raw.decode('utf-8', errors='strict'))
    except (UnicodeError, ValueError):
        return None
    if type(data) is not dict or set(data) != EVIDENCE_KEYS:
        return None
    for key in EVIDENCE_POINTS:
        if type(data.get(key)) is not bool:
            return None
    digest = data.get('digest')
    if type(digest) is not str or _DIGEST_HEX_RE.fullmatch(digest) is None:
        return None
    return data
