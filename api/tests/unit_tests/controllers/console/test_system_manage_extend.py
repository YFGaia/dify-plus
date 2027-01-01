"""code-execution-control 端点单测。

采用与 test_extension.py 相同的模式：绕过/替身化 console 守卫的外部依赖后直接调用
handler 方法。权限（403）分支通过真实的 `system_admin_required_extend` 装饰器覆盖
（非 admin/owner 的 current_user 触发 Forbidden），无需起完整 app + 登录会话。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TypedDict, cast
from unittest.mock import MagicMock

import httpx
import pytest
from flask import Flask
from pydantic import ValidationError
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session
from werkzeug.exceptions import BadRequest, Forbidden, NotFound, UnprocessableEntity

from controllers.console import system_manage_extend, wraps
from controllers.console.system_manage_extend import (
    CodeExecutionControlDetailExtend,
    CodeExecutionControlListExtend,
    OAuth2TestExtend,
    system_admin_required_extend,
)
from controllers.console.workspace.error import ManagedWorkspaceStatusConflictError
from enums import DeploymentEdition
from extensions.ext_application_services import ApplicationServices
from libs.datetime_utils import naive_utc_now, to_utc_timestamp
from models.account import Account, AccountStatus, Tenant, TenantAccountJoin, TenantAccountRole, TenantStatus
from models.enums import ApiTokenType, AppTriggerStatus, AppTriggerType
from models.model import ApiToken, OperationLog
from models.system_management_scope_extend import SystemManagementScopeExtend
from models.trigger import AppTrigger
from services.errors.base import NoPermissionError
from services.workspace.contracts import ManagedWorkspaceStatus, ManagedWorkspaceTransition
from tests.helpers.unit.model_factories import make_app

type _ManagedWorkspaces = tuple[Account, Tenant, Tenant, TenantAccountJoin]
type _PatchWorkspace = Callable[..., tuple[dict[str, object], int]]


class _DirectoryPage(TypedDict):
    data: list[dict[str, object]]
    total: int
    has_more: bool


@pytest.fixture
def managed_workspaces(
    monkeypatch: pytest.MonkeyPatch, sqlite_session: Session, application_service_graph: ApplicationServices
) -> _ManagedWorkspaces:
    actor = Account(name="Admin", email="admin@example.test", initialized_at=naive_utc_now())
    initial = Tenant(name="Initial")
    target = Tenant(name="Archive", status=TenantStatus.ARCHIVE)
    membership = TenantAccountJoin(
        tenant_id=initial.id, account_id=actor.id, current=True, role=TenantAccountRole.ADMIN
    )
    sqlite_session.add_all([actor, initial, target, membership, SystemManagementScopeExtend(tenant_id=initial.id)])
    sqlite_session.commit()

    monkeypatch.setattr(wraps, "_is_setup_completed", lambda: True)
    monkeypatch.setattr("libs.login.dify_config.LOGIN_DISABLED", True)
    monkeypatch.setattr(wraps, "current_account_with_tenant", lambda: (actor, initial.id))
    monkeypatch.setattr(system_manage_extend, "current_user", actor)
    monkeypatch.setattr(system_manage_extend.db, "session", lambda: sqlite_session)
    monkeypatch.setattr(system_manage_extend, "application_services", lambda: application_service_graph)
    monkeypatch.setattr(wraps.dify_config, "DEPLOYMENT_EDITION", DeploymentEdition.COMMUNITY)
    return actor, initial, target, membership


def test_list_managed_workspaces(
    app: Flask, monkeypatch: pytest.MonkeyPatch, sqlite_session: Session, managed_workspaces: _ManagedWorkspaces
) -> None:
    actor, initial, target, membership = managed_workspaces
    owner = Account(name="Design", email="artist@example.test")
    member = Account(name="Test", email="tester@example.test")
    sqlite_session.add_all(
        [
            owner,
            member,
            TenantAccountJoin(tenant_id=target.id, account_id=owner.id, role=TenantAccountRole.OWNER),
            TenantAccountJoin(tenant_id=target.id, account_id=member.id),
        ]
    )
    sqlite_session.commit()

    def get(**params: str | int) -> _DirectoryPage:
        with app.test_request_context("/console/api/system-manage-extend/workspaces", query_string=params):
            data, status = system_manage_extend.ManagedWorkspaceExtend().get()
            assert status == 200
            return cast(_DirectoryPage, data)

    for invalid in ({"limit": 101}, {"page": 0}, {"keyword": "x" * 256}):
        with pytest.raises(ValidationError):
            get(**invalid)
    first, second = get(limit=1), get(limit=1, page=2)
    assert first["total"] == 2
    assert first["has_more"]
    assert not second["has_more"]
    assert {first["data"][0]["id"], second["data"][0]["id"]} == {initial.id, target.id}
    row = get(keyword=initial.id)["data"][0]
    assert row["is_initial"]
    assert row["owner"] is None
    assert row["member_count"] == 1
    for keyword in ("  ARCHIVE ", target.id, "design", "artist@"):
        result = get(keyword=keyword)
        assert result["total"] == 1
        assert result["data"] == [
            {
                "id": target.id,
                "name": target.name,
                "status": "archive",
                "created_at": int(target.created_at.timestamp()),
                "is_initial": False,
                "is_exited": False,
                "allow_member_invite": True,
                "allow_owner_transfer": True,
                "owner": {"id": owner.id, "name": owner.name, "email": owner.email},
                "member_count": 2,
            }
        ]
    for keyword in ("%", "_", member.email, actor.email):
        assert get(keyword=keyword)["total"] == 0
    assert membership.current

    # A damaged workspace must not acquire a fictitious owner or duplicate pagination rows.
    sqlite_session.add(TenantAccountJoin(tenant_id=target.id, account_id=actor.id, role=TenantAccountRole.OWNER))
    sqlite_session.commit()
    assert get()["total"] == 2
    assert get(keyword=target.id)["data"][0]["owner"] is None

    for edition in (DeploymentEdition.CLOUD, DeploymentEdition.ENTERPRISE):
        monkeypatch.setattr(wraps.dify_config, "DEPLOYMENT_EDITION", edition)
        with pytest.raises(Forbidden):
            get()
    monkeypatch.setattr(wraps.dify_config, "DEPLOYMENT_EDITION", DeploymentEdition.COMMUNITY)
    membership.role = TenantAccountRole.NORMAL
    sqlite_session.commit()
    with pytest.raises(Forbidden):
        get()


def test_managed_workspace_impact_is_scoped_and_exposes_only_counts(
    app: Flask,
    sqlite_session: Session,
    sqlite_engine: Engine,
    managed_workspaces: _ManagedWorkspaces,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, initial, target, membership = managed_workspaces

    def impact(workspace_id: str) -> dict[str, int]:
        with app.test_request_context(f"/console/api/system-manage-extend/workspaces/{workspace_id}/impact"):
            response = system_manage_extend.ManagedWorkspaceImpactExtend().get(uuid.UUID(workspace_id))
            assert response.status_code == 200
            assert response.headers["Cache-Control"] == "no-store"
            return response.get_json()

    assert impact(target.id) == {"app_count": 0, "scheduled_trigger_count": 0, "api_key_count": 0}
    with pytest.raises(NotFound):
        impact(str(uuid.uuid4()))

    local = make_app(tenant_id=target.id, app_id=str(uuid.uuid4()))
    foreign = make_app(tenant_id=initial.id, app_id=str(uuid.uuid4()))
    sqlite_session.add_all(
        [
            local,
            foreign,
            make_app(tenant_id=target.id, app_id=str(uuid.uuid4())),
            ApiToken(type=ApiTokenType.APP, app_id=local.id, token="legacy"),
            ApiToken(type=ApiTokenType.APP, app_id=local.id, tenant_id=target.id, token="scoped"),
            ApiToken(type=ApiTokenType.APP, app_id=local.id, tenant_id=initial.id, token="mismatch"),
            ApiToken(type=ApiTokenType.APP, app_id=foreign.id, tenant_id=target.id, token="foreign"),
            ApiToken(type=ApiTokenType.APP, app_id=str(uuid.uuid4()), tenant_id=target.id, token="orphan"),
            ApiToken(type=ApiTokenType.DATASET, tenant_id=target.id, token="dataset"),
            ApiToken(type=ApiTokenType.DATASET, tenant_id=initial.id, token="other-dataset"),
        ]
    )
    for tenant_id, app_id, kind, status in (
        (target.id, local.id, AppTriggerType.TRIGGER_SCHEDULE, AppTriggerStatus.ENABLED),
        (target.id, local.id, AppTriggerType.TRIGGER_SCHEDULE, AppTriggerStatus.DISABLED),
        (target.id, local.id, AppTriggerType.TRIGGER_WEBHOOK, AppTriggerStatus.ENABLED),
        (target.id, foreign.id, AppTriggerType.TRIGGER_SCHEDULE, AppTriggerStatus.ENABLED),
        (initial.id, local.id, AppTriggerType.TRIGGER_SCHEDULE, AppTriggerStatus.ENABLED),
    ):
        sqlite_session.add(
            AppTrigger(
                tenant_id=tenant_id,
                app_id=app_id,
                node_id=str(uuid.uuid4()),
                title="Private",
                trigger_type=kind,
                status=status,
            )
        )
    sqlite_session.commit()
    statements: list[str] = []

    def capture(_connection: object, _cursor: object, statement: str, *_args: object) -> None:
        statements.append(statement)

    event.listen(sqlite_engine, "before_cursor_execute", capture)
    try:
        assert impact(target.id) == {"app_count": 2, "scheduled_trigger_count": 1, "api_key_count": 3}
    finally:
        event.remove(sqlite_engine, "before_cursor_execute", capture)
    # One authorization query and one snapshot of all three totals.
    assert len(statements) == 2
    assert all(statement.startswith("SELECT") for statement in statements)
    assert membership.current

    monkeypatch.setattr(wraps.dify_config, "DEPLOYMENT_EDITION", DeploymentEdition.ENTERPRISE)
    with pytest.raises(Forbidden):
        impact(target.id)
    monkeypatch.setattr(wraps.dify_config, "DEPLOYMENT_EDITION", DeploymentEdition.COMMUNITY)
    membership.role = TenantAccountRole.NORMAL
    sqlite_session.commit()
    with pytest.raises(Forbidden):
        impact(target.id)


@pytest.fixture
def patch_workspace(app: Flask) -> _PatchWorkspace:
    def patch(workspace_id: str, **body: object) -> tuple[dict[str, object], int]:
        path = f"/console/api/system-manage-extend/workspaces/{workspace_id}"
        with app.test_request_context(path, method="PATCH", json=body):
            return system_manage_extend.ManagedWorkspaceDetailExtend().patch(uuid.UUID(workspace_id))

    return patch


def test_rename_managed_workspace(
    monkeypatch: pytest.MonkeyPatch,
    sqlite_session: Session,
    application_service_graph: ApplicationServices,
    managed_workspaces: _ManagedWorkspaces,
    patch_workspace: _PatchWorkspace,
) -> None:
    actor, initial, target, membership = managed_workspaces
    patch = patch_workspace
    monkeypatch.setattr(wraps.dify_config, "DEPLOYMENT_EDITION", DeploymentEdition.ENTERPRISE)
    with pytest.raises(Forbidden):
        patch(target.id, name="Forbidden")
    monkeypatch.setattr(wraps.dify_config, "DEPLOYMENT_EDITION", DeploymentEdition.COMMUNITY)
    for body in ({"name": "  "}, {"name": "x" * 256}, {"name": "New", "status": "normal"}):
        with pytest.raises(UnprocessableEntity):
            patch(target.id, **body)
    with pytest.raises(NotFound):
        patch(str(uuid.uuid4()), name="Missing")
    assert patch(target.id, name="  Renamed  ") == ({"result": "success"}, 200)
    membership.role = TenantAccountRole.NORMAL
    sqlite_session.commit()
    with pytest.raises(Forbidden):
        patch(target.id, name="Not admitted")
    sqlite_session.expire_all()
    assert target.name == "Renamed"
    assert target.status == TenantStatus.ARCHIVE
    assert initial.name == "Initial"
    assert membership.current
    assert not application_service_graph.workspaces.management.find_membership(actor.id, target.id)


def test_workspace_transition_validates_input_and_protects_initial_workspace(
    sqlite_session: Session, managed_workspaces: _ManagedWorkspaces, patch_workspace: _PatchWorkspace
) -> None:
    _, initial, target, _ = managed_workspaces
    invalid_changes: tuple[dict[str, str | None], ...] = (
        {},
        {"name": None},
        {"status": "normal"},
        {"expected_status": "archive"},
        {"status": "archive", "expected_status": "archive"},
        {"status": "delete", "expected_status": "archive"},
        {"name": "New", "status": None, "expected_status": None},
    )
    for body in invalid_changes:
        with pytest.raises(UnprocessableEntity):
            patch_workspace(target.id, **body)
    with pytest.raises(Forbidden):
        patch_workspace(initial.id, status="archive", expected_status="normal", name="Invalid")
    sqlite_session.expire_all()
    assert initial.name == "Initial"
    assert initial.status == TenantStatus.NORMAL
    assert target.status == TenantStatus.ARCHIVE


def test_workspace_transition_is_atomic_reversible_and_logs_only_committed_changes(
    sqlite_session: Session,
    managed_workspaces: _ManagedWorkspaces,
    patch_workspace: _PatchWorkspace,
    caplog: pytest.LogCaptureFixture,
) -> None:
    actor, _, target, _ = managed_workspaces
    owner = Account(name="Private owner", email="private@example.test")
    join = TenantAccountJoin(tenant_id=target.id, account_id=owner.id, role=TenantAccountRole.OWNER)
    sqlite_session.add_all([owner, join])
    sqlite_session.commit()
    caplog.set_level(logging.INFO, logger="services.workspace.service")
    restore = {"status": "normal", "expected_status": "archive"}
    assert patch_workspace(target.id, **restore, name="Private name") == ({"result": "success"}, 200)
    with pytest.raises(ManagedWorkspaceStatusConflictError) as conflict:
        patch_workspace(target.id, **restore, name="Stale update")
    assert conflict.value.code == 409
    assert conflict.value.error_code == "managed_workspace_status_conflict"
    sqlite_session.expire_all()
    assert target.name == "Private name"
    assert target.status == TenantStatus.NORMAL
    assert patch_workspace(target.id, status="archive", expected_status="normal") == ({"result": "success"}, 200)
    sqlite_session.expire_all()
    assert target.name == "Private name"
    assert target.status == TenantStatus.ARCHIVE
    assert join.role == TenantAccountRole.OWNER
    prefix = f"workspace_status_changed actor_id={actor.id} workspace_id={target.id}"
    assert [message for message in caplog.messages if message.startswith("workspace_status_changed")] == [
        f"{prefix} previous_status=archive status=normal",
        f"{prefix} previous_status=normal status=archive",
    ]


def test_workspace_audit_is_atomic_and_omits_unchanged_values(
    managed_workspaces: _ManagedWorkspaces, sqlite_session: Session, patch_workspace: _PatchWorkspace
) -> None:
    actor, _, target, _ = managed_workspaces
    policy = {"allow_owner_transfer": False, "allow_member_invite": True}
    patch_workspace(target.id, name="Renamed", expected_status="archive", status="normal", **policy)
    patch_workspace(target.id, name="Renamed", **policy)
    with pytest.raises(ManagedWorkspaceStatusConflictError):
        patch_workspace(
            target.id, expected_status="archive", status="normal", allow_owner_transfer=True, allow_member_invite=True
        )
    patch_workspace(target.id, expected_status="normal", status="archive")

    def fail_audit(*_args: object) -> None:
        raise RuntimeError("audit unavailable")

    event.listen(OperationLog, "before_insert", fail_audit)
    try:
        with pytest.raises(RuntimeError, match="audit unavailable"):
            patch_workspace(target.id, name="Rollback", expected_status="archive", status="normal")
    finally:
        event.remove(OperationLog, "before_insert", fail_audit)
    sqlite_session.refresh(target)
    assert target.name == "Renamed"
    assert target.status == TenantStatus.ARCHIVE
    rows = sqlite_session.scalars(select(OperationLog)).all()
    assert sorted(row.action for row in rows) == [
        "managed_workspace.archive",
        "managed_workspace.rename",
        "managed_workspace.restore",
        "managed_workspace.update_permissions",
    ]
    assert all(row.tenant_id == target.id and row.account_id == actor.id and row.content is None for row in rows)


def test_workspace_audit_filters_before_pagination_and_never_returns_arbitrary_contents(
    app: Flask,
    managed_workspaces: _ManagedWorkspaces,
    sqlite_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actor, initial, target, membership = managed_workspaces
    deleted_id = str(uuid.uuid4())

    def get(workspace_id: str, **params: object) -> _DirectoryPage:
        path = f"/console/api/system-manage-extend/workspaces/{workspace_id}/audit-logs"
        with app.test_request_context(path, query_string=params):
            response = system_manage_extend.ManagedWorkspaceAuditExtend().get(uuid.UUID(workspace_id))
            assert response.headers["Cache-Control"] == "no-store"
            return cast(_DirectoryPage, response.get_json())

    recent = naive_utc_now() - timedelta(seconds=3)
    for scope, account_id, action, timestamp in (
        (initial.id, actor.id, "managed_workspace.create", recent),
        (target.id, actor.id, "managed_workspace.secret", recent),
        (target.id, actor.id, "managed_workspace.create", recent - timedelta(days=100)),
        (target.id, deleted_id, "managed_workspace.rename", recent - timedelta(seconds=1)),
        (target.id, actor.id, "managed_workspace.transfer_owner", recent),
    ):
        row = OperationLog(
            tenant_id=scope, account_id=account_id, action=action, content={"secret": "private"}, created_ip="192.0.2.1"
        )
        row.created_at = timestamp
        sqlite_session.add(row)
    sqlite_session.commit()
    first = get(target.id, limit=1)
    assert first["total"] == 2
    assert first["has_more"]
    assert first["data"] == [
        {
            "id": row.id,
            "operator_id": actor.id,
            "operator_name": actor.name,
            "action": "managed_workspace.transfer_owner",
            "created_at": to_utc_timestamp(recent),
        }
    ]
    second = get(target.id, limit=1, page=2)
    assert not second["has_more"]
    assert second["data"][0]["operator_name"] is None
    assert get(target.id, operator=deleted_id)["data"] == second["data"]
    for operator in ("admin@", "ADMIN", actor.id):
        assert get(target.id, operator=operator)["data"] == first["data"]
    assert get(target.id, operator="%")["total"] == 0
    assert get(target.id, action="managed_workspace.rename")["data"] == second["data"]
    now = to_utc_timestamp(recent)
    assert get(target.id, start_at=now, end_at=now)["data"] == first["data"]
    assert get(target.id, end_at=now - 2)["total"] == 1
    for bad in ({"limit": 101}, {"start_at": 2, "end_at": 1}, {"action": "managed_workspace.secret"}):
        with pytest.raises(ValidationError):
            get(target.id, **bad)
    with pytest.raises(NotFound):
        get(str(uuid.uuid4()))
    monkeypatch.setattr(wraps.dify_config, "DEPLOYMENT_EDITION", DeploymentEdition.ENTERPRISE)
    with pytest.raises(Forbidden):
        get(target.id)
    monkeypatch.setattr(wraps.dify_config, "DEPLOYMENT_EDITION", DeploymentEdition.COMMUNITY)
    membership.role = TenantAccountRole.NORMAL
    sqlite_session.commit()
    with pytest.raises(Forbidden):
        get(target.id)


def test_workspace_write_rechecks_approval_after_demotion(
    sqlite_session: Session, application_service_graph: ApplicationServices, managed_workspaces: _ManagedWorkspaces
) -> None:
    actor, _, target, membership = managed_workspaces
    membership.role = TenantAccountRole.NORMAL
    sqlite_session.commit()
    with pytest.raises(NoPermissionError):
        application_service_graph.workspaces.management.update_managed(
            actor_id=actor.id,
            workspace_id=target.id,
            name="Unapproved",
            transition=ManagedWorkspaceTransition(ManagedWorkspaceStatus.ARCHIVE, ManagedWorkspaceStatus.NORMAL),
        )
    sqlite_session.expire_all()
    assert target.name == "Archive"
    assert target.status == TenantStatus.ARCHIVE


def _make_record(email: str = "user@example.com") -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        email=email,
        created_by=uuid.uuid4(),
        created_at=datetime(2026, 7, 5, 12, 0, 0, tzinfo=UTC),
    )


@pytest.fixture
def admin_account(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """绕过 setup/login/初始化守卫，并将 current_user 替换为 admin 角色账号"""
    import controllers.console.system_manage_extend as controller_module
    from controllers.console import wraps as wraps_module

    account = MagicMock()
    account.id = "account-123"
    account.status = AccountStatus.ACTIVE
    account.is_authenticated = True
    account.is_admin_or_owner = True
    account.current_role = TenantAccountRole.ADMIN
    monkeypatch.setattr(
        controller_module.SystemManagementAccessService,
        "can_manage",
        lambda candidate, session: candidate.current_role in {TenantAccountRole.OWNER, TenantAccountRole.ADMIN},
    )

    monkeypatch.setattr(wraps_module.dify_config, "DEPLOYMENT_EDITION", "CLOUD")
    monkeypatch.setattr("libs.login.dify_config.LOGIN_DISABLED", True)
    monkeypatch.setattr(wraps_module, "current_account_with_tenant", lambda: (account, "tenant-123"))
    monkeypatch.setattr(controller_module, "current_user", account)
    return account


class TestSystemAdminRequiredExtendDecorator:
    def test_non_admin_gets_403(self, app: Flask, monkeypatch: pytest.MonkeyPatch):
        import controllers.console.system_manage_extend as controller_module

        member = MagicMock()
        member.is_admin_or_owner = False
        member.current_role = TenantAccountRole.NORMAL
        monkeypatch.setattr(
            controller_module.SystemManagementAccessService, "can_manage", lambda *_args, **_kwargs: False
        )
        monkeypatch.setattr(controller_module, "current_user", member)

        @system_admin_required_extend
        def protected() -> str:
            return "ok"

        with pytest.raises(Forbidden):
            protected()

    def test_admin_or_owner_passes(self, app: Flask, monkeypatch: pytest.MonkeyPatch):
        import controllers.console.system_manage_extend as controller_module

        admin = MagicMock()
        admin.is_admin_or_owner = True
        admin.current_role = TenantAccountRole.ADMIN
        monkeypatch.setattr(controller_module.SystemManagementAccessService, "can_manage", lambda *args, **kwargs: True)
        monkeypatch.setattr(controller_module, "current_user", admin)

        @system_admin_required_extend
        def protected() -> str:
            return "ok"

        assert protected() == "ok"

    @pytest.mark.parametrize(
        "role", [TenantAccountRole.NORMAL, TenantAccountRole.EDITOR, TenantAccountRole.DATASET_OPERATOR]
    )
    @pytest.mark.usefixtures("app")
    def test_rbac_enabled_does_not_promote_workspace_members(self, monkeypatch: pytest.MonkeyPatch, role):
        import controllers.console.system_manage_extend as controller_module
        from controllers.console import wraps as wraps_module

        member = MagicMock()
        member.is_admin_or_owner = True
        member.current_role = role
        monkeypatch.setattr(wraps_module.dify_config, "RBAC_ENABLED", True)
        monkeypatch.setattr(controller_module, "current_user", member)

        @system_admin_required_extend
        def protected() -> str:
            return "ok"

        with pytest.raises(Forbidden):
            protected()


@pytest.mark.usefixtures("admin_account")
class TestOAuth2Connection:
    def _probe(self, app: Flask, config: dict):
        with app.test_request_context(
            "/console/api/system-manage-extend/integration/oauth2/test", method="POST", json={"config": config}
        ):
            return OAuth2TestExtend().post()

    @pytest.mark.parametrize(
        ("config", "field"),
        [
            ({}, "token_url"),
            ({"token_url": " /token "}, "server_url"),
            ({"server_url": " ", "token_url": "token"}, "server_url"),
            ({"server_url": "https://id.invalid", "token_url": "  "}, "token_url"),
            ({"server_url": "https://id.invalid", "token_url": "ftp://other.invalid"}, "token_url"),
            ({"server_url": "https://id.invalid", "token_url": "//other.invalid/token"}, "token_url"),
            ({"server_url": "https://id.invalid", "token_url": "https://"}, "token_url"),
            ({"token_url": "https://id.invalid:bad/token"}, "token_url"),
            ({"server_url": "id.invalid", "token_url": "/token"}, "server_url"),
            ({"authorize_url": "/login", "token_url": "https://id.invalid/token"}, "server_url"),
        ],
    )
    def test_invalid_endpoint_fails_before_probe(self, app, monkeypatch, config, field):
        def unexpected(*_args, **_kwargs):
            pytest.fail("Invalid configuration must not reach the provider")

        monkeypatch.setattr("core.helper.ssrf_proxy.make_request", unexpected)
        with pytest.raises(BadRequest, match=field):
            self._probe(app, config)

    @pytest.mark.parametrize("status", [302, 400, 401, 403, 404, 429, 500, 503])
    def test_http_errors_are_not_success(self, app, monkeypatch, status):
        monkeypatch.setattr("core.helper.ssrf_proxy.make_request", lambda *_a, **_kw: httpx.Response(status))
        with pytest.raises(BadRequest, match=f"HTTP {status}"):
            self._probe(app, {"server_url": "https://id.invalid", "token_url": "/token"})

    def test_unsupported_options_is_inconclusive(self, app, monkeypatch):
        monkeypatch.setattr("core.helper.ssrf_proxy.make_request", lambda *_a, **_kw: httpx.Response(405))
        body, status = self._probe(app, {"token_url": "https://id.invalid/token"})
        assert status == 200
        assert body["result"] == "warning"
        assert "OPTIONS" in body["message"]
        assert "405" in body["message"]

    def test_timeout_does_not_echo_provider_details(self, app, monkeypatch):
        def timeout(*_args, **_kwargs):
            raise httpx.ReadTimeout("timeout at https://id.invalid/token?secret=private")

        monkeypatch.setattr("core.helper.ssrf_proxy.make_request", timeout)
        with pytest.raises(BadRequest, match="连接失败") as error:
            self._probe(app, {"token_url": "https://id.invalid/token?secret=private"})
        assert "private" not in error.value.description


class TestCodeExecutionControlEndpoints:
    def test_non_admin_list_endpoint_returns_403(
        self, app: Flask, admin_account: MagicMock, monkeypatch: pytest.MonkeyPatch
    ):
        admin_account.is_admin_or_owner = False
        admin_account.current_role = TenantAccountRole.NORMAL

        with app.test_request_context("/console/api/system-manage-extend/code-execution-control", method="GET"):
            with pytest.raises(Forbidden):
                CodeExecutionControlListExtend().get()

    def test_get_returns_serialized_items(self, app: Flask, admin_account: MagicMock, monkeypatch: pytest.MonkeyPatch):
        record = _make_record()
        monkeypatch.setattr(
            "controllers.console.system_manage_extend.CodeExecutionControlService.list_emails",
            MagicMock(return_value=[record]),
        )

        with app.test_request_context("/console/api/system-manage-extend/code-execution-control", method="GET"):
            body, status = CodeExecutionControlListExtend().get()

        assert status == 200
        assert body == {
            "items": [
                {
                    "id": str(record.id),
                    "email": record.email,
                    "created_by": str(record.created_by),
                    "created_at": record.created_at.isoformat(),
                }
            ]
        }

    def test_post_creates_record(self, app: Flask, admin_account: MagicMock, monkeypatch: pytest.MonkeyPatch):
        record = _make_record()
        add_mock = MagicMock(return_value=(record, True))
        monkeypatch.setattr("controllers.console.system_manage_extend.CodeExecutionControlService.add_email", add_mock)

        with app.test_request_context(
            "/console/api/system-manage-extend/code-execution-control",
            method="POST",
            json={"email": record.email},
        ):
            body, status = CodeExecutionControlListExtend().post()

        assert status == 201
        assert body["result"] == "success"
        assert body["cache_synced"] is True
        assert body["item"]["email"] == record.email
        add_mock.assert_called_once_with(email=record.email, created_by="account-123")

    def test_post_without_body_returns_400(self, app: Flask, admin_account: MagicMock):
        with app.test_request_context("/console/api/system-manage-extend/code-execution-control", method="POST"):
            with pytest.raises(BadRequest):
                CodeExecutionControlListExtend().post()

    def test_post_duplicate_or_invalid_email_returns_400(
        self, app: Flask, admin_account: MagicMock, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(
            "controllers.console.system_manage_extend.CodeExecutionControlService.add_email",
            MagicMock(side_effect=ValueError("Email already exists: user@example.com")),
        )

        with app.test_request_context(
            "/console/api/system-manage-extend/code-execution-control",
            method="POST",
            json={"email": "user@example.com"},
        ):
            with pytest.raises(BadRequest):
                CodeExecutionControlListExtend().post()

    def test_delete_returns_cache_synced(self, app: Flask, admin_account: MagicMock, monkeypatch: pytest.MonkeyPatch):
        remove_mock = MagicMock(return_value=True)
        monkeypatch.setattr(
            "controllers.console.system_manage_extend.CodeExecutionControlService.remove_email", remove_mock
        )

        with app.test_request_context(
            "/console/api/system-manage-extend/code-execution-control/rec-1", method="DELETE"
        ):
            body, status = CodeExecutionControlDetailExtend().delete("rec-1")

        assert status == 200
        assert body == {"result": "success", "cache_synced": True}
        remove_mock.assert_called_once_with(record_id="rec-1")

    def test_delete_missing_record_returns_404(
        self, app: Flask, admin_account: MagicMock, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(
            "controllers.console.system_manage_extend.CodeExecutionControlService.remove_email",
            MagicMock(side_effect=ValueError("Record not found: rec-404")),
        )

        with app.test_request_context(
            "/console/api/system-manage-extend/code-execution-control/rec-404", method="DELETE"
        ):
            with pytest.raises(NotFound):
                CodeExecutionControlDetailExtend().delete("rec-404")
