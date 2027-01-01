"""Workspace persistence shared by account queries and workspace use cases."""

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import override

from pydantic import TypeAdapter
from sqlalchemy import Select, String, case, func, or_, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from core.casdoor.manual_ownership import ManualMutationKind
from graphon.enums import WorkflowExecutionStatus
from libs.datetime_utils import naive_utc_now, utc_now
from libs.pagination import paginate_query
from models.account import (
    Account,
    AccountStatus,
    Tenant,
    TenantAccountJoin,
    TenantAccountRole,
    TenantPluginAutoUpgradeCategory,
    TenantPluginAutoUpgradeMode,
    TenantPluginAutoUpgradeStrategy,
    TenantPluginAutoUpgradeStrategySetting,
    TenantStatus,
)
from models.agent import Agent
from models.dataset import Dataset
from models.enums import ApiTokenType, AppTriggerStatus, AppTriggerType
from models.knowledge_fs import KnowledgeFSControlSpace
from models.model import ApiToken, App, OperationLog
from models.system_management_scope_extend import SystemManagementScopeExtend
from models.trigger import AppTrigger
from models.workflow import WorkflowRun
from repositories.account.repository import SQLAlchemyAccountRepository
from repositories.file.upload_file_repository import lock_and_validate_owned_upload_files_in_session
from repositories.invitation_authority_repository_extend import InvitationAuthorityRepository
from repositories.workspace.audit_extend import record_workspace_audit
from repositories.workspace.credential_grants_extend import revoke_workspace_grants
from services.account.contracts import AccountCreation
from services.account.login_service import ConsoleAuthWorkspaceQuery
from services.account_errors import AccountNotFoundError
from services.account_ports import AccountWorkspaceMembershipQuery, AccountWorkspaceSnapshotQuery
from services.app.query_service import DiscoveryWorkspaces
from services.casdoor_manual_member_mutation_service_extend import (
    mark_local_manual_member_mutation,
    require_clean_local_manual_session,
)
from services.entities.account_access_entities import AccountWorkspaceSnapshot
from services.errors.base import NoPermissionError, PersistenceCommitOutcomeUnknownError
from services.errors.workspace import (
    AccountAlreadyInTenantError,
    MemberNotInTenantError,
    WorkspaceAlreadyHasOwnerError,
    WorkspaceIDConflictError,
    WorkspaceNotFoundError,
    WorkspaceNotLinkedError,
    WorkspaceOwnerConflictError,
    WorkspaceOwnerNotFoundError,
    WorkspaceStatusConflictError,
)
from services.oauth_device_application_service import DeviceWorkspaceQuery
from services.oauth_device_contracts import DeviceWorkspace
from services.system_management_access_service_extend import SystemManagementAccessService
from services.workspace.contracts import (
    CreatedWorkspace,
    ManagedWorkspace,
    ManagedWorkspaceAction,
    ManagedWorkspaceAuditEvent,
    ManagedWorkspaceAuditFilter,
    ManagedWorkspaceAuditPage,
    ManagedWorkspaceImpact,
    ManagedWorkspaceOwner,
    ManagedWorkspacePage,
    ManagedWorkspaceTransition,
    WorkspaceActivation,
    WorkspaceCreation,
    WorkspaceCustomConfig,
    WorkspaceExitBaseline,
    WorkspaceExitManualCheck,
    WorkspaceExitRecord,
    WorkspaceExitReview,
    WorkspaceMemberPage,
    WorkspaceMemberRecord,
    WorkspaceMemberRemoval,
    WorkspaceMemberWrite,
    WorkspacePage,
    WorkspacePermission,
    WorkspaceRecord,
    WorkspaceRecoveryCheck,
    WorkspaceSnapshot,
)
from services.workspace.member_service import WorkspaceMemberQuery, WorkspaceMemberRemovalStore, WorkspaceMemberStore
from services.workspace.service import WorkspaceQuery, WorkspaceStore

_EXIT_RECORD = TypeAdapter(WorkspaceExitRecord)


def _is_exited(tenant: Tenant) -> bool:
    """Only a completed recovery releases the exit hold. Invalid stored records fail closed."""
    raw = tenant.custom_config_dict.get("dify_plus_workspace_exit")
    return raw is not None and _EXIT_RECORD.validate_python(raw).restored_at is None


def workspace_permission_from_tenant(tenant: Tenant) -> WorkspacePermission:
    """Default absent legacy settings to allowed. Never coerce a malformed value to true."""
    policy = tenant.custom_config_dict.get("dify_plus_workspace_permissions", {})
    return WorkspacePermission(
        workspace_id=tenant.id,
        allow_member_invite=policy.get("allow_member_invite", True) is True,
        allow_owner_transfer=policy.get("allow_owner_transfer", True) is True,
    )


def read_local_workspace_permission(session_factory: sessionmaker[Session], workspace_id: str) -> WorkspacePermission:
    """Read a fresh local policy for an active workspace. Reject missing or archived targets."""
    with session_factory() as session:
        tenant = session.get(Tenant, workspace_id)
        if tenant is None or tenant.status != TenantStatus.NORMAL:
            raise WorkspaceNotFoundError()
        return workspace_permission_from_tenant(tenant)


def active_member_query(workspace_id: str, account_id: str) -> Select[tuple[TenantAccountRole]]:
    """Select the role only for a live account with a membership in this open workspace."""
    return (
        select(TenantAccountJoin.role)
        .select_from(TenantAccountJoin)
        .join(Account, Account.id == TenantAccountJoin.account_id)
        .join(Tenant, Tenant.id == TenantAccountJoin.tenant_id)
        .where(
            TenantAccountJoin.tenant_id == workspace_id,
            TenantAccountJoin.account_id == account_id,
            Account.status == AccountStatus.ACTIVE,
            Tenant.status == TenantStatus.NORMAL,
        )
    )


@dataclass(frozen=True, slots=True)
class _ProvisioningOutcome:
    workspace: CreatedWorkspace | None
    should_commit: bool


@dataclass(frozen=True, slots=True)
class _PersistedTenantMember:
    """The caller must commit this exact join before issuing any access or cache effects."""

    join: TenantAccountJoin
    membership_created: bool


class WorkspaceRepository(
    WorkspaceStore,
    WorkspaceQuery,
    AccountWorkspaceMembershipQuery,
    AccountWorkspaceSnapshotQuery,
    ConsoleAuthWorkspaceQuery,
    DeviceWorkspaceQuery,
    WorkspaceMemberQuery,
    WorkspaceMemberStore,
    DiscoveryWorkspaces,
):
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    @override
    def names_by_ids(self, workspace_ids: Sequence[str]) -> dict[str, str]:
        if not workspace_ids:
            return {}
        with self._session_factory() as session:
            rows = session.execute(select(Tenant.id, Tenant.name).where(Tenant.id.in_(workspace_ids)))
            return dict(rows.tuples().all())

    @override
    def member_workspace_ids(self, account_id: str) -> list[str]:
        """The workspaces where the membership check admits the account: it is active, it has a role there and the
        workspace is not archived. Oldest first, the order the workspace list uses; the id breaks a tie."""
        with self._session_factory() as session:
            return list(
                session.scalars(
                    select(Tenant.id)
                    .join(TenantAccountJoin, TenantAccountJoin.tenant_id == Tenant.id)
                    .join(Account, Account.id == TenantAccountJoin.account_id)
                    .where(
                        TenantAccountJoin.account_id == account_id,
                        Account.status == AccountStatus.ACTIVE,
                        Tenant.status != TenantStatus.ARCHIVE,
                    )
                    .order_by(Tenant.created_at.asc(), Tenant.id.asc())
                )
            )

    def get_account_role(self, *, account_id: str, tenant_id: str) -> str | None:
        """Read the current membership role without loading or mutating an Account."""
        return self.get_legacy_role(workspace_id=tenant_id, account_id=account_id)

    def get_active_account_role(self, *, account_id: str, tenant_id: str) -> TenantAccountRole | None:
        """Resolve live membership for a queued runtime operation in its original tenant."""
        with self._session_factory() as session:
            return session.scalar(
                select(TenantAccountJoin.role)
                .join(Account, Account.id == TenantAccountJoin.account_id)
                .join(Tenant, Tenant.id == TenantAccountJoin.tenant_id)
                .where(
                    TenantAccountJoin.tenant_id == tenant_id,
                    TenantAccountJoin.account_id == account_id,
                    Account.status == AccountStatus.ACTIVE,
                    Tenant.status != TenantStatus.ARCHIVE,
                )
            )

    def provision(
        self,
        prepare: Callable[[], WorkspaceCreation],
        *,
        owner_id: str | None,
        account: AccountCreation | None = None,
        only_if_no_active_workspace: bool = False,
        before_commit: Callable[[], None],
        first_workspace_after_joining: str | None = None,
        requested_workspace: tuple[str, str] | None = None,
        managed_owner_email: str | None = None,
    ) -> CreatedWorkspace | None:
        """Commit the account, workspace, membership and defaults as one aggregate.

        Initial-workspace creation holds the owner's row lock from the existence
        check through preparation and commit. Preparation deliberately runs inside
        this transaction: private-key writes and RBAC bindings cannot be rolled
        back locally, so a competing sign-in must skip before creating either.
        The application supplies these external actions; this repository only
        controls when they can run. ``before_commit`` verifies any admission
        lease after the aggregate flushes and immediately before commit.
        When ``only_if_no_active_workspace`` skips creation because an active
        membership already exists, an ``UNINITIALIZED`` owner is still activated
        to ``ACTIVE`` (with ``initialized_at`` set) and committed while returning
        ``None`` so no duplicate workspace is created. Notifications run after
        this method commits. A delegated owner must still match the active
        account selected by email when its row is locked, before preparation.
        """
        with self._session_factory() as session:
            try:
                outcome = self._prepare_provisioning(
                    session,
                    prepare,
                    owner_id=owner_id,
                    account=account,
                    only_if_no_active_workspace=only_if_no_active_workspace,
                    before_commit=before_commit,
                    first_workspace_after_joining=first_workspace_after_joining,
                    requested_workspace=requested_workspace,
                    managed_owner_email=managed_owner_email,
                )
            except BaseException:
                session.rollback()
                raise
            if not outcome.should_commit:
                session.rollback()
                return None
            try:
                session.commit()
            except DBAPIError as error:
                if error.connection_invalidated:
                    raise PersistenceCommitOutcomeUnknownError from error
                session.rollback()
                raise
            except BaseException as error:
                # SQLAlchemy invokes after_commit listeners inside commit(). A
                # plain RuntimeError here can therefore mean the aggregate is
                # already durable. Only pre-commit failures and database errors
                # with a live connection have a known rollback outcome.
                raise PersistenceCommitOutcomeUnknownError from error
            return outcome.workspace

    @staticmethod
    def _prepare_provisioning(
        session: Session,
        prepare: Callable[[], WorkspaceCreation],
        *,
        owner_id: str | None,
        account: AccountCreation | None,
        only_if_no_active_workspace: bool,
        first_workspace_after_joining: str | None,
        before_commit: Callable[[], None],
        requested_workspace: tuple[str, str] | None,
        managed_owner_email: str | None,
    ) -> _ProvisioningOutcome:
        """Reject an invalid owner before preparation. Stage eligible writes in the caller's transaction."""
        owner = None
        if account is not None:
            owner_id = SQLAlchemyAccountRepository.add(account, session=session).id
        elif owner_id is not None:
            owner = (
                session.get(Account, owner_id, with_for_update=True)
                if managed_owner_email is None
                else SQLAlchemyAccountRepository.lock_unique_active_by_email(managed_owner_email, session=session)
            )
            if owner is None or owner.id != owner_id:
                raise WorkspaceOwnerNotFoundError()
        if first_workspace_after_joining is not None and (
            owner is None or owner.status != AccountStatus.ACTIVE or owner.first_workspace_created_at is not None
        ):
            return _ProvisioningOutcome(None, should_commit=False)
        if only_if_no_active_workspace or first_workspace_after_joining is not None:
            active_workspace_ids = session.scalars(
                select(Tenant.id)
                .join(TenantAccountJoin, TenantAccountJoin.tenant_id == Tenant.id)
                .where(TenantAccountJoin.account_id == owner_id, Tenant.status == TenantStatus.NORMAL)
                .limit(2)
            ).all()
            if only_if_no_active_workspace and active_workspace_ids:
                if owner is not None and owner.status == AccountStatus.UNINITIALIZED:
                    owner.status = AccountStatus.ACTIVE
                    owner.initialized_at = naive_utc_now()
                    session.flush()
                    return _ProvisioningOutcome(None, should_commit=True)
                return _ProvisioningOutcome(None, should_commit=False)
            if first_workspace_after_joining is not None and active_workspace_ids != [first_workspace_after_joining]:
                return _ProvisioningOutcome(None, should_commit=False)
        tenant = None
        if requested_workspace is not None:
            workspace_id, workspace_name = requested_workspace
            tenant = Tenant(name=workspace_name)
            tenant.id = workspace_id
            session.add(tenant)
            try:
                # DIFY-DATA-05: reserve the ID with the primary key before
                # writing external resources, even without a workspace quota.
                session.flush()
            except IntegrityError as error:
                raise WorkspaceIDConflictError() from error

        creation = prepare()
        if tenant is None:
            tenant = Tenant(name=creation.name)
            tenant.id = creation.id
            session.add(tenant)
        tenant.encrypt_public_key = creation.encrypt_public_key
        if creation.managed_actor_id is not None:
            record_workspace_audit(
                session,
                workspace_id=tenant.id,
                actor_id=creation.managed_actor_id,
                action=ManagedWorkspaceAction.CREATE,
            )
        if owner_id is not None:
            session.add(TenantAccountJoin(tenant_id=tenant.id, account_id=owner_id, role=TenantAccountRole.OWNER))
        for category, setting in creation.plugin_upgrade_settings.items():
            session.add(
                TenantPluginAutoUpgradeStrategy(
                    tenant_id=tenant.id,
                    category=TenantPluginAutoUpgradeCategory(category),
                    strategy_setting=TenantPluginAutoUpgradeStrategySetting(setting),
                    upgrade_time_of_day=creation.plugin_upgrade_time,
                    upgrade_mode=TenantPluginAutoUpgradeMode.EXCLUDE,
                    exclude_plugins=[],
                    include_plugins=[],
                )
            )
        session.flush()
        if owner_id is not None:
            session.execute(
                update(Account)
                .where(Account.id == owner_id, Account.first_workspace_created_at.is_(None))
                .values(first_workspace_created_at=tenant.created_at)
            )
            # The first workspace completes onboarding: a Cloud Account that
            # registration left uninitialized becomes usable in this same commit.
            # Other statuses keep their existing lifecycle owners, and retries
            # (which skip creation) never rewrite an initialized Account.
            session.execute(
                update(Account)
                .where(Account.id == owner_id, Account.status == AccountStatus.UNINITIALIZED)
                .values(status=AccountStatus.ACTIVE, initialized_at=tenant.created_at)
            )
        before_commit()
        return _ProvisioningOutcome(
            CreatedWorkspace(
                tenant.id,
                tenant.name,
                tenant.plan,
                tenant.status.value,
                tenant.created_at,
                tenant.updated_at,
                tenant.encrypt_public_key,
                dict(tenant.custom_config_dict),
            ),
            should_commit=True,
        )

    def get_activation(self, account_id: str) -> WorkspaceActivation:
        """Read only this Account's durable origin and first usable membership."""
        with self._session_factory() as session:
            account = session.get(Account, account_id)
            if account is None:
                raise WorkspaceOwnerNotFoundError()
            workspace_id = session.scalar(
                select(Tenant.id)
                .join(TenantAccountJoin, TenantAccountJoin.tenant_id == Tenant.id)
                .where(TenantAccountJoin.account_id == account_id, Tenant.status == TenantStatus.NORMAL)
                .order_by(TenantAccountJoin.current.desc(), TenantAccountJoin.id.asc())
                .limit(1)
            )
            return WorkspaceActivation(workspace_id, account.first_workspace_created_at)

    @override
    def list_for_account(self, account_id: str) -> tuple[WorkspaceRecord, ...]:
        stmt = (
            select(
                Tenant.id,
                Tenant.name,
                Tenant.status,
                Tenant.created_at,
                TenantAccountJoin.last_opened_at,
            )
            .join(TenantAccountJoin, TenantAccountJoin.tenant_id == Tenant.id)
            .where(
                TenantAccountJoin.account_id == account_id,
                Tenant.status == TenantStatus.NORMAL,
            )
            .order_by(Tenant.created_at.asc())
        )

        with self._session_factory() as session:
            rows = session.execute(stmt).all()
            return tuple(
                WorkspaceRecord(
                    id=workspace_id,
                    name=name,
                    status=status.value,
                    created_at=created_at,
                    last_opened_at=last_opened_at,
                )
                for workspace_id, name, status, created_at, last_opened_at in rows
            )

    @override
    def list_ids_for_account(self, account_id: str) -> tuple[str, ...]:
        stmt = select(TenantAccountJoin.tenant_id).where(TenantAccountJoin.account_id == account_id)
        with self._session_factory() as session:
            return tuple(session.scalars(stmt).all())

    @override
    def list_account_access_workspaces(self, account_id: str) -> tuple[AccountWorkspaceSnapshot, ...]:
        """List every membership for the OpenAPI account identity response.

        Unlike the Console workspace picker, the identity response preserves
        its existing behavior of including archived memberships.
        """
        stmt = (
            select(
                Tenant.id,
                Tenant.name,
                TenantAccountJoin.role,
                TenantAccountJoin.current,
            )
            .join(TenantAccountJoin, TenantAccountJoin.tenant_id == Tenant.id)
            .where(TenantAccountJoin.account_id == account_id)
            .order_by(Tenant.created_at.asc(), Tenant.id.asc())
        )
        with self._session_factory() as session:
            return tuple(
                AccountWorkspaceSnapshot(
                    id=workspace_id,
                    name=name,
                    role=role.value,
                    current=current,
                )
                for workspace_id, name, role, current in session.execute(stmt).all()
            )

    @override
    def list_for_device_flow(self, account_id: str) -> tuple[DeviceWorkspace, ...]:
        return tuple(
            DeviceWorkspace(
                id=workspace.id,
                name=workspace.name,
                role=workspace.role,
                current=workspace.current,
            )
            for workspace in self.list_account_access_workspaces(account_id)
        )

    @override
    def has_active_for_account(self, account_id: str) -> bool:
        stmt = (
            select(Tenant.id)
            .join(TenantAccountJoin, TenantAccountJoin.tenant_id == Tenant.id)
            .where(
                TenantAccountJoin.account_id == account_id,
                Tenant.status == TenantStatus.NORMAL,
            )
            .limit(1)
        )
        with self._session_factory() as session:
            return session.scalar(stmt) is not None

    @override
    def has_active_membership(self, account_id: str) -> bool:
        return self.has_active_for_account(account_id)

    @override
    def list_all(self, *, page: int, limit: int) -> WorkspacePage:
        with self._session_factory() as session:
            result = paginate_query(
                select(Tenant).order_by(Tenant.created_at.desc()), session=session, page=page, per_page=limit
            )
            return WorkspacePage(
                data=tuple(self._snapshot(tenant) for tenant in result.items),
                total=result.total,
                page=result.page,
                limit=result.per_page,
                has_more=result.has_next,
            )

    @override
    def local_permission(self, workspace_id: str) -> WorkspacePermission:
        """Read the local permission pair without exposing private configuration."""
        return read_local_workspace_permission(self._session_factory, workspace_id)

    @override
    def list_managed(self, *, page: int, limit: int, keyword: str) -> ManagedWorkspacePage:
        """Read instance metadata in two queries. Preserve one row even for damaged owner bindings."""
        owners = (
            select(
                TenantAccountJoin.tenant_id,
                TenantAccountJoin.account_id,
                func.count().over(partition_by=TenantAccountJoin.tenant_id).label("owner_count"),
            )
            .where(TenantAccountJoin.role == TenantAccountRole.OWNER)
            .subquery()
        )
        directory = (
            select(Tenant.id)
            .outerjoin(owners, (owners.c.tenant_id == Tenant.id) & (owners.c.owner_count == 1))
            .outerjoin(Account, Account.id == owners.c.account_id)
        )
        if keyword:
            directory = directory.where(
                or_(
                    Tenant.name.icontains(keyword, autoescape=True),
                    Tenant.id.cast(String).icontains(keyword, autoescape=True),
                    Account.name.icontains(keyword, autoescape=True),
                    Account.email.icontains(keyword, autoescape=True),
                )
            )
        members = (
            select(func.count())
            .select_from(TenantAccountJoin)
            .join(Account, Account.id == TenantAccountJoin.account_id)
            .where(TenantAccountJoin.tenant_id == Tenant.id)
            .correlate(Tenant)
            .scalar_subquery()
        )
        initial = select(SystemManagementScopeExtend.tenant_id).where(
            SystemManagementScopeExtend.id == "initialization"
        )
        rows = (
            directory.with_only_columns(
                Tenant,
                Account.id,
                Account.name,
                Account.email,
                members,
                Tenant.id.in_(initial),
            )
            .order_by(Tenant.created_at.desc(), Tenant.id)
            .offset((page - 1) * limit)
            .limit(limit)
        )
        with self._session_factory() as session:
            total = session.scalar(select(func.count()).select_from(directory.subquery())) or 0
            records = session.execute(rows)
            data = tuple(
                ManagedWorkspace(
                    id=tenant.id,
                    name=tenant.name,
                    status=tenant.status,
                    created_at=tenant.created_at,
                    owner=ManagedWorkspaceOwner(owner_id, owner_name, email) if owner_id is not None else None,
                    member_count=count,
                    is_initial=is_initial,
                    is_exited=_is_exited(tenant),
                    allow_member_invite=permission.allow_member_invite,
                    allow_owner_transfer=permission.allow_owner_transfer,
                )
                for tenant, owner_id, owner_name, email, count, is_initial in records
                for permission in (workspace_permission_from_tenant(tenant),)
            )
        return ManagedWorkspacePage(data, total, page, limit, page * limit < total)

    @override
    def managed_audit(self, *, workspace_id: str, filters: ManagedWorkspaceAuditFilter) -> ManagedWorkspaceAuditPage:
        """Restrict before counting or paging. Never fetch raw content, credentials, addresses or unrelated events."""
        events = (
            select(OperationLog.id, OperationLog.created_at, OperationLog.account_id, Account.name, OperationLog.action)
            .outerjoin(Account, Account.id == OperationLog.account_id)
            .where(OperationLog.tenant_id == workspace_id, OperationLog.action.in_(tuple(ManagedWorkspaceAction)))
        )
        if filters.operator:
            events = events.where(
                or_(
                    OperationLog.account_id.cast(String) == filters.operator,
                    Account.name.icontains(filters.operator, autoescape=True),
                    Account.email.icontains(filters.operator, autoescape=True),
                )
            )
        if filters.action is not None:
            events = events.where(OperationLog.action == filters.action)
        if filters.start_at is not None:
            events = events.where(OperationLog.created_at >= filters.start_at)
        if filters.end_at is not None:
            events = events.where(OperationLog.created_at <= filters.end_at)
        with self._session_factory() as session:
            if session.scalar(select(Tenant.id).where(Tenant.id == workspace_id)) is None:
                raise WorkspaceNotFoundError()
            total = session.scalar(select(func.count()).select_from(events.subquery())) or 0
            rows = session.execute(
                events.order_by(OperationLog.created_at.desc(), OperationLog.id.desc())
                .offset((filters.page - 1) * filters.limit)
                .limit(filters.limit)
            )
            data = tuple(
                ManagedWorkspaceAuditEvent(event_id, created, actor, name, ManagedWorkspaceAction(action))
                for event_id, created, actor, name, action in rows
            )
        return ManagedWorkspaceAuditPage(data, total, filters.page, filters.limit, filters.page * filters.limit < total)

    @staticmethod
    def _managed_impact_query(workspace_id: str) -> Select[tuple[int, int, int]]:
        """Count only owned resources, including legacy app keys without tenant IDs.

        Independent subqueries prevent key and trigger rows from multiplying each other.
        The outer workspace lookup distinguishes an empty workspace from a missing one.
        """
        apps = select(func.count(App.id)).where(App.tenant_id == workspace_id)
        schedules = (
            select(func.count(AppTrigger.id))
            .join(App, App.id == AppTrigger.app_id)
            .where(
                App.tenant_id == workspace_id,
                AppTrigger.tenant_id == workspace_id,
                AppTrigger.trigger_type == AppTriggerType.TRIGGER_SCHEDULE,
                AppTrigger.status == AppTriggerStatus.ENABLED,
            )
        )
        app_keys = (
            select(func.count(ApiToken.id))
            .join(App, App.id == ApiToken.app_id)
            .where(
                App.tenant_id == workspace_id,
                ApiToken.type == ApiTokenType.APP,
                or_(ApiToken.tenant_id.is_(None), ApiToken.tenant_id == workspace_id),
            )
        )
        dataset_keys = select(func.count(ApiToken.id)).where(
            ApiToken.type == ApiTokenType.DATASET, ApiToken.tenant_id == workspace_id
        )
        return select(
            apps.scalar_subquery(),
            schedules.scalar_subquery(),
            app_keys.scalar_subquery() + dataset_keys.scalar_subquery(),
        ).where(Tenant.id == workspace_id)

    @override
    def managed_impact(self, *, workspace_id: str) -> ManagedWorkspaceImpact:
        """Return resource counts without disclosing content or credentials. Reject missing targets."""
        with self._session_factory() as session:
            counts = session.execute(self._managed_impact_query(workspace_id)).tuples().one_or_none()
            if counts is None:
                raise WorkspaceNotFoundError()
            return ManagedWorkspaceImpact(*counts)

    @override
    def exit_snapshot(self, *, workspace_id: str) -> WorkspaceExitReview:
        """Read the same scoped snapshot used by the write guard without acquiring a write lock."""
        with self._session_factory() as session:
            return self._exit_review(session, workspace_id)

    def _exit_review(self, session: Session, workspace_id: str) -> WorkspaceExitReview:
        """Bind confirmation to retained counts, workspace and archive cycle in one statement."""
        initial = select(SystemManagementScopeExtend.tenant_id).where(
            SystemManagementScopeExtend.id == "initialization"
        )
        unfinished = select(func.count(WorkflowRun.id)).where(
            WorkflowRun.tenant_id == workspace_id,
            WorkflowRun.status.in_(
                (WorkflowExecutionStatus.SCHEDULED, WorkflowExecutionStatus.RUNNING, WorkflowExecutionStatus.PAUSED)
            ),
        )
        archives = select(func.count(OperationLog.id)).where(
            OperationLog.tenant_id == workspace_id, OperationLog.action == ManagedWorkspaceAction.ARCHIVE
        )
        query = self._managed_impact_query(workspace_id).add_columns(
            select(func.count(TenantAccountJoin.id))
            .where(TenantAccountJoin.tenant_id == workspace_id)
            .scalar_subquery(),
            select(func.count(Dataset.id)).where(Dataset.tenant_id == workspace_id).scalar_subquery(),
            select(func.count(Agent.id)).where(Agent.tenant_id == workspace_id).scalar_subquery(),
            select(func.count(KnowledgeFSControlSpace.id))
            .where(KnowledgeFSControlSpace.tenant_id == workspace_id)
            .scalar_subquery(),
            unfinished.scalar_subquery(),
            Tenant.id,
            Tenant.status,
            Tenant.id.in_(initial),
            Tenant.custom_config,
            archives.scalar_subquery(),
        )
        row = session.execute(query).tuples().one_or_none()
        if row is None:
            raise WorkspaceNotFoundError()
        *counts, tenant_id, status, is_initial, config, archive_count = row
        raw = json.loads(config).get("dify_plus_workspace_exit") if config else None
        record = _EXIT_RECORD.validate_python(raw) if raw is not None else None
        version = json.dumps((tenant_id, status, is_initial, archive_count, counts, raw), sort_keys=True)
        return WorkspaceExitReview(
            WorkspaceExitBaseline(*counts),
            tenant_id,
            status,
            is_initial,
            hashlib.sha256(version.encode()).hexdigest(),
            record,
        )

    @override
    def confirm_exit_review(self, *, workspace_id: str, actor_id: str, review_version: str, recover: bool) -> None:
        """Keep exit, revocation and audit atomic. Only a fresh matching review can reopen an exited archive."""
        with self._session_factory.begin() as session:
            actor = session.get(Account, actor_id, with_for_update=True)
            admin = SystemManagementAccessService.membership(actor, session=session, for_update=True)
            if admin is None or admin.tenant_id == workspace_id:
                raise NoPermissionError("Cannot exit the initialization workspace.")
            workspace = self._lock_for_update(session, workspace_id)
            review = self._exit_review(session, workspace_id)
            if review.blockers or review.review_version != review_version:
                raise WorkspaceStatusConflictError()
            previous = review.exit_record
            if recover:
                if previous is None or previous.restored_at is not None:
                    raise WorkspaceStatusConflictError()
                record = replace(previous, restored_at=utc_now(), recovery_checks=tuple(WorkspaceRecoveryCheck))
                workspace.status = TenantStatus.NORMAL
                action = ManagedWorkspaceAction.RECOVER
            else:
                if previous is not None and previous.restored_at is None:
                    raise WorkspaceStatusConflictError()
                revoked = revoke_workspace_grants(session, workspace_id=workspace_id, actor_id=actor_id)
                record = WorkspaceExitRecord(
                    baseline=review.baseline,
                    exited_at=utc_now(),
                    manual_checks=tuple(WorkspaceExitManualCheck),
                    revoked_grant_count=revoked,
                    restored_at=None,
                    recovery_checks=(),
                )
                action = ManagedWorkspaceAction.EXIT
            workspace.custom_config_dict = {
                **workspace.custom_config_dict,
                "dify_plus_workspace_exit": _EXIT_RECORD.dump_python(record, mode="json"),
            }
            record_workspace_audit(
                session,
                workspace_id=workspace.id,
                actor_id=actor_id,
                action=action,
                content={"review_version": review_version, "revoked_grant_count": str(record.revoked_grant_count)},
            )

    @staticmethod
    def _snapshot(
        tenant: Tenant,
        role: TenantAccountRole | None = None,
        *,
        has_privileged_member: bool = False,
        admin_extend: bool = False,
        tenant_extend: bool = False,
    ) -> WorkspaceSnapshot:
        config = tenant.custom_config_dict
        return WorkspaceSnapshot(
            id=tenant.id,
            name=tenant.name,
            status=tenant.status.value,
            created_at=tenant.created_at,
            role=role.value if role is not None else None,
            custom_config=WorkspaceCustomConfig(
                remove_webapp_brand=config.get("remove_webapp_brand", False),
                replace_webapp_logo=config.get("replace_webapp_logo"),
            ),
            has_privileged_member=has_privileged_member,
            admin_extend=admin_extend,
            tenant_extend=tenant_extend,
        )

    @classmethod
    def _account_snapshot(cls, session: Session, tenant: Tenant, account_id: str) -> WorkspaceSnapshot:
        role = session.scalar(
            select(TenantAccountJoin.role).where(
                TenantAccountJoin.tenant_id == tenant.id, TenantAccountJoin.account_id == account_id
            )
        )
        if role is None:
            raise WorkspaceNotFoundError()
        return cls._snapshot(
            tenant,
            role,
            # Legacy visibility hints only. Global management always verifies the database binding.
            admin_extend=account_id == session.scalar(select(Account.id).order_by(Account.created_at).limit(1)),
            tenant_extend=tenant.id == session.scalar(select(Tenant.id).order_by(Tenant.created_at).limit(1)),
            has_privileged_member=session.scalar(
                select(TenantAccountJoin.id)
                .where(
                    TenantAccountJoin.tenant_id == tenant.id,
                    TenantAccountJoin.role.in_([TenantAccountRole.OWNER, TenantAccountRole.ADMIN]),
                )
                .limit(1)
            )
            is not None,
        )

    @override
    def get_for_account(self, workspace_id: str, account_id: str) -> WorkspaceSnapshot | None:
        with self._session_factory() as session:
            tenant = session.get(Tenant, workspace_id)
            return self._account_snapshot(session, tenant, account_id) if tenant is not None else None

    @override
    def switch(self, *, account_id: str, workspace_id: str) -> WorkspaceSnapshot:
        with self._session_factory(expire_on_commit=False) as session:
            account = session.get(Account, account_id)
            if account is None:
                raise WorkspaceNotLinkedError()
            membership = session.scalar(
                select(TenantAccountJoin)
                .join(Tenant, Tenant.id == TenantAccountJoin.tenant_id)
                .where(
                    TenantAccountJoin.account_id == account_id,
                    TenantAccountJoin.tenant_id == workspace_id,
                    Tenant.status == TenantStatus.NORMAL,
                )
                .limit(1)
            )
            if membership is None:
                raise WorkspaceNotLinkedError()
            session.execute(
                update(TenantAccountJoin)
                .where(TenantAccountJoin.account_id == account_id, TenantAccountJoin.tenant_id != workspace_id)
                .values(current=False)
            )
            membership.current = True
            membership.last_opened_at = naive_utc_now()
            session.commit()
            tenant = session.get(Tenant, workspace_id)
            if tenant is None:
                raise WorkspaceNotFoundError()
            return replace(self._account_snapshot(session, tenant, account_id), current=True)

    @override
    def get(self, workspace_id: str) -> WorkspaceSnapshot | None:
        with self._session_factory() as session:
            tenant = session.get(Tenant, workspace_id)
            return self._snapshot(tenant) if tenant else None

    def get_model(self, workspace_id: str) -> Tenant | None:
        """Materialize a workspace identity for admission adapters."""
        with self._session_factory() as session:
            return session.get(Tenant, workspace_id)

    def get_many(self, workspace_ids: Sequence[str]) -> tuple[WorkspaceSnapshot, ...]:
        if not workspace_ids:
            return ()
        with self._session_factory() as session:
            return tuple(
                self._snapshot(tenant) for tenant in session.scalars(select(Tenant).where(Tenant.id.in_(workspace_ids)))
            )

    def list_memberships(self, account_id: str) -> tuple[WorkspaceSnapshot, ...]:
        with self._session_factory() as session:
            rows = session.execute(
                select(Tenant, TenantAccountJoin)
                .join(TenantAccountJoin, Tenant.id == TenantAccountJoin.tenant_id)
                .where(TenantAccountJoin.account_id == account_id)
                .order_by(Tenant.created_at.asc())
            )
            return tuple(replace(self._snapshot(tenant, join.role), current=join.current) for tenant, join in rows)

    def find_membership(self, account_id: str, workspace_id: str) -> WorkspaceSnapshot | None:
        with self._session_factory() as session:
            row = session.execute(
                select(Tenant, TenantAccountJoin)
                .join(TenantAccountJoin, Tenant.id == TenantAccountJoin.tenant_id)
                .where(Tenant.id == workspace_id, TenantAccountJoin.account_id == account_id)
            ).first()
            return replace(self._snapshot(row[0], row[1].role), current=row[1].current) if row else None

    @override
    def member_role(self, workspace_id: str, account_id: str | None) -> TenantAccountRole | None:
        if not account_id:
            return None
        with self._session_factory() as session:
            return session.execute(
                select(TenantAccountJoin.role).where(
                    TenantAccountJoin.tenant_id == workspace_id, TenantAccountJoin.account_id == account_id
                )
            ).scalar_one_or_none()

    def active_member_role(self, workspace_id: str, account_id: str) -> TenantAccountRole | None:
        """Return the current role only for an active account in an open workspace."""
        with self._session_factory() as session:
            return session.scalar(active_member_query(workspace_id, account_id))

    def get_legacy_role(self, *, workspace_id: str, account_id: str) -> str | None:
        """Return one member's role without loading the whole workspace roster."""
        role = self.member_role(workspace_id, account_id)
        return role.value if role is not None else None

    @override
    def list_for_workspace(
        self, workspace_id: str, *, role: TenantAccountRole | None = None, account_ids: Sequence[str] | None = None
    ) -> tuple[WorkspaceMemberRecord, ...]:
        """Read membership snapshots without retaining a Session during role resolution."""
        return self._read_members(workspace_id, role=role, account_ids=account_ids).members

    @override
    def member_page(self, workspace_id: str, *, page: int, limit: int, keyword: str) -> WorkspaceMemberPage:
        """Read a one-based page and the matching workspace-wide count before resolving roles."""
        return self._read_members(workspace_id, offset=(page - 1) * limit, limit=limit, keyword=keyword)

    def _read_members(
        self,
        workspace_id: str,
        *,
        role: TenantAccountRole | None = None,
        account_ids: Sequence[str] | None = None,
        offset: int = 0,
        limit: int | None = None,
        keyword: str = "",
    ) -> WorkspaceMemberPage:
        """Fetch scoped records. Apply literal substring search and deterministic ordering for pages."""
        stmt = (
            select(
                Account.id,
                Account.name,
                Account.email,
                Account.avatar,
                Account.last_login_at,
                Account.last_active_at,
                Account.created_at,
                Account.status,
                TenantAccountJoin.role,
            )
            .select_from(Account)
            .join(TenantAccountJoin, TenantAccountJoin.account_id == Account.id)
            .where(TenantAccountJoin.tenant_id == workspace_id)
        )
        if role is not None:
            stmt = stmt.where(TenantAccountJoin.role == role)
        if account_ids is not None:
            if not account_ids:
                return WorkspaceMemberPage((), 0)
            stmt = stmt.where(Account.id.in_(account_ids))

        if keyword:
            stmt = stmt.where(
                or_(
                    Account.name.icontains(keyword, autoescape=True),
                    Account.email.icontains(keyword, autoescape=True),
                )
            )

        with self._session_factory() as session:
            total = None
            pending_total = 0
            if limit is not None:
                matches = stmt.subquery()
                total, pending_total = session.execute(
                    select(func.count(), func.count(case((matches.c.status == AccountStatus.PENDING, 1)))).select_from(
                        matches
                    )
                ).one()
                stmt = stmt.order_by(Account.name, Account.id).offset(offset).limit(limit)
            members = tuple(
                WorkspaceMemberRecord(
                    id=account_id,
                    name=name,
                    email=email,
                    avatar=avatar,
                    last_login_at=last_login_at,
                    last_active_at=last_active_at,
                    created_at=created_at,
                    status=status.value,
                    legacy_role=member_role.value,
                )
                for (
                    account_id,
                    name,
                    email,
                    avatar,
                    last_login_at,
                    last_active_at,
                    created_at,
                    status,
                    member_role,
                ) in session.execute(stmt).all()
            )
            return WorkspaceMemberPage(
                members=members, total=len(members) if total is None else total, pending_total=pending_total
            )

    def nonmember_emails(self, workspace_id: str, account_ids: Sequence[str]) -> dict[str, str]:
        """Read current email addresses for candidate accounts without a membership in this workspace."""
        membership = (
            select(TenantAccountJoin.account_id)
            .where(TenantAccountJoin.tenant_id == workspace_id, TenantAccountJoin.account_id == Account.id)
            .exists()
        )
        with self._session_factory() as session:
            rows = session.execute(select(Account.id, Account.email).where(Account.id.in_(account_ids), ~membership))
            return dict(rows.tuples().all())

    @override
    def owner_id(self, workspace_id: str) -> str | None:
        with self._session_factory() as session:
            return session.scalar(self._owner_id_query(workspace_id))

    def active_owner_id(self, workspace_id: str) -> str | None:
        with self._session_factory() as session:
            return session.scalar(
                self._owner_id_query(workspace_id)
                .join(Tenant, Tenant.id == TenantAccountJoin.tenant_id)
                .where(Tenant.status == TenantStatus.NORMAL)
            )

    @staticmethod
    def _owner_id_query(workspace_id: str) -> Select[tuple[str]]:
        return (
            select(TenantAccountJoin.account_id)
            .where(TenantAccountJoin.tenant_id == workspace_id, TenantAccountJoin.role == TenantAccountRole.OWNER)
            .limit(1)
        )

    @override
    def upsert_member(
        self,
        *,
        workspace_id: str,
        account_id: str,
        role: TenantAccountRole,
        actor_account_id: str | None = None,
    ) -> WorkspaceMemberWrite:
        """Create or update a workspace membership and activate uninitialized accounts.

        Preconditions: ``workspace_id`` identifies an existing workspace.
        Concurrency: locks the target ``Account`` row with ``SELECT ... FOR UPDATE``
        so status transitions cannot race with concurrent account updates.
        Postconditions: the ``TenantAccountJoin`` row exists with ``role``; if the
        account was ``UNINITIALIZED``, its status becomes ``ACTIVE`` with
        ``initialized_at`` set in the same commit while other statuses stay
        unchanged; the returned ``WorkspaceMemberWrite`` carries the committed
        account status.
        """
        with self._session_factory.begin() as session:
            account = session.get(Account, account_id, with_for_update=True)
            if account is None:
                raise MemberNotInTenantError("Member not in tenant.")
            result = self.persist_tenant_member(
                workspace_id, account_id, session, role, actor_account_id=actor_account_id
            )
            if account.status == AccountStatus.UNINITIALIZED:
                account.status = AccountStatus.ACTIVE
                account.initialized_at = naive_utc_now()
            return WorkspaceMemberWrite(
                workspace_id, account_id, role.value, account.status.value, result.membership_created
            )

    def insert_managed_member(self, *, actor_id: str, workspace_id: str, email: str, role: TenantAccountRole) -> None:
        """Insert only, under the invitation lock. Recheck admission and lock the target workspace
        and unique active account before publishing the join and its invitation and KnowledgeFS effects.
        """
        with self._session_factory.begin() as session:
            actor = session.get(Account, actor_id)
            admin = SystemManagementAccessService.membership(actor, session=session, for_update=True)
            if admin is None or admin.tenant_id == workspace_id or not TenantAccountRole.is_non_owner_role(role):
                raise NoPermissionError("Cannot add members to this workspace.")
            workspace = session.get(Tenant, workspace_id, with_for_update=True)
            if workspace is None or workspace.status != TenantStatus.NORMAL:
                raise WorkspaceNotFoundError()
            if not workspace_permission_from_tenant(workspace).allow_member_invite:
                raise NoPermissionError("Workspace policy prohibits member invitations.")
            account = SQLAlchemyAccountRepository.lock_unique_active_by_email(email, session=session)
            if account is None:
                raise AccountNotFoundError()
            if account.id == actor_id:
                raise NoPermissionError("Cannot add yourself.")
            self.persist_tenant_member(
                workspace_id, account.id, session, role, actor_account_id=actor_id, insert_only=True
            )
            record_workspace_audit(
                session, workspace_id=workspace_id, actor_id=actor_id, action=ManagedWorkspaceAction.ADD_MEMBER
            )

    @staticmethod
    def persist_tenant_member(
        workspace_id: str,
        account_id: str,
        session: Session,
        role: str,
        *,
        actor_account_id: str | None = None,
        insert_only: bool = False,
    ) -> _PersistedTenantMember:
        """Persist an authorized membership under the caller's account lock without committing.

        Repeating the same role leaves the membership clean for subsequent Casdoor checks.
        Only creation and real role changes advance the invitation and KnowledgeFS state.
        The caller owns any eligibility checks, account activation, rollback and post-commit effects.
        """
        role = TenantAccountRole(role)
        membership_query = (
            select(TenantAccountJoin)
            .where(TenantAccountJoin.tenant_id == workspace_id, TenantAccountJoin.account_id == account_id)
            .limit(1)
        )
        membership = session.scalar(membership_query.with_for_update() if insert_only else membership_query)
        if membership is not None and insert_only:
            raise AccountAlreadyInTenantError()
        created = membership is None
        previous_role = None if membership is None else TenantAccountRole(membership.role)
        if membership is None:
            membership = TenantAccountJoin(tenant_id=workspace_id, account_id=account_id, role=role)
            session.add(membership)
        elif previous_role != role:
            membership.role = role
        if role == TenantAccountRole.OWNER:
            owner_id = session.scalar(
                select(TenantAccountJoin.account_id)
                .where(
                    TenantAccountJoin.tenant_id == workspace_id,
                    TenantAccountJoin.role == TenantAccountRole.OWNER,
                    TenantAccountJoin.account_id != account_id,
                )
                .limit(1)
            )
            if owner_id is not None:
                raise WorkspaceAlreadyHasOwnerError("Tenant already has an owner.")
        if previous_role != role:
            session.flush([membership])
            authority = InvitationAuthorityRepository()
            if created:
                authority.record_membership_creation(session, account_id=account_id, workspace_id=workspace_id)
            else:
                authority.record_membership_role_change(session, account_id=account_id, workspace_id=workspace_id)
            from services.knowledge_fs.membership_changes import (
                KnowledgeFSWorkspaceMembershipChange,
                apply_workspace_membership_change,
            )

            apply_workspace_membership_change(
                session=session,
                tenant_id=workspace_id,
                actor_account_id=actor_account_id or account_id,
                account_ids=(account_id,),
                change=(
                    KnowledgeFSWorkspaceMembershipChange.MEMBER_ADDED
                    if created
                    else KnowledgeFSWorkspaceMembershipChange.ROLE_CHANGED
                ),
            )
        return _PersistedTenantMember(membership, created)

    @override
    def update_member_role(
        self,
        *,
        workspace_id: str,
        actor_account_id: str,
        account_id: str,
        role: TenantAccountRole,
        require_privileged_operator: bool,
        enforce_local_transfer_policy: bool = False,
        previous_owner_account_ids: Sequence[str] = (),
    ) -> None:
        """Recheck local actor and owner roles under lock. Commit manual overrides with role changes.

        Remote RBAC authorization belongs to the caller. Reject changes to locked joins, roles or the
        transferring owner during manual override preparation and roll back the whole transaction.
        """
        with self._session_factory.begin() as session:
            require_clean_local_manual_session(session)
            workspace = session.scalar(
                select(Tenant)
                .where(Tenant.id == workspace_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if workspace is None:
                raise WorkspaceNotFoundError()
            if enforce_local_transfer_policy and (
                workspace.status != TenantStatus.NORMAL
                or not workspace_permission_from_tenant(workspace).allow_owner_transfer
            ):
                raise NoPermissionError("Workspace policy prohibits ownership transfer.")

            memberships = tuple(
                session.scalars(
                    select(TenantAccountJoin)
                    .where(
                        TenantAccountJoin.tenant_id == workspace_id,
                        TenantAccountJoin.account_id.in_(tuple(sorted({actor_account_id, account_id}))),
                    )
                    .order_by(TenantAccountJoin.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            membership_by_account = {membership.account_id: membership for membership in memberships}
            membership = membership_by_account.get(account_id)
            if membership is None:
                raise MemberNotInTenantError("Member not in tenant.")
            actor_membership = membership_by_account.get(actor_account_id)
            if actor_membership is None or actor_account_id == account_id or membership.role == TenantAccountRole.OWNER:
                raise NoPermissionError("No permission to update member.")
            if require_privileged_operator and actor_membership.role not in {
                TenantAccountRole.ADMIN,
                TenantAccountRole.OWNER,
            }:
                raise NoPermissionError("Operator no longer has permission to update roles.")
            affected_account_ids = [account_id, *previous_owner_account_ids]
            if role == TenantAccountRole.OWNER:
                if actor_membership.role != TenantAccountRole.OWNER:
                    raise NoPermissionError("Only the current workspace owner can transfer ownership.")
                owners = tuple(
                    session.scalars(
                        select(TenantAccountJoin)
                        .where(
                            TenantAccountJoin.tenant_id == workspace_id,
                            TenantAccountJoin.role == TenantAccountRole.OWNER,
                        )
                        .order_by(TenantAccountJoin.id)
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                )
                if len(owners) != 1 or owners[0].account_id != actor_account_id:
                    raise NoPermissionError("Workspace ownership changed before the transfer completed.")
                affected_account_ids.append(actor_account_id)
            self._apply_locked_role_change(
                session,
                workspace_id=workspace_id,
                actor_id=actor_account_id,
                memberships=memberships,
                actor_membership=actor_membership,
                membership=membership,
                role=role,
                affected_account_ids=affected_account_ids,
            )

    @override
    def transfer_managed_owner(
        self, *, actor_id: str, workspace_id: str, expected_owner_id: str, new_owner_id: str, ip_address: str
    ) -> str:
        """Serialize with owner self-service on the workspace row and audit the real administrator.

        Require a live recipient who is already a member. The outgoing owner may have been disabled.
        All admission, membership, manual override and audit changes roll back together on failure.
        """
        with self._session_factory.begin() as session:
            require_clean_local_manual_session(session)
            actor = session.get(Account, actor_id)
            admin = SystemManagementAccessService.membership(actor, session=session, for_update=True)
            if admin is None or admin.tenant_id == workspace_id or actor_id == new_owner_id:
                raise NoPermissionError()
            workspace = session.get(Tenant, workspace_id, with_for_update=True)
            if workspace is None or workspace.status != TenantStatus.NORMAL:
                raise WorkspaceNotFoundError()
            recipient = session.get(Account, new_owner_id, with_for_update=True)
            if recipient is None or recipient.status != AccountStatus.ACTIVE:
                raise MemberNotInTenantError()
            memberships = tuple(
                session.scalars(
                    select(TenantAccountJoin)
                    .where(
                        TenantAccountJoin.tenant_id == workspace_id,
                        or_(
                            TenantAccountJoin.role == TenantAccountRole.OWNER,
                            TenantAccountJoin.account_id == new_owner_id,
                        ),
                    )
                    .order_by(TenantAccountJoin.id)
                    .with_for_update()
                )
            )
            owners = [join for join in memberships if join.role == TenantAccountRole.OWNER]
            if len(owners) != 1 or owners[0].account_id != expected_owner_id:
                raise WorkspaceOwnerConflictError()
            if new_owner_id == expected_owner_id or len(memberships) != 2:
                raise MemberNotInTenantError()
            target = next(join for join in memberships if join.account_id == new_owner_id)
            self._apply_locked_role_change(
                session,
                workspace_id=workspace_id,
                actor_id=actor_id,
                memberships=memberships,
                actor_membership=owners[0],
                membership=target,
                role=TenantAccountRole.OWNER,
                affected_account_ids=(new_owner_id, expected_owner_id),
            )
            session.add(
                OperationLog(
                    tenant_id=workspace_id,
                    account_id=actor_id,
                    action=ManagedWorkspaceAction.TRANSFER_OWNER.value,
                    content={"previous_owner_id": expected_owner_id, "new_owner_id": new_owner_id},
                    created_ip=ip_address,
                )
            )
            return workspace.name

    @staticmethod
    def _apply_locked_role_change(
        session: Session,
        *,
        workspace_id: str,
        actor_id: str,
        memberships: tuple[TenantAccountJoin, ...],
        actor_membership: TenantAccountJoin,
        membership: TenantAccountJoin,
        role: TenantAccountRole,
        affected_account_ids: Sequence[str],
    ) -> None:
        """Apply an authorized change to locked joins, retaining the real actor for KnowledgeFS.

        For transfers actor_membership denotes the outgoing owner, including instance-admin transfers.
        A changed authorization snapshot aborts the transaction before publishing any role.
        """
        account_id = membership.account_id
        operator_id = actor_membership.account_id
        changed = (account_id, operator_id) if role == TenantAccountRole.OWNER else (account_id,)
        if membership.role != role:
            authorized = tuple((join.id, join.account_id, join.role) for join in memberships)
            mark_local_manual_member_mutation(
                session,
                workspace_id=workspace_id,
                account_ids=changed,
                kind=ManualMutationKind.OWNER_TRANSFER
                if role == TenantAccountRole.OWNER
                else ManualMutationKind.ROLE_CHANGE,
            )
            # Read columns directly so stale ORM identities cannot authorize a different write.
            scope = TenantAccountJoin.account_id.in_((operator_id, account_id))
            if role == TenantAccountRole.OWNER:
                scope = or_(scope, TenantAccountJoin.role == TenantAccountRole.OWNER)
            current = session.execute(
                select(TenantAccountJoin.id, TenantAccountJoin.account_id, TenantAccountJoin.role)
                .where(TenantAccountJoin.tenant_id == workspace_id, scope)
                .order_by(TenantAccountJoin.id)
                .with_for_update()
            )
            if tuple(current.tuples()) != authorized:
                raise NoPermissionError("Workspace membership changed before the role update completed.")
            if role == TenantAccountRole.OWNER:
                actor_membership.role = TenantAccountRole.NORMAL
            membership.role = role
            session.flush()
            for changed_id in changed:
                InvitationAuthorityRepository().record_membership_role_change(
                    session, account_id=changed_id, workspace_id=workspace_id
                )
        from services.knowledge_fs.membership_changes import (
            KnowledgeFSWorkspaceMembershipChange,
            apply_workspace_membership_change,
        )

        apply_workspace_membership_change(
            session=session,
            tenant_id=workspace_id,
            actor_account_id=actor_id,
            account_ids=tuple(affected_account_ids),
            change=KnowledgeFSWorkspaceMembershipChange.ROLE_CHANGED,
        )

    def list_member_ids(self, workspace_id: str, *, offset: int, limit: int) -> tuple[str, ...]:
        with self._session_factory() as session:
            return tuple(
                session.scalars(
                    select(TenantAccountJoin.account_id)
                    .where(TenantAccountJoin.tenant_id == workspace_id)
                    .order_by(TenantAccountJoin.id)
                    .offset(offset)
                    .limit(limit)
                )
            )

    def count_members(self, workspace_id: str) -> int:
        with self._session_factory() as session:
            return (
                session.scalar(
                    select(func.count(TenantAccountJoin.id)).where(TenantAccountJoin.tenant_id == workspace_id)
                )
                or 0
            )

    @staticmethod
    def _lock_for_update(session: Session, workspace_id: str) -> Tenant:
        """Hold the target row through commit or fail before changing a missing workspace."""
        tenant = session.get(Tenant, workspace_id, with_for_update=True)
        if tenant is None:
            raise WorkspaceNotFoundError()
        return tenant

    @override
    def update_managed(
        self,
        *,
        actor_id: str,
        workspace_id: str,
        name: str | None,
        transition: ManagedWorkspaceTransition | None,
        permission: WorkspacePermission | None,
    ) -> None:
        """Lock and recheck authority before writes. Never alter initialization policy or status."""
        with self._session_factory.begin() as session:
            actor = session.get(Account, actor_id)
            admin = SystemManagementAccessService.membership(actor, session=session, for_update=True)
            if admin is None or (
                workspace_id == admin.tenant_id and (transition is not None or permission is not None)
            ):
                raise NoPermissionError("Cannot update this workspace.")
            workspace = self._lock_for_update(session, workspace_id)
            if _is_exited(workspace):
                raise WorkspaceStatusConflictError()
            if permission is not None:
                if permission.workspace_id != workspace.id:
                    raise NoPermissionError("Mismatched policy target.")
                if permission != workspace_permission_from_tenant(workspace):
                    record_workspace_audit(
                        session,
                        workspace_id=workspace.id,
                        actor_id=actor_id,
                        action=ManagedWorkspaceAction.UPDATE_PERMISSIONS,
                    )
                workspace.custom_config_dict = {
                    **workspace.custom_config_dict,
                    "dify_plus_workspace_permissions": {
                        "allow_member_invite": permission.allow_member_invite,
                        "allow_owner_transfer": permission.allow_owner_transfer,
                    },
                }
            if transition is not None:
                if workspace.status.value != transition.expected:
                    raise WorkspaceStatusConflictError()
                workspace.status = TenantStatus(transition.target)
                action = (
                    ManagedWorkspaceAction.ARCHIVE
                    if workspace.status == TenantStatus.ARCHIVE
                    else ManagedWorkspaceAction.RESTORE
                )
                record_workspace_audit(session, workspace_id=workspace.id, actor_id=actor_id, action=action)
            if name is not None and name != workspace.name:
                workspace.name = name
                record_workspace_audit(
                    session, workspace_id=workspace.id, actor_id=actor_id, action=ManagedWorkspaceAction.RENAME
                )

    @override
    def rename(self, *, workspace_id: str, account_id: str, name: str) -> WorkspaceSnapshot:
        with self._session_factory.begin() as session:
            tenant = self._lock_for_update(session, workspace_id)
            snapshot = self._account_snapshot(session, tenant, account_id)
            tenant.name = name
            return replace(snapshot, name=name)

    @override
    def update_custom_config(
        self, *, workspace_id: str, account_id: str, changes: WorkspaceCustomConfig
    ) -> WorkspaceSnapshot:
        with self._session_factory.begin() as session:
            tenant = session.scalar(select(Tenant).where(Tenant.id == workspace_id).with_for_update())
            if tenant is None:
                raise WorkspaceNotFoundError()
            snapshot = self._account_snapshot(session, tenant, account_id)
            previous_logo_id = snapshot.custom_config.replace_webapp_logo
            if changes.replace_webapp_logo and changes.replace_webapp_logo != previous_logo_id:
                lock_and_validate_owned_upload_files_in_session(
                    session,
                    tenant_id=workspace_id,
                    upload_file_ids=(changes.replace_webapp_logo,),
                )
            tenant.custom_config_dict = {
                **tenant.custom_config_dict,
                "remove_webapp_brand": changes.remove_webapp_brand,
                "replace_webapp_logo": changes.replace_webapp_logo,
            }
            return replace(snapshot, custom_config=changes)


class WorkspaceMemberRemovalRepository(WorkspaceMemberRemovalStore):
    """Membership and resource writes bound to the member-removal transaction."""

    def __init__(self, session: Session, *, before_removal: Callable[[], None] | None = None) -> None:
        """Bind a transaction and an optional callback for validated removals."""
        self._session = session
        self._before_removal = before_removal

    @override
    def remove_member(
        self,
        *,
        workspace_id: str,
        account_id: str,
        actor_account_id: str,
        require_privileged_operator: bool,
    ) -> WorkspaceMemberRemoval:
        """Recheck removal eligibility under workspace and membership locks.

        The caller admits the actor and owns the transaction. When the workspace,
        actor, member and owner pass validation, run the callback before deleting
        the membership and reassigning its resources. The caller commits or rolls
        back the callback and removal writes together.
        """
        session = self._session
        require_clean_local_manual_session(session)
        workspace = session.scalar(
            select(Tenant).where(Tenant.id == workspace_id).with_for_update().execution_options(populate_existing=True)
        )
        if workspace is None:
            raise WorkspaceNotFoundError()
        account = session.get(Account, account_id)
        memberships = session.scalars(
            select(TenantAccountJoin)
            .where(
                TenantAccountJoin.tenant_id == workspace_id,
                TenantAccountJoin.account_id.in_(tuple(sorted({actor_account_id, account_id}))),
            )
            .order_by(TenantAccountJoin.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        membership_by_account = {membership.account_id: membership for membership in memberships}
        membership = membership_by_account.get(account_id)
        if account is None or membership is None:
            raise MemberNotInTenantError("Member not in tenant.")
        actor_membership = membership_by_account.get(actor_account_id)
        if actor_membership is None:
            raise NoPermissionError("Operator is no longer a workspace member.")
        if require_privileged_operator and actor_membership.role not in {
            TenantAccountRole.OWNER,
            TenantAccountRole.ADMIN,
        }:
            raise NoPermissionError("Operator no longer has permission to remove members.")
        if membership.role == TenantAccountRole.OWNER:
            raise NoPermissionError("The workspace owner cannot be removed.")
        owner_ids = tuple(
            session.scalars(
                select(TenantAccountJoin.account_id)
                .where(
                    TenantAccountJoin.tenant_id == workspace_id,
                    TenantAccountJoin.role == TenantAccountRole.OWNER,
                )
                .order_by(TenantAccountJoin.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        if len(owner_ids) != 1:
            raise ValueError(f"Workspace owner not found for tenant {workspace_id}.")
        owner_id = owner_ids[0]
        mark_local_manual_member_mutation(
            session, workspace_id=workspace_id, account_ids=(account_id,), kind=ManualMutationKind.MEMBER_REMOVE
        )
        if self._before_removal is not None:
            self._before_removal()
        self.persist_member_removal_effect(
            workspace_id, account_id, membership, owner_id, session=session, actor_account_id=actor_account_id
        )
        return WorkspaceMemberRemoval(account_id, account.email)

    @staticmethod
    def persist_member_removal_effect(
        workspace_id: str,
        account_id: str,
        membership: TenantAccountJoin,
        owner_id: str,
        *,
        session: Session,
        actor_account_id: str,
    ) -> None:
        """Withdraw invitation authority and hand over resources before deleting a locked membership.

        The authorized caller supplies the verified workspace owner and commits or rolls back all effects.
        """
        InvitationAuthorityRepository().set_lifecycle_state(
            session, account_id=account_id, workspace_id=workspace_id, state="withdrawn"
        )
        session.execute(
            update(App).where(App.tenant_id == workspace_id, App.maintainer == account_id).values(maintainer=owner_id)
        )
        session.execute(
            update(Dataset)
            .where(Dataset.tenant_id == workspace_id, Dataset.maintainer == account_id)
            .values(maintainer=owner_id)
        )
        from services.knowledge_fs.membership_changes import (
            KnowledgeFSWorkspaceMembershipChange,
            apply_workspace_membership_change,
        )

        apply_workspace_membership_change(
            session=session,
            tenant_id=workspace_id,
            actor_account_id=actor_account_id,
            account_ids=(account_id,),
            change=KnowledgeFSWorkspaceMembershipChange.MEMBER_REMOVED,
            removed_account_id=account_id,
            replacement_owner_account_id=owner_id,
        )
        session.delete(membership)
