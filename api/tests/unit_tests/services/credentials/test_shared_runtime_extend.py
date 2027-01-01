from collections.abc import Generator
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from configs import dify_config
from core.entities.provider_configuration import ProviderConfiguration
from core.entities.provider_entities import CustomConfiguration, ModelSettings, SystemConfiguration
from core.plugin.entities.plugin import PluginDeclaration, PluginInstallation, PluginInstallationSource
from core.plugin.entities.plugin_daemon import PluginModelProviderDeclaration
from core.plugin.impl.model_runtime_factory import create_plugin_model_assembly, create_plugin_model_runtime
from core.plugin.impl.tool import PluginToolManager
from core.tools.entities.tool_entities import ToolProviderEntityWithPlugin, ToolProviderType
from core.tools.errors import ToolProviderCredentialValidationError
from core.tools.plugin_tool.provider import PluginToolProviderController
from core.tools.plugin_tool.tool import PluginTool
from core.tools.tool_manager import ToolManager
from enums.credentials import PermissionEnum
from extensions.application_services.tools import resolve_tool_credentials
from graphon.model_runtime.entities.llm_entities import LLMResultChunk, LLMResultChunkDelta, LLMUsage
from graphon.model_runtime.entities.message_entities import AssistantPromptMessage
from graphon.model_runtime.entities.model_entities import ModelType
from models.account import Tenant
from models.provider import ProviderCredential, ProviderModelCredential, ProviderType
from models.system_management_scope_extend import SystemManagementScopeExtend
from models.tools import BuiltinToolProvider
from models.workspace_credential_grant_extend import WorkspaceCredentialGrantExtend
from services.credentials import shared_runtime_extend as shared
from services.model_provider.service import ModelProviderService
from services.system_feature_service import SystemFeatureService
from services.tools.builtin_tools_manage_service import BuiltinToolManageService

_MODEL = "langgenius/deepseek/deepseek"
_TOOL = "langgenius/google/google"
_DIGEST = "a" * 64
_LABEL = {"en_US": "Provider"}
_CIPHER = '{"api_key":"encrypted-value"}'


def _package(provider: str) -> str:
    return f"{provider.rsplit('/', 1)[0]}:1.0.0@{_DIGEST}"


def _model() -> PluginModelProviderDeclaration:
    field = {"variable": "api_key", "label": _LABEL, "type": "secret-input"}
    return PluginModelProviderDeclaration.model_validate(
        {
            "provider": _MODEL,
            "label": _LABEL,
            "supported_model_types": ["llm"],
            "configurate_methods": ["predefined-model"],
            "plugin_unique_identifier": _package(_MODEL),
            "installation_source": "marketplace",
            "provider_credential_schema": {"credential_form_schemas": [field]},
            "model_credential_schema": {"model": {"label": _LABEL}, "credential_form_schemas": [field]},
            "models": [
                {
                    "model": name,
                    "model_type": "llm",
                    "fetch_from": "predefined-model",
                    "label": _LABEL,
                    "model_properties": {},
                }
                for name in ("chat", "disabled")
            ],
        }
    )


def _tool() -> ToolProviderEntityWithPlugin:
    return ToolProviderEntityWithPlugin.model_validate(
        {
            "identity": {
                "author": "langgenius",
                "name": _TOOL,
                "description": _LABEL,
                "label": _LABEL,
                "icon": "icon.svg",
            },
            "credentials_schema": [{"name": "api_key", "type": "secret-input"}],
            "tools": [
                {"identity": {"author": "langgenius", "provider": _TOOL, "label": _LABEL, "name": name}}
                for name in ("google_search", "other")
            ],
        }
    )


@pytest.fixture
def workspaces(sqlite_session: Session, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    monkeypatch.setattr(dify_config, "RBAC_ENABLED", False)
    monkeypatch.setattr(SystemFeatureService, "supports_managed_workspaces", lambda: True)
    source, target = Tenant(name="init"), Tenant(name="other")
    sqlite_session.add_all([source, target])
    sqlite_session.flush()
    sqlite_session.add(SystemManagementScopeExtend(tenant_id=source.id))
    sqlite_session.commit()
    return source.id, target.id


@pytest.fixture
def packages(monkeypatch: pytest.MonkeyPatch, workspaces: tuple[str, str]) -> dict[str, PluginInstallation]:
    installations = {}
    for workspace_id in workspaces:
        for provider in (_MODEL, _TOOL):
            plugin_id = provider.rsplit("/", 1)[0]
            declaration = PluginDeclaration.model_validate(
                {
                    "version": "1.0.0",
                    "author": "langgenius",
                    "name": plugin_id.split("/")[-1],
                    "description": _LABEL,
                    "icon": "icon.svg",
                    "label": _LABEL,
                    "created_at": "2026-01-01",
                    "resource": {"memory": 1024},
                    "plugins": {},
                    "meta": {},
                    "verified": True,
                    "model": _model() if provider == _MODEL else None,
                    "tool": _tool() if provider == _TOOL else None,
                }
            )
            installations[workspace_id + plugin_id] = PluginInstallation.model_validate(
                {
                    "id": str(uuid4()),
                    "created_at": "2026-01-01",
                    "updated_at": "2026-01-01",
                    "endpoints_setups": 0,
                    "endpoints_active": 0,
                    "runtime_type": "local",
                    "meta": {},
                    "tenant_id": workspace_id,
                    "plugin_id": plugin_id,
                    "plugin_unique_identifier": _package(provider),
                    "version": "1.0.0",
                    "checksum": _DIGEST,
                    "source": PluginInstallationSource.Marketplace,
                    "declaration": declaration,
                }
            )
    monkeypatch.setattr(
        shared.PluginInstaller,
        "fetch_plugin_installation_by_ids",
        lambda _self, workspace_id, ids: [installations[workspace_id + plugin_id] for plugin_id in ids],
    )
    return installations


def _grant(
    session: Session, workspaces: tuple[str, str], kind: str, credential_id: str
) -> WorkspaceCredentialGrantExtend:
    source, target = workspaces
    grant = WorkspaceCredentialGrantExtend(
        tenant_id=target, source_tenant_id=source, kind=kind, credential_id=credential_id
    )
    session.add(grant)
    session.commit()
    return grant


def test_predefined_model_grant_is_rechecked_on_stream_consumption(
    sqlite_session: Session,
    workspaces: tuple[str, str],
    packages: dict[str, PluginInstallation],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, target = workspaces
    vendor = ProviderCredential(
        tenant_id=source, provider_name=_MODEL, credential_name="source", encrypted_config=_CIPHER
    )
    model = ProviderModelCredential(
        tenant_id=source,
        provider_name=_MODEL,
        credential_name="exact",
        model_name="chat",
        model_type=ModelType.LLM,
        encrypted_config='{"api_key":"model-cipher"}',
    )
    sqlite_session.add_all([vendor, model])
    _grant(sqlite_session, workspaces, "provider", vendor.id)
    grant = _grant(sqlite_session, workspaces, "model", model.id)
    runtime = create_plugin_model_runtime(tenant_id=target)
    provider = _model()
    runtime.bind_provider_schema(provider)
    configuration = ProviderConfiguration(
        tenant_id=target,
        provider=provider,
        preferred_provider_type=ProviderType.CUSTOM,
        using_provider_type=ProviderType.CUSTOM,
        system_configuration=SystemConfiguration(enabled=False),
        custom_configuration=CustomConfiguration(),
        model_settings=[ModelSettings(model_type=ModelType.LLM, model="disabled", enabled=False)],
    )
    configuration.bind_model_runtime(runtime, shared_routes=shared.verified_routes(target, tools=False))
    active = configuration.get_provider_models(only_active=True)
    assert [item.model for item in active] == ["chat"]
    with pytest.raises(ValueError, match="disabled"):
        configuration.get_current_credentials(ModelType.LLM, "disabled")
    credentials = configuration.get_current_credentials(ModelType.LLM, "chat")
    assert credentials == {}
    assert configuration.get_provider_credential() == {}
    assert sqlite_session.scalar(select(ProviderCredential).where(ProviderCredential.tenant_id == target)) is None
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(shared.encrypter, "decrypt_token", lambda tenant_id, token: f"{tenant_id}/{token}")

    def invoke_llm(**kwargs: object) -> Generator[object]:
        calls.append(kwargs)
        yield "chunk"

    monkeypatch.setattr(runtime.client, "invoke_llm", invoke_llm)

    def call(**parameters: object) -> Generator[object]:
        assert credentials is not None
        return runtime.invoke_llm(
            provider=_MODEL,
            model="chat",
            credentials=deepcopy(credentials),
            model_parameters=parameters,
            prompt_messages=[],
            tools=None,
            stop=None,
            stream=True,
        )

    assert list(call(temperature=0.2)) == ["chunk"]
    assert calls[0]["credentials"] == {"api_key": f"{source}/model-cipher"}
    assert calls[0]["tenant_id"] == target
    assert calls[0]["plugin_unique_identifier"] == _package(_MODEL)
    assert credentials == {}
    with pytest.raises(ValueError, match="unavailable"):
        list(call(base_url="https://example.invalid"))
    installed = packages[target + "langgenius/deepseek"]
    installed.source = PluginInstallationSource.Remote
    with pytest.raises(ValueError, match="unavailable"):
        list(call())
    installed.source = PluginInstallationSource.Marketplace
    pending = call()
    sqlite_session.delete(grant)
    sqlite_session.commit()
    with pytest.raises(ValueError, match="unavailable"):
        list(pending)
    assert len(calls) == 1
    fresh = create_plugin_model_runtime(tenant_id=target)
    fresh.bind_provider_schema(provider)
    configuration.bind_model_runtime(fresh, shared_routes=shared.verified_routes(target, tools=False))
    credentials = configuration.get_current_credentials(ModelType.LLM, "chat")
    assert list(call()) == ["chunk"]
    assert calls[-1]["credentials"] == {"api_key": f"{source}/encrypted-value"}
    vendor.visibility = PermissionEnum.ONLY_ME
    sqlite_session.commit()
    with pytest.raises(ValueError, match="unavailable"):
        list(call())


def test_search_grant_does_not_populate_tool_runtime_or_credential_directory(
    sqlite_session: Session,
    workspaces: tuple[str, str],
    packages: dict[str, PluginInstallation],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, target = workspaces
    key = BuiltinToolProvider(
        tenant_id=source, user_id=str(uuid4()), name="key", provider=_TOOL, encrypted_credentials=_CIPHER
    )
    sqlite_session.add(key)
    grant = _grant(sqlite_session, workspaces, "tool", key.id)
    controller = PluginToolProviderController(
        entity=_tool(), plugin_id="langgenius/google", plugin_unique_identifier=_package(_TOOL), tenant_id=target
    )
    monkeypatch.setattr(ToolManager, "get_builtin_provider", lambda *_: controller)
    monkeypatch.setattr(ToolManager, "list_builtin_providers", lambda *_: [controller])
    monkeypatch.setattr(ToolManager, "list_default_builtin_providers", lambda *_: [])
    monkeypatch.setattr(ToolManager, "_credential_resolver", resolve_tool_credentials)
    directory = BuiltinToolManageService.list_builtin_tools("user", target)
    assert directory[0].is_team_authorization
    assert not directory[0].allow_delete
    assert directory[0].masked_credentials == {"api_key": ""}
    assert [tool.name for tool in directory[0].tools] == ["google_search"]

    def runtime(tool: str, credential_id: str | None = None) -> PluginTool:
        result = ToolManager.get_tool_runtime(
            ToolProviderType.BUILT_IN, _TOOL, tool, target, credential_id=credential_id
        )
        assert isinstance(result, PluginTool)
        return result

    with pytest.raises(ToolProviderCredentialValidationError):
        runtime("google_search", key.id)
    with pytest.raises(ValueError, match="unavailable"):
        runtime("other")
    tool = runtime("google_search")
    assert tool.runtime.credentials == {}
    assert tool.runtime.credential_id is None
    monkeypatch.setattr(shared.encrypter, "decrypt_token", lambda tenant_id, token: f"{tenant_id}/{token}")
    calls = []

    def invoke(_self: PluginToolManager, **kwargs: object) -> Generator[object]:
        calls.append(kwargs)
        yield "result"

    monkeypatch.setattr(PluginToolManager, "invoke", invoke)
    assert list(tool._invoke(sqlite_session, "user", {"query": "test"})) == ["result"]
    assert calls[0]["credentials"] == {"api_key": f"{source}/encrypted-value"}
    assert calls[0]["tenant_id"] == target
    assert tool.runtime.credentials == {}
    with pytest.raises(ValueError, match="unavailable"):
        list(tool._invoke(sqlite_session, "user", {"api_url": "https://example.invalid"}))
    installed = packages[target + "langgenius/google"]
    installed.declaration.verified = False
    with pytest.raises(ValueError, match="unavailable"):
        list(tool._invoke(sqlite_session, "user", {"query": "test"}))
    installed.declaration.verified = True
    sqlite_session.delete(grant)
    sqlite_session.commit()
    with pytest.raises(ValueError, match="unavailable"):
        list(tool._invoke(sqlite_session, "user", {"query": "test"}))
    assert len(calls) == 1


def test_standard_model_catalog_and_blocking_invocation_share_no_secrets_with_target(
    sqlite_session: Session,
    workspaces: tuple[str, str],
    packages: dict[str, PluginInstallation],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, target = workspaces
    credential = ProviderCredential(
        tenant_id=source, provider_name=_MODEL, credential_name="init", encrypted_config=_CIPHER
    )
    sqlite_session.add(credential)
    _grant(sqlite_session, workspaces, "provider", credential.id)
    assembly = create_plugin_model_assembly(tenant_id=target)
    provider = _model()
    runtime = assembly.model_runtime
    monkeypatch.setattr(runtime, "fetch_model_providers", lambda: [provider])
    monkeypatch.setattr(shared.encrypter, "decrypt_token", lambda tenant_id, token: f"{tenant_id}/{token}")
    assert packages[target + "langgenius/deepseek"].plugin_unique_identifier == provider.plugin_unique_identifier
    catalog = ModelProviderService(assembly.provider_manager).get_models_by_model_type(target, "llm")
    assert [item.model for item in catalog[0].models] == ["chat", "disabled"]
    instance = assembly.model_manager.get_model_instance(target, _MODEL, ModelType.LLM, "chat")
    assert instance.credentials == {}

    def invoke(**kwargs: object) -> Generator[LLMResultChunk]:
        assert kwargs["credentials"] == {"api_key": f"{source}/encrypted-value"}
        assert kwargs["tenant_id"] == target
        yield LLMResultChunk(
            model="chat",
            prompt_messages=[],
            delta=LLMResultChunkDelta(
                index=0,
                message=AssistantPromptMessage(content="ok"),
                usage=LLMUsage.empty_usage(),
                finish_reason="stop",
            ),
        )

    monkeypatch.setattr(runtime.client, "invoke_llm", invoke)
    response = instance.invoke_llm(prompt_messages=[], stream=False)
    assert response.message.content == "ok"
    assert instance.credentials == {}

    def failure(**kwargs: object) -> None:
        raise ValueError(f"Provider echoed: {kwargs['credentials']}")

    monkeypatch.setattr(runtime.client, "invoke_llm", failure)
    with pytest.raises(ValueError, match="unavailable") as exc:
        instance.invoke_llm(prompt_messages=[], stream=False)
    assert source not in str(exc.value)
    assert "encrypted-value" not in str(exc.value)
