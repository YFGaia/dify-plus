"""Revocable references to team credentials. No provider config, ciphertext or token is copied."""

from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from models.base import TypeBase
from models.types import StringUUID


class WorkspaceCredentialGrantExtend(TypeBase):
    __tablename__ = "workspace_credential_grant_extend"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "kind", "credential_id", name="workspace_credential_target_key"),
        sa.CheckConstraint("source_tenant_id <> tenant_id", name="workspace_credential_distinct_tenants"),
    )

    id: Mapped[str] = mapped_column(StringUUID, primary_key=True, default_factory=lambda: str(uuid4()), init=False)
    tenant_id: Mapped[str] = mapped_column(StringUUID)
    source_tenant_id: Mapped[str] = mapped_column(StringUUID)
    kind: Mapped[str] = mapped_column(sa.String(16))
    credential_id: Mapped[str] = mapped_column(StringUUID)
