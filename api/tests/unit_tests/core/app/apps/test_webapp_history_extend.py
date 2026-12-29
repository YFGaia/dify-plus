"""Exercise persisted WebApp ownership through the generation and migration boundaries."""

from collections.abc import Generator

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.app.apps.message_based_app_generator import MessageBasedAppGenerator
from core.app.entities.app_invoke_entities import InvokeFrom
from models.model import AppMode, Conversation, Message
from repositories.conversation_access import conversation_actor_scope, message_actor_scope
from repositories.web_migration_repository import guest_history_roots
from services.end_user_connections.entities import WebConnectionContext
from services.errors.conversation import ConversationNotExistsError
from services.webapp_actor_extend import admitted_webapp_actor
from tests.helpers.unit.model_factories import make_end_user
from tests.unit_tests.core.app.apps.test_message_based_app_generator import (
    _make_app_config,
    _make_chat_generate_entity,
    _RecordedQueueManager,
)


def test_console_history_is_private_and_cannot_be_claimed_as_guest(sqlite_session: Session) -> None:
    """The same browser can change Console accounts without sharing their signed-in history."""
    config = _make_app_config(AppMode.CHAT)
    user = make_end_user(end_user_id="user-id", app_id=config.app_id, tenant_id=config.tenant_id)
    sqlite_session.add(user)
    guest = WebConnectionContext(config.tenant_id, config.app_id, user.id, None)
    generator = MessageBasedAppGenerator()

    def generate(parent: Conversation | None = None, source: InvokeFrom = InvokeFrom.WEB_APP):
        entity = _make_chat_generate_entity(config)
        entity.invoke_from = source
        entity.extras.update(account_id="untrusted", payer_account_id="untrusted")
        return generator._init_generate_records(entity, parent, session=sqlite_session)

    public, original = generate()
    with admitted_webapp_actor(config.app_id, user.id, "owner"):
        private, first = generate()
        _, reply = generate(private)
        _, public_reply = generate(public)
        api, api_message = generate(source=InvokeFrom.SERVICE_API)
    assert all(row.from_account_id is None for row in (public, original, public_reply, api, api_message))
    assert set(sqlite_session.scalars(select(Conversation.id).where(*guest_history_roots(guest)))) == {public.id}
    for account in ("owner", "other", None):
        with admitted_webapp_actor(config.app_id, user.id, account):
            conversations = conversation_actor_scope(config.app_id, end_user_id=user.id, account_id=None)
            messages = message_actor_scope(config.app_id, end_user_id=user.id, account_id=None)
            assert bool(
                sqlite_session.scalar(select(Conversation.id).where(Conversation.id == private.id, *conversations))
            ) == (account == "owner")
            visible = set(
                sqlite_session.scalars(select(Message.id).where(Message.conversation_id == private.id, messages))
            )
            assert visible == ({first.id, reply.id} if account == "owner" else set())
            assert sqlite_session.scalar(select(Message.id).where(Message.id == public_reply.id, messages))
    with admitted_webapp_actor(config.app_id, user.id, "other"), pytest.raises(ConversationNotExistsError):
        generate(private)
    with admitted_webapp_actor(config.app_id, "other-browser", "owner"):
        scope = conversation_actor_scope(config.app_id, end_user_id="other-browser", account_id=None)
        assert sqlite_session.scalar(select(Conversation.id).where(Conversation.id == private.id, *scope)) is None
    user.account_id = "mapped"
    sqlite_session.commit()
    with admitted_webapp_actor(config.app_id, user.id, "mapped"):
        mapped, mapped_message = generate()
        assert mapped.from_account_id is None
        assert mapped_message.from_account_id is None


def test_stream_rechecks_message_ownership_after_request_scope_exits(
    sqlite_session: Session, config_overrides, monkeypatch
) -> None:
    """Web chat saves an answer during iteration, after the controller has returned."""
    from core.app.apps import message_based_app_generator as runtime
    from repositories.conversation_access import require_web_message_owner
    from services.webapp_actor_extend import verified_console_account
    from tests.helpers.unit.model_factories import make_app

    config_overrides(WEBAPP_ACCOUNT_PASSPORT_ENABLED=True)
    config = _make_app_config(AppMode.CHAT)
    entity = _make_chat_generate_entity(config)
    sqlite_session.add_all(
        [
            make_app(app_id=config.app_id, tenant_id=config.tenant_id),
            make_end_user(end_user_id=entity.user_id, app_id=config.app_id, tenant_id=config.tenant_id),
        ]
    )
    sqlite_session.commit()
    generator = MessageBasedAppGenerator()
    with admitted_webapp_actor(config.app_id, entity.user_id, "owner"):
        conversation, message = generator._init_generate_records(entity, session=sqlite_session)
        assert message.from_account_id == "owner"

        def process(_pipeline):
            require_web_message_owner(
                sqlite_session,
                tenant_id=config.tenant_id,
                app_id=config.app_id,
                end_user_id=entity.user_id,
                message_id=message.id,
            )
            yield "saved"

        monkeypatch.setattr(runtime.EasyUIBasedGenerateTaskPipeline, "process", process)
        stream = generator._handle_response(entity, _RecordedQueueManager(), conversation, message, stream=True)
    assert isinstance(stream, Generator)
    assert next(stream) == "saved"
    assert verified_console_account(config.app_id, entity.user_id) is None
    stream.close()


def test_chatflow_reconstructs_owner_before_writing_history(sqlite_session: Session, monkeypatch) -> None:
    """A queued Web Chatflow must preserve the same owner while ignoring caller-supplied IDs."""
    from types import SimpleNamespace

    from context.connection_execution import ConnectionExecutionContext
    from core.app.apps.advanced_chat import app_generator
    from core.app.entities.app_invoke_entities import AppBillingIdentity
    from models.enums import EndUserType
    from services.webapp_actor_extend import verified_console_account
    from tasks.app_generate.workflow_execute_task import AppExecutionParams, _AppRunner
    from tests.helpers.unit.model_factories import make_account
    from tests.unit_tests.core.app.apps.workflow.test_app_generator import _persist_generator_rows
    from tests.unit_tests.core.workflow.knowledge_retrieval_test_utils import make_knowledge_retriever

    model, workflow, user = _persist_generator_rows(sqlite_session)
    model.mode = AppMode.ADVANCED_CHAT
    user.type = EndUserType.BROWSER
    account = make_account()
    sqlite_session.add(account)
    sqlite_session.commit()
    params = AppExecutionParams.new(
        app_model=model,
        workflow=workflow,
        user=user,
        args={"inputs": {}, "query": "hi", "account_id": "forged"},
        invoke_from=InvokeFrom.WEB_APP,
        workflow_run_id="run",
        billing=AppBillingIdentity(payer_account_id=account.id),
    )
    runner = _AppRunner(
        session_factory=sqlite_session.get_bind(),
        exec_params=AppExecutionParams.model_validate_json(params.model_dump_json()),
        knowledge_retrieval=make_knowledge_retriever(),
    )

    def persist(generator, **kwargs):
        generator._init_generate_records(
            kwargs["application_generate_entity"], kwargs.get("conversation"), session=sqlite_session
        )
        return {}

    monkeypatch.setattr(app_generator, "db", SimpleNamespace(engine=sqlite_session.get_bind()))
    monkeypatch.setattr(app_generator.AdvancedChatAppGenerator, "_generate", persist)
    runner._run_app(app=model, workflow=workflow, user=user, session=sqlite_session, pause_state_config=None)
    assert sqlite_session.scalars(select(Conversation)).one().from_account_id == account.id
    assert sqlite_session.scalars(select(Message)).one().from_account_id == account.id

    # A second queued turn validates connection ownership before entering the generator.
    parent = sqlite_session.scalars(select(Conversation)).one()
    context = ConnectionExecutionContext(
        tenant_id=model.tenant_id,
        app_id=model.id,
        end_user_id=user.id,
        account_id=None,
        workflow_id=workflow.id,
        connection_revision="revision",
        selections=(),
    )
    followup = params.model_copy(
        update={
            "connection_context": context,
            "workflow_run_id": "next",
            "args": {**params.args, "conversation_id": parent.id},
        }
    )
    worker = _AppRunner(
        session_factory=sqlite_session.get_bind(),
        exec_params=AppExecutionParams.model_validate_json(followup.model_dump_json()),
        knowledge_retrieval=make_knowledge_retriever(),
    )
    worker._run_app(app=model, workflow=workflow, user=user, session=sqlite_session, pause_state_config=None)
    assert verified_console_account(model.id, user.id) is None
    assert list(
        sqlite_session.scalars(select(Message.from_account_id).where(Message.conversation_id == parent.id))
    ) == [account.id, account.id]
