#!/usr/bin/env python3
"""Walk backup, update, broken update, rollback and uninstall on an installed copy.

A person runs this on a test host, in an account without any llmtool file:

    python3 tools/llmtool/scripts/installed_copy_lifecycle_walk.py

It loads ``installed_copy_walk.py`` from this folder and uses its account
check, place, signals, clean-up, copy build, setup and report lines. Two copies
are built from this checkout with two made-up package versions; only the built
trees are changed, never the checkout. The copies are put in place as whole
folders. npm is not started here; a real npm run belongs to the clean-machine
check. Each step gives one line: name, state, exit code, fixed code. The script
reports and does not judge: exit code 0 means that the walk came to its end,
whatever the steps answered. A step that differs from the run sheet is
reported as refused, with llmtool's code or a fixed WALK_ code.
"""

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys

_SCRIPTS_DIR = Path(__file__).resolve().parent
_SPEC = importlib.util.spec_from_file_location(
    '_installed_copy_walk_for_lifecycle', _SCRIPTS_DIR / 'installed_copy_walk.py')
installed_copy_walk = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(installed_copy_walk)

DONE = installed_copy_walk.DONE
REFUSED = installed_copy_walk.REFUSED
NOT_REACHED = installed_copy_walk.NOT_REACHED
NOT_POSSIBLE = installed_copy_walk.NOT_POSSIBLE

EXIT_END = installed_copy_walk.EXIT_END
EXIT_NOT_STARTED = installed_copy_walk.EXIT_NOT_STARTED
EXIT_CLEAN_UP_INCOMPLETE = installed_copy_walk.EXIT_CLEAN_UP_INCOMPLETE

Outcome = installed_copy_walk.Outcome
Step = installed_copy_walk.Step
Signals = installed_copy_walk.Signals
Place = installed_copy_walk.Place
NotStarted = installed_copy_walk.NotStarted
Interrupted = installed_copy_walk.Interrupted

check_account = installed_copy_walk.check_account
fixed_code = installed_copy_walk.fixed_code
format_line = installed_copy_walk.format_line
run_steps = installed_copy_walk.run_steps
CODE_UNKNOWN = installed_copy_walk.CODE_UNKNOWN
LLMTOOL_DIRS = installed_copy_walk.LLMTOOL_DIRS

OLD_VERSION = '0.0.1'
NEW_VERSION = '0.0.2'
PROJECT = installed_copy_walk.PROJECT
MANIFEST_NAME = 'artifact-manifest.json'
INTERRUPTED_MANIFEST_NAME = MANIFEST_NAME + '.interrupted'
VERIFIED_INSTALL = 'install state: installed artifact (verified)'

SETTINGS_FILES = (
    'config.yaml',
    'worker-dispatch.json',
    'developer-routes.json',
    'single-ai-mode.json',
    'places.json',
    'deployment.json',
    'registry.json',
    'owner-anchors.json',
    'reviewers.json',
    'formal-review.json',
    'validated-read-cache.json',
    'gateway-profiles.json',
)

_DIGEST = re.compile(r'^[0-9a-f]{64}$')
_DIRECTORY_LINE = re.compile(r'^directory ([a-z_]+): (.+) \(([^()]*)\)$')
_VERSION_LINE = re.compile(r'(?m)^(\s*version\s*=\s*)(["\']).*?\2')

NOTICE = installed_copy_walk.NOTICE + (
    'npm is not started: a real npm run belongs to the clean-machine check. '
    'Copies are replaced as whole folders.',
    'Both copies come from this checkout; only their built trees carry the '
    'two package versions.',
    'No module of llmtool is replaced and no check is switched off.',
)


def account_home():
    """The home folder that the system records for this account; never HOME."""
    return installed_copy_walk.account_home()


def walk(home, say, make_steps, user_ids=None):
    """Check the account, run the steps, and always take away what was made.

    ``make_steps(place, signals)`` prepares the walk and gives its steps.
    """
    try:
        check_account(home, user_ids or (os.getuid(), os.geteuid()))
    except NotStarted as refusal:
        say('not started: ' + refusal.code + '. ' + refusal.text)
        return EXIT_NOT_STARTED
    for line in NOTICE:
        say(line)
    signals = Signals()
    place = Place(home)
    result = EXIT_END
    try:
        try:
            signals.install()
            place.make()
            run_steps(make_steps(place, signals), say)
        finally:
            signals.ignore()
    except Interrupted as stop:
        result = 128 + stop.number
    except Exception:  # The text may name a path, so it is not shown.
        result = EXIT_NOT_STARTED
    finally:
        clean = place.clean_up()
        signals.restore()
    if result == EXIT_NOT_STARTED:
        say('not started: WALK_PREPARATION_FAILED.')
    elif result != EXIT_END:
        say('The walk was interrupted.')
    if not clean:
        say('clean-up incomplete: files of the walk are left in this account.')
        return result or EXIT_CLEAN_UP_INCOMPLETE
    say('The walk took away what it made.')
    return result


class LifecycleWalk(installed_copy_walk.Walk):
    """The lifecycle steps, all of them against the installed copy."""

    def __init__(self, source, place, signals, pyyaml=None):
        super().__init__(source, place, signals, pyyaml)
        self.old_tree = self.work / 'build-old' / 'tree'
        self.new_tree = self.work / 'build-new' / 'tree'
        self.old_copy = self.work / 'copies' / 'old'
        self.new_copy = self.work / 'copies' / 'new'
        self.backup_dir = None
        self.backup_settings = None
        self.report_lines = None
        self.report_directories = {}

    def steps(self):
        return (
            Step('both-copies-built', (), self.build_copies),
            Step('setup', ('both-copies-built',), self.setup),
            Step('project-registered', ('setup',), self.project_registered),
            Step('inventory', ('both-copies-built',), self.inventory),
            Step('backup', ('both-copies-built',), self.backup),
            Step('check-backup', ('backup',), self.check_backup),
            Step('uninstall-report-older', ('both-copies-built',),
                 self.uninstall_report_older),
            Step('newer-copy-in-place', ('both-copies-built',), self.newer_copy_in_place),
            Step('uninstall-report-newer', ('newer-copy-in-place',),
                 self.uninstall_report_newer),
            Step('project-still-listed', ('newer-copy-in-place',), self.project_still_listed),
            Step('manifest-moved-away', ('newer-copy-in-place',), self.manifest_moved_away),
            Step('backup-refused', ('manifest-moved-away',), self.backup_refused),
            Step('inventory-still-answers', ('manifest-moved-away',),
                 self.inventory_still_answers),
            Step('check-still-answers', ('manifest-moved-away', 'backup'),
                 self.check_still_answers),
            Step('manifest-put-back', ('manifest-moved-away',), self.manifest_put_back),
            Step('older-copy-in-place', ('both-copies-built',), self.older_copy_in_place),
            Step('restore-from-backup',
                 ('older-copy-in-place', 'backup', 'check-still-answers'), self.restore_backup),
            Step('project-still-listed-after-restore', ('restore-from-backup',),
                 self.project_still_listed_after_restore),
            Step('settings-same-as-backup', ('restore-from-backup', 'backup'),
                 self.settings_same_as_backup),
            Step('uninstall-report', ('older-copy-in-place',), self.uninstall_report),
            Step('package-folder-taken-away', ('older-copy-in-place',),
                 self.package_folder_taken_away),
            Step('settings-and-task-folder-still-there', ('package-folder-taken-away',),
                 self.settings_and_task_folder_still_there),
        )

    # Building and placing the two copies.

    @staticmethod
    def _set_tree_version(tree, version):
        package_path = tree / 'package.json'
        package = json.loads(package_path.read_text(encoding='utf-8'))
        package['version'] = version
        package_path.write_text(json.dumps(package, indent=2) + '\n', encoding='utf-8')
        pyproject_path = tree / 'python' / 'pyproject.toml'
        text = pyproject_path.read_text(encoding='utf-8')
        changed, count = _VERSION_LINE.subn(
            lambda match: match.group(1) + match.group(2) + version + match.group(2),
            text, count=1)
        if count != 1:
            return False
        pyproject_path.write_text(changed, encoding='utf-8')
        return True

    def _prepare_copy(self, tree, copy_path, version):
        self.tree = tree
        outcome = installed_copy_walk.Walk.build(self)
        if outcome.state != DONE:
            return outcome
        if self.pyyaml:
            outcome = installed_copy_walk.Walk.vendor(self)
            if outcome.state != DONE:
                return outcome
        npm = self.source / 'npm'
        for name in ('package.json', 'python_bootstrap.py'):
            shutil.copy(npm / name, tree / name)
        shutil.copytree(npm / 'bin', tree / 'bin')
        if not self._set_tree_version(tree, version):
            return Outcome(REFUSED, code='WALK_PYPROJECT_VERSION_MISSING')
        status, text = self.python(npm / 'pack_manifest.py', tree)
        if status != 0:
            return Outcome(REFUSED, status, fixed_code(text) or CODE_UNKNOWN)
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines or not _DIGEST.match(lines[-1]):
            return Outcome(REFUSED, status, 'WALK_PACK_MANIFEST_DIGEST_MISSING')
        copy_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(tree, copy_path)
        return Outcome(DONE, status)

    def _copy_into_place(self, source):
        if not source.is_dir():
            return Outcome(REFUSED, code='WALK_COPY_NOT_BUILT')
        try:
            installed_copy_walk._remove_tree(self.copy)
            shutil.copytree(source, self.copy)
        except OSError:
            return Outcome(REFUSED, code='WALK_COPY_REPLACE_FAILED')
        return Outcome(DONE)

    def build_copies(self):
        for tree, copy_path, version in (
                (self.old_tree, self.old_copy, OLD_VERSION),
                (self.new_tree, self.new_copy, NEW_VERSION)):
            outcome = self._prepare_copy(tree, copy_path, version)
            if outcome.state != DONE:
                return outcome
        return self._copy_into_place(self.old_copy)

    def newer_copy_in_place(self):
        return self._copy_into_place(self.new_copy)

    def older_copy_in_place(self):
        return self._copy_into_place(self.old_copy)

    # Outcomes of commands.

    @staticmethod
    def _success(status, text, condition=True, mismatch='WALK_RESULT_MISMATCH'):
        if status == 0:
            if condition:
                return Outcome(DONE, status)
            return Outcome(REFUSED, status, mismatch)
        return Outcome(REFUSED, status, fixed_code(text) or CODE_UNKNOWN)

    def inventory(self):
        status, text = self.llmtool('lifecycle', 'inventory')
        return self._success(status, text, 'config_dir_agreement: AGREE' in text,
                             'WALK_INVENTORY_MISMATCH')

    def backup(self):
        self.backup_settings = self._settings_digests()
        status, text = self.llmtool('lifecycle', 'backup')
        if status != 0:
            return Outcome(REFUSED, status, fixed_code(text) or CODE_UNKNOWN)
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines:
            return Outcome(REFUSED, status, 'WALK_BACKUP_PATH_NOT_SHOWN')
        self.backup_dir = lines[-1]
        return Outcome(DONE, status)

    def check_backup(self):
        if self.backup_dir is None:
            return Outcome(REFUSED, code='WALK_NO_BACKUP_PATH')
        status, text = self.llmtool('lifecycle', 'check', self.backup_dir)
        return self._success(status, text, any(line.strip() == 'OK'
                                               for line in text.splitlines()),
                             'WALK_BACKUP_CHECK_MISMATCH')

    def _uninstall_report(self, version):
        status, text = self.llmtool('uninstall-report')
        if status != 0:
            return Outcome(REFUSED, status, fixed_code(text) or CODE_UNKNOWN)
        lines = text.splitlines()
        if 'llmtool version: ' + version not in lines:
            return Outcome(REFUSED, status, 'WALK_UNINSTALL_REPORT_VERSION_MISMATCH')
        if VERIFIED_INSTALL not in lines:
            return Outcome(REFUSED, status, 'WALK_UNINSTALL_REPORT_STATE_MISMATCH')
        self.report_lines = lines
        self.report_directories = {}
        for line in lines:
            match = _DIRECTORY_LINE.match(line)
            if match is not None:
                self.report_directories[match.group(1)] = (
                    match.group(2), match.group(3))
        return Outcome(DONE, status)

    def uninstall_report_older(self):
        return self._uninstall_report(OLD_VERSION)

    def uninstall_report_newer(self):
        return self._uninstall_report(NEW_VERSION)

    def uninstall_report(self):
        return self._uninstall_report(OLD_VERSION)

    def _project_listed(self):
        status, text = self.llmtool('project', 'list')
        return self._success(status, text, PROJECT in text, 'WALK_PROJECT_NOT_LISTED')

    def project_registered(self):
        installed_copy_walk.Walk.git_project(self)
        return installed_copy_walk.Walk.register(self)

    def project_still_listed(self):
        return self._project_listed()

    def project_still_listed_after_restore(self):
        return self._project_listed()

    def _backup_entries(self):
        backups = self.config / 'lifecycle-backups'
        try:
            return sorted(os.listdir(backups))
        except OSError:
            return []

    def backup_refused(self):
        before = self._backup_entries()
        status, text = self.llmtool('lifecycle', 'backup')
        after = self._backup_entries()
        code = fixed_code(text)
        if status == 0:
            return Outcome(REFUSED, status, 'WALK_BACKUP_NOT_REFUSED')
        if code != 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH':
            return Outcome(REFUSED, status, code or CODE_UNKNOWN)
        if before != after:
            return Outcome(REFUSED, status, 'WALK_BACKUP_WROTE_FILES')
        return Outcome(DONE, status, code)

    def inventory_still_answers(self):
        status, text = self.llmtool('lifecycle', 'inventory')
        return self._success(status, text)

    def check_still_answers(self):
        if self.backup_dir is None:
            return Outcome(REFUSED, code='WALK_NO_BACKUP_PATH')
        status, text = self.llmtool('lifecycle', 'check', self.backup_dir)
        return self._success(status, text, any(line.strip() == 'OK'
                                               for line in text.splitlines()),
                             'WALK_BACKUP_CHECK_MISMATCH')

    def restore_backup(self):
        if self.backup_dir is None:
            return Outcome(REFUSED, code='WALK_NO_BACKUP_PATH')
        status, text = self.llmtool('lifecycle', 'restore', self.backup_dir)
        shown = any(line.strip() for line in text.splitlines())
        return self._success(status, text, shown, 'WALK_RESTORE_OUTPUT_MISMATCH')

    # The broken newer copy.

    def manifest_moved_away(self):
        manifest = self.copy / MANIFEST_NAME
        interrupted = self.copy / INTERRUPTED_MANIFEST_NAME
        if not manifest.is_file():
            return Outcome(REFUSED, code='WALK_MANIFEST_MISSING')
        try:
            os.replace(manifest, interrupted)
        except OSError:
            return Outcome(REFUSED, code='WALK_MANIFEST_MOVE_FAILED')
        if manifest.exists() or not interrupted.is_file():
            return Outcome(REFUSED, code='WALK_MANIFEST_MOVE_FAILED')
        return Outcome(DONE)

    def manifest_put_back(self):
        manifest = self.copy / MANIFEST_NAME
        interrupted = self.copy / INTERRUPTED_MANIFEST_NAME
        if not interrupted.is_file():
            return Outcome(REFUSED, code='WALK_MANIFEST_INTERRUPTED_MISSING')
        try:
            os.replace(interrupted, manifest)
        except OSError:
            return Outcome(REFUSED, code='WALK_MANIFEST_RESTORE_FAILED')
        if not manifest.is_file() or interrupted.exists():
            return Outcome(REFUSED, code='WALK_MANIFEST_RESTORE_FAILED')
        return Outcome(DONE)

    # Settings and the final check.

    def _settings_digests(self):
        result = {}
        for name in SETTINGS_FILES:
            path = self.config / name
            try:
                raw = path.read_bytes()
            except FileNotFoundError:
                result[name] = None
            except OSError:
                result[name] = 'unreadable'
            else:
                result[name] = hashlib.sha256(raw).hexdigest()
        return result

    def settings_same_as_backup(self):
        if self.backup_settings is None:
            return Outcome(REFUSED, code='WALK_NO_BACKUP_SETTINGS')
        if self._settings_digests() != self.backup_settings:
            return Outcome(REFUSED, code='WALK_SETTINGS_DIFFER')
        return Outcome(DONE)

    def package_folder_taken_away(self):
        if not os.path.lexists(self.copy):
            return Outcome(REFUSED, code='WALK_PACKAGE_FOLDER_MISSING')
        installed_copy_walk._remove_tree(self.copy)
        if os.path.lexists(self.copy):
            return Outcome(REFUSED, code='WALK_PACKAGE_FOLDER_STILL_THERE')
        return Outcome(DONE)

    def _data_directory(self, name, fallback):
        entry = self.report_directories.get(name)
        if entry is None:
            return Path(fallback)
        return Path(entry[0])

    def settings_and_task_folder_still_there(self):
        config_dir = self._data_directory('config', self.config)
        task_dir = self._data_directory(
            'task_store', self.home / '.local' / 'state' / 'llmtool')
        if not config_dir.is_dir():
            return Outcome(REFUSED, code='WALK_SETTINGS_FOLDER_MISSING')
        if not task_dir.is_dir():
            return Outcome(REFUSED, code='WALK_TASK_FOLDER_MISSING')
        if self.backup_settings is not None:
            present = self._settings_digests()
            for name, digest in self.backup_settings.items():
                if digest is not None and present.get(name) != digest:
                    return Outcome(REFUSED, code='WALK_SETTINGS_CHANGED')
        return Outcome(DONE)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--pyyaml-archive', type=Path,
                        help='PyYAML archive to put into both copies, as for a release build; '
                             'without it the copies use the PyYAML of this Python')
    parser.add_argument('--pyyaml-sha256', help='SHA-256 of that archive')
    args = parser.parse_args(argv)
    if (args.pyyaml_archive is None) != (args.pyyaml_sha256 is None):
        parser.error('--pyyaml-archive and --pyyaml-sha256 belong together')
    pyyaml = None
    if args.pyyaml_archive is not None:
        pyyaml = args.pyyaml_archive.absolute(), args.pyyaml_sha256

    def make_steps(place, signals):
        source = Path(__file__).resolve().parents[1]
        prepared = LifecycleWalk(source, place, signals, pyyaml)
        prepared.make_stand_ins()
        return prepared.steps()

    def say(line):
        print(line, flush=True)

    os.umask(0o077)  # llmtool refuses folders that a group can write.
    return walk(account_home().resolve(), say, make_steps)


if __name__ == '__main__':
    sys.exit(main())
