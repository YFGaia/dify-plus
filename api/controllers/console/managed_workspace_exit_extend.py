"""Reversible Community offboarding. No request deletes workspace content or schedules cleanup."""

from dataclasses import asdict
from datetime import datetime
from uuid import UUID

from flask import Response, make_response, request
from flask_restx import Resource
from pydantic import BaseModel, ConfigDict, Field
from werkzeug.exceptions import Forbidden, NotFound, UnprocessableEntity

from controllers.common.fields import SimpleResultResponse
from controllers.common.schema import register_enum_models, register_response_schema_models, register_schema_models
from controllers.console import api
from controllers.console.system_manage_extend import system_admin_required_extend
from controllers.console.system_manage_schemas_extend import ManagedWorkspaceImpactResponse
from controllers.console.workspace.error import ManagedWorkspaceStatusConflictError
from controllers.console.wraps import account_initialization_required, setup_required, validate_payload
from extensions.ext_application_services import application_services
from fields.base import ResponseModel
from libs.external_api import error_responses
from libs.helper import dump_response
from libs.login import current_account_with_tenant, login_required
from services.errors.base import NoPermissionError
from services.errors.workspace import WorkspaceNotFoundError, WorkspaceStatusConflictError
from services.system_feature_service import SystemFeatureService
from services.workspace.contracts import (
    ManagedWorkspaceStatus,
    WorkspaceExitBlocker,
    WorkspaceExitManualCheck,
    WorkspaceRecoveryCheck,
)


class ManagedWorkspaceExitBaselineResponse(ManagedWorkspaceImpactResponse):
    member_count: int
    dataset_count: int
    agent_count: int
    knowledge_fs_count: int
    unfinished_workflow_count: int


class ManagedWorkspaceExitRecordResponse(ResponseModel):
    baseline: ManagedWorkspaceExitBaselineResponse
    exited_at: datetime
    restored_at: datetime | None
    revoked_grant_count: int
    manual_checks: list[WorkspaceExitManualCheck]
    recovery_checks: list[WorkspaceRecoveryCheck]


class ManagedWorkspaceExitReviewResponse(ManagedWorkspaceExitBaselineResponse):
    workspace_id: str
    status: ManagedWorkspaceStatus
    is_initial: bool
    review_version: str
    exit_record: ManagedWorkspaceExitRecordResponse | None
    blockers: list[WorkspaceExitBlocker]
    manual_checks: list[WorkspaceExitManualCheck]
    recovery_checks: list[WorkspaceRecoveryCheck]


class ManagedWorkspaceConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_workspace_id: UUID
    review_version: str = Field(pattern=r"^[0-9a-f]{64}$")


class ManagedWorkspaceExitPayload(ManagedWorkspaceConfirmation):
    checks: list[WorkspaceExitManualCheck] = Field(max_length=len(WorkspaceExitManualCheck))


class ManagedWorkspaceRecoveryPayload(ManagedWorkspaceConfirmation):
    checks: list[WorkspaceRecoveryCheck] = Field(max_length=len(WorkspaceRecoveryCheck))


register_enum_models(api.default_namespace, WorkspaceExitBlocker, WorkspaceExitManualCheck, WorkspaceRecoveryCheck)
register_response_schema_models(
    api.default_namespace,
    ManagedWorkspaceExitBaselineResponse,
    ManagedWorkspaceExitRecordResponse,
    ManagedWorkspaceExitReviewResponse,
    SimpleResultResponse,
)
register_schema_models(api.default_namespace, ManagedWorkspaceExitPayload, ManagedWorkspaceRecoveryPayload)


class ManagedWorkspaceExitReviewExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "Exit review", api.models[ManagedWorkspaceExitReviewResponse.__name__])
    @api.response(403, "Workspace management forbidden")
    @api.response(404, "Workspace not found")
    def get(self, workspace_id: UUID) -> Response:
        """Return uncached counts and review requirements. No cleanup or membership changes are triggered."""
        if not SystemFeatureService.supports_managed_workspaces():
            raise Forbidden()
        try:
            review = application_services().workspaces.management.exit_review(workspace_id=str(workspace_id))
        except WorkspaceNotFoundError as error:
            raise NotFound() from error
        response = make_response(
            dump_response(
                ManagedWorkspaceExitReviewResponse,
                {
                    **asdict(review.baseline),
                    "workspace_id": review.workspace_id,
                    "status": review.status,
                    "is_initial": review.is_initial,
                    "review_version": review.review_version,
                    "exit_record": review.exit_record,
                    "blockers": review.blockers,
                    "manual_checks": tuple(WorkspaceExitManualCheck),
                    "recovery_checks": tuple(WorkspaceRecoveryCheck),
                },
            ),
            200,
        )
        response.headers["Cache-Control"] = "no-store"
        return response


def _confirm(workspace_id: UUID, payload: ManagedWorkspaceExitPayload | ManagedWorkspaceRecoveryPayload):
    """Require the exact target and every approved check once before attempting a versioned mutation."""
    recover = isinstance(payload, ManagedWorkspaceRecoveryPayload)
    required = WorkspaceRecoveryCheck if recover else WorkspaceExitManualCheck
    if payload.confirm_workspace_id != workspace_id or set(payload.checks) != set(required):
        raise UnprocessableEntity("Confirm the workspace ID and every required check.")
    actor, _ = current_account_with_tenant()
    try:
        application_services().workspaces.management.confirm_exit_review(
            workspace_id=str(workspace_id), actor_id=actor.id, review_version=payload.review_version, recover=recover
        )
    except NoPermissionError as error:
        raise Forbidden() from error
    except WorkspaceNotFoundError as error:
        raise NotFound() from error
    except WorkspaceStatusConflictError as error:
        raise ManagedWorkspaceStatusConflictError() from error
    return dump_response(SimpleResultResponse, {"result": "success"}), 200


class ManagedWorkspaceExitExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models[ManagedWorkspaceExitPayload.__name__])
    @api.response(200, "Workspace exit recorded", api.models[SimpleResultResponse.__name__])
    @error_responses(ManagedWorkspaceStatusConflictError)
    def post(self, workspace_id: UUID):
        """Seal an archived workspace after review. Retain its resources and revoke shared grants."""
        if not SystemFeatureService.supports_managed_workspaces():
            raise Forbidden()
        return _confirm(workspace_id, validate_payload(ManagedWorkspaceExitPayload, request.get_json()))


class ManagedWorkspaceRecoveryExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models[ManagedWorkspaceRecoveryPayload.__name__])
    @api.response(200, "Workspace recovered", api.models[SimpleResultResponse.__name__])
    @error_responses(ManagedWorkspaceStatusConflictError)
    def post(self, workspace_id: UUID):
        """Reopen a reviewed exit without restoring revoked grants or replaying tasks."""
        if not SystemFeatureService.supports_managed_workspaces():
            raise Forbidden()
        return _confirm(workspace_id, validate_payload(ManagedWorkspaceRecoveryPayload, request.get_json()))


api.add_resource(ManagedWorkspaceExitReviewExtend, "/system-manage-extend/workspaces/<uuid:workspace_id>/exit-review")
api.add_resource(ManagedWorkspaceExitExtend, "/system-manage-extend/workspaces/<uuid:workspace_id>/exit")
api.add_resource(ManagedWorkspaceRecoveryExtend, "/system-manage-extend/workspaces/<uuid:workspace_id>/recover")
