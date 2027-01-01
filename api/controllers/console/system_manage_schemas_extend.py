"""Console contracts for existing global management operations."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Self

from pydantic import (
    UUID4,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    model_validator,
)

from controllers.common.fields import SimpleResultResponse
from fields.base import ResponseModel
from libs.datetime_utils import naive_utc_now, to_utc_timestamp
from libs.helper import EmailStr, to_timestamp
from services.workspace.contracts import ManagedWorkspaceAction, ManagedWorkspaceAuditFilter, ManagedWorkspaceStatus


class ManagedWorkspaceListQuery(BaseModel):
    page: int = Field(default=1, ge=1, le=99999)
    limit: int = Field(default=20, ge=1, le=100)
    keyword: Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)] = ""


class ManagedWorkspaceOwnerResponse(ResponseModel):
    id: str
    name: str
    email: str


class ManagedWorkspaceItemResponse(ResponseModel):
    id: str
    name: str
    status: ManagedWorkspaceStatus
    created_at: Annotated[int, BeforeValidator(to_timestamp)]
    owner: ManagedWorkspaceOwnerResponse | None
    member_count: int
    is_initial: bool
    is_exited: bool
    allow_member_invite: bool
    allow_owner_transfer: bool


class ManagedWorkspaceListResponse(ResponseModel):
    data: list[ManagedWorkspaceItemResponse]
    total: int
    page: int
    limit: int
    has_more: bool


class ManagedWorkspaceImpactResponse(ResponseModel):
    app_count: int
    scheduled_trigger_count: int
    api_key_count: int


class ManagedWorkspaceAuditQuery(BaseModel):
    page: int = Field(default=1, ge=1, le=99999)
    limit: int = Field(default=20, ge=1, le=100)
    operator: Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)] = ""
    action: ManagedWorkspaceAction | None = None
    start_at: int | None = Field(default=None, ge=0, le=253402300799)
    end_at: int | None = Field(default=None, ge=0, le=253402300799)

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        """Reject reversed ranges before constructing UTC timestamps."""
        if self.start_at is not None and self.end_at is not None and self.start_at > self.end_at:
            raise ValueError("The start time must not exceed the end time.")
        return self

    def to_filter(self) -> ManagedWorkspaceAuditFilter:
        """Convert inclusive epoch seconds to naive UTC. Without a time filter use the latest 90 days."""
        start = datetime.fromtimestamp(self.start_at, UTC).replace(tzinfo=None) if self.start_at is not None else None
        end = (
            datetime.fromtimestamp(self.end_at, UTC).replace(tzinfo=None, microsecond=999999)
            if self.end_at is not None
            else None
        )
        if start is None and end is None:
            end = naive_utc_now()
            start = end - timedelta(days=90)
        return ManagedWorkspaceAuditFilter(self.operator, self.action, start, end, self.page, self.limit)


class ManagedWorkspaceAuditEventResponse(ResponseModel):
    id: str
    created_at: Annotated[int, BeforeValidator(to_utc_timestamp)]
    operator_id: str
    operator_name: str | None
    action: ManagedWorkspaceAction


class ManagedWorkspaceAuditResponse(ResponseModel):
    data: list[ManagedWorkspaceAuditEventResponse]
    total: int
    page: int
    limit: int
    has_more: bool


ManagedWorkspaceName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class ManagedWorkspaceUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: ManagedWorkspaceName | None = None
    status: ManagedWorkspaceStatus | None = None
    expected_status: ManagedWorkspaceStatus | None = None
    allow_member_invite: StrictBool | None = None
    allow_owner_transfer: StrictBool | None = None

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        """Allow omission to preserve a value, but reject null, empty updates and incomplete transitions."""
        if not self.model_fields_set or None in self.model_dump(exclude_unset=True).values():
            raise ValueError("Provide a workspace name, status change or permission settings.")
        if (self.allow_member_invite is None) != (self.allow_owner_transfer is None):
            raise ValueError("Provide both workspace permission settings.")
        if self.status is not None or self.expected_status is not None:
            if self.status is None or self.expected_status is None or self.status == self.expected_status:
                raise ValueError("Provide the previous and new workspace statuses.")
        return self


class ManagedWorkspacePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: ManagedWorkspaceName
    request_id: UUID4
    owner_email: Annotated[EmailStr, StringConstraints(max_length=255)] | None = None


class ManagedWorkspaceResponse(ResponseModel):
    workspace_id: str


class OAuth2IntegrationSettings(BaseModel):
    # Preserve provider-specific options when a Console user edits one field.
    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    server_url: str = ""
    authorize_url: str = ""
    token_url: str = ""
    userinfo_url: str = ""
    scope: str = ""
    button_text: str = ""
    logout_url: str = ""
    redirect_uri: str = ""


class OAuth2IntegrationPayload(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    status: bool = False
    corp_id: str = ""
    agent_id: str = ""
    app_key: str = ""
    app_id: str = ""
    app_secret: str = ""
    config: OAuth2IntegrationSettings = Field(default_factory=OAuth2IntegrationSettings)


class OAuth2IntegrationResponse(ResponseModel):
    status: bool
    corp_id: str
    agent_id: str
    app_key: str
    app_id: str
    app_secret: str
    config: OAuth2IntegrationSettings


class ForwardTokenPayload(BaseModel):
    name: str


class ForwardTokenResponse(ResponseModel):
    seq: int
    name: str
    token: str
    created_at: str


class ForwardTokenListResponse(ResponseModel):
    tokens: list[ForwardTokenResponse]


class AccountQuotaPayload(BaseModel):
    account_id: str
    quota: float


class AccountQuotaResponse(ResponseModel):
    account_id: str
    ranking: int
    name: str
    email: str
    avatar: str | None
    used_quota: float
    total_quota: float
    balance: float


class AccountQuotaListResponse(ResponseModel):
    list: list[AccountQuotaResponse]
    total: int
    page: int
    page_size: int


class CodeExecutionControlPayload(BaseModel):
    email: str


class CodeExecutionControlItem(ResponseModel):
    id: str
    email: str
    created_by: str | None
    created_at: str | None


class CodeExecutionControlListResponse(ResponseModel):
    items: list[CodeExecutionControlItem]


class CodeExecutionControlRemoveResponse(SimpleResultResponse):
    cache_synced: bool


class CodeExecutionControlAddResponse(CodeExecutionControlRemoveResponse):
    item: CodeExecutionControlItem
