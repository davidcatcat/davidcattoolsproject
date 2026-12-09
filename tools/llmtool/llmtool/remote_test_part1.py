import ast
import hashlib
import io
import json
import os
import re
import secrets
import selectors
import shutil
import stat
import subprocess
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from .active_pm_inbox import record_remote_test_event, record_remote_test_outcome_event
from .errors import LLMToolError
from . import ai_github_exec, github_identity
from .task_completion import _github_get, _trusted_slug, read_d6_registration
from .task_store import TaskStore, _emitted_sensitive, _json_bytes

_SHA = re.compile(r'[0-9a-f]{40}\Z')
_REF = re.compile(r'(?:refs/pull/[0-9]+/head|[A-Za-z0-9][A-Za-z0-9._/-]{0,99})\Z')
_MODULE = re.compile(r'test_[a-z0-9_]{1,80}\Z')
_TASK = re.compile(r'[a-z0-9][a-z0-9-]{0,95}\Z')
_NONCE = re.compile(r'[0-9a-f]{32}\Z')
_HOSTED_WORKFLOW_PATH = '.github/workflows/llmtool-remote-test.yml'
_HOSTED_JOB_NAME = 'remote-test'
_HOSTED_LABELS = ('ubuntu-24.04',)
_HOSTED_RUNNER_GROUP = 'GitHub Actions'
_HOSTED_APP_ID = 15368
_HOSTED_ACTORS = (github_identity.owner_login(), github_identity.ai_login())
_HOSTED_TITLE_PREFIX = 'llmtool remote-test '
_HOSTED_ARTIFACT_PREFIX = 'remote-test-receipt-'
_HOSTED_ZIP_LIMIT = 65536
_HOSTED_MEMBER_LIMIT = 32768
_HOSTED_ZIP_MEMBER_LIMIT = 32768
_ZIP_LIMIT = 65536
_ZIP_MEMBER_LIMIT = 32768
_MEMBER_LIMIT = 32768
_HOSTED_PAGE_LIMIT = 10
_HOSTED_ARTIFACT_PAGE_LIMIT = 10
_ARTIFACT_ZIP_PATH = re.compile(r'actions/artifacts/[0-9]+/zip\Z')
_HOSTED_DISPATCH_PATH = 'actions/workflows/llmtool-remote-test.yml/dispatches'
_GH_PATH = '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin'
_REMOTE_LIMIT = 32768
_FAILURE_EXCERPT_LIMIT = 4096
_FAILURE_EXCERPT_LINES = 40
_SSH_TIMEOUT = 1800
_RECEIPT_FIELDS = frozenset((
    'result', 'exit_code', 'source_sha', 'tree', 'fetch_head', 'modules',
    'identity', 'started_at', 'ended_at', 'elapsed_s', 'ran_total', 'final',
    'failures', 'log_bytes', 'log_sha256', 'remote_log_path'))
_RECEIPT_FIELDS_WITH_EXCERPT = _RECEIPT_FIELDS | frozenset(('failure_excerpt',))
# #2119 WP-1: module_results is optional until every producer emits it.
_MODULE_RESULTS_FIELD = frozenset(('module_results',))
_RECEIPT_SHAPES = (_RECEIPT_FIELDS, _RECEIPT_FIELDS_WITH_EXCERPT)
_RECEIPT_SHAPES += tuple(shape | _MODULE_RESULTS_FIELD for shape in _RECEIPT_SHAPES)


def _valid_failure_excerpt(value):
    if type(value) is not str or len(value.splitlines()) > _FAILURE_EXCERPT_LINES:
        return False
    try:
        return len(value.encode('utf-8')) <= _FAILURE_EXCERPT_LIMIT
    except UnicodeError:
        return False

# This is deliberately a fixed program. Dynamic values arrive as individually
# validated argv words; no Task value becomes a command or script fragment.
_REMOTE_SCRIPT = r'''import fcntl,hashlib,json,math,os,re,shutil,stat,subprocess,sys,tempfile,time
from datetime import datetime,timezone
if len(sys.argv)<7: sys.exit(40)
sha,ref,repo,python,ml,tl,*mods=sys.argv[1:]
R=re.compile(r"[0-9a-f]{40}\Z"); F=re.compile(r"(?:refs/pull/[0-9]+/head|[A-Za-z0-9][A-Za-z0-9._/-]{0,99})\Z"); M=re.compile(r"test_[a-z0-9_]{1,80}\Z"); D=re.compile(r"[0-9]{1,9}\Z")
SENSITIVE=re.compile(r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|(?:(?<![A-Za-z0-9_])(?:AKIA|ASIA)[A-Z0-9]{16}\b|(?<!(?-i:[A-Za-z0-9_]))(?:AKIA|ASIA)[A-Z0-9]{16}(?=(?-i:[^\W\x00-\x7f])))|\bsk-[A-Za-z0-9_-]{12,}|\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}|\bxox[abprs]-[A-Za-z0-9-]{20,}|\b(?:bearer|basic)\s+\S+|\b[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@|\b[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b|[\"']?\b(?:api[_-]?key|password|passwd|token|secret|access[_-]?token|client[_-]?secret|aws_secret_access_key)[\"']?\s*[:=]",re.I)
if not R.fullmatch(sha) or not F.fullmatch(ref) or not mods or any(not M.fullmatch(x) for x in mods) or not D.fullmatch(ml) or not D.fullmatch(tl) or int(ml)<1 or int(tl)<61 or int(ml)>int(tl)-60: sys.exit(40)
started=datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00","Z"); begin=time.monotonic(); work_deadline=begin+int(tl)-60; deadline=begin+int(tl); log=b""; result="FAIL"; code=1; tree=None; fetch=None; finals=[]; failures=[]; ran=0; uid=None; log_path=None; work=None
module_results=[]
def failure_excerpt(outputs,work,home):
    max_lines=40; max_bytes=4096
    blocks=[]
    def safe_line(line):
        line=line.replace(work,"<REMOTE_WORKDIR>").replace(home,"<REMOTE_HOME>")
        if not SENSITIVE.search(line): return line
        # A fully-qualified unittest test id has three dot-separated parts,
        # which can resemble the broad JWT detector. Ignore only that shape
        # inside a conventional FAIL/ERROR header, while still screening any
        # credential marker elsewhere on the header.
        if re.fullmatch(r"(?:FAIL|ERROR): [A-Za-z0-9_.-]+ \([A-Za-z0-9_.]+\)",line):
            without_test_id=re.sub(r"\([A-Za-z0-9_.]+\)","()",line)
            if not SENSITIVE.search(without_test_id): return line
        return None
    def report_lines(lines):
        found=[]; matched=False
        index=0
        while index<len(lines):
            if not re.match(r"^(?:FAIL|ERROR): ",lines[index]): index+=1; continue
            matched=True
            block=[]
            header=safe_line(lines[index])
            if header is not None: block.append(header)
            index+=1
            # unittest places a dashed separator between the failure header
            # and its traceback. Skip it, then retain the traceback up to the
            # next report separator (or the closing dashes before the summary).
            if index<len(lines) and re.match(r"^(?:={10,}|-{10,})$",lines[index]):
                index+=1
            while index<len(lines) and not re.match(r"^(?:={10,}|-{10,})$",lines[index]):
                line=safe_line(lines[index])
                if line is not None: block.append(line)
                index+=1
            found.extend(block)
        return found,matched
    def tail_lines(lines):
        kept=[]; size=0
        for line in reversed(lines):
            safe=safe_line(line)
            if safe is None: continue
            encoded=(safe+"\n").encode("utf8")
            if len(kept)>=max_lines or size+len(encoded)>max_bytes:
                if kept: break
                # #3811 F2: a single final line larger than the whole excerpt
                # must still leave a bounded, filtered representation instead
                # of producing an empty excerpt.
                room=max_bytes-size-1
                if room<=0: break
                safe=safe.encode("utf8")[:room].decode("utf8","ignore")
                if not safe: break
                kept.append(safe); size+=len(safe.encode("utf8"))+1
                break
            kept.append(safe); size+=len(encoded)
        kept.reverse()
        return kept
    # failed_outputs holds stdout and stderr for each failed module, in order.
    # #3811: a module that aborts prints no unittest report block, so keep the
    # filtered tail of its output instead of returning an empty excerpt. Report
    # blocks stay first so a module that prints one keeps its earlier excerpt.
    module_tails=[]
    for offset in range(0,len(outputs),2):
        pair=outputs[offset:offset+2]
        found=[]
        matched=False
        for output in pair:
            excerpt_lines,report=report_lines(output.decode("utf8","replace").splitlines())
            found.extend(excerpt_lines)
            matched=matched or report
        # #3811 F1: a report block that safe_line filters away entirely must
        # not fall back to unrelated module output; keep the pre-existing
        # empty result for that module.
        if matched:
            blocks.extend(found)
        else:
            lines=[]
            for output in pair:
                lines.extend(output.decode("utf8","replace").splitlines())
            module_tails.append(tail_lines(lines))
    # #3811 F1 (v4): select the report-block excerpt exactly as a report-only
    # run does, then give aborted-module tails the remaining budget. This keeps
    # the pre-#3811 excerpt byte for byte whenever a failed module prints a
    # unittest failure/error block, while a bare traceback still keeps its
    # newest filtered lines when no report block is present.
    report_kept=[]; report_size=0
    for line in blocks:
        encoded=(line+"\n").encode("utf8")
        if len(report_kept)>=max_lines or report_size+len(encoded)>max_bytes: break
        report_kept.append(line); report_size+=len(encoded)
    tails=[]
    nonempty=[tail for tail in module_tails if tail]
    remaining_lines=max_lines-len(report_kept)
    remaining_bytes=max_bytes-report_size
    if nonempty and remaining_lines>0 and remaining_bytes>1:
        # #3811 F1: divide the remaining excerpt budget across aborted modules
        # so an early long tail cannot consume it and hide a later traceback.
        # Each module keeps its newest lines, as tail_lines did.
        participants=len(nonempty)
        line_cap=max(1,remaining_lines//participants)
        byte_cap=max(1,remaining_bytes//participants)
        for tail in nonempty:
            kept_tail=[]; size=0
            for line in reversed(tail):
                encoded=(line+"\n").encode("utf8")
                if len(kept_tail)>=line_cap or size+len(encoded)>byte_cap:
                    # #3811 F1: a module whose newest line alone exceeds its
                    # share still keeps a bounded, filtered final line.
                    if not kept_tail and size==0 and line_cap>0 and byte_cap>1:
                        line=line.encode("utf8")[:byte_cap-1].decode("utf8","ignore")
                        if line: kept_tail.append(line)
                    break
                kept_tail.append(line); size+=len(encoded)
            kept_tail.reverse(); tails.extend(kept_tail)
    kept=report_kept+tails
    # #3811 F1: keep the hard excerpt bounds even when many aborted modules each
    # retain their minimum line.
    if len(kept)>max_lines or sum(len(line.encode("utf8"))+1 for line in kept)>max_bytes:
        bounded=[]; size=0
        for line in kept:
            encoded=(line+"\n").encode("utf8")
            if len(bounded)>=max_lines or size+len(encoded)>max_bytes: break
            bounded.append(line); size+=len(encoded)
        kept=bounded
    return "\n".join(kept)
def run(argv,limit=None,cleanup=False,**kw):
    end=deadline if cleanup else work_deadline
    left=end-time.monotonic()
    if left<=0: raise subprocess.TimeoutExpired(argv,0)
    seconds=min(left,limit) if limit is not None else left
    capture_stderr=kw.pop("capture_stderr",False)
    return subprocess.run(argv,stdout=subprocess.PIPE,
        stderr=subprocess.PIPE if capture_stderr else subprocess.STDOUT,
        check=False,timeout=max(.1,seconds),**kw)
def nobody(work,argv,env=None):
    values={"PATH":"/usr/bin:/bin","HOME":work+"/.home","TMPDIR":work+"/.tmp","GIT_OPTIONAL_LOCKS":"0","PYTHONNOUSERSITE":"1","PIP_DISABLE_PIP_VERSION_CHECK":"1","PIP_NO_INPUT":"1"}
    values.update(env or {})
    return ["sudo","-n","-u","nobody","env","-i","-C",work]+[k+"="+v for k,v in values.items()]+argv
def nobody_run(work,argv,limit=None,env=None,cleanup=False,**kw):
    end=deadline if cleanup else work_deadline
    left=end-time.monotonic()
    if left<=4: raise subprocess.TimeoutExpired(argv,0)
    seconds=min(left-1,limit) if limit is not None else left-1
    command_seconds=max(1,math.floor(seconds)-2)
    wrapped=nobody(work,["/usr/bin/timeout","--signal=TERM","--kill-after=2s",str(command_seconds),*argv],env)
    return run(wrapped,limit=command_seconds+4,cleanup=cleanup,**kw)
def nobody_cli(argv,limit=10,cleanup=False):
    end=deadline if cleanup else work_deadline
    left=end-time.monotonic()
    if left<=4: raise subprocess.TimeoutExpired(argv,0)
    command_seconds=max(1,math.floor(min(left-1,limit))-2)
    return run(["sudo","-n","-u","nobody","/usr/bin/timeout","--signal=TERM","--kill-after=2s",str(command_seconds),*argv],limit=command_seconds+4,cleanup=cleanup)
def open_lock(path):
    try: fd=os.open(path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
    except OSError: sys.exit(76)
    try: info=os.fstat(fd)
    except OSError: os.close(fd); sys.exit(76)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or
            info.st_mode&0o777!=0o600 or info.st_nlink!=1):
        os.close(fd); sys.exit(76)
    try: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError: os.close(fd); raise
    return fd
def final_line(lines):
    return next((line for line in reversed(lines)
                 if line.endswith("OK") or line.startswith("FAILED (") or
                 re.fullmatch(r"OK(?: \((?:skipped=\d+|expected failures=\d+)(?:, (?:skipped=\d+|expected failures=\d+))*\))?", line) or
                 line.endswith("FAILED") or line.startswith("ERROR")), "NO_FINAL")
def passing_final(line):
    return line.endswith("OK") or re.fullmatch(r"OK \(skipped=[1-9][0-9]{0,5}\)", line) is not None
def module_result(mod,test_output,final):
    ran=0
    for line in test_output.decode("utf8","replace").splitlines():
        found=re.match(r"Ran (\d+) tests? in ",line.strip())
        if found: ran=int(found.group(1))
    skip=re.search(r"skipped=(\d+)",final)
    return {"module":mod,"ran":ran,"skipped":int(skip.group(1)) if skip else 0,"final":final}
try: lock_fd=open_lock(os.path.expanduser("~")+"/.llmtool-remote-test.lock")
except BlockingIOError: sys.exit(75)
cleanup_source="""import os,re,shutil,stat,sys,time
uid=os.getuid(); now=time.time(); keep=sys.argv[1] if len(sys.argv)>1 else ""; test=re.compile(r"llmtool-remote-test\\.[A-Za-z0-9]+\\Z"); logs=re.compile(r"llmtool-remote-log\\.[A-Za-z0-9]+\\Z"); owned_dirs=[]
for entry in os.scandir("/tmp"):
 if not (test.fullmatch(entry.name) or logs.fullmatch(entry.name)): continue
 try:
  info=entry.stat(follow_symlinks=False)
  if not stat.S_ISDIR(info.st_mode) or info.st_uid!=uid or info.st_mode&0o777!=0o700: continue
  if now-info.st_mtime>86400: shutil.rmtree(entry.path)
  else: owned_dirs.append((info.st_mtime,entry.path,entry.path==keep or entry.path+"/remote-test.log"==keep))
 except OSError: pass
owned_dirs.sort(key=lambda item:(item[2],item[0]),reverse=True)
for _,path,_ in owned_dirs[20:]:
 try: shutil.rmtree(path)
 except OSError: pass"""
def cleanup_stale():
    return nobody_cli([python,"-c",cleanup_source,log_path or ""],limit=20,cleanup=True)
def mark(name):
    sys.stderr.write("LLMTOOL_REMOTE_PHASE:"+name+"\n")
    sys.stderr.flush()
def mark_module(index,total):
    sys.stderr.write(f"LLMTOOL_REMOTE_MODULE:{index}/{total}\n")
    sys.stderr.flush()
stage="workspace"; failed_outputs=[]
try:
    mark("workspace")
    cleanup_stale()
    f=run(["git","-C",repo,"fetch","--no-tags","--end-of-options","origin",ref],limit=120)
    log+=f.stdout
    q=run(["git","-C",repo,"rev-parse","--verify","FETCH_HEAD"],limit=10)
    fetch=q.stdout.decode("ascii","replace").strip() if q.returncode==0 else None
    if fetch != sha:
        result="SHA_MISMATCH"; code=41
    else:
        t=run(["git","-C",repo,"rev-parse",sha+"^{tree}"],limit=10); log+=t.stdout
        tree=t.stdout.decode("ascii","replace").strip() if t.returncode==0 else None
        made=nobody_cli(["mktemp","-d","/tmp/llmtool-remote-test.XXXXXX"])
        log+=made.stdout; work=made.stdout.decode("utf8","replace").strip()
        if made.returncode or not re.fullmatch(r"/tmp/llmtool-remote-test\.[A-Za-z0-9]+",work): raise RuntimeError("workspace")
        uidrun=nobody_cli(["id","-u"],limit=5); uid=int(uidrun.stdout.strip())
        info=os.stat(work)
        if info.st_uid!=uid or info.st_mode&0o777!=0o700: raise RuntimeError("workspace")
        try:
            stage="archive"; mark("archive")
            dirs=nobody_cli(["mkdir","-m","700","--",work+"/.home",work+"/.tmp"])
            log+=dirs.stdout
            if dirs.returncode: raise RuntimeError("environment")
            archive=run(["git","-C",repo,"archive",sha],limit=30)
            log+=archive.stdout[:0]
            extracted=nobody_run(work,["tar","-xf","-","-C",work],limit=30,input=archive.stdout)
            log+=extracted.stdout
            if archive.returncode or extracted.returncode: raise RuntimeError("archive")
            stage="venv"; mark("venv")
            v=nobody_run(work,[python,"-m","venv",work+"/venv"],limit=60); log+=v.stdout
            if v.returncode: raise RuntimeError("venv")
            stage="requirements"; mark("requirements")
            pip=nobody_run(work,[work+"/venv/bin/python","-m","pip","install","-r","tools/llmtool/requirements-ci.txt"],limit=180); log+=pip.stdout
            if pip.returncode: raise RuntimeError("requirements")
            stage="package"; mark("package")
            package=nobody_run(work,[work+"/venv/bin/python","-m","pip","install","--no-deps","-e","tools/llmtool"],limit=180); log+=package.stdout
            if package.returncode: raise RuntimeError("package")
            stage="tests"; mark("tests")
            for idx,mod in enumerate(mods,1):
                mark_module(idx,len(mods))
                test=nobody_run(work+"/tools/llmtool",[work+"/venv/bin/python","-m","unittest","discover","-s","tests","-p",mod+".py"],limit=int(ml),env={"HOME":work+"/.home","TMPDIR":work+"/.tmp"},capture_stderr=True)
                test_output=test.stdout+(test.stderr or b""); log+=test_output
                lines=[x.decode("utf8","replace").strip() for x in test_output.splitlines() if b"Ran " in x or b"OK" in x or b"FAILED" in x or b"ERROR" in x]
                final=final_line(lines)
                finals.append(final)
                entry=module_result(mod,test_output,final); module_results.append(entry); ran+=entry["ran"]
                if test.returncode==124:
                    result="TIMEOUT"; code=124; failures.append(mod); break
                if test.returncode or not passing_final(final) or entry["ran"]<=entry["skipped"]:
                    result="FAIL"; code=test.returncode or 1
                    failures.append(mod); failed_outputs.extend((test.stdout,test.stderr or b""))
            if result!="TIMEOUT" and code==1 and len(failures)==0 and ran>0: result="PASS"; code=0
        finally:
            if work:
                mark("cleanup")
                gone=nobody_cli(["rm","-rf","--",work],cleanup=True); log+=gone.stdout
except subprocess.TimeoutExpired as exc:
    result="TIMEOUT"; code=124; log+=exc.stdout or b""; log+=f"REMOTE_STAGE_FAILED {stage} {type(exc).__name__}\n".encode()
except Exception as exc:
    if result not in ("SHA_MISMATCH","TIMEOUT"): result="FAIL"
    code=code or 1; log+=f"REMOTE_STAGE_FAILED {stage} {type(exc).__name__}\n".encode()
mark("cleanup")
log_dir_run=nobody_cli(["mktemp","-d","/tmp/llmtool-remote-log.XXXXXX"],cleanup=True)
log_dir=log_dir_run.stdout.decode("utf8","replace").strip()
if log_dir_run.returncode==0:
    nobody_uid=int(nobody_cli(["id","-u"],limit=5,cleanup=True).stdout.strip())
    log_info=os.stat(log_dir)
    if log_info.st_uid!=nobody_uid or log_info.st_mode&0o777!=0o700: log_dir_run.returncode=1
log_path=log_dir+"/remote-test.log" if log_dir_run.returncode==0 else None
# Full output remains on EC2 in a private, unique directory owned by nobody.
saver=nobody_run(log_dir,[python,"-c","import sys; open(sys.argv[1], 'wb').write(sys.stdin.buffer.read())",log_path],limit=10,env={"HOME":log_dir,"TMPDIR":log_dir},cleanup=True,input=log) if log_path and re.fullmatch(r"/tmp/llmtool-remote-log\.[A-Za-z0-9]+/remote-test\.log",log_path) else None
if saver is None or saver.returncode: result="UNKNOWN"; code=1
cleanup_stale()
ended=datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00","Z")
receipt={"result":result,"exit_code":code,"source_sha":sha,"tree":tree,"fetch_head":fetch,"modules":mods,"identity":{"uid":uid},"started_at":started,"ended_at":ended,"elapsed_s":round(time.monotonic()-begin,3),"ran_total":ran,"final":finals,"failures":failures[:10],"log_bytes":len(log),"log_sha256":hashlib.sha256(log).hexdigest(),"remote_log_path":log_path}
if result!="PASS": receipt["failure_excerpt"]=failure_excerpt(failed_outputs,work or "<REMOTE_WORKDIR>",os.path.expanduser("~"))
if module_results: receipt["module_results"]=module_results
raw=json.dumps(receipt,separators=(",",":"),sort_keys=True).encode()
mark("receipt")
print(raw.decode() if len(raw)<=32768 else "{}")
os.close(lock_fd)
'''


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


_CONFIG_MISSING = 'ADMISSION_DENIED: remote test config is missing or invalid'
_CONFIG_INVALID = 'ADMISSION_DENIED: remote test config is invalid'
_HOST_UNKNOWN = 'ADMISSION_DENIED: remote test host is unknown'
_CONFIG_REQUIRED = frozenset(('host', 'user', 'repo_path', 'python'))
# #3920: optional per-host SSH settings. A host that sets none of them gets
# exactly the pre-#3920 SSH command (ConnectTimeout=10, no keep-alive).
_CONNECT_TIMEOUT_DEFAULT = 10
# The connection wait must fit inside the fixed margin between the whole-run
# limit and the SSH timeout (remote_test_part2 _REMOTE_SSH_TIMEOUT_MARGIN_SECONDS
# is 60), so a slow cold start cannot eat into the remote run's own time.
_CONNECT_TIMEOUT_MAX = 59
_SERVER_ALIVE_INTERVAL_MAX = 300
_SERVER_ALIVE_COUNT_MAX = 10
_SSH_INT_OPTIONS = (
    ('connect_timeout', _CONNECT_TIMEOUT_MAX),
    ('server_alive_interval', _SERVER_ALIVE_INTERVAL_MAX),
    ('server_alive_count_max', _SERVER_ALIVE_COUNT_MAX),
)
_CONFIG_OPTIONAL = frozenset(key for key, _ in _SSH_INT_OPTIONS)
# #3920 multi-host config: {"hosts": [entry, ...], "default": name,
# optional "spread": "by_place"}. Each entry is a single-host config plus a name.
_HOST_NAME = re.compile(r'[a-z0-9][a-z0-9-]{0,31}\Z')
_MAX_HOSTS = 8
_HOST_SPREADS = ('by_place',)
_MULTI_REQUIRED = frozenset(('hosts', 'default'))
_MULTI_OPTIONAL = frozenset(('spread',))


def _ssh_int(entry, key, high):
    """A validated integer SSH option value in 1..high, or None when unset."""
    if key not in entry:
        return None
    value = entry[key]
    if type(value) is not int or not 1 <= value <= high:
        raise LLMToolError(_CONFIG_INVALID)
    return value


def _host_entry(value, *, named):
    """Validate one host entry (the whole single-host config, or one named entry)."""
    required = _CONFIG_REQUIRED | ({'name'} if named else frozenset())
    if (type(value) is not dict or not required <= set(value) or
            not set(value) <= required | _CONFIG_OPTIONAL or
            any(type(value[k]) is not str or not value[k] for k in required)):
        raise LLMToolError(_CONFIG_MISSING)
    if (re.fullmatch(r'[A-Za-z0-9.-]{1,253}', value['host']) is None or
            re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,31}', value['user']) is None or
            re.fullmatch(r'/[A-Za-z0-9._/-]{1,512}', value['repo_path']) is None or
            '..' in value['repo_path'].split('/') or
            re.fullmatch(r'/[A-Za-z0-9._/-]{1,256}', value['python']) is None or
            '..' in value['python'].split('/') or
            (named and _HOST_NAME.fullmatch(value['name']) is None)):
        raise LLMToolError(_CONFIG_INVALID)
    for key, high in _SSH_INT_OPTIONS:
        _ssh_int(value, key, high)
    if 'server_alive_count_max' in value and 'server_alive_interval' not in value:
        raise LLMToolError(_CONFIG_INVALID)
    return value


def _multi_host_config(value):
    if (not _MULTI_REQUIRED <= set(value) or
            not set(value) <= _MULTI_REQUIRED | _MULTI_OPTIONAL or
            type(value['hosts']) is not list or not 1 <= len(value['hosts']) <= _MAX_HOSTS):
        raise LLMToolError(_CONFIG_MISSING)
    hosts = [_host_entry(item, named=True) for item in value['hosts']]
    names = [entry['name'] for entry in hosts]
    if (len(set(names)) != len(names) or type(value['default']) is not str or
            value['default'] not in names or
            ('spread' in value and (type(value['spread']) is not str or
                                    value['spread'] not in _HOST_SPREADS))):
        raise LLMToolError(_CONFIG_INVALID)
    return value


def _config(path=None):
    """Read the remote-test config: the single-host form, or the #3920 multi-host form.

    The single-host form ({host, user, repo_path, python}) is accepted and
    returned exactly as before; it may also set the optional per-host SSH
    values. A config with ``hosts`` is the multi-host form.
    """
    path = Path(path or Path.home() / '.config/llmtool/remote-test.json')
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or
                info.st_size > 4096):
            raise ValueError
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, json.JSONDecodeError):
        raise LLMToolError(_CONFIG_MISSING) from None
    if type(value) is not dict:
        raise LLMToolError(_CONFIG_MISSING)
    if 'hosts' in value:
        return _multi_host_config(value)
    return _host_entry(value, named=False)


def _select_host(config, label, requested=None):
    """#3920: choose the EC2 host for one run; return ``(name, host entry)``.

    Deterministic, with no retry on another host:

    - single-host config: ``(None, config)``; a requested host is refused,
      since that config names no hosts. ``None`` means the pre-#3920
      behaviour: no host field, the #3657 line and the unchanged SSH command;
    - multi-host config, ``requested`` given (the PM's explicit choice): that
      named host, else refused;
    - ``"spread": "by_place"``: the host at index SHA-256(label) mod the
      number of hosts, in config order, so one Task or incident always goes
      to the same host;
    - otherwise the config's ``default`` host.

    An unknown requested host raises LLMToolError (``_HOST_UNKNOWN``).
    """
    if 'hosts' not in config:
        if requested is not None:
            raise LLMToolError(_HOST_UNKNOWN)
        return None, config
    hosts = config['hosts']
    if requested is not None:
        for entry in hosts:
            if type(requested) is str and entry['name'] == requested:
                return entry['name'], entry
        raise LLMToolError(_HOST_UNKNOWN)
    if config.get('spread') == 'by_place' and type(label) is str:
        digest = hashlib.sha256(label.encode('utf-8')).digest()
        entry = hosts[int.from_bytes(digest[:8], 'big') % len(hosts)]
        return entry['name'], entry
    entry = next(item for item in hosts if item['name'] == config['default'])
    return entry['name'], entry


def _ssh_timeout():
    from . import developer_routes
    try:
        return developer_routes.remote_test_timeout()
    except developer_routes.RouteError:
        raise LLMToolError('ADMISSION_DENIED: remote test timeout config is invalid') from None


def _task_path_modules(task, profile=None):
    """Declared test module stems; () when the TestProfile is unusable."""
    if profile is None:
        profile = _remote_test_profile()
    if profile is None:
        return ()
    return tuple(sorted({stem for stem, _ in _declared_module_paths(profile, task)}))


def _admitted_modules(task):
    profile = _remote_test_profile()
    if profile is None:
        return ()
    declared = _task_path_modules(task, profile)
    if declared:
        return declared
    completion = task.get('completion')
    evidence = completion.get('evidence') if type(completion) is dict else None
    callback = task.get('developer', {}).get('direct_result_callback') if type(task.get('developer')) is dict else None
    callback_evidence = callback.get('evidence') if type(callback) is dict else None
    if (type(callback) is dict and type(callback_evidence) is dict and
            (callback.get('state') == 'PM_EVIDENCE_READY' or
             (callback.get('state') == 'WAITING_EXECUTOR' and
              callback.get('missing_gates') == ['TEST_FAILED'] and
              callback_evidence.get('verification_state') == 'FAILED'))):
        evidence = callback_evidence
    tests = evidence.get('tests') if type(evidence) is dict else None
    if type(tests) is not list:
        return ()
    names = set()
    for test in tests:
        path = test.get('path') if type(test) is dict else None
        names.add(_remote_module_stem(profile, path or ''))
    names.discard(None)
    return tuple(sorted(names))
