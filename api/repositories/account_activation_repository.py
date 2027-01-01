"""SQLAlchemy repository for account invitation activation."""

from typing import override

from sqlalchemy import inspect, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from libs.datetime_utils import naive_utc_now
from models.account import Account, AccountStatus, Tenant, TenantAccountJoin, TenantAccountRole, TenantStatus
from repositories.invitation_authority_repository_extend import InvitationAuthorityRepository
from repositories.workspace.workspace_repository import workspace_permission_from_tenant
from services.account_activation_service import (
    AccountActivationRepository,
    ActivationCommitOutcomeUnknownError,
    InvalidAccountInitializationError,
    _PreparedBoundInitialization,
    _PreparedInvitedInitialization,
)
from services.entities.account_activation_entities import (
    AccountInvitation,
    AccountSetup,
    ActivationPersistenceResult,
    InvitationToken,
    InvitedAccountObservation,
)


class SQLAlchemyAccountActivationRepository(AccountActivationRepository[Account, Session]):
    def __init__(self, session_factory: sessionmaker[Session], *, use_local_permissions: bool = False) -> None:
        """Use Community policy when configured. Other deployments preserve their existing activation flow."""
        self._session_factory = session_factory
        self._use_local_permissions = use_local_permissions

    @override
    def persist_initialization(
        self,
        prepared: _PreparedBoundInitialization | _PreparedInvitedInitialization,
        *,
        account: Account,
        session: Session,
    ) -> None:
        """Apply an exact, one-use account preparation to a clean locked root without flushing or committing."""
        if (
            not isinstance(session, Session)
            or not session.is_active
            or (transaction := session.get_transaction()) is None
            or not transaction.is_active
            or session.in_nested_transaction()
            or session.new
            or session.dirty
            or session.deleted
            or type(account) is not Account
        ):
            raise InvalidAccountInitializationError
        state = inspect(account)
        observed = {"id", "email", "status", "initialized_at"}
        setup_fields = {"name", "interface_language", "timezone", "interface_theme"}
        if (
            not state.persistent
            or state.session is not session
            or (observed | setup_fields) & (state.unloaded | state.expired_attributes)
            or account.id != prepared.account_id
            or account.email != prepared.account_email
            or account.status != prepared.account_status
            or account.initialized_at != prepared.initialized_at
            or account.status not in {"pending", "uninitialized", "active"}
        ):
            raise InvalidAccountInitializationError
        if type(prepared) is _PreparedInvitedInitialization and any(
            getattr(account, name) != getattr(prepared.observation, name) for name in setup_fields
        ):
            raise InvalidAccountInitializationError
        if prepared.setup is None:
            if account.initialized_at is None or (
                account.status == "active" and type(prepared) is not _PreparedInvitedInitialization
            ):
                raise InvalidAccountInitializationError
            if account.status != "active":
                self.persist_account_active_status(account)
        else:
            if account.initialized_at is not None:
                raise InvalidAccountInitializationError
            self.persist_account_setup(account, prepared.setup)

    @override
    def observe_invited_account(self, invitation: AccountInvitation) -> InvitedAccountObservation | None:
        """Close a short exact-account/normal-workspace read before eligibility I/O.

        The service validates identifiers before this read. A caller must still
        lock and refresh all required rows and recheck token/policy at its final
        barrier; this observation owns neither locks nor invitation consumption.
        """
        with self._session_factory() as session:
            row = session.execute(
                select(
                    Account.initialized_at,
                    Account.name,
                    Account.interface_language,
                    Account.timezone,
                    Account.interface_theme,
                )
                .join(Tenant, Tenant.id == invitation.workspace_id)
                .where(
                    Account.id == invitation.account_id,
                    Account.email == invitation.account_email,
                    Account.status == invitation.account_status,
                    Tenant.status == TenantStatus.NORMAL,
                )
            ).one_or_none()
            return InvitedAccountObservation(invitation, *row) if row is not None else None

    @override
    def resolve(self, invitation: InvitationToken) -> AccountInvitation | None:
        with self._session_factory() as session:
            tenant = session.scalar(
                select(Tenant).where(
                    Tenant.id == invitation.workspace_id,
                    Tenant.status == TenantStatus.NORMAL,
                )
            )
            if tenant is None:
                return None

            account = session.scalar(
                select(Account).where(
                    Account.id == invitation.account_id,
                    Account.email == invitation.email,
                )
            )
            if account is None:
                return None

            membership_exists = (
                session.scalar(
                    select(TenantAccountJoin.id).where(
                        TenantAccountJoin.tenant_id == tenant.id,
                        TenantAccountJoin.account_id == account.id,
                    )
                )
                is not None
            )

            return AccountInvitation(
                account_id=account.id,
                account_email=account.email,
                account_status=account.status.value,
                workspace_id=tenant.id,
                workspace_name=tenant.name,
                role=invitation.role,
                requires_setup=invitation.requires_setup,
                membership_exists=membership_exists,
            )

    @override
    def activate(
        self,
        invitation: AccountInvitation,
        *,
        role: str,
        setup: AccountSetup | None,
        create_membership: bool = True,
    ) -> ActivationPersistenceResult | None:
        """Accept a validated invitation and initialize the account in one transaction.

        Completing membership does not create a workspace or change Builder history.
        Without setup, preserve the profile and advance only an uninitialized account.
        Missing accounts, workspaces, or required existing membership leave state unchanged.
        """
        with self._session_factory() as session:
            result = self.persist_activation(
                invitation, role=role, setup=setup, session=session, create_membership=create_membership
            )
            if result is None:
                return None
            # Flush failures happen before COMMIT and therefore have a known
            # rollback outcome. Only a connection loss while COMMIT is in
            # flight is ambiguous to the caller.
            session.flush()
            try:
                session.commit()
            except DBAPIError as error:
                if not error.connection_invalidated:
                    session.rollback()
                    raise
                raise ActivationCommitOutcomeUnknownError from error
            except Exception:
                session.rollback()
                raise

            return result

    @override
    def persist_activation(
        self,
        invitation: AccountInvitation,
        *,
        role: str,
        setup: AccountSetup | None,
        session: Session,
        create_membership: bool = True,
    ) -> ActivationPersistenceResult | None:
        """Recheck and persist an invitation in the caller-owned Session.

        The caller owns authorization, bounded transaction and finalization. This
        helper does not commit/rollback or consume invitations, and a returned
        result does not prove that required access/resource sync has completed.
        New membership lifecycle writes share this transaction and require
        migration 023. The account lock remains before the lifecycle lock.
        """
        target = select(Tenant).where(Tenant.id == invitation.workspace_id, Tenant.status == TenantStatus.NORMAL)
        if self._use_local_permissions:
            # Serialize the grant with archive and policy changes, including acceptance of older links.
            tenant = session.scalar(target.with_for_update().execution_options(populate_existing=True))
            if tenant is None or not workspace_permission_from_tenant(tenant).allow_member_invite:
                return None
            tenant_id = tenant.id
        else:
            tenant_id = session.scalar(target.with_only_columns(Tenant.id))
        account = session.scalar(
            select(Account)
            .where(
                Account.id == invitation.account_id,
                Account.email == invitation.account_email,
            )
            .with_for_update()
        )
        if tenant_id is None or account is None:
            return None

        membership = session.scalar(
            select(TenantAccountJoin).where(
                TenantAccountJoin.tenant_id == tenant_id,
                TenantAccountJoin.account_id == account.id,
            )
        )
        if membership is None and not create_membership:
            return None
        membership_created = membership is None
        if membership is None:
            membership = TenantAccountJoin(
                tenant_id=tenant_id,
                account_id=account.id,
                role=TenantAccountRole(role),
            )
            session.add(membership)

        if setup is not None:
            self.persist_account_setup(account, setup)
        elif account.status == AccountStatus.UNINITIALIZED:
            self.persist_account_active_status(account)
            account.initialized_at = naive_utc_now()

        session.execute(
            update(TenantAccountJoin)
            .where(
                TenantAccountJoin.account_id == account.id,
                TenantAccountJoin.tenant_id != tenant_id,
            )
            .values(current=False)
        )
        membership.current = True
        membership.last_opened_at = naive_utc_now()

        if membership_created:
            session.flush([membership])
            InvitationAuthorityRepository().record_membership_creation(
                session, account_id=account.id, workspace_id=tenant_id
            )

        return ActivationPersistenceResult(membership_created=membership_created)

    @staticmethod
    def persist_account_setup(account: Account, setup: AccountSetup) -> None:
        """Apply the existing setup fields to the caller's ORM account.

        Field assignment is not admission or initialization authorization. Callers
        must own trusted identity/status/locale checks and Session persistence;
        Account's default ACTIVE value alone does not establish initialization.
        """
        account.name = setup.name
        account.interface_language = setup.interface_language
        account.timezone = setup.timezone
        account.interface_theme = "light"
        SQLAlchemyAccountActivationRepository.persist_account_active_status(account)
        account.initialized_at = naive_utc_now()

    @staticmethod
    def persist_account_active_status(account: Account) -> None:
        """Assign the existing active status; callers own admission and persistence."""
        account.status = AccountStatus.ACTIVE
