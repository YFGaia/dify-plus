from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from flask import Flask
from pydantic import ValidationError
from sqlalchemy import event, select
from sqlalchemy.orm import Session
from werkzeug.exceptions import Forbidden, NotFound, UnprocessableEntity

from controllers.console import managed_workspace_budget_extend as controller
from controllers.console import managed_workspace_credentials_extend as credentials
from controllers.console import managed_workspace_resources_extend as resources
from controllers.console import system_manage_extend, wraps
from controllers.console.workspace.error import (
    WorkspaceBudgetConflictError,
    WorkspaceCredentialConflictError,
    WorkspacePluginPolicyConflictError,
)
from enums import DeploymentEdition
from enums.credentials import CredentialType, PermissionEnum
from extensions.ext_application_services import ApplicationServices
from graphon.model_runtime.entities.model_entities import ModelType
from models.account import (
    Account,
    Tenant,
    TenantAccountJoin,
    TenantAccountRole,
    TenantPluginDebugPermission,
    TenantPluginInstallPermission,
    TenantStatus,
)
from models.account_money_extend import AccountMoneyExtend
from models.api_token_money_extend import ApiTokenMoneyExtend
from models.billing_receipt_extend import BillingReceiptExtend
from models.enums import ApiTokenType, InvokeFrom
from models.model import ApiToken, OperationLog
from models.provider import ProviderCredential, ProviderModelCredential
from models.system_management_scope_extend import SystemManagementScopeExtend
from models.tools import BuiltinToolProvider
from models.workspace_credential_grant_extend import WorkspaceCredentialGrantExtend
from repositories.billing_receipt_repository_extend import record_charge
from repositories.workspace import budget_extend
from repositories.workspace.credential_grants_extend import list_shared_credentials, resolve_shared_credential
from services.errors.base import NoPermissionError
from services.plugin.plugin_permission_service import PluginPermissionService
from services.workspace.budget_extend import BillingMonth
from services.workspace.credential_grants_extend import WorkspaceCredentialGrantKind
from tests.helpers.unit.model_factories import make_app, make_upload_file


@pytest.fixture
def scope(
    sqlite_session: Session,
    application_service_graph: ApplicationServices,
    monkeypatch: pytest.MonkeyPatch,
    config_overrides: Callable[..., None],
) -> tuple[Account, Tenant, Tenant]:
    config_overrides(
        DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY, LOGIN_DISABLED=True, RBAC_ENABLED=False, LOG_TZ="Asia/Shanghai"
    )
    actor = Account(name="Manager", email="manager@example.test", initialized_at=datetime(2026, 1, 1))
    initial, team = Tenant(name="Initial"), Tenant(name="Team")
    team.custom_config_dict = {"remove_webapp_brand": True}
    sqlite_session.add_all(
        [
            actor,
            initial,
            team,
            SystemManagementScopeExtend(tenant_id=initial.id),
            TenantAccountJoin(tenant_id=initial.id, account_id=actor.id, current=True, role=TenantAccountRole.ADMIN),
        ]
    )
    sqlite_session.commit()
    monkeypatch.setattr(wraps, "_is_setup_completed", lambda: True)
    monkeypatch.setattr(wraps, "current_account_with_tenant", lambda: (actor, initial.id))
    monkeypatch.setattr(system_manage_extend, "current_user", actor)
    monkeypatch.setattr(system_manage_extend.db, "session", lambda: sqlite_session)
    monkeypatch.setattr(controller, "current_account_with_tenant", lambda: (actor, initial.id))
    monkeypatch.setattr(controller, "application_services", lambda: application_service_graph)
    monkeypatch.setattr(credentials, "current_account_with_tenant", lambda: (actor, initial.id))
    monkeypatch.setattr(credentials, "application_services", lambda: application_service_graph)
    monkeypatch.setattr(budget_extend, "utc_now", lambda: datetime(2026, 12, 31, 16, 0, tzinfo=UTC))
    monkeypatch.setattr(resources, "current_account_with_tenant", lambda: (actor, initial.id))
    monkeypatch.setattr(resources, "application_services", lambda: application_service_graph)
    return actor, initial, team


def _read(app: Flask, team: Tenant, query: str = "") -> dict[str, object]:
    with app.test_request_context(query_string=query):
        response = controller.ManagedWorkspaceBudgetExtend().get(UUID(team.id))
        assert response.cache_control.no_store
        return response.get_json()


def _put(app: Flask, team: Tenant, limit: object, expected: str | None = None) -> None:
    with app.test_request_context(method="PUT", json={"monthly_limit_usd": limit, "expected_limit_usd": expected}):
        assert controller.ManagedWorkspaceBudgetExtend().put(UUID(team.id)) == ({"result": "success"}, 200)


def _receipt(
    tenant: str | None,
    app_id: str,
    price: str,
    *,
    when: datetime = datetime(2026, 12, 31, 16),
    user: str | None = None,
    key: str | None = None,
    kind: str = "message",
) -> BillingReceiptExtend:
    receipt = BillingReceiptExtend(
        charge_key=f"{kind}:{uuid4()}",
        payer_account_id=user,
        price_usd=Decimal(price),
        tenant_id=tenant,
        app_id=app_id,
        app_token_id=key,
    )
    receipt.created_at = when
    return receipt


def test_budget_uses_settled_workspace_cost_not_personal_or_key_totals(
    app: Flask,
    scope: tuple[Account, Tenant, Tenant],
    sqlite_session: Session,
    application_service_graph: ApplicationServices,
) -> None:
    actor, other, team = scope
    budget = application_service_graph.workspaces.budget
    app_id = str(uuid4())
    sqlite_session.add_all(
        [
            make_app(tenant_id=team.id, app_id=app_id),
            _receipt(team.id, app_id, "0.2000001", user=actor.id),
            _receipt(team.id, app_id, "0.3000000", key=str(uuid4())),
            _receipt(team.id, app_id, "0.5"),
            _receipt(team.id, app_id, "0", kind="audio-unpriced"),
            _receipt(team.id, app_id, "0"),
            _receipt(other.id, app_id, "0", kind="audio-unpriced"),
            _receipt(other.id, app_id, "0"),
            _receipt(team.id, app_id, "70", when=datetime(2026, 12, 31, 15, 59, 59)),
            _receipt(team.id, app_id, "90", when=datetime(2027, 1, 31, 16)),
            _receipt(other.id, app_id, "99", user=actor.id),
            _receipt(None, app_id, "42", user=actor.id),
        ]
    )
    sqlite_session.commit()
    assert not budget.limit_reached(team.id)
    _put(app, team, "1.0000001")
    assert budget.limit_reached(team.id)
    assert not budget.limit_reached(other.id)
    report = _read(app, team)
    assert report["month"] == "2027-01"
    assert report["used_usd"] == "1.0000001"
    assert report["remaining_usd"] == "0.0000000"
    assert report["personal_usage_usd"] == "0.2000001"
    assert report["key_usage_usd"] == "0.3000000"
    assert report["charge_count"] == 3
    assert report["unpriced_audio_count"] == 1
    assert report["unpriced_model_count"] == 1
    assert report["apps"] == [{"app_id": app_id, "app_name": "Test App", "used_usd": "1.0000001", "charge_count": 3}]
    previous = _read(app, team, "month=2026-12")
    assert previous["used_usd"] == "70.0000000"
    assert previous["unpriced_audio_count"] == 0
    assert previous["unpriced_model_count"] == 0
    assert previous["monthly_limit_usd"] is None
    sqlite_session.add(_receipt(team.id, app_id, "0.01"))
    sqlite_session.commit()
    assert _read(app, team)["remaining_usd"] == "-0.0100000"
    _put(app, team, None, "1.0000001")
    assert not budget.limit_reached(team.id)
    assert _read(app, team)["used_usd"] == "1.0100001"


def test_top_ten_does_not_truncate_space_totals_or_leak_foreign_app_name(
    app: Flask, scope: tuple[Account, Tenant, Tenant], sqlite_session: Session
) -> None:
    _, other, team = scope
    foreign = str(uuid4())
    sqlite_session.add(make_app(tenant_id=other.id, app_id=foreign, name="Private"))
    sqlite_session.add(_receipt(team.id, foreign, "10"))
    sqlite_session.add_all([_receipt(team.id, str(uuid4()), "1") for _ in range(11)])
    sqlite_session.commit()
    report = _read(app, team)
    assert report["charge_count"] == 12
    assert report["used_usd"] == "21.0000000"
    rows = report["apps"]
    assert isinstance(rows, list)
    assert len(rows) == 10
    assert rows[0]["app_name"] is None


def test_zero_stale_edits_role_loss_and_archive(
    app: Flask,
    scope: tuple[Account, Tenant, Tenant],
    sqlite_session: Session,
    application_service_graph: ApplicationServices,
) -> None:
    actor, _, team = scope
    for invalid in ("-1", "1e5", "1000000000", "0.00000001", True, 0, "NaN", ""):
        with pytest.raises(UnprocessableEntity):
            _put(app, team, invalid)
    _put(app, team, "0")
    assert application_service_graph.workspaces.budget.limit_reached(team.id)
    _put(app, team, "0", "0")
    with pytest.raises(WorkspaceBudgetConflictError):
        _put(app, team, "10")
    sqlite_session.refresh(team)
    assert team.custom_config_dict["remove_webapp_brand"] is True
    assert team.custom_config_dict["dify_plus_monthly_limit_usd"] == "0"
    audit = sqlite_session.scalars(select(OperationLog)).one()
    assert audit.content == {"previous_limit_usd": None, "monthly_limit_usd": "0"}
    assert (audit.action, audit.account_id, audit.tenant_id) == ("managed_workspace.update_budget", actor.id, team.id)
    with pytest.raises(NotFound):
        _read(app, Tenant(name="Missing"))
    team.status = TenantStatus.ARCHIVE
    sqlite_session.commit()
    with pytest.raises(WorkspaceBudgetConflictError):
        _put(app, team, "1", "0")
    membership = sqlite_session.scalars(select(TenantAccountJoin)).one()
    membership.role = TenantAccountRole.NORMAL
    sqlite_session.commit()
    with pytest.raises(Forbidden):
        _read(app, team)
    with pytest.raises(NoPermissionError):
        application_service_graph.workspaces.budget.update(
            actor_id=actor.id, workspace_id=team.id, expected=Decimal(0), limit=None
        )


def test_audit_failure_rolls_back_budget(app: Flask, scope: tuple[Account, Tenant, Tenant]) -> None:
    _, _, team = scope

    def fail(*_args: object) -> None:
        raise RuntimeError("failed audit")

    event.listen(OperationLog, "before_insert", fail)
    try:
        with pytest.raises(RuntimeError, match="failed audit"):
            _put(app, team, "10")
    finally:
        event.remove(OperationLog, "before_insert", fail)
    assert _read(app, team)["monthly_limit_usd"] is None


def test_calendar_month_uses_local_dst_and_rejects_invalid_dates() -> None:
    period = BillingMonth.resolve("2026-03", now=datetime(2026, 4, 2, tzinfo=UTC), timezone="America/New_York")
    assert period.start == datetime(2026, 3, 1, 5)
    assert period.end == datetime(2026, 4, 1, 4)
    for month in ("0000-01", "2026-13", "2026-1", "9999-12"):
        with pytest.raises(ValidationError):
            controller.WorkspaceBudgetQuery.model_validate({"month": month})


def _directory(app: Flask, team: Tenant) -> credentials.WorkspaceGrantDirectoryResponse:
    with app.test_request_context():
        response = credentials.ManagedWorkspaceCredentialGrantsExtend().get(UUID(team.id))
        assert response.cache_control.no_store
        assert b"fixture-secret" not in response.data
        assert b"encrypted_" not in response.data
        return credentials.WorkspaceGrantDirectoryResponse.model_validate(response.get_json())


def _grant(app: Flask, team: Tenant, kind: str, source_id: str) -> None:
    with app.test_request_context(method="POST", json={"kind": kind, "credential_id": source_id}):
        assert credentials.ManagedWorkspaceCredentialGrantsExtend().post(UUID(team.id)) == ({"result": "success"}, 200)


def _revoke(app: Flask, team: Tenant, grant_id: str) -> None:
    with app.test_request_context(method="DELETE"):
        result = credentials.ManagedWorkspaceCredentialGrantExtend().delete(UUID(team.id), UUID(grant_id))
        assert result == ({"result": "success"}, 200)


def _provider(tenant: Tenant, name: str) -> ProviderCredential:
    return ProviderCredential(
        tenant_id=tenant.id,
        provider_name="langgenius/openai/openai",
        credential_name=name,
        encrypted_config="fixture-secret",
    )


def test_grants_only_expose_supported_team_credentials_from_initial_workspace(
    app: Flask, scope: tuple[Account, Tenant, Tenant], sqlite_session: Session
) -> None:
    actor, initial, team = scope
    private = _provider(initial, "private")
    private.visibility = PermissionEnum.ONLY_ME
    unofficial = _provider(initial, "unsupported")
    unofficial.provider_name = "thirdparty/openai/openai"
    foreign = _provider(team, "foreign")

    def tool(name: str) -> BuiltinToolProvider:
        return BuiltinToolProvider(
            tenant_id=initial.id,
            user_id=actor.id,
            provider="langgenius/google/google",
            name=name,
            encrypted_credentials="fixture-secret",
        )

    shared, oauth, expired, restricted, unsupported = map(tool, ("shared", "oauth", "expired", "private", "other"))
    oauth.credential_type = CredentialType.OAUTH2
    expired.expires_at = 1
    restricted.visibility = PermissionEnum.ONLY_ME
    unsupported.provider = "langgenius/other/other"

    def model(kind: ModelType) -> ProviderModelCredential:
        return ProviderModelCredential(
            tenant_id=initial.id,
            provider_name="langgenius/openai/openai",
            model_type=kind,
            model_name="example",
            credential_name="model",
            encrypted_config="fixture-secret",
        )

    llm, tts = model(ModelType.LLM), model(ModelType.TTS)
    excluded = [
        ("provider", private),
        ("provider", unofficial),
        ("provider", foreign),
        ("model", tts),
        ("tool", oauth),
        ("tool", expired),
        ("tool", restricted),
        ("tool", unsupported),
    ]
    sqlite_session.add_all([shared, llm, *(row for _, row in excluded)])
    sqlite_session.commit()
    directory = _directory(app, team)
    assert directory.source_workspace_id == initial.id
    assert directory.workspace_id == team.id
    assert directory.can_grant
    assert {(item.kind, item.credential_id) for item in directory.credentials} == {
        ("tool", shared.id),
        ("model", llm.id),
    }
    for kind, row in excluded:
        with pytest.raises(WorkspaceCredentialConflictError):
            _grant(app, team, kind, row.id)
    with pytest.raises(Forbidden):
        _directory(app, initial)
    with pytest.raises(Forbidden):
        _grant(app, initial, "model", llm.id)
    assert sqlite_session.scalar(select(OperationLog)) is None
    _grant(app, team, "model", llm.id)
    _grant(app, team, "tool", shared.id)
    refs = list_shared_credentials(workspace_id=team.id)
    assert {item.credential_id for item in refs} == {shared.id, llm.id}
    assert "fixture-secret" not in repr(refs)
    shared.visibility = PermissionEnum.ONLY_ME
    sqlite_session.commit()
    assert [item.credential_id for item in list_shared_credentials(workspace_id=team.id)] == [llm.id]


def test_credential_grant_and_revoke_are_scoped_redacted_and_audited(
    app: Flask, scope: tuple[Account, Tenant, Tenant], sqlite_session: Session
) -> None:
    actor, initial, team = scope
    other = Tenant(name="Other")
    primary, alternate = _provider(initial, "Primary"), _provider(initial, "Alternate")
    sqlite_session.add_all([other, primary, alternate])
    sqlite_session.commit()
    source_id = primary.id
    _grant(app, team, "provider", source_id)
    choices = {item.credential_id: item for item in _directory(app, team).credentials}
    grant_id = choices[source_id].grant_id
    assert grant_id
    assert not choices[alternate.id].available
    resolved = resolve_shared_credential(workspace_id=team.id, kind="provider", provider=primary.provider_name)
    assert resolved is not None
    assert resolved.credential_id == source_id
    assert not list_shared_credentials(workspace_id=other.id)
    for identifier in (source_id, alternate.id):
        with pytest.raises(WorkspaceCredentialConflictError):
            _grant(app, team, "provider", identifier)
    with pytest.raises(WorkspaceCredentialConflictError):
        _revoke(app, other, grant_id)
    sqlite_session.delete(primary)
    sqlite_session.commit()
    assert not list_shared_credentials(workspace_id=team.id)
    stale = next(item for item in _directory(app, team).credentials if item.grant_id == grant_id)
    assert not stale.available
    assert (stale.provider, stale.name, stale.model) == ("", "", None)
    _revoke(app, team, grant_id)
    assert sqlite_session.scalar(select(WorkspaceCredentialGrantExtend)) is None
    logs = sqlite_session.scalars(select(OperationLog)).all()
    assert sorted(row.action for row in logs) == [
        "managed_workspace.grant_credential",
        "managed_workspace.revoke_credential",
    ]
    for log in logs:
        assert (log.tenant_id, log.account_id) == (team.id, actor.id)
        assert log.content == {
            "grant_id": grant_id,
            "kind": "provider",
            "source_workspace_id": initial.id,
            "credential_id": source_id,
        }
    _grant(app, team, "provider", alternate.id)
    with pytest.raises(WorkspaceCredentialConflictError):
        _revoke(app, team, grant_id)
    assert [item.credential_id for item in list_shared_credentials(workspace_id=team.id)] == [alternate.id]


def test_grants_follow_rbac_archive_and_live_admin_membership(
    app: Flask,
    scope: tuple[Account, Tenant, Tenant],
    sqlite_session: Session,
    config_overrides: Callable[..., None],
    application_service_graph: ApplicationServices,
) -> None:
    actor, initial, team = scope
    source = _provider(initial, "Primary")
    sqlite_session.add(source)
    sqlite_session.commit()
    _grant(app, team, "provider", source.id)
    grant_id = _directory(app, team).credentials[0].grant_id
    assert grant_id
    config_overrides(RBAC_ENABLED=True)
    assert not _directory(app, team).can_grant
    assert not list_shared_credentials(workspace_id=team.id)
    with pytest.raises(Forbidden):
        _grant(app, team, "provider", source.id)
    config_overrides(RBAC_ENABLED=False)
    team.status = TenantStatus.ARCHIVE
    sqlite_session.commit()
    assert not _directory(app, team).can_grant
    assert not list_shared_credentials(workspace_id=team.id)
    _revoke(app, team, grant_id)
    with pytest.raises(WorkspaceCredentialConflictError):
        _grant(app, team, "provider", source.id)
    team.status = TenantStatus.NORMAL
    sqlite_session.scalars(select(TenantAccountJoin)).one().role = TenantAccountRole.NORMAL
    sqlite_session.commit()
    with pytest.raises(Forbidden):
        _directory(app, team)
    with pytest.raises(NoPermissionError):
        application_service_graph.workspaces.credential_grants.grant(
            actor_id=actor.id, workspace_id=team.id, kind=WorkspaceCredentialGrantKind.PROVIDER, credential_id=source.id
        )


def test_resource_counts_and_native_plugin_policy(
    app: Flask, scope: tuple[Account, Tenant, Tenant], sqlite_session: Session, config_overrides: Callable[..., None]
) -> None:
    actor, other, team = scope
    for workspace in (other, team):
        sqlite_session.add_all(
            [
                make_upload_file(tenant_id=workspace.id, size=35, created_by=actor.id),
                ProviderCredential(
                    tenant_id=workspace.id,
                    provider_name="private",
                    credential_name="private",
                    encrypted_config="private",
                ),
                BuiltinToolProvider(
                    tenant_id=workspace.id,
                    user_id=actor.id,
                    provider="private",
                    name="private",
                    encrypted_credentials="private",
                ),
            ]
        )
    sqlite_session.commit()
    endpoint = resources.ManagedWorkspaceResourcesExtend()

    def read() -> dict[str, object]:
        with app.test_request_context():
            response = endpoint.get(UUID(team.id))
            assert response.cache_control.no_store
            return response.get_json()

    def save(expected: str, value: str) -> None:
        with app.test_request_context(
            method="PUT", json={"install_permission": value, "expected_install_permission": expected}
        ):
            assert endpoint.put(UUID(team.id)) == ({"result": "success"}, 200)

    assert read() == {
        "workspace_id": team.id,
        "install_permission": "admins",
        "plugin_allowlist": None,
        "can_edit": True,
        "file_count": 1,
        "file_bytes": 35,
        "provider_credentials": 1,
        "model_credentials": 0,
        "tool_credentials": 1,
    }
    save("admins", "noone")
    save("noone", "noone")
    permission = PluginPermissionService.get_effective_permissions(team.id, session=sqlite_session)
    assert permission.install == TenantPluginInstallPermission.NOBODY
    assert permission.debug == TenantPluginDebugPermission.EVERYONE
    assert PluginPermissionService.get_permission(other.id, session=sqlite_session) is None
    with pytest.raises(WorkspacePluginPolicyConflictError):
        save("admins", "everyone")
    audit = sqlite_session.scalars(select(OperationLog)).one()
    assert audit.action == "managed_workspace.update_plugin_installation"
    assert audit.content == {"previous_install_permission": "admins", "install_permission": "noone"}
    config_overrides(RBAC_ENABLED=True)
    assert not read()["can_edit"]
    with pytest.raises(Forbidden):
        save("noone", "everyone")
    config_overrides(RBAC_ENABLED=False)
    team.status = TenantStatus.ARCHIVE
    sqlite_session.commit()
    assert not read()["can_edit"]
    with pytest.raises(WorkspacePluginPolicyConflictError):
        save("noone", "everyone")
    config_overrides(DEPLOYMENT_EDITION=DeploymentEdition.CLOUD)
    with pytest.raises(Forbidden):
        read()


def test_workspace_plugin_allowlist_compare_and_set(
    app: Flask, scope: tuple[Account, Tenant, Tenant], sqlite_session: Session
) -> None:
    actor, initial, team = scope
    endpoint = resources.ManagedWorkspaceResourcesExtend()
    payload = {"expected_install_permission": "admins", "install_permission": "admins"}

    def save(**changes: object) -> None:
        with app.test_request_context(method="PUT", json={**payload, **changes}):
            assert endpoint.put(UUID(team.id)) == ({"result": "success"}, 200)

    def read(workspace: Tenant) -> list[str] | None:
        with app.test_request_context():
            return endpoint.get(UUID(workspace.id)).get_json()["plugin_allowlist"]

    selected = ["acme/chat", "langgenius/openai"]
    save(expected_plugin_allowlist=None, plugin_allowlist=["langgenius/openai", " acme/chat "])
    assert read(team) == selected
    assert read(initial) is None
    save(expected_plugin_allowlist=selected, plugin_allowlist=selected)
    save()
    assert read(team) == selected
    with pytest.raises(WorkspacePluginPolicyConflictError):
        save(expected_plugin_allowlist=None, plugin_allowlist=[], install_permission="everyone")
    assert PluginPermissionService.get_permission(team.id, session=sqlite_session) is None
    audit = sqlite_session.scalars(select(OperationLog)).one()
    assert audit.account_id == actor.id
    assert audit.tenant_id == team.id
    assert audit.content["previous_plugin_allowlist"] is None
    assert audit.content["plugin_allowlist"] == "acme/chat,langgenius/openai"
    save(expected_plugin_allowlist=selected, plugin_allowlist=[])
    assert read(team) == []
    save(expected_plugin_allowlist=[], plugin_allowlist=None)
    assert read(team) is None
    sqlite_session.refresh(team)
    assert team.custom_config_dict["remove_webapp_brand"] is True


@pytest.mark.parametrize(
    "changes",
    [
        {"plugin_allowlist": []},
        {"expected_plugin_allowlist": None},
        {"plugin_allowlist": ["a/b", " a/b "], "expected_plugin_allowlist": None},
        {"plugin_allowlist": ["a/*"], "expected_plugin_allowlist": None},
        {"plugin_allowlist": ["a/b:1.0.0"], "expected_plugin_allowlist": None},
        {"plugin_allowlist": ["a/b/c"], "expected_plugin_allowlist": None},
        {"plugin_allowlist": ["a/" + "b" * 254], "expected_plugin_allowlist": None},
        {"plugin_allowlist": [f"a/b{i}" for i in range(501)], "expected_plugin_allowlist": None},
    ],
)
def test_invalid_plugin_allowlist_is_rejected(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        resources.WorkspaceResourcesPayload.model_validate(
            {"expected_install_permission": "admins", "install_permission": "admins", **changes}
        )


def test_settled_receipts_feed_live_budget_once(
    app: Flask,
    scope: tuple[Account, Tenant, Tenant],
    sqlite_session: Session,
    application_service_graph: ApplicationServices,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actor, other, team = scope
    app_id = str(uuid4())
    key = ApiToken(type=ApiTokenType.APP, app_id=app_id, tenant_id=team.id, token="fixture")
    key_usage = ApiTokenMoneyExtend()
    key_usage.app_token_id = key.id
    sqlite_session.add_all(
        [
            make_app(tenant_id=team.id, app_id=app_id),
            key,
            key_usage,
        ]
    )
    sqlite_session.commit()
    monkeypatch.setattr(budget_extend, "utc_now", lambda: datetime.now(UTC))
    _put(app, team, "2.50")
    for index, (source, account_id, key_id) in enumerate(
        [
            (InvokeFrom.SERVICE_API, actor.id, key.id),
            (InvokeFrom.WEB_APP, actor.id, None),
            (InvokeFrom.WEB_APP, None, None),
        ]
    ):
        for _ in range(2):
            record_charge(
                sqlite_session,
                charge_key=f"message:{index}",
                record_id=None,
                app_id=app_id,
                invoke_from=source,
                payer_account_id=account_id,
                price_usd=Decimal(1),
                workspace_billing=True,
                initial_quota=Decimal(10),
                admitted_key_id=key_id,
            )
            sqlite_session.commit()
        assert application_service_graph.workspaces.budget.limit_reached(team.id) == (index == 2)
    report = _read(app, team)
    assert report["used_usd"] == "3.0000000"
    assert report["remaining_usd"] == "-0.5000000"
    assert report["personal_usage_usd"] == report["key_usage_usd"] == "1.0000000"
    assert sqlite_session.scalars(select(AccountMoneyExtend.used_quota)).one() == 1
    assert sqlite_session.scalars(select(ApiTokenMoneyExtend.month_used_quota)).one() == 1
    assert _read(app, other)["charge_count"] == 0
