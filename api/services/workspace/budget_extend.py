"""Community workspace budgets cap subsequent admissions, never truncate settled charges."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol
from zoneinfo import ZoneInfo

from services.errors.workspace import WorkspaceApplicationError


class BudgetConflictError(WorkspaceApplicationError):
    """The workspace was archived or another administrator changed its limit."""


@dataclass(frozen=True)
class BillingMonth:
    """A local calendar month with half-open, naive UTC boundaries matching receipt timestamps."""

    month: str
    timezone: str
    start: datetime
    end: datetime
    current: bool

    @classmethod
    def resolve(cls, month: str | None, *, now: datetime, timezone: str) -> "BillingMonth":
        """Resolve a validated YYYY-MM or the current month using the deployment's scheduler timezone."""
        zone = ZoneInfo(timezone)
        current = now.astimezone(zone).strftime("%Y-%m")
        start = datetime.strptime(month or current, "%Y-%m").replace(tzinfo=zone)
        end = start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)
        return cls(
            month or current,
            timezone,
            start.astimezone(UTC).replace(tzinfo=None),
            end.astimezone(UTC).replace(tzinfo=None),
            month is None or month == current,
        )


@dataclass(frozen=True)
class AppSpend:
    """An application can disappear after settlement. Its receipt identity survives."""

    app_id: str
    app_name: str | None
    used_usd: Decimal
    charge_count: int


@dataclass(frozen=True)
class WorkspaceSpend:
    """Personal and key counters describe subsets of usage. Only used_usd is a charge."""

    workspace_id: str
    month: str
    timezone: str
    current_month: bool
    monthly_limit_usd: Decimal | None
    used_usd: Decimal
    personal_usage_usd: Decimal
    key_usage_usd: Decimal
    charge_count: int
    unpriced_audio_count: int
    unpriced_model_count: int
    apps: tuple[AppSpend, ...]

    @property
    def remaining_usd(self) -> Decimal | None:
        """Preserve in-flight overruns as a negative remainder. No cap means no remainder."""
        return None if self.monthly_limit_usd is None else self.monthly_limit_usd - self.used_usd


class WorkspaceBudget(Protocol):
    """Scope every read to the owning tenant. Unattributed historical receipts cannot be reassigned."""

    def limit_reached(self, workspace_id: str) -> bool:
        """Given an admitted workspace, block only if settled usage has reached its configured cap."""
        ...

    def report(self, workspace_id: str, month: str | None) -> WorkspaceSpend:
        """Read totals and top apps for a validated month, rejecting a missing workspace."""
        ...

    def update(self, *, actor_id: str, workspace_id: str, expected: Decimal | None, limit: Decimal | None) -> None:
        """Recheck authority and previous limit under lock. Audit actual changes in the same transaction."""
        ...
