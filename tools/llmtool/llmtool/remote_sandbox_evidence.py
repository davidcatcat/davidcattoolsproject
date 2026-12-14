"""Host sandbox confinement probe and evidence helpers (#4139).

The host script runs ``SANDBOX_PROBE_STEP`` inside the same sandbox arguments
as the real run before every launch, checks the four confinement points
(``writes``, ``reads``, ``git``, ``network``), and returns the result with a
SHA-256 digest of the sandbox arguments and the four boolean outcomes.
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
    "def _net_family_confined(socket_mod, family_name, target):\n"
    "    family = getattr(socket_mod, family_name, None)\n"
    "    if family is None:\n"
    "        return False\n"
    "    sock = None\n"
    "    try:\n"
    "        sock = socket_mod.socket(family, socket_mod.SOCK_DGRAM)\n"
    "        sock.settimeout(1.0)\n"
    "    except Exception:\n"
    "        if sock is not None:\n"
    "            try:\n"
    "                sock.close()\n"
    "            except OSError:\n"
    "                pass\n"
    "        return False\n"
    "    try:\n"
    "        sock.connect(target)\n"
    "        return False\n"
    "    except OSError:\n"
    "        return True\n"
    "    except Exception:\n"
    "        return False\n"
    "    finally:\n"
    "        try:\n"
    "            sock.close()\n"
    "        except OSError:\n"
    "            pass\n"
    "network = False\n"
    "try:\n"
    "    import socket\n"
    "except Exception:\n"
    "    socket = None\n"
    "if socket is not None:\n"
    "    network = (\n"
    "        _net_family_confined(socket, 'AF_INET', ('192.0.2.1', 80)) and\n"
    "        _net_family_confined(socket, 'AF_INET6', ('2001:db8::1', 80))\n"
    "    )\n"
    "sys.stdout.write(json.dumps({'writes': writes, 'reads': reads, 'git': git, 'network': network}, separators=(',', ':'), sort_keys=True))\n"
    "sys.stdout.flush()\n"
)


def evidence_digest(
    sandbox_args: Sequence[str],
    *,
    writes: bool,
    reads: bool,
    git: bool,
    network: bool,
) -> str:
    """Return the SHA-256 hex digest of the sandbox arguments and four results."""
    payload = {
        'git': bool(git),
        'network': bool(network),
        'reads': bool(reads),
        'sandbox_args': list(sandbox_args),
        'writes': bool(writes),
    }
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
) -> dict[str, Any]:
    """Build a validated sandbox evidence mapping with its digest."""
    if (type(writes) is not bool or type(reads) is not bool or
            type(git) is not bool or type(network) is not bool):
        raise ValueError('evidence points must be booleans')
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
