"""D24-A1 real HTTP Resource dispatch and actual writer SQL, synthetic auth boundary.

Console cookie identity and OpenAPI bearer resolution are fixtures. Original
decorators, current membership authorization, controller parsing, shared writer,
ownership CAS, lifecycle changes and transaction owners remain actual code.
"""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from flask import Flask
from flask_restx import Api

from constants.oauth_bearer import TokenType
from controllers.console.workspace import members
from controllers.openapi import bp as openapi_bp
from controllers.openapi.auth.data import AuthContext
from models.account import TenantAccountJoin
from models.casdoor_extend import CasdoorManagedMembershipExtend as History
from models.casdoor_extend import CasdoorMembershipOwnership, CasdoorOperationState
from models.invitation_authority_extend import (
    InvitationAuthorityLifecycleExtend as Lifecycle,
)
from services.workspace.contracts import OwnerTransferToken
from services.workspace.member_service import WorkspaceOwnerTransferService
from tests.unit_tests.services.test_casdoor_manual_member_mutation_service_extend import (
    add_intent,
    rows,
)
from tests.unit_tests.services.test_casdoor_manual_member_mutation_service_extend import (
    local_mode as local_mode_fixture,
)
from tests.unit_tests.services.test_casdoor_manual_member_mutation_service_extend import (
    storage as storage_fixture,
)

local_mode = local_mode_fixture
storage = storage_fixture


@pytest.fixture
def mounted(storage, monkeypatch, account_application_services):
    s = storage
    app = Flask(__name__)
    app.config.update(TESTING=True)
    app.login_manager = SimpleNamespace(
        _update_request_context_with_user=lambda user: None
    )
    api = Api(app)
    api.add_resource(
        members.MemberUpdateRoleApi,
        "/console/api/workspaces/current/members/<uuid:member_id>/update-role",
    )
    api.add_resource(
        members.MemberCancelInviteApi,
        "/console/api/workspaces/current/members/<uuid:member_id>",
    )
    api.add_resource(
        members.OwnerTransfer,
        "/console/api/workspaces/current/members/<uuid:member_id>/owner-transfer",
    )
    app.register_blueprint(openapi_bp)
    s.operator.set_current_tenant_with_session(s.workspace, session=s.session)
    s.session.commit()
    monkeypatch.setattr("libs.login.current_user", s.operator)
    monkeypatch.setattr("libs.login.check_csrf_token", lambda *args: None)
    monkeypatch.setattr("controllers.console.wraps._is_setup_completed", lambda: True)
    challenges = Mock()
    transfer = WorkspaceOwnerTransferService(
        accounts=s.domain.repository, workspaces=s.domain.workspaces, members=s.domain.members, challenges=challenges
    )
    app.extensions["application_services"] = replace(
        account_application_services,
        workspaces=replace(account_application_services.workspaces, owner_transfer=transfer),
    )
    identity = AuthContext(
        subject_email=None,
        subject_issuer=None,
        account_id=UUID(s.operator.id),
        client_id=None,
        token_id=uuid4(),
        token_type=TokenType.OAUTH_ACCOUNT,
        expires_at=None,
    )
    monkeypatch.setattr("controllers.openapi.auth.router.admit_bearer", lambda: identity)
    return SimpleNamespace(s=s, app=app, client=app.test_client(), challenges=challenges)


def request(m, surface, action, *, role="admin"):
    s = m.s
    if surface == "console":
        url = f"/console/api/workspaces/current/members/{s.account.id}"
        return (
            m.client.put(url + "/update-role", json={"role": role})
            if action == "role"
            else m.client.delete(url)
        )
    url = f"/openapi/v1/workspaces/{s.workspace.id}/members/{s.account.id}"
    headers = {"Authorization": "Bearer synthetic-d24-account"}
    return (
        m.client.patch(url, headers=headers, json={"role": role})
        if action == "role"
        else m.client.delete(url, headers=headers)
    )


@pytest.mark.parametrize("surface", ["console", "openapi"])
@pytest.mark.parametrize("action", ["role", "remove"])
def test_mounted_actual_mutation_commits_metadata_and_original_effects(
    mounted, surface, action
):
    m = mounted
    response = request(m, surface, action)
    assert response.status_code == 200, response.get_json()
    after = rows(m.s, History)[0]
    assert (
        after.ownership == CasdoorMembershipOwnership.LOCAL_OVERRIDE
        and after.ownership_epoch == 4
    )
    assert after.tombstone == (action == "remove")
    assert rows(m.s, Lifecycle)[0].state == (
        "withdrawn" if action == "remove" else "active"
    )
    with m.s.factory() as reader:
        join = reader.get(TenantAccountJoin, m.s.join.id)
        assert join is None if action == "remove" else join.role == "admin"


@pytest.mark.parametrize("surface", ["console", "openapi"])
@pytest.mark.parametrize("action", ["role", "remove"])
def test_mounted_confirmed_completed_intent_is_not_manual_authority(
    mounted, surface, action
):
    m = mounted
    add_intent(m.s, CasdoorOperationState.APPLIED)
    before = rows(m.s, History), rows(m.s, TenantAccountJoin)
    response = request(m, surface, action)
    assert response.status_code == (
        403 if surface == "console" else 400
    ), response.get_json()
    assert "authorization pending" in str(response.get_json())
    assert before == (rows(m.s, History), rows(m.s, TenantAccountJoin))


@pytest.mark.parametrize("surface", ["console", "openapi"])
def test_mounted_original_non_admin_policy_blocks_before_metadata(mounted, surface):
    m = mounted
    m.s.owner_join.role = "normal"
    m.s.session.commit()
    before = rows(m.s, History), rows(m.s, TenantAccountJoin)
    response = request(m, surface, "role")
    assert response.status_code == 403, response.get_json()
    assert before == (rows(m.s, History), rows(m.s, TenantAccountJoin))


@pytest.mark.parametrize("deny", [False, True])
def test_actual_console_transfer_consumes_original_token_before_sql_boundary(
    mounted, monkeypatch, deny
):
    m = mounted
    consumed = []
    monkeypatch.setattr(
        "controllers.console.wraps.application_services",
        lambda: SimpleNamespace(
            feature_queries=SimpleNamespace(
                get_workspace_features=lambda workspace: SimpleNamespace(
                    is_allow_transfer_workspace=True
                )
            )
        ),
    )
    monkeypatch.setattr(
        "libs.workspace_permission.check_workspace_owner_transfer_permission",
        lambda *args, **kwargs: None,
    )
    m.challenges.read_token.return_value = OwnerTransferToken(email=m.s.operator.email, code="123456")
    m.challenges.revoke_token.side_effect = consumed.append
    before = rows(m.s, History), rows(m.s, TenantAccountJoin)
    if deny:
        add_intent(m.s, CasdoorOperationState.APPLIED)
        response = m.client.post(
            f"/console/api/workspaces/current/members/{m.s.account.id}/owner-transfer",
            json={"token": "synthetic"},
        )
        assert response.status_code == 400
        m.challenges.notify.assert_not_called()
        assert before == (rows(m.s, History), rows(m.s, TenantAccountJoin))
    else:
        response = m.client.post(
            f"/console/api/workspaces/current/members/{m.s.account.id}/owner-transfer",
            json={"token": "synthetic"},
        )
        assert response.status_code == 200, response.get_json()
        m.challenges.notify.assert_called_once()
        with m.s.factory() as reader:
            assert reader.get(TenantAccountJoin, m.s.owner_join.id).role == "normal"
            assert reader.get(TenantAccountJoin, m.s.join.id).role == "owner"
        assert (
            rows(m.s, History)[0].ownership == CasdoorMembershipOwnership.LOCAL_OVERRIDE
        )
    assert consumed == ["synthetic"]


@pytest.mark.parametrize("surface", ["console", "openapi"])
@pytest.mark.parametrize("action", ["role", "remove"])
def test_mounted_actual_writer_failure_uses_request_rollback_owner(
    mounted, surface, action
):
    m = mounted
    before = {
        model: rows(m.s, model) for model in (History, TenantAccountJoin, Lifecycle)
    }

    def fail(connection, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO invitation_authority_lifecycle_extend"):
            raise RuntimeError("actual authority SQL failure")

    sa.event.listen(m.s.engine, "before_cursor_execute", fail)
    try:
        if surface == "console":
            with pytest.raises(RuntimeError, match="actual authority SQL failure"):
                request(m, surface, action)
        else:
            response = request(m, surface, action)
            assert response.status_code == 500
    finally:
        sa.event.remove(m.s.engine, "before_cursor_execute", fail)
    assert not m.s.session.in_transaction()
    assert before == {model: rows(m.s, model) for model in before}


@pytest.mark.parametrize("surface", ["console", "openapi"])
def test_mounted_committed_unknown_receipt_does_not_undo_durable_effect(
    mounted, surface
):
    m = mounted

    def unknown(_session):
        raise RuntimeError("commit acknowledgement unknown")

    sa.event.listen(m.s.factory, "after_commit", unknown, once=True)
    if surface == "console":
        with pytest.raises(RuntimeError, match="acknowledgement unknown"):
            request(m, surface, "role")
    else:
        response = request(m, surface, "role")
        assert response.status_code == 500
    assert rows(m.s, History)[0].ownership == CasdoorMembershipOwnership.LOCAL_OVERRIDE
    assert rows(m.s, Lifecycle)[0].epoch == 1
