"""Console boundary for administrator-created workspaces."""

from unittest.mock import Mock
from uuid import uuid4

import pytest
from flask import Flask
from werkzeug.exceptions import Conflict, Forbidden, UnprocessableEntity

from controllers.console import system_manage_extend as controller
from controllers.console import wraps
from enums import DeploymentEdition
from models.account import Account, AccountStatus
from services.errors.workspace import (
    WorkspaceIDConflictError,
    WorkspaceOwnerNotFoundError,
    WorkspacePostCommitNotificationError,
)


@pytest.fixture
def management(monkeypatch):
    actor = Account(name="Operator", email="operator@example.test", status=AccountStatus.ACTIVE)
    services = Mock()
    monkeypatch.setattr(wraps.dify_config, "DEPLOYMENT_EDITION", DeploymentEdition.COMMUNITY)
    monkeypatch.setattr(wraps, "_is_setup_completed", lambda: True)
    monkeypatch.setattr("libs.login.dify_config.LOGIN_DISABLED", True)
    monkeypatch.setattr(wraps, "current_account_with_tenant", lambda: (actor, "initial"))
    monkeypatch.setattr(controller, "current_user", actor)
    monkeypatch.setattr(controller, "application_services", lambda: services)
    monkeypatch.setattr(controller.SystemManagementAccessService, "can_manage", Mock(return_value=True))
    return actor, services.workspaces.provisioning.create_managed_workspace


def post(app: Flask, **body):
    with app.test_request_context("/console/api/system-manage-extend/workspaces", method="POST", json=body):
        return controller.ManagedWorkspaceExtend().post()


def test_only_instance_admins_can_create(app, management, monkeypatch):
    _, create = management
    monkeypatch.setattr(controller.SystemManagementAccessService, "can_manage", Mock(return_value=False))
    with pytest.raises(Forbidden):
        post(app, name="New", request_id=str(uuid4()))
    create.assert_not_called()


@pytest.mark.parametrize("edition", [DeploymentEdition.CLOUD, DeploymentEdition.ENTERPRISE])
def test_other_editions_keep_their_own_provisioning(app, management, monkeypatch, edition):
    _, create = management
    monkeypatch.setattr(wraps.dify_config, "DEPLOYMENT_EDITION", edition)
    with pytest.raises(Forbidden):
        post(app, name="New", request_id=str(uuid4()))
    create.assert_not_called()


@pytest.mark.parametrize(
    "fields",
    [{"name": " "}, {"name": "x" * 256}, {"name": "Team", "owner_id": "other"}, {"name": "Team", "owner_email": "bad"}],
)
def test_deny_invalid_creation(app, management, fields):
    _, create = management
    with pytest.raises(UnprocessableEntity):
        post(app, request_id=str(uuid4()), **fields)
    create.assert_not_called()


def test_create_binds_actor_and_stable_request_identity(app, management):
    actor, create = management
    request_id = str(uuid4())
    response, status = post(app, name="  Team  ", request_id=request_id)
    assert status == 200
    workspace_id = response["workspace_id"]
    assert create.call_args.kwargs == {
        "account_id": actor.id,
        "name": "Team",
        "workspace_id": workspace_id,
        "owner_email": None,
    }
    create.side_effect = WorkspaceIDConflictError()
    with pytest.raises(Conflict):
        post(app, name="Team", request_id=request_id, owner_email="other@example.test")
    assert create.call_args.kwargs["workspace_id"] == workspace_id
    assert create.call_args.kwargs["owner_email"] == "other@example.test"
    create.side_effect = WorkspacePostCommitNotificationError(workspace_id, RuntimeError("event"))
    assert post(app, name="Team", request_id=request_id) == (response, 200)


def test_invalid_owner_is_reported_as_a_field_error(app, management):
    _, create = management
    create.side_effect = WorkspaceOwnerNotFoundError()
    with pytest.raises(controller.ManagedWorkspaceOwnerUnavailableError):
        post(app, name="Team", request_id=str(uuid4()), owner_email="inactive@example.test")
