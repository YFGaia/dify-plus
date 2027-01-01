"""M04 regression gates. External model, Redis and Celery I/O are replaced; hooks run real code."""

import ast
import importlib
import threading
from contextlib import ExitStack
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from flask import Flask
from sqlalchemy import event, select

from core.app.entities.app_invoke_entities import AppBillingIdentity, InvokeFrom, UserFrom
from core.repositories import SQLAlchemyWorkflowExecutionRepository
from core.repositories.celery_workflow_execution_repository import CeleryWorkflowExecutionRepository
from graphon.entities import WorkflowExecution, WorkflowStartReason
from graphon.enums import WorkflowType
from libs.datetime_utils import naive_utc_now
from models import WorkflowRun
from models.account import Account
from models.account_money_extend import AccountMoneyExtend
from models.api_token_money_extend import ApiTokenMessageJoinsExtend, ApiTokenMoneyExtend
from models.billing_receipt_extend import BillingReceiptExtend
from models.enums import ApiTokenType, ConversationFromSource, WorkflowRunTriggeredFrom
from models.model import ApiToken, AppMode
from models.model_extend import AppExtend, EndUserAccountJoinsExtend, MessageContextExtend
from models.workflow_account_extend import WorkflowRunAccountExtend
from services.workflow_run_agg import WorkflowRunAgg
from tests.helpers.unit.model_factories import make_app, make_end_user, make_tenant
from tests.unit_tests.core.app.task_pipeline import test_easy_ui_based_generate_task_pipeline as fixture
from tests.unit_tests.core.workflow.knowledge_retrieval_test_utils import make_knowledge_retriever


@pytest.mark.parametrize(
    ("mode", "workflow_type", "repository"),
    [
        (AppMode.WORKFLOW, WorkflowType.WORKFLOW, SQLAlchemyWorkflowExecutionRepository),
        (AppMode.ADVANCED_CHAT, WorkflowType.CHAT, SQLAlchemyWorkflowExecutionRepository),
        (AppMode.WORKFLOW, WorkflowType.WORKFLOW, CeleryWorkflowExecutionRepository),
        (AppMode.ADVANCED_CHAT, WorkflowType.CHAT, CeleryWorkflowExecutionRepository),
    ],
)
def test_initial_join_persists_once_and_resume_does_not_insert(mode, workflow_type, repository, sqlite_session_factory):
    execution = WorkflowExecution.new(
        id_="run-id",
        workflow_id="workflow",
        workflow_type=workflow_type,
        workflow_version="1",
        graph={},
        inputs={},
        started_at=naive_utc_now(),
    )
    for token in ["token", "retry-token", None]:
        writer = repository(
            session_factory=sqlite_session_factory,
            tenant_id="tenant",
            user=make_end_user(),
            app_id="app",
            triggered_from=WorkflowRunTriggeredFrom.APP_RUN,
            app_token_id=token,
        )
        writer.save_synchronously(execution)
        with sqlite_session_factory() as session:
            assert session.get(WorkflowRun, execution.id_) is not None
            assert session.get(WorkflowRunAccountExtend, execution.id_).from_account_id is None
            row = session.scalars(select(ApiTokenMessageJoinsExtend)).one()
            assert (row.app_token_id, row.record_id, row.app_mode) == ("token", "run-id", mode)


def test_workflow_key_join_failure_rolls_back_run_and_actor(sqlite_session_factory):
    execution = WorkflowExecution.new(
        id_="run-id",
        workflow_id="workflow",
        workflow_type=WorkflowType.WORKFLOW,
        workflow_version="1",
        graph={},
        inputs={},
        started_at=naive_utc_now(),
    )
    writer = SQLAlchemyWorkflowExecutionRepository(
        session_factory=sqlite_session_factory,
        tenant_id="tenant",
        user=make_end_user(),
        app_id="app",
        triggered_from=WorkflowRunTriggeredFrom.APP_RUN,
        app_token_id="token",
    )

    def fail_join(*_args):
        raise RuntimeError("failed to link key")

    event.listen(ApiTokenMessageJoinsExtend, "before_insert", fail_join)
    try:
        with pytest.raises(RuntimeError, match="failed to link key"):
            writer.save_synchronously(execution)
    finally:
        event.remove(ApiTokenMessageJoinsExtend, "before_insert", fail_join)
    with sqlite_session_factory() as session:
        assert session.get(WorkflowRun, execution.id_) is None
        assert session.get(WorkflowRunAccountExtend, execution.id_) is None
        assert session.scalar(select(ApiTokenMessageJoinsExtend)) is None


class StopBeforeWorkerError(Exception):
    pass


@pytest.mark.parametrize(("mode", "prefix"), [("workflow", "Workflow"), ("advanced_chat", "AdvancedChat")])
def test_generator_materializes_extras_in_request_thread(mode, prefix, sqlite_session, monkeypatch):
    from tasks.app_generate.workflow_execute_task import AppExecutionParams, _AppRunner
    from tests.unit_tests.core.app.apps.workflow.test_app_generator import _persist_generator_rows

    module = importlib.import_module(f"core.app.apps.{mode}.app_generator")
    generator_cls = getattr(module, f"{prefix}AppGenerator")
    thread_id = threading.get_ident()
    app, workflow, user = _persist_generator_rows(sqlite_session)
    sqlite_session.add(make_tenant(tenant_id=app.tenant_id))
    sqlite_session.commit()

    def capture(generator, **kwargs):
        assert threading.get_ident() == thread_id
        entity = kwargs["application_generate_entity"]
        assert entity.extras["app_token_id"] == "token"
        assert entity.extras["payer_account_id"] == "payer"
        assert entity.user_id == user.id
        repo = kwargs["workflow_execution_repository"]
        assert repo._app_token_id == "token"
        assert repo._from_account_id is None
        if mode == "advanced_chat":
            generator._init_generate_records(entity, session=sqlite_session)
            assert sqlite_session.scalar(select(ApiTokenMessageJoinsExtend)) is None
        raise StopBeforeWorkerError()

    monkeypatch.setattr(generator_cls, "_generate", capture)
    monkeypatch.setattr(module, "db", SimpleNamespace(engine=sqlite_session.get_bind()))
    if mode == "advanced_chat":
        app.mode = AppMode.ADVANCED_CHAT
    params = AppExecutionParams.new(
        app_model=app,
        workflow=workflow,
        user=user,
        args={"inputs": {}, "query": "hi", "app_token_id": "forged", "account_id": "forged"},
        invoke_from=InvokeFrom.SERVICE_API,
        workflow_run_id="run",
        billing=AppBillingIdentity(payer_account_id="payer", app_token_id="token"),
    )
    runner = _AppRunner(
        session_factory=sqlite_session.get_bind(),
        exec_params=AppExecutionParams.model_validate_json(params.model_dump_json()),
        knowledge_retrieval=make_knowledge_retriever(),
    )
    with pytest.raises(StopBeforeWorkerError):
        runner._run_app(app=app, workflow=workflow, user=user, session=sqlite_session, pause_state_config=None)
    for mismatched in [
        params.model_copy(update={"tenant_id": "foreign"}),
        params.model_copy(update={"invoke_from": InvokeFrom.WEB_APP}),
    ]:
        runner = _AppRunner(
            session_factory=sqlite_session.get_bind(),
            exec_params=mismatched,
            knowledge_retrieval=make_knowledge_retriever(),
        )
        with pytest.raises(ValueError, match="Billing identity"):
            runner._run_app(app=app, workflow=workflow, user=user, session=sqlite_session, pause_state_config=None)


@pytest.mark.parametrize(
    ("mode", "prefix"), [(AppMode.CHAT, "Chat"), (AppMode.AGENT_CHAT, "AgentChat"), (AppMode.COMPLETION, "Completion")]
)
def test_message_join_commits_on_injected_session_before_queue(mode, prefix, sqlite_session):
    from models.model import Message

    module = importlib.import_module(f"core.app.apps.{mode.value.replace('-', '_')}.app_generator")
    dependencies = {"knowledge_retrieval": make_knowledge_retriever()}
    if mode == AppMode.AGENT_CHAT:
        dependencies["execution_driver"] = WorkflowRunAgg.run
    generator = getattr(module, f"{prefix}AppGenerator")(**dependencies)
    app = make_app(app_id="app", tenant_id="tenant", mode=mode)
    user = make_end_user(app_id=app.id, tenant_id=app.tenant_id)
    template = fixture._make_entity(fixture.ChatAppGenerateEntity, mode)
    commits = []
    event.listen(sqlite_session, "after_commit", lambda _session: commits.append("commit"))

    def queue(**kwargs):
        assert commits == ["commit"]
        row = sqlite_session.scalars(select(ApiTokenMessageJoinsExtend)).one()
        assert (row.app_token_id, row.record_id, row.app_mode) == ("token", kwargs["message_id"], mode)
        message = sqlite_session.get(Message, row.record_id)
        assert message.from_end_user_id == user.id
        assert message.from_account_id is None
        raise StopBeforeWorkerError()

    with ExitStack() as stack:
        stack.enter_context(patch.object(generator, "_get_app_model_config", return_value=Mock(app_id="app")))
        records = stack.enter_context(
            patch.object(generator, "_init_generate_records", wraps=generator._init_generate_records)
        )
        stack.enter_context(patch.object(module, "load_annotation_reply_config", return_value=None))
        stack.enter_context(patch.object(module.FileUploadConfigManager, "convert", return_value=None))
        stack.enter_context(
            patch.object(
                getattr(module, f"{prefix}AppConfigManager"), "get_app_config", return_value=template.app_config
            )
        )
        stack.enter_context(patch.object(module.ModelConfigConverter, "convert", return_value=template.model_conf))
        stack.enter_context(patch.object(module, "create_trace_scope", return_value=None))
        stack.enter_context(patch.object(module, "MessageBasedAppQueueManager", side_effect=queue))
        with pytest.raises(StopBeforeWorkerError):
            generator.generate(
                app_model=app,
                user=user,
                args={"inputs": {}, "query": "hi", "api_token": SimpleNamespace(id="forged"), "account_id": "forged"},
                invoke_from=InvokeFrom.SERVICE_API,
                session=sqlite_session,
                billing=AppBillingIdentity(payer_account_id="payer", app_token_id="token"),
            )
    assert records.call_args.kwargs["session"] is sqlite_session
    assert records.call_args.args[0].extras["payer_account_id"] == "payer"


@pytest.mark.parametrize("payer_kind", ["console", "web_account", "mapped", "anonymous", "service"])
@pytest.mark.parametrize("currency", ["USD", "RMB"])
def test_message_signal_payer_currency_and_token_charge(sqlite_session, payer_kind, currency):
    from events.event_handlers import update_account_money_when_messaeg_created_extend as handler
    from events.message_event import message_was_created

    end_user_id = "anonymous" if payer_kind == "anonymous" else "end-user"
    payer = "account" if payer_kind in {"console", "mapped"} else end_user_id
    if payer_kind == "web_account":
        account = Account(name="payer", email="payer@example.com")
        account.id = end_user_id
        sqlite_session.add(account)
    if payer_kind == "mapped":
        sqlite_session.add(EndUserAccountJoinsExtend(end_user_id=end_user_id, account_id=payer, app_id="app"))
    quota = ApiTokenMoneyExtend(
        app_token_id="token",
        accumulated_quota=0,
        day_used_quota=0,
        month_used_quota=0,
        day_limit_quota=-1,
        month_limit_quota=-1,
    )
    sqlite_session.add_all(
        [
            make_app(app_id="app", tenant_id="tenant"),
            ApiToken(id="token", type=ApiTokenType.APP, app_id="app", tenant_id="tenant", token="ignored"),
            quota,
        ]
    )
    if payer_kind == "service":
        sqlite_session.add(ApiTokenMessageJoinsExtend(app_token_id="token", record_id="message", app_mode="chat"))
    sqlite_session.commit()
    message = SimpleNamespace(
        id="message",
        app_id="app",
        from_account_id=payer if payer_kind == "console" else None,
        from_end_user_id=None if payer_kind == "console" else end_user_id,
        total_price=Decimal("7.26"),
        currency=currency,
    )
    assert handler.handle in list(message_was_created.receivers_for(message))
    entity = fixture._make_entity(fixture.ChatAppGenerateEntity, AppMode.CHAT)
    entity.extras["account_id"] = "forged"
    if payer_kind in {"web_account", "mapped", "service"}:
        entity.extras["payer_account_id"] = payer
    if payer_kind == "console":
        entity.invoke_from = InvokeFrom.DEBUGGER
    elif payer_kind == "service":
        entity.invoke_from = InvokeFrom.SERVICE_API
    else:
        entity.invoke_from = InvokeFrom.WEB_APP
    message.invoke_from = entity.invoke_from
    with patch.object(handler, "db", SimpleNamespace(session=sqlite_session)):
        handler.handle(message, application_generate_entity=entity)
    sqlite_session.refresh(quota)
    expected = 7.26 if currency == "USD" else 7.26 / float(handler.dify_config.RMB_TO_USD_RATE)
    receipt = sqlite_session.scalars(select(BillingReceiptExtend)).one()
    assert (receipt.tenant_id, receipt.app_id) == ("tenant", "app")
    assert float(receipt.price_usd) == pytest.approx(expected)
    assert receipt.app_token_id == ("token" if payer_kind == "service" else None)
    for field in ["accumulated_quota", "day_used_quota", "month_used_quota"]:
        assert float(getattr(quota, field)) == pytest.approx(expected if payer_kind == "service" else 0)
    money = sqlite_session.scalar(select(AccountMoneyExtend))
    if payer_kind in {"anonymous", "service"}:
        assert money is None
        assert receipt.payer_account_id is None
        return
    assert money.account_id == payer
    assert float(money.used_quota) == pytest.approx(expected)


def test_anonymous_limit_read_failure_denies(monkeypatch):
    from controllers.web import wraps

    services = Mock()
    monkeypatch.setattr(wraps, "application_services", lambda: services)
    monkeypatch.setattr(wraps, "verified_console_account", lambda *_: None)
    services.webapp_access.requires_console_login.return_value = False
    services.workspaces.budget.limit_reached.return_value = False
    assert wraps.require_generation_payer(make_app(), make_end_user()) is None
    services.webapp_access.requires_console_login.side_effect = RuntimeError("read failure")
    with pytest.raises(RuntimeError, match="read failure"):
        wraps.require_generation_payer(make_app(), make_end_user())
    services.app_api_keys.account_limit_reached.assert_not_called()


@pytest.mark.parametrize("retention", ["missing", None, 1, 10])
def test_retention_missing_null_and_anonymous_context(sqlite_session, retention):
    from core.app.apps.base_app_runner import AppRunner

    if retention != "missing":
        sqlite_session.add(AppExtend(app_id="app", retention_number=retention))
        sqlite_session.commit()
    redis = Mock()
    redis.get.return_value = None
    with (
        patch("extensions.ext_database.db", SimpleNamespace(session=sqlite_session)),
        patch("extensions.ext_redis.redis_client", redis),
    ):
        AppRunner.add_messages_context(object(), [object(), object()], "app", "anonymous-conversation", "message")
    rows = sqlite_session.scalars(select(MessageContextExtend)).all()
    assert len(rows) == (1 if retention == 1 else 0)
    if rows:
        assert rows[0].conversation_id == "anonymous-conversation"
    if retention in {"missing", None}:
        redis.set.assert_not_called()


@pytest.mark.parametrize("enabled", [True, False])
def test_three_quota_beats_unique_switch_schedule_and_queue(enabled, config_overrides):
    from extensions import ext_celery

    config_overrides(ENABLE_EXTEND_QUOTA_RESET_TASKS=enabled)
    celery = Mock()
    with (
        patch.object(ext_celery, "_celery_application_factory", return_value=celery),
        patch.object(ext_celery, "_celery_application_created", False),
        patch.object(ext_celery, "setup_workflow_warm_shutdown_handler"),
    ):
        ext_celery.init_app(Flask(__name__))
    config = {}
    for call in celery.conf.update.call_args_list:
        config.update(call.kwargs)
    names = [
        "update_account_used_quota",
        "update_api_token_daily_used_quota_task_extend",
        "update_api_token_monthly_used_quota_task_extend",
    ]
    schedule = config["beat_schedule"]
    for name in names:
        assert (name in schedule) is enabled
    imports = [s for s in config["imports"] if "quota" in s and "extend" in s]
    assert len(imports) == (3 if enabled else 0)
    assert len(set(imports)) == len(imports)
    if enabled:
        for name, module in zip(names, imports, strict=True):
            entry = schedule[name]
            assert entry["task"] == module + "." + module.split(".")[-1]
            assert entry["schedule"].hour == {0}
            assert entry["schedule"].minute == {0}
            assert entry["schedule"].day_of_month == (set(range(1, 32)) if "daily" in name else {1})
            source = Path(__file__).parents[4] / (module.replace(".", "/") + ".py")
            tree = ast.parse(source.read_text())
            task = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == module.split(".")[-1])
            assert any(
                isinstance(d, ast.Call)
                and any(k.arg == "queue" and ast.literal_eval(k.value) == "extend_low" for k in d.keywords)
                for d in task.decorator_list
            )


@pytest.mark.parametrize(
    ("source", "admitted_payer", "role", "expected_payer"),
    [
        (UserFrom.END_USER, "payer", "end_user", "payer"),
        (UserFrom.END_USER, None, "end_user", None),
        (UserFrom.ACCOUNT, "ignored", "account", "user"),
    ],
)
def test_node_success_dispatches_once_retry_failure_and_resume_do_not(
    monkeypatch, source, admitted_payer, role, expected_payer
):
    from graphon.engine_events import (
        GraphRunStartedEvent,
        NodeRunFailedEvent,
        NodeRunRetryEvent,
        NodeRunStartedEvent,
        NodeRunSucceededEvent,
    )
    from graphon.enums import BuiltinNodeTypes
    from graphon.node_events import NodeRunResult
    from services import workflow_persistence as persistence
    from tests.unit_tests.services.test_workflow_persistence import _make_layer, _naive_utc_now

    layer, _, _, _ = _make_layer(
        extras={"payer_account_id": admitted_payer} if admitted_payer else {},
        user_from=source,
        node_run_indices={"exec": 1},
    )
    task = Mock()
    monkeypatch.setattr(persistence, "update_account_money_when_workflow_node_execution_created_extend", task)
    layer.on_event(GraphRunStartedEvent())
    fields = {"id": "exec", "node_id": "node", "node_type": BuiltinNodeTypes.LLM, "start_at": _naive_utc_now()}
    layer.on_event(NodeRunStartedEvent(**fields, node_title="LLM"))
    layer.on_event(
        NodeRunRetryEvent(**fields, node_title="LLM", retry_index=1, error="retry", node_run_result=NodeRunResult())
    )
    task.delay.assert_not_called()
    success = NodeRunSucceededEvent(
        **fields, node_run_result=NodeRunResult(outputs={"usage": {"total_price": "1", "currency": "USD"}})
    )
    layer.on_event(success)
    layer.on_event(success)
    layer.on_event(NodeRunFailedEvent(**fields, error="failed", node_run_result=NodeRunResult()))
    layer.on_event(GraphRunStartedEvent(reason=WorkflowStartReason.RESUMPTION))
    task.delay.assert_called_once()
    payload = task.delay.call_args.args[0]
    assert payload["workflow_run_id"] == "run-id"
    assert payload["node_execution_id"] == "exec"
    assert payload["created_by"] == "user"
    assert payload["created_by_role"] == role
    assert payload["payer_account_id"] == expected_payer
    assert payload["outputs"]["usage"] == {"total_price": "1", "currency": "USD"}


def test_anonymous_memory_splits_only_the_current_thread_without_exposing_message_ids(sqlite_session):
    from core.memory import token_buffer_memory as memory_module
    from tests.unit_tests.core.memory.test_token_buffer_memory import (
        SessionBinding,
        _make_app,
        _make_conversation,
        _make_model_instance,
        _persist_message,
    )

    app = _make_app()
    conversation = _make_conversation(app_id=app.id)
    sqlite_session.add_all([app, conversation])
    sqlite_session.commit()
    database = SimpleNamespace(session=sqlite_session, engine=sqlite_session.bind)
    first = _persist_message(database, conversation.id, query="one", answer="answer-one")
    other_branch = _persist_message(
        database, conversation.id, query="other", answer="skipped", parent_message_id=first.id
    )
    second = _persist_message(database, conversation.id, query="two", answer="answer-two", parent_message_id=first.id)
    sqlite_session.add(MessageContextExtend(conversation_id=conversation.id, message_id=other_branch.id))
    sqlite_session.commit()
    memory = memory_module.TokenBufferMemory(conversation=conversation, model_instance=_make_model_instance())
    complete = ["one", "answer-one", "two", "answer-two"]
    with patch.object(memory_module, "db", SessionBinding(sqlite_session)):
        assert [p.content for p in memory.get_history_prompt_messages()] == complete
        sqlite_session.add(MessageContextExtend(conversation_id=conversation.id, message_id=first.id))
        sqlite_session.commit()
        # Agent Chat counts the full history before its model request. Neither view uses prompt names as split markers.
        for controlled, expected in [(True, [second.query, second.answer]), (False, complete)]:
            prompts = memory.get_history_prompt_messages(control_registers=controlled)
            assert [p.content for p in prompts] == expected
            assert all(p.name is None for p in prompts)


def test_save_message_signal_observes_usage_and_precommitted_join(sqlite_session, monkeypatch):
    from core.app.task_pipeline import easy_ui_based_generate_task_pipeline as module
    from events.event_handlers import update_account_money_when_messaeg_created_extend as handler

    conversation = fixture.make_conversation(
        conversation_id="conv", app_id="app", from_source=ConversationFromSource.API, from_end_user_id="user"
    )
    message = fixture._message_row()
    sqlite_session.add_all(
        [
            make_app(app_id="app", tenant_id="tenant"),
            ApiToken(id="token", type=ApiTokenType.APP, app_id="app", tenant_id="tenant", token="ignored"),
            conversation,
            message,
            ApiTokenMessageJoinsExtend(app_token_id="token", record_id=message.id, app_mode="chat"),
            ApiTokenMoneyExtend(
                app_token_id="token",
                accumulated_quota=0,
                day_used_quota=0,
                month_used_quota=0,
                day_limit_quota=-1,
                month_limit_quota=-1,
            ),
        ]
    )
    sqlite_session.commit()
    entity = fixture._make_entity(fixture.ChatAppGenerateEntity, AppMode.CHAT)
    entity.invoke_from = InvokeFrom.SERVICE_API
    entity.extras["payer_account_id"] = "payer"
    pipeline = fixture._make_pipeline(entity)
    pipeline._task_state.llm_result.message = fixture.AssistantPromptMessage(content="answer")
    pipeline._task_state.llm_result.usage = fixture.LLMUsage.from_metadata(
        {"prompt_tokens": 3, "completion_tokens": 5, "total_price": "1.23", "currency": "USD"}
    )
    order = []
    event.listen(sqlite_session, "after_commit", lambda _session: order.append("commit"))

    def signal(sender, **kwargs):
        assert sender.total_price == Decimal("1.23")
        assert sqlite_session.scalar(select(ApiTokenMessageJoinsExtend)).record_id == sender.id
        order.append("signal")
        handler.handle(sender, **kwargs)

    monkeypatch.setattr(module.message_was_created, "send", signal)
    with patch.object(handler, "db", SimpleNamespace(session=sqlite_session)):
        pipeline._save_message(session=sqlite_session)
        sqlite_session.commit()
    assert order == ["signal", "commit"]
    assert sqlite_session.scalar(select(AccountMoneyExtend)) is None
    assert sqlite_session.scalars(select(ApiTokenMoneyExtend)).one().accumulated_quota == Decimal("1.2300000")
    assert sqlite_session.scalars(select(BillingReceiptExtend)).one().app_token_id == "token"
