from collections.abc import Callable
from uuid import UUID, uuid4

import pytest
from flask import Flask
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session
from werkzeug.exceptions import Forbidden, NotFound, UnprocessableEntity

from controllers.console import managed_workspace_exit_extend as controller
from controllers.console import system_manage_extend, wraps
from controllers.console.workspace.error import ManagedWorkspaceStatusConflictError
from enums import DeploymentEdition
from enums.creator import CreatorUserRole
from extensions.ext_application_services import ApplicationServices
from graphon.enums import WorkflowExecutionStatus
from libs.datetime_utils import naive_utc_now
from models.account import Account, Tenant, TenantAccountJoin, TenantAccountRole, TenantStatus
from models.agent import Agent, AgentScope, AgentSource
from models.enums import ApiTokenType, WorkflowRunTriggeredFrom
from models.knowledge_fs import KnowledgeFSControlSpace
from models.model import ApiToken, OperationLog
from models.system_management_scope_extend import SystemManagementScopeExtend
from models.workflow import WorkflowRun, WorkflowType
from models.workspace_credential_grant_extend import WorkspaceCredentialGrantExtend
from repositories.workspace import workspace_repository
from services.errors.base import NoPermissionError
from tests.helpers.unit.model_factories import make_app, make_dataset


@pytest.fixture
def directory(
    monkeypatch: pytest.MonkeyPatch,
    sqlite_session: Session,
    application_service_graph: ApplicationServices,
    config_overrides: Callable[..., None],
) -> tuple[Tenant, Tenant, TenantAccountJoin]:
    config_overrides(DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY, LOGIN_DISABLED=True)
    operator = Account(name="Admin", email="admin@example.com", initialized_at=naive_utc_now())
    initial, target = Tenant(name="Initial"), Tenant(name="Target", status=TenantStatus.ARCHIVE)
    membership = TenantAccountJoin(
        account_id=operator.id, tenant_id=initial.id, current=True, role=TenantAccountRole.ADMIN
    )
    sqlite_session.add_all([operator, initial, target, membership, SystemManagementScopeExtend(tenant_id=initial.id)])
    sqlite_session.commit()
    monkeypatch.setattr(wraps, "_is_setup_completed", lambda: True)
    monkeypatch.setattr(wraps, "current_account_with_tenant", lambda: (operator, initial.id))
    monkeypatch.setattr(controller, "current_account_with_tenant", lambda: (operator, initial.id))
    monkeypatch.setattr(system_manage_extend, "application_services", lambda: application_service_graph)
    monkeypatch.setattr(system_manage_extend, "current_user", operator)
    monkeypatch.setattr(system_manage_extend.db, "session", lambda: sqlite_session)
    monkeypatch.setattr(controller, "application_services", lambda: application_service_graph)
    return initial, target, membership


def _review(app: Flask, target_id: str) -> dict[str, object]:
    with app.test_request_context(f"/console/api/system-manage-extend/workspaces/{target_id}/exit-review"):
        response = controller.ManagedWorkspaceExitReviewExtend().get(UUID(target_id))
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        return response.get_json()


def _confirm(
    app: Flask,
    target_id: str,
    review: dict[str, object],
    *,
    recover: bool = False,
    changes: dict[str, object] | None = None,
) -> None:
    payload = {
        "confirm_workspace_id": target_id,
        "review_version": review["review_version"],
        "checks": review["recovery_checks" if recover else "manual_checks"],
        **(changes or {}),
    }
    route = controller.ManagedWorkspaceRecoveryExtend if recover else controller.ManagedWorkspaceExitExtend
    with app.test_request_context("/", method="POST", json=payload):
        assert route().post(UUID(target_id)) == ({"result": "success"}, 200)


def _patch(app: Flask, target_id: str, *, restore: bool) -> None:
    payload = {
        "expected_status": "archive" if restore else "normal",
        "status": "normal" if restore else "archive",
    }
    with app.test_request_context("/", method="PATCH", json=payload):
        result = system_manage_extend.ManagedWorkspaceDetailExtend().patch(UUID(target_id))
        assert result == ({"result": "success"}, 200)


def test_exit_review_scope_and_read_only_contract(
    app: Flask,
    directory: tuple[Tenant, Tenant, TenantAccountJoin],
    sqlite_session: Session,
    sqlite_engine: Engine,
) -> None:
    initial, target, membership = directory
    assert _review(app, initial.id)["blockers"] == ["initial_workspace", "not_archived"]
    empty = _review(app, target.id)
    assert empty["blockers"] == []
    assert empty["exit_record"] is None
    assert empty["recovery_checks"] == ["owner_access", "credentials", "scheduled_tasks", "resources", "billing"]
    assert empty["manual_checks"] == [
        "backups",
        "running_tasks",
        "credentials",
        "shared_resources",
        "identity_bindings",
        "storage",
        "billing",
    ]
    for tenant in (initial, target):
        local = make_app(app_id=str(uuid4()), tenant_id=tenant.id)
        sqlite_session.add_all(
            [
                local,
                make_dataset(dataset_id=str(uuid4()), tenant_id=tenant.id),
                Agent(tenant_id=tenant.id, name="Private", scope=AgentScope.ROSTER, source=AgentSource.ROSTER),
                KnowledgeFSControlSpace(
                    tenant_id=tenant.id, owner_account_id=membership.account_id, provisioning_key=str(uuid4())
                ),
                ApiToken(type=ApiTokenType.APP, app_id=local.id, token=str(uuid4())),
            ]
        )
        for status in (
            WorkflowExecutionStatus.SCHEDULED,
            WorkflowExecutionStatus.RUNNING,
            WorkflowExecutionStatus.PAUSED,
            WorkflowExecutionStatus.SUCCEEDED,
        ):
            sqlite_session.add(
                WorkflowRun(
                    tenant_id=tenant.id,
                    app_id=local.id,
                    workflow_id=str(uuid4()),
                    type=WorkflowType.WORKFLOW,
                    triggered_from=WorkflowRunTriggeredFrom.APP_RUN,
                    version="draft",
                    status=status,
                    created_by_role=CreatorUserRole.ACCOUNT,
                    created_by=membership.account_id,
                )
            )
    sqlite_session.commit()
    target_id = target.id
    statements: list[str] = []

    def capture(_connection: object, _cursor: object, statement: str, *_args: object) -> None:
        statements.append(statement)

    event.listen(sqlite_engine, "before_cursor_execute", capture)
    try:
        result = _review(app, target_id)
    finally:
        event.remove(sqlite_engine, "before_cursor_execute", capture)
    assert all(query.strip().upper().startswith("SELECT") for query in statements)
    assert result["review_version"] != empty["review_version"]
    assert result == {
        **empty,
        "review_version": result["review_version"],
        "workspace_id": target_id,
        "status": "archive",
        "is_initial": False,
        "member_count": 0,
        "app_count": 1,
        "agent_count": 1,
        "dataset_count": 1,
        "knowledge_fs_count": 1,
        "unfinished_workflow_count": 3,
        "api_key_count": 1,
        "scheduled_trigger_count": 0,
        "blockers": ["unfinished_workflows"],
    }
    with pytest.raises(ManagedWorkspaceStatusConflictError):
        _confirm(app, target_id, result)
    assert membership.current


def test_exit_review_denies_unsupported_editions_and_demoted_administrators(
    app: Flask,
    directory: tuple[Tenant, Tenant, TenantAccountJoin],
    sqlite_session: Session,
    config_overrides: Callable[..., None],
) -> None:
    initial, target, membership = directory
    review = _review(app, target.id)
    with pytest.raises(Forbidden):
        _confirm(app, initial.id, _review(app, initial.id))
    with pytest.raises(NotFound):
        _review(app, str(uuid4()))
    with pytest.raises(NotFound):
        _confirm(app, str(uuid4()), review)
    for edition in (DeploymentEdition.ENTERPRISE, DeploymentEdition.CLOUD):
        config_overrides(DEPLOYMENT_EDITION=edition)
        with pytest.raises(Forbidden):
            _review(app, target.id)
        with pytest.raises(Forbidden):
            _confirm(app, target.id, review)
        with pytest.raises(Forbidden):
            _confirm(app, target.id, review, recover=True)
    config_overrides(DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY)
    membership.role = TenantAccountRole.NORMAL
    sqlite_session.commit()
    with pytest.raises(Forbidden):
        _review(app, target.id)
    with pytest.raises(Forbidden):
        _confirm(app, target.id, review)
    with pytest.raises(NoPermissionError):
        controller.application_services().workspaces.management.confirm_exit_review(
            workspace_id=target.id,
            actor_id=membership.account_id,
            review_version=str(review["review_version"]),
            recover=False,
        )


def test_confirmation_rejects_stale_reviews_and_incomplete_or_untrusted_evidence(
    app: Flask, directory: tuple[Tenant, Tenant, TenantAccountJoin], sqlite_session: Session
) -> None:
    initial, target, _ = directory
    review = _review(app, target.id)
    invalid: tuple[dict[str, object], ...] = (
        {"checks": list[str]()},
        {"checks": ["backups"] * 7},
        {"confirm_workspace_id": initial.id},
        {"evidence": "arbitrary content"},
        {"review_version": ""},
    )
    for changes in invalid:
        with pytest.raises(UnprocessableEntity):
            _confirm(app, target.id, review, changes=changes)
    with pytest.raises(ManagedWorkspaceStatusConflictError):
        _confirm(app, target.id, review, recover=True)
    _patch(app, target.id, restore=True)
    with pytest.raises(ManagedWorkspaceStatusConflictError):
        _confirm(app, target.id, _review(app, target.id))
    _patch(app, target.id, restore=False)
    with pytest.raises(ManagedWorkspaceStatusConflictError):
        _confirm(app, target.id, review)
    refreshed = _review(app, target.id)
    sqlite_session.add(make_dataset(dataset_id=str(uuid4()), tenant_id=target.id))
    sqlite_session.commit()
    with pytest.raises(ManagedWorkspaceStatusConflictError):
        _confirm(app, target.id, refreshed)
    assert _review(app, target.id)["exit_record"] is None


def _grant(source: Tenant, target: Tenant) -> WorkspaceCredentialGrantExtend:
    return WorkspaceCredentialGrantExtend(
        source_tenant_id=source.id, tenant_id=target.id, credential_id=str(uuid4()), kind="provider"
    )


def test_exit_revokes_only_related_grants_and_requires_reviewed_recovery(
    app: Flask, directory: tuple[Tenant, Tenant, TenantAccountJoin], sqlite_session: Session
) -> None:
    initial, target, membership = directory
    other = Tenant(name="Other")
    unrelated = _grant(initial, other)
    retained = KnowledgeFSControlSpace(
        tenant_id=target.id, owner_account_id=membership.account_id, provisioning_key=str(uuid4())
    )
    target.custom_config_dict = {"remove_webapp_brand": True, "dify_plus_monthly_limit_usd": "10"}
    sqlite_session.add_all([other, unrelated, _grant(initial, target), _grant(target, other), retained])
    sqlite_session.commit()
    review = _review(app, target.id)
    assert review["blockers"] == []
    _confirm(app, target.id, review)
    sealed = _review(app, target.id)
    record = sealed["exit_record"]
    assert isinstance(record, dict)
    assert record["restored_at"] is None
    assert record["manual_checks"] == review["manual_checks"]
    assert record["revoked_grant_count"] == 2
    assert record["baseline"]["knowledge_fs_count"] == 1
    assert sealed["status"] == "archive"
    management = controller.application_services().workspaces.management
    assert management.list_managed(page=1, limit=1, keyword=target.id).data[0].is_exited
    with pytest.raises(ManagedWorkspaceStatusConflictError):
        _patch(app, target.id, restore=True)
    with pytest.raises(ManagedWorkspaceStatusConflictError):
        _confirm(app, target.id, sealed)
    with pytest.raises(UnprocessableEntity):
        _confirm(app, target.id, sealed, recover=True, changes={"checks": ["credentials"]})
    sqlite_session.add(make_dataset(dataset_id=str(uuid4()), tenant_id=target.id))
    sqlite_session.commit()
    with pytest.raises(ManagedWorkspaceStatusConflictError):
        _confirm(app, target.id, sealed, recover=True)
    fresh = _review(app, target.id)
    assert fresh["dataset_count"] == 1
    assert record["baseline"]["dataset_count"] == 0
    _confirm(app, target.id, fresh, recover=True)
    with pytest.raises(ManagedWorkspaceStatusConflictError):
        _confirm(app, target.id, fresh, recover=True)
    recovered = _review(app, target.id)
    assert recovered["status"] == "normal"
    assert not management.list_managed(page=1, limit=1, keyword=target.id).data[0].is_exited
    history = recovered["exit_record"]
    assert isinstance(history, dict)
    assert history["exited_at"] == record["exited_at"]
    assert history["restored_at"]
    assert history["recovery_checks"] == fresh["recovery_checks"]
    assert history["baseline"] == record["baseline"]
    sqlite_session.refresh(target)
    assert target.custom_config_dict["remove_webapp_brand"]
    assert target.custom_config_dict["dify_plus_monthly_limit_usd"] == "10"
    assert sqlite_session.scalars(select(WorkspaceCredentialGrantExtend)).all() == [unrelated]
    assert sqlite_session.scalar(select(KnowledgeFSControlSpace.id)) == retained.id
    actions = sqlite_session.scalars(
        select(OperationLog).where(OperationLog.action.in_(("managed_workspace.exit", "managed_workspace.recover")))
    ).all()
    assert len(actions) == 2
    assert {action.action for action in actions} == {"managed_workspace.exit", "managed_workspace.recover"}
    assert all(action.account_id == membership.account_id and action.tenant_id == target.id for action in actions)
    assert retained.provisioning_key not in str(target.custom_config)
    assert all(retained.provisioning_key not in str(action.content) for action in actions)


def test_exit_audit_failure_preserves_workspace_and_grants(
    app: Flask,
    directory: tuple[Tenant, Tenant, TenantAccountJoin],
    sqlite_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial, target, _ = directory
    grant = _grant(initial, target)
    sqlite_session.add(grant)
    sqlite_session.commit()

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(workspace_repository, "record_workspace_audit", fail)
    before = _review(app, target.id)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        _confirm(app, target.id, before)
    assert _review(app, target.id) == before
    assert sqlite_session.scalar(select(WorkspaceCredentialGrantExtend.id)) == grant.id
