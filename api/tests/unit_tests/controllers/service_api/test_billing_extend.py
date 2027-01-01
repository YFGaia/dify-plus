"""Check Service API authorization and quota against the actual repositories."""

import ast
from pathlib import Path

import pytest
from sqlalchemy.orm import Session
from werkzeug.exceptions import Unauthorized

from controllers.common.errors import UnauthorizedError
from controllers.service_api import wraps
from controllers.service_api.app.error_extend import (
    AccountNoMoneyErrorExtend,
    ApiTokenDayNoMoneyErrorExtend,
    ApiTokenMonthNoMoneyErrorExtend,
)
from enums import DeploymentEdition
from extensions.ext_application_services import ApplicationServices
from models.account import TenantStatus
from models.account_money_extend import AccountMoneyExtend
from models.api_token_money_extend import ApiTokenMoneyExtend
from models.enums import ApiTokenType
from models.model import ApiToken, DatasetApiTokenBinding
from services.app_definition_query_service import ServiceApiAppRecord
from services.auth.api_key_contracts import ServiceApiCredential
from services.knowledge.admission.application import DatasetAdmissionPolicy, DatasetAdmissionScopeError
from tests.unit_tests.controllers.service_api.test_wraps import _api_token, _app_model, _persist_workspace


@pytest.fixture
def identity(sqlite_session: Session, application_service_graph: ApplicationServices, monkeypatch: pytest.MonkeyPatch):
    """Persist one live workspace and key, and use their actual service admission record."""
    tenant, account, membership = _persist_workspace(sqlite_session)
    model = _app_model(tenant_id=tenant.id)
    token = _api_token(tenant_id=tenant.id, app_id=model.id, token_type=ApiTokenType.APP)
    sqlite_session.add_all([model, token])
    sqlite_session.commit()
    monkeypatch.setattr(wraps, "application_services", lambda: application_service_graph)
    credential = ServiceApiCredential(token_id=token.id, is_resource_token=False)
    record = wraps.admit_service_api_app(tenant_id=tenant.id, app_id=model.id, credential=credential)
    return record, credential, account.id, tenant, membership


@pytest.mark.parametrize("edition", [DeploymentEdition.CLOUD, DeploymentEdition.COMMUNITY])
def test_quota_boundaries(identity, sqlite_session: Session, config_overrides, edition: DeploymentEdition) -> None:
    """Exact caps reject, -1 disables only key limits, and cumulative usage never blocks a request."""
    config_overrides(DEPLOYMENT_EDITION=edition)
    app, credential, account_id, _, _ = identity
    balance = AccountMoneyExtend(account_id=account_id, total_quota=1, used_quota=0)
    quota = ApiTokenMoneyExtend(
        app_token_id=credential.token_id,
        accumulated_quota=999,
        day_limit_quota=-1,
        month_limit_quota=-1,
        day_used_quota=0,
        month_used_quota=0,
    )
    sqlite_session.add_all([balance, quota])
    for kind, limit, used, error in [
        ("account", 1, 0.9999999, None),
        ("account", 1, 1, AccountNoMoneyErrorExtend),
        ("account", 0, 0, AccountNoMoneyErrorExtend),
        ("account", -1, 0, AccountNoMoneyErrorExtend),
        ("day", 1, 0.9999999, None),
        ("day", 1, 1, ApiTokenDayNoMoneyErrorExtend),
        ("day", 0, 0, ApiTokenDayNoMoneyErrorExtend),
        ("day", -1, 999, None),
        ("month", 1, 0.9999999, None),
        ("month", 1, 1, ApiTokenMonthNoMoneyErrorExtend),
        ("month", 0, 0, ApiTokenMonthNoMoneyErrorExtend),
        ("month", -1, 999, None),
    ]:
        balance.total_quota, balance.used_quota = 1, 0
        quota.day_limit_quota = quota.month_limit_quota = -1
        if kind == "account":
            balance.total_quota, balance.used_quota = limit, used
        else:
            setattr(quota, f"{kind}_limit_quota", limit)
            setattr(quota, f"{kind}_used_quota", used)
        sqlite_session.commit()
        if error and not (kind == "account" and edition == DeploymentEdition.COMMUNITY):
            with pytest.raises(error):
                wraps.validate_token_quota_extend(app, credential)
        else:
            assert wraps.validate_token_quota_extend(app, credential) == account_id


def test_legacy_key_missing_quota_uses_validated_app_tenant(identity, sqlite_session: Session, caplog) -> None:
    """A legacy key without tenant and limits is usable only while the matching key exists."""
    app, credential, account_id, _, _ = identity
    token = sqlite_session.get_one(ApiToken, credential.token_id)
    token.tenant_id = None
    sqlite_session.commit()
    admitted = wraps.admit_service_api_app(tenant_id=None, app_id=app.app_id, credential=credential)
    assert wraps.validate_token_quota_extend(admitted, credential) == account_id
    assert token.id in caplog.text
    sqlite_session.delete(token)
    sqlite_session.commit()
    with pytest.raises(UnauthorizedError):
        wraps.validate_token_quota_extend(admitted, credential)


def test_quota_rejects_inactive_owner(identity, sqlite_session: Session) -> None:
    """A previously admitted app cannot keep billing a removed owner or archived workspace."""
    app, credential, _, tenant, membership = identity
    tenant.status = TenantStatus.ARCHIVE
    sqlite_session.commit()
    with pytest.raises(Unauthorized):
        wraps.validate_token_quota_extend(app, credential)
    tenant.status = TenantStatus.NORMAL
    sqlite_session.delete(membership)
    sqlite_session.commit()
    with pytest.raises(Unauthorized):
        wraps.validate_token_quota_extend(app, credential)


def test_app_token_handler_signatures_match_admission() -> None:
    """All remaining ORM handlers must accept exactly the identity fields their decorator injects."""
    generation = set()
    root = Path(__file__).parents[4] / "controllers/service_api"
    for path in root.rglob("*.py"):
        for cls in (node for node in ast.parse(path.read_text()).body if isinstance(node, ast.ClassDef)):
            for method in (node for node in cls.body if isinstance(node, ast.FunctionDef)):
                for deco in method.decorator_list:
                    fn = deco.func if isinstance(deco, ast.Call) else deco
                    if isinstance(fn, ast.Name) and fn.id == "validate_app_token":
                        options = {k.arg: k.value for k in deco.keywords} if isinstance(deco, ast.Call) else {}
                        expected = {"app_model"}
                        if "fetch_user_arg" in options:
                            expected.add("end_user")
                        if "for_generation" in options and ast.literal_eval(options["for_generation"]):
                            generation.add((cls.name, method.name))
                            expected.update({"payer_account_id", "app_token_id"})
                        names = {arg.arg for arg in (*method.args.args, *method.args.kwonlyargs)}
                        assert (
                            names & {"app_model", "end_user", "api_token", "payer_account_id", "app_token_id"}
                            == expected
                        )
    assert generation == {
        (name, "post") for name in ("CompletionApi", "ChatApi", "WorkflowRunApi", "WorkflowRunByIdApi")
    }


def test_dataset_binding_is_rechecked_with_same_cached_token(
    identity, sqlite_session: Session, application_service_graph: ApplicationServices
) -> None:
    """Binding a formerly unscoped dataset key must prevent a subsequent collection read."""
    app, credential, account_id, _, _ = identity
    token = sqlite_session.get_one(ApiToken, credential.token_id)
    token.type = ApiTokenType.DATASET
    sqlite_session.commit()

    def admit(record: ServiceApiAppRecord) -> str:
        return application_service_graph.knowledge.admission.admit(
            workspace_id=record.tenant_id,
            api_key_id=credential.token_id,
            resource_dataset_ids=None,
            dataset_id=None,
            request_id="request",
            trace_id=None,
            remote_ip=None,
            policy=DatasetAdmissionPolicy(),
        ).account_id

    assert admit(app) == account_id
    sqlite_session.add(DatasetApiTokenBinding(api_token_id=token.id, dataset_id="bound"))
    sqlite_session.commit()
    with pytest.raises(DatasetAdmissionScopeError, match="not authorized"):
        admit(app)
