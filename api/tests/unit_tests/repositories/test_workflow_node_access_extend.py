from collections.abc import Callable

from sqlalchemy import Engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from core.app.entities.app_invoke_entities import InvokeFrom, UserFrom
from enums import WorkflowKind
from models.account import TenantAccountJoin, TenantAccountRole
from models.resource_access_extend import ResourcePolicyExtend
from models.workflow_account_extend import WorkflowRunAccountExtend
from repositories.workflow_node_access_extend import workflow_node_access
from services.webapp_actor_extend import admitted_webapp_actor
from tests.helpers.unit.model_factories import make_account, make_app, make_end_user, make_tenant, make_workflow


def test_web_dispatch_uses_original_actor_and_one_fresh_policy_read_per_subsequent_task(
    sqlite_engine: Engine, sqlite_session: Session
) -> None:
    workflow = make_workflow()
    account = make_account()
    user = make_end_user(app_id=workflow.app_id, is_anonymous=False)
    user.account_id = account.id
    member = TenantAccountJoin(
        tenant_id=workflow.tenant_id, account_id=account.id, role=TenantAccountRole.NORMAL, current=True
    )
    policy = ResourcePolicyExtend(
        tenant_id=workflow.tenant_id,
        app_id=workflow.app_id,
        mode="all",
        state="active",
        revision=1,
        updated_by=account.id,
    )
    owner = WorkflowRunAccountExtend(
        tenant_id=workflow.tenant_id, app_id=workflow.app_id, workflow_run_id="run", from_account_id=account.id
    )
    sqlite_session.add_all([make_tenant(), make_app(), account, user, member, policy, owner])
    sqlite_session.commit()

    def guard(run_id: str, source: InvokeFrom = InvokeFrom.WEB_APP) -> Callable[[], bool]:
        check = workflow_node_access(
            workflow=workflow, source=source, user_id=user.id, user_from=UserFrom.END_USER, run_id=run_id
        )
        assert check is not None
        return check

    with admitted_webapp_actor(workflow.app_id, user.id, account.id):
        assert not guard("legacy-run")()
        assert not guard("run", InvokeFrom.SERVICE_API)()
    with admitted_webapp_actor(workflow.app_id, user.id, "unrelated-resumer"):
        check = guard("run")
        assert check()
    statements: list[str] = []
    event.listen(sqlite_engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    assert check()
    assert len(statements) == 1
    assert isinstance(sqlite_engine.pool, QueuePool)
    assert sqlite_engine.pool.checkedout() == 0
    member.current = False
    sqlite_session.commit()
    assert not check()
    member.current = True
    user.account_id = None
    sqlite_session.commit()
    assert not check()
    assert not guard("run")()


def test_snippets_do_not_lookup_virtual_application_ids() -> None:
    assert (
        workflow_node_access(
            workflow=make_workflow(kind=WorkflowKind.SNIPPET),
            source=InvokeFrom.DEBUGGER,
            user_id="debugger",
            user_from=UserFrom.ACCOUNT,
            run_id=None,
        )
        is None
    )
