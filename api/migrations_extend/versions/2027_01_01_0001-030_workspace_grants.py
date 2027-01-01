"""Introduce opt-in workspace use grants, without copying any credential material."""

import sqlalchemy as sa
from alembic import op

from models.types import StringUUID

revision = "030_workspace_grants"
down_revision = "029_workspace_billing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workspace_credential_grant_extend",
        sa.Column("id", StringUUID(), primary_key=True),
        sa.Column("tenant_id", StringUUID(), nullable=False),
        sa.Column("source_tenant_id", StringUUID(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("credential_id", StringUUID(), nullable=False),
        sa.UniqueConstraint("tenant_id", "kind", "credential_id", name="workspace_credential_target_key"),
        sa.CheckConstraint("source_tenant_id <> tenant_id", name="workspace_credential_distinct_tenants"),
    )


def downgrade() -> None:
    op.drop_table("workspace_credential_grant_extend")
