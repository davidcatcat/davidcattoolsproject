"""Pure decision logic for selecting source-checkout vs installed-artifact mode.

Decides only from explicit installation metadata. A missing Git directory
alone never selects installed-artifact mode, and missing or contradictory
metadata fails closed with a distinct ``LLMTOOL_ARTIFACT_*`` error code.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
import re
from typing import Optional

from .errors import LLMToolError


ARTIFACT_METADATA_MISSING = 'LLMTOOL_ARTIFACT_METADATA_MISSING'
ARTIFACT_METADATA_INVALID = 'LLMTOOL_ARTIFACT_METADATA_INVALID'
ARTIFACT_METADATA_CONFLICT = 'LLMTOOL_ARTIFACT_METADATA_CONFLICT'
ARTIFACT_VERSION_MISMATCH = 'LLMTOOL_ARTIFACT_VERSION_MISMATCH'
ARTIFACT_DIGEST_MISMATCH = 'LLMTOOL_ARTIFACT_DIGEST_MISMATCH'

ARTIFACT_ERROR_CODES = frozenset((
    ARTIFACT_METADATA_MISSING,
    ARTIFACT_METADATA_INVALID,
    ARTIFACT_METADATA_CONFLICT,
    ARTIFACT_VERSION_MISMATCH,
    ARTIFACT_DIGEST_MISMATCH,
))

_SHA256_HEX = re.compile(r'[0-9a-f]{64}\Z')
_GIT_SHA_HEX = re.compile(r'[0-9a-f]{40}\Z')

_SOURCE_ONLY_FIELDS = frozenset(('checkout_root', 'git_head'))
_INSTALLED_REQUIRED_FIELDS = frozenset(('package_name', 'package_version', 'artifact_digest'))
_INSTALLED_OPTIONAL_FIELDS = frozenset(('install_origin',))
_INSTALLED_ONLY_FIELDS = _INSTALLED_REQUIRED_FIELDS | _INSTALLED_OPTIONAL_FIELDS
_BASE_FIELDS = frozenset(('schema_version', 'mode'))
_SOURCE_ALLOWED_FIELDS = _BASE_FIELDS | _SOURCE_ONLY_FIELDS
_INSTALLED_ALLOWED_FIELDS = _BASE_FIELDS | _INSTALLED_ONLY_FIELDS


class InstallMode(str, Enum):
    """Supported execution modes for llmtool."""

    SOURCE = 'source'
    INSTALLED = 'installed'


@dataclass(frozen=True)
class InstallDecision:
    """Validated installation-mode decision."""

    mode: InstallMode
    package_name: Optional[str] = None
    package_version: Optional[str] = None
    artifact_digest: Optional[str] = None
    install_origin: Optional[str] = None


def _refuse(code: str, detail: str) -> None:
    error = LLMToolError(f'{code}: {detail}')
    error.completion_code = code
    raise error


def _require_non_empty_str(value: object, field_name: str, missing_code: str) -> str:
    if value is None:
        _refuse(missing_code, f'missing {field_name}')
    if type(value) is not str or not value or value != value.strip():
        _refuse(ARTIFACT_METADATA_INVALID, f'invalid {field_name}')
    return value


def _validate_source_metadata(metadata: Mapping) -> InstallDecision:
    keys = set(metadata)
    conflict_keys = keys & _INSTALLED_ONLY_FIELDS
    if conflict_keys:
        _refuse(
            ARTIFACT_METADATA_CONFLICT,
            f'source mode cannot carry installed fields: {", ".join(sorted(conflict_keys))}',
        )
    unknown_keys = keys - _SOURCE_ALLOWED_FIELDS
    if unknown_keys:
        _refuse(
            ARTIFACT_METADATA_INVALID,
            f'unknown source metadata fields: {", ".join(sorted(unknown_keys))}',
        )
    if 'checkout_root' in metadata:
        _require_non_empty_str(
            metadata['checkout_root'], 'checkout_root', ARTIFACT_METADATA_INVALID
        )
    if 'git_head' in metadata:
        git_head = metadata['git_head']
        if type(git_head) is not str or _GIT_SHA_HEX.fullmatch(git_head) is None:
            _refuse(ARTIFACT_METADATA_INVALID, 'invalid git_head')
    return InstallDecision(mode=InstallMode.SOURCE)


def _validate_installed_metadata(
    metadata: Mapping,
    *,
    has_git_dir: Optional[bool],
    expected_version: Optional[str],
    expected_digest: Optional[str],
) -> InstallDecision:
    if has_git_dir is True:
        _refuse(
            ARTIFACT_METADATA_CONFLICT,
            'installed mode cannot coexist with a git directory',
        )
    keys = set(metadata)
    conflict_keys = keys & _SOURCE_ONLY_FIELDS
    if conflict_keys:
        _refuse(
            ARTIFACT_METADATA_CONFLICT,
            f'installed mode cannot carry source fields: {", ".join(sorted(conflict_keys))}',
        )
    missing_keys = _INSTALLED_REQUIRED_FIELDS - keys
    if missing_keys:
        _refuse(
            ARTIFACT_METADATA_MISSING,
            f'missing installed fields: {", ".join(sorted(missing_keys))}',
        )
    unknown_keys = keys - _INSTALLED_ALLOWED_FIELDS
    if unknown_keys:
        _refuse(
            ARTIFACT_METADATA_INVALID,
            f'unknown installed metadata fields: {", ".join(sorted(unknown_keys))}',
        )

    package_name = _require_non_empty_str(
        metadata['package_name'], 'package_name', ARTIFACT_METADATA_MISSING
    )
    package_version = _require_non_empty_str(
        metadata['package_version'], 'package_version', ARTIFACT_METADATA_MISSING
    )
    artifact_digest = metadata['artifact_digest']
    if artifact_digest is None:
        _refuse(ARTIFACT_METADATA_MISSING, 'missing artifact_digest')
    if type(artifact_digest) is not str or _SHA256_HEX.fullmatch(artifact_digest) is None:
        _refuse(ARTIFACT_METADATA_INVALID, 'invalid artifact_digest')

    install_origin: Optional[str] = None
    if 'install_origin' in metadata:
        install_origin = _require_non_empty_str(
            metadata['install_origin'], 'install_origin', ARTIFACT_METADATA_INVALID
        )

    if expected_version is not None:
        if type(expected_version) is not str or not expected_version or expected_version != expected_version.strip():
            _refuse(ARTIFACT_METADATA_INVALID, 'invalid expected_version')
        if package_version != expected_version:
            _refuse(
                ARTIFACT_VERSION_MISMATCH,
                f'expected version {expected_version}, got {package_version}',
            )

    if expected_digest is not None:
        if type(expected_digest) is not str or _SHA256_HEX.fullmatch(expected_digest) is None:
            _refuse(ARTIFACT_METADATA_INVALID, 'invalid expected_digest')
        if artifact_digest != expected_digest:
            _refuse(
                ARTIFACT_DIGEST_MISMATCH,
                'artifact_digest does not match expected_digest',
            )

    return InstallDecision(
        mode=InstallMode.INSTALLED,
        package_name=package_name,
        package_version=package_version,
        artifact_digest=artifact_digest,
        install_origin=install_origin,
    )


def decide_install_mode(
    metadata: Optional[Mapping],
    *,
    has_git_dir: Optional[bool] = None,
    expected_version: Optional[str] = None,
    expected_digest: Optional[str] = None,
) -> InstallDecision:
    """Decide between source checkout and installed artifact from explicit metadata.

    This function performs no I/O. A missing Git directory (``has_git_dir=False``)
    never selects ``InstallMode.INSTALLED`` by itself. Missing, malformed, or
    contradictory metadata raises ``LLMToolError`` with a distinct
    ``LLMTOOL_ARTIFACT_*`` ``completion_code``.
    """
    if has_git_dir is not None and type(has_git_dir) is not bool:
        _refuse(ARTIFACT_METADATA_INVALID, 'has_git_dir must be a bool or None')

    if metadata is None:
        _refuse(ARTIFACT_METADATA_MISSING, 'installation metadata is missing')
    if not isinstance(metadata, Mapping):
        _refuse(ARTIFACT_METADATA_INVALID, 'installation metadata must be a mapping')
    if not metadata:
        _refuse(ARTIFACT_METADATA_MISSING, 'installation metadata is empty')
    if any(type(key) is not str for key in metadata):
        _refuse(ARTIFACT_METADATA_INVALID, 'installation metadata keys must be strings')

    if 'schema_version' not in metadata:
        _refuse(ARTIFACT_METADATA_MISSING, 'missing schema_version')
    schema_version = metadata['schema_version']
    if type(schema_version) is not int or schema_version != 1:
        _refuse(ARTIFACT_METADATA_INVALID, 'unsupported schema_version')

    if 'mode' not in metadata:
        _refuse(ARTIFACT_METADATA_MISSING, 'missing mode')
    mode_value = metadata['mode']
    if mode_value == InstallMode.SOURCE.value:
        return _validate_source_metadata(metadata)
    if mode_value == InstallMode.INSTALLED.value:
        return _validate_installed_metadata(
            metadata,
            has_git_dir=has_git_dir,
            expected_version=expected_version,
            expected_digest=expected_digest,
        )
    _refuse(ARTIFACT_METADATA_INVALID, 'unrecognized install mode')
