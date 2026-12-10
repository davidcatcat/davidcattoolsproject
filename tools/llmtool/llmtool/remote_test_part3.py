# #1706 R9: reproduce a main incident's failing modules on EC2 ------------------

INCIDENT_UNKNOWN = 'INCIDENT_UNKNOWN'
INCIDENT_UNREADABLE = 'INCIDENT_UNREADABLE'
INCIDENT_NOT_OPEN = 'INCIDENT_NOT_OPEN'
INCIDENT_ARGUMENT_INVALID = 'INCIDENT_ARGUMENT_INVALID'
INCIDENT_SHA_NOT_RECORDED = 'INCIDENT_SHA_NOT_RECORDED'
INCIDENT_MODULE_NOT_FAILING = 'INCIDENT_MODULE_NOT_FAILING'
INCIDENT_MODULE_CAP = 'INCIDENT_MODULE_CAP'
INCIDENT_CONFIG_INVALID = 'CONFIG_INVALID'
INCIDENT_RECEIPT_SENSITIVE = 'RECEIPT_SENSITIVE'
INCIDENT_RECEIPT_INCONSISTENT = 'RECEIPT_INCONSISTENT'


def _screen_incident_receipt(parsed):
    """Screen every output-derived field of a validated receipt (PR #1763, CWE-532).

    ``final`` lines and ``failure_excerpt`` go through the sensitive screen; a
    hit refuses the receipt (None). A final line outside the unittest summary
    grammar becomes ``FINAL_REDACTED``; the store checks both again.
    """
    from . import main_incident_store as incident_store
    finals = parsed['final']
    excerpt = parsed.get('failure_excerpt')
    values = list(finals) + ([excerpt] if excerpt is not None else [])
    if any(_emitted_sensitive(value) for value in values):
        return None
    screened = dict(parsed)
    screened['final'] = [line if incident_store.FINAL_SUMMARY.fullmatch(line)
                         else incident_store.FINAL_REDACTED for line in finals]
    return screened


def _incident_denied(code, incident_id):
    """A refusal before anything ran; nothing is recorded anywhere."""
    from . import main_incident_store as incident_store
    safe = (incident_id if type(incident_id) is str and
            incident_store.INCIDENT_ID.fullmatch(incident_id) else None)
    return {'result': 'ADMISSION_DENIED', 'code': code, 'incident_id': safe,
            'persisted': False}


def run_incident_remote_test(incident_id, *, sha, modules=(), root=None,
                             config_path=None, transport=None, now=None, host=None):
    """Run a main incident's failing modules at one of its SHAs over EC2 SSH.

    Admission (stable codes; nothing runs): the incident is readable and open,
    ``sha`` is recorded in it, every module is recorded as failing (empty: all
    of them), within MAX_REMOTE_MODULES. The run is the Task session (same
    remote program, timeout and receipt validation). Output fields are screened
    again (RECEIPT_SENSITIVE) and a contradictory receipt is RECEIPT_INCONSISTENT,
    both recorded without the receipt. The SHA is the fetched ref; nothing
    pushes or touches CI. The result (sha, modules, result, code, receipt,
    where=EC2, host) goes to the incident, never a Task. ``transport``, ``root``
    and ``now`` are injectable. #3920: ``host`` as on the Task path.
    """
    from . import main_incident_store as incident_store
    if type(incident_id) is not str or not incident_store.INCIDENT_ID.fullmatch(incident_id):
        return _incident_denied(INCIDENT_UNKNOWN, incident_id)
    if (type(sha) is not str or not _SHA.fullmatch(sha) or
            type(modules) not in (tuple, list, set, frozenset) or
            any(type(item) is not str or not _MODULE.fullmatch(item) for item in modules)):
        return _incident_denied(INCIDENT_ARGUMENT_INVALID, incident_id)
    denial, record = _incident_check(incident_id, sha, root)
    if denial is not None:
        return denial
    failing = incident_store.failing_modules(record)
    selected = tuple(sorted(set(modules or failing)))
    if len(selected) > incident_store.MAX_REMOTE_MODULES:
        return _incident_denied(INCIDENT_MODULE_CAP, incident_id)
    if not selected or not set(selected) <= failing:
        return _incident_denied(INCIDENT_MODULE_NOT_FAILING, incident_id)
    try:
        host_name, config = _select_host(config_path, host)
    except RemoteHostUnknown:
        return _incident_denied(REMOTE_HOST_UNKNOWN, incident_id)
    except LLMToolError:
        return _incident_denied(INCIDENT_CONFIG_INVALID, incident_id)
    try:
        timeout = _ssh_timeout()
        module_timeout, total_timeout = _remote_test_timeouts(
            timeout, module_count=len(selected))
        argv = _ssh_argv(config, sha, sha, selected, module_timeout, total_timeout)
    except LLMToolError:
        return _incident_denied(INCIDENT_CONFIG_INVALID, incident_id)
    try:
        line_dir = _host_line_dir(host_name)
    except _ec2_line.LineUnsafe:
        return _incident_denied(_ec2_line.LINE_UNSAFE, incident_id)
    command_digest = _command_digest(argv)

    def finish(result, code, receipt=None):
        entry = {'sha': sha, 'modules': list(selected), 'result': result, 'code': code,
                 'receipt': receipt, 'where': incident_store.REMOTE_TEST_WHERE,
                 'recorded_at': incident_store.utc_stamp(now), 'host': host_name}
        return incident_store.record_remote_test(incident_id, entry, root)

    def session(send):
        try:
            result = send()
        except subprocess.TimeoutExpired:
            return finish('TIMEOUT', 'SSH_TIMEOUT')
        except (OSError, ConnectionError):
            return finish('UNAVAILABLE', 'SSH_UNAVAILABLE')
        stdout = result.stdout if type(result.stdout) is bytes else str(result.stdout).encode()
        if result.returncode != 0 and not stdout:
            code = {75: 'REMOTE_BUSY', 76: 'REMOTE_LOCK_UNSAFE'}.get(result.returncode, 'SSH_FAILED')
            return finish('UNAVAILABLE', code)
        parsed = _validate_remote_receipt(stdout, sha=sha, modules=selected)
        if parsed is None:
            _receipt_reason.report_refusal(stdout, limit=_REMOTE_LIMIT, shapes=_RECEIPT_SHAPES)
            return finish('UNKNOWN', 'RECEIPT_INVALID')
        # #2119 WP-1: keep the incident receipt shape unchanged (design section 5.2).
        parsed.pop('module_results', None)
        screened = _screen_incident_receipt(parsed)
        if screened is None:
            return finish('UNKNOWN', INCIDENT_RECEIPT_SENSITIVE)
        receipt = dict(screened, incident_id=incident_id, command_digest=command_digest,
                       host=host_name)
        if not incident_store.receipt_consistent(receipt):
            return finish('UNKNOWN', INCIDENT_RECEIPT_INCONSISTENT)
        receipt['receipt_digest'] = incident_store.remote_test_digest(receipt)
        return finish(parsed['result'], None, receipt)

    if transport is None:
        transport = _ssh_transport
    # #3657: the same per-user EC2 line as the Task path (ec2_test_line).
    send_timeout = timeout + config.get('connect_timeout', 0)
    kind, value = _ec2_line.run_in_line(
        session, send=lambda: transport(argv, _REMOTE_SCRIPT, send_timeout), budget=timeout,
        place=(incident_id, sha), recheck=lambda _: _incident_check(incident_id, sha, root)[0],
        **({} if line_dir is None else {'line_dir': line_dir}))
    return _incident_denied(value, incident_id) if kind == _ec2_line.REFUSED else value


def _incident_check(incident_id, sha, root):
    """Admission, and #3657 again at the turn: return ``(denial or None, record)``.

    An unreadable incident (INCIDENT_UNKNOWN or INCIDENT_UNREADABLE), one no
    longer open, or a SHA not recorded in it is denied without an EC2 call.
    """
    from . import main_incident_store as incident_store
    try:
        record = incident_store.get(incident_id, root)
    except LLMToolError as exc:
        missing = getattr(exc, 'incident_code', None) == incident_store.INCIDENT_RECORD_UNAVAILABLE
        return _incident_denied(INCIDENT_UNKNOWN if missing else INCIDENT_UNREADABLE,
                                incident_id), None
    if record['outcome'] != incident_store.OPEN:
        return _incident_denied(INCIDENT_NOT_OPEN, incident_id), record
    if sha not in incident_store.admitted_shas(record):
        return _incident_denied(INCIDENT_SHA_NOT_RECORDED, incident_id), record
    return None, record


def _fresh_pr_head(pr):
    """Return this PR's current head SHA from GitHub, or None if unreadable."""
    try:
        pr_data = _github_get(f'pulls/{pr}')
    except Exception:
        return None
    head = pr_data.get('head') if type(pr_data) is dict else None
    if (type(pr_data) is not dict or type(pr_data.get('number')) is not int or
            pr_data['number'] != pr or type(head) is not dict or
            type(head.get('sha')) is not str):
        return None
    return head['sha']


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


def _known_receipt(store, task_id, task, executor_task, sha, selected, command_digest):
    """The cached same-head receipt that makes a new EC2 run unnecessary, else None.

    #3920: not after a later host outcome on the head (later_host_outcome).
    """
    for known in reversed(task.get('remote_test_receipts', [])):
        if (known.get('executor_task') != executor_task or known.get('source_sha') != sha):
            continue
        if (known.get('modules') == list(selected) and known.get('command_digest') == command_digest and
                (known.get('result') == 'SHA_MISMATCH' or pass_receipt_covers(known, selected)) and
                later_host_outcome(task, known, executor_task=executor_task, sha=sha) is None):
            record_remote_test_event(store, task_id, known)
            return known
        # A newer same-head receipt supersedes older cached test evidence.
        break
    return None


def _ec2_recheck(store, task_id, executor_task, sha, selected, command_digest, common_dir,
                 denied, pr=None, older=False):
    """#3657: at its turn, the admission checks decide the head moved or a receipt exists.

    Fails closed like admission: a Task that can no longer be read returns the
    same TASK_UNREADABLE result as admission, without an EC2 call. ``pr`` is
    given only for a PR call that waited: its fresh PR head must still be
    ``sha``, with admission's codes (``older``: admission had older heads).
    """
    try:
        task = store.get(task_id)
    except (KeyError, LLMToolError):
        return {'result': 'UNKNOWN', 'code': 'TASK_UNREADABLE',
                'persisted': False, 'delivery': 'NOT_DELIVERED_TASK_UNREADABLE',
                'event_id': None}
    try:
        head = getattr(read_d6_registration(executor_task, common_dir), 'result_sha', None)
    except Exception:
        return denied('RECEIPT_HEAD_UNRECORDED')
    if head != sha:
        return denied('RECEIPT_HEAD_MISMATCH')
    if pr is not None:
        fresh = _fresh_pr_head(pr)
        if fresh != sha:
            return denied('RECEIPT_HEAD_UNRECORDED' if fresh is None and not older
                          else 'RECEIPT_HEAD_MISMATCH')
    return _known_receipt(store, task_id, task, executor_task, sha, selected, command_digest)


def _new_nonce():
    """Return 32 lowercase hex characters from the secrets module."""
    return secrets.token_hex(16)


def _hosted_post(path, body):
    """Make one POST to the single accepted hosted dispatch path using gh CLI."""
    if path != _HOSTED_DISPATCH_PATH:
        raise ValueError(f'Unsupported dispatch path: {path}')
    try:
        env = ai_github_exec.verified_ai_env()
    except ai_github_exec.AiIdentityError as exc:
        raise LLMToolError(f'GITHUB_AI_IDENTITY_REFUSED {exc.code}') from exc
    gh = shutil.which('gh', path=_GH_PATH)
    if gh is None:
        raise LLMToolError('gh executable not found')
    slug = _trusted_slug()
    env.update({
        'PATH': _GH_PATH,
        'HOME': os.path.expanduser('~'),
        'LC_ALL': 'C',
        'GH_PROMPT_DISABLED': '1',
        'GH_NO_UPDATE_NOTIFIER': '1',
        'NO_COLOR': '1',
    })
    argv = [
        gh, 'api', '--method', 'POST',
        '-H', 'Accept: application/vnd.github+json',
        '-H', 'X-GitHub-Api-Version: 2022-11-28',
        '--input', '-',
        'repos/' + slug + '/' + path,
    ]
    if isinstance(body, bytes):
        payload = body
    else:
        payload = json.dumps(body, separators=(',', ':')).encode('utf-8')
    try:
        process = subprocess.Popen(
            argv, env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            shell=False, close_fds=True, start_new_session=True,
        )
    except OSError as exc:
        raise LLMToolError(f'Failed to execute gh: {exc}') from exc

    deadline = time.monotonic() + 10
    raw_out = bytearray()
    raw_err = bytearray()
    selector = selectors.DefaultSelector()
    try:
        if process.stdin:
            process.stdin.write(payload)
            process.stdin.close()
        for stream, kind in ((process.stdout, 'out'), (process.stderr, 'err')):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, kind)
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, 10)
            for key, _ in selector.select(min(remaining, 0.1)):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                elif key.data == 'out':
                    if len(raw_out) + len(chunk) > 65536:
                        raise LLMToolError('POST output exceeded limit')
                    raw_out.extend(chunk)
                else:
                    if len(raw_err) + len(chunk) > 65536:
                        raise LLMToolError('POST stderr exceeded limit')
                    raw_err.extend(chunk)
        code = process.wait(timeout=max(0, deadline - time.monotonic()))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LLMToolError(f'gh command failure: {exc}') from exc
    finally:
        selector.close()
        if process.poll() is None:
            try:
                os.killpg(process.pid, 9)
            except OSError:
                process.kill()
            process.wait()
        if process.stdout:
            process.stdout.close()
        if process.stderr:
            process.stderr.close()
    if code != 0:
        raise LLMToolError(f'gh POST failed with code {code}')
    return True


def _hosted_dispatch(sha, ref, modules, nonce, *, post=None):
    """Validate parameters and dispatch the GitHub-hosted remote-test workflow."""
    if type(sha) is not str or not _SHA.fullmatch(sha):
        raise ValueError('Invalid sha')
    if type(ref) is not str or not _REF.fullmatch(ref):
        raise ValueError('Invalid ref')
    if type(nonce) is not str or not _NONCE.fullmatch(nonce):
        raise ValueError('Invalid nonce')
    if not isinstance(modules, (list, tuple)):
        raise ValueError('modules must be a sequence')
    if not modules:
        raise ValueError('modules must be non-empty')
    if any(type(m) is not str or not _MODULE.fullmatch(m) for m in modules):
        raise ValueError('Each module must match _MODULE')
    if list(modules) != sorted(set(modules)):
        raise ValueError('modules must be sorted distinct items')

    body = {
        'ref': 'main',
        'inputs': {
            'sha': sha,
            'ref': ref,
            'modules': ' '.join(modules),
            'nonce': nonce,
        },
    }
    if post is None:
        post = _hosted_post
    try:
        res = post(_HOSTED_DISPATCH_PATH, body)
        if res is False or res == 'UNCONFIRMED':
            return 'UNCONFIRMED'
        return 'DISPATCHED'
    except LLMToolError as exc:
        if str(exc).startswith('GITHUB_AI_IDENTITY_REFUSED'):
            raise
        return 'UNCONFIRMED'
    except Exception:
        return 'UNCONFIRMED'


def _hosted_find_run(nonce, *, get=None):
    """Find the single matching workflow run for the given nonce."""
    if type(nonce) is not str or not _NONCE.fullmatch(nonce):
        raise ValueError('Invalid nonce')
    if get is None:
        get = _github_get
    workflow_file = _HOSTED_WORKFLOW_PATH.rsplit('/', 1)[-1]
    path = f'actions/workflows/{workflow_file}/runs?event=workflow_dispatch&branch=main'
    try:
        data = get(path)
    except Exception:
        return 'UNREADABLE'
    if not isinstance(data, dict):
        return 'UNREADABLE'
    runs = data.get('workflow_runs')
    if not isinstance(runs, list):
        return 'UNREADABLE'
    expected_title = _HOSTED_TITLE_PREFIX + nonce
    kept = []
    for run in runs:
        if not isinstance(run, dict):
            return 'UNREADABLE'
        if run.get('display_title') != expected_title:
            continue
        if run.get('head_branch') != 'main':
            continue
        if run.get('path') != _HOSTED_WORKFLOW_PATH:
            continue
        actor = run.get('actor')
        if not isinstance(actor, dict) or actor.get('login') not in _HOSTED_ACTORS:
            continue
        triggering = run.get('triggering_actor')
        if not isinstance(triggering, dict) or triggering.get('login') not in _HOSTED_ACTORS:
            continue
        kept.append(run)
    if len(kept) == 1:
        return kept[0]
    if len(kept) == 0:
        return None
    return 'AMBIGUOUS'


def _extract_check_run_id(job):
    """Extract check-run ID string from a job dict, or return None."""
    if not isinstance(job, dict):
        return None
    check_url = job.get('check_run_url')
    if isinstance(check_url, str):
        match = re.search(r'check-runs/([1-9][0-9]{0,18})\b', check_url)
        if match:
            return match.group(1)
    check_id = job.get('check_run_id')
    if isinstance(check_id, int) and check_id > 0:
        return str(check_id)
    return None


def _hosted_job(run, *, get=None):
    """Read a hosted run's jobs, require exactly one remote-test job, and verify completed runner trust."""
    if not isinstance(run, dict) or not isinstance(run.get('id'), int) or run['id'] <= 0:
        return 'UNREADABLE'
    if get is None:
        get = _github_get
    run_id = run['id']
    path = f'actions/runs/{run_id}/jobs'
    try:
        data = get(path)
    except Exception:
        return 'UNREADABLE'
    if not isinstance(data, dict):
        return 'UNREADABLE'
    jobs = data.get('jobs')
    if not isinstance(jobs, list):
        return 'UNREADABLE'
    for job in jobs:
        if not isinstance(job, dict):
            return 'UNREADABLE'
    matching = [job for job in jobs if job.get('name') == _HOSTED_JOB_NAME]
    if len(matching) != 1:
        return 'HOSTED_JOB_MISSING'
    job = matching[0]
    status = job.get('status')
    if status in ('queued', 'in_progress'):
        return job
    if status != 'completed':
        return 'HOSTED_RUNNER_UNTRUSTED'
    if job.get('labels') != list(_HOSTED_LABELS):
        return 'HOSTED_RUNNER_UNTRUSTED'
    if job.get('runner_group_name') != _HOSTED_RUNNER_GROUP:
        return 'HOSTED_RUNNER_UNTRUSTED'
    check_run_id = _extract_check_run_id(job)
    if check_run_id is None:
        return 'HOSTED_RUNNER_UNTRUSTED'
    try:
        check_run = get(f'check-runs/{check_run_id}')
    except Exception:
        return 'UNREADABLE'
    if not isinstance(check_run, dict):
        return 'UNREADABLE'
    app = check_run.get('app')
    if not isinstance(app, dict) or app.get('id') != _HOSTED_APP_ID:
        return 'HOSTED_RUNNER_UNTRUSTED'
    run_head = run.get('head_sha')
    if not isinstance(run_head, str) or check_run.get('head_sha') != run_head:
        return 'HOSTED_RUNNER_UNTRUSTED'
    return job


def _hosted_get_bytes(path, *, limit=_HOSTED_ZIP_LIMIT + 1):
    """Make one GET to download an artifact zip using gh CLI."""
    if type(path) is not str or not _ARTIFACT_ZIP_PATH.fullmatch(path):
        raise ValueError(f'Unsupported artifact path: {path}')
    gh = shutil.which('gh', path=_GH_PATH)
    if gh is None:
        raise LLMToolError('gh executable not found')
    slug = _trusted_slug()
    env = {
        'PATH': _GH_PATH,
        'HOME': os.path.expanduser('~'),
        'LC_ALL': 'C',
        'GH_PROMPT_DISABLED': '1',
        'GH_NO_UPDATE_NOTIFIER': '1',
        'NO_COLOR': '1',
    }
    if os.environ.get('GH_CONFIG_DIR'):
        env['GH_CONFIG_DIR'] = os.environ['GH_CONFIG_DIR']
    argv = [
        gh, 'api', '--method', 'GET',
        '-H', 'Accept: application/vnd.github+json',
        '-H', 'X-GitHub-Api-Version: 2022-11-28',
        'repos/' + slug + '/' + path,
    ]
    try:
        process = subprocess.Popen(
            argv, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            shell=False, close_fds=True, start_new_session=True,
        )
    except OSError as exc:
        raise LLMToolError(f'Failed to execute gh: {exc}') from exc

    deadline = time.monotonic() + 10
    raw_out = bytearray()
    raw_err = bytearray()
    selector = selectors.DefaultSelector()
    stopped_early = False
    try:
        for stream, kind in ((process.stdout, 'out'), (process.stderr, 'err')):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, kind)
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, 10)
            for key, _ in selector.select(min(remaining, 0.1)):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                elif key.data == 'out':
                    needed = limit - len(raw_out)
                    if needed > 0:
                        raw_out.extend(chunk[:needed])
                    if len(raw_out) >= limit:
                        stopped_early = True
                        selector.unregister(key.fileobj)
                        break
                else:
                    if len(raw_err) + len(chunk) > 65536:
                        raise LLMToolError('GET stderr exceeded limit')
                    raw_err.extend(chunk)
        code = process.wait(timeout=max(0, deadline - time.monotonic()))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LLMToolError(f'gh command failure: {exc}') from exc
    finally:
        selector.close()
        if process.poll() is None:
            try:
                os.killpg(process.pid, 9)
            except OSError:
                process.kill()
            process.wait()
        if process.stdout:
            process.stdout.close()
        if process.stderr:
            process.stderr.close()
    if not stopped_early and code != 0:
        raise LLMToolError(f'gh GET failed with code {code}')
    return bytes(raw_out)

