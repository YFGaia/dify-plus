"""Read application restrictions from one database snapshot per decision.

These predicates supplement the existing authorization checks. Unconfigured
apps keep upstream behavior. Never turn a failed database read into a grant.
"""

from collections.abc import Iterator, Sequence

import sqlalchemy as sa
from sqlalchemy.orm import InstrumentedAttribute, Session

from models.account import Account, AccountStatus, Tenant, TenantAccountJoin, TenantStatus
from models.model import App, EndUser
from models.resource_access_extend import ResourceBindingExtend as Binding
from models.resource_access_extend import ResourcePolicyEventExtend as Event
from models.resource_access_extend import ResourcePolicyExtend as Policy
from services.resource_access_extend import ROLE_ACTIONS, TEMPLATE_ACTIONS, effective_actions


def _inherited() -> sa.ColumnElement[bool]:
    """Identify legacy and non-enforcing rows. Orphaned history or grants must not reopen an app."""
    has_events = sa.exists().where(Event.tenant_id == App.tenant_id, Event.app_id == App.id).correlate(App)
    has_bindings = sa.exists().where(Binding.tenant_id == App.tenant_id, Binding.app_id == App.id).correlate(App)
    return sa.or_(sa.and_(Policy.app_id.is_(None), ~has_events, ~has_bindings), _non_enforcing_policy())


def _non_enforcing_policy() -> sa.ColumnElement[bool]:
    """Accept only known shadow policies and explicitly inherited live policies."""
    return sa.or_(
        sa.and_(Policy.state == "shadow", Policy.mode.in_(("inherit", "all", "selected"))),
        sa.and_(Policy.state == "active", Policy.mode == "inherit"),
    )


def workspace_archive_filter(tenant_id: str) -> sa.ColumnElement[bool]:
    """A monthly ZIP cannot exclude individual apps. Check even deleted apps and orphaned policy records."""
    live_policies = sa.select(Policy.app_id).where(Policy.tenant_id == tenant_id)
    return sa.and_(
        ~sa.exists().where(Policy.tenant_id == tenant_id, ~_non_enforcing_policy()),
        ~sa.exists().where(Event.tenant_id == tenant_id, Event.app_id.not_in(live_policies)),
        ~sa.exists().where(Binding.tenant_id == tenant_id, Binding.app_id.not_in(live_policies)),
    )


def active_app_workspace_filter() -> sa.ColumnElement[bool]:
    """For a query over App, require its persisted owner workspace to exist and remain active."""
    return (
        sa.select(Tenant.id)
        .where(Tenant.id == App.tenant_id, Tenant.status == TenantStatus.NORMAL)
        .correlate(App)
        .exists()
    )


def _apps(tenant_id: str | None) -> sa.Select[tuple[str]]:
    """Scope by the real app owner. None is for callers that only have a globally unique app ID."""
    query = (
        sa.select(App.id)
        .select_from(App)
        .outerjoin(Policy, sa.and_(Policy.tenant_id == App.tenant_id, Policy.app_id == App.id))
        .correlate(None)
    )
    if tenant_id is not None:
        query = query.where(App.tenant_id == tenant_id)
    return query


def _member_rows(tenant_id: str | None, account_id: str) -> sa.Select:
    """Join live membership, never the current UI workspace flag or a grant from a previous membership."""
    return (
        _apps(tenant_id)
        .outerjoin(Tenant, Tenant.id == App.tenant_id)
        .outerjoin(Account, Account.id == account_id)
        .outerjoin(
            TenantAccountJoin,
            sa.and_(
                TenantAccountJoin.tenant_id == App.tenant_id,
                TenantAccountJoin.account_id == Account.id,
                Account.status == AccountStatus.ACTIVE,
                Tenant.status == TenantStatus.NORMAL,
            ),
        )
        .outerjoin(
            Binding,
            sa.and_(
                Binding.tenant_id == App.tenant_id,
                Binding.app_id == App.id,
                Binding.account_id == TenantAccountJoin.account_id,
                Binding.membership_id == TenantAccountJoin.id,
            ),
        )
    )


def _allowed_apps(
    tenant_id: str | None,
    account_id: str | None,
    action: str,
    *,
    require_current: bool = False,
    web_end_user_id: str | None = None,
) -> sa.Select:
    """Compute the same intersection as effective_actions for SQL filtering before count and pagination."""
    if account_id is None or action not in TEMPLATE_ACTIONS["inherit"]:
        return _apps(tenant_id).where(_inherited())
    roles = [role for role, actions in ROLE_ACTIONS.items() if action in actions]
    templates = [name for name, actions in TEMPLATE_ACTIONS.items() if action in actions]
    web_binding: sa.ColumnElement[bool] = sa.true()
    if web_end_user_id is not None:
        web_binding = (
            sa.exists()
            .where(
                EndUser.id == web_end_user_id,
                EndUser.tenant_id == App.tenant_id,
                EndUser.app_id == App.id,
                EndUser.account_id == account_id,
            )
            .correlate(App)
        )
    return _member_rows(tenant_id, account_id).where(
        sa.or_(
            _inherited(),
            sa.and_(
                Policy.state == "active",
                Policy.mode.in_(("all", "selected")),
                TenantAccountJoin.role.in_(roles),
                TenantAccountJoin.current.is_(True) if require_current else sa.true(),
                web_binding,
                sa.or_(
                    Binding.template.in_(templates),
                    sa.and_(Policy.mode == "all", Binding.template.is_(None)),
                ),
            ),
        )
    )


def app_access_filter(
    *,
    tenant_id: str | None,
    account_id: str | None,
    action: str,
    app_id: InstrumentedAttribute[str] | sa.ColumnElement[str] = App.id,
) -> sa.ColumnElement[bool]:
    """Constrain an app ID column to allowed apps before listing. Missing accounts only see inherited apps."""
    return app_id.in_(_allowed_apps(tenant_id, account_id, action))


def machine_app_filter(
    tenant_id: str | None, app_id: InstrumentedAttribute[str] | sa.ColumnElement[str] = App.id
) -> sa.ColumnElement[bool]:
    """Restrict machines to inherited apps. None resolves ownership via the actual app, never the initiating user."""
    return app_access_filter(tenant_id=tenant_id, account_id=None, action="machine", app_id=app_id)


def app_access_allowed(
    session: Session,
    *,
    tenant_id: str | None,
    app_id: str,
    account_id: str | None,
    action: str,
    require_current: bool = False,
    web_end_user_id: str | None = None,
) -> bool:
    """Deny missing apps and owner mismatches. Live execution also requires an active workspace for inherited apps."""
    query = _allowed_apps(
        tenant_id, account_id, action, require_current=require_current, web_end_user_id=web_end_user_id
    ).where(App.id == app_id)
    if require_current:
        query = query.where(active_app_workspace_filter())
    return session.scalar(query) is not None


def app_is_restricted(session: Session, *, tenant_id: str | None, app_id: str) -> bool:
    """Return whether an app must block anonymous and machine access, including unknown resources."""
    return not app_access_allowed(session, tenant_id=tenant_id, app_id=app_id, account_id=None, action="machine")


def iter_app_access(
    session: Session, *, tenant_id: str, app_ids: Sequence[str], account_id: str
) -> Iterator[tuple[str, frozenset[str], bool]]:
    """Read each local app's actions and control flag together so they describe one policy version."""
    if not app_ids:
        return
    query = (
        _member_rows(tenant_id, account_id)
        .add_columns(
            TenantAccountJoin.role, Policy.mode, Policy.state, Binding.template, _inherited().label("inherited")
        )
        .where(App.id.in_(app_ids))
    )
    for app_id, role, mode, state, template, inherited in session.execute(query):
        actions = effective_actions(
            role=role, mode="inherit" if inherited else mode, state="active" if inherited else state, template=template
        )
        yield app_id, actions, not inherited


def batch_app_actions(
    session: Session, *, tenant_id: str, app_ids: Sequence[str], account_id: str
) -> dict[str, frozenset[str]]:
    """Return projected actions for existing apps in this workspace, including inherited role ceilings."""
    rows = iter_app_access(session, tenant_id=tenant_id, app_ids=app_ids, account_id=account_id)
    return {key: actions for key, actions, _ in rows}


def app_restricted_actions(
    session: Session, *, tenant_id: str, app_ids: Sequence[str], account_id: str
) -> dict[str, frozenset[str]]:
    """Annotate a previously scoped list with actions only for apps enforcing resource restrictions."""
    rows = iter_app_access(session, tenant_id=tenant_id, app_ids=app_ids, account_id=account_id)
    return {key: actions for key, actions, controlled in rows if controlled}
