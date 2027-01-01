"""App API keys with tenant scoping and repository-owned transactions."""

from decimal import Decimal
from itertools import starmap
from typing import override

from sqlalchemy import Select, func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from core.agent.publish_visibility import workflow_callable_active_snapshot_filter
from models.account_money_extend import AccountMoneyExtend
from models.agent import Agent, AgentScope
from models.api_token_money_extend import ApiTokenMoneyExtend
from models.enums import ApiTokenType
from models.model import ApiToken, App, AppMode
from repositories.agent.agent_app_queries import active_app_backed_agent_filter, find_roster_agent_app_id
from repositories.resource_access_extend import app_is_restricted
from services.app.api_key_service import (
    DEFAULT_APP_API_KEY_QUOTA,
    AppApiKeyAccessState,
    AppApiKeyQuota,
    AppApiKeyRecord,
    AppApiKeyStore,
    AppApiKeyUsage,
)
from services.auth.api_key_contracts import (
    ApiKeyLimitExceededError,
    ApiKeyNotFoundError,
    ApiKeyRecord,
    ApiKeyResourceNotFoundError,
)


def account_limit_reached(session: Session, account_id: str) -> bool:
    """Read the admitted user's cap in the caller's transaction. Missing legacy rows remain unlimited."""
    money = session.scalar(select(AccountMoneyExtend).where(AccountMoneyExtend.account_id == account_id))
    return money is not None and (
        money.used_quota is None or money.total_quota is None or money.used_quota >= money.total_quota
    )


class AppApiKeyRepository(AppApiKeyStore):
    def __init__(self, *, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    @override
    def account_limit_reached(self, account_id: str) -> bool:
        """Read only the trusted payer's balance. A malformed existing balance fails closed."""
        with self._session_factory() as session:
            return account_limit_reached(session, account_id)

    @override
    def get_usage(self, workspace_id: str, app_id: str, key_id: str) -> AppApiKeyUsage | None:
        """Resolve a validated app's active key. Only a live legacy key may have no quota row."""
        with self._session_factory() as session:
            row = session.execute(
                self._keys_with_quota(workspace_id, app_id).where(ApiToken.id == key_id)
            ).one_or_none()
            if row is None:
                raise ApiKeyNotFoundError
            _, money = row
            if money is None:
                return None
            return AppApiKeyUsage(
                day_limit=money.day_limit_quota if money.day_limit_quota is not None else Decimal(-1),
                day_used=money.day_used_quota or Decimal(0),
                month_limit=money.month_limit_quota if money.month_limit_quota is not None else Decimal(-1),
                month_used=money.month_used_quota or Decimal(0),
            )

    @override
    def resolve_agent_app_id(self, workspace_id: str, agent_id: str) -> str:
        with self._session_factory() as session:
            app_id = find_roster_agent_app_id(session, tenant_id=workspace_id, agent_id=agent_id)
            if app_id is None:
                raise ApiKeyResourceNotFoundError("Agent not found.")
            return app_id

    @override
    def get_access_state(self, workspace_id: str, app_id: str) -> AppApiKeyAccessState:
        with self._session_factory() as session:
            app = self._get_app(session, workspace_id, app_id)
            if app.mode != AppMode.AGENT:
                return AppApiKeyAccessState(is_agent_app=False, has_published_snapshot=False)
            published = session.scalar(
                select(Agent.id)
                .where(
                    active_app_backed_agent_filter(workspace_id),
                    Agent.app_id == app_id,
                    workflow_callable_active_snapshot_filter(),
                )
                .limit(1)
            )
            return AppApiKeyAccessState(is_agent_app=True, has_published_snapshot=published is not None)

    @override
    def list_keys(self, workspace_id: str, app_id: str) -> tuple[AppApiKeyRecord, ...]:
        """Return scoped keys and active spending figures, including legacy keys without a quota row."""
        with self._session_factory() as session:
            self._get_app(session, workspace_id, app_id)
            query = self._keys_with_quota(workspace_id, app_id)
            return tuple(starmap(self._record, session.execute(query)))

    @override
    def create_key(
        self,
        workspace_id: str,
        app_id: str,
        *,
        max_keys: int,
        prefix: str,
        quota: AppApiKeyQuota = DEFAULT_APP_API_KEY_QUOTA,
    ) -> AppApiKeyRecord:
        """Create both rows under the app lock. A failed quota write rolls back the new key."""
        with self._session_factory.begin() as session:
            # Serialize count-and-insert for the App, including historical keys.
            self._get_app(session, workspace_id, app_id, for_update=True)
            count = session.scalar(select(func.count()).select_from(self._key_query(workspace_id, app_id).subquery()))
            if count is not None and count >= max_keys:
                raise ApiKeyLimitExceededError(max_keys)
            key = ApiToken(
                tenant_id=workspace_id,
                app_id=app_id,
                type=ApiTokenType.APP,
                token=ApiToken.generate_api_key(prefix, 24, session=session),
            )
            session.add(key)
            session.flush()
            money = self._write_quota(session, key.id, quota, existing=None)
            return self._record(key, money)

    @override
    def update_key(self, workspace_id: str, app_id: str, key_id: str, quota: AppApiKeyQuota) -> AppApiKeyRecord:
        """Lock the scoped key before adding a missing row or patching existing limits and description."""
        with self._session_factory.begin() as session:
            key = self._lock_key(session, workspace_id, app_id, key_id)
            existing = session.execute(
                select(ApiTokenMoneyExtend)
                .where(ApiTokenMoneyExtend.app_token_id == key.id, ApiTokenMoneyExtend.is_deleted.is_(False))
                .with_for_update()
            ).scalar_one_or_none()
            money = self._write_quota(session, key.id, quota, existing=existing)
            return self._record(key, money)

    @staticmethod
    def _write_quota(
        session: Session, key_id: str, changes: AppApiKeyQuota, *, existing: ApiTokenMoneyExtend | None
    ) -> ApiTokenMoneyExtend:
        """Apply supplied settings under the parent lock. Only newly inserted quotas start at zero usage."""
        if existing is None:
            existing = ApiTokenMoneyExtend(
                app_token_id=key_id,
                description="",
                accumulated_quota=0,
                day_used_quota=0,
                month_used_quota=0,
                day_limit_quota=-1,
                month_limit_quota=-1,
            )
            session.add(existing)
        if changes.description is not None:
            existing.description = changes.description
        if changes.day_limit_quota is not None:
            existing.day_limit_quota = changes.day_limit_quota
        if changes.month_limit_quota is not None:
            existing.month_limit_quota = changes.month_limit_quota
        session.flush()
        return existing

    @override
    def delete_key(self, workspace_id: str, app_id: str, key_id: str) -> ApiKeyRecord:
        """Revoke an existing key and retain its spending history in the same transaction."""
        with self._session_factory.begin() as session:
            key = self._lock_key(session, workspace_id, app_id, key_id)
            record = self._record(key, None)
            session.execute(
                update(ApiTokenMoneyExtend).where(ApiTokenMoneyExtend.app_token_id == key.id).values(is_deleted=True)
            )
            session.delete(key)
            return record

    def _lock_key(self, session: Session, workspace_id: str, app_id: str, key_id: str) -> ApiToken:
        """Lock one existing app key after validating the full workspace and app scope."""
        self._get_app(session, workspace_id, app_id)
        key = session.scalar(self._key_query(workspace_id, app_id).where(ApiToken.id == key_id).with_for_update())
        if key is None:
            raise ApiKeyNotFoundError
        return key

    @staticmethod
    def _get_app(session: Session, workspace_id: str, app_id: str, *, for_update: bool = False) -> App:
        query = select(App).where(App.id == app_id, App.tenant_id == workspace_id)
        if for_update:
            query = query.with_for_update()
        app = session.scalar(query)
        if app is not None:
            binding = app.agent_app_binding_with_session(session=session, include_archived=True)
            if binding is not None and binding.scope == AgentScope.WORKFLOW_ONLY:
                app = None
        if app is None or app_is_restricted(session, tenant_id=workspace_id, app_id=app_id):
            raise ApiKeyResourceNotFoundError("App not found.")
        return app

    @staticmethod
    def _key_query(workspace_id: str, app_id: str) -> Select[tuple[ApiToken]]:
        # Historical keys have no tenant_id; the owning App is validated first.
        return select(ApiToken).where(
            or_(ApiToken.tenant_id == workspace_id, ApiToken.tenant_id.is_(None)),
            ApiToken.type == ApiTokenType.APP,
            ApiToken.app_id == app_id,
        )

    def _keys_with_quota(self, workspace_id: str, app_id: str) -> Select[tuple[ApiToken, ApiTokenMoneyExtend]]:
        """Join optional live quotas after verifying the workspace even for keys without tenant IDs."""
        return (
            self._key_query(workspace_id, app_id)
            .join(App, App.id == ApiToken.app_id)
            .where(App.tenant_id == workspace_id)
            .add_columns(ApiTokenMoneyExtend)
            .outerjoin(
                ApiTokenMoneyExtend,
                (ApiTokenMoneyExtend.app_token_id == ApiToken.id) & ApiTokenMoneyExtend.is_deleted.is_(False),
            )
        )

    @staticmethod
    def _record(key: ApiToken, quota: ApiTokenMoneyExtend | None) -> AppApiKeyRecord:
        """Preserve key identity and timestamps even for missing or partially populated legacy quotas."""
        return AppApiKeyRecord(
            id=key.id,
            type=key.type,
            token=key.token,
            last_used_at=key.last_used_at,
            created_at=key.created_at,
            description=quota.description or "" if quota is not None else "",
            accumulated_quota=float(quota.accumulated_quota or 0) if quota is not None else 0,
            day_used_quota=float(quota.day_used_quota or 0) if quota is not None else 0,
            month_used_quota=float(quota.month_used_quota or 0) if quota is not None else 0,
            day_limit_quota=float(quota.day_limit_quota)
            if quota is not None and quota.day_limit_quota is not None
            else -1,
            month_limit_quota=float(quota.month_limit_quota)
            if quota is not None and quota.month_limit_quota is not None
            else -1,
        )
