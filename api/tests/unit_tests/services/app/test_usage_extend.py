from collections.abc import Generator
from dataclasses import replace
from decimal import Decimal
from unittest.mock import create_autospec

import pytest
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from core.app.entities.app_invoke_entities import AppGenerateEntity, InvokeFrom
from enums import DeploymentEdition
from graphon.model_runtime.entities.llm_entities import LLMResult, LLMUsage
from graphon.model_runtime.entities.message_entities import AssistantPromptMessage
from models.account import Tenant
from models.account_money_extend import AccountMoneyExtend
from models.api_token_money_extend import ApiTokenMoneyExtend
from models.billing_receipt_extend import BillingReceiptExtend as Receipt
from models.enums import ApiTokenType
from models.model import ApiToken
from services.app.audio.contracts import AudioAppRef, ServiceApiAudioAppRef, WebAudioAppRef
from services.app.usage_extend import ApplicationUsage
from services.auth.api_key_contracts import ServiceApiCredential
from services.entities.message_entities import MessageAccount, MessageEndUser
from services.message_suggested_questions_generator import PreparedSuggestedQuestionsModel, SuggestedQuestionsGenerator
from services.message_suggested_questions_service import SuggestedQuestionsContext
from services.webapp_actor_extend import admitted_webapp_actor
from tests.helpers.unit.config_override import apply_config_overrides
from tests.helpers.unit.core.model_fixtures import make_model_instance
from tests.helpers.unit.model_factories import make_app


@pytest.fixture
def usage_db(sqlite_session: Session) -> Session:
    sqlite_session.add_all(
        [
            make_app(),
            ApiToken(id="key", type=ApiTokenType.APP, token="ignored", app_id="app-1", tenant_id="tenant-1"),
            ApiToken(id="foreign", type=ApiTokenType.APP, token="different", app_id="other", tenant_id="tenant-1"),
        ]
    )
    sqlite_session.execute(
        insert(ApiTokenMoneyExtend).values(
            app_token_id="key",
            day_used_quota=1,
            month_used_quota=2,
            accumulated_quota=3,
        )
    )
    sqlite_session.commit()
    return sqlite_session


def test_questions_charge_the_admitted_actor_and_key_even_if_parsing_fails(
    usage_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = make_model_instance(provider="openai", model="custom")
    result = LLMResult(
        model="custom",
        message=AssistantPromptMessage(content=""),
        usage=LLMUsage.from_metadata({"total_price": "0.25", "currency": "USD"}),
    )
    monkeypatch.setattr(model, "invoke_llm", create_autospec(model.invoke_llm, return_value=result))
    prepared = PreparedSuggestedQuestionsModel(model_instance=model, completion_params={"temperature": 0.1})
    context = SuggestedQuestionsContext(
        app_id="app-1",
        tenant_id="tenant-1",
        app_mode="chat",
        message_id="msg",
        conversation_id="thread",
        actor=MessageEndUser("guest"),
        invoke_from="service-api",
        config={},
        app_token_id="key",
    )
    web = replace(context, app_token_id=None, invoke_from="web-app")
    console = replace(web, actor=MessageAccount("user"), invoke_from="explore")
    resource = replace(context, app_token_id=None)
    for request in (context, resource, web, console):
        assert SuggestedQuestionsGenerator._invoke(prepared, "history", context=request) == []
    with admitted_webapp_actor("app-1", "guest", "user"):
        assert SuggestedQuestionsGenerator._invoke(prepared, "history", context=web) == []
    receipts = usage_db.scalars(select(Receipt)).all()
    assert len(receipts) == 5
    assert all(row.charge_key.startswith("suggested-questions:") and row.tenant_id == "tenant-1" for row in receipts)
    assert sum(row.price_usd for row in receipts) == Decimal("1.25")
    assert [row.app_token_id for row in receipts].count("key") == 1
    assert [row.payer_account_id for row in receipts].count("user") == 2
    assert usage_db.scalars(select(AccountMoneyExtend)).one().used_quota == Decimal("0.50")
    key = usage_db.scalars(select(ApiTokenMoneyExtend)).one()
    assert (key.day_used_quota, key.month_used_quota, key.accumulated_quota) == (1.25, 2.25, 3.25)


def test_replayed_unpriced_audio_preserves_admitted_scope_without_monetary_counters(usage_db: Session) -> None:
    service = ServiceApiAudioAppRef(
        app_id="app-1",
        tenant_id="tenant-1",
        app_mode="chat",
        workflow_id=None,
        credential=ServiceApiCredential(token_id="key", is_resource_token=False),
        end_user_id="guest",
        external_user_id=None,
    )
    guest = WebAudioAppRef("app-1", "tenant-1", "chat", "code", "guest", None)
    with admitted_webapp_actor("app-1", "guest", "verified"):
        signed_in = ApplicationUsage.for_audio(guest, None)
    for _ in range(2):
        signed_in.audio("tts", "1")
        ApplicationUsage.for_audio(service, "owner").audio("asr", "2")
        resource = replace(service, credential=ServiceApiCredential(token_id="key", is_resource_token=True))
        ApplicationUsage.for_audio(resource, "owner").audio("asr", "3")
        ApplicationUsage.for_audio(guest, "unverified").audio("tts", "4")
        ApplicationUsage(tenant_id="tenant-1", app_id="app-1", key_id="foreign").audio("tts", "5")
        ApplicationUsage(tenant_id="foreign", app_id="app-1").audio("tts", "6")
    receipts = usage_db.scalars(select(Receipt)).all()
    assert len(receipts) == 5
    assert all(row.tenant_id == "tenant-1" and row.app_id == "app-1" and row.price_usd == 0 for row in receipts)
    assert usage_db.get_one(Receipt, "audio-unpriced:tts:1").payer_account_id == "verified"
    assert usage_db.get_one(Receipt, "audio-unpriced:asr:2").app_token_id == "key"
    assert sum(row.payer_account_id is not None for row in receipts) == 1
    assert sum(row.app_token_id is not None for row in receipts) == 1
    assert usage_db.scalar(select(AccountMoneyExtend)) is None
    assert usage_db.scalar(select(ApiTokenMoneyExtend.accumulated_quota)) == 3


def test_replay_of_one_priced_execution_cannot_change_ownership_or_charge_twice(
    usage_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    apply_config_overrides(monkeypatch, RMB_TO_USD_RATE=Decimal("7.26"))
    actor = ApplicationUsage(tenant_id="tenant-1", app_id="app-1", account_id="user")
    usage = LLMUsage.from_metadata({"total_price": "7.26", "currency": "CNY"})
    actor.suggested_questions("same", usage)
    replace(actor, account_id="other").suggested_questions("same", usage)
    actor.suggested_questions("zero", LLMUsage.empty_usage())
    actor.suggested_questions("other", LLMUsage.from_metadata({"total_price": "1", "currency": "EUR"}))
    apply_config_overrides(monkeypatch, DEPLOYMENT_EDITION=DeploymentEdition.ENTERPRISE)
    actor.suggested_questions("enterprise", usage)
    actor.audio("asr", "ignored")
    receipt = usage_db.scalars(select(Receipt)).one()
    assert (receipt.charge_key, receipt.price_usd, receipt.payer_account_id) == ("suggested-questions:same", 1, "user")
    assert usage_db.scalars(select(AccountMoneyExtend)).one().used_quota == 1


def test_autoplay_does_not_assign_service_owner_and_counts_only_complete_audio(usage_db: Session) -> None:
    entity = AppGenerateEntity(
        task_id="task",
        user_id="guest",
        app_config=AudioAppRef("app-1", "tenant-1", "chat"),
        inputs={},
        files=[],
        stream=True,
        invoke_from=InvokeFrom.SERVICE_API,
        extras={"payer_account_id": "owner", "app_token_id": "key"},
    )
    actor = ApplicationUsage.for_autoplay(entity)

    def failed() -> Generator[bytes]:
        yield b"first"
        raise RuntimeError("provider failed")

    with pytest.raises(RuntimeError):
        list(actor.audio_stream(failed()))
    stream = actor.audio_stream([b"one", b"two"])
    assert next(stream) == b"one"
    stream.close()
    assert list(actor.audio_stream([b""])) == [b""]
    assert usage_db.scalar(select(Receipt)) is None
    assert list(actor.audio_stream([b"one", b"two"])) == [b"one", b"two"]
    receipt = usage_db.scalars(select(Receipt)).one()
    assert (receipt.app_token_id, receipt.payer_account_id) == ("key", None)


def test_tenant_only_audio_does_not_invent_an_application_or_actor(usage_db: Session) -> None:
    tenant = Tenant(name="Tool workspace")
    usage_db.add(tenant)
    usage_db.commit()
    for tenant_id in (tenant.id, "unknown"):
        ApplicationUsage(tenant_id=tenant_id, account_id="owner", key_id="key").audio("asr", tenant_id)
    receipt = usage_db.scalars(select(Receipt)).one()
    assert (receipt.tenant_id, receipt.app_id, receipt.payer_account_id, receipt.app_token_id) == (
        tenant.id,
        None,
        None,
        None,
    )


def test_suggestions_with_tokens_and_no_verified_price_are_settled_once(usage_db: Session) -> None:
    actor = ApplicationUsage(tenant_id="tenant-1", app_id="app-1", account_id="user")
    for cost, currency in [("0", "USD"), ("1", "EUR")]:
        actor.suggested_questions(
            "same", LLMUsage.from_metadata({"total_tokens": 41, "total_price": cost, "currency": currency})
        )
    receipt = usage_db.scalars(select(Receipt)).one()
    assert (receipt.charge_key, receipt.price_usd, receipt.payer_account_id) == ("suggested-questions:same", 0, "user")
    assert usage_db.scalar(select(AccountMoneyExtend)) is None
    for _ in range(2):
        actor.suggested_questions("same", LLMUsage.from_metadata({"total_tokens": 41, "total_price": "1"}))
    usage_db.refresh(receipt)
    assert receipt.price_usd == 1
    assert usage_db.scalars(select(AccountMoneyExtend)).one().used_quota == 1
