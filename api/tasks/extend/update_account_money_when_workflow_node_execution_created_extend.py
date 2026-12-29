import json
import logging
from decimal import Decimal

from celery import shared_task
from sqlalchemy import func, insert

from configs import dify_config
from extensions.ext_database import db
from graphon.enums import BuiltinNodeTypes  # graphon 外部化后 NodeType 为 type alias，枚举值在 BuiltinNodeTypes
from models.account_money_extend import AccountMoneyExtend
from models.api_token_money_extend import ApiTokenMessageJoinsExtend, ApiTokenMoneyExtend
from models.enums import CreatorUserRole
from repositories.billing_receipt_repository_extend import claim_charge

logger = logging.getLogger(__name__)


def _resolve_payer_id(created_by: str | None, created_by_role: str | None) -> str | None:
    """Only a recorded Account is itself a payer. A historical EndUser mapping is not login evidence."""
    return created_by if created_by_role == CreatorUserRole.ACCOUNT.value else None


@shared_task(queue="extend_high", bind=True, max_retries=3)
def update_account_money_when_workflow_node_execution_created_extend(self, workflow_node_execution_dict: dict):
    """
    计算工作流节点执行的费用并更新账户额度
    仅接受已验证的付款账号或原账户执行人。跳过无归属、无执行标识或重复的费用。
    凭证和额度在同一事务提交，失败时全部回滚后重试。
    :param workflow_node_execution_dict: 工作流节点执行字典
    """

    if not workflow_node_execution_dict:
        logger.warning("Empty workflow billing payload")
        return

    # 非大模型则跳过
    if workflow_node_execution_dict.get("node_type") != BuiltinNodeTypes.LLM:
        return

    workflow_run_id = workflow_node_execution_dict.get("workflow_run_id")
    # The storage row ID can be regenerated. Older tasks carried only that ID.
    execution_id = workflow_node_execution_dict.get("node_execution_id") or workflow_node_execution_dict.get("id")
    if not execution_id:
        logger.warning("Missing billing execution ID for workflow run %s", workflow_run_id)
        return

    # 拿到费用 - 从 outputs 字段获取费用信息
    outputs = workflow_node_execution_dict.get("outputs", {})

    # 如果 outputs 是字符串，则解析 JSON；如果已经是字典，则直接使用
    if isinstance(outputs, str):
        outputs = json.loads(outputs) if outputs else {}
    elif not isinstance(outputs, dict):
        outputs = {}

    usage = outputs.get("usage", {})
    total_price = Decimal(str(usage.get("total_price", 0)))
    currency = usage.get("currency", "USD")

    if total_price <= 0:
        return
    price = total_price if currency == "USD" else total_price / Decimal(str(dify_config.RMB_TO_USD_RATE))

    try:
        created_by = workflow_node_execution_dict.get("created_by")
        created_by_role = workflow_node_execution_dict.get("created_by_role")

        payer_id = _resolve_payer_id(created_by, created_by_role)
        if created_by_role == CreatorUserRole.END_USER.value:
            payer_id = workflow_node_execution_dict.get("payer_account_id")
        if not payer_id:
            return

        if not claim_charge(
            db.session,
            charge_key=f"workflow:{workflow_run_id or ''}:{execution_id}",
            payer_account_id=payer_id,
            price_usd=price,
        ):
            db.session.commit()
            logger.info("Already charged workflow run %s, node execution %s", workflow_run_id, execution_id)
            return

        # 使用原子更新，避免并发问题，并减少一次查询
        # UPDATE ... SET used_quota = used_quota + price WHERE account_id = ?
        rows_updated = (
            db.session.query(AccountMoneyExtend)
            .filter(AccountMoneyExtend.account_id == payer_id)
            .update({"used_quota": AccountMoneyExtend.used_quota + price}, synchronize_session=False)
        )

        if rows_updated == 0:
            # 记录不存在，创建新记录
            db.session.execute(
                insert(AccountMoneyExtend).values(
                    account_id=payer_id, used_quota=price, total_quota=dify_config.ACCOUNT_TOTAL_QUOTA
                )
            )

        # 扣掉密钥的钱
        if workflow_run_id:
            # 只查询需要的字段
            api_token_id_result = (
                db.session.query(ApiTokenMessageJoinsExtend.app_token_id)
                .filter(ApiTokenMessageJoinsExtend.record_id == workflow_run_id)
                .first()
            )

            if api_token_id_result and api_token_id_result.app_token_id:
                app_token_id = api_token_id_result.app_token_id
                db.session.query(ApiTokenMoneyExtend).filter(ApiTokenMoneyExtend.app_token_id == app_token_id).update(
                    {
                        "accumulated_quota": func.coalesce(ApiTokenMoneyExtend.accumulated_quota, 0) + price,
                        "day_used_quota": func.coalesce(ApiTokenMoneyExtend.day_used_quota, 0) + price,
                        "month_used_quota": func.coalesce(ApiTokenMoneyExtend.month_used_quota, 0) + price,
                    },
                    synchronize_session=False,
                )

        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        logger.exception(
            "Failed to charge workflow run %s, node execution %s",
            workflow_run_id,
            execution_id,
        )
        raise self.retry(exc=exc, countdown=60) from exc
