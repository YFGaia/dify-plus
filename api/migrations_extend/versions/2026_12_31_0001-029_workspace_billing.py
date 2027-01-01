"""Retain workspace attribution on new receipts without assigning any historical charges.

Revision ID: 029_workspace_billing
Revises: 028_resource_access
"""

import sqlalchemy as sa
from alembic import op

from models.types import StringUUID

revision = "029_workspace_billing"
down_revision = "028_resource_access"
branch_labels = None
depends_on = None

TABLE = "billing_receipt_extend"
INDEX = "billing_receipt_workspace_created_idx"


def upgrade() -> None:
    """Allow workspace-only receipts and leave every existing receipt unassigned."""
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column("payer_account_id", existing_type=StringUUID(), nullable=True)
        for name in ("tenant_id", "app_id", "app_token_id"):
            batch.add_column(sa.Column(name, StringUUID(), nullable=True))
        batch.create_index(INDEX, ["tenant_id", "created_at"])


def downgrade() -> None:
    """Stop writers first. Refuse incompatible receipts before dropping attribution or indexes."""
    if not op.get_context().as_sql:
        receipts = sa.table(TABLE, sa.column("payer_account_id"))
        if op.get_bind().scalar(sa.select(1).where(receipts.c.payer_account_id.is_(None)).limit(1)):
            raise RuntimeError("Workspace-only receipts require revision 029_workspace_billing.")
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column("payer_account_id", existing_type=StringUUID(), nullable=False)
        batch.drop_index(INDEX)
        for name in ("app_token_id", "app_id", "tenant_id"):
            batch.drop_column(name)
