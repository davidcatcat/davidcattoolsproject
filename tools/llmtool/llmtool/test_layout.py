"""Project test-layout descriptor: test folders, module mapping, and discovery.

Issue #2793 piece 1.  A :class:`TestLayout` is an immutable value that
describes where a project's tests live, how bare test module names map to
repository-relative paths, and where ``unittest discover`` starts.
:func:`default_layout` returns the layout equal to this repository's current
test-folder literals.

This module is named ``test_layout`` but it is a production module: it defines
no test cases and performs no file, network, or process access.
"""

import re

from llmtool.test_profile import TestProfile

__all__ = ['TestLayout', 'TestLayoutError', 'default_layout']

_RUNNER_KINDS = ('unittest', 'script')
_MODULE_NAME_RE = re.compile(r'test_[A-Za-z0-9_]+\Z')
_PROBE_MODULE = 'test_layout_probe'


class TestLayoutError(ValueError):
    """Invalid layout entry or profile mismatch at construction/check time.

    Carries one fixed upper-case code and no input value: the message never
    contains the offending folder, path, module name, profile, or any other
    caller data.
    """

    CODE = 'TEST_LAYOUT_INVALID'

    def __init__(self):
        super().__init__(self.CODE)


def _validate_folder(value, *, allow_dot=False):
    """Validate that ``value`` is a plain relative folder path."""
    if not isinstance(value, str) or not value:
        raise TestLayoutError()
    if allow_dot and value == '.':
        return value
    if value.startswith('/') or '\\' in value:
        raise TestLayoutError()
    parts = value.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise TestLayoutError()
    return value


def _validate_folder_tuple(values):
    """Validate a non-empty ordered iterable of unique relative folders."""
    try:
        iterator = iter(values)
    except TypeError:
        raise TestLayoutError() from None
    result = []
    seen = set()
    for item in iterator:
        folder = _validate_folder(item)
        if folder in seen:
            raise TestLayoutError()
        seen.add(folder)
        result.append(folder)
    if not result:
        raise TestLayoutError()
    return tuple(result)


def _validate_kind(kind):
    """Validate an optional runner-kind filter."""
    if kind is None:
        return None
    if not isinstance(kind, str) or kind not in _RUNNER_KINDS:
        raise TestLayoutError()
    return kind


class TestLayout:
    """Immutable project test layout alongside :class:`TestProfile`."""

    __slots__ = (
        '_search_dirs',
        '_unittest_dirs',
        '_script_dirs',
        '_unittest_discovery_root',
        '_unittest_discovery_cwd',
        '_key',
    )

    def __init__(
        self,
        search_dirs,
        unittest_dirs,
        unittest_discovery_root,
        unittest_discovery_cwd='.',
    ):
        """Build a validated, immutable test layout.

        Raises :class:`TestLayoutError` when any folder is not a plain relative
        path (empty part, dot part, or leading slash), when ``search_dirs`` or
        ``unittest_dirs`` is empty or has duplicates, when ``unittest_dirs``
        contains a folder not in ``search_dirs``, or when
        ``unittest_discovery_cwd`` is ``'.'`` and ``unittest_discovery_root``
        is not in ``unittest_dirs``.
        """
        validated_search = _validate_folder_tuple(search_dirs)
        validated_unittest = _validate_folder_tuple(unittest_dirs)
        search_set = set(validated_search)
        if any(folder not in search_set for folder in validated_unittest):
            raise TestLayoutError()
        unittest_set = set(validated_unittest)
        script_dirs = tuple(
            folder for folder in validated_search if folder not in unittest_set
        )
        validated_root = _validate_folder(unittest_discovery_root)
        validated_cwd = _validate_folder(unittest_discovery_cwd, allow_dot=True)
        if validated_cwd == '.' and validated_root not in unittest_set:
            raise TestLayoutError()

        object.__setattr__(self, '_search_dirs', validated_search)
        object.__setattr__(self, '_unittest_dirs', validated_unittest)
        object.__setattr__(self, '_script_dirs', script_dirs)
        object.__setattr__(self, '_unittest_discovery_root', validated_root)
        object.__setattr__(self, '_unittest_discovery_cwd', validated_cwd)
        object.__setattr__(
            self,
            '_key',
            (
                validated_search,
                validated_unittest,
                validated_root,
                validated_cwd,
            ),
        )

    @property
    def search_dirs(self):
        """Ordered tuple of repository-relative folders that hold tests."""
        return self._search_dirs

    @property
    def unittest_dirs(self):
        """Ordered tuple of repository-relative folders for ``unittest``."""
        return self._unittest_dirs

    @property
    def unittest_discovery_root(self):
        """Start folder (``-s``) for ``unittest discover``."""
        return self._unittest_discovery_root

    @property
    def unittest_discovery_cwd(self):
        """Working folder (``cwd``) for ``unittest discover``."""
        return self._unittest_discovery_cwd

    def unittest_discovery(self):
        """Return ``(start_folder, working_folder)`` for ``unittest discover``."""
        return (self._unittest_discovery_root, self._unittest_discovery_cwd)

    def _dirs_for_kind(self, kind):
        validated = _validate_kind(kind)
        if validated is None:
            return self._search_dirs
        if validated == 'unittest':
            return self._unittest_dirs
        return self._script_dirs

    def candidate_paths(self, module_name, *, kind=None):
        """Return ordered candidate repository-relative paths for ``module_name``.

        When ``kind`` is ``None``, searches all ``search_dirs`` in order.
        When ``kind`` is ``'unittest'`` or ``'script'``, restricts candidates
        to folders for that runner kind.  Returns ``()`` if ``module_name``
        is not a valid test module stem.
        """
        dirs = self._dirs_for_kind(kind)
        if not isinstance(module_name, str) or _MODULE_NAME_RE.fullmatch(module_name) is None:
            return ()
        return tuple(f'{folder}/{module_name}.py' for folder in dirs)

    def module_name_for(self, relative_path, *, kind=None):
        """Return the test module stem for ``relative_path``, or ``None``.

        Only direct ``<folder>/<stem>.py`` paths under the layout's folders
        (filtered by ``kind`` when given) match.
        """
        dirs = self._dirs_for_kind(kind)
        if not isinstance(relative_path, str):
            return None
        for folder in dirs:
            prefix = f'{folder}/'
            if not relative_path.startswith(prefix):
                continue
            filename = relative_path[len(prefix):]
            if '/' in filename or not filename.endswith('.py'):
                return None
            stem = filename[:-3]
            if _MODULE_NAME_RE.fullmatch(stem) is not None:
                return stem
            return None
        return None

    def validate_profile(self, profile):
        """Verify that ``profile`` agrees with this layout.

        Every candidate path this layout produces for a named test module under
        each runner kind must be assigned that same runner kind by ``profile``.
        Raises :class:`TestLayoutError` on any mismatch or non-profile input.
        """
        if type(profile) is not TestProfile:
            raise TestLayoutError()
        for kind in _RUNNER_KINDS:
            for path in self.candidate_paths(_PROBE_MODULE, kind=kind):
                if profile.kind_for(path) != kind:
                    raise TestLayoutError()
        if self._unittest_discovery_cwd != '.':
            discovery_path = (
                f'{self._unittest_discovery_cwd}/'
                f'{self._unittest_discovery_root}/{_PROBE_MODULE}.py'
            )
            if profile.kind_for(discovery_path) != 'unittest':
                raise TestLayoutError()

    def __eq__(self, other):
        if type(other) is not TestLayout:
            return NotImplemented
        return other._key == self._key

    def __hash__(self):
        return hash(self._key)

    def __setattr__(self, name, value):
        raise AttributeError(
            'TestLayout is immutable; it cannot change after construction'
        )

    def __delattr__(self, name):
        raise AttributeError(
            'TestLayout is immutable; it cannot change after construction'
        )

    def __repr__(self):
        return (
            'TestLayout('
            f'search_dirs={self._search_dirs!r}, '
            f'unittest_dirs={self._unittest_dirs!r}, '
            f'unittest_discovery_root={self._unittest_discovery_root!r}, '
            f'unittest_discovery_cwd={self._unittest_discovery_cwd!r})'
        )


_DEFAULT_LAYOUT = TestLayout(
    search_dirs=('tools/llmtool/tests', 'scripts'),
    unittest_dirs=('tools/llmtool/tests',),
    unittest_discovery_root='tools/llmtool/tests',
    unittest_discovery_cwd='.',
)


def default_layout():
    """Return the :class:`TestLayout` equal to this repository's current layout."""
    return _DEFAULT_LAYOUT
