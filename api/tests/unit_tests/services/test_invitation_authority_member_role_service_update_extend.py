"""Local role-service lifecycle events; mocked RBAC paths prove no remote transaction claim."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError, OperationalError

from enums import DeploymentEdition
from models.account import Account, AccountStatus, Tenant, TenantAccountJoin, TenantAccountRole
from models.invitation_authority_extend import InvitationAuthorityLifecycleExtend as Lifecycle
from repositories import invitation_authority_repository_extend as authority_module
from repositories.invitation_authority_repository_extend import (
    MAX_LIFECYCLE_EPOCH,
    InvitationAuthorityConflict,
    InvitationAuthorityRepository,
)
from services.errors.workspace import RoleAlreadyAssignedError
from services.workspace.gateways import DeploymentWorkspaceMemberAccessGateway, RBACService


@pytest.fixture(autouse=True)
def local_configuration(config_overrides):
    config_overrides(RBAC_ENABLED=False, DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY)


def seed(session, *, old_prior="active", target_prior="active", target_epoch=7):
    tenant = Tenant(name="Local role service")
    operator = Account(name="Owner", email="owner-role-service@example.test", status=AccountStatus.ACTIVE)
    member = Account(name="Member", email="member-role-service@example.test", status=AccountStatus.ACTIVE)
    protected = Account(name="Protected", email="protected-role-service@example.test", status=AccountStatus.ACTIVE)
    session.add_all([tenant, operator, member, protected])
    session.flush()
    for account, role in ((operator, "owner"), (member, "normal"), (protected, "normal")):
        session.add(TenantAccountJoin(tenant_id=tenant.id, account_id=account.id, role=TenantAccountRole(role)))
    for account, prior, epoch in (
        (operator, old_prior, 7),
        (member, target_prior, target_epoch),
        (protected, "active", 4),
    ):
        if prior:
            record = InvitationAuthorityRepository().set_lifecycle_state(
                session, account_id=account.id, workspace_id=tenant.id, state=prior
            )
            row = session.get(Lifecycle, record.lifecycle_id)
            row.epoch = epoch
            row.updated_at = datetime(2020, 1, 1)
    session.commit()
    return SimpleNamespace(
        tenant=tenant,
        operator=operator,
        member=member,
        workspace_id=tenant.id,
        old_id=operator.id,
        target_id=member.id,
        protected_id=protected.id,
    )


def lifecycle(session, s, account_id):
    return InvitationAuthorityRepository().get_lifecycle(session, account_id=account_id, workspace_id=s.workspace_id)


def joins(session, s):
    return tuple(
        session.execute(
            sa.select(*TenantAccountJoin.__table__.columns)
            .where(TenantAccountJoin.tenant_id == s.workspace_id)
            .order_by(TenantAccountJoin.account_id)
        ).all()
    )


def roles(session, s):
    return {row.account_id: row.role for row in joins(session, s)}


def snapshot(session, s):
    return joins(session, s), tuple(lifecycle(session, s, key) for key in (s.old_id, s.target_id, s.protected_id))


def assert_advance(before, after, prior):
    assert after.epoch == (8 if before else 1) and after.state == (prior or "active")
    assert UUID(after.lifecycle_id).version == 4
    if before:
        assert (after.lifecycle_id, after.state, after.created_at) == (
            before.lifecycle_id,
            before.state,
            before.created_at,
        )
        assert after.updated_at > before.updated_at


@pytest.mark.parametrize("prior", [None, "active", "withdrawn"])
def test_non_owner_role_change_flushes_only_target_then_commits_lifecycle(
    application_service_graph, sqlite_session_factory, monkeypatch, prior
):
    with sqlite_session_factory() as session:
        s = seed(session, target_prior=prior)
        before = snapshot(session, s)
        order = []
        original = InvitationAuthorityRepository.record_membership_role_change
        transactions = set()

        def event(repo, supplied, **kwargs):
            transactions.add(supplied.get_transaction())
            assert supplied.in_transaction() and len(transactions) == 1
            assert not supplied.new and not supplied.dirty
            assert kwargs == dict(account_id=s.target_id, workspace_id=s.workspace_id)
            assert roles(supplied, s)[s.target_id] is TenantAccountRole.ADMIN
            with sqlite_session_factory() as observer:
                assert snapshot(observer, s) == before
            order.append(s.target_id)
            return original(repo, supplied, **kwargs)

        monkeypatch.setattr(InvitationAuthorityRepository, "record_membership_role_change", event)
        sa.event.listen(sqlite_session_factory, "after_commit", lambda _: order.append("commit"))
        result = application_service_graph.workspaces.members.update_role(
            s.workspace_id, s.target_id, "admin", s.old_id
        )
        assert result is None and order == [s.target_id, "commit"]
        with sqlite_session_factory() as observer:
            assert roles(observer, s) == {
                s.old_id: TenantAccountRole.OWNER,
                s.target_id: TenantAccountRole.ADMIN,
                s.protected_id: TenantAccountRole.NORMAL,
            }
            assert_advance(before[1][1], lifecycle(observer, s, s.target_id), prior)
            assert lifecycle(observer, s, s.old_id) == before[1][0]
            assert lifecycle(observer, s, s.protected_id) == before[1][2]


@pytest.mark.parametrize("old_prior", [None, "active", "withdrawn"])
@pytest.mark.parametrize("target_prior", [None, "active", "withdrawn"])
def test_owner_transfer_flushes_both_joins_then_advances_old_owner_and_target_once(
    application_service_graph, sqlite_session_factory, monkeypatch, old_prior, target_prior
):
    with sqlite_session_factory() as session:
        s = seed(session, old_prior=old_prior, target_prior=target_prior)
        before = snapshot(session, s)
        order = []
        original = InvitationAuthorityRepository.record_membership_role_change
        transactions = set()

        def event(repo, supplied, **kwargs):
            transactions.add(supplied.get_transaction())
            assert supplied.in_transaction() and len(transactions) == 1
            assert not supplied.new and not supplied.dirty
            assert kwargs["workspace_id"] == s.workspace_id
            current = roles(supplied, s)
            assert current[s.old_id] is TenantAccountRole.NORMAL and current[s.target_id] is TenantAccountRole.OWNER
            with sqlite_session_factory() as observer:
                assert snapshot(observer, s) == before
            order.append(kwargs["account_id"])
            return original(repo, supplied, **kwargs)

        monkeypatch.setattr(InvitationAuthorityRepository, "record_membership_role_change", event)
        sa.event.listen(sqlite_session_factory, "after_commit", lambda _: order.append("commit"))
        assert (
            application_service_graph.workspaces.members.update_role(s.workspace_id, s.target_id, "owner", s.old_id)
            is None
        )
        assert order == [s.target_id, s.old_id, "commit"]
        with sqlite_session_factory() as observer:
            assert_advance(before[1][0], lifecycle(observer, s, s.old_id), old_prior)
            assert_advance(before[1][1], lifecycle(observer, s, s.target_id), target_prior)
            assert lifecycle(observer, s, s.protected_id) == before[1][2]
            assert roles(observer, s)[s.old_id] is TenantAccountRole.NORMAL
            assert roles(observer, s)[s.target_id] is TenantAccountRole.OWNER


@pytest.mark.parametrize("prior", [None, "active", "withdrawn"])
def test_same_role_error_precedes_event_and_commit(
    application_service_graph, sqlite_session_factory, monkeypatch, prior
):
    with sqlite_session_factory() as session:
        s = seed(session, target_prior=prior, target_epoch=MAX_LIFECYCLE_EPOCH)
        before = snapshot(session, s)
        event = Mock(side_effect=AssertionError("same role emits no event"))
        commit = Mock()
        sa.event.listen(sqlite_session_factory, "after_commit", commit)
        monkeypatch.setattr(InvitationAuthorityRepository, "record_membership_role_change", event)
        with pytest.raises(RoleAlreadyAssignedError):
            application_service_graph.workspaces.members.update_role(s.workspace_id, s.target_id, "normal", s.old_id)
        event.assert_not_called()
        commit.assert_not_called()
        session.rollback()
        assert snapshot(session, s) == before


@pytest.mark.parametrize(
    "failure",
    ["first_after_write", "second_before_write", "second_after_write", "target_overflow", "target_unique", "schema"],
)
def test_owner_transfer_event_failure_never_commits_and_caller_restores_both_pairs(
    application_service_graph, sqlite_session_factory, monkeypatch, failure
):
    with sqlite_session_factory() as session:
        target_prior = None if failure == "target_unique" else "withdrawn"
        s = seed(
            session,
            old_prior="active",
            target_prior=target_prior,
            target_epoch=MAX_LIFECYCLE_EPOCH if failure == "target_overflow" else 7,
        )
        before = snapshot(session, s)
        session.commit()
        if failure == "target_unique":
            monkeypatch.setattr(authority_module, "uuid4", lambda: UUID(before[1][2].lifecycle_id))
        if failure == "schema":
            Lifecycle.__table__.drop(session.get_bind())
        calls = []
        original = InvitationAuthorityRepository.record_membership_role_change

        def event(repo, supplied, **kwargs):
            assert supplied.in_transaction()
            current = roles(supplied, s)
            assert current[s.old_id] is TenantAccountRole.NORMAL and current[s.target_id] is TenantAccountRole.OWNER
            calls.append(kwargs["account_id"])
            if failure == "second_before_write" and len(calls) == 2:
                raise RuntimeError("event_failed")
            value = original(repo, supplied, **kwargs)
            if (failure == "first_after_write" and len(calls) == 1) or (
                failure == "second_after_write" and len(calls) == 2
            ):
                raise RuntimeError("event_failed")
            return value

        commit = Mock()
        sa.event.listen(sqlite_session_factory, "after_commit", commit)
        monkeypatch.setattr(InvitationAuthorityRepository, "record_membership_role_change", event)
        expected = (
            InvitationAuthorityConflict
            if failure == "target_overflow"
            else IntegrityError
            if failure == "target_unique"
            else OperationalError
            if failure == "schema"
            else RuntimeError
        )
        with pytest.raises(expected):
            application_service_graph.workspaces.members.update_role(s.workspace_id, s.target_id, "owner", s.old_id)
        assert calls == (
            [s.target_id]
            if failure in ("first_after_write", "schema", "target_unique", "target_overflow")
            else [s.target_id, s.old_id]
        )
        commit.assert_not_called()
        session.rollback()
        with sqlite_session_factory() as observer:
            assert joins(observer, s) == before[0]
            if failure != "schema":
                assert snapshot(observer, s) == before


def test_non_owner_event_failure_preserves_all_rows_on_caller_rollback(
    application_service_graph, sqlite_session_factory, monkeypatch
):
    with sqlite_session_factory() as session:
        s = seed(session, target_prior="withdrawn")
        before = snapshot(session, s)
        original = InvitationAuthorityRepository.record_membership_role_change

        def fail_after(repo, supplied, **kwargs):
            original(repo, supplied, **kwargs)
            raise RuntimeError("event_failed")

        commit = Mock()
        sa.event.listen(sqlite_session_factory, "after_commit", commit)
        monkeypatch.setattr(InvitationAuthorityRepository, "record_membership_role_change", fail_after)
        with pytest.raises(RuntimeError, match="event_failed"):
            application_service_graph.workspaces.members.update_role(s.workspace_id, s.target_id, "admin", s.old_id)
        commit.assert_not_called()
        session.rollback()
        with sqlite_session_factory() as observer:
            assert snapshot(observer, s) == before


@pytest.mark.parametrize("new_role", ["editor", "owner"])
def test_rbac_enabled_only_changed_local_memberships_advance_lifecycle(
    application_service_graph, sqlite_session_factory, monkeypatch, config_overrides, new_role
):
    config_overrides(RBAC_ENABLED=True)
    with sqlite_session_factory() as session:
        s = seed(session, old_prior="withdrawn", target_prior="withdrawn")
        before = snapshot(session, s)
        gateway = DeploymentWorkspaceMemberAccessGateway
        monkeypatch.setattr(gateway, "permission_keys", Mock(return_value={"workspace.role.manage"}))
        monkeypatch.setattr(gateway, "is_owner", lambda self, workspace, actor, member: member == s.old_id)
        monkeypatch.setattr(gateway, "owner_id", Mock(return_value=s.old_id))
        monkeypatch.setattr(gateway, "_role_id", lambda self, workspace, actor, tag: f"{tag}-role")
        monkeypatch.setattr(
            RBACService.MemberRoles,
            "get",
            Mock(
                return_value=SimpleNamespace(
                    roles=[SimpleNamespace(id="owner-role"), SimpleNamespace(id="editor-role")]
                )
            ),
        )
        replace = Mock()
        monkeypatch.setattr(RBACService.MemberRoles, "replace", replace)
        application_service_graph.workspaces.members.update_role(s.workspace_id, s.target_id, new_role, s.old_id)
        assert replace.call_count == (2 if new_role == "owner" else 1)
        replace.assert_called_with(
            tenant_id=s.workspace_id,
            account_id=s.old_id,
            member_account_id=s.target_id,
            role_ids=[f"{new_role}-role"],
        )
        with sqlite_session_factory() as observer:
            assert_advance(before[1][1], lifecycle(observer, s, s.target_id), "withdrawn")
            assert lifecycle(observer, s, s.protected_id) == before[1][2]
            if new_role == "owner":
                assert_advance(before[1][0], lifecycle(observer, s, s.old_id), "withdrawn")
                assert roles(observer, s)[s.old_id] is TenantAccountRole.NORMAL
                assert roles(observer, s)[s.target_id] is TenantAccountRole.OWNER
            else:
                assert lifecycle(observer, s, s.old_id) == before[1][0]
                assert roles(observer, s)[s.target_id] is TenantAccountRole.EDITOR
