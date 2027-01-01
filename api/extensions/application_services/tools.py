"""Compose provider-scoped tool credential resolution for workflow execution."""

from collections.abc import Mapping

from configs import dify_config
from core.db.session_factory import get_session_maker
from core.plugin.entities.plugin_daemon import CredentialType
from core.tools.builtin_tool.provider import BuiltinToolProviderController
from core.tools.errors import ToolProviderCredentialValidationError
from core.tools.plugin_tool.provider import PluginToolProviderController
from extensions.ext_redis import redis_client
from models.provider_ids import ToolProviderID
from repositories.credentials.query_repository import CredentialQueryRepository
from services.credentials.redis_refresh_lock import RedisCredentialRefreshLock
from services.credentials.shared_runtime_extend import SharedRoute, search_route, verified_routes
from services.credentials.tool_runtime import ToolCredentialNotFoundError, ToolCredentialService
from services.credentials.tool_runtime_adapters import ProviderToolCredentialRuntime


def resolve_tool_credentials(
    *, controller: BuiltinToolProviderController, provider_id: str, workspace_id: str, credential_id: str | None
) -> tuple[Mapping[str, object], CredentialType, str] | SharedRoute:
    """Prefer local credentials. Only a missing default can select a use-only search grant."""
    if isinstance(controller, PluginToolProviderController):
        provider = ToolProviderID(provider_id)
        providers = (
            (str(provider), provider.provider_name)
            if str(ToolProviderID(provider.provider_name)) == str(provider)
            else (str(provider),)
        )
    else:
        providers = (provider_id,)
    runtime = ProviderToolCredentialRuntime(
        controller=controller, provider_id=provider_id, console_api_url=dify_config.CONSOLE_API_URL
    )
    service = ToolCredentialService(
        credentials=CredentialQueryRepository(session_factory=get_session_maker()),
        runtime=runtime,
        refresh_lock=RedisCredentialRefreshLock(client=redis_client),
        providers=providers,
    )
    try:
        return runtime.resolve(service=service, workspace_id=workspace_id, credential_id=credential_id)
    except ToolProviderCredentialValidationError as exc:
        if (
            credential_id is None
            and isinstance(exc.__cause__, ToolCredentialNotFoundError)
            and isinstance(controller, PluginToolProviderController)
            and controller.tenant_id == workspace_id
            and controller.entity.identity.name == str(ToolProviderID(provider_id))
        ):
            routes = verified_routes(workspace_id, tools=True)
            for tool in controller.entity.tools:
                if not tool.has_runtime_parameters and (
                    route := search_route(routes, provider_id, controller.plugin_unique_identifier, tool.identity.name)
                ):
                    return route
        raise
