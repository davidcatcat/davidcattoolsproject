#!/usr/bin/env node
'use strict';

// npm launcher for the packed Python core (#2793). It prints only the fixed
// refusals below: never a path, the environment or a launch diagnostic.

const childProcess = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');
const tty = require('tty');

const PROBE_TIMEOUT_MS = 10000;
const PROBE_CODE = 'import sys; print(sys.version_info[0], sys.version_info[1])';
const PATH_NAMES = ['python3', 'python'];
const SIGNALS = ['SIGINT', 'SIGTERM', 'SIGHUP', 'SIGQUIT'];

const REFUSALS = {
  LLMTOOL_PYTHON_INVALID:
    'Set LLMTOOL_PYTHON to the absolute path of Python 3.9 or newer, or unset it.',
  LLMTOOL_PYTHON_NOT_FOUND: 'Install Python 3.9 or newer.',
  LLMTOOL_CORE_MISSING: 'Reinstall the llmtool package.',
  LLMTOOL_LAUNCH_FAILED: 'The llmtool core could not be started.',
};

function refuse(name) {
  process.stderr.write(`${name}: ${REFUSALS[name]}\n`);
  process.exitCode = 1;
}

function isDirectory(target) {
  try {
    return fs.statSync(target).isDirectory();
  } catch (error) {
    return false;
  }
}

function isFile(target) {
  try {
    return fs.statSync(target).isFile();
  } catch (error) {
    return false;
  }
}

// True when the interpreter reports Python 3.9 or newer.
function qualifies(python) {
  let probe;
  try {
    probe = childProcess.spawnSync(python, ['-I', '-c', PROBE_CODE], {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'ignore'],
      timeout: PROBE_TIMEOUT_MS,
      killSignal: 'SIGKILL',
      maxBuffer: 4096,
    });
  } catch (error) {
    return false;
  }
  if (probe.error || probe.status !== 0) return false;
  const found = /^(\d+) (\d+)\r?\n?$/.exec(probe.stdout);
  if (!found) return false;
  const major = Number(found[1]);
  const minor = Number(found[2]);
  return major > 3 || (major === 3 && minor >= 9);
}

function findOnPath(name) {
  const file = process.platform === 'win32' ? `${name}.exe` : name;
  for (const directory of (process.env.PATH || '').split(path.delimiter)) {
    // Empty and relative entries would resolve against the working directory.
    if (!path.isAbsolute(directory)) continue;
    const candidate = path.join(directory, file);
    if (!isFile(candidate)) continue;
    try {
      fs.accessSync(candidate, fs.constants.X_OK);
    } catch (error) {
      continue;
    }
    return candidate;
  }
  return null;
}

function choosePython() {
  const override = process.env.LLMTOOL_PYTHON;
  if (override !== undefined) {
    // A set override is used or refused; there is no fallback to PATH.
    if (path.isAbsolute(override) && qualifies(override)) return { python: override };
    return { refusal: 'LLMTOOL_PYTHON_INVALID' };
  }
  for (const name of PATH_NAMES) {
    const candidate = findOnPath(name);
    if (candidate !== null && qualifies(candidate)) return { python: candidate };
  }
  return { refusal: 'LLMTOOL_PYTHON_NOT_FOUND' };
}

function run(python, args) {
  let child = null;
  const fromTerminal = tty.isatty(0);
  const handlers = SIGNALS.map((signal) => {
    const handler = () => {
      // A terminal already sends keyboard signals to the whole process group.
      if (fromTerminal && (signal === 'SIGINT' || signal === 'SIGQUIT')) return;
      if (child !== null) child.kill(signal);
    };
    process.on(signal, handler);
    return [signal, handler];
  });
  const release = () => {
    for (const [signal, handler] of handlers) process.removeListener(signal, handler);
  };

  try {
    child = childProcess.spawn(python, args, { stdio: 'inherit' });
  } catch (error) {
    release();
    throw error;
  }
  child.on('error', () => {
    // An error after a successful start (a failed signal) is not a launch failure.
    if (child.pid !== undefined) return;
    release();
    refuse('LLMTOOL_LAUNCH_FAILED');
  });
  child.on('exit', (code, signal) => {
    release();
    if (signal === null) {
      process.exitCode = code;
      return;
    }
    // End with the same signal; the exit code is the fallback if that fails.
    process.exitCode = 128 + (os.constants.signals[signal] || 0);
    try {
      const noop = () => {};
      if (signal !== 'SIGKILL') {
        // Adding and removing a listener restores the default signal action.
        process.on(signal, noop);
        process.removeListener(signal, noop);
      }
      process.kill(process.pid, signal);
    } catch (error) {
      // The fallback exit code above stands.
    }
  });
}

function main() {
  const root = path.dirname(path.dirname(fs.realpathSync(__filename)));
  const core = path.join(root, 'python');
  const bootstrap = path.join(root, 'python_bootstrap.py');
  // Without the packed files Python could import a different installed llmtool.
  const required = [
    bootstrap,
    path.join(core, 'llmtool', '__init__.py'),
    path.join(core, 'llmtool', 'entrypoint.py'),
  ];
  if (!isDirectory(core) || !required.every(isFile)) {
    refuse('LLMTOOL_CORE_MISSING');
    return;
  }
  const choice = choosePython();
  if (choice.refusal) {
    refuse(choice.refusal);
    return;
  }
  run(choice.python, ['-I', bootstrap, ...process.argv.slice(2)]);
}

try {
  main();
} catch (error) {
  refuse('LLMTOOL_LAUNCH_FAILED');
}
