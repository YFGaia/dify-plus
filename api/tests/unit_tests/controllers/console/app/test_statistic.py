"""Real HTTP and SQLite coverage for Console statistics admission.

Metric aggregation uses PostgreSQL/MySQL functions, so successful query results
are exercised by the controller integration tests against PostgreSQL. These tests
exercise the real identity and app queries without substituting query services.
"""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from http import HTTPStatus
from unittest.mock import Mock
from uuid import uuid4

import pytest
from flask import Blueprint, Flask, Response
from flask.testing import FlaskClient
from flask_restx import Resource
from redis import Redis
from sqlalchemy import Connection, Engine, event, text, update
from sqlalchemy.orm import Session, SessionTransaction, sessionmaker
from werkzeug.exceptions import Forbidden
from werkzeug.test import TestResponse

from constants import HEADER_NAME_CSRF_TOKEN
from controllers.console import flask_admission
from controllers.console.app import statistic, workflow_statistic
from controllers.console.wraps import _is_setup_completed
from enums import DeploymentEdition
from extensions.ext_application_services import build_application_services
from extensions.ext_login import DifyLoginManager, bind_account_loader, load_user_from_request, unauthorized_handler
from extensions.ext_redis import RedisClientWrapper
from libs.datetime_utils import naive_utc_now
from libs.external_api import ExternalApi
from libs.login import AccountWithTenant
from libs.passport import PassportService
from libs.token import _real_cookie_name, generate_csrf_token
from models import Account, DifySetup, Tenant, TenantAccountJoin
from models.account import AccountStatus, TenantAccountRole
from models.agent import Agent, AgentScope, AgentSource
from models.engine import db
from models.model import App, AppMode, Conversation, Message
from models.workflow import WorkflowRun
from models.workflow_account_extend import WorkflowRunAccountExtend
from repositories import app_statistic_query_repository as repository_module
from services.workflow_statistic_query_service import WorkflowStatisticQueryService
from tests.helpers.unit.config_override import config_overrides_context
from tests.unit_tests.repositories.test_app_statistic_query_repository import (
    SQLiteStatisticRepository,
    seed_account_statistics,
)
from tests.unit_tests.repositories.test_sqlalchemy_api_workflow_run_repository import (
    seed_workflow_account_statistics,
    sqlite_workflow_statistic_repository,
)


@dataclass(frozen=True)
class _Endpoint:
    path: str
    resource: type[Resource]
    mode: AppMode


_ENDPOINTS = (
    _Endpoint("statistics/daily-messages", statistic.DailyMessageStatistic, AppMode.CHAT),
    _Endpoint("statistics/daily-conversations", statistic.DailyConversationStatistic, AppMode.CHAT),
    _Endpoint("statistics/daily-end-users", statistic.DailyTerminalsStatistic, AppMode.CHAT),
    _Endpoint("statistics/token-costs", statistic.DailyTokenCostStatistic, AppMode.CHAT),
    _Endpoint("statistics/average-session-interactions", statistic.AverageSessionInteractionStatistic, AppMode.CHAT),
    _Endpoint("statistics/user-satisfaction-rate", statistic.UserSatisfactionRateStatistic, AppMode.CHAT),
    _Endpoint("statistics/average-response-time", statistic.AverageResponseTimeStatistic, AppMode.COMPLETION),
    _Endpoint("statistics/tokens-per-second", statistic.TokensPerSecondStatistic, AppMode.CHAT),
    _Endpoint(
        "workflow/statistics/daily-conversations", workflow_statistic.WorkflowDailyRunsStatistic, AppMode.WORKFLOW
    ),
    _Endpoint(
        "workflow/statistics/daily-terminals", workflow_statistic.WorkflowDailyTerminalsStatistic, AppMode.WORKFLOW
    ),
    _Endpoint("workflow/statistics/token-costs", workflow_statistic.WorkflowDailyTokenCostStatistic, AppMode.WORKFLOW),
    _Endpoint(
        "workflow/statistics/average-app-interactions",
        workflow_statistic.WorkflowAverageAppInteractionStatistic,
        AppMode.WORKFLOW,
    ),
)


@dataclass(frozen=True)
class _Harness:
    client: FlaskClient
    session_factory: sessionmaker[Session]
    account_id: str
    tenant_id: str
    headers: dict[str, str]
    sessions: list[Session]

    def create_app(self, mode: AppMode, *, tenant_id: str | None = None) -> str:
        with self.session_factory.begin() as session:
            app = App(
                tenant_id=tenant_id or self.tenant_id,
                name="Statistics app",
                mode=mode,
                created_by=self.account_id,
                enable_api=True,
                enable_site=True,
            )
            session.add(app)
            session.flush()
            return app.id

    def get(self, endpoint: _Endpoint, app_id: str, *, query: dict[str, str] | None = None) -> TestResponse:
        self.sessions.clear()
        return self.client.get(f"/console/api/apps/{app_id}/{endpoint.path}", headers=self.headers, query_string=query)


@pytest.fixture(scope="module")
def _statistic_app() -> Flask:
    app = Flask(__name__)
    app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI="sqlite:///:memory:")
    db.init_app(app)
    login_manager = DifyLoginManager()
    login_manager.request_loader(load_user_from_request)
    login_manager.unauthorized_handler(unauthorized_handler)
    login_manager.init_app(app)
    blueprint = Blueprint("console", __name__, url_prefix="/console/api")
    api = ExternalApi(blueprint)
    for endpoint in _ENDPOINTS:
        api.add_resource(endpoint.resource, f"/apps/<uuid:app_id>/{endpoint.path}")
    app.register_blueprint(blueprint)

    @app.after_request
    def assert_request_sessions_closed(response: Response) -> Response:
        observed = app.extensions.get("_observed_sessions", ())
        assert all(not session.in_transaction() and not session.identity_map for session in observed)
        return response

    return app


@pytest.fixture
def harness(
    _statistic_app: Flask,
    sqlite_engine: Engine,
    sqlite_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[_Harness]:
    with (
        Redis() as redis_client,
        config_overrides_context(
            DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY,
            RBAC_ENABLED=False,
            LOGIN_DISABLED=False,
            INIT_PASSWORD="",
            SECRET_KEY="statistics-http-test-secret-at-least-32-bytes",
        ),
    ):
        app = _statistic_app
        monkeypatch.setitem(app.config, "SQLALCHEMY_DATABASE_URI", str(sqlite_engine.url))
        monkeypatch.setitem(db._app_engines, app, {None: sqlite_engine})
        redis = RedisClientWrapper()
        redis.initialize(redis_client)
        services = build_application_services(
            database_client=sqlite_session_factory,
            deployment_edition=DeploymentEdition.COMMUNITY,
            initialization_password="",
            redis=redis,
        )
        sessions: list[Session] = []
        monkeypatch.setitem(app.extensions, "application_services", services)
        monkeypatch.setitem(app.extensions, "_observed_sessions", sessions)
        bind_account_loader(app, services.accounts.identity.load_user)

        now = naive_utc_now()
        with sqlite_session_factory.begin() as session:
            account = Account(
                email="statistics@example.com",
                name="Statistics viewer",
                status=AccountStatus.ACTIVE,
                initialized_at=now,
                timezone="America/New_York",
            )
            account.last_active_at = now
            tenant = Tenant(name="Statistics workspace")
            session.add_all([account, tenant, DifySetup(version="test")])
            session.flush()
            session.add(
                TenantAccountJoin(
                    tenant_id=tenant.id,
                    account_id=account.id,
                    role=TenantAccountRole.OWNER,
                    current=True,
                )
            )
            account_id, tenant_id = account.id, tenant.id

        # Complete the one-time setup check before observing request transactions.
        # The legacy setup cache still owns a Flask-scoped Session independently.
        with app.app_context():
            _is_setup_completed.reset_success()
            assert _is_setup_completed()
            db.session.remove()

        client = app.test_client()
        csrf_token = generate_csrf_token(account_id)
        client.set_cookie(_real_cookie_name("csrf_token"), csrf_token)
        headers = {
            "Authorization": f"Bearer {PassportService().issue({'user_id': account_id})}",
            HEADER_NAME_CSRF_TOKEN: csrf_token,
        }

        def observe_session(session: Session, transaction: SessionTransaction, connection: Connection) -> None:
            sessions.append(session)

        event.listen(Session, "after_begin", observe_session)
        try:
            yield _Harness(client, sqlite_session_factory, account_id, tenant_id, headers, sessions)
        finally:
            event.remove(Session, "after_begin", observe_session)
            _is_setup_completed.reset_success()
            with app.app_context():
                db.session.remove()


@pytest.mark.parametrize("endpoint", _ENDPOINTS, ids=lambda endpoint: endpoint.path)
@pytest.mark.parametrize("visibility", ["missing", "different-workspace", "non-normal", "workflow-only"])
def test_statistics_reject_inaccessible_apps(harness: _Harness, endpoint: _Endpoint, visibility: str) -> None:
    app_id = str(uuid4())
    if visibility != "missing":
        app_id = harness.create_app(
            endpoint.mode, tenant_id=str(uuid4()) if visibility == "different-workspace" else None
        )
        with harness.session_factory.begin() as session:
            app = session.get(App, app_id)
            assert app is not None
            if visibility == "non-normal":
                # Persist a historical status not accepted by the current enum.
                session.execute(
                    text("UPDATE apps SET status = :status WHERE id = :app_id"),
                    {"status": "archived", "app_id": app_id},
                )
            elif visibility == "workflow-only":
                app.mode = AppMode.AGENT
                session.add(
                    Agent(
                        tenant_id=harness.tenant_id,
                        name="Hidden workflow agent",
                        scope=AgentScope.WORKFLOW_ONLY,
                        source=AgentSource.WORKFLOW,
                        app_id=str(uuid4()),
                        backing_app_id=app_id,
                    )
                )

    response = harness.get(endpoint, app_id)

    assert response.status_code == HTTPStatus.NOT_FOUND
    body = response.get_json()
    assert isinstance(body, dict)
    assert body["code"] == "app_not_found"
    assert response.content_type == "application/json"
    assert harness.sessions


@pytest.mark.parametrize("endpoint", _ENDPOINTS, ids=lambda endpoint: endpoint.path)
@pytest.mark.parametrize("field", ["start", "end"])
def test_statistics_reject_invalid_dates_after_app_admission(
    harness: _Harness, endpoint: _Endpoint, field: str
) -> None:
    app_id = harness.create_app(endpoint.mode)

    response = harness.get(endpoint, app_id, query={field: "not-a-date"})

    assert response.status_code == HTTPStatus.BAD_REQUEST
    body = response.get_json()
    assert isinstance(body, dict)
    assert body["code"] == "invalid_param"
    assert "not-a-date" in body["message"]
    assert harness.sessions


@pytest.mark.parametrize(
    ("endpoint", "unsupported_mode"),
    [
        (_ENDPOINTS[4], AppMode.COMPLETION),
        (_ENDPOINTS[6], AppMode.CHAT),
        (_ENDPOINTS[11], AppMode.ADVANCED_CHAT),
    ],
    ids=["session-interactions", "response-time", "workflow-interactions"],
)
def test_statistics_preserve_app_mode_restrictions(
    harness: _Harness, endpoint: _Endpoint, unsupported_mode: AppMode
) -> None:
    app_id = harness.create_app(unsupported_mode)

    response = harness.get(endpoint, app_id)

    assert response.status_code == HTTPStatus.NOT_FOUND
    body = response.get_json()
    assert isinstance(body, dict)
    assert body["code"] == "app_not_found"
    assert "App mode is not in the supported list" in body["message"]


@pytest.mark.parametrize("mode", [AppMode.CHAT, AppMode.AGENT_CHAT, AppMode.ADVANCED_CHAT, AppMode.AGENT])
def test_session_interactions_admits_supported_chat_modes_before_date_validation(
    harness: _Harness, mode: AppMode
) -> None:
    app_id = harness.create_app(mode)

    response = harness.get(_ENDPOINTS[4], app_id, query={"start": "invalid-date"})

    assert response.status_code == HTTPStatus.BAD_REQUEST
    body = response.get_json()
    assert isinstance(body, dict)
    assert body["code"] == "invalid_param"


def test_statistics_require_console_authentication(harness: _Harness) -> None:
    app_id = harness.create_app(AppMode.CHAT)

    response = harness.client.get(f"/console/api/apps/{app_id}/statistics/daily-messages")

    assert response.status_code == HTTPStatus.UNAUTHORIZED
    body = response.get_json()
    assert isinstance(body, dict)
    assert body["code"] == "unauthorized"


def test_statistics_require_valid_csrf_token(harness: _Harness) -> None:
    app_id = harness.create_app(AppMode.CHAT)

    response = harness.client.get(
        f"/console/api/apps/{app_id}/statistics/daily-messages",
        headers={"Authorization": harness.headers["Authorization"]},
    )

    assert response.status_code == HTTPStatus.UNAUTHORIZED
    body = response.get_json()
    assert isinstance(body, dict)
    assert body["code"] == "unauthorized"
    assert body["message"] == "CSRF token is missing or invalid."


@pytest.mark.parametrize("query_type", [statistic.StatisticTimeRangeQuery, workflow_statistic.WorkflowStatisticQuery])
def test_statistics_treat_blank_date_bounds_as_absent(
    query_type: type[statistic.StatisticTimeRangeQuery] | type[workflow_statistic.WorkflowStatisticQuery],
) -> None:
    query = query_type(start="", end="")
    assert query.start is None
    assert query.end is None


def test_account_statistics_http_isolation(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use authenticated identity for personal charts and retain app-wide values for other queries."""
    factory = harness.session_factory
    seed_account_statistics(factory)
    monkeypatch.setattr(repository_module, "convert_datetime_to_date", lambda field: f"DATE({field})")
    _check_account_statistics(harness, monkeypatch, workflow=False)


def test_workflow_statistics_http_account_isolation(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Personal workflow statistics exclude unowned records and reject forged account filters."""
    seed_workflow_account_statistics(harness.session_factory)
    _check_account_statistics(harness, monkeypatch, workflow=True)


def _check_account_statistics(harness: _Harness, monkeypatch: pytest.MonkeyPatch, *, workflow: bool) -> None:
    """Exercise the seeded app through real Console admission, repository filtering and serialization."""
    factory = harness.session_factory
    app = harness.client.application
    services = app.extensions["application_services"]
    app_id, other_app_id = str(uuid4()), str(uuid4())
    with factory.begin() as session:
        # The shared repository fixtures use short labels. Console routes admit UUIDs only.
        for old_id, new_id in (("app-1", app_id), ("app-2", other_app_id)):
            session.execute(update(App).where(App.id == old_id).values(id=new_id))
            for model in (WorkflowRun, WorkflowRunAccountExtend) if workflow else (Conversation, Message):
                session.execute(update(model).where(model.app_id == old_id).values(app_id=new_id))

    account = Account(name="Statistics user", email="statistics@example.test", timezone="UTC")
    identity = AccountWithTenant(account=account, tenant_id="tenant-1")
    monkeypatch.setattr(flask_admission, "current_account_with_tenant", lambda: identity)
    monkeypatch.setattr(workflow_statistic if workflow else statistic, "current_account_with_tenant", lambda: identity)
    rbac = Mock()
    monkeypatch.setattr(flask_admission, "enforce_rbac_checks", rbac)
    if workflow:
        repo = sqlite_workflow_statistic_repository(factory, monkeypatch)
        services = replace(services, workflow_statistics=WorkflowStatisticQueryService(workflow_runs=repo))
        dates = {"start": "2024-01-02 00:00", "end": "2024-01-03 00:00"}
        cases = [
            (_ENDPOINTS[8], "runs", 2, 1, 7),
            (_ENDPOINTS[9], "terminal_count", 5, 5, 5),
            (_ENDPOINTS[10], "token_count", 20, 30, 270),
            (_ENDPOINTS[11], "interactions", 2.0, 1.0, 1.4),
        ]
    else:
        services = replace(services, app_statistics=SQLiteStatisticRepository(session_factory=factory))
        dates = {"start": "2024-01-01 00:00", "end": "2024-01-02 00:00"}
        cases = [
            (_ENDPOINTS[1], "conversation_count", 1, 1, 3),
            (_ENDPOINTS[3], "token_count", 6, 12, 36),
            (_ENDPOINTS[4], "interactions", 2.0, 4.0, 4.0),
        ]
    monkeypatch.setitem(app.extensions, "application_services", services)
    for endpoint, metric, expected_a, expected_b, expected_all in cases:
        for account_id, expected in [("account-1", expected_a), ("account-2", expected_b)]:
            account.id = account_id
            personal = {**dates, "account": "true"}
            if not workflow:
                personal.update(
                    account_id="account-2" if account_id == "account-1" else "account-1",
                    from_account_id="caller-selected",
                    external_user_id="enterpriseuser",
                )
            response = harness.get(endpoint, app_id, query=personal)
            assert response.status_code == 200, response.get_json()
            assert len(response.json["data"]) == 1
            assert response.json["data"][0][metric] == expected
            assert response.json["data"][0]["date"] == dates["start"][:10]
            if workflow:
                assert response.json == {"data": [{"date": "2024-01-02", metric: expected}]}
            assert rbac.call_args.kwargs["account_id"] == account_id
            assert rbac.call_args.kwargs["tenant_id"] == "tenant-1"
            assert rbac.call_args.kwargs["checks"][0].scene == statistic.RBACPermission.APP_MONITOR
            for query in [dates, {**dates, "account": "false"}]:
                response = harness.get(endpoint, app_id, query=query)
                assert response.status_code == 200
                assert response.json["data"][0][metric] == expected_all
                if workflow:
                    assert response.json == {"data": [{"date": "2024-01-02", metric: expected_all}]}
        if workflow and metric != "terminal_count":
            for field in ("account_id", "from_account_id"):
                for scope in ({}, {"account": "true"}, {"account": "false"}):
                    assert harness.get(endpoint, app_id, query={**scope, field: "account-1"}).status_code == 422
            account.id = "unknown"
            assert harness.get(endpoint, app_id, query={"account": "true"}).json == {"data": []}
        if not workflow:
            for actor, days in [("account-1", ["2024-01-01", "2024-01-02"]), ("account-2", ["2024-01-01"])]:
                account.id = actor
                response = harness.get(endpoint, app_id, query={"account": "true"})
                assert [row["date"] for row in response.json["data"]] == days
        if metric != "terminal_count":
            assert harness.get(endpoint, app_id, query={"account": "invalid"}).status_code == 422
        assert harness.get(endpoint, app_id, query={"start": "invalid"}).status_code == 400
        assert harness.get(endpoint, other_app_id, query={"account": "true"}).status_code == 404
        assert harness.get(endpoint, str(uuid4()), query={"account": "true"}).status_code == 404
        rbac.side_effect = Forbidden()
        assert harness.get(endpoint, app_id, query={"account": "true"}).status_code == 403
        rbac.side_effect = None
    with factory.begin() as session:
        session.execute(update(App).where(App.id == app_id).values(mode=AppMode.COMPLETION))
    assert harness.get(_ENDPOINTS[11 if workflow else 4], app_id, query={"account": "true"}).status_code == 404


def test_account_query_documentation_is_limited_to_supported_charts() -> None:
    assert "account" not in statistic.StatisticTimeRangeQuery.model_fields
    assert "account" not in workflow_statistic.WorkflowStatisticQuery.model_fields
    for index, endpoint in enumerate(_ENDPOINTS):
        params = endpoint.resource.get.__apidoc__["params"]
        assert ("account" in params) == (index in {1, 3, 4, 8, 10, 11})
        assert "account_id" not in params
        assert "from_account_id" not in params
        if "account" in params:
            assert params["account"]["in"] == "query"
            assert params["account"]["type"] == "boolean"
