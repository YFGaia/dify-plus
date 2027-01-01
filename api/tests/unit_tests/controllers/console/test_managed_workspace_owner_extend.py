from collections.abc import Callable
from datetime import datetime
from uuid import UUID, uuid4

import pytest
from flask import Flask
from sqlalchemy import event, select
from sqlalchemy.orm import Session
from werkzeug.exceptions import Conflict, Forbidden, NotFound, UnprocessableEntity

from controllers.console import managed_workspace_owner_extend as controller
from controllers.console import system_manage_extend, wraps
from enums import DeploymentEdition
from extensions.ext_application_services import ApplicationServices
from libs import login
from models.account import Account, AccountStatus, Tenant, TenantAccountJoin, TenantAccountRole, TenantStatus
from models.model import OperationLog
from models.system_management_scope_extend import SystemManagementScopeExtend
from services.errors.base import NoPermissionError
from services.workspace import gateways

type Transfer = tuple[Tenant, Tenant, Account, Account, Account, list[str]]


@pytest.fixture
def transfer(
    sqlite_session: Session,
    application_service_graph: ApplicationServices,
    monkeypatch: pytest.MonkeyPatch,
    config_overrides: Callable[..., None],
) -> Transfer:
    config_overrides(DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY, LOGIN_DISABLED=True, RBAC_ENABLED=False)
    initial, team = Tenant(name="Initial"), Tenant(name="Team")
    team.custom_config_dict = {"dify_plus_workspace_permissions": {"allow_owner_transfer": False}}
    admin, owner, member = (
        Account(name=name, email=f"{name}@example.com", initialized_at=datetime(2026, 1, 1))
        for name in ("admin", "owner", "member")
    )
    sqlite_session.add_all([initial, team, admin, owner, member])
    sqlite_session.flush()
    sqlite_session.add_all(
        [
            SystemManagementScopeExtend(tenant_id=initial.id),
            TenantAccountJoin(tenant_id=initial.id, account_id=admin.id, current=True, role=TenantAccountRole.ADMIN),
            TenantAccountJoin(tenant_id=team.id, account_id=owner.id, role=TenantAccountRole.OWNER),
            TenantAccountJoin(tenant_id=team.id, account_id=member.id, role=TenantAccountRole.EDITOR),
        ]
    )
    sqlite_session.commit()
    admin.set_current_tenant_with_session(initial, session=sqlite_session)
    monkeypatch.setattr(wraps, "_is_setup_completed", lambda: True)
    monkeypatch.setattr(login, "current_user", admin)
    monkeypatch.setattr(system_manage_extend, "current_user", admin)
    monkeypatch.setattr(system_manage_extend.db, "session", lambda: sqlite_session)
    monkeypatch.setattr(controller, "application_services", lambda: application_service_graph)
    deliveries: list[str] = []
    for task in (
        gateways.send_new_owner_transfer_notify_email_task,
        gateways.send_old_owner_transfer_notify_email_task,
    ):
        monkeypatch.setattr(task, "delay", lambda **params: deliveries.append(params["to"]))
    return initial, team, admin, owner, member, deliveries


def _post(app: Flask, team: Tenant, expected: str, target: str):
    body = {"expected_owner_id": expected, "new_owner_id": target}
    with app.test_request_context(method="POST", json=body, environ_base={"REMOTE_ADDR": "192.0.2.1"}):
        return controller.ManagedWorkspaceOwnerTransferExtend().post(UUID(team.id))


def _roles(session: Session, workspace: Tenant) -> dict[str, TenantAccountRole]:
    return dict(
        session.execute(
            select(TenantAccountJoin.account_id, TenantAccountJoin.role).where(
                TenantAccountJoin.tenant_id == workspace.id
            )
        )
        .tuples()
        .all()
    )


def test_transfer_uses_platform_authority_and_audits_once(app: Flask, sqlite_session: Session, transfer: Transfer):
    initial, team, admin, owner, member, deliveries = transfer
    assert _post(app, team, owner.id, member.id) == ({"result": "success"}, 200)
    assert _roles(sqlite_session, team) == {owner.id: TenantAccountRole.NORMAL, member.id: TenantAccountRole.OWNER}
    assert admin.current_tenant_id == initial.id
    with pytest.raises(Conflict):
        _post(app, team, owner.id, member.id)
    assert deliveries == [member.email, owner.email]
    audit = sqlite_session.scalars(select(OperationLog)).one()
    assert audit.action == "managed_workspace.transfer_owner"
    assert audit.tenant_id == team.id
    assert audit.account_id == admin.id
    assert audit.content == {"previous_owner_id": owner.id, "new_owner_id": member.id}
    assert audit.created_at is not None
    assert audit.created_ip == "192.0.2.1"


def test_transfer_refuses_invalid_scope_or_membership(
    app: Flask, sqlite_session: Session, transfer: Transfer, config_overrides: Callable[..., None]
):
    initial, team, admin, owner, member, deliveries = transfer
    with pytest.raises(Forbidden):
        _post(app, initial, owner.id, member.id)
    with pytest.raises(Forbidden):
        _post(app, team, owner.id, admin.id)
    with pytest.raises(UnprocessableEntity):
        _post(app, team, owner.id, str(uuid4()))
    outsider = Account(name="Outsider", email="outsider@example.com")
    sqlite_session.add(outsider)
    sqlite_session.commit()
    with pytest.raises(UnprocessableEntity):
        _post(app, team, owner.id, outsider.id)
    with pytest.raises(Conflict):
        _post(app, team, str(uuid4()), member.id)
    config_overrides(RBAC_ENABLED=True)
    with pytest.raises(Forbidden):
        _post(app, team, owner.id, member.id)
    config_overrides(RBAC_ENABLED=False, DEPLOYMENT_EDITION=DeploymentEdition.ENTERPRISE)
    with pytest.raises(Forbidden):
        _post(app, team, owner.id, member.id)
    config_overrides(DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY)
    team.status = TenantStatus.ARCHIVE
    sqlite_session.commit()
    with pytest.raises(NotFound):
        _post(app, team, owner.id, member.id)
    team.status = TenantStatus.NORMAL
    member.status = AccountStatus.BANNED
    sqlite_session.commit()
    with pytest.raises(UnprocessableEntity):
        _post(app, team, owner.id, member.id)
    member.status = AccountStatus.ACTIVE
    sqlite_session.add(TenantAccountJoin(tenant_id=team.id, account_id=admin.id, role=TenantAccountRole.OWNER))
    sqlite_session.commit()
    with pytest.raises(Conflict):
        _post(app, team, owner.id, member.id)
    assert sqlite_session.scalar(select(OperationLog)) is None
    assert deliveries == []


def test_transfer_rechecks_admission_inside_the_write(
    sqlite_session: Session, transfer: Transfer, application_service_graph: ApplicationServices
):
    initial, team, admin, owner, member, deliveries = transfer
    membership = sqlite_session.scalars(
        select(TenantAccountJoin).where(TenantAccountJoin.tenant_id == initial.id)
    ).one()
    membership.role = TenantAccountRole.NORMAL
    sqlite_session.commit()
    with pytest.raises(NoPermissionError):
        application_service_graph.workspaces.owner_transfer.transfer_managed(
            actor_id=admin.id,
            workspace_id=team.id,
            expected_owner_id=owner.id,
            new_owner_id=member.id,
            ip_address="192.0.2.1",
        )
    assert sqlite_session.scalar(select(OperationLog)) is None
    assert deliveries == []


def test_notification_failure_does_not_repeat_or_undo_transfer(
    app: Flask, sqlite_session: Session, transfer: Transfer, monkeypatch: pytest.MonkeyPatch
):
    _, team, _, owner, member, _ = transfer

    def unavailable(**_params: object) -> None:
        raise RuntimeError("mail unavailable")

    monkeypatch.setattr(gateways.send_new_owner_transfer_notify_email_task, "delay", unavailable)
    assert _post(app, team, owner.id, member.id) == ({"result": "success"}, 200)
    with pytest.raises(Conflict):
        _post(app, team, owner.id, member.id)
    assert _roles(sqlite_session, team)[member.id] == TenantAccountRole.OWNER
    assert sqlite_session.scalars(select(OperationLog)).one().tenant_id == team.id


def test_failed_audit_rolls_back_roles_and_skips_notifications(app: Flask, sqlite_session: Session, transfer: Transfer):
    _, team, _, owner, member, deliveries = transfer

    def fail_audit(*_args: object) -> None:
        raise RuntimeError("audit unavailable")

    event.listen(OperationLog, "before_insert", fail_audit)
    try:
        with pytest.raises(RuntimeError, match="audit unavailable"):
            _post(app, team, owner.id, member.id)
    finally:
        event.remove(OperationLog, "before_insert", fail_audit)
    assert _roles(sqlite_session, team) == {owner.id: TenantAccountRole.OWNER, member.id: TenantAccountRole.EDITOR}
    assert sqlite_session.scalar(select(OperationLog)) is None
    assert deliveries == []
