"""Say which copy of llmtool runs, and build the Developer cards of a package.

The skill ledger names the source of a run's role cards (#2793): a commit in a
source checkout, or the version and digest of the verified package in an
installed copy. This module alone decides which of the two applies. Every
answer comes from the package on disk at the time of the call; nothing is
remembered and nothing about the package is taken from a caller. It reads no
Git, no GitHub, no trust file and no environment variable, so
LLMTOOL_ALLOW_STALE_SOURCE never lets a doubtful package through.

Refusals are LLMToolError with a fixed ``completion_code``; a card that cannot
be built is a skill_manifest.SkillManifestError.
"""

from dataclasses import dataclass
import re

from . import installed_package, skill_ledger, skill_manifest
from .errors import LLMToolError

CARD_PACKAGE_UNVERIFIED = 'CARD_PACKAGE_UNVERIFIED'
_ARTIFACT_CODE = re.compile(r'LLMTOOL_ARTIFACT_[A-Z0-9_]{1,64}')


@dataclass(frozen=True)
class CardPackage:
    """The version and manifest digest of the verified package that runs."""

    version: str
    digest: str


def _refuse(code):
    error = LLMToolError(code)
    error.completion_code = code
    raise error


def _verified():
    """Return (installed package, CardPackage), or None for a source checkout."""
    try:
        installed = installed_package.installed_package()
    except Exception as exc:
        code = getattr(exc, 'completion_code', None)
        if type(code) is not str or _ARTIFACT_CODE.fullmatch(code) is None:
            code = CARD_PACKAGE_UNVERIFIED
    else:
        if installed is None:
            return None
        version = getattr(installed, 'version', None)
        digest = getattr(installed, 'manifest_digest', None)
        # The ledger must be able to read back what it writes, so its own
        # reader decides whether the two values are well formed.
        if skill_ledger.is_package_identity(version, digest):
            return installed, CardPackage(version, digest)
        code = CARD_PACKAGE_UNVERIFIED
    _refuse(code)


def running_source():
    """Return the CardPackage that runs, or None for a source checkout.

    Every listed file of the package is checked on each call. A package in
    doubt refuses with its LLMTOOL_ARTIFACT_* code, and one that gives no well
    formed version and digest with CARD_PACKAGE_UNVERIFIED.
    """
    verified = _verified()
    return None if verified is None else verified[1]


def build_package_cards(package, route):
    """Build one Developer route's cards from the package that runs.

    ``package`` is an answer of running_source(). The package on disk is
    checked again here and must still be that one: another package refuses
    with CARD_PACKAGE_CHANGED and a source checkout with CARD_SOURCE_CHANGED.
    Each card is read once, against its entry in that package's manifest. The
    result has the shape of skill_manifest.build_role_cards(), with
    ``package_version`` and ``package_digest`` in place of ``commit``; card
    paths and ``cards_sha256`` are the ones build_packaged_cards() gives.
    """
    verified = _verified()
    if verified is None:
        _refuse(skill_ledger.CARD_SOURCE_CHANGED)
    installed, current = verified
    if current != package:
        _refuse(skill_ledger.CARD_PACKAGE_CHANGED)
    built = skill_manifest.build_packaged_cards(
        'developer', route,
        {'name': installed.name, 'version': current.version,
         'manifest_sha256': current.digest},
        lambda path, limit: installed_package.read_packed_file(installed, path, limit))
    identity = built.pop('package')
    built.update(package_version=identity['version'],
                 package_digest=identity['manifest_sha256'])
    return built


__all__ = ['CARD_PACKAGE_UNVERIFIED', 'CardPackage', 'build_package_cards',
           'running_source']
