import json

import pytest
from flask import Flask
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

from core.app.apps.workflow.app_generator import WorkflowAppGenerator
from core.app.entities.app_invoke_entities import AppBillingIdentity, InvokeFrom
from enums.account import TenantAccountRole
from enums.creator import CreatorUserRole
from graphon.enums import WorkflowExecutionStatus
from models.account import Tenant, TenantAccountJoin
from models.model import App, AppMode, EndUser
from models.resource_access_extend import ResourceBindingExtend, ResourcePolicyExtend
from models.workflow import WorkflowPause, WorkflowRun, WorkflowType
from models.workflow_account_extend import WorkflowRunAccountExtend
from services.webapp_actor_extend import admitted_webapp_actor
from tasks.app_generate.workflow_execute_task import AppExecutionParams, _AppRunner, _resume_app_execution
from tests.helpers.unit.model_factories import make_end_user, make_tenant
from tests.unit_tests.core.workflow.knowledge_retrieval_test_utils import make_knowledge_retriever
from tests.unit_tests.tasks.app_generate import test_workflow_execute_task as worker

response_publisher = worker.response_publisher


def _authorize(session: Session) -> ResourceBindingExtend:
    member = TenantAccountJoin(
        tenant_id="tenant-id", account_id="account-id", role=TenantAccountRole.NORMAL, current=True
    )
    policy = ResourcePolicyExtend(
        tenant_id=member.tenant_id, app_id="app-id", mode="selected", state="active", revision=1, updated_by="owner"
    )
    grant = ResourceBindingExtend(
        tenant_id=member.tenant_id,
        app_id=policy.app_id,
        account_id=member.account_id,
        membership_id=member.id,
        template="user",
    )
    session.add_all([member, policy, grant])
    return grant


def _web_user() -> EndUser:
    user = make_end_user(tenant_id="tenant-id", app_id="app-id", end_user_id="end-user-id", is_anonymous=False)
    user.account_id = "account-id"
    return user


def test_queued_openapi_billing_must_match_the_reloaded_account(
    app: Flask, sqlite_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    model = worker._make_app()
    model.mode = AppMode.WORKFLOW
    workflow = worker._make_workflow()
    workflow.type = WorkflowType.WORKFLOW
    workflow.version = "published"
    user = worker._make_account()
    with sqlite_session_factory.begin() as session:
        session.add_all([make_tenant(tenant_id=model.tenant_id), model, workflow, user])
    params = AppExecutionParams.new(
        model,
        workflow,
        user,
        {"inputs": {}},
        InvokeFrom.OPENAPI,
        streaming=False,
        billing=AppBillingIdentity(payer_account_id=user.id),
    )

    def generate(_self: WorkflowAppGenerator, **kwargs: object) -> object:
        return kwargs["billing"]

    monkeypatch.setattr(WorkflowAppGenerator, "generate", generate)
    with app.app_context():
        runner = _AppRunner(sqlite_session_factory, params, knowledge_retrieval=make_knowledge_retriever())
        assert runner.run() == params.billing
        forged = params.model_copy(update={"billing": AppBillingIdentity(payer_account_id="another-account")})
        with pytest.raises(ValueError, match="Billing identity"):
            _AppRunner(sqlite_session_factory, forged, knowledge_retrieval=make_knowledge_retriever()).run()


def test_queued_webapp_rechecks_admitted_account_after_roundtrip_and_revocation(
    app: Flask, sqlite_engine: Engine, sqlite_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    model = worker._make_app(tenant_id="tenant-id")
    model.mode = AppMode.WORKFLOW
    workflow = worker._make_workflow(tenant_id=model.tenant_id)
    workflow.type = WorkflowType.WORKFLOW
    workflow.version = "published"
    user = _web_user()
    with sqlite_session_factory.begin() as session:
        session.add_all([make_tenant(tenant_id=model.tenant_id), model, workflow, user, worker._make_account()])
        grant = _authorize(session)

    with admitted_webapp_actor(model.id, user.id, user.account_id):
        params = AppExecutionParams.new(
            model,
            workflow,
            user,
            {"inputs": {}, "web_account_id": user.account_id},
            InvokeFrom.WEB_APP,
            streaming=False,
            billing=AppBillingIdentity(payer_account_id="account-id"),
        )
        serialized = params.model_dump_json()

    calls: list[str] = []

    def generate(_self: WorkflowAppGenerator, **kwargs: object) -> str:
        # A worker can run for minutes. Policy reads must not hold a pool slot for that duration.
        assert isinstance(sqlite_engine.pool, QueuePool)
        assert sqlite_engine.pool.checkedout() == 0
        actor = kwargs["user"]
        assert isinstance(actor, EndUser)
        calls.append(actor.id)
        return "generated"

    def consume(payload: str) -> object:
        args = AppExecutionParams.model_validate_json(payload)
        assert args.connection_context is None
        with app.app_context():
            return _AppRunner(sqlite_session_factory, args, knowledge_retrieval=make_knowledge_retriever()).run()

    monkeypatch.setattr(WorkflowAppGenerator, "generate", generate)
    assert consume(serialized) == "generated"
    with sqlite_session_factory.begin() as session:
        session.get_one(Tenant, model.tenant_id).custom_config = '{"dify_plus_monthly_limit_usd":"0"}'
    with pytest.raises(PermissionError):
        consume(serialized)
    with sqlite_session_factory.begin() as session:
        session.get_one(Tenant, model.tenant_id).custom_config = None
    # Old queue entries had billing and user-controlled inputs but no verified actor.
    with pytest.raises(PermissionError):
        consume(params.model_dump_json(exclude={"web_account_id"}))
    with pytest.raises(PermissionError):
        consume(params.model_copy(update={"invoke_from": InvokeFrom.SERVICE_API}).model_dump_json())
    with sqlite_session_factory.begin() as session:
        session.get_one(TenantAccountJoin, grant.membership_id).current = False
    with pytest.raises(PermissionError):
        consume(serialized)
    with sqlite_session_factory.begin() as session:
        session.get_one(TenantAccountJoin, grant.membership_id).current = True
        session.get_one(EndUser, user.id).account_id = None
    with pytest.raises(PermissionError):
        consume(serialized)
    with sqlite_session_factory.begin() as session:
        session.get_one(EndUser, user.id).account_id = "account-id"
        session.delete(grant)
    with pytest.raises(PermissionError):
        consume(serialized)
    assert calls == [user.id]
    assert isinstance(sqlite_engine.pool, QueuePool)
    assert sqlite_engine.pool.checkedout() == 0


def test_queue_revocation_ends_stream_without_echoing_inputs_or_creator(
    app: Flask, sqlite_session_factory: sessionmaker[Session], response_publisher: worker._ResponsePublisher
) -> None:
    model = worker._make_app(tenant_id="tenant-id")
    workflow = worker._make_workflow(tenant_id=model.tenant_id)
    user = worker._make_account()
    with sqlite_session_factory.begin() as session:
        session.add_all([make_tenant(tenant_id=model.tenant_id), model, workflow, user])
        grant = _authorize(session)
    pending = AppExecutionParams.new(
        model, workflow, user, {"inputs": {"prompt": "private prompt"}}, InvokeFrom.EXPLORE, streaming=True
    ).model_dump_json()
    with sqlite_session_factory.begin() as session:
        session.delete(grant)
    runner = _AppRunner(
        sqlite_session_factory,
        AppExecutionParams.model_validate_json(pending),
        knowledge_retrieval=make_knowledge_retriever(),
    )
    with app.app_context(), pytest.raises(PermissionError):
        runner.run()
    started, finished = [json.loads(payload) for payload in response_publisher.attempts]
    assert started["event"] == "workflow_started"
    assert started["data"]["inputs"] == {}
    assert finished["event"] == "workflow_finished"
    assert finished["data"]["status"] == "failed"
    assert finished["data"]["created_by"] == {}
    assert not finished["data"]["outputs"]
    assert b"private prompt" not in b"".join(response_publisher.attempts)


def test_resume_uses_original_webapp_account_without_personal_connections(
    sqlite_engine: Engine, sqlite_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    entity = worker._build_workflow_generate_entity(stream=False)
    user = _web_user()
    entity.user_id = user.id
    calls = worker._pause_run(monkeypatch, sqlite_engine, sqlite_session_factory, entity)
    with sqlite_session_factory.begin() as session:
        _authorize(session)
        session.add(user)
        session.get_one(App, "app-id").mode = AppMode.WORKFLOW
        run = session.get_one(WorkflowRun, "run-id")
        run.created_by_role = CreatorUserRole.END_USER
        run.created_by = user.id
        session.add(
            WorkflowRunAccountExtend(
                workflow_run_id=run.id, tenant_id=run.tenant_id, app_id=run.app_id, from_account_id=user.account_id
            )
        )
    with admitted_webapp_actor("app-id", user.id, "other-account"):
        _resume_app_execution({"workflow_run_id": "run-id"}, knowledge_retrieval=make_knowledge_retriever())
    worker._assert_run_claimed(sqlite_session_factory, claimed=True)
    assert [name for name, _ in calls] == ["clear", "workflow"]
    actor = calls[1][1]["user"]
    assert isinstance(actor, EndUser)
    assert actor.id == user.id


@pytest.mark.parametrize("reason", ["revoked", "unknown_actor", "machine"])
def test_resume_denial_is_terminal_and_never_claims_pause_or_uses_resumer(
    sqlite_engine: Engine,
    sqlite_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    response_publisher: worker._ResponsePublisher,
    reason: str,
) -> None:
    entity = worker._build_workflow_generate_entity(stream=True)
    user = _web_user()
    entity.user_id = user.id
    entity.extras["payer_account_id"] = "resumer"
    if reason == "machine":
        entity.invoke_from = InvokeFrom.SERVICE_API
    calls = worker._pause_run(monkeypatch, sqlite_engine, sqlite_session_factory, entity)
    monkeypatch.setattr("repositories.sqlalchemy_api_workflow_run_repository.storage.delete", lambda _key: None)
    with sqlite_session_factory.begin() as session:
        grant = _authorize(session)
        resumer = TenantAccountJoin(
            tenant_id=grant.tenant_id, account_id="resumer", role=TenantAccountRole.OWNER, current=True
        )
        session.add_all(
            [
                worker._make_account(account_id=resumer.account_id),
                resumer,
                ResourceBindingExtend(
                    tenant_id=resumer.tenant_id,
                    app_id=grant.app_id,
                    account_id=resumer.account_id,
                    membership_id=resumer.id,
                    template="inherit",
                ),
            ]
        )
        session.add(user)
        session.get_one(App, "app-id").mode = AppMode.WORKFLOW
        run = session.get_one(WorkflowRun, "run-id")
        run.created_by_role = CreatorUserRole.END_USER
        run.created_by = user.id
        assert run.connection_context is None
        run.outputs = json.dumps({"partial": "private run output"})
        if reason == "revoked":
            session.add(
                WorkflowRunAccountExtend(
                    workflow_run_id=run.id, tenant_id=run.tenant_id, app_id=run.app_id, from_account_id=user.account_id
                )
            )
            grant.template = "deny"
    with admitted_webapp_actor("app-id", user.id, "resumer"):
        for _ in range(2):
            _resume_app_execution(
                {"workflow_run_id": "run-id", "account_id": "resumer"},
                knowledge_retrieval=make_knowledge_retriever(),
            )
    assert not calls
    with sqlite_session_factory() as session:
        failed = session.get_one(WorkflowRun, "run-id")
        assert failed.status == WorkflowExecutionStatus.FAILED
        assert failed.finished_at is not None
        assert session.scalar(select(WorkflowPause.id)) is None
    payload = response_publisher.get_nowait()
    assert b"private run output" not in payload
    assert user.session_id.encode() not in payload
    event = json.loads(payload)
    assert event["event"] == "workflow_finished"
    assert event["data"]["status"] == "failed"
    assert not event["data"]["outputs"]
    assert not event["data"]["files"]
    assert not event["data"]["created_by"]
    assert response_publisher.empty()
    assert isinstance(sqlite_engine.pool, QueuePool)
    assert sqlite_engine.pool.checkedout() == 0
