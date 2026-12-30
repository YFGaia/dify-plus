from __future__ import annotations

import logging
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.sql.elements import TextClause

from core.workflow.nodes.human_input.entities import FormDefinition, ParagraphInputConfig, UserActionConfig
from core.workflow.nodes.human_input.enums import FormInputType, HumanInputFormStatus
from core.workflow.nodes.human_input.pause_reason import HumanInputRequired
from enums.creator import CreatorUserRole
from graphon.entities.pause_reason import HitlRequired, PauseReasonType  # pyrefly: ignore[deprecated] - Legacy HITL remains supported.
from graphon.enums import WorkflowExecutionStatus, WorkflowType
from models import Message
from models.enums import ConversationFromSource, MessageStatus, WorkflowRunTriggeredFrom
from models.human_input import HumanInputForm, HumanInputFormRecipient, RecipientType
from models.model import App, AppMode
from models.resource_access_extend import ResourcePolicyExtend
from models.workflow import WorkflowPause, WorkflowPauseReason, WorkflowRun
from models.workflow import WorkflowType as ModelWorkflowType
from models.workflow_account_extend import WorkflowRunAccountExtend
from repositories import sqlalchemy_api_workflow_run_repository as statistic_repository_module
from repositories.api_workflow_run_repository import AppWorkflowRunStats
from repositories.sqlalchemy_api_workflow_run_repository import (
    DifyAPISQLAlchemyWorkflowRunRepository,
    WorkflowRunMessageRef,
    WorkflowRunNotPausedError,
    WorkflowRunPauseRecord,
    WorkflowTaskOwnerMismatchError,
    _build_human_input_required_reason,
    _PrivateWorkflowPauseEntity,
)
from tests.helpers.unit.model_factories import make_app


class _PauseStateStorage:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.saved_keys: list[str] = []
        self.deleted_keys: list[str] = []

    def save(self, key: str, value: bytes) -> None:
        self.objects[key] = value
        self.saved_keys.append(key)

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)
        self.deleted_keys.append(key)


@pytest.fixture
def workflow_run(sqlite_session_factory: sessionmaker[Session]) -> WorkflowRun:
    run = WorkflowRun(
        id=str(uuid4()),
        tenant_id=str(uuid4()),
        app_id=str(uuid4()),
        workflow_id=str(uuid4()),
        type=ModelWorkflowType(WorkflowType.WORKFLOW),
        triggered_from=WorkflowRunTriggeredFrom.APP_RUN,
        version="draft",
        graph="{}",
        inputs="{}",
        status=WorkflowExecutionStatus.PAUSED,
        created_by_role=CreatorUserRole.ACCOUNT,
        created_by=str(uuid4()),
    )
    with sqlite_session_factory.begin() as session:
        session.add(run)
    return run


@pytest.mark.parametrize("owner_scope", ["matching", "other_tenant", "other_app", "missing_run"])
def test_locked_workflow_run_read_requires_complete_owner_scope(
    sqlite_session_factory: sessionmaker[Session], workflow_run: WorkflowRun, owner_scope: str
) -> None:
    repository = DifyAPISQLAlchemyWorkflowRunRepository(sqlite_session_factory)
    with sqlite_session_factory.begin() as session:
        run = repository.get_workflow_run_by_id_for_update(
            session,
            tenant_id=str(uuid4()) if owner_scope == "other_tenant" else workflow_run.tenant_id,
            app_id=str(uuid4()) if owner_scope == "other_app" else workflow_run.app_id,
            run_id=str(uuid4()) if owner_scope == "missing_run" else workflow_run.id,
        )
        if owner_scope != "matching":
            assert run is None
            return
        assert run is not None
        assert run.id == workflow_run.id
        assert run.status == WorkflowExecutionStatus.PAUSED


def test_locked_workflow_run_changes_follow_the_callers_rollback(
    sqlite_session_factory: sessionmaker[Session], workflow_run: WorkflowRun
) -> None:
    repository = DifyAPISQLAlchemyWorkflowRunRepository(sqlite_session_factory)
    with sqlite_session_factory() as session:
        session.begin()
        run = repository.get_workflow_run_by_id_for_update(
            session,
            tenant_id=workflow_run.tenant_id,
            app_id=workflow_run.app_id,
            run_id=workflow_run.id,
        )
        assert run is not None
        run.status = WorkflowExecutionStatus.STOPPED
        session.flush()
        session.rollback()

    with sqlite_session_factory() as session:
        persisted_run = session.get(WorkflowRun, workflow_run.id)
        assert persisted_run is not None
        assert persisted_run.status == WorkflowExecutionStatus.PAUSED


@pytest.mark.parametrize(
    ("pause_state", "owner_scope", "expected"),
    [
        ("active", "matching", True),
        ("resumed", "matching", False),
        ("missing", "matching", False),
        ("active", "other_tenant", False),
        ("active", "other_app", False),
        ("active", "missing_run", False),
    ],
)
def test_active_workflow_pause_requires_unresumed_pause_in_complete_owner_scope(
    sqlite_session_factory: sessionmaker[Session],
    workflow_run: WorkflowRun,
    pause_state: str,
    owner_scope: str,
    expected: bool,
) -> None:
    repository = DifyAPISQLAlchemyWorkflowRunRepository(sqlite_session_factory)
    with sqlite_session_factory() as session:
        if pause_state != "missing":
            session.add(
                WorkflowPause(
                    workflow_id=workflow_run.workflow_id,
                    workflow_run_id=workflow_run.id,
                    state_object_key="checkpoint.json",
                    resumed_at=datetime(2024, 1, 1) if pause_state == "resumed" else None,
                )
            )
            session.flush()
        assert (
            repository.has_active_workflow_pause(
                session,
                tenant_id=str(uuid4()) if owner_scope == "other_tenant" else workflow_run.tenant_id,
                app_id=str(uuid4()) if owner_scope == "other_app" else workflow_run.app_id,
                run_id=str(uuid4()) if owner_scope == "missing_run" else workflow_run.id,
            )
            is expected
        )
        session.rollback()

    with sqlite_session_factory() as session:
        assert not repository.has_active_workflow_pause(
            session,
            tenant_id=workflow_run.tenant_id,
            app_id=workflow_run.app_id,
            run_id=workflow_run.id,
        )


def _build_form_model() -> HumanInputForm:
    expiration_time = datetime(2024, 1, 1, tzinfo=UTC)
    definition = FormDefinition(
        form_content="content",
        inputs=[ParagraphInputConfig(type=FormInputType.PARAGRAPH, output_variable_name="name")],
        user_actions=[UserActionConfig(id="approve", title="Approve")],
        rendered_content="rendered",
        expiration_time=expiration_time,
        default_values={"name": "Alice"},
        node_title="Ask Name",
        display_in_ui=True,
    )
    form = HumanInputForm(
        tenant_id="tenant-1",
        app_id="app-1",
        workflow_run_id="run-1",
        node_id="node-1",
        form_definition=definition.model_dump_json(),
        rendered_content="rendered",
        expiration_time=expiration_time,
    )
    form.id = "form-1"
    return form


def _build_reason_model() -> WorkflowPauseReason:
    return WorkflowPauseReason(
        pause_id="pause-1",
        type_=PauseReasonType.HITL_REQUIRED,
        form_id="form-1",
        node_id="node-1",
    )


def _recipient(recipient_type: RecipientType, access_token: str) -> HumanInputFormRecipient:
    return HumanInputFormRecipient(
        form_id="form-1",
        delivery_id=f"delivery-{recipient_type.value}",
        recipient_type=recipient_type,
        recipient_payload="{}",
        access_token=access_token,
    )


def test_build_human_input_required_reason_prefers_standalone_web_app_token() -> None:
    reason = _build_human_input_required_reason(
        _build_reason_model(),
        _build_form_model(),
        [
            _recipient(RecipientType.BACKSTAGE, "btok"),
            _recipient(RecipientType.CONSOLE, "ctok"),
            _recipient(RecipientType.STANDALONE_WEB_APP, "wtok"),
        ],
    )

    assert reason.node_title == "Ask Name"
    assert reason.form_content == "rendered"
    assert reason.resolved_default_values == {"name": "Alice"}
    assert not hasattr(reason, "form_token")


def test_build_human_input_required_reason_falls_back_to_console_token() -> None:
    reason_model = _build_reason_model()
    reason_model.node_id = "workflow-tool-node"
    reason = _build_human_input_required_reason(
        reason_model,
        _build_form_model(),
        [
            _recipient(RecipientType.BACKSTAGE, "btok"),
            _recipient(RecipientType.CONSOLE, "ctok"),
        ],
    )

    assert reason.node_id == "workflow-tool-node"
    assert reason.actions[0].id == "approve"
    assert not hasattr(reason, "form_token")


def test_workflow_pause_reason_from_entity_persists_hitl_type_for_dify_human_input() -> None:
    reason_model = WorkflowPauseReason.from_entity(
        pause_id="pause-1",
        pause_reason=HumanInputRequired(
            form_id="form-1",
            form_content="content",
            inputs=[],
            actions=[],
            node_id="node-1",
            node_title="Ask Name",
        ),
    )

    assert reason_model.type_ == PauseReasonType.HITL_REQUIRED
    assert reason_model.form_id == "form-1"
    assert reason_model.node_id == "node-1"


def test_workflow_pause_reason_to_entity_restores_graphon_hitl_reason() -> None:
    reason_model = WorkflowPauseReason(
        pause_id="pause-1",
        type_=PauseReasonType.HITL_REQUIRED,
        form_id="form-1",
        node_id="node-1",
    )

    reason = reason_model.to_entity()

    # pyrefly: ignore[deprecated] - Legacy HITL remains supported.
    assert isinstance(reason, HitlRequired)
    assert reason.TYPE == PauseReasonType.HITL_REQUIRED
    assert reason.session_id == "form-1"
    assert reason.node_id == "node-1"


@pytest.mark.parametrize(
    "reason",
    [
        # pyrefly: ignore[deprecated] - Legacy HITL remains supported.
        HitlRequired(session_id="hitlv2:form-2", node_id="node-2", node_title="Approval"),
        HumanInputRequired(
            form_version="2", form_id="form-2", form_content="Approve", node_id="node-2", node_title="Approval"
        ),
    ],
)
# pyrefly: ignore[deprecated] - Legacy HITL remains supported.
def test_legacy_pause_reason_rejects_v2_references(reason: HitlRequired | HumanInputRequired) -> None:
    with pytest.raises(ValueError, match="only accepts HITL v1"):
        WorkflowPauseReason.from_entity(pause_id="pause-2", pause_reason=reason)


def _message(*, message_id: str, app_id: str, workflow_run_id: str, conversation_id: str) -> Message:
    message = Message(
        app_id=app_id,
        conversation_id=conversation_id,
        query="query",
        message={"role": "user", "content": "query"},
        answer="answer",
        message_unit_price=Decimal("0.0001"),
        answer_unit_price=Decimal("0.0001"),
        currency="USD",
        from_source=ConversationFromSource.API,
    )
    message.id = message_id
    message._inputs = {}
    message.workflow_run_id = workflow_run_id
    return message


def _workflow_run(*, run_id: str, tenant_id: str, status: WorkflowExecutionStatus) -> WorkflowRun:
    return WorkflowRun(
        id=run_id,
        tenant_id=tenant_id,
        app_id="app-1",
        workflow_id="workflow-1",
        type=ModelWorkflowType(WorkflowType.WORKFLOW),
        triggered_from=WorkflowRunTriggeredFrom.DEBUGGING,
        version="1",
        graph="{}",
        inputs="{}",
        status=status,
        created_by_role=CreatorUserRole.ACCOUNT,
        created_by="account-1",
    )


@pytest.mark.parametrize(
    ("tenant_id", "app_id", "workflow_run_id", "should_bind"),
    [
        ("tenant-1", "app-1", "run-1", True),
        ("tenant-2", "app-1", "run-1", False),
        ("tenant-1", "app-2", "run-1", False),
        ("tenant-1", "app-1", "missing-run", False),
    ],
)
def test_bind_workflow_task_only_binds_the_matching_run(
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
    tenant_id: str,
    app_id: str,
    workflow_run_id: str,
    should_bind: bool,
) -> None:
    run = _workflow_run(run_id="run-1", tenant_id="tenant-1", status=WorkflowExecutionStatus.RUNNING)
    other_run = _workflow_run(run_id="run-2", tenant_id="tenant-1", status=WorkflowExecutionStatus.RUNNING)
    sqlite_session.add_all([run, other_run])
    sqlite_session.commit()
    repository = DifyAPISQLAlchemyWorkflowRunRepository(session_maker=sqlite_session_factory)

    repository.bind_workflow_task(
        tenant_id=tenant_id,
        app_id=app_id,
        workflow_run_id=workflow_run_id,
        task_id="task-1",
    )

    sqlite_session.expire_all()
    assert run.task_id == ("task-1" if should_bind else None)
    assert other_run.task_id is None


def test_bind_workflow_task_preserves_the_first_binding(
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    run = _workflow_run(run_id="run-1", tenant_id="tenant-1", status=WorkflowExecutionStatus.RUNNING)
    sqlite_session.add(run)
    sqlite_session.commit()
    repository = DifyAPISQLAlchemyWorkflowRunRepository(session_maker=sqlite_session_factory)

    repository.bind_workflow_task(tenant_id="tenant-1", app_id="app-1", workflow_run_id="run-1", task_id="first-task")
    repository.bind_workflow_task(tenant_id="tenant-1", app_id="app-1", workflow_run_id="run-1", task_id="second-task")

    sqlite_session.expire_all()
    assert run.task_id == "first-task"


def test_get_message_refs_filters_by_app_and_returns_lightweight_records(
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    sqlite_session.add_all(
        [
            _message(message_id="msg-1", app_id="app-1", workflow_run_id="run-1", conversation_id="conv-1"),
            _message(message_id="msg-2", app_id="app-2", workflow_run_id="run-2", conversation_id="conv-2"),
        ]
    )
    sqlite_session.commit()
    repository = DifyAPISQLAlchemyWorkflowRunRepository(session_maker=sqlite_session_factory)

    result = repository.get_message_refs(
        app_id="app-1",
        workflow_run_ids=["run-1", "run-2"],
    )

    assert result == {
        "run-1": WorkflowRunMessageRef(message_id="msg-1", conversation_id="conv-1"),
    }


def test_get_pause_record_scopes_the_workflow_run_to_the_workspace(
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    sqlite_session.add(make_app(app_id="app-1", tenant_id="tenant-1"))
    sqlite_session.add(
        _workflow_run(
            run_id="run-1",
            tenant_id="tenant-1",
            status=WorkflowExecutionStatus.SUCCEEDED,
        )
    )
    sqlite_session.commit()
    repository = DifyAPISQLAlchemyWorkflowRunRepository(session_maker=sqlite_session_factory)

    assert repository.get_pause_record(sqlite_session, workspace_id="tenant-2", workflow_run_id="run-1") is None
    assert repository.get_pause_record(
        sqlite_session,
        workspace_id="tenant-1",
        workflow_run_id="run-1",
    ) == WorkflowRunPauseRecord(
        status=WorkflowExecutionStatus.SUCCEEDED,
        pause=None,
    )


@pytest.mark.parametrize("state", ["active", "frozen", "shadow"])
def test_console_pause_record_withholds_restricted_application_checkpoints(
    sqlite_session: Session, sqlite_session_factory: sessionmaker[Session], state: str
) -> None:
    run = _workflow_run(run_id="run", tenant_id="tenant-1", status=WorkflowExecutionStatus.PAUSED)
    parent = make_app(app_id=run.app_id, tenant_id=run.tenant_id)
    repository = DifyAPISQLAlchemyWorkflowRunRepository(session_maker=sqlite_session_factory)
    sqlite_session.add(run)
    sqlite_session.commit()
    assert repository.get_pause_record(sqlite_session, workspace_id=run.tenant_id, workflow_run_id=run.id) is None
    policy = ResourcePolicyExtend(
        app_id=run.app_id, tenant_id=run.tenant_id, state=state, mode="all", revision=1, updated_by=run.created_by
    )
    sqlite_session.add_all([parent, policy])
    sqlite_session.commit()
    result = repository.get_pause_record(sqlite_session, workspace_id=run.tenant_id, workflow_run_id=run.id)
    assert (result is not None) == (state == "shadow")
    run.type = ModelWorkflowType.RAG_PIPELINE
    run.app_id = "pipeline"
    sqlite_session.commit()
    assert repository.get_pause_record(sqlite_session, workspace_id=run.tenant_id, workflow_run_id=run.id) is not None


def test_get_pause_record_returns_run_bound_checkpoint(
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_run = _workflow_run(
        run_id="run-1",
        tenant_id="tenant-1",
        status=WorkflowExecutionStatus.PAUSED,
    )
    pause = WorkflowPause(
        workflow_id=workflow_run.workflow_id,
        workflow_run_id=workflow_run.id,
        state_object_key="pause-state",
    )
    pause.id = "pause-1"
    sqlite_session.add_all(
        [make_app(app_id=workflow_run.app_id, tenant_id=workflow_run.tenant_id), workflow_run, pause]
    )
    sqlite_session.commit()
    repository = DifyAPISQLAlchemyWorkflowRunRepository(session_maker=sqlite_session_factory)

    monkeypatch.setattr("repositories.sqlalchemy_api_workflow_run_repository.storage.load", lambda _key: b"checkpoint")
    result = repository.get_pause_record(sqlite_session, workspace_id="tenant-1", workflow_run_id="run-1")

    assert result is not None
    assert result.status == WorkflowExecutionStatus.PAUSED
    assert result.pause is not None
    assert result.pause.id == pause.id
    assert result.pause.workflow_execution_id == workflow_run.id
    assert result.pause.paused_at == pause.created_at
    assert result.pause.get_state() == b"checkpoint"


def test_delete_workflow_pause_deletes_record_when_state_object_delete_fails(
    caplog: pytest.LogCaptureFixture,
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    pause_model = WorkflowPause(
        workflow_id="workflow-1",
        workflow_run_id="run-1",
        state_object_key="workflow-state.json",
    )
    pause_model.id = "pause-1"
    sqlite_session.add(pause_model)
    sqlite_session.commit()
    pause_entity = _PrivateWorkflowPauseEntity(pause_model=pause_model)
    repository = DifyAPISQLAlchemyWorkflowRunRepository(sqlite_session_factory)

    with (
        patch(
            "repositories.sqlalchemy_api_workflow_run_repository.storage.delete",
            side_effect=PermissionError("DeleteObject denied"),
        ) as delete_state_object,
        caplog.at_level(logging.ERROR, logger="repositories.sqlalchemy_api_workflow_run_repository"),
    ):
        repository.delete_workflow_pause(pause_entity)

    delete_state_object.assert_called_once_with(pause_model.state_object_key)
    sqlite_session.expire_all()
    assert sqlite_session.get(WorkflowPause, "pause-1") is None
    assert "workflow_run_id=run-1" in caplog.text
    assert "object_key=workflow-state.json" in caplog.text
    assert caplog.records[-1].exc_info is not None


def test_replacing_pause_keeps_old_blob_when_commit_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    run = _workflow_run(run_id="run-1", tenant_id="tenant-1", status=WorkflowExecutionStatus.PAUSED)
    old_pause = WorkflowPause(workflow_id=run.workflow_id, workflow_run_id=run.id, state_object_key="old-state")
    sqlite_session.add_all([run, old_pause])
    sqlite_session.commit()
    pause_storage = _PauseStateStorage({"old-state": b"old"})
    monkeypatch.setattr("repositories.sqlalchemy_api_workflow_run_repository.storage.save", pause_storage.save)
    monkeypatch.setattr("repositories.sqlalchemy_api_workflow_run_repository.storage.delete", pause_storage.delete)
    repository = DifyAPISQLAlchemyWorkflowRunRepository(sqlite_session_factory)
    failed = False

    def fail_before_commit(_session: Session) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise RuntimeError("commit rejected")

    event.listen(sqlite_session_factory.class_, "before_commit", fail_before_commit)
    try:
        with pytest.raises(RuntimeError, match="commit rejected"):
            repository.create_workflow_pause(run.id, "account-1", "{}", [])
    finally:
        event.remove(sqlite_session_factory.class_, "before_commit", fail_before_commit)

    with sqlite_session_factory() as verifier:
        persisted = verifier.scalar(select(WorkflowPause).where(WorkflowPause.workflow_run_id == run.id))
        assert persisted is not None
        assert persisted.state_object_key == "old-state"
    assert pause_storage.saved_keys
    assert pause_storage.objects == {"old-state": b"old"}
    assert pause_storage.deleted_keys == pause_storage.saved_keys


def test_replacing_pause_preserves_published_blob_when_commit_reports_failure(
    monkeypatch: pytest.MonkeyPatch,
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    run = _workflow_run(run_id="run-1", tenant_id="tenant-1", status=WorkflowExecutionStatus.PAUSED)
    old_pause = WorkflowPause(workflow_id=run.workflow_id, workflow_run_id=run.id, state_object_key="old-state")
    sqlite_session.add_all([run, old_pause])
    sqlite_session.commit()
    pause_storage = _PauseStateStorage({"old-state": b"old"})
    monkeypatch.setattr("repositories.sqlalchemy_api_workflow_run_repository.storage.save", pause_storage.save)
    monkeypatch.setattr("repositories.sqlalchemy_api_workflow_run_repository.storage.delete", pause_storage.delete)
    repository = DifyAPISQLAlchemyWorkflowRunRepository(sqlite_session_factory)
    failed = False

    def fail_after_commit(_session: Session) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise RuntimeError("commit result lost")

    event.listen(sqlite_session_factory.class_, "after_commit", fail_after_commit)
    try:
        with pytest.raises(RuntimeError, match="commit result lost"):
            repository.create_workflow_pause(run.id, "account-1", "{}", [])
    finally:
        event.remove(sqlite_session_factory.class_, "after_commit", fail_after_commit)

    with sqlite_session_factory() as verifier:
        persisted = verifier.scalar(select(WorkflowPause).where(WorkflowPause.workflow_run_id == run.id))
        assert persisted is not None
        assert persisted.state_object_key != "old-state"
        published_key = persisted.state_object_key
    assert pause_storage.objects == {published_key: b"{}"}
    assert pause_storage.deleted_keys == ["old-state"]


def test_replacing_pause_preserves_new_blob_when_commit_result_cannot_be_verified(
    monkeypatch: pytest.MonkeyPatch,
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    run = _workflow_run(run_id="run-1", tenant_id="tenant-1", status=WorkflowExecutionStatus.PAUSED)
    old_pause = WorkflowPause(workflow_id=run.workflow_id, workflow_run_id=run.id, state_object_key="old-state")
    sqlite_session.add_all([run, old_pause])
    sqlite_session.commit()
    pause_storage = _PauseStateStorage({"old-state": b"old"})
    monkeypatch.setattr("repositories.sqlalchemy_api_workflow_run_repository.storage.save", pause_storage.save)
    monkeypatch.setattr("repositories.sqlalchemy_api_workflow_run_repository.storage.delete", pause_storage.delete)
    repository = DifyAPISQLAlchemyWorkflowRunRepository(sqlite_session_factory)
    engine = sqlite_session.get_bind()
    commit_failed = False

    def fail_before_commit(_session: Session) -> None:
        nonlocal commit_failed
        if not commit_failed:
            commit_failed = True
            raise RuntimeError("commit result unknown")

    def fail_verification(_connection, _cursor, statement: str, _parameters, _context, _executemany) -> None:
        if commit_failed and "workflow_pauses" in statement.lower():
            raise RuntimeError("database unavailable")

    event.listen(sqlite_session_factory.class_, "before_commit", fail_before_commit)
    event.listen(engine, "before_cursor_execute", fail_verification)
    try:
        with pytest.raises(RuntimeError, match="commit result unknown"):
            repository.create_workflow_pause(run.id, "account-1", "{}", [])
    finally:
        event.remove(sqlite_session_factory.class_, "before_commit", fail_before_commit)
        event.remove(engine, "before_cursor_execute", fail_verification)

    with sqlite_session_factory() as verifier:
        persisted = verifier.scalar(select(WorkflowPause).where(WorkflowPause.workflow_run_id == run.id))
        assert persisted is not None
        assert persisted.state_object_key == "old-state"
    assert len(pause_storage.saved_keys) == 1
    assert pause_storage.objects == {"old-state": b"old", pause_storage.saved_keys[0]: b"{}"}
    assert pause_storage.deleted_keys == []


def test_delete_pause_keeps_blob_when_commit_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    pause_model = WorkflowPause(
        workflow_id="workflow-1",
        workflow_run_id="run-1",
        state_object_key="pause-state",
    )
    pause_model.id = "pause-1"
    sqlite_session.add(pause_model)
    sqlite_session.commit()
    pause_entity = _PrivateWorkflowPauseEntity(pause_model=pause_model)
    pause_storage = _PauseStateStorage({"pause-state": b"state"})
    monkeypatch.setattr("repositories.sqlalchemy_api_workflow_run_repository.storage.delete", pause_storage.delete)
    repository = DifyAPISQLAlchemyWorkflowRunRepository(sqlite_session_factory)
    failed = False

    def fail_before_commit(_session: Session) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise RuntimeError("commit rejected")

    event.listen(sqlite_session_factory.class_, "before_commit", fail_before_commit)
    try:
        with pytest.raises(RuntimeError, match="commit rejected"):
            repository.delete_workflow_pause(pause_entity)
    finally:
        event.remove(sqlite_session_factory.class_, "before_commit", fail_before_commit)

    with sqlite_session_factory() as verifier:
        assert verifier.get(WorkflowPause, pause_model.id) is not None
    assert pause_storage.objects == {"pause-state": b"state"}
    assert pause_storage.deleted_keys == []


def _app_run(
    *,
    tenant_id: str,
    app_id: str,
    status: WorkflowExecutionStatus,
    created_at: datetime,
    triggered_from: WorkflowRunTriggeredFrom = WorkflowRunTriggeredFrom.APP_RUN,
) -> WorkflowRun:
    run = _workflow_run(run_id=str(uuid4()), tenant_id=tenant_id, status=status)
    run.app_id = app_id
    run.triggered_from = triggered_from
    run.created_at = created_at
    return run


def test_app_run_stats_scope_runs_by_app_tenant_source_and_window(
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    since = datetime(2026, 10, 14, 12)
    sqlite_session.add_all(
        [
            _app_run(tenant_id="t-1", app_id="a-1", status=WorkflowExecutionStatus.SUCCEEDED, created_at=since),
            _app_run(
                tenant_id="t-1",
                app_id="a-1",
                status=WorkflowExecutionStatus.FAILED,
                created_at=datetime(2026, 10, 14, 13),
                triggered_from=WorkflowRunTriggeredFrom.WEBHOOK,
            ),
            # Before the window: neither counted nor newer than a-1's windowed runs.
            _app_run(
                tenant_id="t-1", app_id="a-1", status=WorkflowExecutionStatus.FAILED, created_at=datetime(2026, 1, 1)
            ),
            # Before the window: only the last-run lookup sees it.
            _app_run(
                tenant_id="t-1", app_id="a-2", status=WorkflowExecutionStatus.SUCCEEDED, created_at=datetime(2026, 1, 1)
            ),
            # Excluded source, even though it is the newest run.
            _app_run(
                tenant_id="t-1",
                app_id="a-2",
                status=WorkflowExecutionStatus.FAILED,
                created_at=datetime(2026, 10, 15),
                triggered_from=WorkflowRunTriggeredFrom.DEBUGGING,
            ),
            # Another tenant's run for a requested app id is not that app's run.
            _app_run(
                tenant_id="t-2", app_id="a-1", status=WorkflowExecutionStatus.FAILED, created_at=datetime(2026, 10, 15)
            ),
        ]
    )
    sqlite_session.commit()
    repository = DifyAPISQLAlchemyWorkflowRunRepository(session_maker=sqlite_session_factory)
    apps = {"a-1": "t-1", "a-2": "t-1"}
    sources = [WorkflowRunTriggeredFrom.APP_RUN, WorkflowRunTriggeredFrom.WEBHOOK]

    assert repository.get_stats_by_app_ids(apps, sources, since) == {
        "a-1": AppWorkflowRunStats(
            status_counts={WorkflowExecutionStatus.SUCCEEDED: 1, WorkflowExecutionStatus.FAILED: 1},
            last_created_at=datetime(2026, 10, 14, 13),
        ),
        # Only runs before the window: no counts, but still the newest run time.
        "a-2": AppWorkflowRunStats(status_counts={}, last_created_at=datetime(2026, 1, 1)),
    }
    assert repository.get_stats_by_app_ids({}, sources, since) == {}


@pytest.mark.parametrize(
    ("tenant_id", "app_id", "owner", "stopped"),
    [
        ("tenant-1", "app-1", None, True),
        ("tenant-1", "app-1", (CreatorUserRole.ACCOUNT, "account-1"), True),
        ("tenant-2", "app-1", None, False),
        ("tenant-1", "app-2", None, False),
    ],
)
def test_stop_paused_task_is_scoped_and_invalidates_pause_and_forms(
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
    tenant_id: str,
    app_id: str,
    owner: tuple[CreatorUserRole, str] | None,
    stopped: bool,
) -> None:
    run = _workflow_run(run_id="run-1", tenant_id="tenant-1", status=WorkflowExecutionStatus.PAUSED)
    run.task_id = "task-1"
    pause = WorkflowPause(workflow_id=run.workflow_id, workflow_run_id=run.id, state_object_key="state")
    form = _build_form_model()
    message = _message(message_id="message-1", app_id="app-1", workflow_run_id=run.id, conversation_id="conv-1")
    foreign_message = _message(message_id="message-2", app_id="app-2", workflow_run_id=run.id, conversation_id="conv-2")
    message.status = foreign_message.status = MessageStatus.PAUSED
    sqlite_session.add_all([run, pause, form, message, foreign_message])
    sqlite_session.commit()
    repository = DifyAPISQLAlchemyWorkflowRunRepository(sqlite_session_factory)
    prior_pause = repository.get_workflow_pause(run.id)
    assert prior_pause is not None
    with patch("repositories.sqlalchemy_api_workflow_run_repository.storage.delete") as delete_state:
        result = repository.stop_paused_workflow_task(tenant_id=tenant_id, app_id=app_id, task_id="task-1", owner=owner)
    sqlite_session.expire_all()
    assert (result is not None) is stopped
    if stopped:
        assert run.status == WorkflowExecutionStatus.STOPPED
        assert run.finished_at is not None
        assert form.status == HumanInputFormStatus.EXPIRED
        assert message.status == MessageStatus.NORMAL
        assert repository.get_workflow_pause(run.id) is None
        delete_state.assert_called_once_with("state")
        cancellation_resets: list[None] = []
        with pytest.raises(WorkflowRunNotPausedError):
            repository.resume_workflow_pause(
                run.id, prior_pause, before_resume=lambda: cancellation_resets.append(None)
            )
        assert cancellation_resets == []
        retried = repository.stop_paused_workflow_task(
            tenant_id=tenant_id, app_id=app_id, task_id="task-1", owner=owner
        )
        assert retried is not None
        assert retried.status == WorkflowExecutionStatus.STOPPED
    else:
        assert run.status == WorkflowExecutionStatus.PAUSED
        assert form.status == HumanInputFormStatus.WAITING
        assert message.status == MessageStatus.PAUSED
        delete_state.assert_not_called()
    assert foreign_message.status == MessageStatus.PAUSED


@pytest.mark.parametrize("owner", [(CreatorUserRole.ACCOUNT, "other-user"), (CreatorUserRole.END_USER, "account-1")])
def test_paused_task_cannot_be_stopped_by_another_user_or_role(
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
    owner: tuple[CreatorUserRole, str],
) -> None:
    run = _workflow_run(run_id="run-1", tenant_id="tenant-1", status=WorkflowExecutionStatus.PAUSED)
    run.task_id = "task-1"
    pause = WorkflowPause(workflow_id=run.workflow_id, workflow_run_id=run.id, state_object_key="state")
    sqlite_session.add_all([run, pause])
    sqlite_session.commit()
    repository = DifyAPISQLAlchemyWorkflowRunRepository(sqlite_session_factory)
    with pytest.raises(WorkflowTaskOwnerMismatchError):
        repository.stop_paused_workflow_task(tenant_id="tenant-1", app_id="app-1", task_id="task-1", owner=owner)
    sqlite_session.expire_all()
    assert run.status == WorkflowExecutionStatus.PAUSED


def test_stop_after_resume_leaves_running_task_to_the_engine(
    sqlite_session: Session, sqlite_session_factory: sessionmaker[Session]
) -> None:
    run = _workflow_run(run_id="run-1", tenant_id="tenant-1", status=WorkflowExecutionStatus.PAUSED)
    run.task_id = "task-1"
    pause = WorkflowPause(workflow_id=run.workflow_id, workflow_run_id=run.id, state_object_key="state")
    sqlite_session.add_all([run, pause])
    sqlite_session.commit()
    repository = DifyAPISQLAlchemyWorkflowRunRepository(sqlite_session_factory)
    entity = repository.get_workflow_pause(run.id)
    assert entity is not None
    cancellation_resets: list[None] = []
    repository.resume_workflow_pause(run.id, entity, before_resume=lambda: cancellation_resets.append(None))
    with pytest.raises(WorkflowRunNotPausedError):
        repository.resume_workflow_pause(run.id, entity, before_resume=lambda: cancellation_resets.append(None))
    assert cancellation_resets == [None]
    admitted = repository.stop_paused_workflow_task(tenant_id="tenant-1", app_id="app-1", task_id="task-1", owner=None)
    assert admitted is not None
    assert admitted.status == WorkflowExecutionStatus.RUNNING
    sqlite_session.expire_all()
    assert run.status == WorkflowExecutionStatus.RUNNING


def seed_workflow_account_statistics(session_factory: sessionmaker[Session]) -> None:
    """Include legacy/unowned runs and intentionally mismatched ownership scopes."""
    with session_factory() as session:
        session.add_all(
            [
                App(
                    id="app-1",
                    tenant_id="tenant-1",
                    name="Workflow statistics",
                    mode=AppMode.WORKFLOW,
                    enable_site=True,
                    enable_api=True,
                ),
                App(
                    id="app-2",
                    tenant_id="tenant-2",
                    name="Other workspace",
                    mode=AppMode.WORKFLOW,
                    enable_site=True,
                    enable_api=True,
                ),
            ]
        )
        cases = [
            # id, actor, terminal, tokens, run tenant/app, owner tenant/app, day, source
            ("a1", "account-1", "shared-user", 10, "tenant-1", "app-1", "tenant-1", "app-1", 2, "app-run"),
            ("a2", "account-1", "shared-user", 10, "tenant-1", "app-1", "tenant-1", "app-1", 2, "app-run"),
            ("b", "account-2", "shared-user", 30, "tenant-1", "app-1", "tenant-1", "app-1", 2, "app-run"),
            ("missing", None, "legacy", 40, "tenant-1", "app-1", "tenant-1", "app-1", 2, "app-run"),
            ("null", None, "anonymous", 50, "tenant-1", "app-1", "tenant-1", "app-1", 2, "app-run"),
            ("bad-tenant", "account-1", "wrong-tenant", 60, "tenant-1", "app-1", "tenant-2", "app-1", 2, "app-run"),
            ("bad-app", "account-1", "wrong-app", 70, "tenant-1", "app-1", "tenant-1", "app-2", 2, "app-run"),
            ("other-tenant", "account-1", "other", 80, "tenant-2", "app-1", "tenant-2", "app-1", 2, "app-run"),
            ("other-app", "account-1", "other", 90, "tenant-1", "app-2", "tenant-1", "app-2", 2, "app-run"),
            ("debug", "account-1", "debug", 100, "tenant-1", "app-1", "tenant-1", "app-1", 2, "debugging"),
            ("before", "account-1", "shared-user", 110, "tenant-1", "app-1", "tenant-1", "app-1", 1, "app-run"),
            ("end", "account-1", "shared-user", 120, "tenant-1", "app-1", "tenant-1", "app-1", 3, "app-run"),
        ]
        for run_id, actor, terminal, tokens, tenant, app_id, owner_tenant, owner_app, day, source in cases:
            run = _workflow_run(run_id=run_id, tenant_id=tenant, status=WorkflowExecutionStatus.SUCCEEDED)
            run.app_id = app_id
            run.created_by_role = CreatorUserRole.END_USER
            run.created_by = terminal
            run.created_at = datetime(2024, 1, day)
            run.finished_at = None if run_id == "a2" else datetime(2024, 1, day, 1)
            run.total_tokens = tokens
            run.triggered_from = WorkflowRunTriggeredFrom(source)
            session.add(run)
            if run_id != "missing":
                session.add(
                    WorkflowRunAccountExtend(
                        workflow_run_id=run_id, tenant_id=owner_tenant, app_id=owner_app, from_account_id=actor
                    )
                )
        session.commit()


def sqlite_workflow_statistic_repository(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> DifyAPISQLAlchemyWorkflowRunRepository:
    """Adapt only SQLite date/AVG result types; execute production filtering SQL."""
    monkeypatch.setattr(statistic_repository_module, "convert_datetime_to_date", lambda field: f"DATE({field})")

    @contextmanager
    def statistic_session() -> Generator[SimpleNamespace]:
        with session_factory() as session:

            def execute(statement: TextClause, parameters: dict[str, object]) -> list[SimpleNamespace]:
                result = session.execute(statement, parameters)
                if "AVG(sub.interactions)" in str(statement):
                    return [
                        SimpleNamespace(date=row.date, interactions=Decimal(str(row.interactions))) for row in result
                    ]
                return [SimpleNamespace(**{str(key): value for key, value in row._mapping.items()}) for row in result]

            yield SimpleNamespace(execute=execute)

    # This test adapter implements the context-manager/execute subset used by
    # these raw SQL methods and preserves the production PostgreSQL AVG type.
    return DifyAPISQLAlchemyWorkflowRunRepository(session_maker=cast(sessionmaker[Session], statistic_session))


@pytest.mark.parametrize(
    ("method", "metric", "expected_a", "expected_b", "expected_all"),
    [
        ("get_daily_runs_statistics", "runs", 2, 1, 7),
        ("get_daily_token_cost_statistics", "token_count", 20, 30, 270),
        ("get_average_app_interaction_statistics", "interactions", 2.0, 1.0, 1.4),
    ],
)
def test_workflow_statistics_account_scope(
    sqlite_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    metric: str,
    expected_a: float,
    expected_b: float,
    expected_all: float,
) -> None:
    seed_workflow_account_statistics(sqlite_session_factory)
    repository = sqlite_workflow_statistic_repository(sqlite_session_factory, monkeypatch)
    query = getattr(repository, method)
    arguments = {
        "tenant_id": "tenant-1",
        "app_id": "app-1",
        "triggered_from": WorkflowRunTriggeredFrom.APP_RUN,
        "start_date": datetime(2024, 1, 2),
        "end_date": datetime(2024, 1, 3),
    }
    for actor, expected in [("account-1", expected_a), ("account-2", expected_b), (None, expected_all)]:
        assert query(**arguments, account_id=actor) == [{"date": "2024-01-02", metric: expected}]
    assert query(**arguments) == [{"date": "2024-01-02", metric: expected_all}]
    assert query(**arguments, account_id="unknown") == []
    assert query(**arguments, account_id="account-1' OR '1'='1") == []
    arguments.pop("start_date")
    arguments.pop("end_date")
    assert sorted(row["date"] for row in query(**arguments, account_id="account-1")) == [
        "2024-01-01",
        "2024-01-02",
        "2024-01-03",
    ]
    assert [row["date"] for row in query(**arguments, account_id="account-2")] == ["2024-01-02"]


def test_workflow_daily_terminals_remain_app_wide(
    sqlite_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_workflow_account_statistics(sqlite_session_factory)
    repository = sqlite_workflow_statistic_repository(sqlite_session_factory, monkeypatch)
    assert repository.get_daily_terminals_statistics(
        tenant_id="tenant-1",
        app_id="app-1",
        triggered_from=WorkflowRunTriggeredFrom.APP_RUN,
        start_date=datetime(2024, 1, 2),
        end_date=datetime(2024, 1, 3),
    ) == [{"date": "2024-01-02", "terminal_count": 5}]
