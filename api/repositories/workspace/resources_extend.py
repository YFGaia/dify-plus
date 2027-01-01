"""Workspace resource administration through native plugin settings and tenant-scoped metadata."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from configs import dify_config
from models.account import Account, Tenant, TenantPluginInstallPermission, TenantPluginPermission, TenantStatus
from models.model import UploadFile
from models.provider import ProviderCredential, ProviderModelCredential
from models.tools import BuiltinToolProvider
from repositories.workspace.audit_extend import record_workspace_audit
from services.errors.base import NoPermissionError
from services.errors.workspace import WorkspaceNotFoundError
from services.plugin.plugin_permission_service import PluginPermissions, PluginPermissionService
from services.system_management_access_service_extend import SystemManagementAccessService
from services.workspace.contracts import ManagedWorkspaceAction
from services.workspace.resources_extend import PluginAllowlistChange, PluginPolicyConflictError, ResourceInventory


class WorkspaceResourcesRepository:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def inventory(self, workspace_id: str) -> ResourceInventory:
        """Count only local records, including files that may no longer exist in object storage."""
        with self._session_factory() as session:
            tenant = session.get(Tenant, workspace_id)
            if tenant is None:
                raise WorkspaceNotFoundError()
            permissions = PluginPermissionService.get_effective_permissions(workspace_id, session=session)
            count, size = session.execute(
                select(func.count(), func.sum(UploadFile.size)).where(UploadFile.tenant_id == workspace_id)
            ).one()
            return ResourceInventory(
                workspace_id=workspace_id,
                install_permission=permissions.install,
                plugin_allowlist=tenant.custom_config_dict.get("dify_plus_plugin_allowlist"),
                can_edit=tenant.status == TenantStatus.NORMAL and not dify_config.RBAC_ENABLED,
                file_count=count,
                file_bytes=int(size or 0),
                provider_credentials=session.scalar(
                    select(func.count()).where(ProviderCredential.tenant_id == workspace_id)
                )
                or 0,
                model_credentials=session.scalar(
                    select(func.count()).where(ProviderModelCredential.tenant_id == workspace_id)
                )
                or 0,
                tool_credentials=session.scalar(
                    select(func.count()).where(
                        BuiltinToolProvider.tenant_id == workspace_id,
                        BuiltinToolProvider.encrypted_credentials.is_not(None),
                    )
                )
                or 0,
            )

    def set_install_permission(
        self,
        *,
        actor_id: str,
        workspace_id: str,
        expected: TenantPluginInstallPermission,
        permission: TenantPluginInstallPermission,
        allowlist_change: PluginAllowlistChange | None = None,
    ) -> None:
        """Compare against the persisted local choice and stage the change with its audit event."""
        with self._session_factory.begin() as session:
            actor = session.get(Account, actor_id)
            if (
                dify_config.RBAC_ENABLED
                or SystemManagementAccessService.membership(actor, session=session, for_update=True) is None
            ):
                raise NoPermissionError()
            tenant = session.get(Tenant, workspace_id, with_for_update=True)
            if tenant is None:
                raise WorkspaceNotFoundError()
            saved = session.scalar(
                select(TenantPluginPermission).where(TenantPluginPermission.tenant_id == workspace_id).with_for_update()
            )
            defaults = PluginPermissions()
            current = saved.install_permission if saved else defaults.install
            if tenant.status != TenantStatus.NORMAL or current != expected:
                raise PluginPolicyConflictError()
            content: dict[str, str | None] = {
                "previous_install_permission": current.value,
                "install_permission": permission.value,
            }
            allowlist_changed = False
            if allowlist_change is not None:
                config = tenant.custom_config_dict
                previous = config.get("dify_plus_plugin_allowlist")
                if previous != allowlist_change.expected:
                    raise PluginPolicyConflictError()
                allowlist_changed = previous != allowlist_change.value
                if allowlist_changed:
                    config["dify_plus_plugin_allowlist"] = allowlist_change.value
                    tenant.custom_config_dict = config
                    content["previous_plugin_allowlist"] = ",".join(previous) if previous is not None else None
                    content["plugin_allowlist"] = (
                        ",".join(allowlist_change.value) if allowlist_change.value is not None else None
                    )
            if current == permission and not allowlist_changed:
                return
            if saved is None and current != permission:
                session.add(
                    TenantPluginPermission(
                        tenant_id=workspace_id, install_permission=permission, debug_permission=defaults.debug
                    )
                )
            elif saved is not None:
                saved.install_permission = permission
            record_workspace_audit(
                session,
                workspace_id=workspace_id,
                actor_id=actor_id,
                action=ManagedWorkspaceAction.UPDATE_PLUGIN_INSTALLATION,
                content=content,
            )
