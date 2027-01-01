"""Use the installed gateway even when other tests import a checkout first."""

from importlib import import_module, metadata, util
from pathlib import Path
import sys

from llmtool.developer_routes import gw_agent


_DIST = 'api-agent-gateway'
_INSTALL = 'Install the gateway release from tools/llmtool/requirements-ci.txt'
try:
    _release = metadata.distribution(_DIST)
except metadata.PackageNotFoundError as exc:
    raise ImportError(_INSTALL) from exc

GATEWAY_ROOT = Path(_release.locate_file('')).resolve()
GATEWAY_PACKAGE = GATEWAY_ROOT / _DIST.replace('-', '_')
if (_release.version != gw_agent.GATEWAY_VERSION or
        gw_agent.installed_gateway_stale(str(GATEWAY_ROOT))):
    raise ImportError(_INSTALL)

# Keep the release's relative imports separate from any cached checkout modules.
_spec = util.spec_from_file_location('_released_gateway', GATEWAY_PACKAGE / '__init__.py')
_package = util.module_from_spec(_spec)
sys.modules[_spec.name] = _package
_spec.loader.exec_module(_package)
adapters = import_module('.adapters', _spec.name)
audit = import_module('.audit', _spec.name)
contract = import_module('.contract', _spec.name)
