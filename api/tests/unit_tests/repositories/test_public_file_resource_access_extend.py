from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from core.tools.tool_file_manager import ToolFileManager
from enums.creator import CreatorUserRole
from graphon.file import FileTransferMethod, FileType
from graphon.variables import SegmentType
from models.account import Tenant, TenantStatus
from models.enums import ConversationFromSource
from models.model import MessageFile
from models.resource_access_extend import ResourcePolicyExtend
from models.tools import ToolFile
from models.workflow import WorkflowDraftVariableFile
from repositories.file.upload_file_delivery_repository import UploadFileDeliveryQueryRepository
from tests.helpers.unit.model_factories import (
    make_app,
    make_conversation,
    make_end_user,
    make_message,
    make_tenant,
    make_upload_file,
)


def _policy(state: str) -> ResourcePolicyExtend:
    """Allow tests to vary only enforcement while retaining the same real workspace and app."""
    return ResourcePolicyExtend(
        tenant_id="tenant-1", app_id="app-1", mode="selected", state=state, revision=1, updated_by="actor"
    )


def _attachment(file_id: str, transfer: FileTransferMethod) -> MessageFile:
    """Persist the same direct file relation used by the message generator."""
    return MessageFile(
        message_id="message-1",
        type=FileType.IMAGE,
        transfer_method=transfer,
        created_by_role=CreatorUserRole.ACCOUNT,
        created_by="account-1",
        upload_file_id=file_id,
    )


def test_signed_upload_metadata_excludes_restricted_app_files(sqlite_session_factory: sessionmaker[Session]) -> None:
    """End users, attachments and draft offloads are distinct authoritative links; ordinary uploads are unaffected."""
    files = UploadFileDeliveryQueryRepository(session_factory=sqlite_session_factory)
    with sqlite_session_factory.begin() as session:
        session.add_all(
            [
                make_tenant(),
                make_app(),
                make_end_user(app_id="app-1"),
                make_conversation(from_source=ConversationFromSource.CONSOLE),
                make_message(query="question", message=[], answer="answer", from_source=ConversationFromSource.CONSOLE),
                make_upload_file(file_id="user", created_by="end-user-1", created_by_role=CreatorUserRole.END_USER),
                make_upload_file(file_id="attachment"),
                make_upload_file(file_id="draft"),
                make_upload_file(file_id="unrelated"),
                _attachment("attachment", FileTransferMethod.LOCAL_FILE),
                WorkflowDraftVariableFile(
                    tenant_id="tenant-1",
                    app_id="app-1",
                    user_id="account-1",
                    upload_file_id="draft",
                    size=10,
                    length=None,
                    value_type=SegmentType.STRING,
                ),
            ]
        )
    for state, expected in (("shadow", True), ("active", False), ("frozen", False)):
        with sqlite_session_factory.begin() as session:
            if state == "shadow":
                session.add(_policy(state))
            else:
                session.execute(update(ResourcePolicyExtend).values(state=state))
        for file_id in ("user", "attachment", "draft"):
            assert (files.get_by_id(file_id=file_id) is not None) == expected
        assert files.get_by_id(file_id="unrelated") is not None


def test_tool_stream_rechecks_live_policy_before_storage(
    sqlite_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changing policy revokes previously available tool files before any storage request."""
    monkeypatch.setattr("core.tools.tool_file_manager.session_factory.create_session", sqlite_session_factory)
    manager = ToolFileManager()
    with sqlite_session_factory.begin() as session:
        session.add_all(
            [
                make_tenant(),
                make_app(),
                make_end_user(app_id="app-1"),
                make_conversation(from_source=ConversationFromSource.CONSOLE),
                make_message(query="question", message=[], answer="answer", from_source=ConversationFromSource.CONSOLE),
                _attachment("attachment", FileTransferMethod.TOOL_FILE),
            ]
        )
        for key in ("attachment", "user", "conversation", "unrelated"):
            file = ToolFile(
                user_id="end-user-1" if key == "user" else str(uuid4()),
                tenant_id="tenant-1",
                conversation_id="conversation-1" if key == "conversation" else None,
                file_key=key,
                mimetype="text/plain",
                name="example.txt",
                size=1,
            )
            file.id = key
            session.add(file)
    with patch("core.tools.tool_file_manager.storage") as storage:
        stream, _ = manager.get_file_generator_by_tool_file_id("conversation")
        assert stream is not None
        storage.load_stream.reset_mock()
        with sqlite_session_factory.begin() as session:
            session.add(_policy("active"))
        for key in ("attachment", "user", "conversation"):
            assert manager.get_file_generator_by_tool_file_id(key) == (None, None)
        storage.load_stream.assert_not_called()
        stream, _ = manager.get_file_generator_by_tool_file_id("unrelated")
        assert stream is not None
        storage.load_stream.assert_called_once_with("unrelated")
        storage.load_stream.reset_mock()
        with sqlite_session_factory.begin() as session:
            session.execute(update(Tenant).where(Tenant.id == "tenant-1").values(status=TenantStatus.ARCHIVE))
        assert manager.get_file_generator_by_tool_file_id("unrelated") == (None, None)
        storage.load_stream.assert_not_called()
