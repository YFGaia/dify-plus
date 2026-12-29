import pytest
from flask import Flask
from sqlalchemy.orm import Session

from controllers.web.error_extend import AccountNoMoneyErrorExtend, WebAuthRequiredErrorExtend
from controllers.web.wraps import require_generation_payer
from extensions.ext_application_services import ApplicationServices
from models.account_money_extend import AccountMoneyExtend
from models.model import App, AppMode, EndUser
from models.model_extend import AppExtend
from services.webapp_actor_extend import admitted_webapp_actor


def test_payer_is_scoped_to_current_app_and_end_user(
    app: Flask, sqlite_session: Session, application_service_graph: ApplicationServices, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the admitted payer in this exact scope pays. A public guest cannot inherit a stale user ID."""
    app.extensions["application_services"] = application_service_graph
    model = App(id="app", tenant_id="tenant", mode=AppMode.CHAT)
    user = EndUser(id="user", app_id=model.id, tenant_id=model.tenant_id, external_user_id="old-account")
    sqlite_session.add(AccountMoneyExtend(account_id="exhausted", total_quota=1, used_quota=1))
    sqlite_session.commit()

    with app.test_request_context("/", headers={"Authorization": "Bearer webapp-only"}):
        for app_id, user_id in ((model.id, "other"), ("other", user.id)):
            with admitted_webapp_actor(app_id, user_id, "payer"), pytest.raises(WebAuthRequiredErrorExtend):
                require_generation_payer(model, user)
        with pytest.raises(WebAuthRequiredErrorExtend):
            require_generation_payer(model, user)

        sqlite_session.add(AppExtend(app_id=model.id, webapp_auth_enabled=False))
        sqlite_session.commit()
        assert require_generation_payer(model, user) is None
        with monkeypatch.context() as scope:

            def unexpected_lookup(_app_id: str) -> bool:
                raise AssertionError("Verified payers must not fall back to guest admission")

            scope.setattr(application_service_graph.webapp_access, "requires_console_login", unexpected_lookup)
            with admitted_webapp_actor(model.id, user.id, "payer"):
                assert require_generation_payer(model, user) == "payer"
                with admitted_webapp_actor(model.id, user.id, "exhausted"), pytest.raises(AccountNoMoneyErrorExtend):
                    require_generation_payer(model, user)
                assert require_generation_payer(model, user) == "payer"
        assert require_generation_payer(model, user) is None
