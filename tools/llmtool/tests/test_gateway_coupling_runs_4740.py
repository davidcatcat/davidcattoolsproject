"""#4740: run the gateway's coupling test from the llmtool suite.

The gateway test owns the allowed list. This module only invokes that one
test in a separate process from the gateway folder, as the gateway job does,
so an llmtool change that breaks the coupling fails a check on every pull
request.
"""
import subprocess
import sys
import unittest
from pathlib import Path

_GATEWAY = Path(__file__).resolve().parents[2] / 'api-agent-gateway'
_TEST = 'test_run.StandaloneTests.test_no_llmtool_coupling'


class GatewayCouplingTest(unittest.TestCase):
    def test_gateway_coupling_test_passes(self):
        if not _GATEWAY.is_dir():
            self.skipTest('api-agent-gateway folder is absent from this checkout')
        process = subprocess.run(
            [sys.executable, '-B', '-m', 'unittest', 'discover',
             '-s', 'tests', '-p', 'test_run.py', '-k', _TEST, '-v'],
            cwd=str(_GATEWAY), capture_output=True, text=True)
        output = process.stdout + process.stderr
        self.assertEqual(
            process.returncode, 0,
            f'gateway coupling test failed (exit {process.returncode}):\n{output}')
        self.assertIn('Ran 1 test', output)


if __name__ == '__main__':
    unittest.main()
