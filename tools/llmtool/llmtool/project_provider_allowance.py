"""Project code disclosure decisions, independent of dispatch authorization."""

from dataclasses import dataclass

from .project_trust_schema import PROJECT_PROVIDERS
from .reviewer_families import REVIEWER_FAMILIES
from .worker_dispatch import worker_key_for


_DEVELOPER_PROVIDERS = {
    worker: provider
    for provider in PROJECT_PROVIDERS
    if (worker := worker_key_for(provider)) is not None
}


@dataclass(frozen=True)
class ProviderDecision:
    allowed: bool
    code: str | None


def project_provider_allowance(record, route_or_provider):
    """Decide from the original mapping checked by validate_project_trust."""
    if "data_class" not in record or "allowed_providers" not in record:
        return ProviderDecision(False, "PROJECT_PROVIDER_UNDECLARED")

    if type(route_or_provider) is str:
        provider = REVIEWER_FAMILIES.get(route_or_provider, route_or_provider)
        provider = _DEVELOPER_PROVIDERS.get(provider, provider)
        if provider in record["allowed_providers"]:
            return ProviderDecision(True, None)
    return ProviderDecision(False, "PROJECT_PROVIDER_NOT_ALLOWED")
