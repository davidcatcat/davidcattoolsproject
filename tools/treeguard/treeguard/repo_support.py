"""Repository support check for Phase 1 worktree/checkout (issue #2787 G1).

Before ``git worktree add`` or any checkout, a repository is refused
when it has a partial-clone/promisor configuration, any ``filter.*``
driver configured, or ``filter=`` attributes on the paths being
checked out, or submodules.  Phase 1 supports none of these.

This module is pure: it performs no Git, file, process, network or
environment access, it never raises, no reason embeds any input
value, and it imports nothing from the other TreeGuard modules.

Input facts (plain data)::

    config
        A list of two-tuples ``(key, value)`` -- the repository's
        configuration, one entry per key/value pair, both strings.
    attributes
        A list of three-tuples ``(path, attribute, value)`` -- the
        attribute answers for the paths to be checked out, all
        strings.  A value of the empty string, ``'unset'`` or
        ``'unspecified'`` (each case-insensitive, surrounding
        whitespace ignored) means the attribute is unspecified or
        unset.
    submodule_present
        ``True`` or ``False`` -- whether a submodule file is present.

Result of ``evaluate(config, attributes, submodule_present)``:
a list of reason codes, each code at most once, in this fixed
documented order::

    1. ``partial-clone``
       A partial-clone or promisor configuration: the presence of a
       config key ``remote.<name>.promisor``,
       ``remote.<name>.partialclone`` or
       ``remote.<name>.partialclonefilter`` for any non-empty
       ``<name>`` (the remote name may itself contain dots, e.g.
       ``remote.team.origin.promisor``), or the key
       ``extensions.partialclone`` (the key's value is irrelevant).
    2. ``filter-driver``
       A filter driver configured: the presence of a config key under
       the ``filter`` section, e.g. ``filter.lfs.process``.
    3. ``filter-attribute``
       A ``filter`` attribute set (i.e. not unspecified or unset) on
       one of the paths to be checked out.
    4. ``submodules``
       A submodule file is present.

An empty list means the repository facts are *supported*.  Any input
of the wrong type yields the single fixed reason ``invalid-input``
and never raises: ``config`` must be a list or tuple of two-part
items whose parts are both strings; ``attributes`` must be a list or
tuple of three-part items whose parts are all strings;
``submodule_present`` must be exactly ``bool`` (``0`` and ``1`` are
rejected).
"""

REASON_PARTIAL_CLONE = 'partial-clone'
REASON_FILTER_DRIVER = 'filter-driver'
REASON_FILTER_ATTRIBUTE = 'filter-attribute'
REASON_SUBMODULES = 'submodules'
REASON_INVALID_INPUT = 'invalid-input'

#: The reason codes in their fixed documented order.
REASONS_IN_ORDER = (
    REASON_PARTIAL_CLONE,
    REASON_FILTER_DRIVER,
    REASON_FILTER_ATTRIBUTE,
    REASON_SUBMODULES,
)

_PARTIAL_CLONE_SUFFIXES = frozenset(('promisor', 'partialclone',
                                     'partialclonefilter'))

#: The extensions key Git sets to mark a partial clone.
_EXTENSIONS_PARTIALCLONE_KEY = 'extensions.partialclone'


def _is_string(part):
    return isinstance(part, str)


def _is_key_value_pair(item):
    return (isinstance(item, (list, tuple)) and len(item) == 2 and
            _is_string(item[0]) and _is_string(item[1]))


def _is_path_attribute_value_triple(item):
    return (isinstance(item, (list, tuple)) and len(item) == 3 and
            all(_is_string(part) for part in item))


def _is_valid_sequence(value):
    return isinstance(value, (list, tuple))


def _valid_config(config):
    return _is_valid_sequence(config) and all(
        _is_key_value_pair(item) for item in config)


def _valid_attributes(attributes):
    return _is_valid_sequence(attributes) and all(
        _is_path_attribute_value_triple(item) for item in attributes)


def _is_partial_clone_key(key):
    if key == _EXTENSIONS_PARTIALCLONE_KEY:
        return True
    # A remote name may contain dots (e.g. the section
    # ``remote.team.origin``), so match on the ``remote.`` prefix and
    # the final variable name rather than on a fixed number of parts.
    prefix = 'remote.'
    return (key.startswith(prefix) and
            key[len(prefix):] and
            key.rsplit('.', 1)[-1] in _PARTIAL_CLONE_SUFFIXES)


def _is_filter_driver_key(key):
    return key.startswith('filter.')


def _is_filter_attribute_set(_path, attribute, value):
    if attribute.strip().lower() != 'filter':
        return False
    return value.strip().lower() not in ('', 'unset', 'unspecified')


def evaluate(config, attributes, submodule_present):
    """Return the refusal reasons for the given repository facts.

    Returns ``[]`` when the facts are supported; otherwise returns
    every code of :data:`REASONS_IN_ORDER` that applies, in that
    order.  Any input of the wrong type returns the single fixed
    reason ``[REASON_INVALID_INPUT]``.  Never raises.
    """
    if (not _valid_config(config) or
            not _valid_attributes(attributes) or
            type(submodule_present) is not bool):
        return [REASON_INVALID_INPUT]
    reasons = []
    if any(_is_partial_clone_key(key) for key, _value in config):
        reasons.append(REASON_PARTIAL_CLONE)
    if any(_is_filter_driver_key(key) for key, _value in config):
        reasons.append(REASON_FILTER_DRIVER)
    if any(_is_filter_attribute_set(path, attribute, value)
           for path, attribute, value in attributes):
        reasons.append(REASON_FILTER_ATTRIBUTE)
    if submodule_present:
        reasons.append(REASON_SUBMODULES)
    return reasons
