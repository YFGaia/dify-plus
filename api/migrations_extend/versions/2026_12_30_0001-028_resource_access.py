"""Add opt-in application policies, membership bindings and independent change history.

Revision ID: 028_resource_access
Revises: 027_billing_receipt
"""

import sqlalchemy as sa
from alembic import op

from models.types import AdjustedJSON, StringUUID

revision = "028_resource_access"
down_revision = "027_billing_receipt"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Leave existing apps unconfigured and preserve all upstream tables."""
    op.create_table(
        "resource_policy_extend",
        sa.Column("tenant_id", StringUUID(), nullable=False),
        sa.Column("app_id", StringUUID(), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_by", StringUUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.current_timestamp(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "app_id", name="resource_policy_extend_pkey"),
    )
    op.create_table(
        "resource_binding_extend",
        sa.Column("tenant_id", StringUUID(), nullable=False),
        sa.Column("app_id", StringUUID(), nullable=False),
        sa.Column("account_id", StringUUID(), nullable=False),
        sa.Column("membership_id", StringUUID(), nullable=False),
        sa.Column("template", sa.String(16), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "app_id", "account_id", name="resource_binding_extend_pkey"),
    )
    op.create_table(
        "resource_policy_event_extend",
        sa.Column("tenant_id", StringUUID(), nullable=False),
        sa.Column("app_id", StringUUID(), nullable=False),
        sa.Column("actor_id", StringUUID(), nullable=False),
        sa.Column("request_id", StringUUID(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("after_snapshot", AdjustedJSON(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.current_timestamp(), nullable=False),
        sa.PrimaryKeyConstraint(
            "tenant_id", "app_id", "actor_id", "request_id", name="resource_policy_event_extend_pkey"
        ),
    )
    op.create_index(
        "resource_policy_event_extend_revision_idx", "resource_policy_event_extend", ["tenant_id", "app_id", "revision"]
    )


def downgrade() -> None:
    """Only after stopping callers and backing up policies. Dropping them removes restrictions."""
    op.drop_table("resource_policy_event_extend")
    op.drop_table("resource_binding_extend")
    op.drop_table("resource_policy_extend")
