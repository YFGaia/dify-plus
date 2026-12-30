"""Serialize app writes against resource-policy changes using the same parent lock."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.account import Account, Tenant, TenantAccountJoin
from models.model import App
from repositories.resource_access_extend import app_is_restricted, app_restricted_actions
from services.errors.base import NoPermissionError
from services.resource_policy_management_extend import graph_blockers


def lock_studio_write(session: Session, *, app: App, account_id: str, action: str, require_edit: bool = False) -> bool:
    """Given a tenant-scoped app, lock its parent then revalidate the live membership in this transaction.

    Return True when additional graph/channel checks are required. Never commit or open a new transaction.
    """
    session.scalar(select(App.id).where(App.id == app.id, App.tenant_id == app.tenant_id).with_for_update())
    if not app_is_restricted(session, tenant_id=app.tenant_id, app_id=app.id):
        return False
    membership = session.scalar(
        select(TenantAccountJoin.id)
        .join(Account, Account.id == TenantAccountJoin.account_id)
        .join(Tenant, Tenant.id == TenantAccountJoin.tenant_id)
        .where(
            TenantAccountJoin.account_id == account_id,
            TenantAccountJoin.tenant_id == app.tenant_id,
            TenantAccountJoin.current.is_(True),
        )
        .with_for_update()
    )
    actions = app_restricted_actions(session, tenant_id=app.tenant_id, account_id=account_id, app_ids=[app.id])
    allowed = actions.get(app.id, ())
    if membership is None or action not in allowed or (require_edit and "edit" not in allowed):
        raise NoPermissionError("App permission denied")
    return True


def check_studio_graph(graph: object, features: object, *, conversation_variables: object = None) -> None:
    """Given a restricted draft, reject unsupported channels before storing or publishing it."""
    if graph_blockers(graph, {} if features is None else features, conversation_variables=conversation_variables):
        raise NoPermissionError("This configuration is unavailable for restricted apps.")
