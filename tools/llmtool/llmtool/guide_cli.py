"""`llmtool guide`: read the project guide pages without changing anything.

The seven pages stay single-source in ``docs/guides``. A built npm tree packs
them inside the verified package, and an installed copy reads them from that
verified package. A source checkout reads them from its own ``docs/guides``.
The command accepts only the seven known page names, with or without ``.md``;
it writes nothing, starts no program and reads no user setting.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys

import llmtool

from . import installed_package
from .errors import LLMToolError

GUIDE_PAGES = (
    'ai-pm-for-your-project.md',
    'a13-first-project-task.md',
    'a13-project-refusals.md',
    'a13-github-checks.md',
    'optional-user-settings.md',
    'ai-program-sign-in.md',
    'a13-install-guide-draft.md',
)
GUIDE_FILES = GUIDE_PAGES
PACKED_GUIDES_DIR = 'python/llmtool/guides'
DOCS_GUIDES_DIR = 'docs/guides'
MAX_GUIDE_BYTES = 1024 * 1024

GUIDE_UNKNOWN = 'GUIDE_UNKNOWN'
GUIDE_UNREADABLE = 'GUIDE_UNREADABLE'

_PAGE_BY_ARGUMENT = {}
for _page in GUIDE_PAGES:
    _PAGE_BY_ARGUMENT[_page] = _page
    _PAGE_BY_ARGUMENT[_page[:-3]] = _page


def _refuse(code, message=None):
    error = LLMToolError(code if message is None else message)
    error.completion_code = code
    raise error


def _resolve_page(value):
    if type(value) is str and value in _PAGE_BY_ARGUMENT:
        return _PAGE_BY_ARGUMENT[value]
    _refuse(
        GUIDE_UNKNOWN,
        GUIDE_UNKNOWN + ': run llmtool guide to list the names',
    )


def _read_checkout_page(page):
    try:
        repo_root = Path(llmtool.__file__).resolve().parents[3]
    except (IndexError, OSError, RuntimeError, TypeError, ValueError):
        _refuse(GUIDE_UNREADABLE)
    try:
        root_descriptor = installed_package._open_root(repo_root)
    except installed_package._ReadRefusal:
        _refuse(GUIDE_UNREADABLE)
    try:
        try:
            return installed_package._read_relative(
                root_descriptor,
                DOCS_GUIDES_DIR + '/' + page,
                MAX_GUIDE_BYTES,
            )
        except installed_package._ReadRefusal:
            _refuse(GUIDE_UNREADABLE)
    finally:
        os.close(root_descriptor)


def read_guide_bytes(page):
    """Return the bytes of one known page from the package or checkout."""
    page = _resolve_page(page)
    installed = installed_package.installed_package()
    if installed is not None:
        return installed_package.read_packed_file(
            installed,
            PACKED_GUIDES_DIR + '/' + page,
            MAX_GUIDE_BYTES,
        )
    return _read_checkout_page(page)


def read_guide_text(page):
    """Return one known page as UTF-8 text."""
    raw = read_guide_bytes(_resolve_page(page))
    try:
        return raw.decode('utf-8')
    except UnicodeError:
        _refuse(GUIDE_UNREADABLE)


def _page_title(text):
    for line in text.splitlines():
        if line.startswith('# '):
            title = line[2:].strip()
            if title:
                return title
    return ''


def guide_lines():
    """Return one line per known page with its title, in fixed order."""
    lines = []
    for page in GUIDE_PAGES:
        title = _page_title(read_guide_text(page))
        lines.append(page + ': ' + title if title else page)
    return lines


def add_guide_parser(sub):
    parser = sub.add_parser(
        'guide',
        help='List the project guide pages or print one (read-only; offline)',
    )
    parser.add_argument(
        'name',
        nargs='?',
        help='guide page name, with or without the ending .md',
    )
    return parser


def run_guide(args, stdout=None):
    name = getattr(args, 'name', None)
    stream = sys.stdout if stdout is None else stdout
    if name is None:
        lines = guide_lines()
        for line in lines:
            stream.write(line + '\n')
        return 0
    page = _resolve_page(name)
    text = read_guide_text(page)
    stream.write(text)
    return 0


__all__ = [
    'DOCS_GUIDES_DIR',
    'GUIDE_FILES',
    'GUIDE_PAGES',
    'GUIDE_UNKNOWN',
    'GUIDE_UNREADABLE',
    'MAX_GUIDE_BYTES',
    'PACKED_GUIDES_DIR',
    'add_guide_parser',
    'guide_lines',
    'read_guide_bytes',
    'read_guide_text',
    'run_guide',
]
