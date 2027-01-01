"""Community budget management. Amounts travel as decimal USD strings without binary rounding."""

from decimal import Decimal
from typing import Annotated
from uuid import UUID

from flask import Response, make_response, request
from flask_restx import Resource
from pydantic import BaseModel, BeforeValidator, ConfigDict, StringConstraints
from werkzeug.exceptions import Forbidden, NotFound

from controllers.common.fields import SimpleResultResponse
from controllers.common.schema import (
    query_params_from_model,
    query_params_from_request,
    register_response_schema_models,
    register_schema_models,
)
from controllers.console import api
from controllers.console.system_manage_extend import system_admin_required_extend
from controllers.console.workspace.error import WorkspaceBudgetConflictError
from controllers.console.wraps import account_initialization_required, setup_required, validate_payload
from extensions.ext_application_services import application_services
from fields.base import ResponseModel
from libs.external_api import error_responses
from libs.helper import dump_response
from libs.login import current_account_with_tenant, login_required
from services.errors.base import NoPermissionError
from services.errors.workspace import WorkspaceNotFoundError
from services.system_feature_service import SystemFeatureService
from services.workspace.budget_extend import BudgetConflictError

BudgetInput = Annotated[str, StringConstraints(strict=True, pattern=r"^(0|[1-9][0-9]{0,8})(\.[0-9]{1,7})?$")]
Amount = Annotated[str, BeforeValidator(lambda value: format(value, ".7f") if isinstance(value, Decimal) else value)]


class WorkspaceBudgetQuery(BaseModel):
    month: Annotated[str, StringConstraints(pattern=r"^[1-8][0-9]{3}-(0[1-9]|1[0-2])$")] | None = None


class WorkspaceBudgetPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    monthly_limit_usd: BudgetInput | None
    expected_limit_usd: BudgetInput | None


class WorkspaceAppSpendResponse(ResponseModel):
    app_id: str
    app_name: str | None
    used_usd: Amount
    charge_count: int


class WorkspaceBudgetResponse(ResponseModel):
    workspace_id: str
    month: str
    timezone: str
    current_month: bool
    monthly_limit_usd: Amount | None
    used_usd: Amount
    remaining_usd: Amount | None
    personal_usage_usd: Amount
    key_usage_usd: Amount
    charge_count: int
    unpriced_audio_count: int
    unpriced_model_count: int
    apps: list[WorkspaceAppSpendResponse]


register_schema_models(api.default_namespace, WorkspaceBudgetPayload)
register_response_schema_models(api.default_namespace, WorkspaceBudgetResponse, SimpleResultResponse)


class ManagedWorkspaceBudgetExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.doc(params=query_params_from_model(WorkspaceBudgetQuery))
    @api.response(200, "Workspace spending", api.models[WorkspaceBudgetResponse.__name__])
    def get(self, workspace_id: UUID) -> Response:
        """Return a single admitted workspace's month without exposing credential values or billing identities."""
        if not SystemFeatureService.supports_workspace_billing():
            raise Forbidden()
        query = query_params_from_request(WorkspaceBudgetQuery)
        try:
            report = application_services().workspaces.budget.report(str(workspace_id), query.month)
        except WorkspaceNotFoundError as error:
            raise NotFound() from error
        response = make_response(dump_response(WorkspaceBudgetResponse, report), 200)
        response.headers["Cache-Control"] = "no-store"
        return response

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models[WorkspaceBudgetPayload.__name__])
    @api.response(200, "Workspace budget saved", api.models[SimpleResultResponse.__name__])
    @error_responses(WorkspaceBudgetConflictError)
    def put(self, workspace_id: UUID):
        """Compare and set the recurring ceiling. Reject stale edits or archived targets without a partial write."""
        if not SystemFeatureService.supports_workspace_billing():
            raise Forbidden()
        payload = validate_payload(WorkspaceBudgetPayload, request.get_json())
        actor, _ = current_account_with_tenant()
        try:
            application_services().workspaces.budget.update(
                actor_id=actor.id,
                workspace_id=str(workspace_id),
                expected=Decimal(payload.expected_limit_usd) if payload.expected_limit_usd is not None else None,
                limit=Decimal(payload.monthly_limit_usd) if payload.monthly_limit_usd is not None else None,
            )
        except WorkspaceNotFoundError as error:
            raise NotFound() from error
        except NoPermissionError as error:
            raise Forbidden() from error
        except BudgetConflictError as error:
            raise WorkspaceBudgetConflictError() from error
        return dump_response(SimpleResultResponse, {"result": "success"}), 200


api.add_resource(ManagedWorkspaceBudgetExtend, "/system-manage-extend/workspaces/<uuid:workspace_id>/budget")
