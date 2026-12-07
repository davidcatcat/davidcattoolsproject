"""Platform support gate for TreeGuard (Issue #2787 R0).

Supported: macOS and Linux, local filesystems; anything else is refused
with a fixed code.

Inputs (plain facts, passed by the caller)::

    check_support(os_name, repository_filesystem, worktree_filesystem)

    os_name
        The operating system name as reported by the platform
        (``platform.system()``; e.g. ``"Darwin"``, ``"Linux"``,
        ``"Windows"``).  Must be a string.
    repository_filesystem
        The filesystem type name of the repository location (e.g.
        ``"apfs"``, ``"ext4"``).  Must be a string.
    worktree_filesystem
        The filesystem type name of the planned worktree location.
        Must be a string.

Behaviour.  The module is pure: it performs no file, process, network or
environment access, never raises, and imports nothing from the other
TreeGuard modules.  It never places an input value into a reason; every
reason is a fixed literal.  A string input is coerced to a plain built-in
string before comparison, and no method that a ``str`` subclass could
override (``strip``, ``lower``, ...) is ever invoked on it; an input that
is not a string or cannot be coerced this way (including a ``str``
subclass whose coercion raises) produces the fixed ``invalid-input``
reason.  ``check_support(...)`` returns the list of
every refusal reason in a fixed order (operating system first, then the
repository filesystem, then the worktree filesystem).  An empty list
means supported.

Documented supported operating system names (compared case-insensitively
against the fixed set below, with surrounding whitespace ignored):
``"Darwin"`` (macOS) and ``"Linux"``.  Every other name, including an empty name, is refused with
:attr:`REASON_UNSUPPORTED_OS`.

Documented local filesystem type names (the repository and the planned
worktree location must each name one of these; matching is
case-insensitive, surrounding whitespace is ignored, and a name that
does not match is refused with :attr:`REASON_UNKNOWN_FILESYSTEM`):

    apfs      Apple File System (macOS)
    ext4      Linux ext4
    ext3      Linux ext3
    ext2      Linux ext2
    xfs       XFS
    btrfs     Btrfs
    f2fs      Flash-friendly File System (F2FS)
    zfs       OpenZFS
    overlayfs Overlay filesystem
    tmpfs     Temporary RAM filesystem
    ramfs     RAM filesystem

Documented network or otherwise not-local filesystem type names
(matched case-insensitively; each is refused with
:attr:`REASON_NETWORK_FILESYSTEM`):

    nfs       Network File System
    nfs3      Network File System version 3
    nfs4      Network File System version 4
    cifs      Common Internet File System (SMB/CIFS)
    smb       Server Message Block
    smbfs     Server Message Block File System
    smb2      Server Message Block version 2
    smb3      Server Message Block version 3
    9p        Plan 9 Filesystem Protocol (e.g. virtfs, Docker)
    9p2000    Plan 9 Filesystem Protocol (2000)
    9p2000.lso
             Plan 9 Filesystem Protocol (2000, LSO)
    9p2000.ll
             Plan 9 Filesystem Protocol (2000, LL)
    fuse.sshfs SSH-based FUSE filesystem
    fuse.sshfs2
             SSH-based FUSE filesystem (variant)
    fuse.smb2
             SMB2-based FUSE filesystem
    fuse.glusterfs
             GlusterFS FUSE client
    glusterfs GlusterFS
    gluster   Gluster
    sshfs     SSH-based filesystem
    sftp      SFTP filesystem
    davfs     WebDAV filesystem
    webdav    WebDAV
    webdavfs  WebDAV File System
    ceph      Ceph
    cephfs    Ceph Filesystem
    lustre    Lustre
    gfs       Global File System
    gfs2      Global File System version 2

An empty or whitespace-only type name, or any name that is neither a
documented local nor a documented network type, is refused with
:attr:`REASON_UNKNOWN_FILESYSTEM`.  Because the network set is checked
first, a documented network name always produces
:attr:`REASON_NETWORK_FILESYSTEM`, never an unknown reason.

Fixed refusal reasons (one per distinct problem, in this order when
several apply):

    invalid-input
        One of the inputs was not a string.  This is the only reason
        returned in that case, even if the other inputs are also wrong.
    unsupported-os
        The operating system name is neither macOS (Darwin) nor Linux.
    network-filesystem (repository)
        The repository filesystem type is network-backed or otherwise
        not local.
    network-filesystem (worktree)
        The planned worktree filesystem type is network-backed or
        otherwise not local.
    unknown-filesystem (repository)
        The repository filesystem type is unknown or missing.
    unknown-filesystem (worktree)
        The planned worktree filesystem type is unknown or missing.

Example::

    check_support('Darwin', 'apfs', 'apfs')
        -> []

    check_support('Linux', 'ext4', 'nfs4')
        -> ['network-filesystem (worktree)']

    check_support('Windows', 'cifs', '')
        -> ['unsupported-os', 'network-filesystem (repository)',
            'unknown-filesystem (worktree)']
"""

# Fixed refusal reason codes.
REASON_INVALID_INPUT = 'invalid-input'
REASON_UNSUPPORTED_OS = 'unsupported-os'
REASON_NETWORK_FILESYSTEM = 'network-filesystem'
REASON_UNKNOWN_FILESYSTEM = 'unknown-filesystem'

# Location labels used when more than one location is affected.
_LOCATION_REPOSITORY = 'repository'
_LOCATION_WORKTREE = 'worktree'

# Documented supported operating system names, compared case-insensitively.
# "Darwin" is the macOS name as reported by platform.system().
_SUPPORTED_OS_NAMES = frozenset(('darwin', 'linux'))

# Documented local filesystem type names, compared case-insensitively.
_LOCAL_FS_NAMES = frozenset((
    'apfs',
    'ext4',
    'ext3',
    'ext2',
    'xfs',
    'btrfs',
    'f2fs',
    'zfs',
    'overlayfs',
    'tmpfs',
    'ramfs',
))

# Documented network / otherwise not-local filesystem type names, compared
# case-insensitively.
_NETWORK_FS_NAMES = frozenset((
    'nfs',
    'nfs3',
    'nfs4',
    'cifs',
    'smb',
    'smbfs',
    'smb2',
    'smb3',
    '9p',
    '9p2000',
    '9p2000.lso',
    '9p2000.ll',
    'fuse.sshfs',
    'fuse.sshfs2',
    'fuse.smb2',
    'fuse.glusterfs',
    'glusterfs',
    'gluster',
    'sshfs',
    'sftp',
    'davfs',
    'webdav',
    'webdavfs',
    'ceph',
    'cephfs',
    'lustre',
    'gfs',
    'gfs2',
))


def _is_string(value):
    """Return True iff ``value`` is a string (not a bool)."""
    return isinstance(value, str) and not isinstance(value, bool)


def _to_plain_str(value):
    """Return a plain built-in ``str`` for ``value`` or ``None``.

    A ``str`` subclass may override methods such as ``strip`` or
    ``lower`` to raise; ``check_support`` must not invoke any method
    that a subclass could override.  Coercing with ``str(value)`` calls
    only the value itself (never a method on it) and yields a plain
    built-in string, whose ``strip`` and ``lower`` are the safe
    built-in implementations.  ``None`` is returned when coercion is
    impossible (the value is not a string, or ``str(value)`` raises).
    """
    if not _is_string(value):
        return None
    try:
        return str(value)
    except Exception:
        return None


def _reason_code(code, location):
    """Return the reason string for ``code`` applied to ``location``."""
    if location is None:
        return code
    return '{} ({})'.format(code, location)


def _fs_reason_for(name):
    """Return the refusal reason code for one filesystem type name.

    Returns ``None`` if the name names a documented local filesystem.
    A bool, a non-string, an empty/whitespace-only name, or an unknown
    name yields :data:`REASON_UNKNOWN_FILESYSTEM`.  A documented network
    name yields :data:`REASON_NETWORK_FILESYSTEM`.
    """
    if not _is_string(name):
        return REASON_UNKNOWN_FILESYSTEM
    lowered = name.strip().lower()
    if lowered in _LOCAL_FS_NAMES:
        return None
    if lowered in _NETWORK_FS_NAMES:
        return REASON_NETWORK_FILESYSTEM
    return REASON_UNKNOWN_FILESYSTEM


def check_support(os_name, repository_filesystem, worktree_filesystem):
    """Return the list of every refusal reason, or ``[]`` if supported.

    See the module docstring for the documented inputs, the fixed
    reasons, and the order in which they are returned.  This function is
    pure and never raises.
    """
    reasons = []

    # Coerce each string input to a plain built-in string without
    # invoking any method a str subclass could override.  If any input
    # is not a string, or coercion fails, return the single fixed
    # invalid-input reason and never raise.
    plain_os = _to_plain_str(os_name)
    plain_repo = _to_plain_str(repository_filesystem)
    plain_work = _to_plain_str(worktree_filesystem)
    if plain_os is None or plain_repo is None or plain_work is None:
        return [REASON_INVALID_INPUT]

    lowered_os = plain_os.strip().lower()
    if lowered_os not in _SUPPORTED_OS_NAMES:
        reasons.append(REASON_UNSUPPORTED_OS)

    repo_code = _fs_reason_for(plain_repo)
    if repo_code is not None:
        reasons.append(_reason_code(repo_code, _LOCATION_REPOSITORY))

    work_code = _fs_reason_for(plain_work)
    if work_code is not None:
        reasons.append(_reason_code(work_code, _LOCATION_WORKTREE))

    return reasons
