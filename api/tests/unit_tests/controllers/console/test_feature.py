from dataclasses import dataclass, replace
from inspect import unwrap
from typing import Never
from unittest.mock import MagicMock, create_autospec

import pytest
from flask import Flask
from flask_restx import Api
from pytest_mock import MockerFixture

from controllers.console import feature, wraps
from controllers.web.feature import SystemFeatureApi as WebSystemFeatureApi
from enums import DeploymentEdition
from extensions.ext_application_services import ApplicationServices
from extensions.ext_login import DifyLoginManager
from libs import login
from machinery.context import RequestContext
from models.account import AccountStatus
from services.entities.feature_entities import (
    ConsoleFeatures,
    ConsoleSystemFeatures,
    FeatureModel,
    LicenseLimitationModel,
    LicenseModel,
    LicenseStatus,
    LimitationModel,
    SystemFeatureModel,
    VectorSpaceLimitationModel,
)
from services.feature_query_service import FeatureQueryService
from services.feature_service import FeatureService
from tests.helpers.unit.config_override import apply_config_overrides
from tests.helpers.unit.model_factories import make_account, make_tenant


@pytest.fixture(scope="module")
def console_feature_app() -> Flask:
    from controllers.console import bp as console_bp

    app = Flask(__name__)
    app.register_blueprint(console_bp)
    return app


def _request_context() -> RequestContext:
    return RequestContext(
        request_id="request_123",
        trace_id=None,
        account_id="account_123",
        active_workspace_id="tenant_123",
    )


@dataclass(frozen=True)
class _FeatureServices:
    feature_queries: FeatureQueryService


def _install_application_services(mocker: MockerFixture, app: Flask | None = None) -> MagicMock:
    feature_queries = create_autospec(FeatureQueryService, instance=True, spec_set=True)
    services = _FeatureServices(feature_queries=feature_queries) if app is None else replace(app.extensions["application_services"], feature_queries=feature_queries)
    mocker.patch("controllers.console.feature.application_services", return_value=services)
    return feature_queries


class TestFeatureApi:
    def test_get_tenant_features_success(self, mocker: MockerFixture) -> None:
        """Unreported App Runs must not change the existing workspace feature payload."""
        from controllers.console.feature import FeatureApi

        features = FeatureModel(
            apps=LimitationModel(size=3, limit=10),
            dify_builder_enabled=True,
            vector_space=LimitationModel(size=1, limit=2),
            next_credit_reset_date=1775001600,
        )
        feature_queries = _install_application_services(mocker)
        get_features = feature_queries.get_console_features
        get_features.return_value = ConsoleFeatures(
            **features.model_dump(),
            end_user_auth_enabled=True,
            webapp_account_login_enabled=False,
            workflow_agent_text_variable_character_limit=4000,
        )

        api = FeatureApi()

        raw_get = unwrap(FeatureApi.get)
        request_context = _request_context()
        result = raw_get(api, request_context)

        assert result == {
            **features.model_dump(mode="json"),
            "end_user_auth_enabled": True,
            "webapp_account_login_enabled": False,
            "workflow_agent_text_variable_character_limit": 4000,
        }
        assert result["apps"] == {"size": 3, "limit": 10}
        assert result["dify_builder_enabled"] is True
        retired_fields = {
            "vector_space",
            "next_credit_reset_date",
            "docs_processing",
            "knowledge_rate_limit",
            "dataset_operator_enabled",
            "skill_learning_policy",
        }
        schema = feature.ConsoleFeatureResponse.model_json_schema(mode="serialization")
        assert retired_fields.isdisjoint(result)
        assert "app_runs" not in result
        assert set(schema["required"]) == set(result)
        assert set(schema["properties"]) == set(result) | {"app_runs"}
        get_features.assert_called_once_with(request_context)


class TestFeatureVectorSpaceApi:
    def test_get_vector_space_success(self, mocker: MockerFixture) -> None:
        from controllers.console.feature import FeatureVectorSpaceApi

        feature_queries = _install_application_services(mocker)
        get_vector_space = feature_queries.get_vector_space
        get_vector_space.return_value = VectorSpaceLimitationModel(size=5120, limit=20480)

        api = FeatureVectorSpaceApi()

        raw_get = unwrap(FeatureVectorSpaceApi.get)
        request_context = _request_context()
        result = raw_get(api, request_context)

        assert result == {"size": 5120, "limit": 20480}
        get_vector_space.assert_called_once_with(request_context)

    def test_get_vector_space_preserves_unknown_usage(self, mocker: MockerFixture) -> None:
        from controllers.console.feature import FeatureVectorSpaceApi

        feature_queries = _install_application_services(mocker)
        get_vector_space = feature_queries.get_vector_space
        get_vector_space.return_value = VectorSpaceLimitationModel(size=0, limit=50, usage_unknown=True)

        request_context = _request_context()
        result = unwrap(FeatureVectorSpaceApi.get)(FeatureVectorSpaceApi(), request_context)

        assert result == {"size": 0, "limit": 50, "usage_unknown": True}
        get_vector_space.assert_called_once_with(request_context)


class TestTrialModelsApi:
    def test_get_trial_models_success(self, mocker: MockerFixture) -> None:
        from controllers.console.feature import TrialModelsApi

        feature_queries = _install_application_services(mocker)
        get_trial_models = feature_queries.get_trial_models
        get_trial_models.return_value = ["langgenius/openai/openai"]

        api = TrialModelsApi()

        raw_get = unwrap(TrialModelsApi.get)
        request_context = _request_context()
        result = raw_get(api, request_context)

        assert result == {"trial_models": ["langgenius/openai/openai"]}
        get_trial_models.assert_called_once_with(request_context)


class TestAppDslVersionApi:
    def test_get_app_dsl_version_success(self, mocker: MockerFixture) -> None:
        from controllers.console.feature import AppDslVersionApi

        feature_queries = _install_application_services(mocker)
        get_app_dsl_version = feature_queries.get_app_dsl_version
        get_app_dsl_version.return_value = "0.6.0"

        api = AppDslVersionApi()

        result = api.get()

        assert result == {"app_dsl_version": "0.6.0"}
        get_app_dsl_version.assert_called_once_with()


class TestSystemFeatureApi:
    def test_get_system_features_public(self, mocker: MockerFixture) -> None:
        """The public endpoint returns system features without any authentication input."""

        from controllers.console.feature import SystemFeatureApi

        system_features = SystemFeatureModel(
            agent_tracing_api_collection_enabled=False,
            deployment_edition=DeploymentEdition.COMMUNITY,
            is_allow_register=True,
            enable_learn_app=True,
        )
        feature_queries = _install_application_services(mocker)
        get_system_features = feature_queries.get_console_system_features
        get_system_features.return_value = ConsoleSystemFeatures(**system_features.model_dump(), webapp_url="/apps")

        api = SystemFeatureApi()
        result = api.get()

        assert result == {
            **system_features.model_dump(),
            "webapp_url": "/apps",
        }
        assert result["is_allow_register"] is True
        assert result["enable_learn_app"] is True
        assert result["license"] == {"status": LicenseStatus.NONE}
        assert result["sso_enforced_for_signin_protocol"] is None
        assert result["webapp_auth"]["sso_config"]["protocol"] is None
        get_system_features.assert_called_once_with()


@pytest.mark.parametrize("login_enabled", [False, True])
@pytest.mark.parametrize(
    ("app_web_url", "console_web_url", "expected_url"),
    [
        ("https://apps.example.com", "https://console.example.com", "https://apps.example.com"),
        ("https://apps.example.com/base///", "https://console.example.com", "https://apps.example.com/base"),
        ("/webapp/", "https://console.example.com", "/webapp"),
        ("", "https://console.example.com/base/", "https://console.example.com/base"),
        ("", "/console/", "/console"),
        ("", "", ""),
    ],
)
def test_public_system_features_exposes_webapp_url_without_authentication(
    console_feature_app: Flask,
    monkeypatch: pytest.MonkeyPatch,
    account_application_services: ApplicationServices,
    login_enabled: bool,
    app_web_url: str,
    console_web_url: str,
    expected_url: str,
) -> None:
    apply_config_overrides(
        monkeypatch,
        DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY,
        APP_WEB_URL=app_web_url,
        CONSOLE_WEB_URL=console_web_url,
        WEBAPP_ACCOUNT_PASSPORT_ENABLED=login_enabled,
        LOGIN_DISABLED=False,
    )

    def forbidden_account() -> Never:
        pytest.fail("public WebApp discovery must not resolve a Console account")

    monkeypatch.setattr(login, "_resolve_current_user", forbidden_account)
    monkeypatch.setitem(console_feature_app.extensions, "application_services", account_application_services)

    response = console_feature_app.test_client().get(
        "/console/api/system-features",
        headers={"Host": "untrusted.example.com", "X-Forwarded-Host": "untrusted.example.com"},
    )

    assert response.status_code == 200
    assert response.get_json()["webapp_url"] == expected_url
    assert "Set-Cookie" not in response.headers


class TestSystemFeatureLicenseApi:
    def test_get_license_success(self, mocker: MockerFixture) -> None:
        from controllers.console.feature import SystemFeatureLicenseApi

        license_model = LicenseModel(
            status=LicenseStatus.ACTIVE,
            expired_at="2025-12-31",
            seats=LicenseLimitationModel(enabled=True, limit=5, size=2),
        )
        feature_queries = _install_application_services(mocker)
        get_license = feature_queries.get_license
        get_license.return_value = license_model

        api = SystemFeatureLicenseApi()
        raw_get = unwrap(SystemFeatureLicenseApi.get)
        result = raw_get(api, _request_context())

        assert result == license_model.model_dump()
        assert result["seats"] == {"enabled": True, "limit": 5, "size": 2}
        get_license.assert_called_once_with()


# Fork contract tests exercise the registered HTTP routes and their real admission wrappers.
@pytest.fixture
def feature_http(console_feature_app, mocker: MockerFixture, config_overrides, monkeypatch, application_service_graph):
    from extensions.ext_login import login_manager

    config_overrides(SECRET_KEY="m02-test-secret-key-with-32-characters", LOGIN_DISABLED=False)
    app = console_feature_app
    monkeypatch.setitem(app.config, "TESTING", True)
    monkeypatch.setitem(app.config, "SECRET_KEY", "m02-test-secret-key-with-32-characters")
    monkeypatch.setitem(app.extensions, "application_services", application_service_graph)
    monkeypatch.setattr(app, "login_manager", login_manager, raising=False)
    mocker.patch("controllers.console.wraps._is_setup_completed", return_value=True)
    return app


class TestForkLoginConfig:
    def test_cookie_and_header_keep_public_license_shape(self, feature_http, mocker: MockerFixture, sqlite_session):
        from constants import COOKIE_NAME_LOGIN_CONFIG_TOKEN, HEADER_NAME_LOGIN_CONFIG_TOKEN
        from models.system_extend import SystemIntegrationExtend

        sqlite_session.add(SystemIntegrationExtend(id=1, classify=1, status=True, app_key="client", corp_id="corp"))
        sqlite_session.commit()
        queries = _install_application_services(mocker, feature_http)
        queries.get_public_system_features.return_value = SystemFeatureModel(
            agent_tracing_api_collection_enabled=False,
            deployment_edition=DeploymentEdition.COMMUNITY,
            license=LicenseModel(status=LicenseStatus.ACTIVE, expired_at="2099-01-01"),
        )
        client = feature_http.test_client()
        bootstrap = client.get("/console/api/login_config_bootstrap")
        assert bootstrap.status_code == 200
        assert "HttpOnly" in bootstrap.headers["Set-Cookie"]
        assert "SameSite=Lax" in bootstrap.headers["Set-Cookie"]
        assert "Max-Age=3600" in bootstrap.headers["Set-Cookie"]
        token = bootstrap.json["token"]
        cookie_result = client.get("/console/api/login_config")
        assert cookie_result.status_code == 200
        assert cookie_result.json["ding_talk_client_id"] == "client"
        assert cookie_result.json["license"] == {"status": "active"}
        assert "branding" in cookie_result.json
        assert cookie_result.headers["Cache-Control"] == "no-store"
        client.delete_cookie(COOKIE_NAME_LOGIN_CONFIG_TOKEN)
        header_result = client.get("/console/api/login_config", headers={HEADER_NAME_LOGIN_CONFIG_TOKEN: token})
        assert header_result.json == cookie_result.json
        assert queries.get_license.call_count == 0

    @pytest.mark.parametrize("transport", ["cookie", "header"])
    @pytest.mark.parametrize(
        ("ip_header", "bootstrap_ip", "config_ip"),
        [
            ("X-Forwarded-For", "192.0.2.1, 198.51.100.1", "192.0.2.1, 198.51.100.2"),
            ("X-Forwarded-For", "192.0.2.1", "2001:db8::1"),
            ("X-Forwarded-For", "2001:db8::1", "192.0.2.1"),
            ("CF-Connecting-IP", "192.0.2.1", "2001:db8::1"),
            ("CF-Connecting-IP", "2001:db8::1", "192.0.2.1"),
        ],
        ids=["proxy-chain", "xff-ipv4-to-ipv6", "xff-ipv6-to-ipv4", "cf-ipv4-to-ipv6", "cf-ipv6-to-ipv4"],
    )
    def test_bootstrap_survives_ip_changes(
        self, transport, ip_header, bootstrap_ip, config_ip, feature_http, mocker: MockerFixture
    ):
        from constants import COOKIE_NAME_LOGIN_CONFIG_TOKEN, HEADER_NAME_LOGIN_CONFIG_TOKEN

        queries = _install_application_services(mocker, feature_http)
        queries.get_public_system_features.return_value = SystemFeatureModel(
            agent_tracing_api_collection_enabled=False,
            deployment_edition=DeploymentEdition.COMMUNITY,
            license=LicenseModel(status=LicenseStatus.ACTIVE, expired_at="2099-01-01"),
        )
        client = feature_http.test_client()
        bootstrap = client.get("/console/api/login_config_bootstrap", headers={ip_header: bootstrap_ip})
        assert bootstrap.status_code == 200
        assert bootstrap.json["ok"] is True
        assert bootstrap.headers["Cache-Control"] == "no-store"
        headers = {ip_header: config_ip}
        if transport == "header":
            client.delete_cookie(COOKIE_NAME_LOGIN_CONFIG_TOKEN)
            headers[HEADER_NAME_LOGIN_CONFIG_TOKEN] = bootstrap.json["token"]

        response = client.get("/console/api/login_config", headers=headers)

        assert response.status_code == 200
        assert response.json["license"] == {"status": "active"}
        assert "branding" in response.json
        assert response.headers["Cache-Control"] == "no-store"
        queries.get_public_system_features.assert_called_once_with()
        queries.get_license.assert_not_called()

    @pytest.mark.parametrize(
        "invalid",
        ["missing", "signature", "expired", "purpose", "no-exp", "no-ip", "no-type", "malformed", "algorithm"],
    )
    def test_rejects_invalid_bootstrap(self, invalid, feature_http, mocker: MockerFixture):
        from datetime import UTC, datetime, timedelta

        import jwt

        from configs import dify_config
        from constants import HEADER_NAME_LOGIN_CONFIG_TOKEN

        payload = {"ip": "127.0.0.1", "exp": datetime.now(UTC) + timedelta(hours=1), "type": "login_config"}
        key = dify_config.SECRET_KEY
        if invalid == "expired":
            payload["exp"] = datetime.now(UTC) - timedelta(seconds=1)
        elif invalid == "signature":
            key = "wrong-secret-key-with-at-least-32-characters"
        elif invalid == "purpose":
            payload["type"] = "access"
        elif invalid.startswith("no-"):
            payload.pop(invalid.removeprefix("no-"))
        algorithm = "HS384" if invalid == "algorithm" else "HS256"
        token = "not-a-jwt" if invalid == "malformed" else jwt.encode(payload, key, algorithm=algorithm)
        queries = _install_application_services(mocker)
        headers = {} if invalid == "missing" else {HEADER_NAME_LOGIN_CONFIG_TOKEN: token}
        response = feature_http.test_client().get("/console/api/login_config", headers=headers)
        assert response.status_code == 403
        queries.get_public_system_features.assert_not_called()
        queries.get_license.assert_not_called()

    @pytest.mark.parametrize("bootstrap", ["none", "custom-header", "bearer", "access-cookie"])
    def test_anonymous_and_bootstrap_cannot_read_license(self, bootstrap, feature_http, mocker: MockerFixture):
        from constants import COOKIE_NAME_ACCESS_TOKEN, HEADER_NAME_LOGIN_CONFIG_TOKEN
        from libs.token import _real_cookie_name

        queries = _install_application_services(mocker)
        client = feature_http.test_client()
        headers = {}
        if bootstrap != "none":
            token = client.get("/console/api/login_config_bootstrap").json["token"]
            if bootstrap == "custom-header":
                headers[HEADER_NAME_LOGIN_CONFIG_TOKEN] = token
            elif bootstrap == "bearer":
                headers["Authorization"] = f"Bearer {token}"
            else:
                client.set_cookie(_real_cookie_name(COOKIE_NAME_ACCESS_TOKEN), token)
        assert client.get("/console/api/system-features/license", headers=headers).status_code == 401
        queries.get_license.assert_not_called()

    def test_admitted_account_gets_license_after_csrf(self, feature_http, mocker: MockerFixture):
        from werkzeug.exceptions import Unauthorized

        from models.account import Account, AccountStatus, Tenant

        account = Account(name="Owner", email="owner@example.com", status=AccountStatus.ACTIVE)
        account._current_tenant = Tenant(name="Workspace")
        mocker.patch("libs.login._resolve_current_user", return_value=account)
        csrf = mocker.patch("libs.login.check_csrf_token")
        queries = _install_application_services(mocker)
        queries.get_license.return_value = LicenseModel(status=LicenseStatus.ACTIVE, expired_at="2099-01-01")
        client = feature_http.test_client()
        response = client.get("/console/api/system-features/license")
        assert response.status_code == 200
        assert response.json["expired_at"] == "2099-01-01"
        csrf.assert_called_once()
        queries.get_license.assert_called_once()
        queries.get_license.reset_mock()
        csrf.side_effect = Unauthorized()
        assert client.get("/console/api/system-features/license").status_code == 401
        queries.get_license.assert_not_called()

    @pytest.mark.parametrize("role", ["owner", "admin", "editor", "normal"])
    @pytest.mark.parametrize("super_account", [False, True])
    def test_summary_identity_flags_follow_account_and_workspace(
        self, role, super_account, feature_http, mocker: MockerFixture, sqlite_session, config_overrides
    ):
        from datetime import datetime

        from models.account import Account, AccountStatus, Tenant, TenantAccountJoin, TenantAccountRole

        config_overrides(DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY)
        first = Account(name="First", email="first@example.com", status=AccountStatus.ACTIVE)
        ordinary = Account(name="Other", email="other@example.com", status=AccountStatus.ACTIVE)
        first.created_at, ordinary.created_at = datetime(2025, 1, 1), datetime(2025, 1, 2)
        tenants = [Tenant(name="First workspace"), Tenant(name="Other workspace")]
        tenants[0].created_at, tenants[1].created_at = datetime(2025, 1, 1), datetime(2025, 1, 2)
        actor = first if super_account else ordinary
        sqlite_session.add_all([first, ordinary, *tenants])
        sqlite_session.add_all(
            TenantAccountJoin(tenant_id=tenant.id, account_id=actor.id, role=TenantAccountRole(role))
            for tenant in tenants
        )
        sqlite_session.commit()
        mocker.patch("libs.login._resolve_current_user", return_value=actor)
        mocker.patch("libs.login.check_csrf_token")
        client = feature_http.test_client()
        for index, tenant in enumerate(tenants):
            actor.set_current_tenant_with_session(tenant, session=sqlite_session)
            response = client.get("/console/api/workspaces/current/summary")
            assert response.status_code == 200
            assert response.json == {
                "id": tenant.id,
                "name": tenant.name,
                "role": role,
                "plan": None,
                "credits": None,
                "admin_extend": super_account,
                "tenant_extend": index == 0,
            }
            assert actor.role == role

    def test_public_route_and_fork_routes_are_registered_once(self, feature_http, mocker: MockerFixture):
        queries = _install_application_services(mocker, feature_http)
        queries.get_console_system_features.return_value = ConsoleSystemFeatures(
            agent_tracing_api_collection_enabled=False, webapp_url="/apps",
            deployment_edition=DeploymentEdition.COMMUNITY
        )
        response = feature_http.test_client().get("/console/api/system-features")
        assert response.status_code == 200
        assert "branding" in response.json
        assert "ping" not in response.json
        assert response.json["license"] == {"status": "none"}
        paths = [rule.rule for rule in feature_http.url_map.iter_rules() if "GET" in rule.methods]
        for route in (
            "system-features",
            "system-features/license",
            "login_config",
            "login_config_bootstrap",
            "account/money",
        ):
            assert paths.count(f"/console/api/{route}") == 1
        all_paths = [rule.rule for rule in feature_http.url_map.iter_rules()]
        for route in (
            "extend/<path:path>",
            "apps/<uuid:app_id>/sync",
            "installed/apps",
            "message/context",
            "ding-talk/login",
            "ding-talk/third-party/login",
            "system-manage-extend/integration/dingtalk",
            "system-manage-extend/integration/dingtalk/test",
            "system-manage-extend/integration/dingtalk/test-callback",
            "system-manage-extend/integration/oauth2",
            "system-manage-extend/integration/oauth2/test",
            "system-manage-extend/integration/email-api/test",
            "system-manage-extend/forward-tokens",
            "system-manage-extend/forward-tokens/<int:seq>",
            "system-manage-extend/quota-management",
            "system-manage-extend/quota-management/set",
            "system-manage-extend/code-execution-control",
            "system-manage-extend/code-execution-control/<string:record_id>",
        ):
            assert all_paths.count(f"/console/api/{route}") == 1
        queries.get_license.assert_not_called()


"""Public deployment discovery is independent of workspace tracing configuration."""


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("surface", ["console", "web"])
def test_public_system_features_exposes_gate_without_account_app_or_provider(
    monkeypatch: pytest.MonkeyPatch,
    account_application_services: ApplicationServices,
    enabled: bool,
    surface: str,
) -> None:
    apply_config_overrides(
        monkeypatch,
        DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY,
        OPS_AGENT_TRACE_ENABLED=enabled,
        LOGIN_DISABLED=False,
    )

    def forbidden_account() -> Never:
        pytest.fail("public deployment discovery must not resolve a Console account")

    def forbidden_workspace(_workspace_id: str, **_kwargs: object) -> Never:
        pytest.fail("public deployment discovery must not query workspace features")

    monkeypatch.setattr(login, "_resolve_current_user", forbidden_account)
    monkeypatch.setattr(FeatureService, "get_features", forbidden_workspace)
    app = Flask(__name__)
    app.extensions["application_services"] = account_application_services
    resource = feature.SystemFeatureApi if surface == "console" else WebSystemFeatureApi
    path = "/console/api/system-features" if surface == "console" else "/api/system-features"
    Api(app).add_resource(resource, path)

    response = app.test_client().get(path)

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["agent_tracing_api_collection_enabled"] is enabled
    assert "enable_collaboration_mode" not in payload
    assert "tracing_provider" not in payload
    assert "runtime_enabled" not in payload
    assert "queryable" not in payload
    schema = SystemFeatureModel.model_json_schema(mode="serialization")
    gate = schema["properties"]["agent_tracing_api_collection_enabled"]
    assert gate["type"] == "boolean"
    assert "default" not in gate
    assert "agent_tracing_api_collection_enabled" in schema["required"]


@pytest.mark.parametrize(
    ("end_user_auth_enabled", "account_login_enabled"),
    [(u, a) for u in (False, True) for a in (False, True)],
)
def test_authenticated_workspace_features_exposes_independent_end_user_gates(
    monkeypatch: pytest.MonkeyPatch,
    account_application_services: ApplicationServices,
    end_user_auth_enabled: bool,
    account_login_enabled: bool,
) -> None:
    """An admitted workspace exposes its Console features without leaking unrelated bootstrap flags."""
    account = make_account(status=AccountStatus.ACTIVE)
    account._current_tenant = make_tenant()
    monkeypatch.setattr(login, "_resolve_current_user", lambda: account)
    monkeypatch.setattr(login, "check_csrf_token", lambda _request, _account_id: None)
    monkeypatch.setattr(wraps, "_is_setup_completed", lambda: True)
    monkeypatch.setattr(feature, "application_services", lambda: account_application_services)
    app = Flask(__name__)
    Api(app).add_resource(feature.FeatureApi, "/console/api/features")
    client = app.test_client()
    schema = feature.ConsoleFeatureResponse.model_json_schema(mode="serialization")

    for enabled in (False, True):
        for allow_anonymous in (False, True):
            apply_config_overrides(
                monkeypatch,
                DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY,
                OPS_AGENT_TRACE_ENABLED=enabled,
                CONSOLE_END_USER_AUTH_ENABLED=end_user_auth_enabled,
                WEBAPP_ACCOUNT_PASSPORT_ENABLED=account_login_enabled,
                END_USER_AUTH_ALLOW_ANONYMOUS=allow_anonymous,
                LOGIN_DISABLED=False,
            )

            response = client.get("/console/api/features")

            assert response.status_code == 200
            payload = response.get_json()
            assert payload["end_user_auth_enabled"] is end_user_auth_enabled
            assert payload["webapp_account_login_enabled"] is account_login_enabled
            assert payload["workflow_agent_text_variable_character_limit"] == 4000
            assert "account_login_enabled" not in payload
            assert "allow_anonymous_end_user_auth" not in payload
            assert "agent_tracing_api_collection_enabled" not in payload
            assert payload["app_runs"] == {"usage": 0, "limit": -1, "reset_date": -1}
            assert set(schema["properties"]) == set(payload)
            assert set(schema["required"]) == set(payload) - {"app_runs"}
            assert "agent_tracing_api_collection_enabled" not in schema["properties"]
            assert "Set-Cookie" not in response.headers


def test_workspace_features_still_require_authentication(monkeypatch: pytest.MonkeyPatch) -> None:
    apply_config_overrides(
        monkeypatch,
        LOGIN_DISABLED=False,
        OPS_AGENT_TRACE_ENABLED=True,
        CONSOLE_END_USER_AUTH_ENABLED=True,
        WEBAPP_ACCOUNT_PASSPORT_ENABLED=True,
        END_USER_AUTH_ALLOW_ANONYMOUS=True,
    )
    monkeypatch.setattr(wraps, "_is_setup_completed", lambda: True)
    monkeypatch.setattr(login, "_resolve_current_user", lambda: None)

    def forbidden() -> ApplicationServices:
        pytest.fail("anonymous requests must not reach feature queries")

    monkeypatch.setattr(feature, "application_services", forbidden)
    app = Flask(__name__)
    DifyLoginManager(app)
    Api(app).add_resource(feature.FeatureApi, "/console/api/features")

    response = app.test_client().get("/console/api/features")

    assert response.status_code == 401
    assert b"agent_tracing_api_collection_enabled" not in response.data
    assert b"end_user_auth_enabled" not in response.data
    assert b"webapp_account_login_enabled" not in response.data
    assert b'"account_login_enabled"' not in response.data
    assert b"allow_anonymous_end_user_auth" not in response.data
