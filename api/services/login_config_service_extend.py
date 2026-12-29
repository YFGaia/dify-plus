"""Fork Console login configuration, separate from the public system-feature allowlist."""

from datetime import UTC, datetime, timedelta

import jwt
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from configs import dify_config
from models.system_extend import SystemIntegrationClassify, SystemIntegrationExtend
from services.entities.feature_entities import SystemFeatureModel


def issue_login_config_jwt(ip: str) -> str:
    """Issue a short-lived token for reading public Console login configuration."""
    return jwt.encode(
        {"ip": ip, "exp": datetime.now(UTC) + timedelta(hours=1), "type": "login_config"},
        dify_config.SECRET_KEY,
        algorithm="HS256",
    )


def verify_login_config_token(token: str | None) -> bool:
    """Reject unsigned, expired or wrong-purpose tokens before reading configuration."""
    if not token:
        return False
    try:
        payload = jwt.decode(
            token, dify_config.SECRET_KEY, algorithms=["HS256"], options={"require": ["exp", "ip", "type"]}
        )
    except jwt.PyJWTError:
        return False
    # This token authorizes pre-login configuration, not an account session.
    # Proxy chains and dual-stack networks can change the request IP.
    return payload["type"] == "login_config"


class LoginConfigModelExtend(SystemFeatureModel):
    is_custom_auth2: bool = False
    is_custom_auth2_logout: str = ""
    ding_talk_client_id: str = ""
    ding_talk_corp_id: str = ""
    ding_talk: bool = False
    rmb_to_usd_rate: float = 7.26


class _OAuthLogoutConfig(BaseModel):
    server_url: str = ""
    logout_url: str = ""


def get_login_config_extend(public_features: SystemFeatureModel, *, session: Session) -> LoginConfigModelExtend:
    """Materialize only login-visible integration fields while the supplied session is open."""
    result = LoginConfigModelExtend.model_validate(public_features.model_dump())
    if dify_config.RMB_TO_USD_RATE is not None:
        result.rmb_to_usd_rate = float(dify_config.RMB_TO_USD_RATE)
    integrations = session.scalars(
        select(SystemIntegrationExtend)
        .where(SystemIntegrationExtend.status.is_(True))
        .order_by(SystemIntegrationExtend.id)
    )
    for integration in integrations:
        if integration.classify == SystemIntegrationClassify.SYSTEM_INTEGRATION_DINGTALK:
            result.ding_talk = True
            result.ding_talk_client_id = integration.app_key or ""
            result.ding_talk_corp_id = integration.corp_id or ""
        elif integration.classify == SystemIntegrationClassify.SYSTEM_INTEGRATION_OAUTH_TWO:
            config = _OAuthLogoutConfig.model_validate_json(integration.config or "{}")
            result.is_custom_auth2 = True
            result.is_custom_auth2_logout = config.server_url + config.logout_url if config.logout_url else ""
    return result


class LoginConfigQuery:
    def __init__(self, *, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def get(self, public_features: SystemFeatureModel) -> LoginConfigModelExtend:
        """Return login-visible fields from an admitted bootstrap request in one read session."""
        with self._session_factory() as session:
            return get_login_config_extend(public_features, session=session)
