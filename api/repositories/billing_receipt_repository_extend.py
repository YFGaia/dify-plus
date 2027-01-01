"""Coordinate Plus receipts and limit counters in the caller's existing billing transaction."""

import logging
from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, scoped_session

from models.account import Tenant
from models.account_money_extend import AccountMoneyExtend
from models.api_token_money_extend import ApiTokenMessageJoinsExtend, ApiTokenMoneyExtend
from models.billing_receipt_extend import BillingReceiptExtend
from models.enums import ApiTokenType, CreatorUserRole, InvokeFrom
from models.model import ApiToken, App
from models.workflow import WorkflowRun
from models.workflow_account_extend import WorkflowRunAccountExtend

logger = logging.getLogger(__name__)


def _workspace_scope(
    session: Session | scoped_session, *, workflow_run_id: str | None, app_id: str | None, tenant_id: str | None
) -> tuple[str, str] | None:
    """Prefer durable run ownership. An early delivery may only use a database-verified app and workspace."""
    if workflow_run_id:
        run = session.execute(
            select(WorkflowRun.tenant_id, WorkflowRun.app_id).where(WorkflowRun.id == workflow_run_id)
        ).one_or_none()
        if run is not None:
            if (tenant_id and tenant_id != run.tenant_id) or (app_id and app_id != run.app_id):
                return None
            return run.tenant_id, run.app_id
    if not app_id:
        return None
    owner = session.scalar(select(App.tenant_id).where(App.id == app_id))
    if not owner or (tenant_id and tenant_id != owner):
        return None
    return owner, app_id


def _application_key(
    session: Session | scoped_session,
    *,
    record_id: str | None,
    scope: tuple[str, str] | None,
    admitted_key_id: str | None,
) -> str | None:
    """Resolve a persisted link or early workflow identity. Never read the token value."""
    links = select(ApiTokenMessageJoinsExtend.app_token_id).where(ApiTokenMessageJoinsExtend.record_id == record_id)
    if scope is None:
        # Preserve the original non-workspace billing path.
        return session.scalar(links.limit(1)) if record_id else None
    tenant_id, app_id = scope
    linked = session.scalars(links.distinct().limit(2)).all() if record_id else []
    if len(linked) > 1 or (linked and admitted_key_id and linked[0] != admitted_key_id):
        return None
    key_id = linked[0] if linked else admitted_key_id
    if not key_id:
        return None
    return session.scalar(
        select(ApiToken.id).where(
            ApiToken.id == key_id,
            ApiToken.type == ApiTokenType.APP,
            ApiToken.app_id == app_id,
            (ApiToken.tenant_id == tenant_id) | ApiToken.tenant_id.is_(None),
        )
    )


def claim_charge(session: Session | scoped_session, receipt: BillingReceiptExtend) -> bool:
    """Claim a receipt key. The caller must commit all counters together or roll back on error."""
    dialect = session.get_bind().dialect.name
    if dialect in {"postgresql", "sqlite"}:
        dialect_insert = sqlite.insert if dialect == "sqlite" else postgresql.insert
        key = BillingReceiptExtend.charge_key
        statement = (
            dialect_insert(BillingReceiptExtend)
            .values(
                charge_key=receipt.charge_key,
                payer_account_id=receipt.payer_account_id,
                price_usd=receipt.price_usd,
                tenant_id=receipt.tenant_id,
                app_id=receipt.app_id,
                app_token_id=receipt.app_token_id,
            )
            .on_conflict_do_nothing(index_elements=[key])
        )
        return session.scalar(statement.returning(key)) is not None

    # MySQL does not distinguish an unchanged duplicate from an insert via rowcount.
    # Flush unrelated pending work outside the savepoint and verify the exact receipt.
    session.flush()
    try:
        with session.begin_nested():
            session.add(receipt)
    except IntegrityError as exc:
        if dialect == "mysql" and exc.orig and exc.orig.args[:1] == (1062,):
            existing = session.get(BillingReceiptExtend, receipt.charge_key, with_for_update=True)
            if existing is not None and existing.charge_key == receipt.charge_key:
                return False
        raise
    return True


def record_unpriced_audio(
    session: Session,
    *,
    tenant_id: str,
    app_id: str | None,
    account_id: str | None,
    key_id: str | None,
    charge_key: str,
) -> None:
    """Count a completed audio invocation once without altering any monetary counter.

    A plugin may have only a verified tenant. App-scoped operations must verify the
    original owner, and only a verified application key may be attached to them.
    """
    if app_id:
        scope = _workspace_scope(session, workflow_run_id=None, tenant_id=tenant_id, app_id=app_id)
        if not scope:
            logger.warning("Skipped audio usage because the application workspace could not be verified")
            return
        key_id = _application_key(session, record_id=None, scope=scope, admitted_key_id=key_id)
    else:
        if not session.scalar(select(Tenant.id).where(Tenant.id == tenant_id)):
            logger.warning("Skipped audio usage because the workspace could not be verified")
            return
        account_id = key_id = None
    claim_charge(
        session,
        BillingReceiptExtend(
            charge_key=charge_key,
            tenant_id=tenant_id,
            app_id=app_id,
            payer_account_id=account_id,
            app_token_id=key_id,
            price_usd=Decimal(0),
        ),
    )


def _increment_personal_usage(
    session: Session | scoped_session, account_id: str, price_usd: Decimal, initial_quota: Decimal | None
) -> None:
    """Create or increment atomically. Concurrent first charges never reset an administrator's limit."""
    values = {"account_id": account_id, "used_quota": price_usd, "total_quota": initial_quota}
    used = func.coalesce(AccountMoneyExtend.used_quota, 0) + price_usd
    dialect = session.get_bind().dialect.name
    if dialect in {"mysql", "mariadb"}:
        session.execute(mysql.insert(AccountMoneyExtend).values(**values).on_duplicate_key_update(used_quota=used))
    elif dialect in {"postgresql", "sqlite"}:
        dialect_insert = sqlite.insert if dialect == "sqlite" else postgresql.insert
        session.execute(
            dialect_insert(AccountMoneyExtend)
            .values(**values)
            .on_conflict_do_update(index_elements=[AccountMoneyExtend.account_id], set_={"used_quota": used})
        )
    else:
        raise ValueError(f"Unsupported quota database dialect: {dialect}")


def record_charge(
    session: Session | scoped_session,
    *,
    charge_key: str,
    record_id: str | None,
    app_id: str | None,
    invoke_from: str | None,
    payer_account_id: str | None,
    price_usd: Decimal,
    workspace_billing: bool,
    initial_quota: Decimal | None,
    workflow_run_id: str | None = None,
    created_by_role: str | None = None,
    tenant_id: str | None = None,
    admitted_key_id: str | None = None,
) -> bool:
    """Stage measured usage and any applicable limits. The caller owns commit and rollback.

    A zero Community receipt reserves the execution identity, never a monetary limit.
    A later verified price may settle that exact scope once. Positive receipts are immutable.
    """
    if not price_usd.is_finite() or price_usd < 0 or (not workspace_billing and not price_usd):
        return False
    scope = None
    if workspace_billing:
        scope = _workspace_scope(session, workflow_run_id=workflow_run_id, app_id=app_id, tenant_id=tenant_id)
        if not scope:
            # An unverified workspace must never fall back to charging the account or key.
            logger.warning("Skipped billing because the application workspace could not be verified")
            return False
    key_id = _application_key(session, record_id=record_id, scope=scope, admitted_key_id=admitted_key_id)
    if workspace_billing and (invoke_from == InvokeFrom.SERVICE_API or key_id):
        payer_account_id = None
    elif (
        scope
        and workflow_run_id
        and payer_account_id
        and not invoke_from
        and created_by_role == CreatorUserRole.END_USER
    ):
        # Older queued tasks lacked the entry point. Only a recorded WebApp login can
        # distinguish a personal limit user from a resource token's historical owner.
        payer_account_id = session.scalar(
            select(WorkflowRunAccountExtend.from_account_id).where(
                WorkflowRunAccountExtend.workflow_run_id == workflow_run_id,
                WorkflowRunAccountExtend.tenant_id == scope[0],
                WorkflowRunAccountExtend.app_id == scope[1],
                WorkflowRunAccountExtend.from_account_id == payer_account_id,
            )
        )
    if not payer_account_id and not scope:
        return False
    receipt = BillingReceiptExtend(
        charge_key=charge_key,
        price_usd=price_usd,
        payer_account_id=payer_account_id,
        tenant_id=scope[0] if scope else None,
        app_id=scope[1] if scope else None,
        app_token_id=key_id if scope else None,
    )
    inserted = claim_charge(session, receipt)
    if not price_usd:
        return True
    if not inserted:
        if not scope:
            return True
        # The conditional update is the sole winner even when several workers
        # deliver a late price. Never reassign a guest, old receipt, user or key.
        corrected = (
            session.query(BillingReceiptExtend)
            .filter(
                BillingReceiptExtend.charge_key == charge_key,
                BillingReceiptExtend.price_usd == 0,
                BillingReceiptExtend.tenant_id == receipt.tenant_id,
                BillingReceiptExtend.app_id == receipt.app_id,
                BillingReceiptExtend.payer_account_id == receipt.payer_account_id,
                BillingReceiptExtend.app_token_id == receipt.app_token_id,
            )
            .update({BillingReceiptExtend.price_usd: price_usd}, synchronize_session=False)
        )
        if not corrected:
            return True
    if payer_account_id:
        _increment_personal_usage(session, payer_account_id, price_usd, initial_quota)
    if key_id:
        session.execute(
            update(ApiTokenMoneyExtend)
            .where(ApiTokenMoneyExtend.app_token_id == key_id)
            .values(
                accumulated_quota=func.coalesce(ApiTokenMoneyExtend.accumulated_quota, 0) + price_usd,
                day_used_quota=func.coalesce(ApiTokenMoneyExtend.day_used_quota, 0) + price_usd,
                month_used_quota=func.coalesce(ApiTokenMoneyExtend.month_used_quota, 0) + price_usd,
            )
            .execution_options(synchronize_session=False)
        )
    return True
