"""Use an initialization-workspace grant only at a verified plugin dispatch boundary.

Catalogs, runtime caches, callbacks and editable operations see no credential material. Every
dispatch rechecks the grant and both installations before reading the original source row.
"""

import json
import re
from collections import Counter
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from core.db.session_factory import get_session_maker
from core.entities import PluginCredentialType
from core.entities.provider_entities import ProviderConfigType
from core.helper import encrypter
from core.helper.credential_utils import runtime_check_credential_policy_compliance
from core.plugin.entities.plugin import PluginInstallation, PluginInstallationSource
from core.plugin.impl.plugin import PluginInstaller
from graphon.model_runtime.entities.model_entities import AIModelEntity, FetchFrom, ModelType
from graphon.model_runtime.entities.provider_entities import FormType
from models.provider_ids import ModelProviderID, ToolProviderID
from repositories.credentials.query_repository import CredentialQueryRepository
from repositories.workspace.credential_grants_extend import (
    list_shared_credentials,
    resolve_shared_credential,
    supported_shared_provider,
)
from services.workspace.credential_grants_extend import SharedCredential
from services.workspace.credential_grants_extend import WorkspaceCredentialGrantKind as GrantKind

# Restrict the use surface to fixed-purpose search operations. Generic HTTP, custom tools,
# dynamic parameters and arbitrary provider options must never receive a shared credential.
_SEARCH_TOOLS = {
    "langgenius/google/google": {"google_search"},
    "langgenius/tavily/tavily": {"tavily_search", "tavily-search"},
}
_SEARCH_PARAMETERS = {
    "query",
    "country",
    "language",
    "location",
    "num",
    "num_results",
    "start",
    "search_depth",
    "topic",
    "max_results",
    "include_answer",
    "include_raw_content",
    "include_images",
    "include_image_descriptions",
    "include_domains",
    "exclude_domains",
    "days",
    "time_range",
    "auto_parameters",
    "chunks_per_source",
}
_LLM_PARAMETERS = {
    "temperature",
    "max_tokens",
    "max_completion_tokens",
    "top_p",
    "top_k",
    "frequency_penalty",
    "presence_penalty",
    "repetition_penalty",
    "seed",
    "response_format",
    "json_schema",
    "enable_thinking",
    "thinking_budget",
    "reasoning_effort",
    "enable_search",
    "verbosity",
    "stop",
    "n",
}
_MODEL_TYPES = {ModelType.LLM, ModelType.TEXT_EMBEDDING, ModelType.RERANK}
_UNAVAILABLE = "Shared credential is unavailable for this operation."


@dataclass(frozen=True, slots=True)
class SharedRoute:
    """A non-secret reference scoped to one selected workspace and exact package."""

    workspace_id: str
    grant: SharedCredential
    provider: str
    identifier: str


class SharedModelCredentials(dict[str, Any]):  # noqa: FURB189 - Graphon's native credential interface requires dict.
    """An empty mapping for native credential consumers. Serialization strips the in-process binding."""

    def __init__(self, route: SharedRoute, model_type: ModelType, model: str) -> None:
        super().__init__()
        self.route = route
        self.model_type = model_type
        self.model = model


def _installations(workspace_id: str, plugin_ids: set[str]) -> dict[str, PluginInstallation]:
    """Only a signed Marketplace installation with an unambiguous version and digest can receive a key."""
    try:
        installed = PluginInstaller().fetch_plugin_installation_by_ids(workspace_id, sorted(plugin_ids))
    except Exception:
        # Fail closed without disabling unrelated local credentials on metadata outages.
        return {}
    counts = Counter(item.plugin_id for item in installed)
    return {
        item.plugin_id: item
        for item in installed
        if item.tenant_id == workspace_id
        and item.plugin_id in plugin_ids
        and item.source == PluginInstallationSource.Marketplace
        and item.declaration.verified
        and re.fullmatch(r"[0-9a-f]{64}", item.checksum)
        and item.plugin_unique_identifier == f"{item.plugin_id}:{item.version}@{item.checksum}"
        and counts[item.plugin_id] == 1
    }


def verified_routes(workspace_id: str, *, tools: bool) -> tuple[SharedRoute, ...]:
    """Batch discovery for one target. Missing or invalid installations never enable a shared route."""
    grants = list_shared_credentials(workspace_id=workspace_id)
    candidates = []
    for grant in grants:
        if (grant.kind == GrantKind.TOOL) == tools and supported_shared_provider(grant.kind, grant.provider):
            provider = ToolProviderID(grant.provider) if tools else ModelProviderID(grant.provider)
            candidates.append((grant, provider))
    if not candidates:
        return ()
    sources = {grant.source_workspace_id for grant, _ in candidates}
    if len(sources) != 1 or workspace_id in sources:
        return ()
    plugin_ids = {provider.plugin_id for _, provider in candidates}
    source = _installations(sources.pop(), plugin_ids)
    target = _installations(workspace_id, plugin_ids)
    return tuple(
        SharedRoute(workspace_id, grant, str(provider), source[provider.plugin_id].plugin_unique_identifier)
        for grant, provider in candidates
        if provider.plugin_id in source
        and provider.plugin_id in target
        and source[provider.plugin_id].plugin_unique_identifier == target[provider.plugin_id].plugin_unique_identifier
    )


def model_routes(
    routes: Sequence[SharedRoute], provider: str, identifier: str, models: Sequence[AIModelEntity]
) -> dict[tuple[ModelType, str], SharedRoute]:
    """Match predefined models only. Exact-model grants precede provider grants, ambiguous matches fail closed."""
    matches = [route for route in routes if route.provider == provider and route.identifier == identifier]
    result = {}
    if matches:
        defaults = [route for route in matches if route.grant.kind == GrantKind.PROVIDER]
        for model in models:
            exact = [
                route
                for route in matches
                if route.grant.kind == GrantKind.MODEL
                and route.grant.model_type == model.model_type
                and route.grant.model == model.model
            ]
            selected = exact or defaults
            if (
                model.fetch_from == FetchFrom.PREDEFINED_MODEL
                and model.model_type in _MODEL_TYPES
                and len(selected) == 1
            ):
                result[(model.model_type, model.model)] = selected[0]
    return result


def search_route(routes: Sequence[SharedRoute], provider: str, identifier: str, tool_name: str) -> SharedRoute | None:
    """Only the explicitly permitted tool on the selected package can use the grant."""
    canonical = str(ToolProviderID(provider))
    matches = [
        route
        for route in routes
        if route.provider == canonical
        and route.identifier == identifier
        and route.grant.kind == GrantKind.TOOL
        and tool_name in _SEARCH_TOOLS.get(canonical, set())
    ]
    return matches[0] if len(matches) == 1 else None


def _resolve(route: SharedRoute) -> dict[str, Any]:
    """Revalidate both installations, permission and source state. Decrypt only with the source workspace key."""
    grant = route.grant
    plugin_id = route.provider.rsplit("/", 1)[0]
    source = _installations(grant.source_workspace_id, {plugin_id}).get(plugin_id)
    target = _installations(route.workspace_id, {plugin_id}).get(plugin_id)
    if (
        source is None
        or target is None
        or not (source.plugin_unique_identifier == route.identifier == target.plugin_unique_identifier)
    ):
        raise ValueError(_UNAVAILABLE)
    if (
        resolve_shared_credential(
            workspace_id=route.workspace_id,
            kind=grant.kind,
            provider=grant.provider,
            model_type=grant.model_type,
            model=grant.model,
            credential_id=grant.credential_id,
        )
        != grant
    ):
        raise ValueError(_UNAVAILABLE)
    is_tool = grant.kind == GrantKind.TOOL
    runtime_check_credential_policy_compliance(
        credential_id=grant.credential_id,
        provider=route.provider,
        credential_type=PluginCredentialType.TOOL if is_tool else PluginCredentialType.MODEL,
        check_existence=False,
    )
    if is_tool:
        tool = source.declaration.tool
        if tool is None or tool.identity.name not in (route.provider, route.provider.rsplit("/", 1)[1]):
            raise ValueError(_UNAVAILABLE)
        secret_fields = [
            field.name for field in tool.credentials_schema if field.type == ProviderConfigType.SECRET_INPUT
        ]
    else:
        model = source.declaration.model
        if model is None or model.provider not in (route.provider, route.provider.rsplit("/", 1)[1]):
            raise ValueError(_UNAVAILABLE)
        schema = model.model_credential_schema if grant.kind == GrantKind.MODEL else model.provider_credential_schema
        if not schema:
            raise ValueError(_UNAVAILABLE)
        secret_fields = [
            field.variable for field in schema.credential_form_schemas if field.type == FormType.SECRET_INPUT
        ]
    material = CredentialQueryRepository(session_factory=get_session_maker()).get_shared_material(grant)
    credentials = json.loads(material) if material else None
    if not isinstance(credentials, dict) or not any(credentials.get(field) for field in secret_fields):
        raise ValueError(_UNAVAILABLE)
    for field in secret_fields:
        if credentials.get(field):
            credentials[field] = encrypter.decrypt_token(tenant_id=grant.source_workspace_id, token=credentials[field])
    return credentials


def invoke_model[**P, R](model_type: ModelType, invoke: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs) -> R:
    """Preserve native calls. Shared calls admit only the bound inference operation, never endpoint overrides."""
    credentials = kwargs.get("credentials")
    if not isinstance(credentials, SharedModelCredentials):
        return invoke(*args, **kwargs)
    route = credentials.route
    parameters = kwargs.get("model_parameters") or {}
    if (
        credentials
        or credentials.model_type != model_type
        or credentials.model != kwargs.get("model")
        or route.workspace_id != kwargs.get("tenant_id")
        or route.identifier != kwargs.get("plugin_unique_identifier")
        or route.provider != f"{kwargs.get('plugin_id')}/{kwargs.get('provider')}"
        or not isinstance(parameters, dict)
        or not parameters.keys() <= _LLM_PARAMETERS
    ):
        raise ValueError(_UNAVAILABLE)

    def dispatch() -> R:
        kwargs["credentials"] = _resolve(route)
        return invoke(*args, **kwargs)

    if model_type == ModelType.LLM:
        # Do not let a caller append endpoint options after validation but before first consumption.
        kwargs["model_parameters"] = dict(parameters)

        def stream() -> Generator[Any]:
            # LLM clients are lazy. Recheck authorization on first iteration, including after queueing.
            try:
                yield from cast(Generator[Any], dispatch())
            except Exception:
                raise ValueError(_UNAVAILABLE) from None

        return cast(R, stream())
    try:
        return dispatch()
    except Exception:
        raise ValueError(_UNAVAILABLE) from None


def invoke_search[T](
    route: SharedRoute,
    workspace_id: str,
    identifier: str,
    provider: str,
    tool_name: str,
    parameters: Mapping[str, object],
    invoke: Callable[[dict[str, Any]], Generator[T]],
) -> Generator[T]:
    """Keep source secrets out of the tool runtime, parameter discovery, callbacks and plugin errors."""
    if (
        workspace_id != route.workspace_id
        or search_route((route,), provider, identifier, tool_name) is None
        or not parameters.keys() <= _SEARCH_PARAMETERS
    ):
        raise ValueError(_UNAVAILABLE)
    try:
        yield from invoke(_resolve(route))
    except Exception:
        raise ValueError(_UNAVAILABLE) from None
