from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session, aliased

from enums.account import TenantAccountRole
from models.account import Account, AccountStatus, Tenant, TenantAccountJoin, TenantStatus
from models.model import App, AppMode
from models.resource_access_extend import ResourceBindingExtend, ResourcePolicyEventExtend, ResourcePolicyExtend
from repositories.resource_access_extend import (
    app_access_allowed,
    app_access_filter,
    app_is_restricted,
    app_restricted_actions,
    batch_app_actions,
)
from services.resource_access_extend import TEMPLATE_ACTIONS, effective_actions


def _editor(session: Session) -> tuple[Tenant, Account, TenantAccountJoin]:
    tenant = Tenant(name="Workspace")
    account = Account(name="Editor", email="editor@example.com")
    membership = TenantAccountJoin(tenant_id=tenant.id, account_id=account.id, role=TenantAccountRole.EDITOR)
    session.add_all([tenant, account, membership])
    return tenant, account, membership


def _app(session: Session, tenant_id: str, name: str) -> App:
    app = App(tenant_id=tenant_id, name=name, mode=AppMode.CHAT, enable_site=True, enable_api=True)
    session.add(app)
    return app


def _policy(
    session: Session,
    app: App,
    member: TenantAccountJoin,
    *,
    mode: str = "selected",
    state: str = "active",
    template: str | None = None,
) -> ResourcePolicyExtend:
    policy = ResourcePolicyExtend(
        tenant_id=app.tenant_id, app_id=app.id, mode=mode, state=state, revision=1, updated_by=member.account_id
    )
    session.add(policy)
    if template is not None:
        session.add(
            ResourceBindingExtend(
                tenant_id=app.tenant_id,
                app_id=app.id,
                account_id=member.account_id,
                membership_id=member.id,
                template=template,
            )
        )
    return policy


def test_single_sql_list_and_effective_actions_match_all_templates(sqlite_session: Session) -> None:
    session = sqlite_session
    tenant, account, member = _editor(session)
    expected = {}
    for mode, template in [
        *(("selected", name) for name in TEMPLATE_ACTIONS),
        ("selected", None),
        ("all", None),
        ("all", "deny"),
        ("all", "unknown"),
        ("unknown", "inherit"),
    ]:
        app = _app(session, tenant.id, f"{mode}-{template}")
        _policy(session, app, member, mode=mode, template=template)
        expected[app.id] = effective_actions(role=member.role, mode=mode, state="active", template=template)
    session.flush()
    scope = {"tenant_id": tenant.id, "account_id": account.id}
    assert batch_app_actions(session, app_ids=list(expected), **scope) == expected
    for action in (*TEMPLATE_ACTIONS["inherit"], "machine", "unknown"):
        allowed = {app_id for app_id, actions in expected.items() if action in actions}
        visible = sa.select(App.id).where(app_access_filter(action=action, **scope))
        assert set(session.scalars(visible)) == allowed
        assert {
            app_id for app_id in expected if app_access_allowed(session, app_id=app_id, action=action, **scope)
        } == allowed


def test_legacy_shadow_frozen_and_orphan_rows_are_distinct(sqlite_session: Session) -> None:
    session = sqlite_session
    tenant, account, member = _editor(session)
    legacy = _app(session, tenant.id, "legacy")
    shadow = _app(session, tenant.id, "shadow")
    restored = _app(session, tenant.id, "restored")
    frozen = _app(session, tenant.id, "frozen")
    missing = _app(session, tenant.id, "missing")
    orphan = _app(session, tenant.id, "orphan")
    _policy(session, shadow, member, state="shadow", template="deny")
    _policy(session, restored, member, mode="inherit")
    _policy(session, frozen, member, mode="inherit", state="frozen")
    session.add(
        ResourcePolicyEventExtend(
            tenant_id=tenant.id,
            app_id=missing.id,
            actor_id=account.id,
            request_id=str(uuid4()),
            request_hash="a" * 64,
            after_snapshot={},
            revision=1,
            action="save",
        )
    )
    session.add(
        ResourceBindingExtend(
            tenant_id=tenant.id,
            app_id=orphan.id,
            account_id=account.id,
            membership_id=member.id,
            template="inherit",
        )
    )
    session.flush()
    for app in [legacy, shadow, restored]:
        assert not app_is_restricted(session, tenant_id=None, app_id=app.id)
        assert app_access_allowed(session, tenant_id=tenant.id, app_id=app.id, account_id=None, action="use")
    for app in [frozen, missing, orphan]:
        assert app_is_restricted(session, tenant_id=None, app_id=app.id)
        assert not app_access_allowed(session, tenant_id=tenant.id, app_id=app.id, account_id=account.id, action="view")
    assert app_is_restricted(session, tenant_id=str(uuid4()), app_id=legacy.id)
    assert app_is_restricted(session, tenant_id=None, app_id=str(uuid4()))
    rows = app_restricted_actions(
        session,
        tenant_id=tenant.id,
        account_id=account.id,
        app_ids=[legacy.id, shadow.id, restored.id, frozen.id, missing.id, orphan.id],
    )
    assert rows == {frozen.id: frozenset(), missing.id: frozenset(), orphan.id: frozenset()}


def test_page_and_count_exclude_hidden_and_foreign_apps_before_limit(sqlite_session: Session) -> None:
    session = sqlite_session
    tenant, account, member = _editor(session)
    hidden = _app(session, tenant.id, "A")
    foreign = _app(session, str(uuid4()), "B")
    shown = _app(session, tenant.id, "C")
    legacy = _app(session, tenant.id, "D")
    _policy(session, hidden, member, template="user")
    _policy(session, shown, member, template="developer")
    session.flush()
    scope = {"tenant_id": tenant.id, "account_id": account.id}
    app = aliased(App)
    visible = sa.select(app.id).where(app_access_filter(action="view", app_id=app.id, **scope))
    assert session.scalar(sa.select(sa.func.count()).select_from(visible.subquery())) == 2
    assert session.scalar(visible.order_by(app.name).limit(1)) == shown.id
    assert session.scalar(visible.order_by(app.name).offset(1).limit(1)) == legacy.id
    statements = []
    sa.event.listen(session.connection(), "before_cursor_execute", lambda *args: statements.append(args[2]))
    rows = batch_app_actions(session, app_ids=[hidden.id, foreign.id, shown.id, legacy.id], **scope)
    assert set(rows) == {hidden.id, shown.id, legacy.id}
    assert len(statements) == 1


def test_recheck_live_membership_and_role_after_each_change(sqlite_session: Session) -> None:
    session = sqlite_session
    tenant, account, member = _editor(session)
    app = _app(session, tenant.id, "private")
    policy = _policy(session, app, member, template="developer")
    session.flush()

    def allowed(action: str) -> bool:
        session.flush()
        return app_access_allowed(session, tenant_id=None, app_id=app.id, account_id=account.id, action=action)

    assert allowed("edit")
    assert not app_access_allowed(session, tenant_id=tenant.id, app_id=app.id, account_id=None, action="use")
    assert app_is_restricted(session, tenant_id=tenant.id, app_id=app.id)
    member.role = TenantAccountRole.NORMAL
    assert not allowed("edit")
    assert allowed("use")
    account.status = AccountStatus.BANNED
    assert not allowed("use")
    account.status = AccountStatus.ACTIVE
    tenant.status = TenantStatus.ARCHIVE
    assert not allowed("use")
    tenant.status = TenantStatus.NORMAL
    session.delete(member)
    assert not allowed("use")
    session.add(TenantAccountJoin(tenant_id=tenant.id, account_id=account.id, role=TenantAccountRole.OWNER))
    assert not allowed("use")
    policy.mode = "all"
    assert allowed("manage")
    policy.state = "frozen"
    assert not allowed("manage")


def test_policy_timeout_never_falls_back_to_inherited_access(unbound_session: Session) -> None:
    @sa.event.listens_for(unbound_session, "do_orm_execute")
    def timeout(_execution) -> None:
        raise sa.exc.TimeoutError("policy read timed out")

    tenant_id, app_id, account_id = str(uuid4()), str(uuid4()), str(uuid4())
    with pytest.raises(sa.exc.TimeoutError):
        app_is_restricted(unbound_session, tenant_id=None, app_id=app_id)
    with pytest.raises(sa.exc.TimeoutError):
        app_access_allowed(unbound_session, tenant_id=tenant_id, app_id=app_id, account_id=account_id, action="edit")
    with pytest.raises(sa.exc.TimeoutError):
        batch_app_actions(unbound_session, tenant_id=tenant_id, app_ids=[app_id], account_id=account_id)
