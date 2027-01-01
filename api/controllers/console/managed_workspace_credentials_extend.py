"""Admin-only credential assignments. Neither success nor failure returns credential material."""

from collections.abc import Generator
from contextlib import contextmanager
from uuid import UUID

from flask import Response, make_response, request
from flask_restx import Resource
from pydantic import BaseModel, ConfigDict
from werkzeug.exceptions import Forbidden, NotFound

from controllers.common.fields import SimpleResultResponse
from controllers.common.schema import register_response_schema_models, register_schema_models
from controllers.console import api
from controllers.console.system_manage_extend import system_admin_required_extend
from controllers.console.workspace.error import WorkspaceCredentialConflictError
from controllers.console.wraps import account_initialization_required, setup_required, validate_payload
from extensions.ext_application_services import application_services
from fields.base import ResponseModel
from libs.external_api import error_responses
from libs.helper import dump_response
from libs.login import current_account_with_tenant, login_required
from services.errors.base import NoPermissionError
from services.errors.workspace import WorkspaceNotFoundError
from services.system_feature_service import SystemFeatureService
from services.workspace.credential_grants_extend import CredentialGrantConflictError, WorkspaceCredentialGrantKind


class WorkspaceGrantPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: WorkspaceCredentialGrantKind
    credential_id: UUID


class WorkspaceCredentialChoiceResponse(ResponseModel):
    kind: WorkspaceCredentialGrantKind
    credential_id: str
    provider: str
    name: str
    model: str | None
    grant_id: str | None
    available: bool


class WorkspaceGrantDirectoryResponse(ResponseModel):
    workspace_id: str
    source_workspace_id: str
    can_grant: bool
    credentials: list[WorkspaceCredentialChoiceResponse]


register_schema_models(api.default_namespace, WorkspaceGrantPayload)
register_response_schema_models(api.default_namespace, WorkspaceGrantDirectoryResponse, SimpleResultResponse)


@contextmanager
def _management() -> Generator[None]:
    if not SystemFeatureService.supports_managed_workspaces():
        raise Forbidden()
    try:
        yield
    except WorkspaceNotFoundError as error:
        raise NotFound() from error
    except NoPermissionError as error:
        raise Forbidden() from error
    except CredentialGrantConflictError as error:
        raise WorkspaceCredentialConflictError() from error


class ManagedWorkspaceCredentialGrantsExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "Workspace credential assignments", api.models[WorkspaceGrantDirectoryResponse.__name__])
    def get(self, workspace_id: UUID) -> Response:
        """List team credentials eligible for assignment and revocable references."""
        with _management():
            directory = application_services().workspaces.credential_grants.directory(str(workspace_id))
        response = make_response(dump_response(WorkspaceGrantDirectoryResponse, directory), 200)
        response.headers["Cache-Control"] = "no-store"
        return response

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models[WorkspaceGrantPayload.__name__])
    @api.response(200, "Credential assigned", api.models[SimpleResultResponse.__name__])
    @error_responses(WorkspaceCredentialConflictError)
    def post(self, workspace_id: UUID):
        """Assign one use reference from the installation workspace."""
        with _management():
            payload = validate_payload(WorkspaceGrantPayload, request.get_json())
            actor, _ = current_account_with_tenant()
            application_services().workspaces.credential_grants.grant(
                actor_id=actor.id,
                workspace_id=str(workspace_id),
                kind=payload.kind,
                credential_id=str(payload.credential_id),
            )
        return dump_response(SimpleResultResponse, {"result": "success"}), 200


class ManagedWorkspaceCredentialGrantExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "Credential revoked", api.models[SimpleResultResponse.__name__])
    @error_responses(WorkspaceCredentialConflictError)
    def delete(self, workspace_id: UUID, grant_id: UUID):
        """Revoke this specific assignment, even for an archived workspace."""
        with _management():
            actor, _ = current_account_with_tenant()
            application_services().workspaces.credential_grants.revoke(
                actor_id=actor.id, workspace_id=str(workspace_id), grant_id=str(grant_id)
            )
        return dump_response(SimpleResultResponse, {"result": "success"}), 200


_PATH = "/system-manage-extend/workspaces/<uuid:workspace_id>/credential-grants"
api.add_resource(ManagedWorkspaceCredentialGrantsExtend, _PATH)
api.add_resource(ManagedWorkspaceCredentialGrantExtend, _PATH + "/<uuid:grant_id>")
