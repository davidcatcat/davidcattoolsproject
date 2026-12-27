#!/usr/bin/env python3
"""Run the Mac CI shards of one commit inside a throw-away macOS VM.

owner_mac_ci.py sends this file into the VM and starts it there. It has no
credential and needs none: the repository is public. It does not keep a second
copy of the CI steps. It takes the steps of the ``shards`` job from the workflow
file of the commit under test and runs them, so the VM and GitHub run the same
commands. Anything it does not understand ends the run without a PASS.
"""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

WORKFLOW = '.github/workflows/llmtool-mac-ci.yml'
TEST_STEP = 'Offline canonical shard checks'
# Replaced here: the checkout and the revision are made and checked by prepare(),
# and the VM is by definition not a GitHub-hosted runner.
OWN_STEPS = ('Source revision', 'Check GitHub-hosted runner boundary')
ONLY_FIRST = 'matrix.shard == 1'


class Refused(Exception):
    """The workflow of this commit holds something this program does not know."""


def shard_steps(workflow, shard):
    """The (name, script) pairs one shard runs, taken from the workflow."""
    job = workflow['jobs']['shards']
    if job['strategy']['matrix'] != {'shard': [1, 2, 3]}:
        raise Refused('the shard matrix is not 1, 2, 3')
    steps = []
    for step in job['steps']:
        name = step.get('name')
        if 'uses' in step:
            if not step['uses'].startswith(('actions/checkout@', 'actions/setup-python@')):
                raise Refused(f"unknown action {step['uses']}")
            continue
        if name in OWN_STEPS:
            continue
        if set(step) - {'name', 'if', 'run'}:
            raise Refused(f'step {name!r} has settings this program does not know')
        condition = step.get('if')
        if condition is not None:
            # "&& verify" only leaves a check out; here it always runs.
            if condition not in (ONLY_FIRST,
                                 ONLY_FIRST + " && needs.select.outputs.verify == 'true'"):
                raise Refused(f'step {name!r} has an unknown condition')
            if shard != 1:
                continue
        script = step['run'].replace('${{ matrix.shard }}', str(shard))
        if '${{' in script:
            raise Refused(f'step {name!r} holds an unknown expression')
        steps.append((name, script))
    if TEST_STEP not in [name for name, _ in steps]:
        raise Refused('the test step is missing')
    return steps


def shard_passed(output, sha, shard):
    """True when the test step itself reported PASS for this commit and shard."""
    return (re.search(rf'^canonical shard: shard {shard}/3 ', output, re.M) is not None
            and f'canonical exact HEAD: {sha}\n' in output
            and re.search(r'^canonical result: PASS$', output, re.M) is not None)


def _default_signals():
    for name in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(name, signal.SIG_DFL)


def git(*args, cwd=None):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL).stdout.strip()


def prepare(root, sha, url, cache):
    git('fetch', '-q', 'origin', '+refs/heads/main:refs/remotes/origin/main', sha, cwd=cache)
    for shard in (1, 2, 3):
        base = root / f'shard{shard}'
        for name in ('home', 'tmp', 'runner'):
            (base / name).mkdir(parents=True, mode=0o700)
        work = base / 'work'
        git('clone', '-q', '--no-checkout', '--reference', str(cache), '--dissociate',
            url, str(work))
        git('fetch', '-q', 'origin', sha, cwd=work)
        git('checkout', '-q', '--detach', sha, cwd=work)
        if git('rev-parse', 'HEAD', cwd=work) != sha:
            raise Refused('the checkout is not the wanted commit')


def run_shard(base, sha, shard, steps, path, report):
    env = {'HOME': str(base / 'home'), 'TMPDIR': f"{base / 'tmp'}/",
           'RUNNER_TEMP': str(base / 'runner'), 'GITHUB_ENV': str(base / 'env'),
           'USER': os.environ['USER'], 'LOGNAME': os.environ['USER'], 'SHELL': '/bin/bash',
           'LANG': 'en_US.UTF-8', 'CI': 'true', 'PATH': path}
    started = time.time()
    done = {'shard': shard, 'result': 'FAIL', 'failed_step': None, 'tests': 0}
    log = base / 'log'
    log.touch()
    for name, script in steps:
        extra = base / 'env'
        added = dict(line.split('=', 1) for line in extra.read_text().splitlines()
                     if '=' in line) if extra.exists() else {}
        start = log.stat().st_size
        with log.open('a') as out:
            code = subprocess.run(
                ['/bin/bash', '--noprofile', '--norc', '-e', '-o', 'pipefail', '-c', script],
                cwd=base / 'work', env={**env, **added}, stdin=subprocess.DEVNULL,
                stdout=out, stderr=subprocess.STDOUT, preexec_fn=_default_signals).returncode
        text = log.read_bytes()[start:].decode('utf-8', 'replace')
        if name == TEST_STEP:
            counted = re.search(r'^canonical unittest test-case count: (\d+)$', text, re.M)
            done['tests'] = int(counted.group(1)) if counted else 0
            if code == 0 and not shard_passed(text, sha, shard):
                code = 1
        if code != 0:
            done['failed_step'] = name
            break
    else:
        done['result'] = 'PASS'
    done['seconds'] = round(time.time() - started)
    report.append(done)


def main(argv):
    sha, url = argv
    home = Path.home()
    root = home / 'job'
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(mode=0o700)
    started = time.time()
    result = {'sha': sha, 'result': 'FAIL', 'shards': [], 'reason': None}
    try:
        if not re.fullmatch(r'[0-9a-f]{40}', sha):
            raise Refused('not a full commit id')
        import yaml
        prepare(root, sha, url, home / 'work')
        workflow = yaml.safe_load((root / 'shard1/work' / WORKFLOW).read_text())
        plans = {shard: shard_steps(workflow, shard) for shard in (1, 2, 3)}
        python = subprocess.run([str(home / 'tools/bin/uv'), 'python', 'find', '3.13'], check=True,
                                capture_output=True, text=True).stdout.strip()
        # A folder of its own: python3 must be this 3.13 and nothing else changes.
        (root / 'bin').mkdir()
        (root / 'bin/python3').symlink_to(python)
        path = f"{root / 'bin'}:{home / 'tools/bin'}:/usr/bin:/bin:/usr/sbin:/sbin"
        report = []
        threads = [threading.Thread(target=run_shard, args=(
            root / f'shard{shard}', sha, shard, plans[shard], path, report))
            for shard in (1, 2, 3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        result['shards'] = sorted(report, key=lambda item: item['shard'])
        if len(report) == 3 and all(item['result'] == 'PASS' for item in report):
            result['result'] = 'PASS'
    except Refused as exc:
        result['reason'] = str(exc)
    except Exception as exc:  # the host must always get an answer
        result['reason'] = f'{type(exc).__name__}: {str(exc)[:300]}'
    result['seconds'] = round(time.time() - started)
    partial = root / 'result.partial'
    partial.write_text(json.dumps(result))
    partial.rename(root / 'result.json')
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
