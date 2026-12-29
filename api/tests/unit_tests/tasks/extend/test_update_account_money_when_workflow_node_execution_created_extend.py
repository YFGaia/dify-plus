from decimal import Decimal

import pytest
from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.app.entities.app_invoke_entities import AppGenerateEntity, InvokeFrom
from events.event_handlers.update_account_money_when_messaeg_created_extend import handle
from extensions.ext_application_services import ApplicationServices
from extensions.ext_database import db
from models.account_money_extend import AccountMoneyExtend
from models.api_token_money_extend import ApiTokenMessageJoinsExtend, ApiTokenMoneyExtend
from models.billing_receipt_extend import BillingReceiptExtend
from models.enums import ApiTokenType, ConversationFromSource, CreatorUserRole
from models.model import ApiToken
from services.app.api_key_service import AppApiKeyDayLimitError, AppApiKeyMonthLimitError
from tasks.extend.update_account_money_when_workflow_node_execution_created_extend import (
    update_account_money_when_workflow_node_execution_created_extend as task,
)
from tests.helpers.unit.model_factories import make_app, make_conversation, make_message


@pytest.fixture
def billing(sqlite_session: Session, monkeypatch: pytest.MonkeyPatch, config_overrides) -> Session:
    """Use the same real transaction for the task and detached message events."""
    monkeypatch.setattr(db, "session", sqlite_session)
    config_overrides(RMB_TO_USD_RATE=Decimal("7.26"))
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


def _node(**overrides) -> dict:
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
    billing: Session, application_service_graph: ApplicationServices
) -> None:
    app = make_app()
    key = ApiToken(id="key", type=ApiTokenType.APP, token="legacy", app_id=app.id, tenant_id=None)
    billing.add_all([app, key, ApiTokenMessageJoinsExtend(app_token_id=key.id, record_id="msg")])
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
        (lambda: task.run(_node()), -1, 1, AppApiKeyMonthLimitError),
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
    assert billing.scalars(select(AccountMoneyExtend)).one().used_quota == 7


def test_new_console_account_is_charged_once_without_a_key(
    sqlite_session: Session, monkeypatch: pytest.MonkeyPatch, config_overrides
) -> None:
    monkeypatch.setattr(db, "session", sqlite_session)
    config_overrides(ACCOUNT_TOTAL_QUOTA=Decimal(10))
    payload = _node(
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
