from importlib import import_module
from io import StringIO

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from models.resource_access_extend import ResourceBindingExtend, ResourcePolicyEventExtend, ResourcePolicyExtend

migration = import_module("migrations_extend.versions.2026_12_30_0001-028_resource_access")


@pytest.mark.parametrize(
    ("dialect", "uuid_type", "json_type"), [("postgresql", "UUID", "JSONB"), ("mysql", "CHAR(36)", "JSON")]
)
def test_resource_migration_compiles_without_touching_legacy_rows(dialect, uuid_type, json_type) -> None:
    output = StringIO()
    context = MigrationContext.configure(dialect_name=dialect, opts={"as_sql": True, "output_buffer": output})
    with Operations.context(context):
        migration.upgrade()
        migration.downgrade()
    sql = output.getvalue()
    assert f"membership_id {uuid_type} NOT NULL" in sql
    assert f"after_snapshot {json_type} NOT NULL" in sql
    assert "DROP TABLE resource_policy_event_extend" in sql
    assert "DROP TABLE resource_binding_extend" in sql
    assert "DROP TABLE resource_policy_extend" in sql
    assert "ALTER TABLE" not in sql
    assert "INSERT" not in sql
    assert "UPDATE" not in sql


def test_resource_migration_roundtrip_and_orm_keys() -> None:
    with (
        sa.create_engine("sqlite://").begin() as connection,
        Operations.context(MigrationContext.configure(connection)),
    ):
        migration.upgrade()
        inspector = sa.inspect(connection)
        for model in (ResourcePolicyExtend, ResourceBindingExtend, ResourcePolicyEventExtend):
            table = model.__table__
            assert [column["name"] for column in inspector.get_columns(table.name)] == table.columns.keys()
            assert inspector.get_pk_constraint(table.name)["constrained_columns"] == table.primary_key.columns.keys()
        migration.downgrade()
        assert not sa.inspect(connection).get_table_names()
