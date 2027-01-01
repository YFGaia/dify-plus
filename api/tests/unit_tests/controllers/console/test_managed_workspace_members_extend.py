from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime
from typing import TypedDict, cast
from uuid import UUID, uuid4

import pytest
from flask import Flask
from sqlalchemy import select
from sqlalchemy.orm import Session
from werkzeug.exceptions import Conflict, Forbidden, NotFound, UnprocessableEntity

from controllers.console import managed_workspace_members_extend as controller
from controllers.console import system_manage_extend, wraps
from controllers.console.workspace import workspace as workspace_controller
from controllers.console.workspace.members import OwnerTransfer, OwnerTransferCheckApi, SendOwnerTransferEmailApi
from enums import DeploymentEdition
from extensions.ext_application_services import ApplicationServices
from libs import login
from machinery.context import RequestContext
from models.account import Account, AccountStatus, Tenant, TenantAccountJoin, TenantAccountRole, TenantStatus
from models.model import OperationLog
from models.system_management_scope_extend import SystemManagementScopeExtend
from services.errors.base import NoPermissionError
from services.workspace.contracts import WorkspaceCustomConfigChanges
from services.workspace.gateways import WorkspaceInvitationGateway

type Directory = tuple[Tenant, Tenant, Account, Account, Account]


class MemberPage(TypedDict):
    data: list[dict[str, str]]
    assignable_roles: list[str]
    total: int
    has_more: bool


@pytest.fixture
def directory(
    sqlite_session: Session,
    application_service_graph: ApplicationServices,
    monkeypatch: pytest.MonkeyPatch,
    config_overrides: Callable[..., None],
) -> Directory:
    config_overrides(
        DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY,
        LOGIN_DISABLED=True,
        RBAC_ENABLED=False,
        DATASET_OPERATOR_ENABLED=False,
    )
    initial, team = Tenant(name="Initial"), Tenant(name="Team")
    admin = Account(name="Admin", email="admin@example.com", initialized_at=datetime(2026, 1, 1))
    owner = Account(name="Owner", email="owner@example.com", initialized_at=datetime(2026, 1, 1))
    member = Account(name="Member", email="member@example.com", initialized_at=datetime(2026, 1, 1))
    sqlite_session.add_all([initial, team, admin, owner, member])
    sqlite_session.flush()
    sqlite_session.add_all(
        [
            SystemManagementScopeExtend(tenant_id=initial.id),
            TenantAccountJoin(tenant_id=initial.id, account_id=admin.id, current=True, role=TenantAccountRole.ADMIN),
            TenantAccountJoin(tenant_id=team.id, account_id=owner.id, current=True, role=TenantAccountRole.OWNER),
            TenantAccountJoin(tenant_id=initial.id, account_id=member.id, current=True, role=TenantAccountRole.NORMAL),
        ]
    )
    sqlite_session.commit()
    admin.set_current_tenant_with_session(initial, session=sqlite_session)
    monkeypatch.setattr(wraps, "_is_setup_completed", lambda: True)
    monkeypatch.setattr(login, "current_user", admin)
    monkeypatch.setattr(system_manage_extend, "current_user", admin)
    monkeypatch.setattr(system_manage_extend.db, "session", lambda: sqlite_session)
    monkeypatch.setattr(controller, "application_services", lambda: application_service_graph)
    monkeypatch.setattr(system_manage_extend, "application_services", lambda: application_service_graph)
    monkeypatch.setattr(WorkspaceInvitationGateway, "acquire", lambda _self, _workspace_id: nullcontext())
    return initial, team, admin, owner, member


def test_workspace_policy_controls_invites_transfers_and_preserves_branding(
    app: Flask,
    directory: Directory,
    sqlite_session: Session,
    application_service_graph: ApplicationServices,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial, team, _, owner, member = directory
    workspaces = application_service_graph.workspaces
    context = RequestContext("test", None, owner.id, team.id)
    team.custom_config_dict = {"remove_webapp_brand": True}
    sqlite_session.commit()

    def patch(workspace_id: str, **changes: object) -> None:
        with app.test_request_context(method="PATCH", json=changes):
            system_manage_extend.ManagedWorkspaceDetailExtend().patch(UUID(workspace_id))

    with pytest.raises(Forbidden):
        patch(initial.id, allow_member_invite=False, allow_owner_transfer=False)
    for payload in (
        {"allow_member_invite": False},
        {"allow_member_invite": "false", "allow_owner_transfer": True},
        {"allow_member_invite": None, "allow_owner_transfer": True},
    ):
        with pytest.raises(UnprocessableEntity):
            patch(team.id, **payload)

    patch(team.id, allow_member_invite=False, allow_owner_transfer=True)
    permission = workspaces.management.permission(context)
    assert not permission.allow_member_invite
    assert permission.allow_owner_transfer
    assert _get(app, team.id)["assignable_roles"] == []
    with pytest.raises(Forbidden):
        _post(app, team.id, member.email, "admin")
    with pytest.raises(NoPermissionError):
        workspaces.invitations.invite_many(context, emails=[member.email], language=None, role="normal")
    assert workspaces.management.custom_config(context).remove_webapp_brand
    result = workspaces.management.update_custom_config(
        context, WorkspaceCustomConfigChanges(remove_webapp_brand=False)
    )
    assert "dify_plus_workspace_permissions" not in str(result)
    assert workspaces.management.permission(context) == permission

    patch(team.id, allow_member_invite=True, allow_owner_transfer=False, name="Renamed")
    assert _post(app, team.id, member.email, "normal") == ({"result": "success"}, 200)
    row = workspaces.management.list_managed(page=1, limit=1, keyword=team.id).data[0]
    assert row.allow_member_invite
    assert not row.allow_owner_transfer
    with pytest.raises(NoPermissionError):
        workspaces.members.update_role(team.id, member.id, "owner", owner.id)
    assert workspaces.members.get_role(team.id, owner.id) == TenantAccountRole.OWNER
    assert workspaces.members.get_role(team.id, member.id) == TenantAccountRole.NORMAL
    owner.set_current_tenant_with_session(team, session=sqlite_session)
    monkeypatch.setattr(login, "current_user", owner)
    monkeypatch.setattr(wraps, "application_services", lambda: application_service_graph)
    monkeypatch.setattr(workspace_controller, "application_services", lambda: application_service_graph)
    with app.test_request_context("/workspaces/current/permission"):
        assert workspace_controller.WorkspacePermissionApi().get() == (
            {"workspace_id": team.id, "allow_member_invite": True, "allow_owner_transfer": False},
            200,
        )
    with app.test_request_context(method="POST", json={}):
        with pytest.raises(Forbidden, match="Workspace policy"):
            SendOwnerTransferEmailApi().post()
        with pytest.raises(Forbidden, match="Workspace policy"):
            OwnerTransferCheckApi().post()
        with pytest.raises(Forbidden, match="Workspace policy"):
            OwnerTransfer().post(UUID(member.id))


def _get(app: Flask, workspace_id: str, query: str = "") -> MemberPage:
    with app.test_request_context(f"/system-manage-extend/workspaces/{workspace_id}/members{query}"):
        return cast(MemberPage, controller.ManagedWorkspaceMembersExtend().get(UUID(workspace_id))[0])


def _post(app: Flask, workspace_id: str, email: str, role: str) -> tuple[dict[str, object], int]:
    with app.test_request_context(
        f"/system-manage-extend/workspaces/{workspace_id}/members", method="POST", json={"email": email, "role": role}
    ):
        return controller.ManagedWorkspaceMembersExtend().post(UUID(workspace_id))


def test_admin_can_add_existing_member_without_overwriting_or_switching(
    app: Flask, directory: Directory, sqlite_session: Session, config_overrides: Callable[..., None]
) -> None:
    initial, team, admin, owner, member = directory
    assert _get(app, initial.id)["assignable_roles"] == []
    page = _get(app, team.id)
    assert page["data"] == [
        {"id": owner.id, "name": owner.name, "email": owner.email, "role": "owner", "status": "active"}
    ]
    assert set(page["assignable_roles"]) == {"normal", "editor", "admin"}
    config_overrides(DATASET_OPERATOR_ENABLED=True)
    assert "dataset_operator" in _get(app, team.id)["assignable_roles"]
    assert _post(app, team.id, member.email.upper(), "editor") == ({"result": "success"}, 200)
    for existing in (member, owner):
        with pytest.raises(Conflict):
            _post(app, team.id, existing.email, "admin")
    audit = sqlite_session.scalars(select(OperationLog)).one()
    assert (audit.account_id, audit.tenant_id, audit.action) == (admin.id, team.id, "managed_workspace.add_member")
    assert audit.content is None
    page = _get(app, team.id, "?limit=1")
    assert page["total"] == 2
    assert page["has_more"]
    assert page["data"][0]["role"] == "editor"
    assert _get(app, team.id, "?limit=1&page=2")["data"][0]["role"] == "owner"
    assert set(
        sqlite_session.scalars(
            select(TenantAccountJoin.tenant_id).where(
                TenantAccountJoin.account_id.in_((admin.id, member.id)), TenantAccountJoin.current.is_(True)
            )
        )
    ) == {initial.id}


def test_deny_unsupported_targets_roles_and_accounts(
    app: Flask, directory: Directory, sqlite_session: Session, config_overrides: Callable[..., None]
) -> None:
    initial, team, admin, owner, member = directory
    with pytest.raises(Forbidden):
        _post(app, initial.id, owner.email, "normal")
    with pytest.raises(Forbidden):
        _post(app, team.id, admin.email, "admin")
    with pytest.raises(NotFound):
        _get(app, str(uuid4()))
    for email, role in ((member.email, "owner"), (member.email, "dataset_operator"), ("absent@example.com", "normal")):
        with pytest.raises(UnprocessableEntity):
            _post(app, team.id, email, role)
    member.status = AccountStatus.BANNED
    sqlite_session.commit()
    with pytest.raises(UnprocessableEntity):
        _post(app, team.id, member.email, "editor")
    member.status = AccountStatus.ACTIVE
    sqlite_session.add(Account(name="Another", email=member.email.upper()))
    sqlite_session.commit()
    with pytest.raises(UnprocessableEntity):
        _post(app, team.id, member.email, "normal")
    config_overrides(RBAC_ENABLED=True)
    assert _get(app, team.id)["assignable_roles"] == []
    with pytest.raises(Forbidden):
        _post(app, team.id, member.email, "admin")
    config_overrides(RBAC_ENABLED=False)
    team.status = TenantStatus.ARCHIVE
    sqlite_session.commit()
    assert _get(app, team.id)["assignable_roles"] == []
    with pytest.raises(NotFound):
        _post(app, team.id, member.email, "editor")
    assert _get(app, team.id)["total"] == 1


def test_require_community_and_real_initial_space_role(
    app: Flask, directory: Directory, sqlite_session: Session, config_overrides: Callable[..., None]
) -> None:
    initial, team, admin, _, member = directory
    config_overrides(DEPLOYMENT_EDITION=DeploymentEdition.ENTERPRISE)
    with pytest.raises(Forbidden):
        _get(app, team.id)
    with pytest.raises(Forbidden):
        _post(app, team.id, member.email, "normal")
    config_overrides(DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY)
    join = sqlite_session.scalar(
        select(TenantAccountJoin).where(
            TenantAccountJoin.account_id == admin.id, TenantAccountJoin.tenant_id == initial.id
        )
    )
    assert join is not None
    join.role = TenantAccountRole.NORMAL
    sqlite_session.commit()
    with pytest.raises(Forbidden):
        _get(app, team.id)
    with pytest.raises(Forbidden):
        _post(app, team.id, member.email, "normal")
