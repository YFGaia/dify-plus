"""Celery-backed storage of workflow executions: what is queued, for whom, and how failures surface."""

from collections.abc import Callable
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from core.repositories.celery_workflow_execution_repository import CeleryWorkflowExecutionRepository
from enums.creator import CreatorUserRole
from graphon.entities import WorkflowExecution
from graphon.enums import WorkflowExecutionStatus, WorkflowType
from models import Account, EndUser, WorkflowRun
from models.api_token_money_extend import ApiTokenMessageJoinsExtend
from models.enums import WorkflowRunTriggeredFrom
from models.workflow_account_extend import WorkflowRunAccountExtend
from tasks.workflow_execution_tasks import save_workflow_execution_task
from tests.helpers.unit.model_factories import make_account, make_end_user, make_tenant

type ExecutionPayload = dict[str, JsonValue | datetime]


def _account_in_another_workspace() -> Account:
    return make_account(account_id="account-2", tenant=make_tenant(tenant_id="current-tenant"))


def _execution(execution_id: str, *, inputs: dict[str, str], started_at: datetime) -> WorkflowExecution:
    return WorkflowExecution.new(
        id_=execution_id,
        workflow_id=f"workflow-of-{execution_id}",
        workflow_type=WorkflowType.WORKFLOW,
        workflow_version="1.0",
        graph={"nodes": [], "edges": []},
        inputs=inputs,
        started_at=started_at,
    )


@pytest.mark.parametrize(
    ("make_user", "tenant_id", "app_id", "triggered_from", "created_by", "created_by_role"),
    [
        pytest.param(
            _account_in_another_workspace,
            "tenant-a",
            "app-a",
            WorkflowRunTriggeredFrom.APP_RUN,
            "account-2",
            CreatorUserRole.ACCOUNT,
            id="account-in-another-workspace",
        ),
        pytest.param(
            make_account,
            "tenant-b",
            "app-b",
            WorkflowRunTriggeredFrom.DEBUGGING,
            "account-1",
            CreatorUserRole.ACCOUNT,
            id="account-without-current-workspace",
        ),
        pytest.param(
            make_end_user,
            "tenant-c",
            "app-c",
            WorkflowRunTriggeredFrom.APP_RUN,
            "end-user-1",
            CreatorUserRole.END_USER,
            id="end-user",
        ),
    ],
)
def test_each_save_queues_the_complete_execution_for_the_resource_owner(
    monkeypatch: pytest.MonkeyPatch,
    sqlite_session_factory: sessionmaker[Session],
    make_user: Callable[[], Account | EndUser],
    tenant_id: str,
    app_id: str,
    triggered_from: WorkflowRunTriggeredFrom,
    created_by: str,
    created_by_role: CreatorUserRole,
) -> None:
    executions = [
        _execution("run-1", inputs={"input1": "value1"}, started_at=datetime(2026, 1, 1)),
        _execution("run-2", inputs={"input2": "value2"}, started_at=datetime(2026, 1, 2)),
    ]
    expected_payloads = [execution.model_dump() for execution in executions]

    def deliver(
        *,
        execution_data: ExecutionPayload,
        tenant_id: str,
        app_id: str,
        triggered_from: str,
        creator_user_id: str,
        creator_user_role: str,
        from_account_id: str | None,
        app_token_id: str | None,
    ) -> None:
        assert execution_data == expected_payloads.pop(0)
        save_workflow_execution_task.run(
            execution_data=execution_data,
            tenant_id=tenant_id,
            app_id=app_id,
            triggered_from=triggered_from,
            creator_user_id=creator_user_id,
            creator_user_role=creator_user_role,
            from_account_id=from_account_id,
            app_token_id=app_token_id,
        )

    monkeypatch.setattr(save_workflow_execution_task, "delay", deliver)
    repository = CeleryWorkflowExecutionRepository(
        session_factory=sqlite_session_factory,
        tenant_id=tenant_id,
        user=make_user(),
        app_id=app_id,
        triggered_from=triggered_from,
    )

    for execution in executions:
        repository.save(execution)

    assert expected_payloads == []
    with sqlite_session_factory() as session:
        for execution_id, inputs, started_at in (
            ("run-1", {"input1": "value1"}, datetime(2026, 1, 1)),
            ("run-2", {"input2": "value2"}, datetime(2026, 1, 2)),
        ):
            stored = session.get(WorkflowRun, execution_id)
            assert stored is not None
            assert (stored.tenant_id, stored.app_id, stored.triggered_from) == (tenant_id, app_id, triggered_from)
            assert (stored.created_by, stored.created_by_role) == (created_by, created_by_role)
            assert stored.workflow_id == f"workflow-of-{execution_id}"
            assert stored.status == WorkflowExecutionStatus.RUNNING
            assert stored.inputs_dict == inputs
            assert stored.created_at == started_at


def test_init_without_tenant_id_raises_error(sqlite_session_factory: sessionmaker[Session]) -> None:
    with pytest.raises(ValueError, match="tenant_id is required"):
        CeleryWorkflowExecutionRepository(
            session_factory=sqlite_session_factory,
            tenant_id="",
            user=make_account(),
            app_id="test-app",
            triggered_from=WorkflowRunTriggeredFrom.APP_RUN,
        )


@patch("core.repositories.celery_workflow_execution_repository.save_workflow_execution_task")
def test_save_handles_celery_failure(mock_task: MagicMock, sqlite_session_factory: sessionmaker[Session]) -> None:
    mock_task.delay.side_effect = Exception("Celery is down")
    repository = CeleryWorkflowExecutionRepository(
        session_factory=sqlite_session_factory,
        tenant_id="tenant-a",
        user=make_account(),
        app_id="test-app",
        triggered_from=WorkflowRunTriggeredFrom.APP_RUN,
    )

    with pytest.raises(Exception, match="Celery is down"):
        repository.save(_execution("run-1", inputs={"input1": "value1"}, started_at=datetime(2026, 1, 1)))


@pytest.fixture
def sample_workflow_execution() -> WorkflowExecution:
    return _execution("run", inputs={}, started_at=datetime(2026, 1, 1))


@pytest.mark.parametrize("actor", [None, "account-a", "account-b"])
def test_celery_serializes_actor_without_changing_creator(
    sqlite_session_factory: sessionmaker[Session],
    sample_workflow_execution: WorkflowExecution,
    actor: str | None,
) -> None:
    end_user = make_end_user(external_user_id="untrusted-binding")
    token = "token" if actor is None else None
    with patch("core.repositories.celery_workflow_execution_repository.save_workflow_execution_task") as task:
        repository = CeleryWorkflowExecutionRepository(
            session_factory=sqlite_session_factory,
            tenant_id="tenant",
            user=end_user,
            app_id="app",
            triggered_from=WorkflowRunTriggeredFrom.APP_RUN,
            from_account_id=actor,
            app_token_id=token,
        )
        repository.save(sample_workflow_execution)
    kwargs = task.delay.call_args.kwargs
    assert kwargs["from_account_id"] == actor
    assert kwargs["app_token_id"] == token
    assert kwargs["creator_user_id"] == end_user.id
    assert kwargs["creator_user_role"] == "end_user"


@pytest.mark.parametrize("actor", [None, "account-a", "account-b"])
@pytest.mark.parametrize("retry_actor", [None, "retry-account"])
def test_celery_storage_preserves_first_actor(
    sqlite_session_factory: sessionmaker[Session],
    sample_workflow_execution: WorkflowExecution,
    actor: str | None,
    retry_actor: str | None,
) -> None:
    with patch("tasks.workflow_execution_tasks.session_factory.create_session", sqlite_session_factory):
        kwargs = {
            "execution_data": sample_workflow_execution.model_dump(mode="json"),
            "tenant_id": "tenant",
            "app_id": "app",
            "triggered_from": "app-run",
            "creator_user_id": "end-user",
            "creator_user_role": "end_user",
        }
        token = "token" if actor is None else None
        assert save_workflow_execution_task.run(**kwargs, from_account_id=actor, app_token_id=token)
        assert save_workflow_execution_task.run(**kwargs, from_account_id=retry_actor, app_token_id="retry-key")
        # Older queued tasks can omit the added optional parameter.
        assert save_workflow_execution_task.run(**kwargs)
    with sqlite_session_factory() as session:
        row = session.get(WorkflowRun, sample_workflow_execution.id_)
        assert row is not None
        attribution = session.get(WorkflowRunAccountExtend, row.id)
        assert attribution is not None
        assert attribution.from_account_id == actor
        assert row.created_by == "end-user"
        keys = session.scalars(
            select(ApiTokenMessageJoinsExtend.app_token_id).where(ApiTokenMessageJoinsExtend.record_id == row.id)
        ).all()
        assert keys == ([token] if token else [])


@pytest.mark.parametrize("scope", [{"tenant_id": "other-tenant"}, {"app_id": "other-app"}])
def test_celery_storage_rejects_another_owner_scope(
    sqlite_session_factory: sessionmaker[Session], sample_workflow_execution: WorkflowExecution, scope: dict[str, str]
) -> None:
    kwargs = {
        "execution_data": sample_workflow_execution.model_dump(mode="json"),
        "tenant_id": "tenant",
        "app_id": "app",
        "triggered_from": "app-run",
        "creator_user_id": "end-user",
        "creator_user_role": "end_user",
        "from_account_id": "account-a",
    }
    with patch("tasks.workflow_execution_tasks.session_factory.create_session", sqlite_session_factory):
        assert save_workflow_execution_task.run(**kwargs)
        with pytest.raises(ValueError, match="Unauthorized"):
            save_workflow_execution_task.run(
                execution_data=sample_workflow_execution.model_dump(mode="json"),
                tenant_id=scope.get("tenant_id", "tenant"),
                app_id=scope.get("app_id", "app"),
                triggered_from="app-run",
                creator_user_id="end-user",
                creator_user_role="end_user",
                from_account_id="retry-account",
            )
    with sqlite_session_factory() as session:
        row = session.get(WorkflowRun, sample_workflow_execution.id_)
        assert row is not None
        assert (row.tenant_id, row.app_id) == ("tenant", "app")
        attribution = session.get(WorkflowRunAccountExtend, row.id)
        assert attribution is not None
        assert attribution.from_account_id == "account-a"
