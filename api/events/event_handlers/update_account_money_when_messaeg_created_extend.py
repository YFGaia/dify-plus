"""Apply Plus message charges to the admitted payer independently of conversation ownership."""

from decimal import Decimal

from sqlalchemy import func, insert
from sqlalchemy.orm import Session, object_session, scoped_session

from configs import dify_config
from core.app.entities.app_invoke_entities import AgentAppGenerateEntity, InvokeFrom
from events.message_event import message_was_created
from extensions.ext_database import db
from models.account_money_extend import AccountMoneyExtend
from models.api_token_money_extend import ApiTokenMessageJoinsExtend, ApiTokenMoneyExtend
from models.model import Message
from repositories.billing_receipt_repository_extend import claim_charge


def charge_message(session: Session | scoped_session, *, message: Message, payer_account_id: str) -> None:
    """Stage an admitted positive message cost and linked key usage once. The caller owns commit and rollback."""
    price = message.total_price
    if not price or price <= 0:
        return
    if message.currency != "USD":
        price /= Decimal(str(dify_config.RMB_TO_USD_RATE))
    if not claim_charge(
        session, charge_key=f"message:{message.id}", payer_account_id=payer_account_id, price_usd=price
    ):
        return

    updated = (
        session.query(AccountMoneyExtend)
        .filter(AccountMoneyExtend.account_id == payer_account_id)
        .update({"used_quota": AccountMoneyExtend.used_quota + price}, synchronize_session=False)
    )
    if not updated:
        session.execute(
            insert(AccountMoneyExtend).values(
                account_id=payer_account_id,
                used_quota=price,
                total_quota=dify_config.ACCOUNT_TOTAL_QUOTA,
            )
        )

    key = session.query(ApiTokenMessageJoinsExtend).filter(ApiTokenMessageJoinsExtend.record_id == message.id).first()
    if key and key.app_token_id:
        session.query(ApiTokenMoneyExtend).filter(ApiTokenMoneyExtend.app_token_id == key.app_token_id).update(
            {
                "accumulated_quota": func.coalesce(ApiTokenMoneyExtend.accumulated_quota, 0) + price,
                "day_used_quota": func.coalesce(ApiTokenMoneyExtend.day_used_quota, 0) + price,
                "month_used_quota": func.coalesce(ApiTokenMoneyExtend.month_used_quota, 0) + price,
            },
            synchronize_session=False,
        )


@message_was_created.connect
def handle(sender: Message, **kwargs) -> None:
    """Bill the Console actor or admitted EndUser once. Guests never pay. Propagate failures after local rollback."""
    entity = kwargs.get("application_generate_entity")
    if isinstance(entity, AgentAppGenerateEntity):
        # The Agent worker owns terminal usage, including after the consumer has stopped.
        return
    if sender.from_end_user_id:
        payer = entity.extras.get("payer_account_id") if entity is not None else None
    elif entity is None or entity.invoke_from in {InvokeFrom.DEBUGGER, InvokeFrom.EXPLORE}:
        payer = sender.from_account_id
    else:
        return
    if not payer or not sender.total_price:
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
