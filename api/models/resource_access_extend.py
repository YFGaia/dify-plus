"""App policy and membership grants are local to the owning workspace.

History stays independent of live rows so a missing policy can fail closed.
"""

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from models.base import TypeBase
from models.types import AdjustedJSON, StringUUID


class ResourcePolicyExtend(TypeBase):
    """Only one current revision may govern an app."""

    __tablename__ = "resource_policy_extend"

    tenant_id: Mapped[str] = mapped_column(StringUUID, primary_key=True)
    app_id: Mapped[str] = mapped_column(StringUUID, primary_key=True)
    mode: Mapped[str] = mapped_column(sa.String(16))
    state: Mapped[str] = mapped_column(sa.String(16))
    revision: Mapped[int] = mapped_column(sa.Integer)
    updated_by: Mapped[str] = mapped_column(StringUUID)
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime, server_default=sa.func.current_timestamp(), onupdate=sa.func.current_timestamp(), init=False
    )


class ResourceBindingExtend(TypeBase):
    """A direct grant belongs to one membership, not to later re-joins by the same account."""

    __tablename__ = "resource_binding_extend"

    tenant_id: Mapped[str] = mapped_column(StringUUID, primary_key=True)
    app_id: Mapped[str] = mapped_column(StringUUID, primary_key=True)
    account_id: Mapped[str] = mapped_column(StringUUID, primary_key=True)
    membership_id: Mapped[str] = mapped_column(StringUUID)
    template: Mapped[str] = mapped_column(sa.String(16))


class ResourcePolicyEventExtend(TypeBase):
    """Scope idempotency to the actor and resource. Store policy facts only, never application content."""

    __tablename__ = "resource_policy_event_extend"
    __table_args__ = (sa.Index("resource_policy_event_extend_revision_idx", "tenant_id", "app_id", "revision"),)

    tenant_id: Mapped[str] = mapped_column(StringUUID, primary_key=True)
    app_id: Mapped[str] = mapped_column(StringUUID, primary_key=True)
    actor_id: Mapped[str] = mapped_column(StringUUID, primary_key=True)
    request_id: Mapped[str] = mapped_column(StringUUID, primary_key=True)
    request_hash: Mapped[str] = mapped_column(sa.String(64))
    after_snapshot: Mapped[dict[str, object]] = mapped_column(AdjustedJSON)
    revision: Mapped[int] = mapped_column(sa.Integer)
    action: Mapped[str] = mapped_column(sa.String(32))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime, server_default=sa.func.current_timestamp(), init=False)
