"""Console contracts for existing global management operations."""

from typing import Annotated

from pydantic import UUID4, BaseModel, ConfigDict, Field, StringConstraints

from controllers.common.fields import SimpleResultResponse
from fields.base import ResponseModel


class ManagedWorkspacePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    request_id: UUID4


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
