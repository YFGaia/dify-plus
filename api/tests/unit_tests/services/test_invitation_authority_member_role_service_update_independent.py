"""Independent transaction-order checks for local member role changes."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import sqlalchemy as sa

from enums import DeploymentEdition
from models.account import Account, AccountStatus, Tenant, TenantAccountJoin, TenantAccountRole
from models.invitation_authority_extend import InvitationAuthorityLifecycleExtend as Lifecycle
from repositories.invitation_authority_repository_extend import (
    MAX_LIFECYCLE_EPOCH,
    InvitationAuthorityRepository,
)
from services.errors.workspace import RoleAlreadyAssignedError
from services.workspace.gateways import DeploymentWorkspaceMemberAccessGateway, RBACService


@pytest.fixture(autouse=True)
def community_mode(config_overrides):
    config_overrides(RBAC_ENABLED=False, DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY)


def role_case(session, *, previous_owner_state="active", candidate_state="active"):
    tenant = Tenant(name="Independent local role writer")
    owner = Account(name="Owner", email="p3g-owner@example.test", status=AccountStatus.ACTIVE)
    candidate = Account(name="Candidate", email="p3g-candidate@example.test", status=AccountStatus.ACTIVE)
    witness = Account(name="Witness", email="p3g-witness@example.test", status=AccountStatus.ACTIVE)
    session.add_all([tenant, owner, candidate, witness])
    session.flush()
    session.add_all(
        [
            TenantAccountJoin(tenant_id=tenant.id, account_id=owner.id, role=TenantAccountRole.OWNER),
            TenantAccountJoin(tenant_id=tenant.id, account_id=candidate.id, role=TenantAccountRole.NORMAL),
            TenantAccountJoin(tenant_id=tenant.id, account_id=witness.id, role=TenantAccountRole.NORMAL),
        ]
    )
    repo = InvitationAuthorityRepository()
    for account, state, epoch in (
        (owner, previous_owner_state, 12),
        (candidate, candidate_state, 21),
        (witness, "active", 5),
    ):
        if state is None:
            continue
        row_record = repo.set_lifecycle_state(session, account_id=account.id, workspace_id=tenant.id, state=state)
        row = session.get(Lifecycle, row_record.lifecycle_id)
        row.epoch = epoch
        row.updated_at = datetime(2021, 2, 3)
    session.commit()
    return SimpleNamespace(
        tenant=tenant,
        operator=owner,
        candidate=candidate,
        witness=witness,
        repository=repo,
        workspace_id=tenant.id,
    )


def join_roles(session, case):
    return dict(
        session.execute(
            sa.select(TenantAccountJoin.account_id, TenantAccountJoin.role)
            .where(TenantAccountJoin.tenant_id == case.workspace_id)
            .order_by(TenantAccountJoin.account_id)
        ).all()
    )


def life(session, case, account):
    return case.repository.get_lifecycle(session, account_id=account.id, workspace_id=case.workspace_id)


def durable_state(session, case):
    roles = tuple(
        session.execute(
            sa.select(TenantAccountJoin.account_id, TenantAccountJoin.role)
            .where(TenantAccountJoin.tenant_id == case.workspace_id)
            .order_by(TenantAccountJoin.account_id)
        ).all()
    )
    records = tuple(life(session, case, account) for account in (case.operator, case.candidate, case.witness))
    return roles, records


def check_advanced(before, after, prior_state, old_epoch):
    assert after.state == (prior_state or "active")
    assert after.epoch == (old_epoch + 1 if before else 1)
    if before:
        assert (after.lifecycle_id, after.created_at) == (before.lifecycle_id, before.created_at)
        assert after.updated_at > before.updated_at


@pytest.mark.parametrize("prior", [None, "active", "withdrawn"])
def test_local_non_owner_write_is_flushed_before_its_only_lifecycle_event(
    application_service_graph, sqlite_session_factory, monkeypatch, prior
):
    with sqlite_session_factory() as session:
        case = role_case(session, candidate_state=prior)
        before = durable_state(session, case)
        order = []
        original_event = InvitationAuthorityRepository.record_membership_role_change
        transactions = set()

        def watch_event(repository, supplied, **scope):
            transactions.add(supplied.get_transaction())
            assert supplied.in_transaction() and len(transactions) == 1
            assert not supplied.new and not supplied.dirty
            assert scope == {"account_id": case.candidate.id, "workspace_id": case.workspace_id}
            assert join_roles(supplied, case)[case.candidate.id] is TenantAccountRole.ADMIN
            with sqlite_session_factory() as reader:
                assert durable_state(reader, case) == before
            order.append(("event", scope["account_id"]))
            return original_event(repository, supplied, **scope)

        monkeypatch.setattr(InvitationAuthorityRepository, "record_membership_role_change", watch_event)
        sa.event.listen(sqlite_session_factory, "after_commit", lambda _session: order.append(("commit", None)))

        result = application_service_graph.workspaces.members.update_role(
            case.workspace_id, case.candidate.id, "admin", case.operator.id
        )

        assert result is None and order == [("event", case.candidate.id), ("commit", None)]
        with sqlite_session_factory() as reader:
            assert join_roles(reader, case) == {
                case.operator.id: TenantAccountRole.OWNER,
                case.candidate.id: TenantAccountRole.ADMIN,
                case.witness.id: TenantAccountRole.NORMAL,
            }
            check_advanced(before[1][1], life(reader, case, case.candidate), prior, 21)
            assert life(reader, case, case.operator) == before[1][0]
            assert life(reader, case, case.witness) == before[1][2]


@pytest.mark.parametrize("owner_state", [None, "active", "withdrawn"])
@pytest.mark.parametrize("candidate_state", [None, "active", "withdrawn"])
def test_local_owner_transfer_flushes_both_memberships_before_ordered_events(
    application_service_graph, sqlite_session_factory, monkeypatch, owner_state, candidate_state
):
    with sqlite_session_factory() as session:
        case = role_case(session, previous_owner_state=owner_state, candidate_state=candidate_state)
        before = durable_state(session, case)
        sequence = []
        write_lifecycle = InvitationAuthorityRepository.record_membership_role_change
        transactions = set()

        def observe_lifecycle(repository, supplied, **scope):
            transactions.add(supplied.get_transaction())
            assert supplied.in_transaction() and len(transactions) == 1
            assert not supplied.new and not supplied.dirty
            updated = join_roles(supplied, case)
            assert updated[case.operator.id] is TenantAccountRole.NORMAL
            assert updated[case.candidate.id] is TenantAccountRole.OWNER
            with sqlite_session_factory() as reader:
                assert durable_state(reader, case) == before
            sequence.append(scope["account_id"])
            return write_lifecycle(repository, supplied, **scope)

        monkeypatch.setattr(InvitationAuthorityRepository, "record_membership_role_change", observe_lifecycle)
        sa.event.listen(sqlite_session_factory, "after_commit", lambda _session: sequence.append("committed"))

        result = application_service_graph.workspaces.members.update_role(
            case.workspace_id, case.candidate.id, "owner", case.operator.id
        )

        assert result is None
        assert sequence == [case.candidate.id, case.operator.id, "committed"]
        with sqlite_session_factory() as reader:
            check_advanced(before[1][0], life(reader, case, case.operator), owner_state, 12)
            check_advanced(before[1][1], life(reader, case, case.candidate), candidate_state, 21)
            assert life(reader, case, case.witness) == before[1][2]


@pytest.mark.parametrize("failed_pair_index", [0, 1])
def test_owner_transfer_event_error_escapes_before_commit_and_outer_rollback_restores_all_rows(
    application_service_graph, sqlite_session_factory, monkeypatch, failed_pair_index
):
    with sqlite_session_factory() as session:
        case = role_case(session, previous_owner_state="active", candidate_state="withdrawn")
        before = durable_state(session, case)
        order = []
        original = InvitationAuthorityRepository.record_membership_role_change

        def fail_after_selected_write(repository, supplied, **scope):
            order.append(scope["account_id"])
            row = original(repository, supplied, **scope)
            if len(order) - 1 == failed_pair_index:
                raise RuntimeError("independent lifecycle event failed")
            return row

        commit = Mock()
        sa.event.listen(sqlite_session_factory, "after_commit", commit)
        monkeypatch.setattr(InvitationAuthorityRepository, "record_membership_role_change", fail_after_selected_write)

        with pytest.raises(RuntimeError, match="independent lifecycle event failed"):
            application_service_graph.workspaces.members.update_role(
                case.workspace_id, case.candidate.id, "owner", case.operator.id
            )

        expected_order = [case.candidate.id] if failed_pair_index == 0 else [case.candidate.id, case.operator.id]
        assert order == expected_order
        commit.assert_not_called()
        session.rollback()
        with sqlite_session_factory() as reader:
            assert durable_state(reader, case) == before


def test_same_role_rejection_precedes_local_lifecycle_and_commit(
    application_service_graph, sqlite_session_factory, monkeypatch
):
    with sqlite_session_factory() as session:
        case = role_case(session, candidate_state="active")
        row = life(session, case, case.candidate)
        session.get(Lifecycle, row.lifecycle_id).epoch = MAX_LIFECYCLE_EPOCH
        session.commit()
        before = durable_state(session, case)
        event = Mock(side_effect=AssertionError("unchanged role must not emit lifecycle"))
        commit = Mock()
        sa.event.listen(sqlite_session_factory, "after_commit", commit)
        monkeypatch.setattr(InvitationAuthorityRepository, "record_membership_role_change", event)

        with pytest.raises(RoleAlreadyAssignedError):
            application_service_graph.workspaces.members.update_role(
                case.workspace_id, case.candidate.id, "normal", case.operator.id
            )

        event.assert_not_called()
        commit.assert_not_called()
        session.rollback()
        with sqlite_session_factory() as reader:
            assert durable_state(reader, case) == before


def test_rbac_enabled_local_role_write_advances_only_target_lifecycle(
    application_service_graph, sqlite_session_factory, monkeypatch, config_overrides
):
    config_overrides(RBAC_ENABLED=True)
    with sqlite_session_factory() as session:
        case = role_case(session, candidate_state="withdrawn")
        before = durable_state(session, case)
        gateway = DeploymentWorkspaceMemberAccessGateway
        monkeypatch.setattr(gateway, "permission_keys", Mock(return_value={"workspace.role.manage"}))
        monkeypatch.setattr(gateway, "is_owner", Mock(return_value=False))
        monkeypatch.setattr(gateway, "builtin_role_id", Mock(return_value="editor-role-id"))
        remote = Mock()
        monkeypatch.setattr(RBACService.MemberRoles, "replace", remote)

        application_service_graph.workspaces.members.update_role(
            case.workspace_id, case.candidate.id, "editor", case.operator.id
        )

        remote.assert_called_once_with(
            tenant_id=str(case.workspace_id),
            account_id=case.operator.id,
            member_account_id=case.candidate.id,
            role_ids=["editor-role-id"],
        )
        with sqlite_session_factory() as reader:
            assert join_roles(reader, case)[case.candidate.id] is TenantAccountRole.EDITOR
            check_advanced(before[1][1], life(reader, case, case.candidate), "withdrawn", 21)
            assert life(reader, case, case.operator) == before[1][0]
            assert life(reader, case, case.witness) == before[1][2]
