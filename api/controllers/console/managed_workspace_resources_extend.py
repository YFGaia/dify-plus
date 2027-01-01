"""Inspect resource counts and manage native installation policy from the initialization workspace."""

from typing import Annotated, Self
from uuid import UUID

from flask import Response, make_response, request
from flask_restx import Resource
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator
from werkzeug.exceptions import Forbidden, NotFound

from controllers.common.fields import SimpleResultResponse
from controllers.common.schema import (
    register_response_schema_models,
    register_schema_models,
)
from controllers.console import api
from controllers.console.system_manage_extend import system_admin_required_extend
from controllers.console.workspace.error import WorkspacePluginPolicyConflictError
from controllers.console.wraps import account_initialization_required, setup_required, validate_payload
from enums.account import TenantPluginInstallPermission
from extensions.ext_application_services import application_services
from fields.base import ResponseModel
from libs.external_api import error_responses
from libs.helper import dump_response
from libs.login import current_account_with_tenant, login_required
from services.errors.base import NoPermissionError
from services.errors.workspace import WorkspaceNotFoundError
from services.system_feature_service import SystemFeatureService
from services.workspace.resources_extend import PluginAllowlistChange, PluginPolicyConflictError

PluginID = Annotated[
    str,
    StringConstraints(strict=True, strip_whitespace=True, max_length=255, pattern=r"^[A-Za-z0-9_-]+/[A-Za-z0-9_-]+$"),
]
PluginAllowlist = Annotated[list[PluginID], Field(max_length=500)]


class WorkspaceResourcesPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    install_permission: TenantPluginInstallPermission
    expected_install_permission: TenantPluginInstallPermission
    plugin_allowlist: PluginAllowlist | None = None
    expected_plugin_allowlist: PluginAllowlist | None = None

    @field_validator("plugin_allowlist", "expected_plugin_allowlist")
    @classmethod
    def canonical_allowlist(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if len(set(value)) != len(value):
            raise ValueError("Duplicate plugin ID.")
        return sorted(value)

    @model_validator(mode="after")
    def require_allowlist_pair(self) -> Self:
        if ("plugin_allowlist" in self.model_fields_set) != ("expected_plugin_allowlist" in self.model_fields_set):
            raise ValueError("Provide both the expected and requested plugin allowlists.")
        return self


class WorkspaceResourcesResponse(ResponseModel):
    workspace_id: str
    install_permission: TenantPluginInstallPermission
    plugin_allowlist: list[str] | None
    can_edit: bool
    file_count: int
    file_bytes: int
    provider_credentials: int
    model_credentials: int
    tool_credentials: int


register_schema_models(api.default_namespace, WorkspaceResourcesPayload)
register_response_schema_models(api.default_namespace, WorkspaceResourcesResponse, SimpleResultResponse)


class ManagedWorkspaceResourcesExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "Workspace resources", api.models[WorkspaceResourcesResponse.__name__])
    def get(self, workspace_id: UUID) -> Response:
        """Return counts only, with no access to credential or file contents."""
        if not SystemFeatureService.supports_managed_workspaces():
            raise Forbidden()
        try:
            report = application_services().workspaces.resources.inventory(str(workspace_id))
        except WorkspaceNotFoundError as error:
            raise NotFound() from error
        response = make_response(dump_response(WorkspaceResourcesResponse, report), 200)
        response.headers["Cache-Control"] = "no-store"
        return response

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models[WorkspaceResourcesPayload.__name__])
    @api.response(200, "Plugin installation policy saved", api.models[SimpleResultResponse.__name__])
    @error_responses(WorkspacePluginPolicyConflictError)
    def put(self, workspace_id: UUID):
        """Compare and set the native installation policy for an active workspace."""
        if not SystemFeatureService.supports_managed_workspaces():
            raise Forbidden()
        payload = validate_payload(WorkspaceResourcesPayload, request.get_json())
        actor, _ = current_account_with_tenant()
        try:
            application_services().workspaces.resources.set_install_permission(
                actor_id=actor.id,
                workspace_id=str(workspace_id),
                expected=payload.expected_install_permission,
                permission=payload.install_permission,
                allowlist_change=(
                    PluginAllowlistChange(expected=payload.expected_plugin_allowlist, value=payload.plugin_allowlist)
                    if "plugin_allowlist" in payload.model_fields_set
                    else None
                ),
            )
        except WorkspaceNotFoundError as error:
            raise NotFound() from error
        except NoPermissionError as error:
            raise Forbidden() from error
        except PluginPolicyConflictError as error:
            raise WorkspacePluginPolicyConflictError() from error
        return dump_response(SimpleResultResponse, {"result": "success"}), 200


api.add_resource(ManagedWorkspaceResourcesExtend, "/system-manage-extend/workspaces/<uuid:workspace_id>/resources")
