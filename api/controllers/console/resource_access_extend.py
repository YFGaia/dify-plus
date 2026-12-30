"""Community app policy administration. Only a real browser session may manage access."""

from collections.abc import Generator
from contextlib import contextmanager
from uuid import UUID

from flask import request
from flask_restx import Resource
from pydantic import UUID4, BaseModel, ConfigDict, Field
from werkzeug.exceptions import Conflict, Forbidden, NotFound, ServiceUnavailable, UnprocessableEntity

from controllers.common.schema import query_params_from_model, register_response_schema_models, register_schema_models
from controllers.console import console_ns
from controllers.console.flask_admission import console_account_admission
from controllers.console.wraps import validate_payload
from extensions.ext_application_services import application_services
from fields.base import ResponseModel
from libs.helper import dump_response
from machinery.context import RequestContext
from services.resource_access_extend import ROLE_ACTIONS, TEMPLATE_ACTIONS, effective_actions
from services.resource_policy_management_extend import (
    Actor,
    Commit,
    Draft,
    PolicyAction,
    PolicyConflictError,
    PolicyInvalidError,
    PolicyMode,
    PolicyRestoreReason,
    PolicyState,
    PolicyTemplate,
    PolicyUnavailableError,
    ResourcePolicyManagement,
    Restore,
    scope_hash,
    templates_by_member,
)
from services.system_feature_service import SystemFeatureService

_PREFIX = "/resource-access-extend"
_APP = _PREFIX + "/apps/<uuid:app_id>"


class ResourcePolicyBindingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: UUID
    template: PolicyTemplate


class ResourcePolicyDraftInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_revision: int = Field(ge=0, strict=True)
    mode: PolicyMode
    state: PolicyState
    bindings: list[ResourcePolicyBindingInput]

    def draft(self) -> Draft:
        """Convert validated IDs to canonical strings without accepting membership IDs from the client."""
        return Draft(self.mode, self.state, tuple((str(item.account_id), item.template) for item in self.bindings))


class ResourcePolicyPreviewInput(ResourcePolicyDraftInput):
    scope_hash: str = Field(pattern="^[0-9a-f]{64}$")
    target_revision: int | None = Field(default=None, gt=0, strict=True)


class ResourcePolicySaveInput(ResourcePolicyDraftInput):
    request_id: UUID4
    preview_hash: str = Field(pattern="^[0-9a-f]{64}$")


class ResourcePolicyRestoreInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    base_revision: int = Field(gt=0, strict=True)
    target_revision: int = Field(gt=0, strict=True)
    request_id: UUID4
    preview_hash: str = Field(pattern="^[0-9a-f]{64}$")
    reason: PolicyRestoreReason


class ResourcePolicyBatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_ids: list[UUID] = Field(min_length=1, max_length=100)


class ResourcePolicySubjectQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: UUID | None = None


class ResourcePolicyReviewQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: UUID


class ResourcePolicyAuditQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page: int = Field(default=1, ge=1, le=1000000)
    app_id: UUID | None = None
    actor_id: UUID | None = None


class ResourcePolicyTemplateResponse(ResponseModel):
    template: PolicyTemplate
    actions: list[PolicyAction]


class ResourcePolicyAppResponse(ResponseModel):
    app_id: str
    name: str


class ResourcePolicySubjectResponse(ResponseModel):
    account_id: str
    name: str


class ResourcePolicyAppsResponse(ResponseModel):
    members: list[ResourcePolicySubjectResponse]
    workspace_id: str
    templates: list[ResourcePolicyTemplateResponse]
    items: list[ResourcePolicyAppResponse]


class ResourcePolicyMemberResponse(ResponseModel):
    account_id: str
    name: str
    role: str
    template: PolicyTemplate | None
    actions: list[PolicyAction]
    ceiling: list[PolicyAction]


class ResourcePolicyHistoryResponse(ResponseModel):
    revision: int
    state: PolicyState
    mode: PolicyMode
    created_at: str
    actor_id: str


class ResourcePolicyDetailResponse(ResourcePolicyAppResponse):
    scope_hash: str
    workspace_id: str
    revision: int
    last_request_id: str | None
    mode: PolicyMode
    state: PolicyState
    templates: list[ResourcePolicyTemplateResponse]
    members: list[ResourcePolicyMemberResponse]
    blockers: list[str]
    history: list[ResourcePolicyHistoryResponse]


class ResourcePolicyChangeResponse(ResponseModel):
    account_id: str
    before: list[PolicyAction]
    after: list[PolicyAction]
    blocked: list[PolicyAction]


class ResourcePolicyPreviewResponse(ResponseModel):
    preview_hash: str
    blockers: list[str]
    changes: list[ResourcePolicyChangeResponse]


class ResourcePolicyRevisionResponse(ResponseModel):
    revision: int


class ResourcePolicyAccessResponse(ResponseModel):
    app_id: str
    actions: list[PolicyAction]
    controlled: bool


class ResourcePolicyBatchResponse(ResponseModel):
    items: list[ResourcePolicyAccessResponse]


class ResourcePolicyReviewResponse(ResponseModel):
    workspace_id: str
    account_id: str
    items: list[ResourcePolicyAccessResponse]


class ResourcePolicyAuditChangeResponse(ResponseModel):
    account_id: str
    before: PolicyTemplate | None
    after: PolicyTemplate | None


class ResourcePolicyAuditItemResponse(ResourcePolicyHistoryResponse):
    app_id: str
    name: str
    action: str
    previous_mode: PolicyMode | None
    previous_state: PolicyState | None
    changes: list[ResourcePolicyAuditChangeResponse]


class ResourcePolicyAuditResponse(ResponseModel):
    workspace_id: str
    has_more: bool
    items: list[ResourcePolicyAuditItemResponse]


register_schema_models(
    console_ns,
    ResourcePolicyPreviewInput,
    ResourcePolicySaveInput,
    ResourcePolicyRestoreInput,
    ResourcePolicyBatchInput,
    ResourcePolicySubjectQuery,
    ResourcePolicyReviewQuery,
    ResourcePolicyAuditQuery,
)
register_response_schema_models(
    console_ns,
    ResourcePolicyAppsResponse,
    ResourcePolicyDetailResponse,
    ResourcePolicyPreviewResponse,
    ResourcePolicyRevisionResponse,
    ResourcePolicyAccessResponse,
    ResourcePolicyBatchResponse,
    ResourcePolicyReviewResponse,
    ResourcePolicyAuditResponse,
)


@contextmanager
def _management(context: RequestContext) -> Generator[tuple[ResourcePolicyManagement, Actor]]:
    """Bind identity from admission only. Map domain failures to stable, non-sensitive HTTP responses."""
    if not SystemFeatureService.supports_resource_policy_management():
        raise Forbidden()
    try:
        yield application_services().resource_policy_management, Actor(context.active_workspace_id, context.account_id)
    except PermissionError:
        raise Forbidden() from None
    except LookupError:
        raise NotFound() from None
    except PolicyConflictError:
        raise Conflict("Access settings changed. Reload and preview again.") from None
    except PolicyInvalidError:
        raise UnprocessableEntity("Unsupported access setting or channel.") from None
    except PolicyUnavailableError:
        raise ServiceUnavailable("Access settings are unavailable.") from None


def _templates():
    """Return the fixed catalog as plain data. Each member remains capped by their workspace role."""
    return [{"template": name, "actions": sorted(actions)} for name, actions in TEMPLATE_ACTIONS.items()]


@console_ns.route(_PREFIX + "/apps")
class ResourcePolicyAppsApi(Resource):
    @console_account_admission(require_browser_session=True)
    @console_ns.response(200, "Manageable apps", console_ns.models[ResourcePolicyAppsResponse.__name__])
    def get(self, context: RequestContext):
        """List active members and manageable apps for verified workspace managers, including frozen apps."""
        with _management(context) as (service, actor):
            items = [{"app_id": key, "name": name} for key, name in service.apps(actor)]
            members = [{"account_id": key, "name": name} for key, name in service.members(actor)]
            return dump_response(
                ResourcePolicyAppsResponse,
                {
                    "workspace_id": actor.tenant_id,
                    "members": members,
                    "templates": _templates(),
                    "items": items,
                },
            )


@console_ns.route(_APP)
class ResourcePolicyDetailApi(Resource):
    @console_account_admission(require_browser_session=True)
    @console_ns.response(200, "Access settings", console_ns.models[ResourcePolicyDetailResponse.__name__])
    def get(self, context: RequestContext, app_id: UUID):
        """Return manager-only settings. Shadow shows the simulation without altering actual access."""
        with _management(context) as (service, actor):
            current, history = service.detail(actor, str(app_id))
            policy = current.policy
            templates = templates_by_member(policy, current.members)
            members = []
            for key, member in current.members.items():
                template = templates.get(key)
                actions = effective_actions(
                    role=member.role,
                    mode=policy.mode,
                    state=PolicyState.ACTIVE if policy.state == PolicyState.SHADOW else policy.state,
                    template=template,
                )
                members.append(
                    {
                        "account_id": key,
                        "name": member.name,
                        "role": member.role,
                        "template": template,
                        "actions": sorted(actions),
                        "ceiling": sorted(ROLE_ACTIONS.get(member.role, frozenset())),
                    }
                )
            return dump_response(
                ResourcePolicyDetailResponse,
                {
                    "workspace_id": actor.tenant_id,
                    "app_id": str(app_id),
                    "name": current.name,
                    "scope_hash": scope_hash(actor, str(app_id), current),
                    "revision": current.revision,
                    "last_request_id": current.last_request_id,
                    "mode": policy.mode,
                    "state": policy.state,
                    "templates": _templates(),
                    "members": members,
                    "blockers": current.blockers,
                    "history": history,
                },
            )

    @console_account_admission(require_browser_session=True)
    @console_ns.expect(console_ns.models[ResourcePolicySaveInput.__name__])
    @console_ns.response(200, "Saved revision", console_ns.models[ResourcePolicyRevisionResponse.__name__])
    def put(self, context: RequestContext, app_id: UUID):
        """Persist only a previously previewed full replacement. Conflicts require a fresh preview."""
        body = validate_payload(ResourcePolicySaveInput, console_ns.payload)
        change = Commit(body.base_revision, str(body.request_id), body.preview_hash, body.draft())
        with _management(context) as (service, actor):
            return dump_response(
                ResourcePolicyRevisionResponse, {"revision": service.commit(actor, str(app_id), change)}
            )


@console_ns.route(_APP + "/preview")
class ResourcePolicyPreviewApi(Resource):
    @console_account_admission(require_browser_session=True)
    @console_ns.expect(console_ns.models[ResourcePolicyPreviewInput.__name__])
    @console_ns.response(200, "Simulated access", console_ns.models[ResourcePolicyPreviewResponse.__name__])
    def post(self, context: RequestContext, app_id: UUID):
        """Simulate a proposed replacement or server-side snapshot without writing any revision."""
        body = validate_payload(ResourcePolicyPreviewInput, console_ns.payload)
        if body.target_revision is not None and body.bindings:
            raise UnprocessableEntity()
        proposal = Restore(body.target_revision) if body.target_revision is not None else body.draft()
        with _management(context) as (service, actor):
            result = service.preview(actor, str(app_id), body.base_revision, proposal, expected_scope=body.scope_hash)
            return dump_response(ResourcePolicyPreviewResponse, result)


@console_ns.route(_APP + "/restore")
class ResourcePolicyRestoreApi(Resource):
    @console_account_admission(require_browser_session=True)
    @console_ns.expect(console_ns.models[ResourcePolicyRestoreInput.__name__])
    @console_ns.response(200, "Restored as new revision", console_ns.models[ResourcePolicyRevisionResponse.__name__])
    def post(self, context: RequestContext, app_id: UUID):
        """Reapply a validated snapshot as a new revision. Do not accept client-supplied historical bindings."""
        body = validate_payload(ResourcePolicyRestoreInput, console_ns.payload)
        change = Commit(
            body.base_revision, str(body.request_id), body.preview_hash, Restore(body.target_revision), body.reason
        )
        with _management(context) as (service, actor):
            return dump_response(
                ResourcePolicyRevisionResponse, {"revision": service.commit(actor, str(app_id), change)}
            )


@console_ns.route(_APP + "/effective")
class ResourcePolicyEffectiveApi(Resource):
    @console_account_admission(require_browser_session=True)
    @console_ns.doc(params=query_params_from_model(ResourcePolicySubjectQuery))
    @console_ns.response(200, "Effective access", console_ns.models[ResourcePolicyAccessResponse.__name__])
    def get(self, context: RequestContext, app_id: UUID):
        """Read self by default. Only a verified manager can inspect another member's permissions."""
        query = validate_payload(ResourcePolicySubjectQuery, request.args.to_dict())
        with _management(context) as (service, actor):
            target = str(query.account_id) if query.account_id else actor.account_id
            return dump_response(ResourcePolicyAccessResponse, service.effective(actor, str(app_id), target))


@console_ns.route(_PREFIX + "/batch")
class ResourcePolicyBatchApi(Resource):
    @console_account_admission(require_browser_session=True)
    @console_ns.expect(console_ns.models[ResourcePolicyBatchInput.__name__])
    @console_ns.response(200, "Visible app actions", console_ns.models[ResourcePolicyBatchResponse.__name__])
    def post(self, context: RequestContext):
        """Return a bounded projection of the current member's visible resources only."""
        body = validate_payload(ResourcePolicyBatchInput, console_ns.payload)
        with _management(context) as (service, actor):
            items = service.batch(actor, [str(key) for key in body.app_ids])
            return dump_response(ResourcePolicyBatchResponse, {"items": items})


@console_ns.route(_PREFIX + "/review")
class ResourcePolicyReviewApi(Resource):
    @console_account_admission(require_browser_session=True)
    @console_ns.doc(params=query_params_from_model(ResourcePolicyReviewQuery))
    @console_ns.response(200, "Member access review", console_ns.models[ResourcePolicyReviewResponse.__name__])
    def get(self, context: RequestContext):
        """Return all manageable apps for one active member, or deny non-managers and unknown members."""
        query = validate_payload(ResourcePolicyReviewQuery, request.args.to_dict())
        with _management(context) as (service, actor):
            account_id = str(query.account_id)
            items = service.review(actor, account_id)
            return dump_response(
                ResourcePolicyReviewResponse,
                {"workspace_id": actor.tenant_id, "account_id": account_id, "items": items},
            )


@console_ns.route(_PREFIX + "/audit")
class ResourcePolicyAuditApi(Resource):
    @console_account_admission(require_browser_session=True)
    @console_ns.doc(params=query_params_from_model(ResourcePolicyAuditQuery))
    @console_ns.response(200, "Policy audit page", console_ns.models[ResourcePolicyAuditResponse.__name__])
    def get(self, context: RequestContext):
        """Return local policy changes for a verified manager without exposing raw snapshots."""
        query = validate_payload(ResourcePolicyAuditQuery, request.args.to_dict())
        with _management(context) as (service, actor):
            items, has_more = service.audit(
                actor,
                query.page,
                str(query.app_id) if query.app_id else None,
                str(query.actor_id) if query.actor_id else None,
            )
            return dump_response(
                ResourcePolicyAuditResponse,
                {"workspace_id": actor.tenant_id, "items": items, "has_more": has_more},
            )
