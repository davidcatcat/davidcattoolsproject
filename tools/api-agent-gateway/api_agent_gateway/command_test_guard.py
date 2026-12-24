"""Refuse run_command text that starts a test runner (Owner rule: no tests in a gateway run).

This is a check of the command text for a model that follows instructions, not
a boundary: a run that writes and starts its own program is not stopped by it.
"""
from __future__ import annotations

import os
import re
import shlex

REFUSAL_CODE = 'COMMAND_TEST_RUN_REFUSED'
REFUSAL_MESSAGE = ('Tests are not run in this run: they run elsewhere after the work is handed in, '
                   'so do not start a test runner and say in your final report that no tests ran.')
PROMPT_RULE = ('Never start tests or a test runner (unittest, pytest, a make test or check target, '
               'a test file): tests are not run in this run, they run elsewhere after the work is '
               'handed in, so say in your final report that no tests ran. ')

_TEST_MODULES = frozenset(('unittest', 'pytest', '_pytest'))
# Targets of this repository's Makefiles (tools/llmtool, tools/nlf) that run tests or checks.
# A bare make runs the first target, which is check in tools/llmtool.
_MAKE_TEST_TARGETS = frozenset(('check', 'test', 'test-impact', 'syntax', 'vet', 'fmt-check'))
_MAKE_ARG_OPTIONS = frozenset(('-C', '-f', '-I', '-o', '-W', '--directory', '--file', '--makefile',
                               '--include-dir', '--old-file', '--what-if', '--assume-old', '--assume-new'))
_MAKE_ARG_FLAGS = frozenset('CfIoW')  # short options whose argument is required
_MAKE_NUMBER_OPTIONS = frozenset(('-j', '-l', '--jobs', '--load-average', '--max-load'))
_MAKE_NUMBER_FLAGS = frozenset('jl')  # short options with an optional number argument
_NUMBER = re.compile(r'\d+(\.\d+)?')
_INTERPRETER = re.compile(r'(python|pypy)(\d+(\.\d+)*)?[dmu]?(\.exe)?')
_PYTEST_PROGRAM = re.compile(r'(py\.test|pytest)(-?\d+(\.\d+)*)?')
_COVERAGE_PROGRAM = re.compile(r'coverage(\d+(\.\d+)*)?')
_TEST_FILE = re.compile(r'(test_[^/]*|[^/]*_test|tests?)\.py')
_TEST_IMPORT = re.compile(
    r'(^|[\s;:(])(import\s+[\w.,\s]*?\b(unittest|pytest)\b|from\s+(unittest|pytest)\b)'
    r'|(__import__|import_module)\(\s*[\'"](unittest|pytest)\b')
_SHELLS = frozenset(('sh', 'bash', 'dash', 'zsh', 'ksh', 'ash'))
_KEYWORDS = frozenset(('!', 'if', 'then', 'else', 'elif', 'do', 'while', 'until', 'time', '{', '}'))
_ASSIGNMENT = re.compile(r'[A-Za-z_][A-Za-z0-9_]*=.*', re.S)
_WORD_BREAK = frozenset(' \t;&|()<>')
_MAX_DEPTH = 4


def _read_heredoc_delimiter(command: str, i: int) -> tuple[str, int]:
    """Read a here-document end word starting at i, returning (delimiter, next_index)."""
    n = len(command)
    while i < n and command[i] in ' \t':
        i += 1
    delim: list[str] = []
    quote = ''
    while i < n:
        c = command[i]
        if quote == "'":
            if c == "'":
                quote = ''
            else:
                delim.append(c)
            i += 1
        elif c == '\\' and i + 1 < n:
            if command[i + 1] != '\n':
                delim.append(command[i + 1])
            i += 2
        elif quote == '"':
            if c == '"':
                quote = ''
            else:
                delim.append(c)
            i += 1
        elif c in '\'"':
            quote = c
            i += 1
        elif c in _WORD_BREAK or c == '\n' or (c == '#' and not delim):
            break
        else:
            delim.append(c)
            i += 1
    return ''.join(delim), i


def _shell_lines(command: str) -> str:
    """Read the text line by line as the shell does and join the lines with ; .

    A backslash-newline continues the line (outside single quotes); a # at the start of
    a word outside quotes starts a comment that ends at the line end; a newline outside
    quotes ends the command like ; does; a newline inside quotes stays in its word.
    Here-documents (<< and <<-) are folded into here-strings on their command.
    """
    out: list[str] = []
    pending_heredocs: list[tuple[int, str, bool]] = []
    quote = ''
    word_start = True
    i, n = 0, len(command)
    while i < n:
        c = command[i]
        if quote == "'":
            out.append(c)
            quote = '' if c == "'" else quote
            i += 1
            continue
        if c == '\\' and i + 1 < n:
            if command[i + 1] != '\n':
                out.append(command[i:i + 2])
                word_start = False
            i += 2  # an escaped character, or a continued line
            continue
        if quote == '"':
            out.append(c)
            quote = '' if c == '"' else quote
            i += 1
            continue
        if c == '#' and word_start:
            end = command.find('\n', i)
            i = n if end < 0 else end  # the newline itself still ends the command
            continue
        if c == '\n':
            out.append(' ; ')
            word_start = True
            i += 1
            if pending_heredocs:
                for slot, delimiter, strip_tabs in pending_heredocs:
                    body_lines: list[str] = []
                    while i < n:
                        end = command.find('\n', i)
                        line = command[i:] if end < 0 else command[i:end]
                        i = n if end < 0 else end + 1
                        stripped = line.lstrip('\t') if strip_tabs else line
                        if stripped == delimiter:
                            break
                        body_lines.append(stripped)
                    out[slot] = shlex.quote('\n'.join(body_lines))
                pending_heredocs.clear()
            continue
        if c == '<' and command[i:i + 3] == '<<<':
            out.append('<<<')
            word_start = True
            i += 3
            continue
        if c == '<' and command[i:i + 2] == '<<':
            strip_tabs = command[i + 2:i + 3] == '-'
            delim_start = i + (3 if strip_tabs else 2)
            delimiter, next_i = _read_heredoc_delimiter(command, delim_start)
            if delimiter:
                out.append('<<< ')
                pending_heredocs.append((len(out), delimiter, strip_tabs))
                out.append("''")
                word_start = True
                i = next_i
                continue
        if c in '\'"':
            quote = c
        out.append(c)
        word_start = c in _WORD_BREAK
        i += 1
    return ''.join(out)


def _tokens(command: str) -> list[str]:
    # Comments and line ends are handled line by line first; backticks end a command
    # like ; does. Punctuation is split off.
    text = _shell_lines(command).replace('`', ' ; ')
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ''  # comments are already removed, as the shell reads them
    try:
        return list(lexer)
    except ValueError:  # unbalanced quotes: fall back to a plain split
        return re.sub(r'([;&|()<>])', r' \1 ', text).replace('"', ' ').replace("'", ' ').split()


def _closing_paren(text: str, i: int) -> int:
    """Index of the ) that closes a ( opened just before i, or len(text)."""
    depth, quote, n = 1, '', len(text)
    while i < n:
        c = text[i]
        if quote == "'":
            quote = '' if c == "'" else quote
        elif c == '\\':
            i += 1
        elif quote == '"':
            quote = '' if c == '"' else quote
        elif c in '\'"':
            quote = c
        elif c == '(':
            depth += 1
        elif c == ')':
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n


def _substitutions(command: str) -> list[str]:
    """The command texts the shell runs from inside words of the line.

    These are $( ... ) and ` ... ` (also inside double quotes, in an assignment or an
    argument) and the process substitutions <( ... ) and >( ... ). Single quotes keep
    their text literal.
    """
    text = _shell_lines(command)
    bodies: list[str] = []
    quote = ''
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if quote == "'":
            quote = '' if c == "'" else quote
            i += 1
            continue
        if c == '\\':
            i += 2
            continue
        if c == '`':
            end = i + 1
            while end < n and text[end] != '`':
                end += 2 if text[end] == '\\' else 1
            bodies.append(re.sub(r'\\([\\`$"])', r'\1', text[i + 1:end]))
            i = end + 1
            continue
        if (c == '$' or (c in '<>' and not quote)) and text[i + 1:i + 2] == '(':
            end = _closing_paren(text, i + 2)
            bodies.append(text[i + 2:end])
            i = end + 1
            continue
        if c == '"':
            quote = '' if quote else '"'
        elif c == "'" and not quote:
            quote = "'"
        i += 1
    return bodies


def _simple_commands(command: str) -> list[tuple[list[str], list[str], str]]:
    """Split a shell line into its simple commands.

    Each is (argument list, here-string words, the operator before it).
    """
    out: list[tuple[list[str], list[str], str]] = [([], [], '')]
    tokens = _tokens(command)
    skip = False
    for i, tok in enumerate(tokens):
        if skip:
            skip = False
            continue
        if tok and all(c in '();<>|&' for c in tok):
            if '<' in tok or '>' in tok:
                skip = True  # a redirection and its target
                argv = out[-1][0]
                if argv and argv[-1].isdigit():
                    argv.pop()  # the file descriptor number before it
                if tok == '<<<' and i + 1 < len(tokens):
                    out[-1][1].append(tokens[i + 1])
            else:
                out.append(([], [], tok))
            continue
        if tok.startswith('$') and i + 1 < len(tokens) and tokens[i + 1] == '(':
            continue  # the $ of $( ... )
        out[-1][0].append(tok)
    return [cmd for cmd in out if cmd[0]]


def _piped_text(argv: list[str]) -> list[str]:
    """The text an echo or printf command writes, as the next command's input."""
    argv = _strip_prefix(argv)
    if not argv or os.path.basename(argv[0]) not in ('echo', 'printf'):
        return []
    args = argv[1:]
    while os.path.basename(argv[0]) == 'echo' and args and args[0].startswith('-'):
        args = args[1:]
    return [' '.join(args)]


def _strip_prefix(argv: list[str]) -> list[str]:
    """Drop shell keywords, environment assignments and command wrappers."""
    while argv:
        word, prog = argv[0], os.path.basename(argv[0])
        if word in _KEYWORDS or _ASSIGNMENT.fullmatch(word):
            argv = argv[1:]
        elif prog in ('exec', 'command', 'builtin', 'nohup', 'time'):
            argv = [a for a in argv[1:2] if not a.startswith('-')] + argv[2:]
        elif prog == 'env':
            rest = argv[1:]
            while rest and (rest[0].startswith('-') or _ASSIGNMENT.fullmatch(rest[0])):
                if rest[0] in ('-u', '-C', '--unset', '--chdir') and len(rest) > 1:
                    rest = rest[1:]
                elif rest[0] in ('-S', '--split-string') and len(rest) > 1:
                    return _tokens(rest[1]) + rest[2:]
                rest = rest[1:]
            argv = rest
        elif prog == 'timeout':
            rest = argv[1:]
            while rest and rest[0].startswith('-'):
                rest = rest[2:] if rest[0] in ('-s', '-k', '--signal', '--kill-after') else rest[1:]
            argv = rest[1:]  # the duration
        elif prog == 'nice':
            rest = argv[1:]
            while rest and rest[0].startswith('-'):
                rest = rest[2:] if rest[0] in ('-n', '--adjustment') else rest[1:]
            argv = rest
        elif prog == 'xargs':
            rest = argv[1:]
            while rest and rest[0].startswith('-'):
                takes = rest[0] in ('-I', '-n', '-L', '-P', '-s', '-d', '-E', '-a')
                rest = rest[2:] if takes else rest[1:]
            argv = rest
        elif prog in ('uv', 'poetry', 'pipenv', 'pdm', 'hatch') and len(argv) > 1 and argv[1] == 'run':
            rest = argv[2:]
            while rest and rest[0].startswith('-'):
                rest = rest[1:]
            argv = rest
        else:
            return argv
    return argv


def _is_test_file(path: str) -> bool:
    if not path.endswith('.py'):
        return False
    parts = path.replace('\\', '/').split('/')
    return 'tests' in parts[:-1] or 'test' in parts[:-1] or _TEST_FILE.fullmatch(parts[-1]) is not None


def _first_subcommand(args: list[str]) -> str:
    for i, arg in enumerate(args):
        if arg == '--':
            return args[i + 1] if i + 1 < len(args) else ''
        if not arg.startswith('-'):
            return arg
    return ''


def _interpreter_starts_tests(args: list[str], stdin: list[str]) -> bool:
    # Program text read from input (a here-string, here-document or echo piped in) counts like -c text.
    reads_input = any(_TEST_IMPORT.search(s) is not None for s in stdin)
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == '--' or arg == '-' or not arg.startswith('-'):
            if arg == '--':
                if i + 1 >= len(args):
                    return False
                script = args[i + 1]
                rest = args[i + 2:]
            else:
                script = arg
                rest = args[i + 1:]
            if script == '-':
                return reads_input
            if os.path.basename(script) == 'llmtool.py':
                return _first_subcommand(rest) == 'check'
            return _is_test_file(script)
        if arg.startswith('--'):
            i += 1
            continue
        for pos, flag in enumerate(arg[1:], start=1):
            if flag in 'mcWX':
                value = arg[pos + 1:] or (args[i + 1] if i + 1 < len(args) else '')
                if not arg[pos + 1:]:
                    i += 1
                if flag == 'm':
                    mod = value.split('.')[0]
                    if mod in _TEST_MODULES or mod in ('tox', 'nox'):
                        return True
                    if mod == 'llmtool':
                        return _first_subcommand(args[i + 1:]) == 'check'
                    if mod == 'coverage':
                        return _first_subcommand(args[i + 1:]) == 'run'
                    return False
                if flag == 'c':
                    return _TEST_IMPORT.search(value) is not None
                break
        i += 1
    return reads_input


def _make_starts_tests(args: list[str]) -> bool:
    targets = []
    i = 0
    while i < len(args):
        arg = args[i]
        nxt = args[i + 1] if i + 1 < len(args) else ''
        if arg in _MAKE_ARG_OPTIONS:
            i += 2
            continue
        if arg in _MAKE_NUMBER_OPTIONS:
            # -j and -l take an optional number; a number after them is theirs, not a target.
            i += 2 if _NUMBER.fullmatch(nxt) else 1
            continue
        if arg.startswith('-') and not arg.startswith('--'):
            # A cluster of short options: the first that takes an argument ends it.
            for pos, flag in enumerate(arg[1:], start=1):
                if flag in _MAKE_ARG_FLAGS or flag in _MAKE_NUMBER_FLAGS:
                    if not arg[pos + 1:] and (flag in _MAKE_ARG_FLAGS or _NUMBER.fullmatch(nxt)):
                        i += 1
                    break
            i += 1
            continue
        if not arg.startswith('-') and not _ASSIGNMENT.fullmatch(arg):
            targets.append(arg)
        i += 1
    return not targets or any(t in _MAKE_TEST_TARGETS for t in targets)


def _argv_starts_tests(argv: list[str], depth: int, stdin: list[str]) -> bool:
    argv = _strip_prefix(argv)
    if not argv:
        return False
    prog = os.path.basename(argv[0])
    args = argv[1:]
    if _INTERPRETER.fullmatch(prog):
        return _interpreter_starts_tests(args, stdin)
    if _PYTEST_PROGRAM.fullmatch(prog):
        return True
    if prog == 'llmtool':
        return _first_subcommand(args) == 'check'
    if _COVERAGE_PROGRAM.fullmatch(prog):
        return _first_subcommand(args) == 'run'
    if prog in ('tox', 'nox'):
        return True
    if prog in ('make', 'gmake'):
        return _make_starts_tests(args)
    if prog in _SHELLS:
        for i, arg in enumerate(args):
            if arg.startswith('-') and not arg.startswith('--') and 'c' in arg[1:] and i + 1 < len(args):
                return starts_test_runner(args[i + 1], depth + 1)
        # Without a script file (or with -s) the shell runs the text on its input.
        options = [a for a in args if a.startswith('-')]
        if len(options) == len(args) or any('s' in a[1:] for a in options if not a.startswith('--')):
            return any(starts_test_runner(text, depth + 1) for text in stdin)
        return False
    if prog == 'eval':
        return starts_test_runner(' '.join(args), depth + 1)
    return False


def starts_test_runner(command: str, depth: int = 0) -> bool:
    """True when the shell line, or command text nested in it, starts a test runner."""
    if depth > _MAX_DEPTH:
        return False
    if any(starts_test_runner(body, depth + 1) for body in _substitutions(command)):
        return True
    commands = _simple_commands(command)
    for k, (argv, here_strings, before) in enumerate(commands):
        stdin = list(here_strings)
        if k > 0 and before.endswith('|') and not before.endswith('||'):
            stdin += _piped_text(commands[k - 1][0])
        if _argv_starts_tests(argv, depth, stdin):
            return True
    return False
