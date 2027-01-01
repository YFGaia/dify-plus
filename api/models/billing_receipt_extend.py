"""Settled Plus charges retain their original scope after source archival."""

from datetime import datetime
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from models.base import TypeBase
from models.types import StringUUID


class BillingReceiptExtend(TypeBase):
    """Charge once per message or logical execution. Null workspace means unattributed legacy usage.

    In Community the workspace pays. The historical payer column identifies the optional personal
    limit user. Only traditional application keys have an app_token_id, never a credential value.
    """

    __tablename__ = "billing_receipt_extend"
    __table_args__ = (sa.Index("billing_receipt_workspace_created_idx", "tenant_id", "created_at"),)

    charge_key: Mapped[str] = mapped_column(sa.String(320), primary_key=True)
    payer_account_id: Mapped[str | None] = mapped_column(StringUUID)
    price_usd: Mapped[Decimal] = mapped_column(sa.Numeric(16, 7))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime, server_default=sa.func.current_timestamp(), init=False)
    tenant_id: Mapped[str | None] = mapped_column(StringUUID, default=None)
    app_id: Mapped[str | None] = mapped_column(StringUUID, default=None)
    app_token_id: Mapped[str | None] = mapped_column(StringUUID, default=None)
