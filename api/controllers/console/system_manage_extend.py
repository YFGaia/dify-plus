"""
Extend: 系统管理功能 — Controller 路由与权限装饰器
迁移自 Admin Center (Go+Vue) 至 Dify Console 原生技术栈
"""

import logging
from collections.abc import Callable
from functools import wraps
from uuid import UUID, uuid5

from flask import abort, make_response, request
from flask_restx import Resource
from pydantic import BaseModel, ValidationError

from controllers.common.fields import SimpleResultResponse
from controllers.common.schema import (
    query_params_from_model,
    query_params_from_request,
    register_response_schema_models,
    register_schema_models,
)
from controllers.console import api
from controllers.console.dingtalk_schemas_extend import (
    DingTalkConfigPayload,
    DingTalkConfigResponse,
    DingTalkDiagnosticPayload,
    DingTalkDiagnosticResponse,
    DingTalkRegistrationPollPayload,
    DingTalkRegistrationResponse,
    DingTalkRegistrationStartResponse,
    EmailLookupTestPayload,
    IntegrationTestResponse,
)
from controllers.console.system_manage_schemas_extend import (
    AccountQuotaListResponse,
    AccountQuotaPayload,
    CodeExecutionControlAddResponse,
    CodeExecutionControlListResponse,
    CodeExecutionControlPayload,
    CodeExecutionControlRemoveResponse,
    ForwardTokenListResponse,
    ForwardTokenPayload,
    ForwardTokenResponse,
    ManagedWorkspaceAuditQuery,
    ManagedWorkspaceAuditResponse,
    ManagedWorkspaceImpactResponse,
    ManagedWorkspaceListQuery,
    ManagedWorkspaceListResponse,
    ManagedWorkspacePayload,
    ManagedWorkspaceResponse,
    ManagedWorkspaceUpdatePayload,
    OAuth2IntegrationPayload,
    OAuth2IntegrationResponse,
)
from controllers.console.workspace.error import (
    ManagedWorkspaceOwnerUnavailableError,
    ManagedWorkspaceStatusConflictError,
)
from controllers.console.wraps import account_initialization_required, setup_required, validate_payload
from extensions.ext_application_services import application_services
from extensions.ext_database import db
from libs.external_api import error_responses
from libs.helper import dump_response
from libs.login import current_user, login_required
from libs.token import extract_refresh_token
from models.system_extend import CodeExecutionControlExtend
from services.dingtalk_auth_service_extend import DingTalkAuthError, DingTalkAuthService
from services.dingtalk_email_lookup_extend import lookup_email
from services.errors.base import NoPermissionError
from services.errors.workspace import (
    WorkspaceIDConflictError,
    WorkSpaceNotAllowedCreateError,
    WorkspaceNotFoundError,
    WorkspaceOwnerNotFoundError,
    WorkspacePostCommitNotificationError,
    WorkspacesLimitExceededError,
    WorkspaceStatusConflictError,
)
from services.system_feature_service import SystemFeatureService
from services.system_manage_extend import (
    CodeExecutionControlService,
    QuotaManageService,
    SystemIntegrationManageService,
)
from services.system_management_access_service_extend import SystemManagementAccessService
from services.workspace.contracts import ManagedWorkspaceTransition, WorkspacePermission

logger = logging.getLogger(__name__)

register_schema_models(
    api.default_namespace,
    ManagedWorkspacePayload,
    ManagedWorkspaceUpdatePayload,
    OAuth2IntegrationPayload,
    ForwardTokenPayload,
    AccountQuotaPayload,
    CodeExecutionControlPayload,
    DingTalkConfigPayload,
    EmailLookupTestPayload,
    DingTalkDiagnosticPayload,
    DingTalkRegistrationPollPayload,
)
register_response_schema_models(
    api.default_namespace,
    ManagedWorkspaceAuditResponse,
    ManagedWorkspaceImpactResponse,
    ManagedWorkspaceListResponse,
    ManagedWorkspaceResponse,
    SimpleResultResponse,
    OAuth2IntegrationResponse,
    ForwardTokenListResponse,
    ForwardTokenResponse,
    AccountQuotaListResponse,
    CodeExecutionControlListResponse,
    CodeExecutionControlAddResponse,
    CodeExecutionControlRemoveResponse,
    DingTalkConfigResponse,
    IntegrationTestResponse,
    DingTalkDiagnosticResponse,
    DingTalkRegistrationResponse,
    DingTalkRegistrationStartResponse,
)


def system_admin_required_extend[**P, R](f: Callable[P, R]) -> Callable[P, R]:
    """
    确保当前用户有系统管理权限:
    1. 用户已登录（由外层 @login_required 保证）
    2. 当前 workspace 是数据库固定关联的初始化空间
    3. 用户在该空间的实际数据库角色是 owner/admin
    """

    @wraps(f)
    def decorated(*args: P.args, **kwargs: P.kwargs) -> R:
        if not SystemManagementAccessService.can_manage(current_user, session=db.session()):
            abort(403, "System admin permission required.")
        return f(*args, **kwargs)

    return decorated


class ManagedWorkspaceExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.doc(params=query_params_from_model(ManagedWorkspaceListQuery))
    @api.response(200, "Managed workspaces", api.models[ManagedWorkspaceListResponse.__name__])
    @api.response(403, "Workspace management forbidden")
    def get(self):
        """Return one metadata page to an admitted Community administrator without changing membership."""
        if not SystemFeatureService.supports_managed_workspaces():
            abort(403, "Managed workspaces are unavailable.")
        args = query_params_from_request(ManagedWorkspaceListQuery)
        result = application_services().workspaces.management.list_managed(
            page=args.page, limit=args.limit, keyword=args.keyword
        )
        return dump_response(ManagedWorkspaceListResponse, result), 200

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models[ManagedWorkspacePayload.__name__])
    @api.response(200, "Workspace created", api.models[ManagedWorkspaceResponse.__name__])
    @api.response(403, "Workspace creation forbidden")
    @api.response(409, "Request already processed")
    @error_responses(ManagedWorkspaceOwnerUnavailableError)
    def post(self):
        """Provision for the admitted administrator or a designated active account, preserving the caller's scope."""
        if not SystemFeatureService.supports_managed_workspaces():
            abort(403, "Managed workspace creation is unavailable.")
        payload = validate_payload(ManagedWorkspacePayload, request.get_json())
        account_id = current_user.id
        workspace_id = str(uuid5(UUID(account_id), f"managed-workspace:{payload.request_id}"))
        try:
            application_services().workspaces.provisioning.create_managed_workspace(
                account_id=account_id, name=payload.name, workspace_id=workspace_id, owner_email=payload.owner_email
            )
        except WorkspaceOwnerNotFoundError as error:
            raise ManagedWorkspaceOwnerUnavailableError() from error
        except (WorkSpaceNotAllowedCreateError, WorkspacesLimitExceededError):
            abort(403, "Workspace creation is not allowed.")
        except WorkspaceIDConflictError:
            abort(409, "Workspace request already processed. Refresh the workspace list.")
        except WorkspacePostCommitNotificationError:
            # The aggregate is durable. Retrying creation would duplicate it.
            logger.exception("Workspace created but notification failed: %s", workspace_id)
        return dump_response(ManagedWorkspaceResponse, {"workspace_id": workspace_id}), 200


api.add_resource(ManagedWorkspaceExtend, "/system-manage-extend/workspaces")


class ManagedWorkspaceDetailExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models[ManagedWorkspaceUpdatePayload.__name__])
    @api.response(200, "Workspace updated", api.models[SimpleResultResponse.__name__])
    @api.response(403, "Workspace management forbidden")
    @api.response(404, "Workspace not found")
    @error_responses(ManagedWorkspaceStatusConflictError)
    def patch(self, workspace_id: UUID):
        """Update a workspace atomically for a Community administrator, preserving all memberships."""
        if not SystemFeatureService.supports_managed_workspaces():
            abort(403, "Workspace management is unavailable.")
        payload = validate_payload(ManagedWorkspaceUpdatePayload, request.get_json())
        transition = (
            ManagedWorkspaceTransition(expected=payload.expected_status, target=payload.status)
            if payload.expected_status is not None and payload.status is not None
            else None
        )
        permission = (
            WorkspacePermission(str(workspace_id), payload.allow_member_invite, payload.allow_owner_transfer)
            if payload.allow_member_invite is not None and payload.allow_owner_transfer is not None
            else None
        )
        try:
            application_services().workspaces.management.update_managed(
                actor_id=current_user.id,
                workspace_id=str(workspace_id),
                name=payload.name,
                transition=transition,
                permission=permission,
            )
        except NoPermissionError:
            abort(403, "Workspace management forbidden.")
        except WorkspaceStatusConflictError as error:
            raise ManagedWorkspaceStatusConflictError() from error
        except WorkspaceNotFoundError:
            abort(404, "Workspace not found.")
        return dump_response(SimpleResultResponse, {"result": "success"}), 200


api.add_resource(ManagedWorkspaceDetailExtend, "/system-manage-extend/workspaces/<uuid:workspace_id>")


class ManagedWorkspaceImpactExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "Workspace impact counts", api.models[ManagedWorkspaceImpactResponse.__name__])
    @api.response(403, "Workspace management forbidden")
    @api.response(404, "Workspace not found")
    def get(self, workspace_id: UUID):
        """Show counts only to an admitted Community administrator, without switching or changing the workspace."""
        if not SystemFeatureService.supports_managed_workspaces():
            abort(403, "Workspace management is unavailable.")
        try:
            impact = application_services().workspaces.management.managed_impact(workspace_id=str(workspace_id))
        except WorkspaceNotFoundError:
            abort(404, "Workspace not found.")
        response = make_response(dump_response(ManagedWorkspaceImpactResponse, impact), 200)
        response.headers["Cache-Control"] = "no-store"
        return response


api.add_resource(ManagedWorkspaceImpactExtend, "/system-manage-extend/workspaces/<uuid:workspace_id>/impact")


class ManagedWorkspaceAuditExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.doc(params=query_params_from_model(ManagedWorkspaceAuditQuery))
    @api.response(200, "Workspace administration events", api.models[ManagedWorkspaceAuditResponse.__name__])
    @api.response(403, "Workspace management forbidden")
    @api.response(404, "Workspace not found")
    def get(self, workspace_id: UUID):
        """List approved management events for one workspace. Never return raw log content or IP addresses."""
        if not SystemFeatureService.supports_managed_workspaces():
            abort(403, "Workspace management is unavailable.")
        query = query_params_from_request(ManagedWorkspaceAuditQuery)
        try:
            page = application_services().workspaces.management.managed_audit(
                workspace_id=str(workspace_id), filters=query.to_filter()
            )
        except WorkspaceNotFoundError:
            abort(404, "Workspace not found.")
        response = make_response(dump_response(ManagedWorkspaceAuditResponse, page), 200)
        response.headers["Cache-Control"] = "no-store"
        return response


api.add_resource(ManagedWorkspaceAuditExtend, "/system-manage-extend/workspaces/<uuid:workspace_id>/audit-logs")


# ==================== 钉钉配置 ====================


def _dingtalk_call(operation):
    """Translate fixed domain failures without logging input/provider exceptions."""
    try:
        return operation()
    except DingTalkAuthError as error:
        abort(error.status, error.code)
    except ValidationError:
        abort(400, "invalid_dingtalk_request")
    except Exception:
        abort(500, "dingtalk_operation_failed")


class DingTalkConfigExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "DingTalk configuration", api.models["DingTalkConfigResponse"])
    def get(self):
        return _dingtalk_call(
            lambda: dump_response(DingTalkConfigResponse, DingTalkAuthService().get(current_user))
        ), 200

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models["DingTalkConfigPayload"])
    @api.response(200, "Draft saved", api.models["DingTalkConfigResponse"])
    def post(self):
        def save():
            payload = DingTalkConfigPayload.model_validate(request.get_json() or {})
            result = DingTalkAuthService().save(current_user, payload.model_dump(exclude_none=True))
            return dump_response(DingTalkConfigResponse, result)

        return _dingtalk_call(save), 200


class DingTalkTestExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "Connection verified", api.models["IntegrationTestResponse"])
    def get(self):
        return _dingtalk_call(lambda: DingTalkAuthService().test(current_user)), 200


class DingTalkTestCallbackExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    def post(self):
        # The legacy arbitrary-code diagnostic is no longer an admission owner.
        abort(400, "browser_bound_diagnostic_required")


class DingTalkRegistrationStartExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "Registration QR ready", api.models["DingTalkRegistrationStartResponse"])
    def post(self):
        return _dingtalk_call(
            lambda: dump_response(
                DingTalkRegistrationStartResponse, DingTalkAuthService().registration_start(current_user)
            )
        ), 200


class DingTalkRegistrationPollExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models["DingTalkRegistrationPollPayload"])
    @api.response(200, "Registration status", api.models["DingTalkRegistrationResponse"])
    def post(self):
        def poll():
            payload = DingTalkRegistrationPollPayload.model_validate(request.get_json() or {})
            return dump_response(
                DingTalkRegistrationResponse,
                DingTalkAuthService().registration_poll(current_user, payload.transaction_id),
            )

        return _dingtalk_call(poll), 200


class DingTalkRegistrationCancelExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "Registration cancelled", api.models["DingTalkRegistrationResponse"])
    def delete(self, transaction_id):
        return _dingtalk_call(
            lambda: dump_response(
                DingTalkRegistrationResponse,
                DingTalkAuthService().registration_poll(current_user, transaction_id, cancel=True),
            )
        ), 200


class DingTalkDiagnosticExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models["DingTalkDiagnosticPayload"])
    @api.response(200, "Browser-bound diagnostic", api.models["DingTalkDiagnosticResponse"])
    def post(self):
        def start():
            payload = DingTalkDiagnosticPayload.model_validate(request.get_json() or {})
            service = DingTalkAuthService()
            uri, state, cookie = service.authorization_start(
                account=current_user,
                refresh_token=extract_refresh_token(request),
                bind=payload.bind_current_account,
                server_ip=request.remote_addr or "",
            )
            response = make_response(dump_response(DingTalkDiagnosticResponse, {"authorization_url": uri}))
            response.set_cookie(
                service.cookie_name(state),
                cookie,
                max_age=300,
                httponly=True,
                secure=service.callback_url().startswith("https://"),
                samesite="Lax",
                path="/console/api",
            )
            return response

        return _dingtalk_call(start)


class DingTalkEnableExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "Verified login enabled", api.models["DingTalkConfigResponse"])
    def post(self):
        return _dingtalk_call(
            lambda: dump_response(DingTalkConfigResponse, DingTalkAuthService().enable(current_user))
        ), 200


class DingTalkDisableExtend(Resource):
    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "Login disabled", api.models["DingTalkConfigResponse"])
    def post(self):
        return _dingtalk_call(
            lambda: dump_response(DingTalkConfigResponse, DingTalkAuthService().disable(current_user))
        ), 200


# ==================== OAuth2 配置 ====================


class OAuth2ConfigExtend(Resource):
    """OAuth2.0 集成配置管理"""

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "OAuth2 configuration", api.models[OAuth2IntegrationResponse.__name__])
    def get(self):
        """获取 OAuth2 配置"""
        config = SystemIntegrationManageService.get_config(classify=4)
        return dump_response(OAuth2IntegrationResponse, config, exclude_unset=True), 200

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models[OAuth2IntegrationPayload.__name__])
    @api.response(200, "OAuth2 configuration saved", api.models[SimpleResultResponse.__name__])
    def post(self):
        """保存 OAuth2 配置"""
        data = request.get_json()
        if not data:
            abort(400, "Request body is required.")
        payload = validate_payload(OAuth2IntegrationPayload, data)
        try:
            SystemIntegrationManageService.set_config(classify=4, data=payload.model_dump(exclude_unset=True))
            return dump_response(SimpleResultResponse, {"result": "success"}), 200
        except ValueError as e:
            abort(400, str(e))
        except Exception as e:
            logger.exception("Failed to save OAuth2 config")
            abort(500, f"Failed to save config: {e}")


class OAuth2TestExtend(Resource):
    """测试 OAuth2 连接"""

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models[OAuth2IntegrationPayload.__name__])
    @api.response(200, "OAuth2 connection tested", api.models[IntegrationTestResponse.__name__])
    def post(self):
        """测试 OAuth2 连接"""
        data = request.get_json()
        if not data:
            abort(400, "Request body is required.")
        payload = validate_payload(OAuth2IntegrationPayload, data)
        try:
            result = SystemIntegrationManageService.test_oauth2_connection(payload.model_dump(exclude_unset=True))
            return dump_response(IntegrationTestResponse, result, exclude_unset=True), 200
        except ValueError as e:
            abort(400, str(e))
        except Exception as e:
            logger.exception("OAuth2 test failed")
            abort(500, f"Test failed: {e}")


# ==================== 邮箱 API ====================


class EmailApiTestExtend(Resource):
    """测试钉钉企业邮箱查询；兼容旧连通性测试请求。"""

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models["EmailLookupTestPayload"])
    @api.response(200, "Enterprise email lookup test", api.models["IntegrationTestResponse"])
    def post(self):
        """使用草稿配置和钉钉用户 ID 查询邮箱，不创建账号。"""
        try:
            payload = EmailLookupTestPayload.model_validate(request.get_json())
            if payload.config is not None:
                if payload.config.get("credentials_configured") is True:
                    result = DingTalkAuthService().test_email(current_user, payload.user_id, payload.config)
                else:
                    result = lookup_email(payload.user_id, payload.config)
            else:
                result = SystemIntegrationManageService.test_email_api(api_url=payload.url, api_key=payload.key)
            return dump_response(IntegrationTestResponse, result), 200
        except ValidationError:
            abort(400, "Invalid email lookup test request.")
        except ValueError as e:
            abort(400, str(e))
        except Exception:
            abort(500, "Email lookup test failed.")


# ==================== 转发 Token ====================


class ForwardTokenListExtend(Resource):
    """转发 Token 列表管理"""

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "Forward tokens", api.models[ForwardTokenListResponse.__name__])
    def get(self):
        """获取转发 Token 列表"""
        try:
            tokens = SystemIntegrationManageService.get_forward_tokens()
            return dump_response(ForwardTokenListResponse, {"tokens": tokens}), 200
        except Exception as e:
            logger.exception("Failed to get forward tokens")
            abort(500, f"Failed to get tokens: {e}")

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models[ForwardTokenPayload.__name__])
    @api.response(201, "Forward token created", api.models[ForwardTokenResponse.__name__])
    def post(self):
        """创建转发 Token"""
        data = request.get_json()
        if not data or "name" not in data:
            abort(400, "Token name is required.")
        payload = validate_payload(ForwardTokenPayload, data)
        try:
            token = SystemIntegrationManageService.create_forward_token(name=payload.name)
            return dump_response(ForwardTokenResponse, token), 201
        except ValueError as e:
            abort(400, str(e))
        except Exception as e:
            logger.exception("Failed to create forward token")
            abort(500, f"Failed to create token: {e}")


class ForwardTokenDetailExtend(Resource):
    """转发 Token 详情操作"""

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "Forward token deleted", api.models[SimpleResultResponse.__name__])
    def delete(self, seq):
        """删除转发 Token"""
        try:
            SystemIntegrationManageService.delete_forward_token(seq=seq)
            return dump_response(SimpleResultResponse, {"result": "success"}), 200
        except ValueError as e:
            abort(400, str(e))
        except Exception as e:
            logger.exception("Failed to delete forward token")
            abort(500, f"Failed to delete token: {e}")


# ==================== 路由注册 ====================

api.add_resource(DingTalkConfigExtend, "/system-manage-extend/integration/dingtalk")
api.add_resource(DingTalkTestExtend, "/system-manage-extend/integration/dingtalk/test")
api.add_resource(DingTalkTestCallbackExtend, "/system-manage-extend/integration/dingtalk/test-callback")
api.add_resource(DingTalkRegistrationStartExtend, "/system-manage-extend/integration/dingtalk/registration/start")
api.add_resource(DingTalkRegistrationPollExtend, "/system-manage-extend/integration/dingtalk/registration/poll")
api.add_resource(
    DingTalkRegistrationCancelExtend, "/system-manage-extend/integration/dingtalk/registration/<string:transaction_id>"
)
api.add_resource(DingTalkDiagnosticExtend, "/system-manage-extend/integration/dingtalk/diagnostics")
api.add_resource(DingTalkEnableExtend, "/system-manage-extend/integration/dingtalk/enable")
api.add_resource(DingTalkDisableExtend, "/system-manage-extend/integration/dingtalk/disable")
api.add_resource(OAuth2ConfigExtend, "/system-manage-extend/integration/oauth2")
api.add_resource(OAuth2TestExtend, "/system-manage-extend/integration/oauth2/test")
api.add_resource(EmailApiTestExtend, "/system-manage-extend/integration/email-api/test")
api.add_resource(ForwardTokenListExtend, "/system-manage-extend/forward-tokens")
api.add_resource(ForwardTokenDetailExtend, "/system-manage-extend/forward-tokens/<int:seq>")


# ==================== 用户额度管理 ====================


class QuotaListQueryExtend(BaseModel):
    """用户额度分页列表查询参数（原 reqparse 参数定义的等价 Pydantic 模型）"""

    page: int = 1
    page_size: int = 10
    keyword: str = ""


class QuotaManagementListExtend(Resource):
    """用户额度管理 — 分页列表查询"""

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.doc(params=query_params_from_model(QuotaListQueryExtend))
    @api.response(200, "Account quotas in USD", api.models[AccountQuotaListResponse.__name__])
    def get(self):
        """获取用户额度分页列表，支持按 name/email 搜索"""
        args = QuotaListQueryExtend.model_validate(request.args.to_dict(flat=True))

        try:
            result = QuotaManageService.get_quota_list(
                page=args.page,
                page_size=args.page_size,
                keyword=args.keyword or "",
            )
            return dump_response(AccountQuotaListResponse, result), 200
        except Exception as e:
            logger.exception("Failed to get quota list")
            abort(500, f"Failed to get quota list: {e}")


class QuotaManagementSetExtend(Resource):
    """用户额度管理 — 设置单用户额度"""

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models[AccountQuotaPayload.__name__])
    @api.response(200, "Account quota updated", api.models[SimpleResultResponse.__name__])
    def post(self):
        """设置指定用户的总额度（UPSERT）"""
        data = request.get_json()
        if not data:
            abort(400, "Request body is required.")

        account_id = data.get("account_id", "").strip()
        quota = data.get("quota")

        if not account_id:
            abort(400, "account_id is required.")
        if quota is None or not isinstance(quota, (int, float)):
            abort(400, "quota must be a number.")

        payload = validate_payload(AccountQuotaPayload, {"account_id": account_id, "quota": quota})
        try:
            QuotaManageService.set_user_quota(account_id=payload.account_id, quota=payload.quota)
            return dump_response(SimpleResultResponse, {"result": "success"}), 200
        except ValueError as e:
            abort(400, str(e))
        except Exception as e:
            logger.exception("Failed to set user quota")
            abort(500, f"Failed to set quota: {e}")


api.add_resource(QuotaManagementListExtend, "/system-manage-extend/quota-management")
api.add_resource(QuotaManagementSetExtend, "/system-manage-extend/quota-management/set")


# ==================== 代码执行控制（sandbox-full 授权名单） ====================


def _serialize_code_execution_control(record: CodeExecutionControlExtend) -> dict:
    """按 API 契约序列化单条授权记录（created_at 为 ISO8601 字符串）"""
    return {
        "id": str(record.id),
        "email": record.email,
        "created_by": str(record.created_by) if record.created_by else None,
        "created_at": record.created_at.isoformat() if record.created_at else None,
    }


class CodeExecutionControlListExtend(Resource):
    """sandbox-full 授权邮箱名单 — 查询与添加"""

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "Authorized owner emails", api.models[CodeExecutionControlListResponse.__name__])
    def get(self):
        """获取授权邮箱名单（created_at 升序）"""
        records = CodeExecutionControlService.list_emails()
        items = [_serialize_code_execution_control(r) for r in records]
        return dump_response(CodeExecutionControlListResponse, {"items": items}), 200

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.expect(api.models[CodeExecutionControlPayload.__name__])
    @api.response(201, "Owner email added", api.models[CodeExecutionControlAddResponse.__name__])
    def post(self):
        """添加授权邮箱；邮箱格式非法或重复返回 400"""
        data = request.get_json(silent=True)
        if not data or "email" not in data:
            abort(400, "email is required.")
        payload = validate_payload(CodeExecutionControlPayload, data)
        try:
            record, cache_synced = CodeExecutionControlService.add_email(
                email=payload.email,
                created_by=current_user.id,
            )
        except ValueError as e:
            abort(400, str(e))
        return dump_response(
            CodeExecutionControlAddResponse,
            {
                "result": "success",
                "item": _serialize_code_execution_control(record),
                "cache_synced": cache_synced,
            },
        ), 201


class CodeExecutionControlDetailExtend(Resource):
    """sandbox-full 授权邮箱名单 — 删除单条记录"""

    @setup_required
    @login_required
    @account_initialization_required
    @system_admin_required_extend
    @api.response(200, "Owner email removed", api.models[CodeExecutionControlRemoveResponse.__name__])
    def delete(self, record_id: str):
        """删除授权记录；记录不存在返回 404"""
        try:
            cache_synced = CodeExecutionControlService.remove_email(record_id=record_id)
        except ValueError as e:
            abort(404, str(e))
        return dump_response(
            CodeExecutionControlRemoveResponse, {"result": "success", "cache_synced": cache_synced}
        ), 200


api.add_resource(CodeExecutionControlListExtend, "/system-manage-extend/code-execution-control")
api.add_resource(CodeExecutionControlDetailExtend, "/system-manage-extend/code-execution-control/<string:record_id>")
