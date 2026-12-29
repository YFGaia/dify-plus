"""Deduplicate Plus message and workflow charges after cutover.

Revision ID: 027_billing_receipt
Revises: 026_system_management_scope

Existing balances and associations cannot identify individual settled costs.
Drain old deliveries before upgrading. Never infer or backfill receipts.
"""

import sqlalchemy as sa
from alembic import op

from models.types import StringUUID

revision = "027_billing_receipt"
down_revision = "026_system_management_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add an empty receipt table after revision 026, leaving prior usage intact."""
    op.create_table(
        "billing_receipt_extend",
        sa.Column("charge_key", sa.String(320), nullable=False),
        sa.Column("payer_account_id", StringUUID(), nullable=False),
        sa.Column("price_usd", sa.Numeric(16, 7), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.current_timestamp(), nullable=False),
        sa.PrimaryKeyConstraint("charge_key", name="billing_receipt_extend_pkey"),
    )


def downgrade() -> None:
    """Drop replay protection after stopping new writers. Charged balances are retained."""
    op.drop_table("billing_receipt_extend")
