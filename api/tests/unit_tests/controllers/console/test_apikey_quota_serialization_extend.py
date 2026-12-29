"""App-key quota responses retain JSON numbers after loading database Decimal values."""

from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from models.api_token_money_extend import ApiTokenMoneyExtend
from models.enums import ApiTokenType
from models.model import ApiToken
from tests.unit_tests.controllers.console import test_apikey as fixtures

keys_app = fixtures.keys_app
persisted_keys_app = fixtures.persisted_keys_app


@pytest.mark.parametrize("quota_state", ["persisted", "missing", "nullable"])
def test_app_key_quota_json_contract_after_orm_reload(
    sqlite_session: Session, quota_state: str, persisted_keys_app: fixtures.KeysApp
) -> None:
    session = sqlite_session
    app, _, _ = persisted_keys_app
    token = ApiToken(
        type=ApiTokenType.APP,
        token="synthetic-unit-test-token",
        app_id=str(fixtures.RESOURCE_ID),
        tenant_id="workspace",
    )
    token.id = "quota-json-token"
    session.add(token)
    amounts = {
        "day_limit_quota": Decimal("1.1234567"),
        "month_limit_quota": Decimal("2.7654321"),
        "day_used_quota": Decimal("0.0000000"),
        "month_used_quota": Decimal("0.1234567"),
        "accumulated_quota": Decimal("3.2345678"),
    }
    quota = None
    if quota_state != "missing":
        quota = ApiTokenMoneyExtend(
            app_token_id=token.id,
            description="Quota response test",
            **(amounts if quota_state == "persisted" else dict.fromkeys(amounts)),
        )
        session.add(quota)
    session.commit()
    session.expire_all()

    response = app.test_client().get(f"/app/{fixtures.RESOURCE_ID}")
    assert response.status_code == 200
    (item,) = response.get_json()["data"]

    assert item["id"] == token.id
    assert item["token"] == token.token
    assert item["created_at"] is not None
    for field, amount in amounts.items():
        value = item[field]
        assert type(value) is float
        expected = float(amount) if quota_state == "persisted" else (-1.0 if "limit" in field else 0.0)
        assert value == expected
        if quota_state == "nullable":
            # The API normalizes legacy NULLs without changing the stored fields.
            assert quota is not None
            assert getattr(quota, field) is None
        if quota_state == "persisted":
            assert quota is not None
            assert isinstance(getattr(quota, field), Decimal)
            assert getattr(quota, field) == amount
