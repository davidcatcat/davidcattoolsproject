"""DIAGNOSTIC BRANCH ONLY, never merged: run every module of one shard, list all failures."""
import re, subprocess, sys, unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SHARD = 3
TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / 'scripts'))


def run(module):
    try:
        p = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s',
                            'tools/llmtool/tests', '-p', module], cwd=TESTS.parents[2],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1200)
        return module, p.returncode, p.stdout + p.stderr
    except subprocess.TimeoutExpired:
        return module, 'TIMEOUT', ''


class Probe(unittest.TestCase):
    def test_all(self):
        import ci_test_shards
        modules = ci_test_shards.partition(3)[SHARD - 1]
        with ThreadPoolExecutor(3) as pool:
            failed = [r[0] for r in pool.map(run, modules) if r[1] != 0]
        bad = [r for r in map(run, failed) if r[1] != 0]
        for module, code, out in bad:
            out = re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', out)
            names = re.findall(r'^(?:ERROR|FAIL): (\S+)', out, re.M)
            denied = len(re.findall(r'WorkerDispatchDenied|OWNER_PAUSED', out))
            last = [x for x in out.splitlines() if re.match(r'\w*(Error|Denied|Exception)', x)][-1:]
            print('PROBE', module, 'code', code, 'tests', len(names), 'denied', denied,
                  sorted(set(names))[:8], ascii(last)[:200], file=sys.stderr, flush=True)
        print('PROBE-DONE', SHARD, len(modules), len(bad), file=sys.stderr, flush=True)
        self.assertEqual([], [r[0] for r in bad])
