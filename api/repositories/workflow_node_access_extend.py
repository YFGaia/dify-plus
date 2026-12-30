"""Bind the actual parent workflow and original execution actor to its ready queue."""

from collections.abc import Callable

from core.app.entities.app_invoke_entities import InvokeFrom, UserFrom
from core.db.session_factory import session_factory
from enums import WorkflowKind
from models.workflow import Workflow
from repositories.resource_execution_extend import ExecutionAccess
from services.workflow_run_account_extend import get_workflow_run_account_id


def workflow_node_access(
    *, workflow: Workflow, source: InvokeFrom, user_id: str, user_from: UserFrom, run_id: str | None
) -> Callable[[], bool] | None:
    """Recheck work before each dispatch, without a grant cache or a connection held across nodes.

    Snippets use a virtual app ID. WebApp ownership is immutable per run and is persisted
    synchronously on graph start, before the engine starts acquiring tasks.
    """
    if workflow.resolved_kind == WorkflowKind.SNIPPET:
        return None
    tenant_id, app_id = workflow.tenant_id, workflow.app_id
    actor = user_id if user_from == UserFrom.ACCOUNT and source in {InvokeFrom.DEBUGGER, InvokeFrom.EXPLORE} else None
    access = ExecutionAccess(tenant_id, app_id, source, actor)
    web_run = source == InvokeFrom.WEB_APP and user_from == UserFrom.END_USER and run_id is not None

    def allowed() -> bool:
        """Acquire a fresh session per task. The queue handles failures by terminating the run."""
        nonlocal access, web_run
        with session_factory.create_session() as session:
            if web_run and run_id:
                original = get_workflow_run_account_id(
                    session, workflow_run_id=run_id, tenant_id=tenant_id, app_id=app_id
                )
                access = ExecutionAccess(tenant_id, app_id, source, original, web_end_user_id=user_id)
                web_run = False
            return access.allowed(session)

    return allowed
