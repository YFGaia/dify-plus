from decimal import Decimal
from importlib import import_module
from io import StringIO
from unittest.mock import Mock

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.dialects import mysql, postgresql
from sqlalchemy.orm import Session

from models.billing_receipt_extend import BillingReceiptExtend
from repositories.billing_receipt_repository_extend import _increment_personal_usage

previous = import_module("migrations_extend.versions.2026_12_29_0001-027_billing_receipt")
migration = import_module("migrations_extend.versions.2026_12_31_0001-029_workspace_billing")


@pytest.mark.parametrize(
    ("dialect", "conflict"),
    [(postgresql.dialect(), "ON CONFLICT (account_id) DO UPDATE SET"), (mysql.dialect(), "ON DUPLICATE KEY UPDATE")],
)
def test_personal_limit_increment_compiles_as_one_atomic_upsert(dialect: sa.Dialect, conflict: str) -> None:
    session = Mock(spec=Session)
    session.get_bind.return_value.dialect = dialect
    _increment_personal_usage(session, "user", Decimal(1), Decimal(7))
    session.execute.assert_called_once()
    sql = str(session.execute.call_args.args[0].compile(dialect=dialect))
    assert conflict in sql
    update = sql.split(conflict)[1]
    assert "used_quota = (coalesce(account_money_extend.used_quota" in update
    assert "total_quota" not in update


@pytest.mark.parametrize(("dialect", "uuid_type"), [("postgresql", "UUID"), ("mysql", "CHAR(36)")])
def test_receipt_scope_compiles_without_rewriting_history(dialect: str, uuid_type: str) -> None:
    output = StringIO()
    context = MigrationContext.configure(dialect_name=dialect, opts={"as_sql": True, "output_buffer": output})
    with Operations.context(context):
        migration.upgrade()
        migration.downgrade()
    sql = output.getvalue()
    for field in ("tenant_id", "app_id", "app_token_id"):
        assert f"{field} {uuid_type}" in sql
    assert "billing_receipt_extend (tenant_id, created_at)" in sql
    assert "UPDATE " not in sql
    assert "DELETE " not in sql


def test_receipt_scope_preserves_legacy_charges_and_rejects_lossy_downgrade() -> None:
    with (
        sa.create_engine("sqlite://").begin() as connection,
        Operations.context(MigrationContext.configure(connection)),
    ):
        previous.upgrade()
        connection.exec_driver_sql(
            "INSERT INTO billing_receipt_extend (charge_key, payer_account_id, price_usd) VALUES ('old', 'user', 7)"
        )
        migration.upgrade()
        table = BillingReceiptExtend.__table__
        assert isinstance(table, sa.Table)
        receipt = connection.execute(sa.select(table)).one()
        assert (receipt.payer_account_id, receipt.price_usd) == ("user", 7)
        assert (receipt.tenant_id, receipt.app_id, receipt.app_token_id) == (None, None, None)
        indexes = sa.inspect(connection).get_indexes(table.name)
        assert [index["column_names"] for index in indexes] == [["tenant_id", "created_at"]]
        connection.execute(sa.insert(table).values(charge_key="guest", price_usd=1, tenant_id="team", app_id="app"))
        with pytest.raises(RuntimeError, match="Workspace-only receipts"):
            migration.downgrade()
        assert connection.scalar(sa.select(table.c.tenant_id).where(table.c.charge_key == "guest")) == "team"
        connection.execute(sa.delete(table).where(table.c.charge_key == "guest"))
        migration.downgrade()
        assert connection.exec_driver_sql("SELECT charge_key FROM billing_receipt_extend").scalar_one() == "old"
        columns = {column["name"]: column for column in sa.inspect(connection).get_columns(table.name)}
        assert "tenant_id" not in columns
        assert not columns["payer_account_id"]["nullable"]
