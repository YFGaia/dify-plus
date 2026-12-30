"""Verify Console cookie and WebApp identity separately against persisted applications."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from flask import Flask, request
from sqlalchemy.orm import Session, sessionmaker
from werkzeug.exceptions import Unauthorized

from controllers.console import wraps as console_wraps
from controllers.web import completion, login, workflow, wraps
from controllers.web.error import WebAppAuthAccessDeniedError, WebAppNotFoundError
from controllers.web.passport import PassportResource
from extensions.ext_application_services import ApplicationServices
from extensions.ext_login import bind_account_loader
from libs.passport import PassportService
from libs.token import _real_cookie_name
from models.account import Account, AccountStatus, Tenant, TenantAccountJoin, TenantAccountRole
from models.enums import CustomizeTokenStrategy, EndUserType
from models.model import App, AppMode, AppModelConfig, EndUser, Site
from models.model_extend import AppExtend
from models.resource_access_extend import ResourcePolicyExtend
from models.workflow import Workflow, WorkflowType
from repositories.app.console_repository import ConsoleAppRepository
from services.consumer_service import ConsumerIdentity
from services.entities.passport_entities import WebAppResourceAccess
from services.webapp_actor_extend import verified_console_account
from services.webapp_console_identity_extend import get_console_account_extend


@pytest.fixture
def _signing_key(config_overrides) -> None:
    """Configure the test signing key before the service graph captures it."""
    config_overrides(SECRET_KEY="signed-console-cookie-test-secret-32-bytes", COOKIE_DOMAIN="")


@pytest.fixture
def persisted(
    _signing_key: None,
    app: Flask,
    sqlite_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    account_application_services: ApplicationServices,
) -> Account:
    """Use real workspace admission, signed credentials and the isolated unit database."""
    monkeypatch.setattr(console_wraps, "_is_setup_completed", lambda: True)
    app.extensions["application_services"] = account_application_services
    bind_account_loader(app, account_application_services.accounts.identity.load_user)
    account = Account(name="Console", email="console@example.com", status=AccountStatus.ACTIVE)
    tenant = Tenant(name="Workspace")
    sqlite_session.add_all(
        [
            account,
            tenant,
            TenantAccountJoin(account_id=account.id, tenant_id=tenant.id, role=TenantAccountRole.OWNER, current=True),
        ]
    )
    sqlite_session.commit()
    return account


def _publish(session: Session, account_id: str, mode: AppMode, code: str, enabled: bool | None) -> tuple[App, EndUser]:
    """Seed a published site, its anonymous browser session and the per-app Console switch."""
    model = App(tenant_id=str(uuid4()), name=code, mode=mode, enable_site=True, enable_api=True)
    session.add(model)
    if mode == AppMode.WORKFLOW:
        published = Workflow.new(
            tenant_id=model.tenant_id,
            app_id=model.id,
            type=WorkflowType.WORKFLOW,
            version="published",
            graph='{"nodes":[]}',
            features="{}",
            created_by=account_id,
            environment_variables=[],
            conversation_variables=[],
            rag_pipeline_variables=[],
        )
        session.add(published)
        model.workflow_id = published.id
    else:
        config = AppModelConfig(app_id=model.id)
        session.add(config)
        session.flush()
        model.app_model_config_id = config.id
    user = EndUser(
        app_id=model.id,
        tenant_id=model.tenant_id,
        type=EndUserType.BROWSER,
        session_id="browser",
        external_user_id="old-bound-account",
        _is_anonymous=True,
    )
    session.add_all(
        [
            user,
            AppExtend(app_id=model.id, webapp_auth_enabled=enabled),
            Site(
                app_id=model.id,
                title=code,
                code=code,
                default_language="en-US",
                customize_token_strategy=CustomizeTokenStrategy.NOT_ALLOW,
            ),
        ]
    )
    session.commit()
    return model, user


def _cookie(account_id: str, **overrides: object) -> str:
    """Issue a synthetic Console cookie, optionally overriding claims for rejection tests."""
    token = PassportService().issue(
        {
            "sub": "Console API Passport",
            "user_id": account_id,
            "exp": datetime.now(UTC) + timedelta(minutes=5),
            **overrides,
        }
    )
    return f"{_real_cookie_name('access_token')}={token}"


def test_only_active_console_cookie_admits_a_payer(app: Flask, persisted: Account, sqlite_session: Session) -> None:
    """Reject other token purposes, malformed and expired claims, and accounts without a live identity."""
    cookie = _cookie(persisted.id)
    token = cookie.split("=", 1)[1]
    for headers in (
        {"Authorization": f"Bearer {token}"},
        {"Cookie": f"webapp_access_token={token}", "X-App-Passport": token},
        {"Cookie": _cookie(persisted.id, sub="Web API Passport")},
        {"Cookie": _cookie(persisted.id, token_source="webapp")},
        {"Cookie": _cookie(persisted.id, exp=1)},
        {"Cookie": _cookie(persisted.id, exp=None)},
        {"Cookie": _cookie(str(uuid4()))},
        {"Cookie": cookie + "corrupt"},
    ):
        with app.test_request_context("/", headers=headers):
            assert get_console_account_extend(request) is None
    with app.test_request_context("/", headers={"Cookie": cookie}):
        assert get_console_account_extend(request) == persisted.id
    persisted.status = AccountStatus.BANNED
    sqlite_session.commit()
    with app.test_request_context("/", headers={"Cookie": cookie}):
        assert get_console_account_extend(request) is None


def test_status_preserves_separate_console_identity_and_app_switch(
    app: Flask, persisted: Account, sqlite_session: Session
) -> None:
    """Public access is per published site. Missing and invalid codes never imply public access."""
    with app.test_request_context("/web/login/status"):
        assert login.LoginStatusApi().get() == {
            "logged_in": False,
            "app_logged_in": False,
            "console_logged_in": False,
            "webapp_auth_enabled_extend": True,
        }
    with app.test_request_context("/web/login/status?app_code=missing"), pytest.raises(WebAppNotFoundError):
        login.LoginStatusApi().get()
    for enabled in (None, True, False):
        code = f"site-{enabled}"
        _publish(sqlite_session, persisted.id, AppMode.CHAT, code, enabled)
    for enabled in (False, True, None):
        for authenticated in (True, False):
            headers = {"Cookie": _cookie(persisted.id)} if authenticated else {}
            with app.test_request_context(f"/web/login/status?app_code=site-{enabled}", headers=headers):
                status = login.LoginStatusApi().get()
            assert status["console_logged_in"] is authenticated
            assert status["app_logged_in"] is False
            assert status["webapp_auth_enabled_extend"] is (enabled is not False)


@pytest.mark.parametrize(
    ("mode", "endpoint"),
    [
        (AppMode.COMPLETION, completion.CompletionApi),
        (AppMode.CHAT, completion.ChatApi),
        (AppMode.WORKFLOW, workflow.WorkflowRunApi),
    ],
)
def test_persisted_generation_matrix(
    app: Flask,
    persisted: Account,
    sqlite_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    account_application_services: ApplicationServices,
    mode: AppMode,
    endpoint,
) -> None:
    """A Web passport proves the browser identity. Only a matching admitted actor can pay for generation."""
    generated = []
    monkeypatch.setattr(
        account_application_services.app_generation,
        "generate",
        lambda **kwargs: generated.append(kwargs) or {"ok": True},
    )
    monkeypatch.setattr(completion.AppGenerateServiceExtend, "calculate_cumulative_usage", lambda **_kwargs: None)
    view = wraps.validate_jwt_token(endpoint().post)
    for enabled in (None, True, False):
        code = f"site-{enabled}"
        model, user = _publish(sqlite_session, persisted.id, mode, code, enabled)
        token = PassportService().issue(
            {
                "sub": "Web API Passport",
                "app_id": model.id,
                "app_code": code,
                "end_user_id": user.id,
                "exp": datetime.now(UTC) + timedelta(minutes=5),
            }
        )
        for authenticated in (True, False):
            generated.clear()
            headers = {"X-App-Code": code, "X-App-Passport": token, "Authorization": f"Bearer {token}"}
            if authenticated:
                headers["Cookie"] = _cookie(persisted.id)
            payload = {
                "inputs": {},
                "query": "hello",
                "account_id": "forged",
                "from_account_id": "forged",
                "payer_account_id": "forged",
            }
            with app.test_request_context("/", method="POST", json=payload, headers=headers):
                if not authenticated and enabled is not False:
                    with pytest.raises(Unauthorized, match="Console login required"):
                        view()
                    assert generated == []
                else:
                    assert view().get_json() == {"ok": True}
                    (call,) = generated
                    assert call["payer_account_id"] == (persisted.id if authenticated else None)
                    assert call["user"].id == user.id
                    assert call["user"].account_id is None
                    assert {"account_id", "from_account_id", "payer_account_id"}.isdisjoint(call["args"])
                assert verified_console_account(model.id, user.id) is None
            sqlite_session.refresh(user)
            assert user.external_user_id == "old-bound-account"
            assert user.account_id is None


def test_audio_access_uses_the_same_verified_console_actor(
    app: Flask, persisted: Account, sqlite_session: Session
) -> None:
    """The audio handler must admit the owner of a dual-identity answer and clear it after dispatch."""
    from controllers.web.audio import _admit_audio

    model, user = _publish(sqlite_session, persisted.id, AppMode.CHAT, "audio-site", False)
    token = PassportService().issue(
        {
            "sub": "Web API Passport",
            "app_id": model.id,
            "app_code": "audio-site",
            "end_user_id": user.id,
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        }
    )
    headers = {"X-App-Code": "audio-site", "X-App-Passport": token, "Cookie": _cookie(persisted.id)}
    with app.test_request_context("/", method="POST", headers=headers):
        assert _admit_audio(lambda ref, _: verified_console_account(ref.app_id, ref.end_user_id))() == persisted.id
        assert verified_console_account(model.id, user.id) is None


def test_controlled_passport_rechecks_membership_and_never_adopts_guest(
    app: Flask,
    persisted: Account,
    sqlite_session: Session,
    account_application_services: ApplicationServices,
    sqlite_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Shadow preserves anonymous restoration. Activation requires the live, matching Console actor on every read."""
    model, guest = _publish(sqlite_session, persisted.id, AppMode.CHAT, "controlled", True)
    membership = sqlite_session.query(TenantAccountJoin).filter_by(account_id=persisted.id).one()
    model.tenant_id = guest.tenant_id = membership.tenant_id
    policy = ResourcePolicyExtend(
        tenant_id=model.tenant_id, app_id=model.id, mode="all", state="shadow", revision=1, updated_by=persisted.id
    )
    sqlite_session.add(policy)
    sqlite_session.commit()
    headers = {"X-App-Code": "controlled", "Cookie": _cookie(persisted.id)}

    def issue() -> str:
        with app.test_request_context("/passport?user_id=browser", headers=headers):
            return PassportResource().get()["access_token"]

    def status() -> bool:
        with app.test_request_context("/login/status?app_code=controlled", headers=headers):
            return login.LoginStatusApi().get()["app_logged_in"]

    headers["X-App-Passport"] = issue()
    with app.test_request_context("/site", headers=headers):
        assert wraps.decode_jwt_token()[1].id == guest.id
    policy.state = "active"
    sqlite_session.commit()
    assert not status()
    with app.test_request_context("/site", headers=headers), pytest.raises(Unauthorized):
        wraps.decode_jwt_token()
    headers["X-App-Passport"] = issue()
    assert status()
    with app.test_request_context("/site", headers=headers):
        _, bound = wraps.decode_jwt_token()
        assert bound.id != guest.id
        assert bound.account_id == persisted.id

    def generate(**kwargs) -> dict[str, bool]:
        assert verified_console_account(model.id, bound.id) == persisted.id
        assert kwargs["payer_account_id"] == persisted.id
        assert kwargs["user"].id == bound.id
        return {"ok": True}

    monkeypatch.setattr(account_application_services.app_generation, "generate", generate)
    monkeypatch.setattr(completion.AppGenerateServiceExtend, "calculate_cumulative_usage", lambda **_kwargs: None)
    with app.test_request_context("/", method="POST", headers=headers, json={"inputs": {}, "query": "hello"}):
        assert wraps.validate_jwt_token(completion.ChatApi().post)().get_json() == {"ok": True}
        assert verified_console_account(model.id, bound.id) is None
    assert PassportService().verify(issue())["end_user_id"] == bound.id
    assert persisted.id not in str(PassportService().verify(headers["X-App-Passport"]))
    with app.test_request_context("/site", headers={**headers, "Cookie": ""}), pytest.raises(Unauthorized):
        wraps.decode_jwt_token()
    other = Account(name="Second", email="second@example.com", status=AccountStatus.ACTIVE)
    sqlite_session.add_all(
        [
            other,
            TenantAccountJoin(
                account_id=other.id, tenant_id=model.tenant_id, role=TenantAccountRole.NORMAL, current=True
            ),
        ]
    )
    sqlite_session.commit()
    with (
        app.test_request_context("/site", headers={**headers, "Cookie": _cookie(other.id)}),
        pytest.raises(Unauthorized),
    ):
        wraps.decode_jwt_token()
    history = ConsoleAppRepository(session_factory=sqlite_session_factory)
    identity = ConsumerIdentity(persisted.id)
    assert [record.id for record in history.by_ids(identity, [model.id])] == [model.id]
    membership.current = False
    sqlite_session.commit()
    assert not history.by_ids(identity, [model.id])
    assert (
        account_application_services.webapp_access.resource_access(model.id, persisted.id)
        == WebAppResourceAccess.DENIED
    )
    membership.current = True
    policy.mode = "selected"
    sqlite_session.commit()
    with app.test_request_context("/site", headers=headers), pytest.raises(WebAppAuthAccessDeniedError):
        wraps.decode_jwt_token()
    assert not status()
    with pytest.raises(WebAppAuthAccessDeniedError):
        issue()
    sqlite_session.refresh(guest)
    assert guest.account_id is None
