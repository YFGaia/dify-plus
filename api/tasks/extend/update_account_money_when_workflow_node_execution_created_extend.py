"""Settle independent workflow model costs in the worker or an isolated broker outage fallback."""

import json
import logging

from celery import shared_task
from sqlalchemy.orm import Session, scoped_session

from configs import dify_config
from extensions.ext_database import db
from graphon.enums import BuiltinNodeTypes
from models.enums import CreatorUserRole
from repositories.billing_receipt_repository_extend import record_charge
from services.app.usage_extend import model_usage_price, reported_tokens
from services.knowledge_fs.knowledge_retrieval_v2.entities import KNOWLEDGE_RETRIEVAL_V2_NODE_TYPE
from services.system_feature_service import SystemFeatureService

logger = logging.getLogger(__name__)


def can_bill_workflow_node(node_type: str | None, node_version: str | None) -> bool:
    """Only leaf costs. Containers and tools can summarize their already billed children."""
    if node_type == BuiltinNodeTypes.LLM:
        return True
    if not SystemFeatureService.supports_workspace_billing():
        return False
    return node_type in {BuiltinNodeTypes.KNOWLEDGE_RETRIEVAL, KNOWLEDGE_RETRIEVAL_V2_NODE_TYPE} or (
        node_type == BuiltinNodeTypes.AGENT and node_version == "2"
    )


def stage_workflow_charge(session: Session | scoped_session, payload: dict) -> bool:
    """Return whether this delivery is settled. The caller owns commit and rollback."""
    if not payload:
        logger.warning("Empty workflow billing payload")
        return False
    node_type = payload.get("node_type")
    if not can_bill_workflow_node(node_type, payload.get("node_version")):
        return False
    run_id = payload.get("workflow_run_id")
    # Older tasks only carried the storage row ID.
    execution_id = payload.get("node_execution_id") or payload.get("id")
    if not execution_id:
        logger.warning("Missing billing execution ID for workflow run %s", run_id)
        return False

    if node_type == BuiltinNodeTypes.LLM:
        outputs = payload.get("outputs")
        if isinstance(outputs, str):
            outputs = json.loads(outputs) if outputs else {}
        usage = outputs.get("usage") if isinstance(outputs, dict) else None
    else:
        # Agent structured output is user-defined. Only accept the adapter's own terminal usage.
        usage = payload.get("llm_usage")
    if not isinstance(usage, dict):
        return False
    workspace_billing = SystemFeatureService.supports_workspace_billing()
    price = model_usage_price(
        usage.get("total_price"),
        usage.get("currency", "USD"),
        reported_tokens(usage),
        workspace_billing=workspace_billing,
    )
    if price is None:
        return False

    role = payload.get("created_by_role")
    if role == CreatorUserRole.ACCOUNT:
        personal_user = payload.get("created_by")
    elif role == CreatorUserRole.END_USER:
        personal_user = payload.get("payer_account_id")
    else:
        return False
    if not workspace_billing and not personal_user:
        return False
    return record_charge(
        session,
        charge_key=f"workflow:{run_id or ''}:{execution_id}",
        record_id=run_id,
        workflow_run_id=run_id,
        created_by_role=role,
        app_id=payload.get("app_id"),
        tenant_id=payload.get("tenant_id"),
        invoke_from=payload.get("invoke_from"),
        admitted_key_id=payload.get("app_token_id"),
        payer_account_id=personal_user,
        price_usd=price,
        workspace_billing=workspace_billing,
        initial_quota=dify_config.ACCOUNT_TOTAL_QUOTA,
    )


@shared_task(queue="extend_high", bind=True, max_retries=3)
def update_account_money_when_workflow_node_execution_created_extend(self, workflow_node_execution_dict: dict):
    """Commit the receipt and counters together, rolling back before retrying a failed charge."""
    payload = workflow_node_execution_dict
    try:
        if stage_workflow_charge(db.session, payload):
            db.session.commit()
    except Exception as exc:
        db.session.rollback()
        logger.exception(
            "Failed to charge workflow run %s, node execution %s",
            payload.get("workflow_run_id"),
            payload.get("node_execution_id") or payload.get("id"),
        )
        raise self.retry(exc=exc, countdown=60) from exc
