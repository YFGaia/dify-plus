"""Shared workspace data, independent of service implementations."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Literal, NamedTuple

from enums import CloudPlan


@dataclass(frozen=True)
class WorkspaceCustomConfig:
    remove_webapp_brand: bool = False
    replace_webapp_logo: str | None = None


@dataclass(frozen=True)
class WorkspaceCustomConfigChanges:
    remove_webapp_brand: bool | None = None
    replace_webapp_logo: str | None = None


@dataclass(frozen=True)
class WorkspaceSnapshot:
    id: str
    name: str
    status: str
    created_at: datetime
    role: str | None = None
    custom_config: WorkspaceCustomConfig = field(default_factory=WorkspaceCustomConfig)
    has_privileged_member: bool = False
    current: bool = False
    admin_extend: bool = False
    tenant_extend: bool = False


@dataclass(frozen=True, slots=True)
class WorkspaceMemberWrite:
    workspace_id: str
    account_id: str
    role: str
    account_status: str
    created: bool


@dataclass(frozen=True, slots=True)
class WorkspaceMemberRemovalRequest:
    """Facts passed to member-removal receivers. Permission keys are absent under legacy roles."""

    workspace_id: str
    account_id: str
    actor_account_id: str
    account_status: str
    permission_keys: frozenset[str] | None
    keep_as_platform_contact: bool


@dataclass(frozen=True, slots=True)
class WorkspaceMemberRemoval:
    account_id: str
    email: str
    account_deleted: bool = False


@dataclass(frozen=True)
class WorkspacePage:
    data: tuple[WorkspaceSnapshot, ...]
    total: int
    page: int
    limit: int
    has_more: bool


class ManagedWorkspaceStatus(StrEnum):
    NORMAL = "normal"
    ARCHIVE = "archive"


class ManagedWorkspaceAction(StrEnum):
    CREATE = "managed_workspace.create"
    RENAME = "managed_workspace.rename"
    ARCHIVE = "managed_workspace.archive"
    RESTORE = "managed_workspace.restore"
    UPDATE_PERMISSIONS = "managed_workspace.update_permissions"
    ADD_MEMBER = "managed_workspace.add_member"
    TRANSFER_OWNER = "managed_workspace.transfer_owner"
    UPDATE_PLUGIN_INSTALLATION = "managed_workspace.update_plugin_installation"
    GRANT_CREDENTIAL = "managed_workspace.grant_credential"
    REVOKE_CREDENTIAL = "managed_workspace.revoke_credential"
    UPDATE_BUDGET = "managed_workspace.update_budget"
    EXIT = "managed_workspace.exit"
    RECOVER = "managed_workspace.recover"


@dataclass(frozen=True)
class ManagedWorkspaceAuditFilter:
    """Optional filters use inclusive UTC boundaries. An empty operator includes all accounts."""

    operator: str
    action: ManagedWorkspaceAction | None
    start_at: datetime | None
    end_at: datetime | None
    page: int
    limit: int


@dataclass(frozen=True)
class ManagedWorkspaceAuditEvent:
    """Only approved metadata. Deleted operators have no display name."""

    id: str
    created_at: datetime
    operator_id: str
    operator_name: str | None
    action: ManagedWorkspaceAction


@dataclass(frozen=True)
class ManagedWorkspaceAuditPage:
    data: tuple[ManagedWorkspaceAuditEvent, ...]
    total: int
    page: int
    limit: int
    has_more: bool


@dataclass(frozen=True)
class ManagedWorkspaceTransition:
    expected: ManagedWorkspaceStatus
    target: ManagedWorkspaceStatus


@dataclass(frozen=True)
class ManagedWorkspaceImpact:
    app_count: int
    scheduled_trigger_count: int
    api_key_count: int


class WorkspaceExitBlocker(StrEnum):
    INITIAL_WORKSPACE = "initial_workspace"
    NOT_ARCHIVED = "not_archived"
    UNFINISHED_WORKFLOWS = "unfinished_workflows"


class WorkspaceExitManualCheck(StrEnum):
    BACKUPS = "backups"
    RUNNING_TASKS = "running_tasks"
    CREDENTIALS = "credentials"
    SHARED_RESOURCES = "shared_resources"
    IDENTITY_BINDINGS = "identity_bindings"
    STORAGE = "storage"
    BILLING = "billing"


class WorkspaceRecoveryCheck(StrEnum):
    OWNER_ACCESS = "owner_access"
    CREDENTIALS = "credentials"
    SCHEDULED_TASKS = "scheduled_tasks"
    RESOURCES = "resources"
    BILLING = "billing"


@dataclass(frozen=True)
class WorkspaceExitBaseline(ManagedWorkspaceImpact):
    """Only aggregate counts are retained. Zero rows cannot prove a recoverable backup."""

    member_count: int
    dataset_count: int
    agent_count: int
    knowledge_fs_count: int
    unfinished_workflow_count: int


@dataclass(frozen=True)
class WorkspaceExitRecord:
    """One reversible exit cycle. The action log retains prior cycles without user content."""

    baseline: WorkspaceExitBaseline
    exited_at: datetime
    manual_checks: tuple[WorkspaceExitManualCheck, ...]
    revoked_grant_count: int
    restored_at: datetime | None
    recovery_checks: tuple[WorkspaceRecoveryCheck, ...]


@dataclass(frozen=True)
class WorkspaceExitReview:
    baseline: WorkspaceExitBaseline
    workspace_id: str
    status: str
    is_initial: bool
    review_version: str
    exit_record: WorkspaceExitRecord | None

    @property
    def blockers(self) -> tuple[WorkspaceExitBlocker, ...]:
        """Require an archived non-initial workspace with no open runs. Keep KnowledgeFS intact."""
        blockers = []
        if self.is_initial:
            blockers.append(WorkspaceExitBlocker.INITIAL_WORKSPACE)
        if self.status != ManagedWorkspaceStatus.ARCHIVE:
            blockers.append(WorkspaceExitBlocker.NOT_ARCHIVED)
        if self.baseline.unfinished_workflow_count:
            blockers.append(WorkspaceExitBlocker.UNFINISHED_WORKFLOWS)
        return tuple(blockers)


@dataclass(frozen=True)
class ManagedWorkspaceOwner:
    id: str
    name: str
    email: str


@dataclass(frozen=True)
class ManagedWorkspace:
    """Instance metadata only. Missing or ambiguous ownership is reported as None."""

    id: str
    name: str
    status: str
    created_at: datetime
    owner: ManagedWorkspaceOwner | None
    member_count: int
    is_initial: bool
    is_exited: bool
    allow_member_invite: bool
    allow_owner_transfer: bool


@dataclass(frozen=True)
class ManagedWorkspacePage:
    data: tuple[ManagedWorkspace, ...]
    total: int
    page: int
    limit: int
    has_more: bool


@dataclass(frozen=True)
class WorkspaceFeatures:
    can_replace_logo: bool
    credits: "EffectiveCreditPool"


@dataclass(frozen=True)
class WorkspacePermission:
    workspace_id: str
    allow_member_invite: bool
    allow_owner_transfer: bool


@dataclass(frozen=True)
class CreatedWorkspace:
    id: str
    name: str
    plan: str
    status: str
    created_at: datetime | None
    updated_at: datetime | None
    encrypt_public_key: str | None
    custom_config: dict[str, object]


@dataclass(frozen=True)
class WorkspaceMembership:
    workspace_id: str
    account_id: str
    role: str


@dataclass(frozen=True, slots=True)
class OwnerTransferToken:
    email: str
    code: str
    account_id: str | None = None


@dataclass(frozen=True, slots=True)
class WorkspaceInvitationResult:
    email: str
    status: Literal["success", "already_member", "failed"]
    token: str | None = None
    message: str | None = None


@dataclass(frozen=True, slots=True)
class WorkspaceInvitation:
    workspace_id: str
    account_id: str
    email: str
    role: str
    token: str | None


@dataclass(frozen=True)
class EffectiveCreditPool:
    plan: CloudPlan | None = None
    pool_type: Literal["paid", "trial"] | None = None
    quota_limit: int | None = None
    quota_used: int | None = None
    exhausted_at: int | None = None
    next_credit_reset_date: int | None = None

    @property
    def remaining_credits(self) -> int | None:
        if self.quota_limit is None or self.quota_used is None:
            return None
        if self.is_unlimited:
            return -1
        return max(0, self.quota_limit - self.quota_used)

    @property
    def is_unlimited(self) -> bool:
        return self.quota_limit == -1

    @property
    def is_exhausted(self) -> bool:
        remaining_credits = self.remaining_credits
        return not self.is_unlimited and (remaining_credits is None or remaining_credits <= 0)


class WorkspaceRecord(NamedTuple):
    id: str
    name: str | None
    status: str
    created_at: datetime
    last_opened_at: datetime | None


class WorkspaceSummary(NamedTuple):
    id: str
    name: str | None
    plan: str
    status: str
    created_at: datetime
    last_opened_at: datetime | None
    current: bool


class WorkspaceMemberRole(NamedTuple):
    id: str
    name: str


class WorkspaceMemberRecord(NamedTuple):
    id: str
    name: str
    email: str
    avatar: str | None
    last_login_at: datetime | None
    last_active_at: datetime
    created_at: datetime
    status: str
    legacy_role: str

    @property
    def role(self) -> str:
        return self.legacy_role


@dataclass(frozen=True, slots=True)
class WorkspaceMemberPage:
    members: tuple[WorkspaceMemberRecord, ...]
    total: int
    pending_total: int = 0


class WorkspaceMemberRoleSubject(NamedTuple):
    account_id: str
    legacy_role: str


class WorkspaceMemberSummary(NamedTuple):
    id: str
    name: str
    email: str
    avatar: str | None
    last_login_at: datetime | None
    last_active_at: datetime
    created_at: datetime
    role: str
    roles: tuple[WorkspaceMemberRole, ...]
    status: str


@dataclass(frozen=True, slots=True)
class WorkspaceCreation:
    """Prepared defaults. Only administrator-created workspaces carry an audit actor distinct from the owner."""

    id: str
    name: str
    encrypt_public_key: str
    plugin_upgrade_time: int
    plugin_upgrade_settings: Mapping[str, str]
    managed_actor_id: str | None = None


@dataclass(frozen=True, slots=True)
class WorkspaceActivation:
    """Account-level Builder origin, independent of current workspace membership.

    A missing workspace ID means there is no usable membership. A missing creation
    time means no first creation or legacy baseline is recorded. Joining an
    existing workspace does not change this origin.
    """

    workspace_id: str | None
    first_workspace_created_at: datetime | None
