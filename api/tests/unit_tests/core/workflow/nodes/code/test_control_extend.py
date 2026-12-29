import json
from unittest.mock import MagicMock

import pytest
from redis import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import core.workflow.nodes.code.control_extend as control_module
from core.workflow.nodes.code.control_extend import ExecutionControl
from enums.account import TenantAccountRole
from models.account import Account, Tenant, TenantAccountJoin


@pytest.fixture
def mock_redis(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    redis = MagicMock()
    monkeypatch.setattr(control_module, "redis_client", redis)
    return redis


@pytest.mark.parametrize("raw", [None, b"bad-json", b"\xff", b'{"bad":true}', b"[]", b'["owner@example.com", 1]'])
def test_invalid_or_missing_allowlist_uses_regular_sandbox(raw, mock_redis, monkeypatch):
    mock_redis.get.return_value = raw
    monkeypatch.setattr(control_module.session_factory, "create_session", lambda: pytest.fail("Unexpected DB query"))

    assert ExecutionControl().check_code("tenant") is False


@pytest.mark.parametrize("error", [RedisError("read failed"), RuntimeError("uninitialized")])
def test_redis_failure_uses_regular_sandbox(error, mock_redis):
    mock_redis.get.side_effect = error

    assert ExecutionControl().check_code("tenant") is False


@pytest.mark.parametrize("error", [SQLAlchemyError("db down"), RuntimeError("unconfigured")])
def test_db_failure_uses_regular_sandbox(error, mock_redis, monkeypatch):
    mock_redis.get.return_value = b'["owner@example.com"]'
    monkeypatch.setattr(control_module.session_factory, "create_session", MagicMock(side_effect=error))

    assert ExecutionControl().check_code("tenant") is False


def test_only_current_workspace_owner_can_authorize_full_sandbox(mock_redis, sqlite_session: Session):
    allowed = Account(name="Listed owner", email="listed@example.com")
    ordinary = Account(name="Another owner", email="other@example.com")
    allowed_workspace = Tenant(name="Allowed")
    ordinary_workspace = Tenant(name="Ordinary")
    sqlite_session.add_all([allowed, ordinary, allowed_workspace, ordinary_workspace])
    sqlite_session.add_all(
        [
            TenantAccountJoin(tenant_id=allowed_workspace.id, account_id=allowed.id, role=TenantAccountRole.OWNER),
            TenantAccountJoin(tenant_id=ordinary_workspace.id, account_id=ordinary.id, role=TenantAccountRole.OWNER),
            TenantAccountJoin(tenant_id=ordinary_workspace.id, account_id=allowed.id, role=TenantAccountRole.ADMIN),
        ]
    )
    sqlite_session.commit()
    mock_redis.get.return_value = json.dumps([allowed.email])

    assert ExecutionControl().check_code(allowed_workspace.id) is True
    assert ExecutionControl().check_code(ordinary_workspace.id) is False
