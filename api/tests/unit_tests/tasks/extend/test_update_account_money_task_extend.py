"""extend: workflow 节点计费 Celery 任务体单测。

1.14.2 合并回归教训：任务体的 node_type 判断（graphon 外部化后 NodeType 变 type alias）
在 import 冒烟与 persistence 层单测（.delay 被 mock）下均不可见，必须直接执行任务体覆盖。
"""

from decimal import Decimal
from unittest.mock import patch

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

import tasks.extend.update_account_money_when_workflow_node_execution_created_extend as task_module
from models.account_money_extend import AccountMoneyExtend
from models.api_token_money_extend import ApiTokenMoneyExtend
from models.billing_receipt_extend import BillingReceiptExtend
from models.enums import ApiTokenType, CreatorUserRole, InvokeFrom
from models.model import ApiToken
from tests.helpers.unit.model_factories import make_app


def _run_task(payload: dict) -> None:
    """直接调用被 @shared_task 包裹的任务函数体（run 属性即原函数）。"""
    task_module.update_account_money_when_workflow_node_execution_created_extend.run(payload)


def _llm_node_payload(**overrides) -> dict:
    payload = {
        "id": "node-exec-1",
        "node_type": "llm",
        "outputs": {"usage": {"total_price": "0.0012", "currency": "USD"}},
        "created_by": "account-1",
        "created_by_role": CreatorUserRole.ACCOUNT.value,
        "workflow_run_id": "run-1",
        "app_id": "app-1",
        "tenant_id": "tenant-1",
    }
    payload.update(overrides)
    return payload


class TestUpdateAccountMoneyTaskBody:
    def test_non_llm_node_returns_without_db_access(self):
        with patch.object(task_module, "db") as mock_db:
            _run_task(_llm_node_payload(node_type="code"))
        mock_db.session.query.assert_not_called()

    def test_empty_payload_returns(self):
        with patch.object(task_module, "db") as mock_db:
            _run_task({})
        mock_db.session.query.assert_not_called()

    def test_zero_price_returns_without_db_access(self):
        with patch.object(task_module, "db") as mock_db:
            _run_task(_llm_node_payload(outputs={"usage": {"total_price": "0", "currency": "USD"}}))
        mock_db.session.query.assert_not_called()

    def test_llm_node_applies_key_limit_without_charging_owner(self, sqlite_session: Session) -> None:
        sqlite_session.add_all(
            [
                make_app(),
                ApiToken(id="token-1", type=ApiTokenType.APP, token="ignored", app_id="app-1", tenant_id="tenant-1"),
            ]
        )
        sqlite_session.execute(insert(ApiTokenMoneyExtend).values(app_token_id="token-1", accumulated_quota=0))
        sqlite_session.commit()
        with patch.object(task_module.db, "session", sqlite_session):
            _run_task(
                _llm_node_payload(
                    created_by_role=CreatorUserRole.END_USER.value,
                    invoke_from=InvokeFrom.SERVICE_API,
                    payer_account_id="owner",
                    app_token_id="token-1",
                )
            )
        assert sqlite_session.scalar(select(AccountMoneyExtend)) is None
        assert sqlite_session.scalar(select(ApiTokenMoneyExtend.accumulated_quota)) == Decimal("0.0012")
        receipt = sqlite_session.scalars(select(BillingReceiptExtend)).one()
        assert (receipt.tenant_id, receipt.app_token_id, receipt.payer_account_id) == ("tenant-1", "token-1", None)

    def test_currency_conversion_for_non_usd(self, sqlite_session: Session) -> None:
        sqlite_session.add(make_app())
        sqlite_session.commit()
        with patch.object(task_module.db, "session", sqlite_session):
            _run_task(_llm_node_payload(outputs={"usage": {"total_price": "7.26", "currency": "RMB"}}))
        expected = Decimal("7.26") / Decimal(str(task_module.dify_config.RMB_TO_USD_RATE))
        money = sqlite_session.scalars(select(AccountMoneyExtend)).one()
        assert money.account_id == "account-1"
        assert money.used_quota == expected.quantize(Decimal("0.0000001"))
        assert sqlite_session.scalar(select(BillingReceiptExtend.price_usd)) == money.used_quota
