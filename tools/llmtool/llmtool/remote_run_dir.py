"""#3718: one private run directory on another host, over SSH.

Three operations, each one SSH call that sends one fixed host program on
standard input:

* ``prepare`` - the host obtains exactly commit ``sha``: it uses the commit
  when its repository already has it, and otherwise fetches that exact
  commit from the repository's ``origin`` (no ``FETCH_HEAD``, no ref, no
  reflog, no other metadata change; only objects may be added). A commit
  origin cannot provide is refused with ``COMMIT_UNAVAILABLE``. ``ref`` is
  still validated and passed, but it no longer decides whether the run can
  start (a new Task's branch may not be on origin yet). It writes the files of that
  commit (from the commit's own tree, no Git metadata) into a fresh
  directory that only the login user can enter. Supported committed paths
  are UTF-8 and at most 1024 bytes long; a commit holding any other path is
  refused with ``PATH_UNSUPPORTED`` before anything is created.
* ``collect`` - the host reports every entry of that directory that differs
  from the commit, except an added path that the commit's own ignore rules
  cover, and returns the bytes of added and changed regular files, within the
  caller's bounds.  Ignore rules are read from the commit, never from the run
  directory.
* ``remove`` - the host deletes the directory.
* ``history`` - (#4200) the host writes a bounded, read-only history extract
  made by llmtool (the log and the diff from the Task's base) into
  ``HISTORY_DIR`` of a prepared directory. The extract is outside every
  Task write path; ``collect`` reports it like any added entry, and the
  caller removes it from the returned set only when it is unchanged. The
  extract never travels in a command line: it reaches the host inside the
  program text on SSH's standard input (see ``_history_program``), so no
  argument list on either machine shows it.

Practice repository (#4950). ``prepare``, ``collect`` and ``changed_counts``
take ``practice``, off unless asked for; a Claude run on a remote host with the
command tool asks for it (``developer_routes/claude.py``).
With it, ``prepare`` makes a Git repository at the top of ``files`` for the
Developer to compare, save a state and go back: one branch, one starting commit
of every file written there, a neutral author, no remote, no hooks, no link to
another repository, and nothing taken from the settings of the host's user or
system. When it cannot be made whole, ``prepare`` fails with
``PRACTICE_FAILED`` and removes what it made. The other two operations are told
by their caller, never by the run directory, that it exists. They then leave
out the one entry ``.git`` at the top when it is a real directory, without
opening it; any other ``.git`` is reported as without the option. Files are
always compared with the commit in the host's own repository. Once ``prepare``
has ended the practice repository belongs to the Developer: no Git command here
may use the run directory as its repository.

Layout. ``prepare`` creates ``<base>/llmtool-run-dir.<32 hex>`` (mode 0700)
with exactly two entries: ``marker``, a file naming this module and one
per-prepare nonce, and ``files``, the directory (mode 0700) that holds the
commit's files and that the answer names. ``collect`` and ``remove`` only act
on a directory whose parent carries a valid marker and nothing else besides
``files``, and whose ``files`` entry (when present) is still a directory of
the login user, so a same-owner directory that merely has a matching name,
or a link or file put in place of ``files``, is refused. A host-side prepare failure removes only what that call itself
created; the removal the Mac attempts after a failed prepare passes the
nonce, so it deletes only a directory made by that same prepare.

Concurrent prepares on one host repository are serialised by an advisory
``flock`` on the repository directory (no file is created), held while the
commit is looked up and fetched; waiting is bounded by the caller's time
limit. The host program runs in Python's UTF-8 mode (``-X utf8``), so
committed UTF-8 paths are written as the same bytes on any host locale.

Safety pattern (as in the EC2 exact-head remote test, separate code):
the host program is a constant; every dynamic value is validated on the Mac
and again on the host and travels as one argv word made only of characters a
shell gives no meaning to. The host program runs as the login user, never
with sudo, su or root. The SSH process gets a minimal environment, no agent
or X11 forwarding, and SSH's own connection limit and alive check (#3718), so
a peer that stops answering ends the call well before the caller's limit.
The operation itself runs within the ``timeout`` the caller passes.

Users. The remote Developer run (``remote_developer_run``), the test request
of such a run (``test_request_offer``) and the runner of declared remote checks
(``remote_check_runner``) use this module.

Every operation returns a dict. ``ok`` is True on success; otherwise
``code`` holds one fixed code. A failed prepare or collect also carries
``removal``: the state or code of the removal attempted afterwards (None when
no directory name was ever chosen).
"""

import base64
import json
import os
import re
import subprocess
import threading
import time

from . import developer_stopped_run

_SHA = re.compile(r'[0-9a-f]{40}\Z')
_REF = re.compile(r'(?:refs/pull/[0-9]+/head|[A-Za-z0-9][A-Za-z0-9._/-]{0,99})\Z')
_ABS = re.compile(r'/[A-Za-z0-9._/-]{1,512}\Z')
_USER = re.compile(r'[A-Za-z_][A-Za-z0-9_-]{0,31}\Z')
_HOST = re.compile(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}\Z')
_NAME_PREFIX = 'llmtool-run-dir.'
_FILES = 'files'
_NONCE = re.compile(r'[0-9a-f]{32}\Z')
_DEFAULT_BASE = '/tmp'
_INT_CEILING = 10 ** 18
# Answer-size bounds (bytes). A prepare or remove answer is a short JSON
# object; a collect answer adds at most this many bytes per entry besides
# the base64 content.
_SMALL_ANSWER_LIMIT = 4096
_ENTRY_ANSWER_BYTES = 8192
_PATH_LIMIT = 1024
# Only these variables reach the local ssh process; ssh forwards nothing of
# the Mac's environment that is not present.
_SSH_ENV_KEEP = ('PATH', 'HOME', 'USER', 'LOGNAME', 'SSH_AUTH_SOCK')
# #3718: SSH's own connection and liveness bounds for every directory call.
# ConnectTimeout is the remote test route's default (10 s); the alive check
# asks for an answer every 15 s and ends the call after three unanswered
# probes (about 45 s), well under a run's limit. A live but quiet run answers
# the probes. They are on the command line, so the user's SSH configuration
# cannot remove them.
_SSH_OPTIONS = ('-o', 'BatchMode=yes', '-o', 'ForwardAgent=no',
                '-o', 'ForwardX11=no', '-o', 'ClearAllForwardings=yes',
                '-o', 'PermitLocalCommand=no',
                '-o', 'ConnectTimeout=10',
                '-o', 'ServerAliveInterval=15',
                '-o', 'ServerAliveCountMax=3', '-T')
# Isolated mode, UTF-8 mode (paths are written as their UTF-8 bytes on any
# host locale), program on standard input.
_HOST_PYTHON_FLAGS = ('-I', '-X', 'utf8', '-')
# The answer is read in pieces of at most this many bytes. The reader keeps
# the accepted bytes in one growing buffer of at most the call's limit, so
# its memory stays close to the number of bytes received whatever size the
# pieces are; it stops as soon as the answer passes the limit.
_ANSWER_CHUNK = 4096
# A program already told to end is only reaped; a short fixed wait for that
# is not a limit for the call itself.
_STOP_WAIT = 5

STATUSES = frozenset(('added', 'changed', 'removed'))
KINDS = frozenset(('file', 'symlink', 'directory', 'fifo', 'socket',
                   'char_device', 'block_device', 'other'))
_REMOVED_KINDS = frozenset(('file', 'symlink', 'directory'))

# Mac-side codes.
ARGUMENT_INVALID = 'ARGUMENT_INVALID'
DIRECTORY_REFUSED = 'DIRECTORY_REFUSED'
SSH_TIMEOUT = 'SSH_TIMEOUT'
CONNECTION_FAILED = 'CONNECTION_FAILED'
HOST_FAILED = 'HOST_FAILED'
ANSWER_MALFORMED = 'ANSWER_MALFORMED'
ANSWER_TOO_LARGE = 'ANSWER_TOO_LARGE'
# Codes the host program may answer with.
HOST_CODES = frozenset((
    ARGUMENT_INVALID, DIRECTORY_REFUSED, HOST_FAILED, 'ROOT_REFUSED',
    'COMMIT_UNAVAILABLE', 'COMMIT_MISMATCH', 'TREE_INVALID', 'PATH_INVALID',
    'PATH_UNSUPPORTED',
    'DIRECTORY_EXISTS', 'DIRECTORY_MISSING', 'ENTRY_LIMIT', 'FILE_LIMIT',
    'TOTAL_LIMIT', 'HOST_TIMEOUT', 'PREPARE_FAILED', 'COLLECT_FAILED',
    'REMOVE_FAILED', 'HISTORY_EXISTS', 'HISTORY_FAILED', 'PRACTICE_FAILED'))
# #4950: the last word of a prepare, collect or counts call that asks for the
# practice repository. Without the option no word is added.
_PRACTICE_WORD = 'practice'

# #4200: the history extract. One directory in the run directory holding one
# file per name, in this order. The extract travels on SSH's standard input,
# inside the program text, never in an argument list; the bound keeps the
# program small.
HISTORY_DIR = '.llmtool-history'
HISTORY_FILES = ('log', 'diff')
HISTORY_MAX_BYTES = 64 * 1024

# The fixed host program. Run as `python3 -I -X utf8 - <op> <seconds> <base>
# <directory> ...`; it validates every word again, prints one JSON answer
# and uses no shell, sudo, su or root.
_HOST_SCRIPT = r'''import base64,fcntl,hashlib,json,os,re,shutil,signal,stat,subprocess,sys,tempfile,time
SHA=re.compile(r"[0-9a-f]{40}\Z")
REF=re.compile(r"(?:refs/pull/[0-9]+/head|[A-Za-z0-9][A-Za-z0-9._/-]{0,99})\Z")
ABS=re.compile(r"/[A-Za-z0-9._/-]{1,512}\Z")
SECONDS=re.compile(r"[1-9][0-9]{0,17}\Z")
COUNT=re.compile(r"[0-9]{1,18}\Z")
NONCE=re.compile(r"[0-9a-f]{32}\Z")
FILES="files"
MARK="marker"
MAGIC=b"llmtool-run-dir v1\n"
NAME=re.compile(r"llmtool-run-dir\.[0-9a-f]{32}/"+FILES+r"\Z")
HISTORY=".llmtool-history"
HISTORY_NAMES=("log","diff")
HISTORY_LIMIT=65536
PRACTICE="practice"
GITDIR=".git"
HISTWORD=re.compile(r"d[A-Za-z0-9+/=]{0,87384}\Z")
# #4200: the history extract, set only by the line the Mac puts before this
# program for the history operation (never from an argument).
HISTORY_INPUT=globals().get("HISTORY_INPUT")
CLOEXEC=getattr(os,"O_CLOEXEC",0)
GIT=["git","-c","gc.auto=0","-c","maintenance.auto=false","-c","fetch.writeCommitGraph=false","-c","core.fsmonitor=false","-C"]
DEADLINE=None


class Fail(Exception):
    def __init__(self,code):
        Exception.__init__(self,code)
        self.code=code


def absolute(value):
    return (ABS.fullmatch(value) is not None and not value.endswith("/") and
            all(part not in ("",".","..") for part in value.split("/")[1:]))


def relative(path,from_tree):
    try:
        size=len(path.encode("utf-8"))
    except UnicodeError:
        raise Fail("PATH_INVALID")
    parts=path.split("/")
    if (size<1 or size>1024 or "\x00" in path or any(part in ("",".","..") for part in parts) or
            (from_tree and any(part.lower()==".git" for part in parts))):
        raise Fail("PATH_INVALID")
    return path


def apart():
    """An environment in which Git reads no setting of the user or the system."""
    env={name:value for name,value in os.environ.items() if not name.startswith("GIT_")}
    # HOME and XDG_CONFIG_HOME also cover a Git too old for GIT_CONFIG_GLOBAL.
    env.update(HOME=os.devnull,XDG_CONFIG_HOME=os.devnull,GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM="1",GIT_ATTR_NOSYSTEM="1",GIT_DEFAULT_HASH="sha1",
               GIT_DEFAULT_REF_FORMAT="files")
    return env


def run(argv,data=None,base_env=None):
    left=DEADLINE-time.monotonic()
    if left<=0:
        raise Fail("HOST_TIMEOUT")
    env=dict(os.environ if base_env is None else base_env,GIT_TERMINAL_PROMPT="0")
    feed={"input":data} if data is not None else {"stdin":subprocess.DEVNULL}
    try:
        return subprocess.run(argv,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                              timeout=left,check=False,env=env,**feed)
    except subprocess.TimeoutExpired:
        raise Fail("HOST_TIMEOUT")
    except OSError:
        raise Fail("HOST_FAILED")


def in_time():
    if DEADLINE<=time.monotonic():
        raise Fail("HOST_TIMEOUT")


def tree(repo,sha):
    if run(GIT+[repo,"cat-file","-e",sha+"^{commit}"]).returncode:
        raise Fail("COMMIT_UNAVAILABLE")
    listed=run(GIT+[repo,"ls-tree","-r","-z","-l","--full-tree",sha])
    if listed.returncode:
        raise Fail("COMMIT_UNAVAILABLE")
    records=[record for record in listed.stdout.split(b"\0") if record]
    # Supported committed paths are UTF-8 and at most 1024 bytes long. Every
    # path is checked before anything else, so a commit holding any other
    # path always gets this one code.
    for record in records:
        raw=record.partition(b"\t")[2]
        try:
            raw.decode("utf-8")
        except UnicodeError:
            raise Fail("PATH_UNSUPPORTED")
        if len(raw)>1024:
            raise Fail("PATH_UNSUPPORTED")
    items={}
    for record in records:
        meta,tab,raw=record.partition(b"\t")
        parts=meta.split()
        if not tab or len(parts)!=4:
            raise Fail("TREE_INVALID")
        mode,kind,oid,size=(part.decode("ascii","replace") for part in parts)
        path=relative(raw.decode("utf-8"),True)
        if kind=="blob" and mode in ("100644","100755","120000") and SHA.fullmatch(oid) and size.isdigit():
            items[path]=("symlink" if mode=="120000" else "file",oid,int(size),mode=="100755")
        elif kind=="commit" and mode=="160000":
            items[path]=("directory",None,0,False)
        else:
            raise Fail("TREE_INVALID")
    return items


def blobs(repo,oids):
    oids=sorted(set(oids))
    if not oids:
        return {}
    out=run(GIT+[repo,"cat-file","--batch"],("\n".join(oids)+"\n").encode("ascii"))
    if out.returncode:
        raise Fail("COMMIT_UNAVAILABLE")
    data=out.stdout
    pos=0
    found={}
    for oid in oids:
        end=data.find(b"\n",pos)
        head=data[pos:end].split() if end>=0 else []
        if len(head)!=3 or head[0]!=oid.encode("ascii") or head[1]!=b"blob" or not head[2].isdigit():
            raise Fail("COMMIT_UNAVAILABLE")
        start=end+1
        stop=start+int(head[2])
        if data[stop:stop+1]!=b"\n":
            raise Fail("COMMIT_UNAVAILABLE")
        found[oid]=data[start:stop]
        pos=stop+1
    return found


def ignored(paths,folders,rules):
    """The subset of added paths that the committed ignore rules cover.

    ``rules`` maps each committed ``.gitignore`` path to its bytes.  A fresh
    temporary work tree holds those files and the directories of the added
    paths, and Git applies its own ignore matching to the paths.  Nothing from
    the run directory is read as a rule, so a command cannot hide a file by
    writing an ignore file there.  A path under Git's metadata directory is
    never ignored: it must reach the caller as on main, where it is refused.
    """
    if not rules or not paths:
        return set()
    root=tempfile.mkdtemp(prefix="llmtool-ignore-")
    try:
        for path,data in sorted(rules.items()):
            full=root+"/"+path
            folder=os.path.dirname(full)
            if folder:
                os.makedirs(folder,0o700,exist_ok=True)
            fd=os.open(full,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|CLOEXEC,0o600)
            try:
                view=memoryview(data)
                while view:
                    view=view[os.write(fd,view):]
            finally:
                os.close(fd)
        for path in paths:
            folder=os.path.dirname(root+"/"+path)
            if folder:
                os.makedirs(folder,0o700,exist_ok=True)
        for path in sorted(folders):
            os.makedirs(root+"/"+path,0o700,exist_ok=True)
        if run(GIT+[root,"-c","core.excludesFile=/dev/null","init","-q"]).returncode:
            raise Fail("COLLECT_FAILED")
        feed=b"".join((path+"\0").encode("utf-8") for path in paths)
        done=run(GIT+[root,"-c","core.excludesFile=/dev/null","check-ignore",
                      "--no-index","-z","--stdin"],feed)
        if done.returncode not in (0,1):
            raise Fail("COLLECT_FAILED")
        got=set()
        for raw in done.stdout.split(b"\0"):
            if not raw:
                continue
            path=raw.decode("utf-8")
            if path.startswith("./"):
                path=path[2:]
            if not any(part.casefold()==".git" for part in path.split("/")):
                got.add(path)
        return got
    finally:
        shutil.rmtree(root,ignore_errors=True)


def owned(path):
    try:
        info=os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid():
        raise Fail("DIRECTORY_REFUSED")
    return info


def marked(top,nonce):
    """True when top holds this module's marker (with nonce, when given)."""
    try:
        fd=os.open(top+"/"+MARK,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|CLOEXEC)
    except OSError:
        return False
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_size>256:
            return False
        data=os.read(fd,257)
    finally:
        os.close(fd)
    if not data.startswith(MAGIC) or not data.endswith(b"\n"):
        return False
    got=data[len(MAGIC):-1].decode("ascii","replace")
    return NONCE.fullmatch(got) is not None and (nonce is None or got==nonce)


def erase(top):
    """Delete top; the files directory goes first so the marker outlives a partial erase.

    A files entry that is not a directory owned by the login user is refused
    before anything is changed."""
    files=top+"/"+FILES
    try:
        info=owned(files)
    except OSError:
        raise Fail("REMOVE_FAILED")
    try:
        os.chmod(top,0o700)
        if info is not None:
            os.chmod(files,0o700)
            for root,dirs,names in os.walk(files):
                for name in dirs:
                    child=os.path.join(root,name)
                    if stat.S_ISDIR(os.lstat(child).st_mode):
                        os.chmod(child,0o700)
            shutil.rmtree(files)
        shutil.rmtree(top)
    except OSError:
        raise Fail("REMOVE_FAILED")
    if os.path.lexists(top):
        raise Fail("REMOVE_FAILED")


def expire(signum,frame):
    raise Fail("HOST_TIMEOUT")


def lock(fd):
    """Exclusive advisory lock on fd, waiting no longer than the deadline."""
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return
    except BlockingIOError:
        pass
    left=DEADLINE-time.monotonic()
    if left<=0:
        raise Fail("HOST_TIMEOUT")
    previous=signal.signal(signal.SIGALRM,expire)
    try:
        signal.setitimer(signal.ITIMER_REAL,left)
        fcntl.flock(fd,fcntl.LOCK_EX)
    finally:
        signal.setitimer(signal.ITIMER_REAL,0)
        signal.signal(signal.SIGALRM,previous)


def fetch(repo,sha):
    # The run needs exactly commit sha; no ref name decides whether it can
    # start. A commit the host repository already has is used as it is,
    # without asking origin. Otherwise only that exact commit is fetched
    # from origin: the fetch writes no FETCH_HEAD (--no-write-fetch-head)
    # and updates no ref (empty --refmap, no destination, no tags), so only
    # objects are added. A commit origin cannot provide is COMMIT_UNAVAILABLE.
    # A lock on the repository directory (no file is created) serialises
    # concurrent prepares.
    try:
        fd=os.open(repo,os.O_RDONLY|getattr(os,"O_DIRECTORY",0)|CLOEXEC)
    except OSError:
        raise Fail("COMMIT_UNAVAILABLE")
    try:
        lock(fd)
        if run(GIT+[repo,"cat-file","-e",sha+"^{commit}"]).returncode:
            fetched=run(GIT+[repo,"fetch","--quiet","--no-tags","--no-recurse-submodules",
                             "--no-write-fetch-head","--refmap=","--end-of-options","origin",
                             sha])
            if fetched.returncode:
                raise Fail("COMMIT_UNAVAILABLE")
        head=run(GIT+[repo,"rev-parse","--verify","--quiet",sha+"^{commit}"])
    finally:
        os.close(fd)
    got=head.stdout.decode("ascii","replace").strip() if head.returncode==0 else ""
    if not SHA.fullmatch(got):
        raise Fail("COMMIT_UNAVAILABLE")
    if got!=sha:
        raise Fail("COMMIT_MISMATCH")


def practise(directory,items):
    """Make the practice repository of the files prepare has just written.

    Runs before the Developer can write anything here, and never later. Any
    failure, also a time limit, has the one code PRACTICE_FAILED."""
    env=apart()

    def git(*words):
        done=run(GIT+[directory,*words],base_env=env)
        if done.returncode:
            raise Fail("PRACTICE_FAILED")
        return done.stdout

    try:
        # The empty template leaves out hooks and every other sample file.
        git("init","-q","--template=")
        git("symbolic-ref","HEAD","refs/heads/"+PRACTICE)
        # The last two keep a later commit from starting background work that
        # could outlive the run.
        for name,value in (("user.name","Practice"),("user.email","practice@example.invalid"),
                           ("gc.auto","0"),("maintenance.auto","false")):
            git("config","--local",name,value)
        # The files hold the committed bytes. The commit's own attributes must
        # not convert them here, nor when the Developer goes back to a state.
        info=directory+"/"+GITDIR+"/info"
        os.makedirs(info,0o755,exist_ok=True)
        with open(info+"/attributes","x",encoding="ascii") as handle:
            handle.write("* -text -ident -filter !eol !working-tree-encoding\n")
        git("add","--force","--all","--",".")
        git("commit","-q","--no-verify","--no-gpg-sign","--allow-empty","-m","Start")
        listed=git("ls-tree","-r","-z","--full-tree","HEAD")
        expected=set()
        for path,(kind,oid,size,executable) in items.items():
            if kind!="directory":
                mode="120000" if kind=="symlink" else "100755" if executable else "100644"
                expected.add((mode+" blob "+oid+"\t"+path).encode("utf-8"))
        if set(listed.split(b"\0"))-{b""}!=expected:
            raise Fail("PRACTICE_FAILED")
    except Exception:
        raise Fail("PRACTICE_FAILED")


def prepare(base,directory,repo,sha,ref,nonce,practice=False):
    if (not absolute(repo) or not SHA.fullmatch(sha) or not REF.fullmatch(ref) or
            not NONCE.fullmatch(nonce)):
        raise Fail("ARGUMENT_INVALID")
    fetch(repo,sha)
    items=tree(repo,sha)
    content=blobs(repo,[entry[1] for entry in items.values() if entry[1]])
    if not stat.S_ISDIR(os.stat(base).st_mode):
        raise Fail("DIRECTORY_REFUSED")
    in_time()
    top=os.path.dirname(directory)
    try:
        os.mkdir(top,0o700)
    except FileExistsError:
        # Not made by this call: refuse and leave it exactly as it is.
        raise Fail("DIRECTORY_EXISTS")
    # Everything under top from here on was created by this call, so a
    # failure removes top and only top.
    try:
        os.chmod(top,0o700)
        if owned(top) is None or stat.S_IMODE(os.lstat(top).st_mode)!=0o700:
            raise Fail("DIRECTORY_REFUSED")
        fd=os.open(top+"/"+MARK,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|CLOEXEC,0o600)
        try:
            view=memoryview(MAGIC+nonce.encode("ascii")+b"\n")
            while view:
                view=view[os.write(fd,view):]
        finally:
            os.close(fd)
        os.mkdir(directory,0o700)
        os.chmod(directory,0o700)
        if owned(directory) is None or stat.S_IMODE(os.lstat(directory).st_mode)!=0o700:
            raise Fail("DIRECTORY_REFUSED")
        made=set()
        for path in sorted(items):
            in_time()
            kind,oid,size,executable=items[path]
            current=directory
            for part in path.split("/")[:-1]:
                current=current+"/"+part
                if current not in made:
                    os.mkdir(current,0o755)
                    os.chmod(current,0o755)
                    made.add(current)
            target=directory+"/"+path
            if kind=="directory":
                os.mkdir(target,0o755)
                os.chmod(target,0o755)
                made.add(target)
            elif kind=="symlink":
                os.symlink(os.fsdecode(content[oid]),target)
            else:
                mode=0o755 if executable else 0o644
                fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|getattr(os,"O_CLOEXEC",0),mode)
                try:
                    os.fchmod(fd,mode)
                    view=memoryview(content[oid])
                    while view:
                        view=view[os.write(fd,view):]
                finally:
                    os.close(fd)
        if practice:
            practise(directory,items)
    except Exception as exc:
        try:
            erase(top)
        except Fail:
            pass
        if isinstance(exc,Fail):
            raise
        raise Fail("PREPARE_FAILED")
    reply={"ok":True,"directory":directory,"commit":sha}
    if practice:
        reply["practice"]=True
    return reply


def kind_of(mode):
    if stat.S_ISFIFO(mode):
        return "fifo"
    if stat.S_ISSOCK(mode):
        return "socket"
    if stat.S_ISCHR(mode):
        return "char_device"
    if stat.S_ISBLK(mode):
        return "block_device"
    return "other"


def read(full,info,limit):
    fd=os.open(full,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|getattr(os,"O_CLOEXEC",0))
    try:
        now=os.fstat(fd)
        if not stat.S_ISREG(now.st_mode) or (now.st_dev,now.st_ino)!=(info.st_dev,info.st_ino):
            raise Fail("COLLECT_FAILED")
        digest=hashlib.sha1(b"blob %d\0"%now.st_size)
        kept=[]
        size=0
        while True:
            chunk=os.read(fd,1048576)
            if not chunk:
                break
            digest.update(chunk)
            size+=len(chunk)
            if size<=limit:
                kept.append(chunk)
        if size!=now.st_size or size!=info.st_size:
            raise Fail("COLLECT_FAILED")
        return digest.hexdigest(),(b"".join(kept) if size<=limit else None)
    finally:
        os.close(fd)


def collect(directory,repo,sha,max_file,max_total,max_entries,counts_only=False,practice=False):
    if not absolute(repo) or not SHA.fullmatch(sha):
        raise Fail("ARGUMENT_INVALID")
    top=os.path.dirname(directory)
    if owned(top) is None:
        raise Fail("DIRECTORY_MISSING")
    if not marked(top,None):
        raise Fail("DIRECTORY_REFUSED")
    if owned(directory) is None:
        raise Fail("DIRECTORY_MISSING")
    items=tree(repo,sha)
    rule_oids={}
    for path,entry in items.items():
        if entry[0]=="file" and (path==".gitignore" or path.endswith("/.gitignore")):
            rule_oids[path]=entry[1]
    content=blobs(repo,[entry[1] for entry in items.values() if entry[0]=="symlink"]+
                  list(rule_oids.values()))
    links=content
    rules={path:content[oid] for path,oid in rule_oids.items()}
    implied=set()
    for path in items:
        parts=path.split("/")
        for index in range(1,len(parts)):
            implied.add("/".join(parts[:index]))
    # Collect the added paths before reading any file: the ignore rules decide
    # what counts and what is returned, so an ignored cache is never charged
    # against the limits.
    added=set()
    folders=set()

    def own(path,info):
        # The practice repository itself: only the caller's option, this one
        # place and a real directory. It is not opened.
        return practice and path==GITDIR and stat.S_ISDIR(info.st_mode)

    def scan(folder,prefix):
        for name in sorted(os.listdir(folder)):
            in_time()
            path=relative(prefix+name,False)
            full=folder+"/"+name
            info=os.lstat(full)
            if own(path,info):
                continue
            if (items.get(path) is None and path not in implied and
                    not any(part.casefold()==".git" for part in path.split("/"))):
                added.add(path)
                if stat.S_ISDIR(info.st_mode):
                    folders.add(path)
            if stat.S_ISDIR(info.st_mode):
                scan(full,path+"/")

    scan(directory,"")
    skip=ignored(sorted(added),folders,rules)
    report=[]
    seen=set()
    used=[0]
    counts={"changed_files":0,"changed_bytes":0}

    def add(path,status,kind,data=None,executable=None,size=None):
        if counts_only:
            if kind=="file":
                counts["changed_files"]+=1
                if status!="removed":
                    counts["changed_bytes"]+=size
            return
        if len(report)>=max_entries:
            raise Fail("ENTRY_LIMIT")
        entry={"path":path,"status":status,"kind":kind}
        if size is not None:
            entry.update(size=size)
        if data is not None:
            if len(data)>max_file:
                raise Fail("FILE_LIMIT")
            used[0]+=len(data)
            if used[0]>max_total:
                raise Fail("TOTAL_LIMIT")
            entry.update(size=len(data),executable=executable,
                         content_b64=base64.b64encode(data).decode("ascii"))
        report.append(entry)

    def walk(folder,prefix):
        for name in sorted(os.listdir(folder)):
            in_time()
            path=relative(prefix+name,False)
            full=folder+"/"+name
            info=os.lstat(full)
            mode=info.st_mode
            if own(path,info):
                continue
            if path in skip:
                if not stat.S_ISDIR(mode):
                    seen.add(path)
                continue
            expected=items.get(path)
            seen.add(path)
            # A path the commit has, as an entry or as a directory implied
            # by its entries, is changed; only a path it lacks is added.
            status="added" if expected is None and path not in implied else "changed"
            if stat.S_ISDIR(mode):
                if expected is not None and expected[0]!="directory":
                    add(path,"changed","directory")
                elif expected is None and path not in implied and not os.listdir(full):
                    add(path,"added","directory")
                    continue
                walk(full,path+"/")
            elif stat.S_ISREG(mode):
                executable=bool(mode&0o100)
                data=None
                if expected is not None and expected[0]=="file" and expected[2]==info.st_size:
                    oid,data=read(full,info,max_file)
                    if oid==expected[1] and executable==expected[3]:
                        continue
                if counts_only:
                    add(path,status,"file",size=info.st_size)
                    continue
                if info.st_size>max_file:
                    raise Fail("FILE_LIMIT")
                if data is None:
                    data=read(full,info,max_file)[1]
                if data is None:
                    raise Fail("FILE_LIMIT")
                add(path,status,"file",data,executable)
            elif stat.S_ISLNK(mode):
                if (expected is not None and expected[0]=="symlink" and
                        os.fsencode(os.readlink(full))==links.get(expected[1])):
                    continue
                add(path,status,"symlink")
            else:
                add(path,status,kind_of(mode))

    walk(directory,"")
    for path in sorted(items):
        if path not in seen:
            kind=items[path][0]
            add(path,"removed",kind,size=items[path][2] if kind=="file" else None)
    if counts_only:
        return {"ok":True,**counts}
    return {"ok":True,"entries":report}


def remove(directory,nonce):
    # Only a directory a prepare made: owned by the login user, holding a
    # valid marker (with this nonce, when given) and nothing but the files
    # directory besides it. The files entry itself, when present, must still
    # be a directory owned by the login user: a link, regular file or other
    # entry in its place is refused before anything is changed. A missing
    # files entry under a valid marker is a partial prepare or erase and is
    # still removed.
    top=os.path.dirname(directory)
    if owned(top) is None:
        return {"ok":True,"state":"ALREADY_GONE"}
    if not set(os.listdir(top))<={MARK,FILES} or not marked(top,nonce):
        raise Fail("DIRECTORY_REFUSED")
    owned(directory)
    erase(top)
    return {"ok":True,"state":"REMOVED"}


def history(directory,words):
    # Only into a directory a prepare made (marker present), and only once:
    # an existing entry of that name (also one the commit holds) is refused.
    top=os.path.dirname(directory)
    if owned(top) is None:
        raise Fail("DIRECTORY_MISSING")
    if not marked(top,None):
        raise Fail("DIRECTORY_REFUSED")
    if owned(directory) is None:
        raise Fail("DIRECTORY_MISSING")
    try:
        data=[base64.b64decode(word[1:],validate=True) for word in words]
    except ValueError:
        raise Fail("ARGUMENT_INVALID")
    if sum(len(item) for item in data)>HISTORY_LIMIT:
        raise Fail("ARGUMENT_INVALID")
    folder=directory+"/"+HISTORY
    try:
        os.mkdir(folder,0o700)
    except FileExistsError:
        raise Fail("HISTORY_EXISTS")
    except OSError:
        raise Fail("HISTORY_FAILED")
    try:
        for name,item in zip(HISTORY_NAMES,data):
            fd=os.open(folder+"/"+name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|CLOEXEC,0o600)
            try:
                view=memoryview(item)
                while view:
                    view=view[os.write(fd,view):]
                os.fchmod(fd,0o444)
            finally:
                os.close(fd)
        os.chmod(folder,0o555)
    except OSError:
        raise Fail("HISTORY_FAILED")
    return {"ok":True,"history":HISTORY}


def main(args):
    if hasattr(os,"geteuid") and os.geteuid()==0:
        raise Fail("ROOT_REFUSED")
    if len(args)<4 or not SECONDS.fullmatch(args[1]):
        raise Fail("ARGUMENT_INVALID")
    op,base,directory,rest=args[0],args[2],args[3],args[4:]
    if (not absolute(base) or not directory.startswith(base+"/") or
            NAME.fullmatch(directory[len(base)+1:]) is None):
        raise Fail("DIRECTORY_REFUSED")
    practice=op in ("prepare","collect","counts") and rest[-1:]==[PRACTICE]
    if practice:
        rest=rest[:-1]
    if op=="prepare" and len(rest)==4:
        return prepare(base,directory,*rest,practice=practice)
    if op=="counts" and len(rest)==2:
        # Hash equal-sized files without retaining their bytes.
        return collect(directory,*rest,0,0,0,counts_only=True,practice=practice)
    if op=="collect" and len(rest)==5 and all(COUNT.fullmatch(word) for word in rest[2:]):
        return collect(directory,rest[0],rest[1],*(int(word) for word in rest[2:]),
                       practice=practice)
    if op=="remove" and len(rest)<=1 and all(NONCE.fullmatch(word) for word in rest):
        return remove(directory,rest[0] if rest else None)
    if (op=="history" and not rest and type(HISTORY_INPUT) is tuple and
            len(HISTORY_INPUT)==len(HISTORY_NAMES) and
            all(type(word) is str and HISTWORD.fullmatch(word) for word in HISTORY_INPUT)):
        return history(directory,HISTORY_INPUT)
    raise Fail("ARGUMENT_INVALID")


op=sys.argv[1] if len(sys.argv)>1 else ""
try:
    if len(sys.argv)>2 and SECONDS.fullmatch(sys.argv[2]):
        DEADLINE=time.monotonic()+int(sys.argv[2])
    reply=main(sys.argv[1:])
except Fail as exc:
    reply={"ok":False,"code":exc.code}
except Exception:
    reply={"ok":False,"code":{"prepare":"PREPARE_FAILED","collect":"COLLECT_FAILED",
                              "remove":"REMOVE_FAILED",
                              "history":"HISTORY_FAILED"}.get(op,"HOST_FAILED")}
sys.stdout.write(json.dumps(reply,separators=(",",":"),sort_keys=True))
sys.stdout.flush()
'''


class _Refused(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class _AnswerTooLarge(Exception):
    """The host answer passed the call's limit while it was being read."""


class _AnswerUnreadable(Exception):
    """The host answer could not be read."""


def _ssh_env():
    return {key: os.environ[key] for key in _SSH_ENV_KEEP if key in os.environ}


def _read_bounded(stream, limit, holder):
    """Read ``stream`` to EOF, stopping as soon as it passes ``limit`` bytes.

    The accepted bytes are kept in one growing buffer of at most ``limit``
    bytes, so memory stays close to the number of bytes received whatever
    size the pieces from ``stream`` are; one complete copy is made when the
    answer is handed on. The result goes into ``holder``: ``out`` (the
    bytes), ``too_large`` or ``failed``.
    """
    data = bytearray()
    total = 0
    try:
        while True:
            chunk = stream.read(_ANSWER_CHUNK)
            if not chunk:
                break
            if type(chunk) is not bytes:
                holder['failed'] = True
                return
            total += len(chunk)
            if total > limit:
                holder['too_large'] = True
                return
            data.extend(chunk)
    except (OSError, ValueError):
        holder['failed'] = True
        return
    holder['out'] = bytes(data)


def _write_and_close(stream, data):
    try:
        view = memoryview(data)
        while view:
            written = stream.write(view)
            if not written:
                break
            view = view[written:]
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except (OSError, ValueError):
            pass


def _stop_process(proc):
    try:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=_STOP_WAIT)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


def _ssh_transport(argv, script, timeout, limit):
    """Run one SSH call with its answer bounded while it is read.

    stdout is read in chunks and the call is stopped as soon as the answer
    passes ``limit`` bytes (``_AnswerTooLarge``); the whole call, including
    sending the program on stdin, ends by ``timeout``
    (``subprocess.TimeoutExpired``). stderr is never captured, so no host
    output beyond the bounded answer is held.
    """
    argv = list(argv)
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        shell=False,
        close_fds=True,
        env=_ssh_env(),
        bufsize=0,
    )
    deadline = time.monotonic() + timeout
    holder = {}
    writer = threading.Thread(target=_write_and_close,
                              args=(proc.stdin, script.encode('utf-8')), daemon=True)
    reader = threading.Thread(target=_read_bounded,
                              args=(proc.stdout, limit, holder), daemon=True)
    try:
        writer.start()
        reader.start()
        left = max(deadline - time.monotonic(), 0)
        reader.join(left)
        if reader.is_alive():
            raise subprocess.TimeoutExpired(argv, timeout)
        if holder.get('too_large'):
            raise _AnswerTooLarge()
        if 'out' not in holder:
            raise _AnswerUnreadable()
        left = max(deadline - time.monotonic(), 0)
        returncode = proc.wait(timeout=left)
        return subprocess.CompletedProcess(argv, returncode, holder['out'], b'')
    finally:
        _stop_process(proc)
        if writer.ident is not None:
            writer.join(_STOP_WAIT)
        if reader.ident is not None:
            reader.join(_STOP_WAIT)
        for stream in (proc.stdin, proc.stdout):
            try:
                stream.close()
            except (OSError, ValueError):
                pass


def _absolute(value):
    return (type(value) is str and _ABS.fullmatch(value) is not None and
            not value.endswith('/') and
            all(part not in ('', '.', '..') for part in value.split('/')[1:]))


def _count(value, low=0):
    return type(value) is int and low <= value < _INT_CEILING


def _target(user, host):
    if (type(user) is not str or _USER.fullmatch(user) is None or
            type(host) is not str or _HOST.fullmatch(host) is None):
        return None
    return user + '@' + host


def _token():
    """A fresh random 32-hex word (directory name part or prepare nonce)."""
    return os.urandom(16).hex()


def _directory_ok(base, directory):
    return (_absolute(base) and type(directory) is str and
            re.fullmatch(re.escape(base) + r'/llmtool-run-dir\.[0-9a-f]{32}/' + _FILES,
                         directory) is not None)


def _relative_ok(path):
    if type(path) is not str or '\x00' in path or path.startswith('/'):
        return False
    try:
        size = len(path.encode('utf-8'))
    except UnicodeError:
        return False
    return (1 <= size <= _PATH_LIMIT and
            all(part not in ('', '.', '..') for part in path.split('/')))


def _call(target, words, timeout, limit, transport, script=_HOST_SCRIPT):
    argv = ['ssh', *_SSH_OPTIONS, '--', target, 'python3', *_HOST_PYTHON_FLAGS, *words]
    try:
        if transport is None:
            result = _ssh_transport(argv, script, timeout, limit)
        else:
            result = transport(argv, script, timeout)
    except _AnswerTooLarge:
        raise _Refused(ANSWER_TOO_LARGE) from None
    except _AnswerUnreadable:
        raise _Refused(ANSWER_MALFORMED) from None
    except subprocess.TimeoutExpired:
        raise _Refused(SSH_TIMEOUT) from None
    except OSError:
        raise _Refused(CONNECTION_FAILED) from None
    stdout = getattr(result, 'stdout', None)
    returncode = getattr(result, 'returncode', None)
    if type(stdout) is not bytes or type(returncode) is not int:
        raise _Refused(ANSWER_MALFORMED)
    if len(stdout) > limit:
        raise _Refused(ANSWER_TOO_LARGE)
    if returncode != 0:
        raise _Refused(CONNECTION_FAILED if returncode == 255 and not stdout else HOST_FAILED)
    try:
        value = json.loads(stdout.decode('utf-8'))
    except (UnicodeError, ValueError):
        raise _Refused(ANSWER_MALFORMED) from None
    if type(value) is not dict or type(value.get('ok')) is not bool:
        raise _Refused(ANSWER_MALFORMED)
    if not value['ok']:
        code = value.get('code')
        if set(value) != {'ok', 'code'} or type(code) is not str or code not in HOST_CODES:
            raise _Refused(ANSWER_MALFORMED)
        raise _Refused(value['code'])
    return value


def _remove_state(target, base, directory, timeout, transport, nonce=None):
    words = ['remove', str(timeout), base, directory]
    if nonce is not None:
        words.append(nonce)
    try:
        value = _call(target, words, timeout, _SMALL_ANSWER_LIMIT, transport)
    except _Refused as exc:
        return {'ok': False, 'code': exc.code}
    state = value.get('state')
    if (set(value) != {'ok', 'state'} or type(state) is not str or
            state not in ('REMOVED', 'ALREADY_GONE')):
        return {'ok': False, 'code': ANSWER_MALFORMED}
    return {'ok': True, 'state': value['state']}


def _removal(target, base, directory, timeout, transport, nonce=None):
    reply = _remove_state(target, base, directory, timeout, transport, nonce)
    return reply['state'] if reply['ok'] else reply['code']


def _practice_words(practice):
    return [_PRACTICE_WORD] if practice else []


def prepare(*, user, host, repo_path, sha, ref, timeout, base=_DEFAULT_BASE,
            transport=None, practice=False):
    """Make a fresh private directory on the host holding commit ``sha``.

    The host uses ``sha`` when its repository has it, otherwise fetches
    exactly ``sha`` from its ``origin``; ``ref`` is validated but does not
    decide whether the commit can be obtained. Success: ``{'ok': True, 'directory': ..., 'commit': sha}``.
    On failure the removal attempted afterwards carries this call's nonce, so
    it deletes only a directory this same call created.

    With ``practice`` the directory also holds a practice repository (see the
    module text) and the answer also has ``'practice': True``; when it cannot
    be made whole the code is ``PRACTICE_FAILED``.
    """
    target = _target(user, host)
    if (target is None or not _absolute(base) or not _absolute(repo_path) or
            type(sha) is not str or _SHA.fullmatch(sha) is None or
            type(ref) is not str or _REF.fullmatch(ref) is None or
            not _count(timeout, 1) or type(practice) is not bool):
        return {'ok': False, 'code': ARGUMENT_INVALID, 'removal': None}
    directory = base + '/' + _NAME_PREFIX + _token() + '/' + _FILES
    nonce = _token()
    if not _directory_ok(base, directory) or _NONCE.fullmatch(nonce) is None:
        return {'ok': False, 'code': ARGUMENT_INVALID, 'removal': None}
    try:
        value = _call(target, ['prepare', str(timeout), base, directory, repo_path, sha, ref,
                               nonce, *_practice_words(practice)],
                      timeout, _SMALL_ANSWER_LIMIT, transport)
        expected = {'ok': True, 'directory': directory, 'commit': sha}
        if practice:
            expected['practice'] = True
        if value != expected or (practice and value['practice'] is not True):
            raise _Refused(ANSWER_MALFORMED)
    except _Refused as exc:
        return {'ok': False, 'code': exc.code,
                'removal': _removal(target, base, directory, timeout, transport, nonce)}
    return expected


def _parse_entries(value, max_file_bytes, max_total_bytes, max_entries, practice=False):
    entries = value.get('entries')
    if set(value) != {'ok', 'entries'} or type(entries) is not list or len(entries) > max_entries:
        raise _Refused(ANSWER_MALFORMED)
    seen = set()
    total = 0
    parsed = []
    for item in entries:
        if type(item) is not dict:
            raise _Refused(ANSWER_MALFORMED)
        path, status, kind = item.get('path'), item.get('status'), item.get('kind')
        if (not _relative_ok(path) or path in seen or
                type(status) is not str or status not in STATUSES or
                type(kind) is not str or kind not in KINDS or (status == 'removed' and kind not in _REMOVED_KINDS)):
            raise _Refused(ANSWER_MALFORMED)
        # The practice repository and its content are never part of an answer.
        if practice and (path.startswith('.git/') or (path == '.git' and kind == 'directory')):
            raise _Refused(ANSWER_MALFORMED)
        seen.add(path)
        entry = {'path': path, 'status': status, 'kind': kind}
        if kind == 'file' and status != 'removed':
            size, executable, encoded = (item.get('size'), item.get('executable'),
                                         item.get('content_b64'))
            if (set(item) != {'path', 'status', 'kind', 'size', 'executable', 'content_b64'} or
                    not _count(size) or size > max_file_bytes or
                    type(executable) is not bool or type(encoded) is not str):
                raise _Refused(ANSWER_MALFORMED)
            try:
                content = base64.b64decode(encoded.encode('ascii'), validate=True)
            except (UnicodeError, ValueError):
                raise _Refused(ANSWER_MALFORMED) from None
            total += len(content)
            if len(content) != size or total > max_total_bytes:
                raise _Refused(ANSWER_MALFORMED)
            entry.update(size=size, executable=executable, content=content)
        elif kind == 'file':
            # A removed regular file reports its committed size; no content.
            size = item.get('size')
            if set(item) != {'path', 'status', 'kind', 'size'} or not _count(size):
                raise _Refused(ANSWER_MALFORMED)
            entry.update(size=size)
        elif set(item) != {'path', 'status', 'kind'}:
            raise _Refused(ANSWER_MALFORMED)
        parsed.append(entry)
    return parsed


def collect(*, user, host, repo_path, directory, sha, max_file_bytes, max_total_bytes,
            max_entries, timeout, base=_DEFAULT_BASE, transport=None, practice=False):
    """Report every entry of ``directory`` that differs from commit ``sha``.

    An added path that the commit's own ignore rules cover is omitted: it is
    neither counted nor returned.  The rules come from the commit, never from
    the run directory.

    Success: ``{'ok': True, 'entries': [...]}``; each entry has ``path``
    (relative, '/'-separated), ``status`` (added, changed, removed) and
    ``kind``. An added or changed regular file also has ``size``,
    ``executable`` and ``content`` (bytes); a removed regular file has
    ``size`` (its size in the commit) and no content. Links, empty directories and
    special files are reported by kind only. Any failure attempts removal
    whenever the target, base, directory and time limit allow a remove call.

    ``practice`` says that ``prepare`` was asked for a practice repository: the
    directory ``.git`` at the top is then left out, unopened. A top ``.git`` of
    any other kind and a ``.git`` lower down are still reported.
    """
    target = _target(user, host)
    if target is None or not _absolute(base) or not _count(timeout, 1):
        return {'ok': False, 'code': ARGUMENT_INVALID, 'removal': None}
    if not _directory_ok(base, directory):
        return {'ok': False, 'code': DIRECTORY_REFUSED, 'removal': None}
    if (not _absolute(repo_path) or type(sha) is not str or _SHA.fullmatch(sha) is None or
            not _count(max_file_bytes) or not _count(max_total_bytes) or
            not _count(max_entries) or type(practice) is not bool):
        return {'ok': False, 'code': ARGUMENT_INVALID,
                'removal': _removal(target, base, directory, timeout, transport)}
    limit = (_SMALL_ANSWER_LIMIT + max_entries * _ENTRY_ANSWER_BYTES +
             4 * (max_total_bytes // 3 + max_entries + 1))
    try:
        value = _call(target, ['collect', str(timeout), base, directory, repo_path, sha,
                               str(max_file_bytes), str(max_total_bytes), str(max_entries),
                               *_practice_words(practice)],
                      timeout, limit, transport)
        entries = _parse_entries(value, max_file_bytes, max_total_bytes, max_entries, practice)
    except _Refused as exc:
        return {'ok': False, 'code': exc.code,
                'removal': _removal(target, base, directory, timeout, transport)}
    return {'ok': True, 'entries': entries}


def changed_counts(*, user, host, repo_path, directory, sha, timeout, base, transport,
                   practice=False):
    """Only totals cross the host boundary. The caller still owns removal.

    ``practice`` has the same meaning as for ``collect``."""
    target = _target(user, host)
    if (target is None or not _absolute(base) or not _directory_ok(base, directory)
            or not _absolute(repo_path) or type(sha) is not str or not _SHA.fullmatch(sha)
            or not _count(timeout, 1) or type(practice) is not bool):
        return None
    try:
        reply = _call(target, ['counts', str(timeout), base, directory, repo_path, sha,
                               *_practice_words(practice)],
                      timeout, _SMALL_ANSWER_LIMIT, transport)
    except _Refused:
        return None
    reply.pop('ok')
    return reply if developer_stopped_run.valid_files(reply) else None


_HISTORY_WORD = re.compile(r'd[A-Za-z0-9+/=]{0,87384}\Z')


def _history_program(files):
    """The host program for the history operation, carrying ``files``.

    One line before the fixed program binds ``HISTORY_INPUT`` to the
    extract's base64 words; the program is read by the host's Python from
    SSH's standard input, so the extract is in no argument list on the Mac
    (the ssh process) or on the host (the Python process), and travels only
    through the pipe to ssh and the encrypted SSH channel. Each word is
    checked to hold only base64 characters, so it cannot end its string.
    """
    words = tuple('d' + base64.b64encode(files[name]).decode('ascii')
                  for name in HISTORY_FILES)
    if not all(_HISTORY_WORD.fullmatch(word) for word in words):
        raise _Refused(ARGUMENT_INVALID)
    line = 'HISTORY_INPUT=(' + ''.join('"' + word + '",' for word in words) + ')\n'
    return line + _HOST_SCRIPT


def write_history(*, user, host, directory, files, timeout, base=_DEFAULT_BASE,
                  transport=None):
    """Write the history extract ``files`` into ``HISTORY_DIR`` of ``directory`` (#4200).

    ``files`` maps each name of ``HISTORY_FILES`` (and no other) to bytes; the
    bytes together are at most ``HISTORY_MAX_BYTES``. The host writes each
    file once (mode 0444) in a new directory (mode 0555) and refuses an
    existing entry of that name with ``HISTORY_EXISTS``. The caller owns the
    removal of ``directory``. Success: ``{'ok': True, 'history': HISTORY_DIR}``.
    The extract is sent inside the program on standard input
    (``_history_program``); the command line holds only the operation, the
    time limit, ``base`` and ``directory``.
    """
    target = _target(user, host)
    if target is None or not _absolute(base) or not _count(timeout, 1):
        return {'ok': False, 'code': ARGUMENT_INVALID}
    if not _directory_ok(base, directory):
        return {'ok': False, 'code': DIRECTORY_REFUSED}
    if (type(files) is not dict or set(files) != set(HISTORY_FILES) or
            any(type(files[name]) is not bytes for name in HISTORY_FILES) or
            sum(len(files[name]) for name in HISTORY_FILES) > HISTORY_MAX_BYTES):
        return {'ok': False, 'code': ARGUMENT_INVALID}
    words = ['history', str(timeout), base, directory]
    try:
        value = _call(target, words, timeout, _SMALL_ANSWER_LIMIT, transport,
                      _history_program(files))
    except _Refused as exc:
        return {'ok': False, 'code': exc.code}
    if set(value) != {'ok', 'history'} or value['history'] != HISTORY_DIR:
        return {'ok': False, 'code': ANSWER_MALFORMED}
    return {'ok': True, 'history': HISTORY_DIR}


def remove(*, user, host, directory, timeout, base=_DEFAULT_BASE, transport=None):
    """Delete a directory ``prepare`` could have made, with its parent.

    The host refuses (``DIRECTORY_REFUSED``) unless the parent is a directory
    owned by the login user that holds this module's marker and nothing
    besides the marker and ``directory``, and unless ``directory``, when
    present, is itself a directory owned by the login user (not a link,
    regular file or other entry). A refusal changes nothing. A missing
    ``directory`` under a valid marker is still removed with its parent.
    Success: ``{'ok': True, 'state': 'REMOVED' | 'ALREADY_GONE'}``.
    """
    target = _target(user, host)
    if target is None or not _absolute(base) or not _count(timeout, 1):
        return {'ok': False, 'code': ARGUMENT_INVALID}
    if not _directory_ok(base, directory):
        return {'ok': False, 'code': DIRECTORY_REFUSED}
    return _remove_state(target, base, directory, timeout, transport)
