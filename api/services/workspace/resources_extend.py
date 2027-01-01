"""Instance inventory exposes counts only. The installation policy belongs to the workspace."""

from dataclasses import dataclass
from typing import Protocol

from enums.account import TenantPluginInstallPermission
from services.errors.workspace import WorkspaceApplicationError


class PluginPolicyConflictError(WorkspaceApplicationError):
    """The workspace was archived or its installation policy changed."""


@dataclass(frozen=True)
class PluginAllowlistChange:
    """An omitted change keeps the policy. A null value clears it, an empty list denies all."""

    expected: list[str] | None
    value: list[str] | None


@dataclass(frozen=True)
class ResourceInventory:
    workspace_id: str
    install_permission: TenantPluginInstallPermission
    plugin_allowlist: list[str] | None
    can_edit: bool
    file_count: int
    file_bytes: int
    provider_credentials: int
    model_credentials: int
    tool_credentials: int


class WorkspaceResources(Protocol):
    def inventory(self, workspace_id: str) -> ResourceInventory:
        """Read a target's recorded upload size and credential counts without reading secrets."""
        ...

    def set_install_permission(
        self,
        *,
        actor_id: str,
        workspace_id: str,
        expected: TenantPluginInstallPermission,
        permission: TenantPluginInstallPermission,
        allowlist_change: PluginAllowlistChange | None = None,
    ) -> None:
        """Change the installation policy and optional allowlist without changing debug permission."""
        ...
