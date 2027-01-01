"""Community usage of admitted secondary model calls. Never retain prompts, audio or credentials."""

from collections.abc import Generator, Iterable, Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from configs import dify_config
from core.db.session_factory import session_factory
from graphon.model_runtime.entities.llm_entities import LLMUsage
from models.enums import InvokeFrom
from repositories.billing_receipt_repository_extend import record_charge, record_unpriced_audio
from services.app.audio.contracts import AudioAppRef, InstalledAudioAppRef, ServiceApiAudioAppRef, WebAudioAppRef
from services.system_feature_service import SystemFeatureService
from services.webapp_actor_extend import verified_console_account

if TYPE_CHECKING:
    from core.app.entities.app_invoke_entities import AppGenerateEntity


def reported_tokens(usage: Mapping[str, object] | LLMUsage) -> int:
    """Use a positive provider total, or the input and output counts when the total is missing."""

    def count(name: str) -> int:
        value = usage.get(name) if isinstance(usage, Mapping) else getattr(usage, name)
        return value if type(value) is int and value > 0 else 0

    return count("total_tokens") or count("prompt_tokens") + count("completion_tokens")


def model_usage_price(total_price: object, currency: object, tokens: int, *, workspace_billing: bool) -> Decimal | None:
    """Return USD, a Community unpriced marker for measured usage, or None for an empty call."""
    unpriced = Decimal(0) if workspace_billing and tokens > 0 else None
    if total_price is None:
        return unpriced
    try:
        price = Decimal(str(total_price))
        if not price.is_finite() or price <= 0:
            return unpriced
        if currency != "USD":
            if workspace_billing and currency not in ("RMB", "CNY"):
                return unpriced
            rate = Decimal(str(dify_config.RMB_TO_USD_RATE))
            if not rate.is_finite() or rate <= 0:
                return unpriced
            price /= rate
        if workspace_billing:
            # Receipt amounts use seven decimal places. A rounded zero may be corrected later.
            price = price.quantize(Decimal("0.0000001"), rounding=ROUND_HALF_UP)
        return price or unpriced
    except InvalidOperation:
        return unpriced


@dataclass(frozen=True, slots=True, kw_only=True)
class ApplicationUsage:
    """Detached identity from generation admission. A tenant-only tool has no account or key attribution."""

    tenant_id: str
    app_id: str | None = None
    account_id: str | None = None
    key_id: str | None = None

    @classmethod
    def for_audio(cls, app: AudioAppRef, account_id: str | None) -> "ApplicationUsage":
        """Use the authenticated reference before the audio gateway strips its surface-specific fields."""
        key_id = None
        if isinstance(app, ServiceApiAudioAppRef):
            account_id = None
            key_id = None if app.credential.is_resource_token else app.credential.token_id
        elif isinstance(app, WebAudioAppRef):
            account_id = verified_console_account(app.app_id, app.end_user_id)
        elif isinstance(app, InstalledAudioAppRef):
            account_id = app.account_id
        return cls(tenant_id=app.tenant_id, app_id=app.app_id, account_id=account_id, key_id=key_id)

    @classmethod
    def for_autoplay(cls, entity: "AppGenerateEntity") -> "ApplicationUsage":
        """Capture the admitted identity before automatic playback moves to its worker thread."""
        service = entity.invoke_from == InvokeFrom.SERVICE_API
        account_id = (
            entity.user_id
            if entity.invoke_from in {InvokeFrom.EXPLORE, InvokeFrom.DEBUGGER}
            else entity.extras.get("payer_account_id")
        )
        return cls(
            tenant_id=entity.app_config.tenant_id,
            app_id=entity.app_config.app_id,
            account_id=None if service else account_id,
            key_id=entity.extras.get("app_token_id") if service else None,
        )

    def suggested_questions(self, execution_id: str, usage: LLMUsage) -> None:
        """Record measured usage once per attempt, independently of output parsing."""
        if not SystemFeatureService.supports_workspace_billing() or not isinstance(usage, LLMUsage):
            return
        price = model_usage_price(usage.total_price, usage.currency, reported_tokens(usage), workspace_billing=True)
        if price is None:
            return
        with session_factory.get_session_maker().begin() as session:
            record_charge(
                session,
                charge_key=f"suggested-questions:{execution_id}",
                record_id=None,
                app_id=self.app_id,
                tenant_id=self.tenant_id,
                invoke_from=None,
                payer_account_id=self.account_id,
                admitted_key_id=self.key_id,
                price_usd=price,
                workspace_billing=True,
                initial_quota=dify_config.ACCOUNT_TOTAL_QUOTA,
            )

    def audio(self, kind: Literal["tts", "asr"], execution_id: str) -> None:
        """Count a successful invocation. Neither audio protocol returns a price or a billable unit."""
        if not self.tenant_id or not SystemFeatureService.supports_workspace_billing():
            return
        with session_factory.get_session_maker().begin() as session:
            record_unpriced_audio(
                session,
                tenant_id=self.tenant_id,
                app_id=self.app_id,
                account_id=self.account_id,
                key_id=self.key_id,
                charge_key=f"audio-unpriced:{kind}:{execution_id}",
            )

    def audio_stream(self, chunks: Iterable[bytes]) -> Generator[bytes]:
        """Stream unchanged. Count a nonempty, fully consumed provider response exactly once."""
        execution_id = str(uuid4())
        produced_audio = False
        for chunk in chunks:
            produced_audio = produced_audio or bool(chunk)
            yield chunk
        if produced_audio:
            self.audio("tts", execution_id)
