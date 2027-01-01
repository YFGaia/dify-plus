"""Instance-administrator ownership transfers for Community workspaces."""

import logging
from uuid import UUID

from flask import request
from flask_restx import Resource
from pydantic import BaseModel, ConfigDict
from werkzeug.exceptions import Conflict, Forbidden, NotFound, UnprocessableEntity

from controllers.common.fields import SimpleResultResponse
from controllers.common.schema import register_response_schema_models, register_schema_models
from controllers.console import api
from controllers.console.system_manage_extend import system_admin_required_extend
from controllers.console.wraps import account_initialization_required, setup_required, validate_payload
from extensions.ext_application_services import application_services
from libs.helper import dump_response, extract_remote_ip
from libs.login import current_account_with_tenant, login_required
from services.errors.base import NoPermissionError
from services.errors.workspace import (
    MemberNotInTenantError,
    WorkspaceNotFoundError,
    WorkspaceOwnerConflictError,
    WorkspacePostCommitNotificationError,
)
from services.system_feature_service import SystemFeatureService

logger = logging.getLogger(__name__)


class ManagedWorkspaceOwnerTransferPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_owner_id: UUID
    new_owner_id: UUID


register_schema_models(api.default_namespace, ManagedWorkspaceOwnerTransferPayload)
register_response_schema_models(api.default_namespace, SimpleResultResponse)


class ManagedWorkspaceOwnerTransferExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models[ManagedWorkspaceOwnerTransferPayload.__name__])
    @api.response(200, "Ownership transferred", api.models[SimpleResultResponse.__name__])
    @api.response(403, "Transfer not permitted")
    @api.response(404, "Workspace unavailable")
    @api.response(409, "Ownership changed")
    @api.response(422, "An active workspace member is required")
    def post(self, workspace_id: UUID):
        """Transfer a managed workspace once. A notification failure cannot undo a committed change."""
        if not SystemFeatureService.supports_managed_workspaces():
            raise Forbidden()
        payload = validate_payload(ManagedWorkspaceOwnerTransferPayload, request.get_json())
        actor, _ = current_account_with_tenant()
        try:
            application_services().workspaces.owner_transfer.transfer_managed(
                actor_id=actor.id,
                workspace_id=str(workspace_id),
                expected_owner_id=str(payload.expected_owner_id),
                new_owner_id=str(payload.new_owner_id),
                ip_address=extract_remote_ip(request) or "",
            )
        except NoPermissionError as error:
            raise Forbidden() from error
        except WorkspaceNotFoundError as error:
            raise NotFound() from error
        except WorkspaceOwnerConflictError as error:
            raise Conflict("Ownership changed. Reload the workspace.") from error
        except MemberNotInTenantError as error:
            raise UnprocessableEntity("Choose an active workspace member.") from error
        except WorkspacePostCommitNotificationError:
            logger.warning("Workspace ownership transferred but notification failed: %s", workspace_id)
        return dump_response(SimpleResultResponse, {"result": "success"}), 200


api.add_resource(
    ManagedWorkspaceOwnerTransferExtend, "/system-manage-extend/workspaces/<uuid:workspace_id>/transfer-owner"
)
