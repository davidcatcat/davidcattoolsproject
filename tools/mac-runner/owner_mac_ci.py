#!/usr/bin/env python3
"""Run the full Mac CI suite of one of our own PRs on the Owner's Mac.

The Mac is not registered with GitHub as a runner: the repository is public, and
a registered runner takes jobs that GitHub sends it. Here the Mac chooses. It
takes an open PR whose head branch is in this repository, runs the three shards in
a new copy of a macOS VM that holds no sign-in, deletes the copy, and records a
PASS as a commit status on the exact head. The workflow ``llmtool Mac CI`` reads
that status and then leaves its own three shards out.

Only a PASS is recorded. After any other result GitHub runs the suite as before.

    owner_mac_ci.py next              show the PR whose shards wait the longest
    owner_mac_ci.py next --execute    run it
    owner_mac_ci.py pr 123 --execute  run this PR
"""
import argparse
import base64
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

REPO = 'davidcatcat/davidcattoolsproject'
WORKFLOW_NAME = 'llmtool Mac CI'
# The same text stands in .github/workflows/llmtool-mac-ci.yml.
CONTEXT = 'llmtool mac full (owner mac)'
LABEL, INTEL_LABEL = 'mac-ci', 'mac-ci-intel'
BASE_VM, JOB_VM = 'llmtool-ci-trial', 'llmtool-ci-job'
STATE = Path.home() / '.local/state/llmtool/owner-mac-ci'
RUN_LIMIT = 90 * 60
SHA = re.compile(r'[0-9a-f]{40}')


class Stop(Exception):
    """The run cannot start or did not finish; nothing is recorded."""


def command(argv, *, timeout=60, env=None):
    done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env,
                          stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise Stop(f"{' '.join(argv[:3])} failed: {(done.stderr or done.stdout).strip()[-300:]}")
    return done.stdout


def gh(*args):
    env = dict(os.environ)
    env.setdefault('GH_CONFIG_DIR', str(Path.home() / '.config/gh-ai'))
    return command(['gh', *args], env=env)


def api(path, *args):
    return json.loads(gh('api', f'repos/{REPO}/{path}', *args) or 'null')


def refusal(pull):
    """Why this PR may not run here, or None."""
    if pull['state'] != 'open':
        return 'the PR is not open'
    if (pull['head'].get('repo') or {}).get('full_name') != REPO:
        return 'the head branch is not in this repository'
    if pull['base']['ref'] != 'main':
        return 'the PR does not go to main'
    labels = {label['name'] for label in pull['labels']}
    if LABEL not in labels:
        return f'the PR has no {LABEL} label'
    if INTEL_LABEL in labels:
        return 'the PR asks for an Intel Mac; this Mac is not one'
    if not SHA.fullmatch(pull['head']['sha']):
        return 'the PR head is not a full commit id'
    return None


def waiting_since(jobs):
    """When the shards began to wait, or None when they do not all wait."""
    shards = [job for job in jobs if re.fullmatch(r'shards \([123]/3\)', job['name'])]
    if len(shards) != 3 or any(job['status'] != 'queued' for job in shards):
        return None
    return min(job['created_at'] for job in shards)


def choose_next():
    """The allowed PR whose three shards have waited the longest on GitHub."""
    found = []
    for pull in api('pulls?state=open&base=main&per_page=100'):
        if refusal(pull):
            continue
        sha = pull['head']['sha']
        runs = api(f'actions/runs?head_sha={sha}&event=pull_request&per_page=30')['workflow_runs']
        runs = [run for run in runs if run['name'] == WORKFLOW_NAME
                and run['status'] != 'completed']
        if not runs:
            continue
        jobs = api(f"actions/runs/{max(run['id'] for run in runs)}/jobs?per_page=50")['jobs']
        since = waiting_since(jobs)
        if since:
            found.append((since, pull['number']))
    return min(found)[1] if found else None


def vm(name, script, timeout=60):
    return command(['lume', 'ssh', name, '--timeout', str(timeout), script], timeout=timeout + 30)


def vm_names():
    return {item['name']: item['status'] for item in json.loads(command(['lume', 'ls', '-f', 'json']))}


def remove_job_vm():
    names = vm_names()
    if JOB_VM not in names:
        return
    if names[JOB_VM] != 'stopped':
        command(['lume', 'stop', JOB_VM], timeout=120)
    command(['lume', 'delete', JOB_VM, '--force'], timeout=120)


def send(name, data, target):
    text = base64.b64encode(data).decode()
    vm(name, f': > {target}.b64')
    for start in range(0, len(text), 60000):
        vm(name, f"printf %s '{text[start:start + 60000]}' >> {target}.b64")
    vm(name, f'base64 -d < {target}.b64 > {target}')


def run_in_vm(sha, folder):
    """Run the shards of ``sha`` in a new VM; return the guest's result."""
    if BASE_VM not in vm_names():
        raise Stop(f'the VM {BASE_VM} does not exist')
    remove_job_vm()
    try:
        command(['lume', 'clone', BASE_VM, JOB_VM], timeout=300)
        command(['lume', 'run', JOB_VM, '--no-display', '--detach'], timeout=120)
        ready = time.time() + 300
        while True:
            try:
                if 'READY' in vm(JOB_VM, 'echo READY', timeout=10):
                    break
            except (Stop, subprocess.TimeoutExpired):
                pass
            if time.time() > ready:
                raise Stop('the VM did not answer in five minutes')
            time.sleep(3)
        send(JOB_VM, (Path(__file__).parent / 'owner_mac_guest.py').read_bytes(), 'guest.py')
        vm(JOB_VM, 'rm -rf job; nohup m/py/bin/python3 -B guest.py '
                   f'{sha} https://github.com/{REPO}.git > guest.log 2>&1 < /dev/null & echo started')
        end = time.time() + RUN_LIMIT
        while True:
            time.sleep(20)
            try:
                text = vm(JOB_VM, 'cat job/result.json 2>/dev/null || echo WAIT', timeout=30)
            except (Stop, subprocess.TimeoutExpired):
                text = 'WAIT'   # a busy VM may miss one answer; the limit still holds
            if '{' in text:
                result = json.loads(text[text.index('{'):text.rindex('}') + 1])
                break
            if time.time() > end:
                raise Stop('the run did not end in time')
        for shard in (1, 2, 3):
            try:
                packed = vm(JOB_VM, f'gzip -c job/shard{shard}/log | base64', timeout=60)
                (folder / f'shard{shard}.log.gz').write_bytes(base64.b64decode(packed))
            except Exception as exc:  # a missing log does not change the result
                print(f'log of shard {shard} not copied: {exc}', file=sys.stderr)
        (folder / 'result.json').write_text(json.dumps(result, indent=1))
        return result
    finally:
        remove_job_vm()


def passed(result, sha):
    shards = result.get('shards')
    return (result.get('sha') == sha and result.get('result') == 'PASS'
            and type(shards) is list and [item.get('shard') for item in shards] == [1, 2, 3]
            and all(item.get('result') == 'PASS' and item.get('tests', 0) > 0 for item in shards))


def record(number, sha, result):
    """Write the PASS on the exact head and let the workflow read it."""
    pull = api(f'pulls/{number}')
    if pull['head']['sha'] != sha or refusal(pull):
        raise Stop('the PR changed during the run; nothing was recorded')
    tests = sum(item['tests'] for item in result['shards'])
    api(f'statuses/{sha}', '-X', 'POST', '-f', 'state=success', '-f', f'context={CONTEXT}',
        '-f', f"description=3 of 3 shards PASS, {tests} tests, {result['seconds']} s")
    # A new label event starts a new run; it replaces the one that waits.
    gh('pr', 'edit', str(number), '-R', REPO, '--remove-label', LABEL)
    gh('pr', 'edit', str(number), '-R', REPO, '--add-label', LABEL)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='what', required=True)
    one = sub.add_parser('pr', help='run this PR')
    one.add_argument('number', type=int)
    following = sub.add_parser('next', help='run the PR that has waited the longest')
    for item in (one, following):
        item.add_argument('--execute', action='store_true', help='without it: only show')
    args = parser.parse_args(argv)
    try:
        number = args.number if args.what == 'pr' else choose_next()
        if number is None:
            print('NOTHING_WAITS: no PR of ours has all three Mac shards in the queue')
            return 0
        pull = api(f'pulls/{number}')
        why = refusal(pull)
        if why:
            raise Stop(f'PR {number}: {why}')
        sha = pull['head']['sha']
        if not args.execute:
            print(f'WOULD_RUN PR {number} at {sha}')
            return 0
        STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(STATE / 'lock', 'w') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Stop('another run is using the VM') from None
            folder = STATE / f"{time.strftime('%Y%m%dT%H%M%S')}-pr{number}-{sha[:8]}"
            folder.mkdir(mode=0o700)
            print(f'RUNNING PR {number} at {sha}; logs: {folder}', flush=True)
            result = run_in_vm(sha, folder)
            if not passed(result, sha):
                print(f'NOT_PASSED PR {number}: {json.dumps(result)}')
                print('Nothing was recorded; GitHub runs the suite as before.')
                return 1
            record(number, sha, result)
            print(f"PASS PR {number} in {result['seconds']} s; recorded on {sha}")
            return 0
    except (Stop, subprocess.TimeoutExpired) as exc:
        print(f'STOPPED: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
