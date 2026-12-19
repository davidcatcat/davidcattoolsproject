"""Project code disclosure decisions, independent of dispatch authorization."""

from dataclasses import dataclass
from typing import Optional

from .project_trust_schema import PROJECT_PROVIDERS
from .reviewer_families import REVIEWER_FAMILIES
from .worker_dispatch import worker_key_for


_DEVELOPER_PROVIDERS = {
    worker: provider
    for provider in PROJECT_PROVIDERS
    if (worker := worker_key_for(provider)) is not None
}

# A Reviewer route is judged by the service that receives the project's code,
# not by the model family it authors (#2793). The agy-reviewer route runs the
# AGY service with a Claude-family model, so it needs agy on the list. The
# family mapping used to choose a cross-family Reviewer is left unchanged.
_REVIEWER_SERVICES = {**REVIEWER_FAMILIES, "agy-reviewer": "agy"}


@dataclass(frozen=True)
class ProviderDecision:
    allowed: bool
    code: Optional[str]


def project_provider_allowance(record, route_or_provider):
    """Decide from the original mapping checked by validate_project_trust."""
    if "data_class" not in record or "allowed_providers" not in record:
        return ProviderDecision(False, "PROJECT_PROVIDER_UNDECLARED")

    if type(route_or_provider) is str:
        provider = _REVIEWER_SERVICES.get(route_or_provider, route_or_provider)
        provider = _DEVELOPER_PROVIDERS.get(provider, provider)
        if provider in record["allowed_providers"]:
            return ProviderDecision(True, None)
    return ProviderDecision(False, "PROJECT_PROVIDER_NOT_ALLOWED")


def config_provider_allowance(config, route_or_provider):
    """Decide from a loaded project trust config as from its validated record.

    A config that carries no declaration, including a legacy config without
    the two fields, is undeclared.
    """
    data_class = getattr(config, "data_class", None)
    providers = getattr(config, "allowed_providers", None)
    if data_class is None or providers is None:
        return ProviderDecision(False, "PROJECT_PROVIDER_UNDECLARED")
    return project_provider_allowance(
        {"data_class": data_class, "allowed_providers": providers}, route_or_provider)
