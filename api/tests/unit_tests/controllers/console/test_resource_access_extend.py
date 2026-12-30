from types import SimpleNamespace
from uuid import uuid4

import pytest
from flask import Flask, g
from flask.testing import FlaskClient
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from configs import dify_config
from constants import COOKIE_NAME_ACCESS_TOKEN, COOKIE_NAME_CSRF_TOKEN, HEADER_NAME_CSRF_TOKEN
from controllers.console import bp, wraps
from enums import DeploymentEdition
from enums.account import TenantAccountRole
from libs.token import generate_csrf_token
from models.account import Account, Tenant, TenantAccountJoin
from models.model import App, AppMode
from repositories.resource_policy_management_extend import ResourcePolicyManagementRepository
from services.resource_policy_management_extend import ResourcePolicyManagement

_PREFIX = "/console/api/resource-access-extend"


@pytest.fixture(scope="module")
def console() -> Flask:
    """Mount actual Console routes once. The request user is an isolated SQLite account."""
    app = Flask(__name__)
    app.config.update(TESTING=True, SERVER_NAME="console.example.test")

    @app.before_request
    def identity() -> None:
        """Resolve the fixture user without disabling login, CSRF, or workspace checks."""
        g._login_user = app.extensions["actor"]

    app.register_blueprint(bp)
    return app


type Http = tuple[FlaskClient, dict[str, str], str, str]


@pytest.fixture
def http(console: Flask, sqlite_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch) -> Http:
    """Use the actual policy stack and admit a synthetic session for an active owner."""
    with sqlite_session_factory.begin() as session:
        tenant = Tenant(name="Test")
        owner = Account(name="Owner", email="owner@example.test")
        app = App(tenant_id=tenant.id, name="App", mode=AppMode.CHAT, enable_site=True, enable_api=True)
        session.add_all(
            [
                tenant,
                owner,
                app,
                TenantAccountJoin(tenant_id=tenant.id, account_id=owner.id, role=TenantAccountRole.OWNER, current=True),
            ]
        )
        tenant_id, account_id, app_id = tenant.id, owner.id, app.id
    with sqlite_session_factory() as session:
        actor = session.get(Account, account_id)
        assert actor is not None
        actor.set_tenant_id_with_session(tenant_id, session=session)
    service = ResourcePolicyManagement(ResourcePolicyManagementRepository(sqlite_session_factory))
    monkeypatch.setattr(
        console, "login_manager", SimpleNamespace(load_user_from_request_context=lambda: None), raising=False
    )
    monkeypatch.setitem(console.extensions, "actor", actor)
    monkeypatch.setitem(console.extensions, "application_services", SimpleNamespace(resource_policy_management=service))
    monkeypatch.setattr(wraps, "_is_setup_completed", lambda: True)
    for key, value in {
        "SECRET_KEY": "synthetic-console-policy-unit-test-only",
        "LOGIN_DISABLED": False,
        "ADMIN_API_KEY_ENABLE": False,
        "CONSOLE_WEB_URL": "http://console.example.test",
        "CONSOLE_API_URL": "http://console.example.test",
        "COOKIE_DOMAIN": "",
        "DEPLOYMENT_EDITION": DeploymentEdition.COMMUNITY,
        "RBAC_ENABLED": False,
    }.items():
        monkeypatch.setattr(dify_config, key, value)
    client = console.test_client()
    token = generate_csrf_token(account_id)
    client.set_cookie(COOKIE_NAME_CSRF_TOKEN, token, domain="console.example.test")
    client.set_cookie(COOKIE_NAME_ACCESS_TOKEN, "synthetic", domain="console.example.test")
    return client, {HEADER_NAME_CSRF_TOKEN: token}, app_id, account_id


def test_preview_commit_freeze_restore(http: Http) -> None:
    """Check the mounted API, full replacement, masked responses, stale requests and historical recovery."""
    client, headers, app_id, account_id = http
    path = f"{_PREFIX}/apps/{app_id}"
    apps = client.get(_PREFIX + "/apps", headers=headers)
    assert apps.status_code == 200
    assert apps.json is not None
    assert apps.json["items"] == [{"app_id": app_id, "name": "App"}]
    assert apps.json["members"] == [{"account_id": account_id, "name": "Owner"}]
    initial = client.get(path, headers=headers).json
    assert initial is not None
    assert initial["revision"] == 0
    assert initial["members"][0]["account_id"] == account_id
    assert "email" not in initial["members"][0]
    selected = {
        "base_revision": 0,
        "state": "active",
        "mode": "selected",
        "bindings": [{"account_id": account_id, "template": "reviewer"}],
    }
    preview = client.post(
        path + "/preview", headers=headers, json={**selected, "scope_hash": initial["scope_hash"]}
    ).json
    assert preview is not None
    assert preview["changes"][0]["after"] == ["view"]
    write = {**selected, "request_id": str(uuid4()), "preview_hash": preview["preview_hash"]}
    assert client.put(path, headers=headers, json=write).json == {"revision": 1}
    assert client.put(path, headers=headers, json=write).json == {"revision": 1}
    assert client.put(path, headers=headers, json={**write, "request_id": str(uuid4())}).status_code == 409
    effective = client.get(path + "/effective", headers=headers)
    assert effective.json == {"app_id": app_id, "controlled": True, "actions": ["view"]}
    batch = client.post(_PREFIX + "/batch", headers=headers, json={"app_ids": [app_id, str(uuid4())]})
    assert batch.json == {"items": [effective.json]}
    freeze = {**selected, "base_revision": 1, "state": "frozen"}
    current = client.get(path, headers=headers).json
    assert current is not None
    preview = client.post(path + "/preview", headers=headers, json={**freeze, "scope_hash": current["scope_hash"]}).json
    assert preview is not None
    assert client.put(
        path, headers=headers, json={**freeze, "request_id": str(uuid4()), "preview_hash": preview["preview_hash"]}
    ).json == {"revision": 2}
    assert client.get(path + "/effective", headers=headers).status_code == 404
    review = client.get(f"{_PREFIX}/review?account_id={account_id}", headers=headers).json
    assert review == {
        "account_id": account_id,
        "workspace_id": apps.json["workspace_id"],
        "items": [{"app_id": app_id, "actions": [], "controlled": True}],
    }
    latest = client.get(path, headers=headers).json
    assert latest is not None
    assert [item["revision"] for item in latest["history"]] == [2, 1]
    target = {"base_revision": 2, "target_revision": 1}
    preview = client.post(
        path + "/preview",
        headers=headers,
        json={**selected, **target, "bindings": [], "scope_hash": latest["scope_hash"]},
    ).json
    assert preview is not None
    restore = {**target, "request_id": str(uuid4()), "reason": "rollback", "preview_hash": preview["preview_hash"]}
    assert client.post(path + "/restore", headers=headers, json=restore).json == {"revision": 3}
    assert client.get(path + "/effective", headers=headers).json == effective.json
    audit = client.get(f"{_PREFIX}/audit?app_id={app_id}&actor_id={account_id}", headers=headers).json
    assert audit is not None
    assert audit["workspace_id"] == apps.json["workspace_id"]
    assert audit["has_more"] is False
    restored, frozen, created = audit["items"]
    assert restored["action"] == "restore"
    assert restored["previous_state"] == "frozen"
    assert frozen["state"] == "frozen"
    assert frozen["changes"] == []
    assert created["previous_mode"] == "inherit"
    assert created["previous_state"] == "shadow"
    assert created["changes"] == [{"account_id": account_id, "before": None, "after": "reviewer"}]
    assert "after_snapshot" not in created
    assert "request_id" not in created


def test_admission_and_invalid_requests(
    http: Http, sqlite_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject credentials without a browser session, forged data and stale role or workspace context."""
    client, headers, app_id, account_id = http
    path = f"{_PREFIX}/apps/{app_id}"
    assert client.post(path + "/preview", json={}).status_code in (401, 403)
    assert client.post(_PREFIX + "/batch", headers=headers, json={"app_ids": [app_id] * 101}).status_code == 422
    review = f"{_PREFIX}/review?account_id={account_id}"
    audit = _PREFIX + "/audit"
    assert client.get(_PREFIX + "/review", headers=headers).status_code == 422
    assert client.get(_PREFIX + "/review?account_id=" + str(uuid4()), headers=headers).status_code == 404
    assert client.get(audit + "?page=0", headers=headers).status_code == 422
    assert client.get(audit + "?tenant_id=" + str(uuid4()), headers=headers).status_code == 422
    body: dict[str, object] = {"base_revision": 0, "state": "active", "mode": "selected", "bindings": []}
    assert client.post(path + "/preview", headers=headers, json=body).status_code == 422
    body["scope_hash"] = "0" * 64
    assert client.post(path + "/preview", headers=headers, json=body).status_code == 409
    for forged in (
        {"tenant_id": str(uuid4())},
        {"state": "disabled"},
        {"bindings": [{"account_id": account_id, "template": "owner"}]},
    ):
        assert client.post(path + "/preview", headers=headers, json={**body, **forged}).status_code == 422
    monkeypatch.setattr(dify_config, "RBAC_ENABLED", True)
    assert client.get(path, headers=headers).status_code == 403
    monkeypatch.setattr(dify_config, "RBAC_ENABLED", False)
    with sqlite_session_factory.begin() as session:
        session.execute(
            update(TenantAccountJoin)
            .where(TenantAccountJoin.account_id == account_id)
            .values(role=TenantAccountRole.EDITOR)
        )
    assert client.get(path, headers=headers).status_code == 403
    assert client.get(path + "/effective?account_id=" + str(uuid4()), headers=headers).status_code == 403
    for url in (review, audit):
        assert client.get(url, headers=headers).status_code == 403
    client.delete_cookie(COOKIE_NAME_ACCESS_TOKEN, domain="console.example.test")
    for url in (path, review, audit):
        assert client.get(url, headers=headers).status_code == 401
