"""Signed WebApp passports must honor the caller's explicit app scope."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from flask import Flask
from sqlalchemy.orm import Session
from werkzeug.exceptions import Unauthorized

from controllers.web import wraps
from controllers.web.error import WebAppAuthAccessDeniedError
from enums import WebAppAccessMode
from extensions.ext_application_services import ApplicationServices
from libs.passport import PassportService
from libs.token import _real_cookie_name
from models.model import AppMode
from services.web_passport_gateways import PassportTokenGateway
from tests.unit_tests.controllers.web.test_web_login_extend import _publish


@pytest.fixture
def passport_apps(
    app: Flask,
    sqlite_session: Session,
    config_overrides,
    monkeypatch: pytest.MonkeyPatch,
    application_service_graph: ApplicationServices,
) -> list[tuple[str, str, str, str]]:
    """Issue real browser credentials for three published applications."""
    config_overrides(SECRET_KEY="synthetic-webapp-scope-test-key-at-least-32-bytes")
    app.extensions["application_services"] = application_service_graph
    monkeypatch.setattr(
        application_service_graph.web_passport, "_tokens", PassportTokenGateway(passport=PassportService())
    )
    monkeypatch.setattr(application_service_graph.webapp_access, "_webapp_auth_enabled", False)
    fixtures = []
    for mode in (AppMode.COMPLETION, AppMode.CHAT, AppMode.WORKFLOW):
        code = f"scope-{mode.value}"
        model, user = _publish(sqlite_session, str(uuid4()), mode, code, False)
        token = PassportService().issue(
            {
                "sub": "Web API Passport",
                "app_code": code,
                "app_id": model.id,
                "end_user_id": user.id,
                "exp": datetime.now(UTC) + timedelta(minutes=5),
            }
        )
        fixtures.append((model.id, user.id, code, token))
    return fixtures


def test_same_app_passport_requires_explicit_app_code(app: Flask, passport_apps) -> None:
    """Accept app-matched headers, queries and cookies. A passport alone cannot choose the app."""
    for app_id, user_id, code, token in passport_apps:
        for headers, argument in (
            ({"X-App-Code": code, "X-App-Passport": token}, None),
            ({"X-App-Passport": token}, code),
            ({"X-App-Code": code, "Cookie": f"{_real_cookie_name('passport-' + code)}={token}"}, None),
        ):
            with app.test_request_context("/site", headers=headers):
                model, user = wraps.decode_jwt_token(app_code=argument, user_id="browser")
                assert (model.id, user.id) == (app_id, user_id)
        with (
            app.test_request_context("/site", headers={"X-App-Passport": token}),
            pytest.raises(Unauthorized, match="X-App-Code"),
        ):
            wraps.decode_jwt_token()


def test_cross_app_scope_rejected_before_identity_lookup(
    app: Flask, passport_apps, application_service_graph: ApplicationServices, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject a wrong code before resolving an actor, including the Enterprise public challenge path."""

    def unexpected_identity(*_args: object) -> None:
        raise AssertionError("A foreign passport must not resolve a user")

    monkeypatch.setattr(application_service_graph.web_passport._passports, "get_identity", unexpected_identity)
    access = application_service_graph.webapp_access
    monkeypatch.setattr(access._policy, "get_access_mode", lambda _app_id: WebAppAccessMode.PUBLIC)
    for enterprise in (False, True):
        monkeypatch.setattr(access, "_webapp_auth_enabled", enterprise)
        for first, second in ((0, 1), (1, 0)):
            _, _, token_code, token = passport_apps[first]
            _, _, requested_code, _ = passport_apps[second]
            for headers, argument in (
                ({"X-App-Code": requested_code, "X-App-Passport": token}, None),
                ({"X-App-Passport": token}, requested_code),
            ):
                with (
                    app.test_request_context("/site", headers=headers),
                    pytest.raises(Unauthorized, match="another web app"),
                ):
                    wraps.decode_jwt_token(app_code=argument)
            with (
                app.test_request_context("/site", headers={"X-App-Code": requested_code, "X-App-Passport": token}),
                pytest.raises(WebAppAuthAccessDeniedError, match="requested app") as error,
            ):
                wraps.decode_jwt_token(app_code=token_code)
            assert error.value.code == 401


def test_missing_and_wrong_signature_passports_remain_unauthorized(app: Flask, passport_apps) -> None:
    """Both missing and invalid signatures must fail before actor admission."""
    _, _, code, token = passport_apps[0]
    signer = PassportService()
    signer.sk = "different-synthetic-signing-key-at-least-32-bytes"
    invalid = signer.issue(PassportService().verify(token))
    for headers in ({"X-App-Code": code}, {"X-App-Code": code, "X-App-Passport": invalid}):
        with app.test_request_context("/site", headers=headers), pytest.raises(Unauthorized):
            wraps.decode_jwt_token()
