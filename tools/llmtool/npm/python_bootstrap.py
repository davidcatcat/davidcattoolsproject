"""Start the packed llmtool core; bin/llmtool.js runs this with ``python -I``."""

import os
import sys


def _run():
    root = os.path.dirname(os.path.realpath(__file__))
    core = os.path.join(root, 'python')
    sys.path[0:0] = [core, os.path.join(core, '_vendor')]
    # The console script entry point: llmtool = "llmtool.entrypoint:main".
    from llmtool.entrypoint import main
    sys.argv[0] = 'llmtool'
    return main()


if __name__ == '__main__':
    sys.exit(_run())
