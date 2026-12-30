"""Exercise app policy writes through the real repository against the isolated unit-test database."""

from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from enums.account import TenantAccountRole
from enums.creator import CreatorUserRole
from graphon.enums import WorkflowExecutionStatus
from models.account import Account, Tenant, TenantAccountJoin
from models.enums import ApiTokenType, WorkflowRunTriggeredFrom
from models.model import ApiToken, App, AppMode, AppModelConfig, InstalledApp, RecommendedApp
from models.model_extend import AppExtend
from models.resource_access_extend import ResourceBindingExtend, ResourcePolicyEventExtend, ResourcePolicyExtend
from models.workflow import Workflow, WorkflowRun, WorkflowType
from repositories.resource_policy_management_extend import ResourcePolicyManagementRepository
from services.resource_policy_management_extend import (
    Actor,
    Commit,
    Draft,
    PolicyConflictError,
    PolicyInvalidError,
    PolicyMode,
    PolicyRestoreReason,
    PolicyState,
    PolicyTemplate,
    PolicyUnavailableError,
    Preview,
    ResourcePolicyManagement,
    Restore,
    graph_blockers,
    model_config_blockers,
    scope_hash,
)
from tests.helpers.unit.model_factories import make_end_user, make_upload_file

type Workspace = tuple[ResourcePolicyManagement, Actor, Actor, str, str]


@pytest.fixture
def workspace(sqlite_session_factory: sessionmaker[Session]) -> Workspace:
    """Seed an active admin, an ordinary member and a second workspace with a separate app."""
    with sqlite_session_factory.begin() as session:
        tenant, foreign = Tenant(name="Local"), Tenant(name="Other")
        admin = Account(name="Manager", email="admin@example.test")
        member = Account(name="Member", email="member@example.test")
        local = App(name="Local", mode=AppMode.CHAT, tenant_id=tenant.id, enable_site=True, enable_api=True)
        remote = App(name="Other", mode=AppMode.CHAT, tenant_id=foreign.id, enable_site=True, enable_api=True)
        session.add_all([admin, member, tenant, foreign, local, remote])
        for account, role in ((admin, TenantAccountRole.ADMIN), (member, TenantAccountRole.NORMAL)):
            session.add(TenantAccountJoin(tenant_id=tenant.id, account_id=account.id, role=role, current=True))
        actor = Actor(tenant.id, admin.id)
        guest = Actor(tenant.id, member.id)
        ids = local.id, remote.id
    service = ResourcePolicyManagement(ResourcePolicyManagementRepository(sqlite_session_factory))
    return service, actor, guest, *ids


def preview_current(
    service: ResourcePolicyManagement, actor: Actor, app_id: str, revision: int, draft: Draft | Restore
) -> Preview:
    """Use the roster from a fresh detail read unless testing concurrent edits."""
    current, _ = service.detail(actor, app_id)
    return service.preview(actor, app_id, revision, draft, expected_scope=scope_hash(actor, app_id, current))


def proposed(
    service: ResourcePolicyManagement, actor: Actor, app_id: str, revision: int, draft: Draft | Restore
) -> Commit:
    """Build a unique write for the exact revision and authoritative preview under test."""
    preview = preview_current(service, actor, app_id, revision, draft)
    return Commit(
        revision,
        str(uuid4()),
        preview.preview_hash,
        draft,
        PolicyRestoreReason.ROLLBACK if isinstance(draft, Restore) else None,
    )


def test_role_ceiling_and_idempotent_commit(
    workspace: Workspace, sqlite_session_factory: sessionmaker[Session]
) -> None:
    """One change appends one event, and a manager can recover even without content access."""
    service, actor, guest, app_id, remote = workspace
    assert service.apps(actor) == [(app_id, "Local")]
    current, history = service.detail(actor, app_id)
    assert current.revision == 0
    assert current.policy.state == "shadow"
    assert history == []
    draft = Draft(PolicyMode.SELECTED, PolicyState.ACTIVE, ((guest.account_id, PolicyTemplate.DEVELOPER),))
    preview = preview_current(service, actor, app_id, 0, draft)
    change = next(item for item in preview.changes if item.account_id == guest.account_id)
    assert change.after == ["use"]
    assert "edit" in change.blocked
    cmd = Commit(0, str(uuid4()), preview.preview_hash, draft)
    assert service.commit(actor, app_id, cmd) == 1
    assert service.commit(actor, app_id, cmd) == 1
    assert service.batch(actor, [app_id, remote]) == []
    assert service.effective(actor, app_id, guest.account_id).actions == ["use"]
    with pytest.raises(PolicyConflictError):
        service.commit(actor, app_id, replace(cmd, preview_hash="0" * 64))
    with pytest.raises(PolicyConflictError):
        service.commit(actor, app_id, replace(cmd, request_id=str(uuid4())))
    current, history = service.detail(actor, app_id)
    assert current.last_request_id == cmd.request_id
    assert len(history) == 1
    with sqlite_session_factory() as session:
        assert session.scalars(select(ResourcePolicyEventExtend)).one().revision == 1
        assert session.scalars(select(ResourceBindingExtend)).one().account_id == guest.account_id


def test_workspace_and_privilege_boundary(workspace: Workspace) -> None:
    """A foreign app or non-administrator cannot read policy data or simulate another account."""
    service, actor, guest, app_id, remote = workspace
    with pytest.raises(PermissionError):
        service.detail(guest, app_id)
    with pytest.raises(PermissionError):
        service.effective(guest, app_id, actor.account_id)
    with pytest.raises(LookupError):
        service.detail(actor, remote)
    with pytest.raises(PolicyConflictError):
        preview_current(
            service, actor, app_id, 0, Draft(PolicyMode.ALL, PolicyState.ACTIVE, ((str(uuid4()), PolicyTemplate.USER),))
        )


def test_shadow_freeze_restore_and_rejoin(workspace: Workspace, sqlite_session_factory: sessionmaker[Session]) -> None:
    """Active policies cannot return to shadow, and restore validates original membership IDs."""
    service, actor, guest, app_id, _ = workspace
    draft = Draft(PolicyMode.SELECTED, PolicyState.ACTIVE, ((guest.account_id, PolicyTemplate.USER),))
    assert service.commit(actor, app_id, proposed(service, actor, app_id, 0, draft)) == 1
    with pytest.raises(PolicyInvalidError):
        preview_current(service, actor, app_id, 1, replace(draft, state=PolicyState.SHADOW))
    freeze = replace(draft, state=PolicyState.FROZEN)
    assert service.commit(actor, app_id, proposed(service, actor, app_id, 1, freeze)) == 2
    restore = proposed(service, actor, app_id, 2, Restore(1))
    assert service.commit(actor, app_id, restore) == 3
    with sqlite_session_factory() as session:
        event = session.scalars(select(ResourcePolicyEventExtend).where(ResourcePolicyEventExtend.revision == 3)).one()
        assert event.after_snapshot["reason"] == "rollback"
        assert event.after_snapshot["affected_members"] == 1
    current, _ = service.detail(actor, app_id)
    old_scope = scope_hash(actor, app_id, current)
    pending = proposed(service, actor, app_id, 3, freeze)
    with sqlite_session_factory.begin() as session:
        session.execute(delete(TenantAccountJoin).where(TenantAccountJoin.account_id == guest.account_id))
        session.add(TenantAccountJoin(tenant_id=guest.tenant_id, account_id=guest.account_id, current=True))
    with pytest.raises(PolicyConflictError):
        service.commit(actor, app_id, pending)
    with pytest.raises(PolicyConflictError):
        service.preview(actor, app_id, 3, draft, expected_scope=old_scope)
    with pytest.raises(PolicyConflictError):
        preview_current(service, actor, app_id, 3, Restore(1))
    assert service.effective(actor, app_id, guest.account_id).actions == []


def test_audit_failure_rolls_back_policy_and_bindings(
    workspace: Workspace,
    sqlite_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Inject an adapter failure while staging the audit event. No partial state may survive."""
    service, actor, guest, app_id, _ = workspace
    draft = Draft(PolicyMode.SELECTED, PolicyState.ACTIVE, ((guest.account_id, PolicyTemplate.USER),))
    cmd = proposed(service, actor, app_id, 0, draft)
    original = Session.add

    def fail_audit(self: Session, instance: object, *, _warn: bool = True) -> None:
        """Fail only audit inserts and delegate all unrelated inserts."""
        if isinstance(instance, ResourcePolicyEventExtend):
            raise OperationalError("audit", {}, ValueError())
        original(self, instance, _warn=_warn)

    monkeypatch.setattr(Session, "add", fail_audit)
    with pytest.raises(PolicyUnavailableError):
        service.commit(actor, app_id, cmd)
    assert cmd.request_id in caplog.text
    with sqlite_session_factory() as session:
        for table in (ResourceBindingExtend, ResourcePolicyExtend, ResourcePolicyEventExtend):
            assert session.scalar(select(table)) is None


def test_preflight_rechecks_dependencies_and_allows_freezing(
    workspace: Workspace, sqlite_session_factory: sessionmaker[Session]
) -> None:
    """A newly discovered key invalidates old previews. Shadow and emergency freeze remain available."""
    service, actor, guest, app_id, _ = workspace
    draft = Draft(PolicyMode.SELECTED, PolicyState.ACTIVE, ())
    pending = proposed(service, actor, app_id, 0, draft)
    with sqlite_session_factory.begin() as session:
        session.execute(insert(AppExtend).values(app_id=app_id, webapp_auth_enabled=False))
        session.add_all(
            [
                ApiToken(app_id=app_id, type=ApiTokenType.APP, token="synthetic"),
                InstalledApp(tenant_id=str(uuid4()), app_id=app_id, app_owner_tenant_id=actor.tenant_id),
                RecommendedApp(
                    app_id=app_id, description={}, copyright="", privacy_policy="", category="", is_listed=False
                ),
                Workflow(
                    tenant_id=actor.tenant_id,
                    app_id=app_id,
                    type=WorkflowType.WORKFLOW,
                    version="draft",
                    graph='{"nodes":[{"data":{"type":"human-input-v2"}}]}',
                    _features="{}",
                    created_by=actor.account_id,
                ),
                AppModelConfig(
                    app_id=app_id, agent_mode='{"tools":[{"id":"synthetic"}]}', file_upload='{"image":{"enabled":true}}'
                ),
            ]
        )
    with pytest.raises(PolicyConflictError):
        service.commit(actor, app_id, pending)
    result = preview_current(service, actor, app_id, 0, draft)
    assert set(result.blockers) == {"api_key", "anonymous", "cross_workspace", "template", "trigger", "tool", "file"}
    with pytest.raises(PolicyInvalidError):
        service.commit(actor, app_id, proposed(service, actor, app_id, 0, draft))
    shadow = replace(draft, state=PolicyState.SHADOW)
    assert service.commit(actor, app_id, proposed(service, actor, app_id, 0, shadow)) == 1
    assert not service.effective(actor, app_id, actor.account_id).controlled
    freeze = replace(draft, state=PolicyState.FROZEN)
    assert service.commit(actor, app_id, proposed(service, actor, app_id, 1, freeze)) == 2
    with sqlite_session_factory() as session:
        events = session.scalars(select(ResourcePolicyEventExtend).order_by(ResourcePolicyEventExtend.revision)).all()
        assert [e.after_snapshot["affected_members"] for e in events] == [0, 2]
        assert all("synthetic" not in str(event.after_snapshot) for event in events)


def test_stale_role_or_workspace_blocks_commit(
    workspace: Workspace, sqlite_session_factory: sessionmaker[Session]
) -> None:
    """Changing membership roles after preview never reuses an old administrator approval."""
    service, actor, guest, app_id, _ = workspace
    draft = Draft(PolicyMode.ALL, PolicyState.ACTIVE, ())
    cmd = proposed(service, actor, app_id, 0, draft)
    with sqlite_session_factory.begin() as session:
        session.execute(
            update(TenantAccountJoin)
            .where(TenantAccountJoin.account_id == guest.account_id)
            .values(role=TenantAccountRole.EDITOR)
        )
    with pytest.raises(PolicyConflictError):
        service.commit(actor, app_id, cmd)
    for values in ({"current": False}, {"current": True, "role": TenantAccountRole.EDITOR}):
        with sqlite_session_factory.begin() as session:
            session.execute(
                update(TenantAccountJoin).where(TenantAccountJoin.account_id == actor.account_id).values(**values)
            )
        with pytest.raises(PermissionError):
            service.commit(actor, app_id, cmd)


def test_reject_invalid_bindings_and_orphaned_rows(
    workspace: Workspace, sqlite_session_factory: sessionmaker[Session]
) -> None:
    """Ambiguous bindings and a vanished current policy are never treated as inherited access."""
    service, actor, guest, app_id, _ = workspace
    rule = (guest.account_id, PolicyTemplate.USER)
    for mode, entries in ((PolicyMode.INHERIT, (rule,)), (PolicyMode.ALL, (rule, rule))):
        with pytest.raises(PolicyInvalidError):
            preview_current(service, actor, app_id, 0, Draft(mode, PolicyState.ACTIVE, entries))
    draft = Draft(PolicyMode.SELECTED, PolicyState.ACTIVE, ())
    service.commit(actor, app_id, proposed(service, actor, app_id, 0, draft))
    with sqlite_session_factory.begin() as session:
        session.execute(delete(ResourcePolicyExtend).where(ResourcePolicyExtend.app_id == app_id))
    with pytest.raises(PolicyUnavailableError):
        service.detail(actor, app_id)
    assert service.batch(actor, [app_id]) == []
    [review] = service.review(actor, guest.account_id)
    assert review.controlled
    assert review.actions == []


@pytest.mark.parametrize(
    ("kind", "blocker"),
    [
        ("start", None),
        ("llm", None),
        ("end", None),
        ("agent-v2", "agent"),
        ("tool", "tool"),
        ("human-input", "trigger"),
        ("human-input-v2", "trigger"),
        ("trigger-plugin", "trigger"),
        ("http-request", "tool"),
        ("new-unsupported-node", "tool"),
    ],
)
def test_preflight_node_allowlist(kind: str, blocker: str | None) -> None:
    """Only supported node types are permitted in a restricted application."""
    result = graph_blockers({"nodes": [{"data": {"type": kind}}]}, {})
    assert result == ({blocker} if blocker else set())


def test_preflight_file_forms_and_unreadable_graphs() -> None:
    """File references and invalid configuration fail closed, including historical serialized forms."""
    graph = '{"nodes":[{"data":{"type":"start","variables":[{"type":"file-list"}]}}]}'
    assert graph_blockers(graph, {}) == {"file"}
    assert graph_blockers({"nodes": []}, {"file_upload": {"enabled": True}}) == {"file"}
    assert graph_blockers("invalid", {}) == {"tool"}
    assert model_config_blockers({"user_input_form": [{"file": {"label": "input"}}]}) == {"file"}
    assert not model_config_blockers({"file_upload": {"image": {"enabled": False}}})


def test_historical_file_risk_is_scoped_and_redacted(
    workspace: Workspace, sqlite_session_factory: sessionmaker[Session]
) -> None:
    """Even if a graph is deleted, a signed historical file result prevents unsafe activation."""
    service, actor, _, app_id, _ = workspace
    with sqlite_session_factory.begin() as session:
        session.add(
            WorkflowRun(
                tenant_id=actor.tenant_id,
                app_id=app_id,
                workflow_id=str(uuid4()),
                type=WorkflowType.WORKFLOW,
                triggered_from=WorkflowRunTriggeredFrom.APP_RUN,
                version="1",
                graph="{}",
                inputs="{}",
                outputs='{"url":"/files/synthetic/file-preview?sign=synthetic"}',
                status=WorkflowExecutionStatus.SUCCEEDED,
                created_by_role=CreatorUserRole.ACCOUNT,
                created_by=actor.account_id,
            )
        )
    current, history = service.detail(actor, app_id)
    assert current.blockers == ("file",)
    assert "synthetic" not in str(current)
    assert history == []


def test_pending_upload_scoped_to_an_app_end_user(
    workspace: Workspace, sqlite_session_factory: sessionmaker[Session]
) -> None:
    """A pending upload is associated via its end-user owner even before the first message is sent."""
    service, actor, _, app_id, _ = workspace
    with sqlite_session_factory.begin() as session:
        end_user = make_end_user(tenant_id=actor.tenant_id, app_id=app_id)
        session.add_all(
            [
                end_user,
                make_upload_file(
                    tenant_id=actor.tenant_id, created_by_role=CreatorUserRole.END_USER, created_by=end_user.id
                ),
            ]
        )
    assert service.detail(actor, app_id)[0].blockers == ("file",)


def test_review_covers_denials_and_batches(workspace: Workspace, sqlite_session_factory: sessionmaker[Session]) -> None:
    """A manager sees the whole local catalog; a stale membership cannot receive a review."""
    service, actor, guest, app_id, remote = workspace
    draft = Draft(PolicyMode.SELECTED, PolicyState.ACTIVE, ())
    service.commit(actor, app_id, proposed(service, actor, app_id, 0, draft))
    with sqlite_session_factory.begin() as session:
        session.add_all(
            App(name=f"Review {i}", mode=AppMode.CHAT, tenant_id=actor.tenant_id, enable_site=False, enable_api=False)
            for i in range(100)
        )
    items = service.review(actor, guest.account_id)
    assert len(items) == 101
    assert items[0].app_id == app_id
    assert items[0].actions == []
    assert items[0].controlled
    assert all(item.app_id != remote and item.actions == ["use"] and not item.controlled for item in items[1:])
    with sqlite_session_factory.begin() as session:
        session.execute(delete(TenantAccountJoin).where(TenantAccountJoin.account_id == guest.account_id))
    with pytest.raises(LookupError):
        service.review(actor, guest.account_id)


def test_audit_preserves_deleted_app_history_without_expanding_live_scope(
    workspace: Workspace, sqlite_session_factory: sessionmaker[Session]
) -> None:
    service, actor, guest, app_id, _ = workspace
    draft = Draft(PolicyMode.SELECTED, PolicyState.ACTIVE, ((guest.account_id, PolicyTemplate.USER),))
    service.commit(actor, app_id, proposed(service, actor, app_id, 0, draft))
    with sqlite_session_factory.begin() as session:
        session.execute(update(App).where(App.id == app_id).values(is_universal=True))
    assert service.audit(actor, 1, None, None) == ([], False)
    with sqlite_session_factory.begin() as session:
        session.execute(delete(App).where(App.id == app_id))
    assert service.apps(actor) == []
    assert service.review(actor, guest.account_id) == []
    [event], more = service.audit(actor, 1, None, None)
    assert not more
    assert event.name == f"…{app_id[-6:]}"
    assert event.changes[0].after == PolicyTemplate.USER
    assert service.audit(actor, 1, app_id, actor.account_id) == ([event], False)
    with pytest.raises(PermissionError):
        service.audit(guest, 1, app_id, None)


def test_audit_uses_adjacent_revisions_across_filters_and_pages(
    workspace: Workspace, sqlite_session_factory: sessionmaker[Session]
) -> None:
    """Exclude foreign data, compare even across actors, and never fabricate changes across a missing revision."""
    service, actor, guest, app_id, remote = workspace
    with sqlite_session_factory.begin() as session:
        for revision in range(1, 24):
            bindings = [{"account_id": guest.account_id, "membership_id": "join", "template": "user"}]
            session.add(
                ResourcePolicyEventExtend(
                    tenant_id=actor.tenant_id if revision != 23 else str(uuid4()),
                    app_id=app_id if revision != 23 else remote,
                    actor_id=guest.account_id if revision == 21 else actor.account_id,
                    request_id=str(uuid4()),
                    request_hash="a" * 64,
                    revision=revision,
                    action="save",
                    after_snapshot={
                        "policy": {"mode": "selected", "state": "active", "bindings": bindings if revision % 2 else []}
                    },
                )
            )
    page, more = service.audit(actor, 1, None, None)
    assert more
    assert [item.revision for item in page] == list(range(22, 2, -1))
    page, more = service.audit(actor, 2, None, None)
    assert not more
    assert [item.revision for item in page] == [2, 1]
    assert service.audit(actor, 1, remote, None) == ([], False)
    filtered, _ = service.audit(actor, 1, app_id, actor.account_id)
    assert filtered[0].changes[0].before == PolicyTemplate.USER
    assert filtered[0].changes[0].after is None
    assert filtered[1].revision == 20
    with sqlite_session_factory.begin() as session:
        session.execute(delete(ResourcePolicyEventExtend).where(ResourcePolicyEventExtend.revision == 21))
    latest = service.audit(actor, 1, None, None)[0][0]
    assert latest.previous_state is None
    assert latest.previous_mode is None
    assert latest.changes == []
