"""#2793 A13.2: run one declared check at one exact commit on the user's own host.

``run_remote_check`` is the runner behind a check with the mode ``remote``.
The merge step uses it: ``task_advance`` runs a project's declared remote
checks through ``project_remote_checks``, one call for each check that is
still to run. The host does not shield itself from the command: it is the
user's own host and the user's own declared command, which runs there with
everything the login user may read and write. The private home and the short
environment narrow what a check sees by default; they do not contain it.

One call is a fixed series of SSH calls, each made through the call function
of ``remote_run_dir`` (same options, same small environment of the ssh
process, a fixed host program on standard input, an injectable transport):

1. ``remote_run_dir.prepare`` makes a fresh private directory with the commit;
2. the host program below runs the command in it and answers how it ended;
3. only when step 2 gave no finished answer: the same program is asked to end
   a command that may still run (its connection was lost) and to delete the
   private folders;
4. ``remote_run_dir.remove`` takes the directory away, always.

The command and its limits travel as one base64 word in the program text on
standard input. They are in no argument list of ssh and no shell reads them.
On the host the command is started directly, as the login user (root is
refused), in its own process group, with standard input closed and with only
``PATH``, ``HOME`` and ``TMPDIR`` set. ``HOME`` and ``TMPDIR`` are new empty
folders in ``check``, beside the directory with the files of the commit. The
host program keeps the time limit itself and ends the whole process group, so
a lost connection leaves no check running past its limit. A process that
leaves the group on purpose is not followed.

The answer holds an exit code or "time limit", the duration, and a digest and
byte counts for each stream; never output text. It counts only when it is
well formed and carries the commit and the random word of this call.

A command that ends with any exit code, or at its time limit, is a result.
Everything else raises ``RemoteCheckError`` with one fixed code and no other
detail. A directory that could not be taken away is
``REMOTE_CHECK_CLEANUP_FAILED``, also when the check itself had ended or
another refusal came first. One exception: when ``prepare`` and the removal it
attempts fail for the same reason, such as a host that is not reached, the
code names that reason, because no directory is known to exist. There is no
second try, no other host and no run on the own machine.
"""

import base64
import json
import math
import re

from . import local_check_runner, remote_run_dir
from .local_check_runner import STATUS_EXITED, STATUS_TIMEOUT, LocalCheckResult, StreamDigest

__all__ = [
    'MAX_COMMAND_BYTES',
    'REMOTE_CHECK_ANSWER_INVALID',
    'REMOTE_CHECK_ANSWER_TOO_LARGE',
    'REMOTE_CHECK_CLEANUP_FAILED',
    'REMOTE_CHECK_COMMIT_UNAVAILABLE',
    'REMOTE_CHECK_HOST_UNREACHABLE',
    'REMOTE_CHECK_INPUT_INVALID',
    'REMOTE_CHECK_INTERNAL',
    'REMOTE_CHECK_PREPARE_FAILED',
    'REMOTE_CHECK_RUN_FAILED',
    'REMOTE_CHECK_START_FAILED',
    'REMOTE_EXECUTION_MODE',
    'RemoteCheckError',
    'run_remote_check',
]

REMOTE_EXECUTION_MODE = 'remote'

REMOTE_CHECK_INPUT_INVALID = 'REMOTE_CHECK_INPUT_INVALID'
REMOTE_CHECK_HOST_UNREACHABLE = 'REMOTE_CHECK_HOST_UNREACHABLE'
REMOTE_CHECK_COMMIT_UNAVAILABLE = 'REMOTE_CHECK_COMMIT_UNAVAILABLE'
REMOTE_CHECK_PREPARE_FAILED = 'REMOTE_CHECK_PREPARE_FAILED'
REMOTE_CHECK_START_FAILED = 'REMOTE_CHECK_START_FAILED'
REMOTE_CHECK_RUN_FAILED = 'REMOTE_CHECK_RUN_FAILED'
REMOTE_CHECK_ANSWER_INVALID = 'REMOTE_CHECK_ANSWER_INVALID'
REMOTE_CHECK_ANSWER_TOO_LARGE = 'REMOTE_CHECK_ANSWER_TOO_LARGE'
REMOTE_CHECK_CLEANUP_FAILED = 'REMOTE_CHECK_CLEANUP_FAILED'
REMOTE_CHECK_INTERNAL = 'REMOTE_CHECK_INTERNAL'

_REFUSAL_CODES = frozenset((
    REMOTE_CHECK_INPUT_INVALID,
    REMOTE_CHECK_HOST_UNREACHABLE,
    REMOTE_CHECK_COMMIT_UNAVAILABLE,
    REMOTE_CHECK_PREPARE_FAILED,
    REMOTE_CHECK_START_FAILED,
    REMOTE_CHECK_RUN_FAILED,
    REMOTE_CHECK_ANSWER_INVALID,
    REMOTE_CHECK_ANSWER_TOO_LARGE,
    REMOTE_CHECK_CLEANUP_FAILED,
    REMOTE_CHECK_INTERNAL,
))

# Codes of remote_run_dir that mean the same in every step; any other code is
# the failure code of the step that met it.
_COMMON_CODES = {
    remote_run_dir.CONNECTION_FAILED: REMOTE_CHECK_HOST_UNREACHABLE,
    remote_run_dir.SSH_TIMEOUT: REMOTE_CHECK_HOST_UNREACHABLE,
    remote_run_dir.ANSWER_MALFORMED: REMOTE_CHECK_ANSWER_INVALID,
    remote_run_dir.ANSWER_TOO_LARGE: REMOTE_CHECK_ANSWER_TOO_LARGE,
}
_PREPARE_CODES = {
    **_COMMON_CODES,
    remote_run_dir.ARGUMENT_INVALID: REMOTE_CHECK_INPUT_INVALID,
    'COMMIT_UNAVAILABLE': REMOTE_CHECK_COMMIT_UNAVAILABLE,
    'COMMIT_MISMATCH': REMOTE_CHECK_COMMIT_UNAVAILABLE,
}
# What prepare reports of its own removal when this call left nothing behind:
# no call was made, the directory is gone, or it is another call's directory.
_NOTHING_LEFT = (None, 'REMOVED', 'ALREADY_GONE', remote_run_dir.DIRECTORY_REFUSED)
# What the host program may answer instead of a finished run.
_HOST_STATES = {
    'START_FAILED': REMOTE_CHECK_START_FAILED,
    'CLEANUP_FAILED': REMOTE_CHECK_CLEANUP_FAILED,
    'RUN_FAILED': REMOTE_CHECK_RUN_FAILED,
}

# Seconds. The first and the last bound the steps around the command. The
# second is what the call that runs the command may take beyond the command's
# own limit, which the host keeps.
_PREPARE_SECONDS = 600
_ANSWER_SECONDS = 120
_CLEANUP_SECONDS = 120
_ANSWER_LIMIT = 4096
# The encoded order (command, limits, commit); far above any real command.
MAX_COMMAND_BYTES = 256 * 1024
# prepare still checks a ref but gets the commit by its id.
_REF = 'HEAD'
_SHA256 = re.compile(r'[0-9a-f]{64}\Z')

# The fixed host program: `python3 -I -X utf8 - run|clean <base> <directory>`.
# For `run`, one line before it binds CHECK_INPUT (see _program).
_HOST_SCRIPT = r'''import base64,fcntl,hashlib,json,os,re,shutil,signal,stat,subprocess,sys,threading,time
CHECK_INPUT=globals().get("CHECK_INPUT")
ABS=re.compile(r"/[A-Za-z0-9._/-]{1,512}\Z")
NAME=re.compile(r"llmtool-run-dir\.[0-9a-f]{32}/files\Z")
MAGIC=b"llmtool-run-dir v1\n"
SEARCH_PATH="/usr/bin:/bin:/usr/sbin:/sbin"
CLOEXEC=getattr(os,"O_CLOEXEC",0)
TICK=0.05
SETTLE=2.0
CLEAN_WAIT=60.0
HALT=[]


class Fail(Exception):
    def __init__(self,state):
        Exception.__init__(self,state)
        self.state=state


def private(path):
    info=os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid():
        raise Fail("RUN_FAILED")


def prepared(top):
    """Refuse unless top is a directory remote_run_dir's prepare made."""
    private(top)
    fd=os.open(top+"/marker",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|CLOEXEC)
    try:
        if os.fstat(fd).st_uid!=os.getuid() or not os.read(fd,257).startswith(MAGIC):
            raise Fail("RUN_FAILED")
    finally:
        os.close(fd)


def hold(top,wait,stop=None):
    """Lock top until this program ends; ask a running check to stop meanwhile."""
    fd=os.open(top,os.O_RDONLY|os.O_NOFOLLOW|getattr(os,"O_DIRECTORY",0)|CLOEXEC)
    end=time.monotonic()+wait
    while True:
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return
        except BlockingIOError:
            pass
        if time.monotonic()>=end:
            raise Fail("RUN_FAILED")
        if stop is not None:
            try:
                os.close(os.open(stop,os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW|CLOEXEC,0o600))
            except OSError:
                pass
        time.sleep(TICK)


def erase(place):
    try:
        private(place)
        os.chmod(place,0o700)
        for root,dirs,names in os.walk(place):
            for name in dirs:
                child=os.path.join(root,name)
                if stat.S_ISDIR(os.lstat(child).st_mode):
                    os.chmod(child,0o700)
        shutil.rmtree(place)
    except (OSError,Fail):
        raise Fail("CLEANUP_FAILED")


class Stream:
    """Digest of the first ``bound`` bytes of one pipe, and a count of all."""

    def __init__(self,pipe,bound):
        self.pipe,self.bound=pipe,bound
        self.hash,self.seen,self.kept=hashlib.sha256(),0,0
        self.lock=threading.Lock()
        self.thread=threading.Thread(target=self.consume,daemon=True)
        self.thread.start()

    def consume(self):
        while True:
            try:
                chunk=os.read(self.pipe.fileno(),65536)
            except OSError:
                return
            if not chunk:
                return
            with self.lock:
                part=chunk[:self.bound-self.kept]
                self.hash.update(part)
                self.seen+=len(chunk)
                self.kept+=len(part)

    def facts(self):
        with self.lock:
            return {"sha256":self.hash.hexdigest(),"seen":self.seen,"read":self.kept}


def end_group(proc):
    """Kill the process group and wait, within a bound, until it is empty."""
    end=time.monotonic()+SETTLE
    while True:
        try:
            os.killpg(proc.pid,signal.SIGKILL)
        except OSError:
            break
        proc.wait()
        if time.monotonic()>=end:
            break
        time.sleep(TICK)
    proc.wait()


def limit_reached(end):
    return time.monotonic()>=end


def supervise(argv,files,home,scratch,stop,limit,bound):
    started=time.monotonic()
    end=started+limit
    try:
        proc=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE,cwd=files,start_new_session=True,
                              env={"PATH":SEARCH_PATH,"HOME":home,"TMPDIR":scratch})
    except (OSError,ValueError):
        raise Fail("START_FAILED")
    timed=False
    try:
        streams=[Stream(proc.stdout,bound),Stream(proc.stderr,bound)]
        # As for a local check, the run is over when the command has ended and
        # nobody holds its output streams any more.
        while True:
            busy=[item.thread for item in streams if item.thread.is_alive()]
            if proc.poll() is not None and not busy:
                break
            if limit_reached(end):
                timed=True
                break
            if HALT or os.path.lexists(stop):
                raise Fail("RUN_FAILED")
            if proc.returncode is None:
                try:
                    proc.wait(timeout=TICK)
                except subprocess.TimeoutExpired:
                    pass
            else:
                busy[0].join(TICK)
    finally:
        end_group(proc)
    drained=time.monotonic()+SETTLE
    for item in streams:
        item.thread.join(max(0.0,drained-time.monotonic()))
    return {"state":"TIMEOUT" if timed else "EXITED",
            "exit_code":None if timed else proc.returncode,
            "duration":float(time.monotonic()-started),
            "stdout":streams[0].facts(),"stderr":streams[1].facts()}


def run(top,files,order):
    prepared(top)
    private(files)
    hold(top,0.0)
    if set(os.listdir(top))!={"marker","files"}:
        raise Fail("RUN_FAILED")
    place=top+"/check"
    os.mkdir(place,0o700)
    try:
        folders=[place+"/home",place+"/tmp"]
        for folder in folders:
            os.mkdir(folder,0o700)
            os.chmod(folder,0o700)
        return supervise(order["argv"],files,folders[0],folders[1],place+"/stop",
                         order["limit"],order["bound"])
    finally:
        erase(place)


def clean(top):
    if os.path.lexists(top):
        prepared(top)
        hold(top,CLEAN_WAIT,top+"/check/stop")
        if os.path.lexists(top+"/check"):
            erase(top+"/check")
    return {"state":"CLEAN"}


def main(op,base,directory):
    if (os.geteuid()==0 or ABS.fullmatch(base) is None or
            any(part in ("",".","..") for part in base.split("/")[1:]) or
            not directory.startswith(base+"/") or
            NAME.fullmatch(directory[len(base)+1:]) is None):
        raise Fail("RUN_FAILED")
    top=os.path.dirname(directory)
    if op=="clean":
        return clean(top)
    if op!="run":
        raise Fail("RUN_FAILED")
    # A handler, not "ignore": the command must not inherit an ignored signal.
    for number in (signal.SIGHUP,signal.SIGTERM):
        signal.signal(number,lambda *_:HALT.append(1))
    return run(top,directory,order)


order=json.loads(base64.b64decode(CHECK_INPUT)) if CHECK_INPUT else {}
try:
    reply=main(*sys.argv[1:])
except Fail as exc:
    reply={"state":exc.state}
except Exception:
    reply={"state":"RUN_FAILED"}
reply.update(ok=True,nonce=order.get("nonce"),commit=order.get("commit"))
sys.stdout.write(json.dumps(reply,separators=(",",":"),sort_keys=True))
sys.stdout.flush()
'''


class RemoteCheckError(ValueError):
    """Refusal with one fixed code; it never carries a caller or host value."""

    def __init__(self, code):
        if type(code) is not str or code not in _REFUSAL_CODES:
            code = REMOTE_CHECK_INTERNAL
        self.code = code
        super().__init__(code)


def _program(order):
    """The host program with ``order`` bound in one line before it, or None.

    The word holds only base64 characters, so it cannot end its string.
    """
    try:
        data = json.dumps(order, ensure_ascii=False).encode('utf-8')
    except UnicodeError:
        return None
    if len(data) > MAX_COMMAND_BYTES:
        return None
    return 'CHECK_INPUT="' + base64.b64encode(data).decode('ascii') + '"\n' + _HOST_SCRIPT


def _stream(value, bound):
    if type(value) is not dict or set(value) != {'sha256', 'seen', 'read'}:
        return None
    digest, seen, read = value['sha256'], value['seen'], value['read']
    if (type(digest) is not str or _SHA256.fullmatch(digest) is None or
            type(seen) is not int or type(read) is not int or
            seen < 0 or read != min(seen, bound)):
        return None
    return StreamDigest(sha256=digest, bytes_seen=seen, bytes_read=read,
                        bytes_truncated=seen - read)


def _read_answer(value, order):
    """``(result, None)`` for a finished run of this call, else ``(None, code)``."""
    invalid = None, REMOTE_CHECK_ANSWER_INVALID
    if (value.get('nonce') != order['nonce'] or value.get('commit') != order['commit'] or
            type(value.get('state')) is not str):
        return invalid
    state = value['state']
    if state in _HOST_STATES:
        return ((None, _HOST_STATES[state])
                if set(value) == {'ok', 'state', 'nonce', 'commit'} else invalid)
    if (state not in (STATUS_EXITED, STATUS_TIMEOUT) or
            set(value) != {'ok', 'state', 'nonce', 'commit', 'exit_code', 'duration',
                           'stdout', 'stderr'}):
        return invalid
    exit_code, duration = value['exit_code'], value['duration']
    if state == STATUS_TIMEOUT:
        exit_ok = exit_code is None
    else:
        exit_ok = type(exit_code) is int and -255 <= exit_code <= 255
    stdout = _stream(value['stdout'], order['bound'])
    stderr = _stream(value['stderr'], order['bound'])
    if (not exit_ok or type(duration) is not float or not math.isfinite(duration) or
            duration < 0.0 or stdout is None or stderr is None):
        return invalid
    return LocalCheckResult(status=state, exit_code=exit_code, duration_seconds=duration,
                            stdout=stdout, stderr=stderr,
                            execution_mode=REMOTE_EXECUTION_MODE), None


def _run_command(target, base, directory, order, program, transport):
    seconds = math.ceil(order['limit']) + _ANSWER_SECONDS
    try:
        value = remote_run_dir._call(target, ['run', base, directory], seconds,
                                     _ANSWER_LIMIT, transport, program)
    except remote_run_dir._Refused as refusal:
        return None, _COMMON_CODES.get(refusal.code, REMOTE_CHECK_RUN_FAILED)
    except RecursionError:  # an answer nested too deeply to read
        return None, REMOTE_CHECK_ANSWER_INVALID
    return _read_answer(value, order)


def _take_away(where, directory, finished):
    """Delete the directory; True only when the host says it is gone."""
    if not finished:
        # The command may still run, and its private folders may still be
        # there. remove refuses while they are, so its answer alone decides.
        try:
            remote_run_dir._call(
                remote_run_dir._target(where['user'], where['host']),
                ['clean', where['base'], directory], _CLEANUP_SECONDS, _ANSWER_LIMIT,
                where['transport'], _HOST_SCRIPT)
        except Exception:
            pass
    try:
        reply = remote_run_dir.remove(directory=directory, timeout=_CLEANUP_SECONDS, **where)
    except Exception:
        return False
    return reply['ok']


def _run(where, repo_path, sha, argv, timeout_seconds, max_output_bytes):
    """``(result, None)`` or ``(None, code)``."""
    try:
        order = {'argv': local_check_runner._validate_argv(argv),
                 'limit': local_check_runner._validate_timeout(timeout_seconds),
                 'bound': local_check_runner._validate_output_bound(max_output_bytes),
                 'commit': sha, 'nonce': remote_run_dir._token()}
    except local_check_runner.LocalCheckError:
        return None, REMOTE_CHECK_INPUT_INVALID
    if type(sha) is not str:
        return None, REMOTE_CHECK_INPUT_INVALID
    program = _program(order)
    if program is None:
        return None, REMOTE_CHECK_INPUT_INVALID
    # prepare checks user, host, base, repository path and commit before any call.
    made = remote_run_dir.prepare(repo_path=repo_path, sha=sha, ref=_REF,
                                  timeout=_PREPARE_SECONDS, **where)
    if not made['ok']:
        code, removal = made['code'], made['removal']
        if (removal not in _NOTHING_LEFT and
                _COMMON_CODES.get(removal, removal) != _COMMON_CODES.get(code, code)):
            return None, REMOTE_CHECK_CLEANUP_FAILED
        return None, _PREPARE_CODES.get(code, REMOTE_CHECK_PREPARE_FAILED)
    directory = made['directory']
    result = None
    code = REMOTE_CHECK_INTERNAL
    try:
        result, code = _run_command(remote_run_dir._target(where['user'], where['host']),
                                    where['base'], directory, order, program,
                                    where['transport'])
    finally:
        gone = _take_away(where, directory, result is not None)
    if not gone:
        return None, REMOTE_CHECK_CLEANUP_FAILED
    return result, code


def run_remote_check(*, user, host, repo_path, sha, argv, timeout_seconds,
                     max_output_bytes, base=remote_run_dir._DEFAULT_BASE, transport=None):
    """Run ``argv`` at commit ``sha`` on ``user@host``; see the module text.

    ``repo_path`` is the absolute path of the project's repository on the host
    and ``sha`` a full lower-case commit id. ``argv``, ``timeout_seconds`` and
    ``max_output_bytes`` have the rules and bounds of
    ``local_check_runner.run_local_check``. ``base`` is the host folder that
    receives the private directory; ``transport`` replaces the ssh process in
    tests. Returns a ``LocalCheckResult`` with the mode ``remote``; raises only
    ``RemoteCheckError``.
    """
    where = {'user': user, 'host': host, 'base': base, 'transport': transport}
    try:
        result, code = _run(where, repo_path, sha, argv, timeout_seconds, max_output_bytes)
    except Exception:
        result, code = None, REMOTE_CHECK_INTERNAL
    # Raised outside every handler: the error keeps no inner exception, whose
    # text could name the host.
    if result is None:
        raise RemoteCheckError(code)
    return result
