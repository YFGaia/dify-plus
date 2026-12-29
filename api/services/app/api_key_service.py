"""Manage App API access, including Agent routes backed by an App."""

import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from machinery.context import RequestContext
from services.auth.api_key_contracts import ApiKeyCache, ApiKeyRecord

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AppApiKeyAccessState:
    is_agent_app: bool
    has_published_snapshot: bool


@dataclass(frozen=True, slots=True)
class AppApiKeyQuota:
    """Only supplied fields change. New keys default to no daily or monthly cap."""

    description: str | None = None
    day_limit_quota: float | None = None
    month_limit_quota: float | None = None


DEFAULT_APP_API_KEY_QUOTA = AppApiKeyQuota(description="默认")


@dataclass(frozen=True, slots=True)
class AppApiKeyRecord(ApiKeyRecord):
    """App-only spending figures. Accumulated usage has no lifetime cap."""

    description: str = ""
    accumulated_quota: float = 0
    day_limit_quota: float = -1
    month_limit_quota: float = -1
    day_used_quota: float = 0
    month_used_quota: float = 0


@dataclass(frozen=True, slots=True)
class AppApiKeyUsage:
    """Persisted period counters. Missing legacy limits mean unlimited, missing usage means zero."""

    day_limit: Decimal
    day_used: Decimal
    month_limit: Decimal
    month_used: Decimal


class AppApiKeyStore(Protocol):
    """Scope every operation to its workspace and app. Commit key and quota writes together.

    Creation locks the app to serialize its key limit. Update and deletion lock the key
    to exclude competing quota edits. Missing or foreign keys raise ApiKeyNotFoundError.
    """

    def account_limit_reached(self, account_id: str) -> bool: ...

    def get_usage(self, workspace_id: str, app_id: str, key_id: str) -> AppApiKeyUsage | None: ...

    def resolve_agent_app_id(self, workspace_id: str, agent_id: str) -> str: ...

    def get_access_state(self, workspace_id: str, app_id: str) -> AppApiKeyAccessState: ...

    def list_keys(self, workspace_id: str, app_id: str) -> tuple[AppApiKeyRecord, ...]: ...

    def create_key(
        self, workspace_id: str, app_id: str, *, max_keys: int, prefix: str, quota: AppApiKeyQuota
    ) -> AppApiKeyRecord: ...

    def update_key(self, workspace_id: str, app_id: str, key_id: str, quota: AppApiKeyQuota) -> AppApiKeyRecord: ...

    def delete_key(self, workspace_id: str, app_id: str, key_id: str) -> ApiKeyRecord: ...


class AppApiKeyNotReadyError(Exception):
    pass


class AppApiKeyDayLimitError(Exception):
    pass


class AppApiKeyMonthLimitError(Exception):
    pass


class AppApiKeyService:
    def __init__(self, *, keys: AppApiKeyStore, cache: ApiKeyCache) -> None:
        self._keys = keys
        self._cache = cache

    def account_limit_reached(self, account_id: str) -> bool:
        """Check a trusted payer ID. An account without a legacy balance row remains eligible."""
        return self._keys.account_limit_reached(account_id)

    def require_available_key(self, workspace_id: str, app_id: str, key_id: str) -> None:
        """Require a live key. Only period caps can prevent a call, never lifetime spending."""
        usage = self._keys.get_usage(workspace_id, app_id, key_id)
        if usage is None:
            logger.warning("No quota record for legacy application key %s", key_id)
        else:
            if usage.day_limit != -1 and usage.day_used >= usage.day_limit:
                raise AppApiKeyDayLimitError
            if usage.month_limit != -1 and usage.month_used >= usage.month_limit:
                raise AppApiKeyMonthLimitError

    def list_keys(self, context: RequestContext, app_id: str) -> tuple[AppApiKeyRecord, ...]:
        return self._keys.list_keys(context.active_workspace_id, app_id)

    def create_key(
        self, context: RequestContext, app_id: str, *, quota: AppApiKeyQuota = DEFAULT_APP_API_KEY_QUOTA
    ) -> AppApiKeyRecord:
        """Create a scoped key with initial limits. Unpublished Agent apps remain ineligible."""
        access = self._keys.get_access_state(context.active_workspace_id, app_id)
        if access.is_agent_app and not access.has_published_snapshot:
            raise AppApiKeyNotReadyError
        return self._keys.create_key(context.active_workspace_id, app_id, max_keys=10, prefix="app-", quota=quota)

    def update_key(self, context: RequestContext, app_id: str, key_id: str, quota: AppApiKeyQuota) -> AppApiKeyRecord:
        """Patch an admitted app key without changing usage and invalidate only after commit."""
        key = self._keys.update_key(context.active_workspace_id, app_id, key_id, quota)
        self._cache.delete(key.token, key.type)
        return key

    def delete_key(self, context: RequestContext, app_id: str, key_id: str) -> None:
        key = self._keys.delete_key(context.active_workspace_id, app_id, key_id)
        # External cache I/O follows the repository's committed transaction.
        self._cache.delete(key.token, key.type)

    def list_agent_keys(self, context: RequestContext, agent_id: str) -> tuple[AppApiKeyRecord, ...]:
        app_id = self._keys.resolve_agent_app_id(context.active_workspace_id, agent_id)
        return self.list_keys(context, app_id)

    def create_agent_key(self, context: RequestContext, agent_id: str) -> ApiKeyRecord:
        app_id = self._keys.resolve_agent_app_id(context.active_workspace_id, agent_id)
        return self.create_key(context, app_id)

    def delete_agent_key(self, context: RequestContext, agent_id: str, key_id: str) -> None:
        app_id = self._keys.resolve_agent_app_id(context.active_workspace_id, agent_id)
        self.delete_key(context, app_id, key_id)
