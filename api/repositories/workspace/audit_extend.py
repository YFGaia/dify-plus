"""Transactional metadata for instance administrator changes to workspaces."""

from sqlalchemy.orm import Session

from models.model import OperationLog
from services.workspace.contracts import ManagedWorkspaceAction


def record_workspace_audit(
    session: Session,
    *,
    workspace_id: str,
    actor_id: str,
    action: ManagedWorkspaceAction,
    content: dict[str, str | None] | None = None,
) -> None:
    """Stage an admitted change on its existing transaction. The caller commits or rolls back both writes."""
    session.add(
        OperationLog(tenant_id=workspace_id, account_id=actor_id, action=action.value, content=content, created_ip="")
    )
