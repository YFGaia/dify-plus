"""Only a use reference can leave the initialization workspace. Grants never contain secrets."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from services.errors.workspace import WorkspaceApplicationError


class CredentialGrantConflictError(WorkspaceApplicationError):
    """The target, source credential or existing grant changed."""


class WorkspaceCredentialGrantKind(StrEnum):
    PROVIDER = "provider"
    MODEL = "model"
    TOOL = "tool"


@dataclass(frozen=True)
class SharedCredential:
    """Original IDs and route metadata for runtime authorization. Only model rows have a model type/name."""

    source_workspace_id: str
    credential_id: str
    kind: str
    provider: str
    model_type: str | None
    model: str | None


@dataclass(frozen=True)
class CredentialChoice:
    """A missing grant_id means unassigned. Deleted or private sources remain revocable by grant ID."""

    kind: WorkspaceCredentialGrantKind
    credential_id: str
    provider: str
    name: str
    model: str | None
    grant_id: str | None
    available: bool


@dataclass(frozen=True)
class GrantDirectory:
    workspace_id: str
    source_workspace_id: str
    can_grant: bool
    credentials: tuple[CredentialChoice, ...]


class WorkspaceCredentialGrants(Protocol):
    def directory(self, workspace_id: str) -> GrantDirectory:
        """Return eligible credential metadata and any stale grants for the selected workspace."""
        ...

    def grant(
        self, *, actor_id: str, workspace_id: str, kind: WorkspaceCredentialGrantKind, credential_id: str
    ) -> None:
        """Authorize one source route in a healthy target workspace."""
        ...

    def revoke(self, *, actor_id: str, workspace_id: str, grant_id: str) -> None:
        """Remove a specific grant without affecting a newer assignment."""
        ...
