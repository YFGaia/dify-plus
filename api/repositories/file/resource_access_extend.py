"""A public file signature carries no workspace-member identity.

Match only authoritative app relations. A filename, arbitrary URL or account ID
alone cannot establish the owner app. Keep independent user and workspace assets
on their existing delivery paths.
"""

from sqlalchemy import ColumnElement, exists, select

from enums.creator import CreatorUserRole
from models.account import Tenant, TenantStatus
from models.model import App, Conversation, EndUser, Message, MessageFile, UploadFile
from models.tools import ToolFile
from models.workflow import WorkflowDraftVariableFile
from repositories.resource_access_extend import machine_app_filter


def public_file_allowed(file: type[UploadFile] | type[ToolFile]) -> ColumnElement[bool]:
    """Require a live owner workspace and no restricted local origin before reading signed content."""
    messages = (
        select(Message.app_id)
        .join(MessageFile, MessageFile.message_id == Message.id)
        .where(MessageFile.upload_file_id == file.id)
        .correlate(file)
    )
    if file is UploadFile:
        owners = messages.union_all(
            select(WorkflowDraftVariableFile.app_id)
            .where(
                WorkflowDraftVariableFile.upload_file_id == UploadFile.id,
                WorkflowDraftVariableFile.tenant_id == UploadFile.tenant_id,
            )
            .correlate(UploadFile),
            select(EndUser.app_id)
            .where(
                UploadFile.created_by_role == CreatorUserRole.END_USER,
                EndUser.id == UploadFile.created_by,
                EndUser.tenant_id == UploadFile.tenant_id,
            )
            .correlate(UploadFile),
        )
    else:
        owners = messages.union_all(
            select(Conversation.app_id).where(Conversation.id == ToolFile.conversation_id).correlate(ToolFile),
            select(EndUser.app_id)
            .where(EndUser.id == ToolFile.user_id, EndUser.tenant_id == ToolFile.tenant_id)
            .correlate(ToolFile),
        )
    active_workspace = exists().where(Tenant.id == file.tenant_id, Tenant.status == TenantStatus.NORMAL).correlate(file)
    return active_workspace & ~exists().where(
        App.tenant_id == file.tenant_id,
        App.id.in_(owners),
        ~machine_app_filter(tenant_id=None),
    )
