"""Community instance administrators can view rosters and add existing local accounts."""

from enum import StrEnum
from uuid import UUID

from flask import request
from flask_restx import Resource
from pydantic import BaseModel, ConfigDict, Field
from werkzeug.exceptions import Conflict, Forbidden, NotFound, UnprocessableEntity

from controllers.common.fields import SimpleResultResponse
from controllers.common.schema import (
    query_params_from_model,
    query_params_from_request,
    register_enum_models,
    register_response_schema_models,
    register_schema_models,
)
from controllers.console import api
from controllers.console.error import WorkspaceMembersLimitExceeded
from controllers.console.system_manage_extend import system_admin_required_extend
from controllers.console.wraps import account_initialization_required, setup_required, validate_payload
from enums.account import TenantAccountRole
from extensions.ext_application_services import application_services
from fields.base import ResponseModel
from libs.external_api import error_responses
from libs.helper import EmailStr, dump_response
from libs.login import current_account_with_tenant, login_required
from services.account_errors import AccountNotFoundError
from services.errors.base import NoPermissionError
from services.errors.workspace import (
    AccountAlreadyInTenantError,
    InvalidWorkspaceMemberRoleError,
    WorkspaceInvitationQuotaError,
    WorkspaceNotFoundError,
)
from services.system_feature_service import SystemFeatureService


class ManagedMemberQuery(BaseModel):
    page: int = Field(default=1, ge=1, le=99999)
    limit: int = Field(default=20, ge=1, le=100)


class ManagedMemberRole(StrEnum):
    ADMIN = TenantAccountRole.ADMIN
    EDITOR = TenantAccountRole.EDITOR
    NORMAL = TenantAccountRole.NORMAL
    DATASET_OPERATOR = TenantAccountRole.DATASET_OPERATOR


class ManagedMemberPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    role: ManagedMemberRole


class ManagedMemberResponse(ResponseModel):
    id: str
    name: str
    email: str
    status: str
    role: str = Field(validation_alias="legacy_role")


class ManagedMemberPageResponse(ResponseModel):
    data: list[ManagedMemberResponse]
    total: int
    page: int
    limit: int
    has_more: bool
    assignable_roles: list[ManagedMemberRole]


register_enum_models(api.default_namespace, ManagedMemberRole)
register_schema_models(api.default_namespace, ManagedMemberPayload)
register_response_schema_models(api.default_namespace, ManagedMemberPageResponse)


class ManagedWorkspaceMembersExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.doc(params=query_params_from_model(ManagedMemberQuery))
    @api.response(200, "Local workspace members", api.models[ManagedMemberPageResponse.__name__])
    def get(self, workspace_id: UUID):
        """Return local membership metadata for the requested workspace without switching to it."""
        if not SystemFeatureService.supports_managed_workspaces():
            raise Forbidden()
        query = query_params_from_request(ManagedMemberQuery)
        _, initial_id = current_account_with_tenant()
        try:
            roster, roles = application_services().workspaces.invitations.managed_member_page(
                initial_workspace_id=initial_id, workspace_id=str(workspace_id), page=query.page, limit=query.limit
            )
        except WorkspaceNotFoundError as error:
            raise NotFound() from error
        return dump_response(
            ManagedMemberPageResponse,
            {
                "data": roster.members,
                "total": roster.total,
                "page": query.page,
                "limit": query.limit,
                "has_more": query.page * query.limit < roster.total,
                "assignable_roles": roles,
            },
        ), 200

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models[ManagedMemberPayload.__name__])
    @api.response(200, "Member added", api.models[SimpleResultResponse.__name__])
    @api.response(409, "Already a member")
    @error_responses(WorkspaceMembersLimitExceeded)
    def post(self, workspace_id: UUID):
        """Add an existing active account once. Never change the role of an existing member."""
        if not SystemFeatureService.supports_managed_workspaces():
            raise Forbidden()
        payload = validate_payload(ManagedMemberPayload, request.get_json())
        actor, _ = current_account_with_tenant()
        try:
            application_services().workspaces.invitations.add_managed_member(
                actor_id=actor.id,
                workspace_id=str(workspace_id),
                email=payload.email,
                role=TenantAccountRole(payload.role),
            )
        except NoPermissionError as error:
            raise Forbidden() from error
        except WorkspaceNotFoundError as error:
            raise NotFound() from error
        except AccountNotFoundError as error:
            raise UnprocessableEntity("Enter the email of a single active account.") from error
        except InvalidWorkspaceMemberRoleError as error:
            raise UnprocessableEntity("This workspace role is unavailable.") from error
        except AccountAlreadyInTenantError as error:
            raise Conflict("Account already in workspace.") from error
        except WorkspaceInvitationQuotaError as error:
            raise WorkspaceMembersLimitExceeded() from error
        return dump_response(SimpleResultResponse, {"result": "success"}), 200


api.add_resource(ManagedWorkspaceMembersExtend, "/system-manage-extend/workspaces/<uuid:workspace_id>/members")
