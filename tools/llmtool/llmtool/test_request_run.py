"""Supervisor side of one advisory test request (#4199)."""

import base64
import json
import math
import time

from . import remote_developer_run as developer
from . import test_output_excerpts

__all__ = ['run_test_request']


def _snapshot(dirs, place, directory, sha, timeout, bounds, transport, practice):
    # The end-of-run collect wrapper removes the directory on errors. Use
    # only its read operation and answer parser while the run is still live.
    target = dirs._target(place['user'], place['host'])
    base = place.get('base', dirs._DEFAULT_BASE)
    repo = place['repo_path']
    if (not target or not dirs._directory_ok(base, directory)
            or not dirs._absolute(repo) or not dirs._SHA.fullmatch(sha)
            or not all(dirs._count(n, 1) for n in bounds)
            or type(practice) is not bool):
        raise dirs._Refused(dirs.ARGUMENT_INVALID)
    _, total, count = bounds
    limit = (dirs._SMALL_ANSWER_LIMIT + count * dirs._ENTRY_ANSWER_BYTES
             + 4 * (total // 3 + count + 1))
    words = ['collect', str(timeout), base, directory, repo, sha, *map(str, bounds),
             *dirs._practice_words(practice)]
    answer = dirs._call(target, words, timeout, limit, transport)
    return dirs._parse_entries(answer, *bounds, practice)


def _screen(text):
    return '' if test_output_excerpts._emitted_json_sensitive(text) else text


def _commands(commands):
    if not isinstance(commands, (list, tuple)) or not commands:
        raise ValueError
    result = []
    for command in commands:
        argv, cwd = command['argv'], command['cwd']
        if (not isinstance(argv, (list, tuple)) or not argv or not argv[0]
                or any(type(arg) is not str or '\0' in arg for arg in argv)
                or type(cwd) is not str or '\0' in cwd
                or (cwd != '.' and any(p in ('', '.', '..') for p in cwd.split('/')))):
            raise ValueError
        result.append((list(argv), cwd))
    return result


# Only fixed words reach the SSH command line. The screened files and
# supervisor-owned argv travel as data on stdin. Never follow a tree link
# when applying a file, removing a path or selecting a working directory.
_PROGRAM = r'''
import base64, json, os, signal, subprocess, sys, time
from pathlib import Path

def folder(root, parts, create=False):
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ValueError
        if create:
            current.mkdir(exist_ok=True)
        if not current.is_dir():
            raise ValueError
    return current

def main():
    if os.geteuid() == 0:
        raise ValueError
    deadline = time.monotonic() + int(sys.argv[2])
    root = Path(sys.argv[3])
    if root.parent.is_symlink() or root.is_symlink() or not root.is_dir():
        raise ValueError
    changes, commands = json.loads(base64.b64decode(DATA))
    for name, encoded, executable in changes:
        parts = name.split('/')
        parent = folder(root, parts[:-1], encoded is not None)
        path = parent / parts[-1]
        if encoded is None:
            if path.is_dir() and not path.is_symlink():
                path.rmdir()
            else:
                path.unlink()
        else:
            path.unlink(missing_ok=True)
            with path.open('xb') as stream:
                stream.write(base64.b64decode(encoded, validate=True))
                os.fchmod(stream.fileno(), 0o755 if executable else 0o644)

    output = bytearray()
    env = dict(PATH=os.defpath, HOME=str(root), TMPDIR=str(root), LANG='C.UTF-8')
    for argv, cwd in commands:
        if root.parent.is_symlink() or root.is_symlink():
            raise ValueError
        work = folder(root, Path(cwd).parts)
        if time.monotonic() >= deadline:
            raise TimeoutError
        with subprocess.Popen(argv, cwd=work, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              start_new_session=True) as child:
            try:
                data, _ = child.communicate(timeout=deadline - time.monotonic())
            finally:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            output.extend(data)
            if child.returncode:
                break
    return dict(ok=True, status=child.returncode,
                output=base64.b64encode(output).decode('ascii'))

try:
    result = main()
except Exception:
    result = dict(ok=False, code='HOST_FAILED')
print(json.dumps(result))
'''


def _execute(dirs, place, directory, entries, commands, timeout, transport):
    changes = [(e['path'], None if e['status'] == 'removed' else
                base64.b64encode(e['content']).decode('ascii'), e.get('executable'))
               for e in entries]
    data = base64.b64encode(json.dumps([changes, commands]).encode())
    program = f'DATA = {data!r}\n' + _PROGRAM
    target = dirs._target(place['user'], place['host'])
    reply = dirs._call(target, ['tests', str(timeout), directory], timeout,
                       float('inf'), transport, script=program)
    if set(reply) != {'ok', 'status', 'output'} or type(reply['status']) is not int:
        raise dirs._Refused(dirs.ANSWER_MALFORMED)
    return reply['status'], base64.b64decode(reply['output'], validate=True)


def run_test_request(*, head_sha, run_place, directory, write_paths, test_commands,
                     test_place, timeout, limit, dirs, summarize, history_files=None,
                     run_transport=None, test_transport=None, practice=False,
                     max_file_bytes=developer._DEFAULT_MAX_FILE_BYTES,
                     max_total_bytes=developer._DEFAULT_MAX_TOTAL_BYTES,
                     max_entries=developer._DEFAULT_MAX_ENTRIES):
    """Return (response, record pair) or (fixed refusal code, None).

    The trusted supervisor supplies the #3718 directory module as dirs and
    test_request_record.summarize_test_request as summarize. Each SSH place
    supplies user, host, repo_path and optionally base. Use a dedicated test
    account isolated from the run and from credentials. The supervisor owns
    serialization and supplies the remaining wall budget in seconds.

    practice (#4950) says that the run's own directory was prepared with a
    practice repository: exactly that one is left out of the files read from
    it. The fresh directory in which the tests run never gets one.
    """
    try:
        if not dirs._count(timeout, 1) or type(limit) is not int or limit <= 0:
            return dirs.ARGUMENT_INVALID, None
        deadline = time.monotonic() + timeout

        def remaining():
            seconds = math.ceil(deadline - time.monotonic())
            if seconds < 1:
                raise dirs._Refused(dirs.SSH_TIMEOUT)
            return seconds

        commands = _commands(test_commands)
        bounds = max_file_bytes, max_total_bytes, max_entries
        screen = developer.remote_run_result
        code, _ = screen.check_returned_set([], write_paths, *bounds)
        if code != screen.REMOTE_RESULT_ACCEPTED:
            return code, None
        sizes = []
        if history_files is not None:
            if not developer._valid_history_files(history_files):
                return dirs.ARGUMENT_INVALID, None
            sizes = list(map(len, history_files.values()))
        collection = (max([max_file_bytes, *sizes]), max_total_bytes + sum(sizes),
                      max_entries + len(sizes))
        entries = _snapshot(dirs, run_place, directory, head_sha, remaining(),
                            collection, run_transport, practice)
        if history_files is not None:
            entries, unchanged = developer._split_history(entries, history_files)
            if not unchanged:
                return developer.REMOTE_HISTORY_CHANGED, None
        code, _ = screen.check_returned_set(
            developer._to_screen_entries(entries), write_paths, *bounds)
        if code != screen.REMOTE_RESULT_ACCEPTED:
            return code, None

        host = test_place['host']
        connection = dict(user=test_place['user'], host=host,
                          base=test_place.get('base', dirs._DEFAULT_BASE),
                          transport=test_transport)
        # prepare owns nonce-checked cleanup even if its reply is lost.
        prepared = dirs.prepare(**connection, repo_path=test_place['repo_path'],
                                sha=head_sha, ref=head_sha, timeout=remaining())
        if not prepared['ok']:
            if prepared.get('removal') not in (None, 'REMOVED', 'ALREADY_GONE'):
                return developer.REMOTE_REMOVAL_UNCONFIRMED, None
            return prepared['code'], None
        work = prepared['directory']
        try:
            status, output = _execute(dirs, test_place, work, entries, commands,
                                      remaining(), test_transport)
        finally:
            removed = dirs.remove(**connection, directory=work,
                                  timeout=max(1, math.ceil(deadline - time.monotonic())))
            if not removed['ok']:
                raise dirs._Refused(developer.REMOTE_REMOVAL_UNCONFIRMED)

        def excerpt(tail):
            return '' if host.casefold() in tail.casefold() else _screen(tail)

        return summarize(status, output, limit, excerpt)
    except dirs._Refused as exc:
        return exc.code, None
    except Exception:
        return 'TEST_REQUEST_FAILED', None
