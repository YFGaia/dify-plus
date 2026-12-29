"""API key admission, delegation, error and response contracts."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import cast
from unittest.mock import Mock
from uuid import UUID

import pytest
from flask import Flask
from flask_restx import Api
from sqlalchemy import event, select
from sqlalchemy.orm import Session, sessionmaker

from controllers.console import apikey, flask_admission, wraps
from controllers.console.agent import roster
from controllers.console.datasets import datasets
from core.rbac import RBACPermission
from enums import DeploymentEdition
from extensions.application_services.app import build_app_api_key_service
from extensions.application_services.datasets import build_dataset_dependencies
from extensions.application_services.knowledge import build_dataset_api_key_service
from extensions.ext_application_services import ApplicationServices
from libs.login import AccountWithTenant
from machinery.context import RequestContext
from models.account import Account, AccountStatus, Tenant, TenantAccountJoin, TenantAccountRole
from models.api_token_money_extend import ApiTokenMessageJoinsExtend, ApiTokenMoneyExtend
from models.dataset import Dataset
from models.enums import ApiTokenType
from models.model import ApiToken, App, AppMode, DatasetApiTokenBinding
from repositories.workspace.workspace_repository import WorkspaceRepository
from services.api_token_service import ApiTokenCache
from services.app.api_key_service import AppApiKeyNotReadyError, AppApiKeyQuota
from services.auth.api_key_contracts import (
    ApiKeyLimitExceededError,
    ApiKeyNotFoundError,
    ApiKeyRecord,
    ApiKeyResourceNotFoundError,
)

RESOURCE_ID = UUID("00000000-0000-0000-0000-000000000001")
KEY_ID = UUID("00000000-0000-0000-0000-000000000002")


@dataclass
class RecordingKeys:
    calls: list[tuple[str, RequestContext, str, str, str | None]] = field(default_factory=list)
    error: Exception | None = None

    def _record(
        self,
        operation: str,
        context: RequestContext,
        kind: str,
        resource_id: str,
        key_id: str | None = None,
    ) -> ApiKeyRecord:
        self.calls.append((operation, context, kind, resource_id, key_id))
        if self.error:
            raise self.error
        return ApiKeyRecord(
            id=str(KEY_ID),
            type="dataset" if kind == "dataset" else "app",
            token="app-secret-token",
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
            dataset_ids=(resource_id,) if kind == "dataset" else (),
        )

    def list_keys(self, context: RequestContext, app_id: str) -> tuple[ApiKeyRecord, ...]:
        return (self._record("list", context, "app", app_id),)

    def create_key(self, context: RequestContext, app_id: str, *, quota: AppApiKeyQuota) -> ApiKeyRecord:
        assert quota == AppApiKeyQuota(description="默认", day_limit_quota=-1, month_limit_quota=-1)
        return self._record("create", context, "app", app_id)

    def update_key(self, context: RequestContext, app_id: str, key_id: str, quota: AppApiKeyQuota) -> ApiKeyRecord:
        assert quota == AppApiKeyQuota()
        return self._record("update", context, "app", app_id, key_id)

    def delete_key(self, context: RequestContext, app_id: str, key_id: str) -> None:
        self._record("delete", context, "app", app_id, key_id)

    def list_agent_keys(self, context: RequestContext, agent_id: str) -> tuple[ApiKeyRecord, ...]:
        return (self._record("list", context, "agent", agent_id),)

    def create_agent_key(self, context: RequestContext, agent_id: str) -> ApiKeyRecord:
        return self._record("create", context, "agent", agent_id)

    def delete_agent_key(self, context: RequestContext, agent_id: str, key_id: str) -> None:
        self._record("delete", context, "agent", agent_id, key_id)


@dataclass
class RecordingDatasetKeys:
    recorder: RecordingKeys

    def list_keys(self, context: RequestContext, dataset_id: str) -> tuple[ApiKeyRecord, ...]:
        return (self.recorder._record("list", context, "dataset", dataset_id),)

    def create_key(self, context: RequestContext, dataset_id: str) -> ApiKeyRecord:
        return self.recorder._record("create", context, "dataset", dataset_id)

    def delete_key(self, context: RequestContext, dataset_id: str, key_id: str) -> None:
        self.recorder._record("delete", context, "dataset", dataset_id, key_id)

    def list_workspace_keys(self, context: RequestContext) -> tuple[ApiKeyRecord, ...]:
        return (self.recorder._record("list", context, "dataset", "workspace"),)

    def create_workspace_key(
        self, context: RequestContext, _dataset_ids: tuple[str, ...], *, knowledge_space_ids: tuple[str, ...] = ()
    ) -> ApiKeyRecord:
        return replace(
            self.recorder._record("create", context, "dataset", "workspace"), knowledge_space_ids=knowledge_space_ids
        )

    def delete_workspace_key(self, context: RequestContext, key_id: str) -> None:
        self.recorder._record("delete", context, "dataset", "workspace", key_id)


@dataclass
class ApiKeyTestServices:
    app_api_keys: RecordingKeys
    dataset_api_keys: RecordingDatasetKeys


type KeysApp = tuple[Flask, RecordingKeys, Account]


@pytest.fixture
def keys_app(monkeypatch: pytest.MonkeyPatch, config_overrides: Callable[..., None]) -> KeysApp:
    config_overrides(DEPLOYMENT_EDITION=DeploymentEdition.CLOUD, LOGIN_DISABLED=True, RBAC_ENABLED=False)
    account = Account(name="Owner", email="owner@example.com", status=AccountStatus.ACTIVE)
    account.id = "actor"
    account.role = TenantAccountRole.OWNER

    def current_account() -> AccountWithTenant:
        return AccountWithTenant(account, "workspace")

    monkeypatch.setattr(flask_admission, "current_account_with_tenant", current_account)
    monkeypatch.setattr(wraps, "current_account_with_tenant", current_account)
    monkeypatch.setattr(flask_admission, "get_request_id", lambda: "request-id")
    monkeypatch.setattr(flask_admission, "get_trace_id", lambda: None)
    keys = RecordingKeys()
    services = cast(ApplicationServices, ApiKeyTestServices(keys, RecordingDatasetKeys(keys)))
    monkeypatch.setattr(apikey, "application_services", lambda: services)
    monkeypatch.setattr(roster, "application_services", lambda: services)
    monkeypatch.setattr(datasets, "application_services", lambda: services)
    app = Flask(__name__)
    api = Api(app)
    api.add_resource(apikey.AppApiKeyListResource, "/app/<uuid:resource_id>")
    api.add_resource(apikey.AppApiKeyResource, "/app/<uuid:resource_id>/<uuid:api_key_id>")
    api.add_resource(apikey.DatasetApiKeyListResource, "/dataset/<uuid:resource_id>")
    api.add_resource(apikey.DatasetApiKeyResource, "/dataset/<uuid:resource_id>/<uuid:api_key_id>")
    api.add_resource(roster.AgentApiKeyListApi, "/agent/<uuid:agent_id>")
    api.add_resource(roster.AgentApiKeyApi, "/agent/<uuid:agent_id>/<uuid:api_key_id>")
    api.add_resource(datasets.DatasetApiKeyApi, "/workspace-keys")
    api.add_resource(datasets.DatasetApiDeleteApi, "/workspace-keys/<uuid:api_key_id>")
    return app, keys, account


@pytest.mark.parametrize("kind", ["app", "dataset", "agent"])
def test_key_routes_forward_stable_context_and_serialize(keys_app: KeysApp, kind: str) -> None:
    app, keys, _ = keys_app
    client = app.test_client()
    path = f"/{kind}/{RESOURCE_ID}"
    headers = {"X-Trace-Id": "trace-id"}

    listed = client.get(path, headers=headers)
    created = client.post(path, headers=headers)
    deleted = client.delete(f"{path}/{KEY_ID}", headers=headers)

    assert listed.status_code == 200
    assert listed.json is not None
    assert listed.json["data"][0]["token"] == ("app-s...oken" if kind == "dataset" else "app-secret-token")
    assert listed.json["data"][0]["dataset_ids"] == ([str(RESOURCE_ID)] if kind == "dataset" else [])
    assert created.status_code == 201
    assert created.json is not None
    assert created.json["token"] == "app-secret-token"
    assert created.json["created_at"] == 1767225600
    assert deleted.status_code == 204
    assert deleted.data == b""
    context = RequestContext("request-id", "trace-id", "actor", "workspace")
    assert keys.calls == [
        ("list", context, kind, str(RESOURCE_ID), None),
        ("create", context, kind, str(RESOURCE_ID), None),
        ("delete", context, kind, str(RESOURCE_ID), str(KEY_ID)),
    ]


@pytest.mark.parametrize("kind", ["app", "dataset", "agent"])
@pytest.mark.parametrize("role", list(TenantAccountRole))
def test_admission_preserves_role_policy(keys_app: KeysApp, kind: str, role: TenantAccountRole) -> None:
    app, keys, account = keys_app
    account.role = role
    client = app.test_client()
    for method in ("GET", "POST", "DELETE"):
        keys.calls.clear()
        path = f"/{kind}/{RESOURCE_ID}" + (f"/{KEY_ID}" if method == "DELETE" else "")
        response = client.open(path, method=method)
        allowed = role in (apikey.API_KEY_DELETE_ROLES if method == "DELETE" else apikey.API_KEY_EDIT_ROLES)
        assert response.status_code == ({"GET": 200, "POST": 201, "DELETE": 204}[method] if allowed else 403)
        assert bool(keys.calls) is allowed
    if kind == "app":
        keys.calls.clear()
        response = client.put(f"/app/{RESOURCE_ID}", json={"id": str(KEY_ID)})
        allowed = role in apikey.API_KEY_DELETE_ROLES
        assert response.status_code == (200 if allowed else 403)
        assert bool(keys.calls) is allowed


@pytest.mark.parametrize(
    ("error", "status", "message"),
    [
        (ApiKeyResourceNotFoundError("App not found."), 404, "App not found."),
        (ApiKeyNotFoundError(), 404, "API key not found"),
        (ApiKeyLimitExceededError(10), 400, "Cannot create more than 10 API keys for this resource type."),
        (AppApiKeyNotReadyError(), 409, "Publish the Agent before enabling Web App or API access."),
    ],
)
def test_errors_keep_http_contract(keys_app: KeysApp, error: Exception, status: int, message: str) -> None:
    app, keys, _ = keys_app
    keys.error = error
    response = app.test_client().post(f"/app/{RESOURCE_ID}")
    assert response.status_code == status
    assert response.json is not None
    assert response.json["message"].startswith(message)
    if isinstance(error, ApiKeyLimitExceededError):
        assert response.json["code"] == "max_keys_exceeded"


@pytest.mark.parametrize(
    ("kind", "permission"),
    [
        ("app", RBACPermission.APP_RELEASE_AND_VERSION),
        ("dataset", RBACPermission.DATASET_API_KEY_MANAGE),
        ("agent", RBACPermission.AGENT_ACCESS_POINT_VIEW),
    ],
)
@pytest.mark.parametrize("allowed", [False, True])
def test_rbac_admission_controls_service_access(
    keys_app: KeysApp,
    config_overrides: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    permission: RBACPermission,
    allowed: bool,
) -> None:
    from controllers.common.rbac import locators
    from services.rbac import resource_access

    app, keys, account = keys_app
    account.role = TenantAccountRole.NORMAL
    config_overrides(RBAC_ENABLED=True)
    monkeypatch.setattr(locators, "agent_binding", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(locators.PlainApp, "owner_id", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(locators.DatasetId, "owner_id", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(locators.AgentId, "owner_id", lambda *_args, **_kwargs: None)
    check = Mock(return_value=allowed)
    monkeypatch.setattr(resource_access.RBACService.CheckAccess, "check", check)

    response = app.test_client().get(f"/{kind}/{RESOURCE_ID}")

    assert response.status_code == (200 if allowed else 403)
    assert check.call_args.kwargs["scene"] == permission
    assert bool(keys.calls) is allowed
    if kind == "app":
        keys.calls.clear()
        response = app.test_client().put(f"/app/{RESOURCE_ID}", json={"id": str(KEY_ID)})
        assert response.status_code == (200 if allowed else 403)
        assert check.call_args.kwargs["scene"] == permission
        assert bool(keys.calls) is allowed


def test_uninitialized_account_is_rejected(keys_app: KeysApp) -> None:
    app, keys, account = keys_app
    account.status = AccountStatus.UNINITIALIZED
    assert app.test_client().post(f"/app/{RESOURCE_ID}").status_code == 400
    assert keys.calls == []


@pytest.mark.parametrize("role", list(TenantAccountRole))
@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
def test_workspace_key_admission_preserves_admin_role_policy(
    keys_app: KeysApp, role: TenantAccountRole, method: str
) -> None:
    app, keys, account = keys_app
    account.role = role
    path = "/workspace-keys" + (f"/{KEY_ID}" if method == "DELETE" else "")
    response = app.test_client().open(path, method=method)
    allowed = role in apikey.API_KEY_DELETE_ROLES
    assert response.status_code == ({"GET": 200, "POST": 200, "DELETE": 204}[method] if allowed else 403)
    assert bool(keys.calls) is allowed


@pytest.fixture
def persisted_keys_app(
    keys_app: KeysApp,
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> KeysApp:
    app, keys, account = keys_app
    assert account.role is not None
    tenant = Tenant(name="Workspace")
    tenant.id = "workspace"
    sqlite_session.add_all(
        [
            tenant,
            App(
                id=str(RESOURCE_ID),
                tenant_id="workspace",
                name="Application",
                mode=AppMode.CHAT,
                enable_site=True,
                enable_api=True,
            ),
            TenantAccountJoin(tenant_id="workspace", account_id=account.id, role=account.role),
            Dataset(id=str(RESOURCE_ID), tenant_id="workspace", name="Private", created_by="other", maintainer="other"),
        ]
    )
    sqlite_session.commit()
    dataset_access = build_dataset_dependencies(
        database_client=sqlite_session_factory,
        workspace_roles=WorkspaceRepository(session_factory=sqlite_session_factory),
    ).access
    service = build_dataset_api_key_service(
        database_client=sqlite_session_factory,
        dataset_access=dataset_access,
    )
    services = Mock(
        dataset_api_keys=service, app_api_keys=build_app_api_key_service(database_client=sqlite_session_factory)
    )
    monkeypatch.setattr(apikey, "application_services", lambda: services)
    monkeypatch.setattr(datasets, "application_services", lambda: services)
    return app, keys, account


def test_private_dataset_rejects_editor_without_creating_token(
    persisted_keys_app: KeysApp, sqlite_session: Session
) -> None:
    app, _, account = persisted_keys_app
    account.role = TenantAccountRole.EDITOR
    member = sqlite_session.scalar(select(TenantAccountJoin))
    assert member is not None
    member.role = account.role
    sqlite_session.commit()
    response = app.test_client().post(f"/dataset/{RESOURCE_ID}")
    assert response.status_code == 403
    assert sqlite_session.scalar(select(ApiToken)) is None


def test_both_http_routes_enforce_the_same_key_limit(persisted_keys_app: KeysApp, sqlite_session: Session) -> None:
    app, _, _ = persisted_keys_app
    client = app.test_client()
    for _ in range(5):
        assert client.post("/workspace-keys").status_code == 200
        assert client.post(f"/dataset/{RESOURCE_ID}").status_code == 201
    for path in ("/workspace-keys", f"/dataset/{RESOURCE_ID}"):
        response = client.post(path)
        assert response.status_code == 400
        assert response.json is not None
        assert response.json["code"] == "max_keys_exceeded"
    assert len(sqlite_session.scalars(select(ApiToken)).all()) == 10


def test_app_key_quota_crud_and_legacy_fallback(
    persisted_keys_app: KeysApp, sqlite_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An authorized key edit preserves usage. Deletion retains history but removes access."""
    app, _, account = persisted_keys_app
    client = app.test_client()
    path = f"/app/{RESOURCE_ID}"
    invalidate = Mock()
    monkeypatch.setattr(ApiTokenCache, "delete", invalidate)
    created = client.post(path, json={"description": "test", "day_limit_quota": 2, "month_limit_quota": -1})
    assert created.status_code == 201
    item = created.get_json()
    key_id = item["id"]
    quota = sqlite_session.scalar(select(ApiTokenMoneyExtend).where(ApiTokenMoneyExtend.app_token_id == key_id))
    assert quota is not None
    assert key_id != quota.id
    assert item["description"] == "test"
    assert (item["day_limit_quota"], item["month_limit_quota"]) == (2, -1)
    quota.accumulated_quota, quota.day_used_quota, quota.month_used_quota = 75, 1, 4
    sqlite_session.add(ApiTokenMessageJoinsExtend(app_token_id=key_id, record_id="message-1", app_mode="chat"))
    sqlite_session.commit()
    updated = client.put(path, json={"id": key_id, "day_limit_quota": 4})
    assert updated.status_code == 200
    invalidate.assert_called_once_with(item["token"], ApiTokenType.APP)
    (listed,) = client.get(path).get_json()["data"]
    assert listed == updated.get_json()
    assert (listed["id"], listed["token"], listed["description"]) == (key_id, item["token"], "test")
    assert (listed["day_limit_quota"], listed["month_limit_quota"]) == (4, -1)
    assert (listed["accumulated_quota"], listed["day_used_quota"], listed["month_used_quota"]) == (75, 1, 4)
    invalidate.reset_mock()
    assert client.delete(f"{path}/{key_id}").status_code == 204
    invalidate.assert_called_once_with(item["token"], ApiTokenType.APP)
    assert sqlite_session.get(ApiToken, key_id) is None
    historical = sqlite_session.scalar(select(ApiTokenMessageJoinsExtend))
    assert historical is not None
    assert (historical.app_token_id, historical.record_id) == (key_id, "message-1")
    sqlite_session.refresh(quota)
    assert quota.is_deleted
    assert quota.accumulated_quota == 75

    legacy = ApiToken(id=str(KEY_ID), token="legacy", type=ApiTokenType.APP, app_id=str(RESOURCE_ID), tenant_id=None)
    sqlite_session.add(legacy)
    sqlite_session.commit()
    (listed,) = client.get(path).get_json()["data"]
    assert listed["description"] == ""
    assert (listed["accumulated_quota"], listed["day_used_quota"], listed["month_used_quota"]) == (0, 0, 0)
    assert (listed["day_limit_quota"], listed["month_limit_quota"]) == (-1, -1)
    account.role = TenantAccountRole.ADMIN
    assert client.put(path, json={"id": str(KEY_ID), "month_limit_quota": 3}).status_code == 200
    stored = sqlite_session.scalar(select(ApiTokenMoneyExtend).where(ApiTokenMoneyExtend.app_token_id == str(KEY_ID)))
    assert stored is not None
    assert stored.month_limit_quota == 3


def test_quota_failures_roll_back_key_and_usage(
    persisted_keys_app: KeysApp,
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An insert or commit failure cannot leave partial rows or evict a still-valid key."""
    app, _, _ = persisted_keys_app
    app.testing = True
    client = app.test_client()
    path = f"/app/{RESOURCE_ID}"
    invalidate = Mock()
    monkeypatch.setattr(ApiTokenCache, "delete", invalidate)

    def fail(*_args: object) -> None:
        raise RuntimeError("injected failure")

    for target, name in ((ApiTokenMoneyExtend, "before_insert"), (sqlite_session_factory.class_, "before_commit")):
        event.listen(target, name, fail)
        try:
            with pytest.raises(RuntimeError, match="injected failure"):
                client.post(path)
        finally:
            event.remove(target, name, fail)
        assert sqlite_session.scalar(select(ApiToken)) is None
        assert sqlite_session.scalar(select(ApiTokenMoneyExtend)) is None

    key_id = client.post(path).get_json()["id"]
    event.listen(sqlite_session_factory.class_, "before_commit", fail)
    try:
        with pytest.raises(RuntimeError, match="injected failure"):
            client.put(path, json={"id": key_id, "day_limit_quota": 5})
        with pytest.raises(RuntimeError, match="injected failure"):
            client.delete(f"{path}/{key_id}")
    finally:
        event.remove(sqlite_session_factory.class_, "before_commit", fail)
    assert sqlite_session.get(ApiToken, key_id) is not None
    quota = sqlite_session.scalar(select(ApiTokenMoneyExtend))
    assert quota is not None
    assert quota.day_limit_quota == -1
    assert not quota.is_deleted
    invalidate.assert_not_called()


def test_quota_update_rejects_foreign_and_missing_keys(
    persisted_keys_app: KeysApp, sqlite_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An owner cannot edit a key from a different workspace or app."""
    app, _, _ = persisted_keys_app
    invalidate = Mock()
    monkeypatch.setattr(ApiTokenCache, "delete", invalidate)
    for key_id, workspace, app_id in (("foreign", "other", str(RESOURCE_ID)), ("wrong-app", "workspace", "other")):
        sqlite_session.add(ApiToken(id=key_id, token=key_id, type=ApiTokenType.APP, app_id=app_id, tenant_id=workspace))
    sqlite_session.commit()
    for key_id in ("foreign", "wrong-app", "missing"):
        result = app.test_client().put(f"/app/{RESOURCE_ID}", json={"id": key_id, "day_limit_quota": 1})
        assert result.status_code == 404
    invalidate.assert_not_called()
    assert sqlite_session.scalar(select(ApiTokenMoneyExtend)) is None


@pytest.mark.parametrize("limit", [-2, -0.1, float("inf"), float("nan"), True, "1", 1000000000])
def test_quota_payload_rejects_invalid_limits(keys_app: KeysApp, limit: object) -> None:
    """Reject invalid limits before creating or patching a key."""
    app, keys, _ = keys_app
    client = app.test_client()
    assert client.post(f"/app/{RESOURCE_ID}", json={"day_limit_quota": limit}).status_code == 422
    assert client.put(f"/app/{RESOURCE_ID}", json={"id": "key", "month_limit_quota": limit}).status_code == 422
    assert not keys.calls


def test_dataset_binding_reveal_once_tenant_isolation_and_no_quota(
    persisted_keys_app: KeysApp, sqlite_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dataset keys are masked after creation, workspace scoped, and independent of app quotas."""
    app, _, account = persisted_keys_app
    client = app.test_client()
    invalidate = Mock()
    monkeypatch.setattr(ApiTokenCache, "delete", invalidate)
    body = {"dataset_ids": [str(RESOURCE_ID), str(RESOURCE_ID)]}
    created = client.post("/workspace-keys", json=body)
    assert created.status_code == 200
    item = created.get_json()
    assert item["token"].startswith("dataset-")
    assert item["dataset_ids"] == [str(RESOURCE_ID)]
    (listed,) = client.get("/workspace-keys").get_json()["data"]
    assert listed["token"] != item["token"]
    assert "..." in listed["token"]
    assert listed["dataset_ids"] == item["dataset_ids"]
    assert sqlite_session.scalar(select(ApiTokenMoneyExtend)) is None
    other_tenant = Tenant(name="Other workspace")
    other_tenant.id = "other"
    sqlite_session.add_all(
        [other_tenant, TenantAccountJoin(tenant_id="other", account_id=account.id, role=TenantAccountRole.OWNER)]
    )
    sqlite_session.commit()
    with monkeypatch.context() as other:
        other.setattr(flask_admission, "current_account_with_tenant", lambda: AccountWithTenant(account, "other"))
        assert client.get("/workspace-keys").get_json()["data"] == []
        assert client.post("/workspace-keys", json=body).status_code == 400
    # SQLite FK enforcement is connection-local. Enable it on the repository's own checkout.

    @event.listens_for(sqlite_session.get_bind(), "checkout")
    def enable_foreign_keys(connection, *_args: object) -> None:
        connection.execute("PRAGMA foreign_keys=ON")

    assert client.delete(f"/workspace-keys/{item['id']}").status_code == 204
    invalidate.assert_called_once_with(item["token"], ApiTokenType.DATASET)
    assert sqlite_session.scalar(select(DatasetApiTokenBinding)) is None
