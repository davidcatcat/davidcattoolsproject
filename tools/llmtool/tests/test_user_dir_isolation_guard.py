"""#4629: a test module that points the process HOME at a temporary home also
removes (or deliberately sets) XDG_CONFIG_HOME and XDG_STATE_HOME.

user_config_paths.user_config_dir and user_state_paths.user_state_dir follow
those variables when they are set, and hosted runners set XDG_CONFIG_HOME, so a
temporary HOME alone does not keep per-user folders out of the real home.

The check reads and parses each test module's source; it never imports one.
"""
import ast
from pathlib import Path
import unittest

TESTS = Path(__file__).resolve().parent
XDG_NAMES = ('XDG_CONFIG_HOME', 'XDG_STATE_HOME')


def _is_os_environ(node):
    """``os.environ`` as an expression, or the patch target string 'os.environ'."""
    if isinstance(node, ast.Attribute):
        return (node.attr == 'environ' and isinstance(node.value, ast.Name)
                and node.value.id == 'os')
    return isinstance(node, ast.Constant) and node.value == 'os.environ'


def _is_patch_dict(func):
    """``patch.dict``, ``mock.patch.dict`` or ``unittest.mock.patch.dict``."""
    if not (isinstance(func, ast.Attribute) and func.attr == 'dict'):
        return False
    owner = func.value
    return ((isinstance(owner, ast.Name) and owner.id == 'patch')
            or (isinstance(owner, ast.Attribute) and owner.attr == 'patch'))


def _holds_home(values):
    """A dict literal or ``dict(...)`` call whose keys include HOME."""
    if isinstance(values, ast.Dict):
        return any(isinstance(key, ast.Constant) and key.value == 'HOME'
                   for key in values.keys)
    if (isinstance(values, ast.Call) and isinstance(values.func, ast.Name)
            and values.func.id == 'dict'):
        return any(keyword.arg == 'HOME' for keyword in values.keywords)
    return False


def _clears(call):
    return any(keyword.arg == 'clear' and isinstance(keyword.value, ast.Constant)
               and keyword.value.value is True for keyword in call.keywords)


def _patches_home(call):
    if not (_is_patch_dict(call.func) and call.args and _is_os_environ(call.args[0])):
        return False
    if _clears(call):
        return False
    if len(call.args) > 1 and _holds_home(call.args[1]):
        return True
    return any(keyword.arg == 'HOME' for keyword in call.keywords)


def _setdefault_home(call):
    func = call.func
    return (isinstance(func, ast.Attribute) and func.attr == 'setdefault'
            and _is_os_environ(func.value) and bool(call.args)
            and isinstance(call.args[0], ast.Constant) and call.args[0].value == 'HOME')


def _assigns_home(target):
    if not (isinstance(target, ast.Subscript) and _is_os_environ(target.value)):
        return False
    key = target.slice
    index = getattr(ast, 'Index', None)  # Python 3.8 wraps the key in ast.Index
    if index is not None and isinstance(key, index):
        key = key.value
    return isinstance(key, ast.Constant) and key.value == 'HOME'


def sets_process_home(source):
    """True when ``source`` sets HOME in the process environment.

    HOME placed only in a child-process environment dict, and patches that
    clear the whole environment, do not count.
    """
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and (_patches_home(node) or _setdefault_home(node)):
            return True
        if isinstance(node, ast.Assign) and any(_assigns_home(t) for t in node.targets):
            return True
        if isinstance(node, (ast.AugAssign, ast.AnnAssign)) and _assigns_home(node.target):
            return True
    return False


def offends(source):
    """A module that sets the process HOME but does not name both XDG variables."""
    return (sets_process_home(source)
            and not all(name in source for name in XDG_NAMES))


def offending_modules(directory=TESTS):
    return sorted(path.name for path in directory.glob('test_*.py')
                  if offends(path.read_text(encoding='utf-8')))


class UserDirIsolationGuardTests(unittest.TestCase):
    def test_detector_flags_process_home_without_both_xdg_names(self):
        prefix = 'import os\nfrom unittest import mock\nfrom unittest.mock import patch\n'
        flagged = {
            'patch dict literal': "patch.dict(os.environ, {'HOME': '/tmp/h'})",
            'mock.patch dict keyword': "mock.patch.dict(os.environ, HOME='/tmp/h')",
            'patch target string': "patch.dict('os.environ', {'HOME': '/tmp/h'})",
            'item assignment': "os.environ['HOME'] = '/tmp/h'",
            'setdefault': "os.environ.setdefault('HOME', '/tmp/h')",
            'only one xdg name': ("patch.dict(os.environ, {'HOME': '/tmp/h'})\n"
                                  "os.environ.pop('XDG_CONFIG_HOME', None)"),
        }
        clean = {
            'child environment only': "env = dict(os.environ, HOME='/tmp/h')",
            'child dict literal': "env = {**os.environ, 'HOME': '/tmp/h'}",
            'whole environment cleared': (
                "patch.dict(os.environ, {'HOME': '/tmp/h'}, clear=True)"),
            'both xdg names': ("patch.dict(os.environ, {'HOME': '/tmp/h'})\n"
                               "os.environ.pop('XDG_CONFIG_HOME', None)\n"
                               "os.environ.pop('XDG_STATE_HOME', None)"),
            'no home': "patch.dict(os.environ, {'PATH': '/usr/bin'})",
        }
        for label, body in flagged.items():
            with self.subTest(case=label):
                self.assertTrue(offends(prefix + body))
        for label, body in clean.items():
            with self.subTest(case=label):
                self.assertFalse(offends(prefix + body))

    def test_no_test_module_sets_home_without_both_xdg_names(self):
        self.assertEqual(offending_modules(), [],
                         'these modules set the process HOME without naming both '
                         + ' and '.join(XDG_NAMES))


if __name__ == '__main__':
    unittest.main()
