from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import pytest
from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from core.app.entities.app_invoke_entities import AppGenerateEntity, InvokeFrom
from enums import DeploymentEdition
from events.event_handlers.update_account_money_when_messaeg_created_extend import charge_message, handle
from extensions.ext_application_services import ApplicationServices
from extensions.ext_database import db
from graphon.enums import WorkflowExecutionStatus
from models.account_money_extend import AccountMoneyExtend
from models.api_token_money_extend import ApiTokenMessageJoinsExtend, ApiTokenMoneyExtend
from models.billing_receipt_extend import BillingReceiptExtend
from models.enums import ApiTokenType, ConversationFromSource, CreatorUserRole, WorkflowRunTriggeredFrom
from models.model import ApiToken
from models.workflow import WorkflowRun, WorkflowType
from models.workflow_account_extend import WorkflowRunAccountExtend
from services.app.api_key_service import AppApiKeyDayLimitError, AppApiKeyMonthLimitError
from tasks.extend.update_account_money_when_workflow_node_execution_created_extend import (
    update_account_money_when_workflow_node_execution_created_extend as task,
)
from tests.helpers.unit.model_factories import make_app, make_conversation, make_message


@pytest.fixture
def billing(sqlite_session: Session, monkeypatch: pytest.MonkeyPatch, config_overrides: Callable[..., None]) -> Session:
    """Use the same real transaction for the task and detached message events."""
    monkeypatch.setattr(db, "session", sqlite_session)
    config_overrides(RMB_TO_USD_RATE=Decimal("7.26"), DEPLOYMENT_EDITION=DeploymentEdition.ENTERPRISE)
    sqlite_session.execute(insert(AccountMoneyExtend).values(account_id="payer", total_quota=100, used_quota=5))
    sqlite_session.execute(
        insert(ApiTokenMoneyExtend).values(
            app_token_id="key",
            day_used_quota=1,
            month_used_quota=2,
            accumulated_quota=3,
            day_limit_quota=10,
            month_limit_quota=20,
        )
    )
    sqlite_session.execute(insert(ApiTokenMessageJoinsExtend).values(app_token_id="key", record_id="r"))
    sqlite_session.commit()
    return sqlite_session


@pytest.fixture
def workspace(billing: Session, config_overrides: Callable[..., None]) -> Session:
    config_overrides(DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY)
    billing.add(make_app())
    billing.commit()
    return billing


def _node(**overrides: object) -> dict[str, object]:
    return {
        "id": "n",
        "node_id": "same-llm",
        "node_type": "llm",
        "workflow_run_id": "r",
        "outputs": {"usage": {"total_price": "7.26", "currency": "RMB"}},
        "created_by": "end-user",
        "created_by_role": CreatorUserRole.END_USER.value,
        "payer_account_id": "payer",
        **overrides,
    }


def _assert_usage(session: Session, delta: int) -> None:
    session.expire_all()
    account = session.scalars(select(AccountMoneyExtend)).one()
    assert (account.account_id, account.total_quota, account.used_quota) == ("payer", 100, 5 + delta)
    key = session.scalars(select(ApiTokenMoneyExtend)).one()
    assert (key.day_used_quota, key.month_used_quota, key.accumulated_quota) == (1 + delta, 2 + delta, 3 + delta)
    assert (key.day_limit_quota, key.month_limit_quota) == (10, 20)
    receipts = session.scalars(select(BillingReceiptExtend)).all()
    assert [(row.payer_account_id, row.price_usd) for row in receipts] == [("payer", 1)] * delta


# spec: workflow-node-billing/redelivery-after-successful-billing
# spec: workflow-node-billing/distinct-executions-of-the-same-node
def test_execution_replay_and_separate_iterations(billing: Session) -> None:
    task.run(_node(payer_account_id=None))
    task.run(_node(id=None))
    _assert_usage(billing, 0)
    task.run(_node())
    _assert_usage(billing, 1)
    task.run(_node())
    _assert_usage(billing, 1)
    task.run(_node(id="storage-id", node_execution_id="n"))
    _assert_usage(billing, 1)
    task.run(_node(id="storage-id-2", node_execution_id="iteration-2"))
    _assert_usage(billing, 2)
    billing.execute(insert(ApiTokenMessageJoinsExtend).values(app_token_id="key", record_id="other-run"))
    billing.commit()
    task.run(_node(workflow_run_id="other-run"))
    _assert_usage(billing, 3)


def test_message_replay_is_independent_of_node_billing(billing: Session) -> None:
    message = make_message(message_id="r", from_end_user_id="end-user", total_price=Decimal(1))
    entity = AppGenerateEntity(
        task_id="task", user_id="end-user", inputs={}, files=[], stream=False, invoke_from=InvokeFrom.WEB_APP
    )
    handle(message, application_generate_entity=entity)
    _assert_usage(billing, 0)
    entity.extras["payer_account_id"] = "payer"
    handle(message, application_generate_entity=entity)
    _assert_usage(billing, 1)
    handle(message, application_generate_entity=entity)
    _assert_usage(billing, 1)
    task.run(_node(id="r", node_execution_id="r"))
    _assert_usage(billing, 2)


def test_legacy_null_counters_start_at_zero_and_reach_the_configured_limit(
    billing: Session, application_service_graph: ApplicationServices, config_overrides: Callable[..., None]
) -> None:
    config_overrides(DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY)
    app = make_app()
    key = ApiToken(id="key", type=ApiTokenType.APP, token="legacy", app_id=app.id, tenant_id=None)
    billing.add_all([app, key])
    billing.execute(insert(ApiTokenMessageJoinsExtend).values(app_token_id=key.id, record_id="msg"))
    quota = billing.scalars(select(ApiTokenMoneyExtend)).one()
    service = application_service_graph.app_api_keys
    message = make_message(message_id="msg", from_end_user_id="end-user", total_price=Decimal(1))
    entity = AppGenerateEntity(
        task_id="task",
        user_id="end-user",
        inputs={},
        files=[],
        stream=False,
        invoke_from=InvokeFrom.SERVICE_API,
        extras={"payer_account_id": "payer"},
    )
    for charge, day_limit, month_limit, error in [
        (lambda: handle(message, application_generate_entity=entity), 1, None, AppApiKeyDayLimitError),
        (
            lambda: task.run(_node(app_id=app.id, tenant_id=app.tenant_id, invoke_from=InvokeFrom.SERVICE_API)),
            -1,
            1,
            AppApiKeyMonthLimitError,
        ),
    ]:
        quota.day_limit_quota, quota.month_limit_quota = day_limit, month_limit
        quota.day_used_quota = quota.month_used_quota = quota.accumulated_quota = None
        billing.commit()
        service.require_available_key(app.tenant_id, app.id, key.id)
        charge()
        charge()
        billing.refresh(quota)
        assert (quota.day_used_quota, quota.month_used_quota, quota.accumulated_quota) == (1, 1, 1)
        assert (quota.day_limit_quota, quota.month_limit_quota) == (day_limit, month_limit)
        with pytest.raises(error):
            service.require_available_key(app.tenant_id, app.id, key.id)
    assert billing.scalars(select(AccountMoneyExtend)).one().used_quota == 5
    receipts = billing.scalars(select(BillingReceiptExtend)).all()
    assert len(receipts) == 2
    for receipt in receipts:
        assert (receipt.tenant_id, receipt.app_id, receipt.app_token_id) == (app.tenant_id, app.id, key.id)
        assert receipt.payer_account_id is None


def test_new_console_account_is_charged_once_without_a_key(
    sqlite_session: Session, monkeypatch: pytest.MonkeyPatch, config_overrides: Callable[..., None]
) -> None:
    monkeypatch.setattr(db, "session", sqlite_session)
    config_overrides(ACCOUNT_TOTAL_QUOTA=Decimal(10), DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY)
    sqlite_session.add(make_app())
    sqlite_session.commit()
    payload = _node(
        app_id="app-1",
        tenant_id="tenant-1",
        created_by="console",
        created_by_role=CreatorUserRole.ACCOUNT.value,
        outputs={"usage": {"total_price": "1", "currency": "USD"}},
    )
    task.run(payload)
    task.run(payload)
    account = sqlite_session.scalars(select(AccountMoneyExtend)).one()
    assert (account.account_id, account.total_quota, account.used_quota) == ("console", 10, 1)
    assert sqlite_session.scalar(select(ApiTokenMoneyExtend)) is None


def test_unrelated_unique_failure_is_not_a_replay(billing: Session) -> None:
    task.run(_node())
    billing.connection().exec_driver_sql("CREATE UNIQUE INDEX fail_payer ON billing_receipt_extend (payer_account_id)")
    billing.commit()
    with pytest.raises(IntegrityError, match="billing_receipt_extend.payer_account_id"):
        task.run(_node(id="other-execution"))
    _assert_usage(billing, 1)


# spec: workflow-node-billing/retry-after-a-failed-charge
def test_key_failure_rolls_back_receipt_and_balance_before_retry(billing: Session) -> None:
    billing.connection().exec_driver_sql(
        "CREATE TRIGGER fail_key BEFORE UPDATE ON api_token_money_extend "
        "BEGIN SELECT RAISE(ABORT, 'key update failed'); END"
    )
    billing.commit()
    with pytest.raises(IntegrityError, match="key update failed"):
        task.run(_node())
    _assert_usage(billing, 0)
    billing.connection().exec_driver_sql("DROP TRIGGER fail_key")
    billing.commit()
    task.run(_node())
    task.run(_node())
    _assert_usage(billing, 1)


def test_attached_message_charge_follows_the_message_transaction(billing: Session) -> None:
    message = make_message(
        message_id="r",
        from_source=ConversationFromSource.CONSOLE,
        from_account_id="payer",
        query="question",
        message=[],
        answer="initial",
        total_price=Decimal(1),
    )
    billing.add_all([make_conversation(from_source=ConversationFromSource.CONSOLE), message])
    billing.commit()
    handle(message)
    billing.rollback()
    _assert_usage(billing, 0)
    handle(message)
    message.answer = "final"
    handle(message)
    billing.commit()
    _assert_usage(billing, 1)
    assert message.answer == "final"


@pytest.mark.parametrize(
    ("source", "admitted", "personal"),
    [
        (InvokeFrom.SERVICE_API, "payer", None),
        (InvokeFrom.SERVICE_API, None, None),
        (InvokeFrom.WEB_APP, None, None),
        (InvokeFrom.WEB_APP, "payer", "payer"),
        (InvokeFrom.OPENAPI, None, None),
        (InvokeFrom.OPENAPI, "payer", "payer"),
    ],
)
def test_workspace_message_uses_only_verified_personal_identity(
    workspace: Session, source: InvokeFrom, admitted: str | None, personal: str | None
) -> None:
    message = make_message(
        from_end_user_id="actor" if source != InvokeFrom.OPENAPI else None,
        from_account_id="actor" if source == InvokeFrom.OPENAPI else None,
        total_price=Decimal(1),
        invoke_from=source,
    )
    entity = AppGenerateEntity(task_id="task", user_id="actor", inputs={}, files=[], stream=False, invoke_from=source)
    if admitted:
        entity.extras["payer_account_id"] = admitted
    for _ in range(2):
        handle(message, application_generate_entity=entity)
    receipt = workspace.scalars(select(BillingReceiptExtend)).one()
    assert (receipt.tenant_id, receipt.app_id, receipt.app_token_id) == ("tenant-1", "app-1", None)
    assert (receipt.payer_account_id, receipt.price_usd) == (personal, 1)
    assert workspace.scalars(select(AccountMoneyExtend)).one().used_quota == (6 if personal else 5)


@pytest.mark.parametrize("logged_in", [False, True])
def test_pre_upgrade_node_delivery_requires_durable_login_to_charge_personal_limit(
    workspace: Session, logged_in: bool
) -> None:
    workspace.add(
        WorkflowRun(
            id="historical",
            tenant_id="tenant-1",
            app_id="app-1",
            workflow_id="flow",
            type=WorkflowType.WORKFLOW,
            triggered_from=WorkflowRunTriggeredFrom.APP_RUN,
            version="1",
            status=WorkflowExecutionStatus.SUCCEEDED,
            created_by="end-user",
            created_by_role=CreatorUserRole.END_USER,
        )
    )
    personal = "payer" if logged_in else None
    workspace.add(
        WorkflowRunAccountExtend(
            workflow_run_id="historical", tenant_id="tenant-1", app_id="app-1", from_account_id=personal
        )
    )
    workspace.commit()
    task.run(_node(workflow_run_id="historical", app_id="other-app"))
    task.run(_node(workflow_run_id="historical", tenant_id="other-tenant"))
    _assert_usage(workspace, 0)
    for _ in range(2):
        task.run(_node(workflow_run_id="historical"))
    receipt = workspace.scalars(select(BillingReceiptExtend)).one()
    assert (receipt.tenant_id, receipt.app_id, receipt.app_token_id) == ("tenant-1", "app-1", None)
    assert receipt.payer_account_id == personal
    assert workspace.scalars(select(AccountMoneyExtend)).one().used_quota == (6 if personal else 5)


@pytest.mark.parametrize(
    ("source", "payer", "personal"),
    [
        (InvokeFrom.SERVICE_API, "payer", None),
        (InvokeFrom.SERVICE_API, None, None),
        (InvokeFrom.WEB_APP, "payer", "payer"),
        (InvokeFrom.WEB_APP, None, None),
    ],
)
def test_early_workflow_charge_requires_a_matching_workspace(
    workspace: Session, source: InvokeFrom, payer: str | None, personal: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    payload = _node(
        workflow_run_id="pending", app_id="app-1", tenant_id="tenant-1", invoke_from=source, payer_account_id=payer
    )
    task.run({**payload, "tenant_id": "foreign"})
    task.run({**payload, "app_id": "missing"})
    _assert_usage(workspace, 0)
    assert "application workspace could not be verified" in caplog.text
    assert "foreign" not in caplog.text
    task.run(payload)
    task.run(payload)
    receipt = workspace.scalars(select(BillingReceiptExtend)).one()
    assert (receipt.tenant_id, receipt.app_id, receipt.payer_account_id) == ("tenant-1", "app-1", personal)
    assert workspace.scalars(select(AccountMoneyExtend)).one().used_quota == (6 if personal else 5)


@pytest.mark.parametrize("link_type", ["early", "foreign-app", "foreign-tenant", "ambiguous"])
def test_workflow_key_must_match_application_and_workspace(workspace: Session, link_type: str) -> None:
    workspace.add(
        ApiToken(
            id="key",
            type=ApiTokenType.APP,
            token="ignored",
            app_id="foreign" if link_type == "foreign-app" else "app-1",
            tenant_id="foreign" if link_type == "foreign-tenant" else "tenant-1",
        )
    )
    if link_type == "ambiguous":
        workspace.execute(insert(ApiTokenMessageJoinsExtend).values(app_token_id="other", record_id="r"))
    workspace.commit()
    payload = _node(
        workflow_run_id="pending" if link_type == "early" else "r",
        app_id="app-1",
        tenant_id="tenant-1",
        app_token_id="key",
        invoke_from=InvokeFrom.SERVICE_API,
        payer_account_id=None,
    )
    if link_type == "early":
        workspace.connection().exec_driver_sql(
            "CREATE TRIGGER fail_key BEFORE UPDATE ON api_token_money_extend "
            "BEGIN SELECT RAISE(ABORT, 'key update failed'); END"
        )
        workspace.commit()
        with pytest.raises(IntegrityError, match="key update failed"):
            task.run(payload)
        _assert_usage(workspace, 0)
        workspace.connection().exec_driver_sql("DROP TRIGGER fail_key")
        workspace.commit()
    task.run(payload)
    task.run(payload)
    receipt = workspace.scalars(select(BillingReceiptExtend)).one()
    assert (receipt.tenant_id, receipt.app_id, receipt.payer_account_id) == ("tenant-1", "app-1", None)
    assert receipt.app_token_id == ("key" if link_type == "early" else None)
    assert workspace.scalar(select(ApiTokenMoneyExtend.accumulated_quota)) == (4 if link_type == "early" else 3)
    assert workspace.scalar(select(AccountMoneyExtend.used_quota)) == 5


@pytest.mark.parametrize("edition", [DeploymentEdition.ENTERPRISE, DeploymentEdition.CLOUD])
def test_other_editions_preserve_service_account_billing(
    billing: Session, edition: DeploymentEdition, config_overrides: Callable[..., None]
) -> None:
    config_overrides(DEPLOYMENT_EDITION=edition)
    billing.add(make_app())
    billing.commit()
    payload = _node(app_id="app-1", tenant_id="tenant-1", invoke_from=InvokeFrom.SERVICE_API)
    task.run({**payload, "payer_account_id": None})
    _assert_usage(billing, 0)
    task.run(payload)
    _assert_usage(billing, 1)
    receipt = billing.scalars(select(BillingReceiptExtend)).one()
    assert (receipt.tenant_id, receipt.app_id, receipt.app_token_id) == (None, None, None)


def test_concurrent_first_personal_use_records_distinct_charges_once(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    with sqlite_session_factory.begin() as session:
        session.add(make_app())
    barrier = Barrier(3, timeout=10)

    def settle(message_id: str) -> None:
        message = make_message(message_id=message_id, total_price=Decimal(1), invoke_from=InvokeFrom.WEB_APP)
        with sqlite_session_factory.begin() as worker:
            barrier.wait()
            charge_message(worker, message=message, payer_account_id="first-user")

    with ThreadPoolExecutor(max_workers=3) as executor:
        list(executor.map(settle, ["one", "two", "one"]))
    with sqlite_session_factory() as reader:
        assert reader.scalars(select(AccountMoneyExtend)).one().used_quota == 2
        receipts = reader.scalars(select(BillingReceiptExtend)).all()
        assert {receipt.charge_key for receipt in receipts} == {"message:one", "message:two"}
        assert sum(receipt.price_usd for receipt in receipts) == 2


def test_token_only_message_reserves_identity_until_a_verified_price_arrives(workspace: Session) -> None:
    message = make_message(
        message_id="deepseek",
        from_account_id="payer",
        message_tokens=33,
        answer_tokens=8,
        total_price=Decimal(0),
        currency="USD",
        invoke_from=InvokeFrom.DEBUGGER,
    )
    for _ in range(2):
        handle(message)
    receipt = workspace.scalars(select(BillingReceiptExtend)).one()
    assert (receipt.charge_key, receipt.price_usd, receipt.payer_account_id) == ("message:deepseek", 0, "payer")
    assert (receipt.tenant_id, receipt.app_id) == ("tenant-1", "app-1")
    created = receipt.created_at
    _price = Decimal("0.25")
    message.from_account_id = "someone-else"
    message.total_price = _price
    handle(message)
    assert workspace.scalar(select(AccountMoneyExtend.used_quota)) == 5
    message.from_account_id = "payer"
    handle(message)
    handle(message)
    message.total_price = Decimal(0)
    handle(message)
    workspace.refresh(receipt)
    assert (receipt.price_usd, receipt.created_at) == (_price, created)
    assert workspace.scalars(select(AccountMoneyExtend)).one().used_quota == Decimal("5.25")


def test_unpriced_workflow_preserves_key_limits_and_can_retry_a_failed_price_update(workspace: Session) -> None:
    workspace.add(ApiToken(id="key", type=ApiTokenType.APP, token="ignored", app_id="app-1", tenant_id="tenant-1"))
    workspace.commit()
    payload = _node(
        app_id="app-1",
        tenant_id="tenant-1",
        app_token_id="key",
        invoke_from=InvokeFrom.SERVICE_API,
        outputs={"usage": {"total_price": "3", "currency": "unknown", "prompt_tokens": 33, "completion_tokens": 8}},
    )
    task.run(payload)
    task.run(payload)
    receipt = workspace.scalars(select(BillingReceiptExtend)).one()
    assert (receipt.price_usd, receipt.app_token_id, receipt.payer_account_id) == (0, "key", None)
    assert workspace.scalar(select(ApiTokenMoneyExtend.accumulated_quota)) == 3
    workspace.connection().exec_driver_sql(
        "CREATE TRIGGER fail_supplement BEFORE UPDATE ON api_token_money_extend "
        "BEGIN SELECT RAISE(ABORT, 'supplement failed'); END"
    )
    workspace.commit()
    priced = {**payload, "outputs": {"usage": {"total_price": "1", "currency": "USD"}}}
    with pytest.raises(IntegrityError, match="supplement failed"):
        task.run(priced)
    assert workspace.scalar(select(BillingReceiptExtend.price_usd)) == 0
    workspace.connection().exec_driver_sql("DROP TRIGGER fail_supplement")
    workspace.commit()
    task.run(priced)
    task.run(priced)
    assert workspace.scalar(select(ApiTokenMoneyExtend.accumulated_quota)) == 4
    assert workspace.scalar(select(AccountMoneyExtend.used_quota)) == 5
    assert workspace.scalars(select(BillingReceiptExtend)).one().price_usd == 1


def test_unpriced_usage_requires_positive_tokens_and_community(
    workspace: Session, config_overrides: Callable[..., None]
) -> None:
    message = make_message(message_id="empty", from_account_id="payer", total_price=Decimal(0))
    handle(message)
    task.run(_node(app_id="app-1", tenant_id="tenant-1", outputs={"usage": {"total_tokens": 0}}))
    config_overrides(DEPLOYMENT_EDITION=DeploymentEdition.ENTERPRISE)
    message.answer_tokens = 8
    handle(message)
    task.run(_node(app_id="app-1", tenant_id="tenant-1", outputs={"usage": {"total_tokens": 41}}))
    _assert_usage(workspace, 0)
