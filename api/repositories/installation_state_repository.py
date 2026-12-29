"""Persistence adapter for installation setup and tenant-existence state."""

from datetime import datetime

from sqlalchemy import delete, exists, select
from sqlalchemy.orm import Session, sessionmaker

from configs import dify_config
from core.human_input_v2.shared import AccountId
from models.account import (
    Account,
    AccountStatus,
    Tenant,
    TenantAccountJoin,
    TenantAccountRole,
    TenantPluginAutoUpgradeStrategy,
)
from models.account_money_extend import AccountMoneyExtend
from models.model import DifySetup
from models.system_management_scope_extend import SystemManagementScopeExtend
from repositories.human_input_v2.sqlalchemy_contact_repository import SQLAlchemyContactRepository
from services.system_management_access_service_extend import SystemManagementAccessService


class InstallationStateRepository:
    """Read persistent state shared by installation bootstrap use cases."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def get_setup_at(self) -> datetime | None:
        with self._session_factory() as session:
            return session.scalar(select(DifySetup.setup_at).limit(1))

    def is_setup(self) -> bool:
        return self.get_setup_at() is not None

    def has_tenants(self) -> bool:
        with self._session_factory() as session:
            return session.scalar(select(exists().select_from(Tenant))) is True

    def mark_setup(self, *, attempt_id: str, account_id: str, workspace_id: str) -> None:
        """Bind the actual setup owner and workspace once, in the setup marker transaction.

        The setup lock serializes provisioning. The binding's singleton key also
        rejects competing attempts. An existing binding is never reassigned.
        """
        with self._session_factory.begin() as session:
            if session.scalar(select(DifySetup.version).limit(1)) is not None:
                raise ValueError("Setup is already initialized")
            owner = session.get(Account, account_id, with_for_update=True)
            if owner is None or owner.status != AccountStatus.ACTIVE:
                raise ValueError("Setup did not create an active owner")
            owner.set_tenant_id_with_session(workspace_id, session=session)
            SystemManagementAccessService.record_initialization(owner, session=session)
            session.add(DifySetup(version=dify_config.project.version, instance_id=attempt_id))

    def reset_setup(self, *, attempt_id: str, account_id: str, workspace_id: str | None) -> None:
        """Reconcile and remove state committed by one failed setup attempt."""
        with self._session_factory.begin() as session:
            own_setup = session.scalar(select(DifySetup).where(DifySetup.instance_id == attempt_id).with_for_update())

            workspace_ids: tuple[str, ...]
            if workspace_id is None:
                workspace_ids = tuple(
                    session.scalars(
                        select(TenantAccountJoin.tenant_id).where(
                            TenantAccountJoin.account_id == account_id,
                            TenantAccountJoin.role == TenantAccountRole.OWNER,
                        )
                    )
                )
            else:
                owned_workspace_id = session.scalar(
                    select(TenantAccountJoin.tenant_id).where(
                        TenantAccountJoin.account_id == account_id,
                        TenantAccountJoin.tenant_id == workspace_id,
                        TenantAccountJoin.role == TenantAccountRole.OWNER,
                    )
                )
                workspace_ids = (owned_workspace_id,) if owned_workspace_id is not None else ()

            anchor = session.get(SystemManagementScopeExtend, "initialization", with_for_update=True)
            if anchor is not None and anchor.tenant_id in workspace_ids:
                if own_setup is None or anchor.tenant_id != workspace_id:
                    # A different attempt owns this protected workspace.
                    return
                session.delete(anchor)
                session.flush()
            if own_setup is not None:
                session.delete(own_setup)
            if workspace_ids:
                session.execute(
                    delete(TenantPluginAutoUpgradeStrategy).where(
                        TenantPluginAutoUpgradeStrategy.tenant_id.in_(workspace_ids)
                    )
                )
                session.execute(delete(TenantAccountJoin).where(TenantAccountJoin.tenant_id.in_(workspace_ids)))
                session.execute(delete(Tenant).where(Tenant.id.in_(workspace_ids)))
            has_membership = exists().where(TenantAccountJoin.account_id == account_id)
            account = session.scalar(select(Account).where(Account.id == account_id, ~has_membership))
            if account is not None:
                SQLAlchemyContactRepository(session).delete_account_identity_after_failed_creation(
                    AccountId(account_id)
                )
                session.execute(delete(AccountMoneyExtend).where(AccountMoneyExtend.account_id == account_id))
                session.delete(account)
