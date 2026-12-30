from unittest.mock import patch
from uuid import uuid4

import pytest
from flask import Flask, Response
from sqlalchemy.orm import Session

from controllers.console import studio_access_extend as admission
from enums.account import TenantAccountRole
from enums.creator import CreatorUserRole
from extensions.application_services.app import AppServices
from graphon.enums import WorkflowExecutionStatus
from machinery.context import RequestContext
from models.account import Account, Tenant, TenantAccountJoin
from models.dataset import AppDatasetJoin
from models.enums import WorkflowRunTriggeredFrom
from models.knowledge_fs import AppKnowledgeFSSpaceJoin, KnowledgeFSAppSpaceJoinType
from models.model import App, AppMode
from models.resource_access_extend import ResourceBindingExtend, ResourcePolicyExtend
from models.workflow import WorkflowRun, WorkflowType
from repositories.app.api_key_repository import AppApiKeyRepository
from repositories.app.console_repository import ConsoleAppRepository
from repositories.app.enterprise_app_repository import EnterpriseAppRepository
from repositories.app.export_repository import AppExportRepository
from repositories.app.studio_access_extend import check_studio_graph, lock_studio_write
from repositories.file.file_grant_repository import FileGrantRepository
from repositories.resource_policy_management_extend import _preflight
from services.app.console_service import ConsoleAppNotFoundError, _project_app
from services.app.enterprise_app_service import EnterpriseAppListParams
from services.app.studio_gateway_extend import check_model_publication, project_keys
from services.auth.api_key_contracts import ApiKeyResourceNotFoundError
from services.data_migration.entities import ExportSelection, MigrationDataError
from services.data_migration.export_service import MigrationExportService
from services.entities.app_entities import AppExportOptions, AppListParams, AppRecord, CopyAppParams
from services.entities.file_grant_entities import FileGrantContext
from services.errors.app import AppDiscoveryNotFoundError
from services.errors.base import NoPermissionError
from services.rbac.builtin import builtin_permissions
from services.resource_access_extend import TEMPLATE_ACTIONS
from services.resource_policy_management_extend import Actor
from services.workflow_service import WorkflowService
from tests.helpers.unit.model_factories import make_workflow


def _studio(session: Session) -> tuple[App, Account, ResourceBindingExtend, ResourcePolicyExtend]:
    tenant = Tenant(name="Studio")
    actor = Account(name="Editor", email="studio@example.com")
    membership = TenantAccountJoin(
        tenant_id=tenant.id, account_id=actor.id, role=TenantAccountRole.EDITOR, current=True
    )
    app = App(
        tenant_id=tenant.id,
        name="Restricted",
        mode=AppMode.WORKFLOW,
        maintainer=actor.id,
        created_by=actor.id,
        enable_api=True,
        enable_site=True,
    )
    policy = ResourcePolicyExtend(
        tenant_id=tenant.id, app_id=app.id, mode="selected", state="active", revision=1, updated_by=actor.id
    )
    rule = ResourceBindingExtend(
        tenant_id=tenant.id, app_id=app.id, account_id=actor.id, membership_id=membership.id, template="developer"
    )
    session.add_all([tenant, actor, membership, app, policy, rule])
    session.commit()
    return app, actor, rule, policy


def test_restricted_studio_route_matrix_rechecks_after_revocation(
    sqlite_session: Session, monkeypatch: pytest.MonkeyPatch
):
    resource, actor, rule, policy = _studio(sqlite_session)
    monkeypatch.setattr(admission, "current_account_with_tenant_optional", lambda: (actor, resource.tenant_id))
    server = Flask(__name__)
    server.before_request(admission.check_studio_route)
    paths = [
        ("GET", ""),
        ("GET", "/workflows/draft"),
        ("POST", "/workflows/draft"),
        ("POST", "/workflows/draft/run"),
        ("POST", "/workflows/publish"),
        ("GET", "/workflow-app-logs"),
        ("GET", "/export"),
        ("POST", "/copy"),
        ("POST", "/new-unsupported-route"),
        ("POST", "/server"),
        ("PUT", "/sync"),
        ("POST", "/api-keys"),
        ("POST", "/trigger-enable"),
        ("POST", "/site"),
        ("GET", "/workflow-log-exports"),
        ("DELETE", ""),
        ("POST", "/model-config"),
    ]
    for idx, (method, suffix) in enumerate(paths):
        converter = "resource_id" if suffix == "/api-keys" else "app_id"
        server.add_url_rule(
            "/console/api/apps/<uuid:" + converter + ">" + suffix, str(idx), lambda **_kwargs: "ok", methods=[method]
        )
    client = server.test_client()
    for template, allowed in [
        ("user", set()),
        ("developer", {0, 1, 2, 3}),
        ("publisher", {0, 4}),
        ("operator", {0, 5}),
        ("inherit", {0, 1, 2, 3, 4, 5, 6, 16}),
        ("deny", set()),
    ]:
        rule.template = template
        sqlite_session.commit()
        for index, (method, suffix) in enumerate(paths):
            response = client.open(f"/console/api/apps/{resource.id}{suffix}", method=method)
            assert response.status_code == (200 if index in allowed else 403 if allowed else 404), (template, suffix)
    policy.state = "shadow"
    sqlite_session.commit()
    assert client.post(f"/console/api/apps/{resource.id}/workflows/publish").status_code == 200
    policy.state = "active"
    rule.template = "developer"
    sqlite_session.commit()
    monkeypatch.setattr(admission, "is_admin_api_key_request", lambda _request: True)
    assert client.get(f"/console/api/apps/{resource.id}").status_code == 404


def test_summary_and_keys_withhold_model_and_site_without_elevating_rbac():
    app = AppRecord(
        id=str(uuid4()),
        name="Sample",
        mode_compatible_with_agent="chat",
        description="safe",
        desc_or_prompt="private",
        app_model_config={"pre_prompt": "private"},
        site={"code": "private"},
        tracing="private",
    )
    upstream = builtin_permissions(TenantAccountRole.EDITOR).app.default_permission_keys
    keys = project_keys(upstream, TEMPLATE_ACTIONS["publisher"])
    summary = _project_app(app, None, keys)
    assert set(keys) == {"plus.restricted", "app.acl.preview", "app.acl.view_layout", "app.acl.release_and_version"}
    assert summary.app_model_config is None
    assert summary.site is None
    assert summary.tracing is None
    assert summary.desc_or_prompt == "safe"
    assert project_keys(["app.acl.view_layout"], TEMPLATE_ACTIONS["developer"]) == [
        "plus.restricted",
        "plus.use",
        "app.acl.view_layout",
    ]
    assert _project_app(app, None, []).app_model_config == app.app_model_config
    developer = project_keys(upstream, TEMPLATE_ACTIONS["developer"])
    assert _project_app(app, None, developer).app_model_config is None
    assert _project_app(app, None, developer, detail=True).app_model_config == app.app_model_config
    with pytest.raises(ConsoleAppNotFoundError):
        _project_app(app, None, project_keys(upstream, TEMPLATE_ACTIONS["user"]))


def test_real_studio_queries_and_restricted_writes(
    sqlite_session: Session, sqlite_session_factory, app_services: AppServices
):
    resource, actor, rule, policy = _studio(sqlite_session)
    context = RequestContext("request", None, actor.id, resource.tenant_id)
    repository = ConsoleAppRepository(session_factory=sqlite_session_factory)
    legacy = App(tenant_id=resource.tenant_id, name="Legacy", mode=AppMode.WORKFLOW, enable_site=True, enable_api=True)
    sqlite_session.add(legacy)
    sqlite_session.commit()
    assert repository.list_apps(context, AppListParams()).total == 2
    assert repository.list_apps(context, AppListParams(openapi_visible=True)).total == 1
    assert repository.list_apps(context._replace(is_admin_api_key=True), AppListParams()).total == 1
    assert repository.find_visible_app(resource.id, resource.tenant_id) is None
    assert repository.find_visible_apps([resource.id]) == []
    assert "plus.restricted" in app_services.console.get(context, resource.id).permission_keys
    assert "app.acl.edit" in app_services.console.get(context, resource.id).permission_keys
    assert "app.acl.release_and_version" not in app_services.console.get(context, resource.id).permission_keys
    with pytest.raises(ApiKeyResourceNotFoundError):
        AppApiKeyRepository(session_factory=sqlite_session_factory).create_key(
            resource.tenant_id, resource.id, max_keys=5, prefix="app"
        )
    assert lock_studio_write(sqlite_session, app=resource, account_id=actor.id, action="edit")
    with pytest.raises(NoPermissionError):
        lock_studio_write(sqlite_session, app=resource, account_id=actor.id, action="publish")
    rule.template = "publisher"
    sqlite_session.commit()
    assert lock_studio_write(sqlite_session, app=resource, account_id=actor.id, action="publish")
    with pytest.raises(NoPermissionError):
        check_model_publication(sqlite_session, app=resource, account_id=actor.id, config={})
    rule.template = "inherit"
    sqlite_session.commit()
    with pytest.raises(NoPermissionError):
        check_model_publication(
            sqlite_session, app=resource, account_id=actor.id, config={"file_upload": {"enabled": True}}
        )
    with pytest.raises(NoPermissionError):
        app_services.console.copy(context, resource.id, CopyAppParams())
    with pytest.raises(NoPermissionError):
        app_services.console.export(context, resource.id, AppExportOptions(format="yaml", include_secret=True))
    rule.template = "deny"
    sqlite_session.commit()
    assert [app.id for app in repository.recent(context, AppListParams())] == [legacy.id]
    page = repository.list_apps(context, AppListParams(limit=1))
    assert page.total == 1
    assert page.data[0].id == legacy.id
    with pytest.raises(ConsoleAppNotFoundError):
        app_services.console.get(context, resource.id)
    with pytest.raises(NoPermissionError):
        lock_studio_write(sqlite_session, app=resource, account_id=actor.id, action="publish")
    policy.state = "shadow"
    sqlite_session.commit()
    assert not lock_studio_write(sqlite_session, app=resource, account_id=actor.id, action="publish")


def test_unsupported_channels_fail_closed_before_saving_or_publishing():
    check_studio_graph({"nodes": [{"data": {"type": "llm"}}]}, {})
    for kind in ("trigger-schedule", "tool", "agent", "human-input", "unknown"):
        with pytest.raises(NoPermissionError):
            check_studio_graph({"nodes": [{"data": {"type": kind}}]}, {})
    with pytest.raises(NoPermissionError):
        check_studio_graph({"nodes": []}, {"file_upload": {"enabled": True}})


def test_inner_api_and_file_grants_require_unrestricted_parent(sqlite_session: Session, sqlite_session_factory) -> None:
    resource, _, _, policy = _studio(sqlite_session)
    inner = EnterpriseAppRepository(session_factory=sqlite_session_factory, app_web_url="", service_api_url="")
    export = AppExportRepository(session_factory=sqlite_session_factory)
    grants = FileGrantRepository(session_factory=sqlite_session_factory)
    params = EnterpriseAppListParams(
        page=1, limit=20, workspace_ids=[], modes=[], name=None, sort_by="name", sort_order="asc"
    )

    def subject() -> str | None:
        return grants.get_or_create_subject(
            tenant_id=resource.tenant_id,
            app_id=resource.id,
            session_id="session",
            external_user_id="user",
            is_anonymous=False,
        )

    migration = MigrationExportService()
    selection = ExportSelection(source_tenant_name="Studio", app_ids=[resource.id])
    with pytest.raises(MigrationDataError):
        migration._selected_apps(resource.tenant_id, selection, session=sqlite_session)
    with pytest.raises(MigrationDataError):
        migration._selected_apps(
            resource.tenant_id,
            ExportSelection(source_tenant_name="Studio", app_ids=[], export_all_apps=True),
            session=sqlite_session,
        )
    assert inner.list_apps(params).total == 0
    assert inner.get_app(resource.id) is None
    with pytest.raises(AppDiscoveryNotFoundError):
        export.load_export_data(app_id=resource.id, tenant_id=None, options=AppExportOptions())
    assert subject() is None
    policy.state = "shadow"
    sqlite_session.commit()
    assert migration._selected_apps(resource.tenant_id, selection, session=sqlite_session) == [resource]
    assert inner.list_apps(params).total == 1
    user_id = subject()
    assert user_id is not None
    identity = FileGrantContext(resource.tenant_id, resource.id, user_id)
    assert grants.subject_exists(identity)
    policy.state = "active"
    sqlite_session.commit()
    assert subject() is None
    assert not grants.subject_exists(identity)
    assert grants.get_end_user(identity) is None


def test_preflight_checks_existing_file_variables_and_knowledge_bindings(sqlite_session: Session) -> None:
    resource, actor, _, _ = _studio(sqlite_session)
    subject = Actor(tenant_id=resource.tenant_id, account_id=actor.id)
    draft = make_workflow(app_id=resource.id, tenant_id=resource.tenant_id)
    sqlite_session.add(draft)
    sqlite_session.commit()
    assert not _preflight(sqlite_session, subject, resource.id)
    draft._conversation_variables = "[]"
    sqlite_session.commit()
    assert not _preflight(sqlite_session, subject, resource.id)
    draft._conversation_variables = '[{"value_type":"file"}]'
    sqlite_session.commit()
    assert _preflight(sqlite_session, subject, resource.id) == ("file",)
    draft._conversation_variables = '{"example":{"value_type":"array[file]"}}'
    sqlite_session.commit()
    assert _preflight(sqlite_session, subject, resource.id) == ("file",)
    draft._conversation_variables = "{}"
    binding = AppDatasetJoin(app_id=resource.id, dataset_id=str(uuid4()))
    sqlite_session.add(binding)
    sqlite_session.commit()
    assert _preflight(sqlite_session, subject, resource.id) == ("tool",)
    sqlite_session.delete(binding)
    sqlite_session.add(
        AppKnowledgeFSSpaceJoin(
            app_id=resource.id,
            tenant_id=resource.tenant_id,
            control_space_id=str(uuid4()),
            join_type=KnowledgeFSAppSpaceJoinType.WORKFLOW,
        )
    )
    sqlite_session.commit()
    assert _preflight(sqlite_session, subject, resource.id) == ("tool",)


def test_draft_inspector_is_bound_to_the_actors_debug_run_and_rechecks_every_event(
    sqlite_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    resource, actor, rule, policy = _studio(sqlite_session)
    run = WorkflowRun(
        tenant_id=resource.tenant_id,
        app_id=resource.id,
        workflow_id=str(uuid4()),
        type=WorkflowType.WORKFLOW,
        version="draft",
        status=WorkflowExecutionStatus.RUNNING,
        created_by_role=CreatorUserRole.ACCOUNT,
        created_by=actor.id,
        triggered_from=WorkflowRunTriggeredFrom.APP_RUN,
    )
    sqlite_session.add(run)
    sqlite_session.commit()
    monkeypatch.setattr(admission, "current_account_with_tenant_optional", lambda: (actor, resource.tenant_id))
    server = Flask(__name__)
    server.before_request(admission.check_studio_route)
    server.after_request(admission.guard_studio_stream)

    @server.get("/console/api/apps/<uuid:app_id>/workflows/draft/runs/<uuid:run_id>/node-outputs/events")
    @server.get("/console/api/apps/<uuid:app_id>/workflows/published/runs/<uuid:run_id>/node-outputs/events")
    def stream(**_kwargs):
        return Response(iter(["first", "second"]), mimetype="text/event-stream")

    @server.post("/console/api/apps/<uuid:app_id>/workflows/draft/run")
    def debug(**_kwargs):
        return Response(iter(["first", "second"]), mimetype="text/event-stream")

    client = server.test_client()
    path = f"/console/api/apps/{resource.id}/workflows/draft/runs/{run.id}/node-outputs/events"
    assert client.get(path).status_code == 404
    run.triggered_from = WorkflowRunTriggeredFrom.DEBUGGING
    run.created_by = str(uuid4())
    sqlite_session.commit()
    assert client.get(path).status_code == 404
    run.created_by = actor.id
    sqlite_session.commit()
    debug_path = f"/console/api/apps/{resource.id}/workflows/draft/run"
    assert client.post(debug_path, json={"files": [{"id": "file"}]}).status_code == 403
    assert (
        client.post(debug_path, json={"model_config": {"agent_mode": {"tools": [{"id": "tool"}]}}}).status_code == 403
    )
    assert (
        client.post(
            debug_path,
            json={"model_config": {"dataset_configs": {"datasets": {"datasets": [{"dataset": {"id": "dataset"}}]}}}},
        ).status_code
        == 403
    )
    for open_response in (client.get(path), client.post(debug_path)):
        events = iter(open_response.response)
        assert next(events) == b"first"
        rule.template = "deny"
        sqlite_session.commit()
        assert list(events) == []
        rule.template = "developer"
        sqlite_session.commit()
    policy.state = "shadow"
    sqlite_session.commit()
    published = client.get(path.replace("draft", "published"))
    events = iter(published.response)
    assert next(events) == b"first"
    policy.state = "active"
    sqlite_session.commit()
    assert list(events) == []


def test_developer_loads_and_saves_a_normal_workflow_until_permission_changes(
    sqlite_session: Session, sqlite_session_factory
) -> None:
    resource, actor, rule, _ = _studio(sqlite_session)
    service = WorkflowService(sqlite_session_factory)
    start_data = {"type": "start", "title": "Start", "variables": []}
    graph = {
        "nodes": [
            {"id": "start", "data": start_data},
            {"id": "end", "data": {"type": "end", "title": "End", "outputs": []}},
        ],
        "edges": [],
    }

    def save(version: str | None):
        return service.sync_draft_workflow(
            app_model=resource,
            graph=graph,
            features={"retriever_resource": {"enabled": True}, "file_upload": {"enabled": False}},
            unique_hash=version,
            account=actor,
            environment_variables=[],
            conversation_variables=[],
            session=sqlite_session,
        )

    with patch("services.workflow_service.app_draft_workflow_was_synced"):
        draft = save(None)
        assert service.get_draft_workflow(resource, session=sqlite_session) is draft
        start_data["title"] = "Input"
        assert save(draft.unique_hash).graph_dict == graph
        rule.template = "reviewer"
        sqlite_session.commit()
        with pytest.raises(NoPermissionError):
            save(draft.unique_hash)
