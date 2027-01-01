"""Read the existing Plus receipts once per charge, with no second balance or reset job."""

import json
from decimal import Decimal

from sqlalchemy import ColumnElement, case, func, select
from sqlalchemy.orm import Session, sessionmaker

from configs import dify_config
from libs.datetime_utils import utc_now
from models.account import Account, Tenant, TenantStatus
from models.billing_receipt_extend import BillingReceiptExtend as Receipt
from models.model import App
from repositories.workspace.audit_extend import record_workspace_audit
from services.errors.base import NoPermissionError
from services.errors.workspace import WorkspaceNotFoundError
from services.system_feature_service import SystemFeatureService
from services.system_management_access_service_extend import SystemManagementAccessService
from services.workspace.budget_extend import AppSpend, BillingMonth, BudgetConflictError, WorkspaceSpend
from services.workspace.contracts import ManagedWorkspaceAction


def _period(month: str | None) -> BillingMonth:
    """Use the same deployment timezone as the existing Plus scheduled quota tasks."""
    return BillingMonth.resolve(month, now=utc_now(), timezone=dify_config.LOG_TZ or "UTC")


def _limit(config: str | None) -> Decimal | None:
    """Only an absent or null limit is unlimited. An explicit zero blocks all new usage."""
    raw = json.loads(config).get("dify_plus_monthly_limit_usd") if config else None
    return Decimal(raw) if raw is not None else None


def _scope(workspace_id: str, period: BillingMonth) -> tuple[ColumnElement[bool], ...]:
    """Select receipts by their immutable original scope. Never infer scope from current membership."""
    return (Receipt.tenant_id == workspace_id, Receipt.created_at >= period.start, Receipt.created_at < period.end)


def workspace_limit_reached(session: Session, workspace_id: str) -> bool:
    """Use a live policy and committed receipts in the caller's read scope. Other editions retain admission."""
    if not SystemFeatureService.supports_workspace_billing():
        return False
    with session.no_autoflush:
        config = session.scalar(select(Tenant.custom_config).where(Tenant.id == workspace_id))
        limit = _limit(config)
        if limit is None:
            return False
        if limit == 0:
            return True
        used = session.scalar(select(func.sum(Receipt.price_usd)).where(*_scope(workspace_id, _period(None))))
        return used is not None and used >= limit


class WorkspaceBudgetRepository:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        """Bind the instance session factory without retaining a transaction."""
        self._session_factory = session_factory

    def limit_reached(self, workspace_id: str) -> bool:
        """Close the read transaction before a caller starts external work."""
        if not SystemFeatureService.supports_workspace_billing():
            return False
        with self._session_factory() as session:
            return workspace_limit_reached(session, workspace_id)

    def report(self, workspace_id: str, month: str | None) -> WorkspaceSpend:
        """Aggregate each receipt once. Window totals cover all applications before the top-ten cut."""
        period = _period(month)
        price = Receipt.price_usd
        spend = func.sum(price)
        scope = _scope(workspace_id, period)
        groups = (
            select(
                Receipt.app_id,
                spend.label("used"),
                func.count().label("charges"),
                func.sum(spend).over().label("total"),
                func.sum(func.count()).over().label("entries"),
                func.sum(func.sum(case((Receipt.payer_account_id.is_not(None), price), else_=0)))
                .over()
                .label("personal"),
                func.sum(func.sum(case((Receipt.app_token_id.is_not(None), price), else_=0))).over().label("keys_used"),
            )
            .where(*scope, price > 0)
            .group_by(Receipt.app_id)
            .subquery()
        )
        with self._session_factory() as session:
            tenant = session.get(Tenant, workspace_id)
            if tenant is None:
                raise WorkspaceNotFoundError()
            rows = session.execute(
                select(groups, App.name.label("app_name"))
                .outerjoin(App, (App.id == groups.c.app_id) & (App.tenant_id == workspace_id))
                .order_by(groups.c.used.desc(), groups.c.app_id)
                .limit(10)
            ).all()
            first = rows[0] if rows else None
            audio = Receipt.charge_key.startswith("audio-unpriced:")
            audio_count, model_count = session.execute(
                select(func.count(case((audio, 1))), func.count(case((~audio, 1)))).where(*scope, price == 0)
            ).one()
            return WorkspaceSpend(
                workspace_id=workspace_id,
                month=period.month,
                timezone=period.timezone,
                current_month=period.current,
                monthly_limit_usd=_limit(tenant.custom_config) if period.current else None,
                used_usd=Decimal(str(first.total)) if first else Decimal(0),
                personal_usage_usd=Decimal(str(first.personal)) if first else Decimal(0),
                key_usage_usd=Decimal(str(first.keys_used)) if first else Decimal(0),
                charge_count=int(first.entries) if first else 0,
                unpriced_audio_count=audio_count,
                unpriced_model_count=model_count,
                apps=tuple(
                    AppSpend(row.app_id, row.app_name, row.used, row.charges) for row in rows if row.app_id is not None
                ),
            )

    def update(self, *, actor_id: str, workspace_id: str, expected: Decimal | None, limit: Decimal | None) -> None:
        """Write a recurring USD cap and audit atomically. Never reset receipts or overwrite a competing edit."""
        with self._session_factory.begin() as session:
            actor = session.get(Account, actor_id)
            if SystemManagementAccessService.membership(actor, session=session, for_update=True) is None:
                raise NoPermissionError()
            tenant = session.get(Tenant, workspace_id, with_for_update=True)
            if tenant is None:
                raise WorkspaceNotFoundError()
            if tenant.status != TenantStatus.NORMAL or _limit(tenant.custom_config) != expected:
                raise BudgetConflictError()
            if expected != limit:
                tenant.custom_config_dict = {
                    **tenant.custom_config_dict,
                    "dify_plus_monthly_limit_usd": format(limit, "f") if limit is not None else None,
                }
                record_workspace_audit(
                    session,
                    workspace_id=workspace_id,
                    actor_id=actor_id,
                    action=ManagedWorkspaceAction.UPDATE_BUDGET,
                    content={
                        "previous_limit_usd": format(expected, "f") if expected is not None else None,
                        "monthly_limit_usd": format(limit, "f") if limit is not None else None,
                    },
                )
