# #3560 section 4, slice S2 part B (ruling R5): the local exact-head test backend.
#
# remote_test_part4.py loads this part into llmtool.remote_test's namespace, like
# the other remote_test parts; import it through llmtool.remote_test only.
#
# run_remote_test(local=True) admits the Task, D6 head and modules exactly as for
# EC2 and GitHub-hosted, then _run_local runs the same admitted modules for the
# same exact result commit through selfdev_local_check (part A, PR #3613) only:
# part A exports the commit into a fresh temporary directory outside the
# canonical checkout and every worktree, runs one check there with a scrubbed
# environment and removes it again. Nothing runs in the D6 worktree; it only
# supplies the commit.
#
# The one check is a fixed driver program (_LOCAL_DRIVER). Like the EC2 remote
# program it runs each module in its own unittest process and keeps only the
# receipt facts (result, final lines, per-module counts, failing modules, log
# size and digest), never output text. It writes them to the check's own
# temporary directory, where _local_summary_runner reads them before part A
# removes the directory.
#
# The outcome is recorded in the existing shapes: a PASS, FAIL or TIMEOUT
# receipt validated by the existing _validate_remote_receipt and
# pass_receipt_covers and stored by the Task store's existing receipt checks,
# or a no-receipt outcome whose code starts with SELFDEV_LOCAL_. A stored
# receipt cannot carry a backend field, so a local receipt is named by its
# command digest (local_command_digest), which selfdev_test_backend.
# attempt_backend recognises. Nothing here falls back to, or switches to,
# another backend.

import sys

from . import local_check_runner, selfdev_local_check

SELFDEV_LOCAL_TIMEOUT = 'SELFDEV_LOCAL_TIMEOUT'
SELFDEV_LOCAL_RECEIPT_INVALID = 'SELFDEV_LOCAL_RECEIPT_INVALID'
SELFDEV_LOCAL_CONFIG_INVALID = 'SELFDEV_LOCAL_CONFIG_INVALID'

# Part A refusals made before anything ran are admission refusals; a run that
# is already active is an unavailable runner; every other refusal is unknown.
# None of them is a PASS.
_LOCAL_ADMISSION_REFUSALS = frozenset((
    selfdev_local_check.SELFDEV_LOCAL_INPUT_INVALID,
    selfdev_local_check.SELFDEV_LOCAL_REPOSITORY_INVALID,
    selfdev_local_check.SELFDEV_LOCAL_COMMIT_UNRESOLVED,
    selfdev_local_check.SELFDEV_LOCAL_COMMIT_MISMATCH,
    selfdev_local_check.SELFDEV_LOCAL_TREE_DIRTY,
    selfdev_local_check.SELFDEV_LOCAL_ENV_NOT_ALLOWED,
    selfdev_local_check.SELFDEV_LOCAL_TEMP_PLACE_INVALID,
))
_LOCAL_UNAVAILABLE_REFUSALS = frozenset((selfdev_local_check.SELFDEV_LOCAL_BUSY,))

_LOCAL_SUMMARY_NAME = 'llmtool-local-receipt.json'
_LOCAL_SUMMARY_LIMIT = 32768
_LOCAL_SUMMARY_FIELDS = frozenset((
    'result', 'ran_total', 'final', 'failures', 'module_results',
    'log_bytes', 'log_sha256'))
_LOCAL_EXIT_CODES = {'PASS': 0, 'FAIL': 1, 'TIMEOUT': 124}
_LOCAL_OUTPUT_BYTES = 65536
_LOCAL_DIGEST_DOMAIN = b'llmtool selfdev local exact-head test v1\0'

# A fixed program. Its only inputs are the module timeout and the admitted
# module names, each checked again here; no Task value becomes code.
#
# Review F1 (#3560 repair 1): each module's combined output is streamed, never
# held whole. The driver reads it in CHUNK-byte pieces, feeds every piece to
# the log digest and byte count, and keeps only the current partial line (at
# most LINE bytes), the last "Ran N tests" count and the last final-line
# candidate. A line longer than LINE bytes is dropped whole and is never a
# final line or a Ran line; LINE is the receipt's 512-character limit for a
# final line, so a kept final line always fits the receipt. The module timeout
# still bounds the run: at the deadline the module's process group is killed
# and the module is a TIMEOUT. The whole run's output is also bounded by OUT bytes,
# below the receipt's 20 MB log_bytes limit: a module whose output passes it
# is killed and is a failure, so the run still ends in a valid FAIL receipt.
#
# Review F1 (#3560 repair 2): a module's whole process group is stopped, not
# only its unittest process. For each module the driver first starts an anchor
# process (ANCHOR) as the leader of a new process group and starts the module
# in that group, so every child the module starts is in it too. When the module
# ends, times out or passes the output bound, the driver kills the whole group
# (the anchor, the module and every child left in it) while the anchor is still
# unreaped, so the group id can never name another process. If the driver is
# itself killed (part A's whole-check timeout kills only the driver's own
# group), the anchor reads end of file on its stdin and kills the group itself.
# A child that leaves the group on purpose (its own session or group) is out of
# reach of this cleanup.
_LOCAL_DRIVER = r'''import hashlib,json,os,re,selectors,signal,subprocess,sys,time
M=re.compile(r"test_[a-z0-9_]{1,80}\Z")
CHUNK=65536; LINE=512; OUT=16000000
if len(sys.argv)<3 or not re.fullmatch(r"[1-9][0-9]{0,8}",sys.argv[1]) or any(not M.fullmatch(x) for x in sys.argv[2:]): sys.exit(40)
ml=int(sys.argv[1]); mods=sys.argv[2:]
root=os.path.join(os.getcwd(),"tools","llmtool")
scratch=os.environ.get("TMPDIR","")
if not os.path.isabs(scratch) or not os.path.isdir(root): sys.exit(40)
INNER=("import os,sys,unittest\n"
       "root=sys.argv[1]\n"
       "sys.path.insert(0,root)\n"
       "import llmtool\n"
       "if os.path.dirname(os.path.realpath(llmtool.__file__))!=os.path.realpath(os.path.join(root,'llmtool')): sys.exit(77)\n"
       "unittest.main(module=None,argv=['unittest','discover','-s','tests','-p',sys.argv[2]+'.py'])\n")
ANCHOR=("import os\n"
        "try: os.read(0,1)\n"
        "except OSError: pass\n"
        "os.killpg(os.getpgrp(),9)\n")
def is_final(line):
    return bool(line.endswith("OK") or line.startswith("FAILED (") or
                re.fullmatch(r"OK(?: \((?:skipped=\d+|expected failures=\d+)(?:, (?:skipped=\d+|expected failures=\d+))*\))?", line) or
                line.endswith("FAILED") or line.startswith("ERROR"))
def passing_final(line):
    return line.endswith("OK") or re.fullmatch(r"OK \(skipped=[1-9][0-9]{0,5}\)", line) is not None
def scan(facts,piece):
    if len(piece)>LINE or not (b"Ran " in piece or b"OK" in piece or b"FAILED" in piece or b"ERROR" in piece): return
    line=piece.decode("utf8","replace").strip()
    found=re.match(r"Ran (\d+) tests? in ",line)
    if found: facts["ran"]=int(found.group(1))
    if is_final(line): facts["final"]=line
def feed(facts,data):
    parts=re.split(rb"[\r\n]",facts["buf"]+data)
    facts["buf"]=parts.pop()
    for part in parts:
        if facts["long"]: facts["long"]=False
        else: scan(facts,part)
    if len(facts["buf"])>LINE: facts["buf"]=b""; facts["long"]=True
def group(pgid):
    if sys.version_info>=(3,11): return {"process_group":pgid}
    return {"preexec_fn":lambda:os.setpgid(0,pgid)}
def kill_group(pgid):
    try: os.killpg(pgid,signal.SIGKILL)
    except OSError: pass
def run_module(mod,budget):
    facts={"buf":b"","long":False,"ran":0,"final":"NO_FINAL","bytes":0,"over":False}
    deadline=time.monotonic()+ml; timed_out=False; proc=None
    anchor=subprocess.Popen([sys.executable,"-I","-c",ANCHOR],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,**group(0))
    try:
        try: proc=subprocess.Popen([sys.executable,"-I","-c",INNER,root,mod],cwd=root,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,**group(anchor.pid))
        except (OSError,subprocess.SubprocessError): proc=None
        if proc is not None:
            fd=proc.stdout.fileno(); sel=selectors.DefaultSelector(); sel.register(fd,selectors.EVENT_READ)
            try:
                while True:
                    left=deadline-time.monotonic()
                    if left<=0: timed_out=True; break
                    if not sel.select(left): continue
                    data=os.read(fd,CHUNK)
                    if not data: break
                    log.update(data); facts["bytes"]+=len(data); feed(facts,data)
                    if facts["bytes"]>budget: facts["over"]=True; break
                if not timed_out and not facts["over"]:
                    try: proc.wait(timeout=max(deadline-time.monotonic(),0.001))
                    except subprocess.TimeoutExpired: timed_out=True
            finally:
                sel.close()
    finally:
        kill_group(anchor.pid)
        anchor.stdin.close(); anchor.wait()
        if proc is not None:
            proc.wait(); proc.stdout.close()
    if proc is None: return facts,1,False
    if not facts["long"] and facts["buf"]: scan(facts,facts["buf"])
    return facts,(124 if timed_out else proc.returncode),timed_out
def module_result(mod,ran,final):
    skip=re.search(r"skipped=(\d+)",final)
    return {"module":mod,"ran":ran,"skipped":int(skip.group(1)) if skip else 0,"final":final}
log=hashlib.sha256(); size=0; finals=[]; failures=[]; results=[]; ran=0; result="FAIL"
for mod in mods:
    facts,status,timed_out=run_module(mod,OUT-size)
    size+=facts["bytes"]
    final=facts["final"]; finals.append(final)
    entry=module_result(mod,facts["ran"],final); results.append(entry); ran+=entry["ran"]
    if facts["over"]:
        failures.append(mod); break
    if timed_out:
        result="TIMEOUT"; failures.append(mod); break
    if status or not passing_final(final) or entry["ran"]<=entry["skipped"]:
        failures.append(mod)
if result!="TIMEOUT" and not failures and ran>0: result="PASS"
summary={"result":result,"ran_total":ran,"final":finals,"failures":failures[:10],"module_results":results,"log_bytes":size,"log_sha256":log.hexdigest()}
fd=os.open(os.path.join(scratch,"llmtool-local-receipt.json"),os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,"O_NOFOLLOW",0),0o600)
with os.fdopen(fd,"wb") as handle: handle.write(json.dumps(summary,separators=(",",":"),sort_keys=True).encode())
sys.exit(0 if result=="PASS" else 124 if result=="TIMEOUT" else 1)
'''


def local_command_digest(sha, modules):
    """The command digest that names a local receipt, or None for bad input.

    It binds the local backend, the exact commit and the module list; the
    receipt carries both, so selfdev_test_backend.attempt_backend can name a
    stored receipt local by recomputing it. The domain is fixed so a receipt
    recorded now stays named local after the driver changes.
    """
    if (type(sha) is not str or _SHA.fullmatch(sha) is None or
            type(modules) is not list or not modules or
            any(type(item) is not str or _MODULE.fullmatch(item) is None
                for item in modules)):
        return None
    payload = json.dumps({'backend': selfdev_local_check.BACKEND_LOCAL, 'sha': sha,
                          'modules': modules}, separators=(',', ':'), sort_keys=True)
    return hashlib.sha256(_LOCAL_DIGEST_DOMAIN + payload.encode('ascii')).hexdigest()


def _local_test_timeouts(module_count=1):
    """(module, total) seconds from the #2281 remote test limits, capped for part A.

    #3745: the whole-run value follows the number of modules by the same rule
    as the EC2 call (_whole_run_limit); here the largest value it can take is
    part A's own timeout ceiling, which also still caps the policy value.
    """
    from . import repair_policy
    module_limit = repair_policy.remote_test_module_timeout_seconds()
    total_limit = repair_policy.remote_test_total_timeout_seconds()
    if (type(module_limit) is not int or type(total_limit) is not int or
            module_limit < 1 or total_limit < 1):
        raise ValueError('local test timeouts are invalid')
    ceiling = int(local_check_runner.MAX_TIMEOUT_SECONDS)
    total = min(_whole_run_limit(total_limit, module_limit, module_count, ceiling),
                ceiling)
    return min(module_limit, total), total


def _read_local_summary(directory):
    """The driver's summary from the check's temporary directory, else None."""
    if type(directory) is not str or not os.path.isabs(directory):
        return None
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)
    try:
        fd = os.open(os.path.join(directory, _LOCAL_SUMMARY_NAME), flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _LOCAL_SUMMARY_LIMIT:
            return None
        chunks, total = [], 0
        while True:
            chunk = os.read(fd, _LOCAL_SUMMARY_LIMIT + 1 - total)
            if not chunk:
                break
            total += len(chunk)
            if total > _LOCAL_SUMMARY_LIMIT:
                return None
            chunks.append(chunk)
    except OSError:
        return None
    finally:
        os.close(fd)
    try:
        value = json.loads(b''.join(chunks).decode('utf-8'))
    except Exception:
        return None
    if type(value) is not dict or set(value) != _LOCAL_SUMMARY_FIELDS:
        return None
    return value


def _local_summary_runner(capture):
    """A part A runner: local_check_runner.run_local_check, then read the summary."""
    def runner(argv, cwd, timeout_seconds, max_output_bytes, env):
        outcome = local_check_runner.run_local_check(
            argv, cwd, timeout_seconds, max_output_bytes, env)
        scratch = env.get('TMPDIR') if isinstance(env, dict) else None
        capture['summary'] = _read_local_summary(scratch)
        return outcome
    return runner


def _local_tree(root, sha):
    """The tree id of the exact commit in root, or None."""
    try:
        program = selfdev_local_check._git_program()
        code, out = selfdev_local_check._git(
            program, root, 'rev-parse', '--verify', '--quiet', sha + '^{tree}')
        tree = out.strip().decode('ascii') if code == 0 else None
    except Exception:
        return None
    return tree if type(tree) is str and _SHA.fullmatch(tree) else None


def _local_refusal_result(code):
    if code in _LOCAL_ADMISSION_REFUSALS:
        return 'ADMISSION_DENIED'
    if code in _LOCAL_UNAVAILABLE_REFUSALS:
        return 'UNAVAILABLE'
    return 'UNKNOWN'


def _run_local(store, task_id, task, executor_task, sha, modules, registration,
               local_check=None, hosted=False):
    """Run the admitted modules for sha on this machine through part A; record it.

    run_remote_test calls this after its Task, D6 head and module admission.
    registration is the D6 registration read there; its root supplies the
    exact commit. hosted is the caller's hosted flag: one attempt runs on
    exactly one backend, so both together are refused.
    """
    modules_list = list(modules)

    def outcome(result, code):
        reply = _record_outcome(store, task_id, task, result=result, code=code,
                                executor_task=executor_task, sha=sha,
                                modules=modules_list)
        return dict(reply, backend=selfdev_local_check.BACKEND_LOCAL)

    if hosted:
        return outcome('ADMISSION_DENIED', 'ARGUMENT_INVALID')
    root = getattr(registration, 'root', None)
    if type(root) is not str or not os.path.isabs(root):
        return outcome('ADMISSION_DENIED',
                       selfdev_local_check.SELFDEV_LOCAL_REPOSITORY_INVALID)
    try:
        module_limit, total_limit = _local_test_timeouts(len(modules_list))
    except Exception:
        return outcome('UNKNOWN', SELFDEV_LOCAL_CONFIG_INVALID)
    check = (selfdev_local_check.run_selfdev_local_check
             if local_check is None else local_check)
    capture = {}
    argv = [sys.executable, '-I', '-c', _LOCAL_DRIVER, str(module_limit), *modules_list]
    started = _now()
    try:
        checked = check(root, sha, argv, timeout_seconds=total_limit,
                        max_output_bytes=_LOCAL_OUTPUT_BYTES,
                        runner=_local_summary_runner(capture))
    except selfdev_local_check.SelfdevLocalCheckError as refusal:
        code = refusal.code
        if type(code) is not str or not code.startswith('SELFDEV_LOCAL_'):
            code = selfdev_local_check.SELFDEV_LOCAL_INTERNAL
        return outcome(_local_refusal_result(code), code)
    except Exception:
        return outcome('UNKNOWN', selfdev_local_check.SELFDEV_LOCAL_INTERNAL)
    ended = _now()
    if (type(checked) is not selfdev_local_check.SelfdevLocalCheckResult or
            checked.backend != selfdev_local_check.BACKEND_LOCAL or
            checked.commit != sha or
            type(checked.outcome) is not local_check_runner.LocalCheckResult):
        return outcome('UNKNOWN', SELFDEV_LOCAL_RECEIPT_INVALID)
    if checked.outcome.status == local_check_runner.STATUS_TIMEOUT:
        # The whole check ran out of time: like an EC2 SSH timeout, no receipt.
        return outcome('TIMEOUT', SELFDEV_LOCAL_TIMEOUT)
    summary = capture.get('summary')
    exit_code = checked.outcome.exit_code
    if (summary is None or checked.outcome.status != local_check_runner.STATUS_EXITED or
            type(exit_code) is not int or
            _LOCAL_EXIT_CODES.get(summary.get('result')) != exit_code):
        return outcome('UNKNOWN', SELFDEV_LOCAL_RECEIPT_INVALID)
    duration = checked.outcome.duration_seconds
    body = {
        'result': summary['result'], 'exit_code': exit_code,
        'source_sha': sha, 'tree': _local_tree(root, sha), 'fetch_head': checked.commit,
        'modules': modules_list, 'identity': {'uid': os.getuid()},
        'started_at': started, 'ended_at': ended,
        'elapsed_s': round(duration, 3) if type(duration) in (int, float) else None,
        'ran_total': summary['ran_total'], 'final': summary['final'],
        'failures': summary['failures'], 'log_bytes': summary['log_bytes'],
        'log_sha256': summary['log_sha256'], 'remote_log_path': None,
        'module_results': summary['module_results'],
    }
    try:
        raw = json.dumps(body, separators=(',', ':'), sort_keys=True).encode('utf-8')
    except (TypeError, ValueError):
        return outcome('UNKNOWN', SELFDEV_LOCAL_RECEIPT_INVALID)
    # The same receipt checks as an EC2 or hosted receipt with this content.
    parsed = _validate_remote_receipt(raw, sha=sha, modules=tuple(modules_list))
    if (parsed is None or
            (parsed['result'] == 'PASS' and not pass_receipt_covers(parsed, modules_list))):
        return outcome('UNKNOWN', SELFDEV_LOCAL_RECEIPT_INVALID)
    receipt = dict(parsed, task_id=task_id, run_id=task['run_id'],
                   executor_task=executor_task, pm_session=task['pm_session_id'],
                   command_digest=local_command_digest(sha, modules_list))
    receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
    saved = store.append_remote_test_receipt(task_id, receipt)
    record_remote_test_event(store, task_id, saved)
    return dict(saved, backend=selfdev_local_check.BACKEND_LOCAL)
