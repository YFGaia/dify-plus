"""Real account creation paths must commit their quota atomically."""

from decimal import Decimal
from unittest.mock import Mock

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session, sessionmaker

from machinery.context import RequestContext
from models.account import Account, AccountStatus, Tenant, TenantAccountJoin
from models.account_money_extend import AccountMoneyExtend
from repositories.installation_state_repository import InstallationStateRepository
from services.account.contracts import SetupInput
from services.account.email_registration_adapters import AccountLifecycleRegistrationGateway
from services.account.oauth_adapters import AccountLifecycleOAuthRegistrationGateway
from services.account.service import AccountSetupProvisioner
from services.account_errors import AccountNormalizedEmailAlreadyInUseError, SeatsLimitExceededError
from services.account_quota_service_extend import ensure_account_quota_extend
from services.entities.account_oauth_entities import OAuthAccountRegistration
from tests.helpers.unit.account_domain import AccountDomain


@pytest.fixture(autouse=True)
def quota_default(config_overrides):
    config_overrides(ACCOUNT_TOTAL_QUOTA=Decimal(15))


def _create(path: str, factory: sessionmaker[Session], domain: AccountDomain) -> str:
    if path == "email":
        return AccountLifecycleRegistrationGateway(accounts=domain.accounts).create(
            email="new@example.com",
            password="password123",
            interface_language="en-US",
            timezone=None,
            ip_address="127.0.0.1",
        )
    if path == "oauth":
        return AccountLifecycleOAuthRegistrationGateway(accounts=domain.accounts).register(
            OAuthAccountRegistration(
                email="new@example.com", name="New", language="en-US", timezone=None, ip_address="127.0.0.1"
            )
        )
    if path == "setup":
        provisioner = AccountSetupProvisioner(
            accounts=domain.accounts,
            workspaces=domain.provisioning,
            installation=InstallationStateRepository(session_factory=factory),
            telemetry=Mock(),
            credential_keys=Mock(),
        )
        provisioner.provision(
            SetupInput(
                email="new@example.com", name="New", password="password123", ip_address="127.0.0.1", language="en-US"
            )
        )
        return domain.repository.find_by_email("new@example.com").id
    with factory.begin() as session:
        inviter = Account(name="Inviter", email="inviter@example.com", status=AccountStatus.ACTIVE)
        tenant = Tenant(name="Invitation workspace")
        session.add_all([inviter, tenant])
        session.flush()
        session.add(TenantAccountJoin(tenant_id=tenant.id, account_id=inviter.id, role="owner", current=True))
        owner = RequestContext("request", None, inviter.id, tenant.id)
    return domain.invitations.invite(owner, "new@example.com", "en-US").account_id


@pytest.mark.parametrize("path", ["setup", "email", "oauth", "invitation"])
def test_each_creation_path_creates_one_quota(path, sqlite_session_factory, account_domain):
    account_id = _create(path, sqlite_session_factory, account_domain)
    with sqlite_session_factory() as session:
        quota = session.scalar(select(AccountMoneyExtend).where(AccountMoneyExtend.account_id == account_id))
        assert quota is not None
        assert quota.total_quota == Decimal(15)
        assert quota.used_quota == 0
        assert session.scalar(select(func.count()).select_from(AccountMoneyExtend)) == 1
        quota.total_quota, quota.used_quota = Decimal(77), Decimal(11)
        session.commit()
        ensure_account_quota_extend(account_id, session=session)
        ensure_account_quota_extend(account_id, session=session)
        session.commit()
        assert quota.total_quota == Decimal(77)
        assert quota.used_quota == Decimal(11)


@pytest.mark.parametrize("path", ["setup", "email", "oauth", "invitation"])
def test_quota_insert_failure_never_persists_new_account(path, sqlite_session_factory, account_domain):
    def fail(*_args):
        raise RuntimeError("quota insert failed")

    event.listen(AccountMoneyExtend, "before_insert", fail)
    try:
        with pytest.raises(Exception, match="quota insert failed"):
            _create(path, sqlite_session_factory, account_domain)
    finally:
        event.remove(AccountMoneyExtend, "before_insert", fail)
    with sqlite_session_factory() as session:
        assert session.scalar(select(Account).where(Account.email == "new@example.com")) is None
        assert session.scalar(select(func.count()).select_from(AccountMoneyExtend)) == 0


def test_existing_login_and_repeated_invitation_do_not_reset_quota(sqlite_session_factory, account_domain):
    account_id = _create("invitation", sqlite_session_factory, account_domain)
    with sqlite_session_factory() as session:
        quota = session.scalar(select(AccountMoneyExtend).where(AccountMoneyExtend.account_id == account_id))
        quota.total_quota, quota.used_quota = Decimal(99), Decimal(7)
        session.commit()
        account = session.get(Account, account_id)
        tenant = session.scalar(select(Tenant))
        inviter = session.scalar(select(Account).where(Account.email == "inviter@example.com"))
        account_domain.invitations.invite(
            RequestContext("request", None, inviter.id, tenant.id), account.email, "en-US"
        )
        account_domain.accounts.login(account.id, ip_address="127.0.0.1")
        session.expire_all()
        assert quota.total_quota == Decimal(99)
        assert quota.used_quota == Decimal(7)
        assert session.scalar(select(func.count()).select_from(AccountMoneyExtend)) == 1


def test_alias_and_seat_rejections_leave_no_additional_quota(sqlite_session_factory, account_domain):
    with sqlite_session_factory() as session:
        account_domain.accounts.create_account("n.e.w@gmail.com", "Original", "en-US")
        with pytest.raises(AccountNormalizedEmailAlreadyInUseError):
            account_domain.accounts.create_account(
                "new+tag@googlemail.com", "Alias", "en-US", check_normalized_email=True
            )
        account_domain.policy.has_account_capacity.return_value = False
        with pytest.raises(SeatsLimitExceededError):
            account_domain.accounts.create_account("another@example.com", "No seat", "en-US")
        assert session.scalar(select(func.count()).select_from(AccountMoneyExtend)) == 1
        assert session.scalar(select(func.count()).select_from(Account)) == 1


def test_dingtalk_new_account_supplies_session_and_gets_quota(sqlite_session_factory, monkeypatch, app, account_domain):
    from types import SimpleNamespace

    from sqlalchemy.orm import scoped_session

    from services import ding_talk_extend

    sessions = scoped_session(sqlite_session_factory)
    monkeypatch.setattr(ding_talk_extend, "db", SimpleNamespace(session=sessions))
    monkeypatch.setattr(ding_talk_extend.DingTalkService, "get_access_token", lambda: ("dummy-token", ""))
    monkeypatch.setattr(
        ding_talk_extend.requests,
        "post",
        lambda *_args, **_kwargs: SimpleNamespace(
            status_code=200, json=lambda: {"errcode": 0, "result": {"name": "New", "email": "ding@example.com"}}
        ),
    )
    monkeypatch.setattr(ding_talk_extend.TenantExtendService, "get_super_admin_id", lambda: SimpleNamespace(id=None))
    monkeypatch.setattr(
        ding_talk_extend.TenantExtendService, "get_super_admin_tenant_id", lambda: SimpleNamespace(id=None)
    )
    account_domain.sessions.issue.return_value = "session-tokens"
    monkeypatch.setitem(
        app.extensions,
        "application_services",
        SimpleNamespace(accounts=SimpleNamespace(lifecycle=account_domain.accounts)),
    )
    try:
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            assert ding_talk_extend.DingTalkService.auto_create_user("ding-id") == ("session-tokens", "")
        account = account_domain.repository.find_by_email("ding@example.com")
        account_domain.sessions.issue.assert_called_once_with(account.id)
        with sqlite_session_factory() as session:
            quota = session.scalar(select(AccountMoneyExtend).where(AccountMoneyExtend.account_id == account.id))
            assert quota is not None
            assert quota.used_quota == 0
            assert quota.total_quota == 15
    finally:
        sessions.remove()


def test_disabled_registration_creates_neither_account_nor_quota(sqlite_session_factory, account_domain):
    from services.account_errors import AccountNotFoundError

    account_domain.policy.is_registration_allowed.return_value = False
    with sqlite_session_factory() as session:
        with pytest.raises(AccountNotFoundError):
            account_domain.accounts.create_account("disabled@example.com", "Disabled", "en-US")
        assert session.scalar(select(func.count()).select_from(Account)) == 0
        assert session.scalar(select(func.count()).select_from(AccountMoneyExtend)) == 0


def test_setup_late_failure_cleans_only_its_new_quota(sqlite_session_factory, account_domain, monkeypatch):
    from uuid import uuid4

    unrelated_id = str(uuid4())
    with sqlite_session_factory.begin() as session:
        session.add(AccountMoneyExtend(id=str(uuid4()), account_id=unrelated_id, total_quota=99, used_quota=7))

    def fail_workspace(*_args, **_kwargs):
        raise RuntimeError("workspace failed")

    monkeypatch.setattr(account_domain.provisioning, "create_owner_workspace", fail_workspace)
    with pytest.raises(ValueError, match="workspace failed"):
        _create("setup", sqlite_session_factory, account_domain)
    with sqlite_session_factory() as session:
        rows = session.scalars(select(AccountMoneyExtend)).all()
        assert len(rows) == 1
        assert (rows[0].account_id, rows[0].total_quota, rows[0].used_quota) == (unrelated_id, 99, 7)
        assert session.scalar(select(Account).where(Account.email == "new@example.com")) is None
