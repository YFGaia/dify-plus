"""Apply the Studio restriction to both legacy and current Console resource handlers."""

from collections.abc import Iterator
from uuid import UUID

from flask import Response, g, request
from werkzeug.exceptions import Forbidden, NotFound, ServiceUnavailable

from controllers.console import bp
from libs.login import current_account_with_tenant_optional
from libs.token import is_admin_api_key_request
from services.app.studio_gateway_extend import StudioStream, studio_actions
from services.resource_policy_management_extend import PolicyUnavailableError, model_config_blockers

# Keys are Flask's registered URL templates, never caller-provided URL fragments.
# Anything absent (including new routes, raw logs, old exports, agents, machines
# and third-party integrations) is unavailable on an actively restricted app.
_STUDIO_ACTIONS = {
    "GET": {
        "": "view",
        "/workflows/draft": "edit",
        "/workflows/publish": "edit",
        "/workflows": "edit",
        "/workflows/default-workflow-block-configs": "edit",
        "/workflows/default-workflow-block-configs/<string:block_type>": "edit",
        "/workflows/draft/variables": "debug",
        "/workflows/draft/nodes/<string:node_id>/variables": "debug",
        "/workflows/draft/variables/<uuid:variable_id>": "debug",
        "/workflows/draft/system-variables": "debug",
        "/workflows/draft/conversation-variables": "edit",
        "/workflows/draft/environment-variables": "edit",
        "/workflows/draft/nodes/<string:node_id>/last-run": "debug",
        "/workflows/draft/runs/<uuid:run_id>/node-outputs": "debug",
        "/workflows/draft/runs/<uuid:run_id>/node-outputs/<string:node_id>": "debug",
        "/workflows/draft/runs/<uuid:run_id>/node-outputs/events": "debug",
        "/workflows/draft/runs/<uuid:run_id>/node-outputs/<string:node_id>/<string:output_name>/preview": "debug",
        "/triggers": "edit",
        "/workflow-app-logs": "logs",
        "/workflow-runs/count": "logs",
        "/advanced-chat/workflow-runs/count": "logs",
        "/statistics/average-response-time": "logs",
        "/statistics/average-session-interactions": "logs",
        "/statistics/daily-conversations": "logs",
        "/statistics/daily-end-users": "logs",
        "/statistics/daily-messages": "logs",
        "/statistics/token-costs": "logs",
        "/statistics/tokens-per-second": "logs",
        "/statistics/user-satisfaction-rate": "logs",
        "/workflow/statistics/average-app-interactions": "logs",
        "/workflow/statistics/daily-conversations": "logs",
        "/workflow/statistics/daily-terminals": "logs",
        "/workflow/statistics/token-costs": "logs",
        "/export": "export",
    },
    "POST": {
        "/star": "view",
        "/name": "edit",
        "/icon": "edit",
        "/workflows/draft": "edit",
        "/workflows/draft/features": "edit",
        "/workflows/draft/conversation-variables": "edit",
        "/workflows/draft/environment-variables": "edit",
        "/workflows/<string:workflow_id>/restore": "edit",
        "/workflows/draft/test-credentials/preflight": "debug",
        "/workflows/draft/run": "debug",
        "/workflows/draft/nodes/<string:node_id>/run": "debug",
        "/workflows/draft/iteration/nodes/<string:node_id>/run": "debug",
        "/workflows/draft/loop/nodes/<string:node_id>/run": "debug",
        "/advanced-chat/workflows/draft/run": "debug",
        "/advanced-chat/workflows/draft/iteration/nodes/<string:node_id>/run": "debug",
        "/advanced-chat/workflows/draft/loop/nodes/<string:node_id>/run": "debug",
        "/advanced-chat/workflows/draft/conversations/workspaces/retire": "debug",
        "/workflow-runs/tasks/<string:task_id>/stop": "debug",
        "/chat-messages": "debug",
        "/chat-messages/<string:task_id>/stop": "debug",
        "/completion-messages": "debug",
        "/completion-messages/<string:task_id>/stop": "debug",
        "/workflows/publish": "publish",
        "/model-config": "publish",
    },
    "PUT": {"": "edit", "/workflows/draft/variables/<uuid:variable_id>/reset": "debug"},
    "PATCH": {"/workflows/draft/variables/<uuid:variable_id>": "debug"},
    "DELETE": {
        "/star": "view",
        "/workflows/draft/variables": "debug",
        "/workflows/draft/nodes/<string:node_id>/variables": "debug",
        "/workflows/draft/variables/<uuid:variable_id>": "debug",
    },
}


def check_studio_access(
    *, tenant_id: str, account_id: str, app_id: str, action: str, require_edit: bool = False
) -> bool:
    """Require visibility plus the requested action. Return whether to apply restricted projections.

    Callers must still apply the original tenant, subject, role and object ownership predicates.
    """
    try:
        canonical_id = str(UUID(app_id))
    except ValueError:
        canonical_id = app_id
    try:
        actions = studio_actions(tenant_id=tenant_id, account_id=account_id, app_ids=[canonical_id]).get(canonical_id)
    except PolicyUnavailableError as error:
        raise ServiceUnavailable() from error
    if actions is None:
        return False
    if "view" not in actions or is_admin_api_key_request(request):
        raise NotFound()
    if action not in actions or (require_edit and "edit" not in actions):
        raise Forbidden()
    return True


@bp.before_request
def check_studio_route() -> None:
    """Guard matched Studio app routes. The separate recovery and Explore routes own their own admission."""
    if not request.url_rule or not request.view_args or request.method == "OPTIONS":
        return
    rule = request.url_rule.rule.removeprefix("/console/api")
    if not rule.startswith("/apps/"):
        return
    app_id = request.view_args.get("app_id") or request.view_args.get("resource_id")
    if app_id is None:
        return
    account, tenant_id = current_account_with_tenant_optional()
    if account is not None and tenant_id:
        method = "GET" if request.method == "HEAD" else request.method
        suffix = rule.removeprefix("/apps/<uuid:app_id>")
        action = _STUDIO_ACTIONS.get(method, {}).get(suffix, "machine")
        g.studio_restricted = check_studio_access(
            tenant_id=tenant_id,
            account_id=account.id,
            app_id=str(app_id),
            action=action,
            require_edit=suffix == "/model-config",
        )
        scope = StudioStream(
            tenant_id,
            str(app_id),
            None if is_admin_api_key_request(request) else account.id,
            action,
            str(request.view_args["run_id"]) if "run_id" in request.view_args else None,
        )
        g.studio_stream = scope
        if g.studio_restricted and scope.run_id and not scope.allowed():
            raise NotFound()
        if g.studio_restricted and method in {"POST", "PATCH", "PUT"} and request.data:
            # Dify sends autosaves as JSON, including text/plain unload beacons.
            body = request.get_json(force=True, silent=True)
            if isinstance(body, dict) and (
                body.get("files")
                or model_config_blockers(body)
                or model_config_blockers(body.get("model_config") or {})
            ):
                raise Forbidden()


@bp.after_request
def guard_studio_stream(response: Response) -> Response:
    """Recheck all Studio streams, including those started before activation or freezing."""
    scope: StudioStream | None = g.get("studio_stream")
    if scope is None:
        return response
    if response.mimetype != "text/event-stream":
        if response.status_code == 200 and scope.action in {"debug", "export"} and not scope.allowed():
            response.close()
            return Response(status=404)
        return response
    stream = response.response

    def authorized() -> Iterator[bytes]:
        try:
            for chunk in stream:
                if not scope.allowed():
                    return
                yield chunk.encode() if isinstance(chunk, str) else chunk
        finally:
            close = getattr(stream, "close", None)
            if close is not None:
                close()

    response.response = authorized()
    return response
