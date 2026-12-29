"""Coordinate Plus quota writes in the caller's existing billing transaction."""

from decimal import Decimal

from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, scoped_session

from models.billing_receipt_extend import BillingReceiptExtend


def claim_charge(
    session: Session | scoped_session, *, charge_key: str, payer_account_id: str, price_usd: Decimal
) -> bool:
    """Claim a positive admitted charge once. Only its owner may increment usage in this transaction.

    The caller must commit both writes together or roll back both on error. A duplicate
    returns False without rolling back other work, and unrelated errors propagate.
    """
    dialect = session.get_bind().dialect.name
    if dialect in {"postgresql", "sqlite"}:
        insert = sqlite.insert if dialect == "sqlite" else postgresql.insert
        key = BillingReceiptExtend.charge_key
        statement = (
            insert(BillingReceiptExtend)
            .values(charge_key=charge_key, payer_account_id=payer_account_id, price_usd=price_usd)
            .on_conflict_do_nothing(index_elements=[key])
        )
        return session.scalar(statement.returning(key)) is not None

    # MySQL does not distinguish an unchanged duplicate from an insert via rowcount.
    # Flush unrelated pending work outside the savepoint and verify the exact receipt.
    session.flush()
    try:
        with session.begin_nested():
            session.add(
                BillingReceiptExtend(charge_key=charge_key, payer_account_id=payer_account_id, price_usd=price_usd)
            )
    except IntegrityError as exc:
        if dialect == "mysql" and exc.orig and exc.orig.args[:1] == (1062,):
            existing = session.get(BillingReceiptExtend, charge_key, with_for_update=True)
            if existing is not None and existing.charge_key == charge_key:
                return False
        raise
    return True
