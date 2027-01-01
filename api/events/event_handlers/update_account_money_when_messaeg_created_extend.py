"""Apply Plus message charges without changing conversation ownership."""

from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session, scoped_session

from configs import dify_config
from core.app.entities.app_invoke_entities import AgentAppGenerateEntity, InvokeFrom
from events.message_event import message_was_created
from extensions.ext_database import db
from models.billing_receipt_extend import BillingReceiptExtend
from models.model import Message
from repositories.billing_receipt_repository_extend import record_charge
from services.app.usage_extend import model_usage_price, reported_tokens
from services.system_feature_service import SystemFeatureService


def _message_tokens(message: Message) -> int:
    """Read persisted provider counts, including providers that return only a total."""
    tokens = (getattr(message, "message_tokens", 0) or 0) + (getattr(message, "answer_tokens", 0) or 0)
    if tokens > 0 or not isinstance(message, Message) or not message.message_metadata:
        return tokens
    try:
        metadata = message.message_metadata_dict
    except ValueError:
        return 0
    usage = metadata.get("usage") if isinstance(metadata, Mapping) else None
    return reported_tokens(usage) if isinstance(usage, Mapping) else 0


def charge_message(
    session: Session | scoped_session, *, message: Message, payer_account_id: str | None, allow_new: bool = True
) -> None:
    """Stage measured message usage once. Never create a new charge for a pre-receipt Agent message."""
    workspace_billing = SystemFeatureService.supports_workspace_billing()
    if not workspace_billing and not payer_account_id:
        return
    price = model_usage_price(
        message.total_price,
        message.currency,
        _message_tokens(message) if workspace_billing else 0,
        workspace_billing=workspace_billing,
    )
    if price is None:
        return
    charge_key = f"message:{message.id}"
    if not allow_new and (
        not workspace_billing
        or not price
        or session.scalar(select(BillingReceiptExtend.price_usd).where(BillingReceiptExtend.charge_key == charge_key))
        != 0
    ):
        return
    record_charge(
        session,
        charge_key=charge_key,
        record_id=message.id,
        app_id=message.app_id,
        invoke_from=message.invoke_from,
        payer_account_id=payer_account_id,
        price_usd=price,
        workspace_billing=workspace_billing,
        initial_quota=dify_config.ACCOUNT_TOTAL_QUOTA,
    )


@message_was_created.connect
def handle(sender: Message, **kwargs) -> None:
    """Charge admitted usage once. Guests have no personal counter. Propagate failures after local rollback."""
    entity = kwargs.get("application_generate_entity")
    if isinstance(entity, AgentAppGenerateEntity):
        # The Agent worker owns terminal usage, including after the consumer has stopped.
        return
    workspace_billing = SystemFeatureService.supports_workspace_billing()
    if workspace_billing and entity is not None and entity.invoke_from == InvokeFrom.SERVICE_API:
        payer = None
    elif sender.from_end_user_id or (
        workspace_billing and entity is not None and entity.invoke_from == InvokeFrom.OPENAPI
    ):
        # OpenAPI may also map an EndUser onto message.from_account_id. Trust the admitted identity only.
        payer = entity.extras.get("payer_account_id") if entity is not None else None
    elif entity is None or entity.invoke_from in {InvokeFrom.DEBUGGER, InvokeFrom.EXPLORE}:
        payer = sender.from_account_id
    else:
        payer = None
    if not workspace_billing and (not sender.total_price or not payer):
        return
    if workspace_billing and not sender.total_price and _message_tokens(sender) <= 0:
        return

    # Ordinary sends happen in the message transaction. Fenced WebApp sends occur after its commit.
    session = object_session(sender) if isinstance(sender, Message) else None
    if session is not None:
        charge_message(session, message=sender, payer_account_id=payer)
    else:
        try:
            charge_message(db.session, message=sender, payer_account_id=payer)
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
