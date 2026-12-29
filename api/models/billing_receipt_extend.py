"""Receipts share the global scope of Plus account balances and survive source archival."""

from datetime import datetime
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from models.base import TypeBase
from models.types import StringUUID


class BillingReceiptExtend(TypeBase):
    """One charge per message or per run and logical execution, independent of the delivery and payer."""

    __tablename__ = "billing_receipt_extend"

    charge_key: Mapped[str] = mapped_column(sa.String(320), primary_key=True)
    payer_account_id: Mapped[str] = mapped_column(StringUUID)
    price_usd: Mapped[Decimal] = mapped_column(sa.Numeric(16, 7))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime, server_default=sa.func.current_timestamp(), init=False)
