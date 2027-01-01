from unittest.mock import Mock

import pytest
from sqlalchemy.orm import Session, sessionmaker

from core.app.entities.app_invoke_entities import InvokeFrom
from core.app.features.rate_limiting.rate_limit import RateLimit, RateLimitGenerator
from models.account import Account, Tenant, TenantAccountJoin, TenantAccountRole, TenantStatus
from models.model import App, AppMode
from models.resource_access_extend import ResourcePolicyExtend
from repositories.resource_execution_extend import ExecutionAccess, execution_allowed
from services.app_generate_service import _guard_output
from tests.helpers.unit.model_factories import make_end_user


def test_inherited_app_rechecks_workspace_after_dispatch(sqlite_session: Session) -> None:
    workspace = Tenant(name="A")
    app = App(tenant_id=workspace.id, name="A", mode=AppMode.WORKFLOW, enable_site=True, enable_api=True)
    sqlite_session.add_all([workspace, app])
    sqlite_session.commit()
    user = make_end_user(tenant_id=workspace.id, app_id=app.id, end_user_id="guest", is_anonymous=True)
    browser = ExecutionAccess.resolve(app, user, InvokeFrom.WEB_APP, None)
    machine = ExecutionAccess.resolve(app, user, InvokeFrom.SERVICE_API, None)
    assert browser.allowed(sqlite_session)
    assert machine.allowed(sqlite_session)
    workspace.status = TenantStatus.ARCHIVE
    sqlite_session.commit()
    assert not browser.allowed(sqlite_session)
    assert not machine.allowed(sqlite_session)


def test_webapp_requires_bound_actor_and_current_membership(sqlite_session: Session) -> None:
    session = sqlite_session
    tenant = Tenant(name="A")
    account = Account(name="Member", email="member@example.com")
    app = App(tenant_id=tenant.id, name="A", mode=AppMode.WORKFLOW, enable_site=True, enable_api=True)
    member = TenantAccountJoin(tenant_id=tenant.id, account_id=account.id, role=TenantAccountRole.NORMAL, current=True)
    policy = ResourcePolicyExtend(
        tenant_id=tenant.id, app_id=app.id, mode="all", state="active", revision=1, updated_by=account.id
    )
    session.add_all([tenant, account, member, app, policy])
    session.commit()
    user = make_end_user(tenant_id=tenant.id, app_id=app.id, end_user_id="test", is_anonymous=False)
    assert not execution_allowed(session, app, user, InvokeFrom.WEB_APP, web_account_id=account.id)
    user.account_id = account.id
    session.add(user)
    session.commit()
    assert not execution_allowed(session, app, user, InvokeFrom.WEB_APP)
    assert not execution_allowed(session, app, user, InvokeFrom.SERVICE_API, web_account_id=account.id)
    assert execution_allowed(session, app, user, InvokeFrom.WEB_APP, web_account_id=account.id)
    assert not execution_allowed(session, app, account, InvokeFrom.DEBUGGER)
    member.current = False
    session.commit()
    assert not execution_allowed(session, app, user, InvokeFrom.WEB_APP, web_account_id=account.id)


@pytest.mark.parametrize("initial_state", ["shadow", "active"])
def test_stream_stops_before_next_result_and_releases_quota(
    sqlite_session_factory: sessionmaker[Session], initial_state: str
) -> None:
    with sqlite_session_factory.begin() as session:
        tenant = Tenant(name="A")
        user = Account(name="Editor", email="editor@example.com")
        app = App(tenant_id=tenant.id, name="A", mode=AppMode.WORKFLOW, enable_site=True, enable_api=True)
        member = TenantAccountJoin(tenant_id=tenant.id, account_id=user.id, role=TenantAccountRole.EDITOR, current=True)
        policy = ResourcePolicyExtend(
            tenant_id=tenant.id, app_id=app.id, mode="all", state=initial_state, revision=1, updated_by=user.id
        )
        session.add_all([tenant, user, member, app, policy])
        access = ExecutionAccess.resolve(app, user, InvokeFrom.EXPLORE, None)
    limiter = Mock(spec=RateLimit)
    frames = RateLimitGenerator(limiter, (item for item in ["first", "secret"]), "request")
    stream = _guard_output(frames, access, sqlite_session_factory)
    assert stream is frames
    assert next(stream) == "first"
    with sqlite_session_factory.begin() as session:
        session.get_one(ResourcePolicyExtend, (access.tenant_id, access.app_id)).state = "frozen"
    assert list(stream) == []
    limiter.exit.assert_called_once_with("request")
