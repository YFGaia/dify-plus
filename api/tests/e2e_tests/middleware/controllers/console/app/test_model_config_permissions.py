"""Integration tests for ModelConfigResource permission verification."""

import uuid
from unittest import mock

import pytest
from flask.testing import FlaskClient

from controllers.console.app import model_config as model_config_api
from controllers.console.app import wraps
from libs import login as login_lib
from libs.datetime_utils import naive_utc_now
from models import App, Tenant
from models.account import Account, TenantAccountJoin, TenantAccountRole
from models.enums import AppStatus
from models.model import AppMode
from services.app_model_config_service import AppModelConfigService


class TestModelConfigResourcePermissions:
    """Test permission verification for ModelConfigResource endpoint."""

    @pytest.fixture
    def mock_app_model(self):
        """Create a mock App model for testing."""
        app = App()
        app.id = str(uuid.uuid4())
        app.mode = AppMode.CHAT
        app.tenant_id = str(uuid.uuid4())
        app.status = AppStatus.NORMAL
        app.app_model_config_id = str(uuid.uuid4())
        return app

    @pytest.fixture
    def mock_account(self):
        """Create a mock Account for testing."""

        account = Account(name="Test User", email="test@example.com")
        account.id = str(uuid.uuid4())
        account.last_active_at = naive_utc_now()
        account.created_at = naive_utc_now()
        account.updated_at = naive_utc_now()

        # Create mock tenant
        tenant = Tenant(name="Test Tenant")
        tenant.id = str(uuid.uuid4())

        mock_session_instance = mock.Mock()

        mock_tenant_join = TenantAccountJoin(tenant_id=tenant.id, account_id=account.id, role=TenantAccountRole.OWNER)
        mock_session_instance.scalar.return_value = mock_tenant_join

        mock_session_instance.scalars.return_value.one.return_value = tenant

        account.set_current_tenant_with_session(tenant, session=mock_session_instance)
        return account

    @pytest.mark.parametrize(
        ("role", "status"),
        [
            (TenantAccountRole.OWNER, 200),
            (TenantAccountRole.ADMIN, 200),
            (TenantAccountRole.EDITOR, 200),
            (TenantAccountRole.NORMAL, 403),
            (TenantAccountRole.DATASET_OPERATOR, 403),
        ],
    )
    def test_post_requires_edit_permission(
        self,
        test_client: FlaskClient,
        auth_header,
        monkeypatch: pytest.MonkeyPatch,
        mock_app_model,
        mock_account,
        role: TenantAccountRole,
        status: int,
    ):
        """Only workspace editors and administrators can update model configuration."""
        mock_account.role = role

        mock_app_model.tenant_id = mock_account.current_tenant_id
        monkeypatch.setattr(wraps, "_load_app_model", lambda session, app_id: mock_app_model)
        monkeypatch.setattr(login_lib, "_resolve_current_user", lambda: mock_account)
        monkeypatch.setattr(login_lib, "check_csrf_token", lambda *args, **kwargs: None)

        mock_validate_config = mock.Mock(
            return_value={
                "model": {"provider": "openai", "name": "gpt-4", "mode": "chat", "completion_params": {}},
                "pre_prompt": "You are a helpful assistant.",
                "user_input_form": [],
                "dataset_query_variable": "",
                "agent_mode": {"enabled": False, "tools": []},
            }
        )
        monkeypatch.setattr(AppModelConfigService, "validate_configuration", mock_validate_config)

        # Mock app_model_config_was_updated event
        mock_event = mock.Mock()
        mock_event.send = mock.Mock()
        monkeypatch.setattr(model_config_api, "app_model_config_was_updated", mock_event)

        response = test_client.post(
            f"/console/api/apps/{mock_app_model.id}/model-config",
            headers=auth_header,
            json={
                "model": {
                    "provider": "openai",
                    "name": "gpt-4",
                    "mode": "chat",
                    "completion_params": {"temperature": 0.7, "max_tokens": 1000},
                },
                "user_input_form": [],
                "dataset_query_variable": "",
                "pre_prompt": "You are a helpful assistant.",
                "agent_mode": {"enabled": False, "tools": []},
            },
        )

        assert response.status_code == status, response.get_json()
