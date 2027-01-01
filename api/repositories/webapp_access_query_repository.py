"""Database repository for web-app access queries."""

from typing import override
from uuid import UUID

from sqlalchemy import ColumnElement, select
from sqlalchemy.exc import DBAPIError, TimeoutError
from sqlalchemy.orm import Session, sessionmaker

from core.app.public_runtime import published_app_filter
from models.account import TenantAccountJoin
from models.enums import AppStatus
from models.model import App, EndUser, Site
from repositories.resource_access_extend import active_app_workspace_filter, app_access_filter
from services.entities.authentication_entities import WebAppSessionRecord
from services.entities.passport_entities import WebAppResourceAccess
from services.web_authentication_service import WebAppSessionQuery
from services.webapp_access_query_service import WebAppAccessQuery, WebAppAccessUnavailableError
from services.webapp_auth_service_extend import WebAppAuthExtendService


def webapp_member_filter(account_id: str | None) -> ColumnElement[bool]:
    """A controlled WebApp and its personal history require use access in the current workspace."""
    current_member = (
        select(TenantAccountJoin.id)
        .where(
            TenantAccountJoin.tenant_id == App.tenant_id,
            TenantAccountJoin.account_id == account_id,
            TenantAccountJoin.current.is_(True),
        )
        .exists()
    )
    return current_member & app_access_filter(tenant_id=None, account_id=account_id, action="use")


class WebAppAccessQueryRepository(WebAppAccessQuery, WebAppSessionQuery):
    def __init__(self, *, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    @override
    def find_app_id_by_code(self, app_code: str) -> str | None:
        try:
            with self._session_factory() as session:
                app_id = session.scalar(
                    select(App.id)
                    .join(Site, Site.app_id == App.id)
                    .where(
                        Site.code == app_code,
                        Site.status == AppStatus.NORMAL,
                        App.status == AppStatus.NORMAL,
                        App.enable_site.is_(True),
                        active_app_workspace_filter(),
                        published_app_filter(),
                    )
                    .limit(1)
                )
                return app_id if app_id is not None else None
        except (DBAPIError, TimeoutError) as e:
            raise WebAppAccessUnavailableError from e

    @override
    def resource_access(self, app_id: str, account_id: str | None) -> WebAppResourceAccess:
        """Read access in one snapshot. Unknown apps and archived workspaces deny even inherited access."""
        stmt = (
            select(
                app_access_filter(tenant_id=None, account_id=None, action="machine"),
                webapp_member_filter(account_id),
            )
            .select_from(App)
            .where(App.id == app_id, active_app_workspace_filter())
        )
        try:
            with self._session_factory() as session:
                row = session.execute(stmt).one_or_none()
        except (DBAPIError, TimeoutError) as exc:
            raise WebAppAccessUnavailableError from exc
        if row and row[0]:
            return WebAppResourceAccess.INHERITED
        return WebAppResourceAccess.GRANTED if row and row[1] else WebAppResourceAccess.DENIED

    @override
    def requires_console_login(self, app_id: str) -> bool:
        """Read the current Plus switch after live app admission and release the connection before policy I/O."""
        with self._session_factory() as session:
            return WebAppAuthExtendService.is_webapp_auth_enabled(app_id, session=session)

    @override
    def is_app_available(self, app_id: str) -> bool:
        try:
            canonical_id = str(UUID(app_id))
        except ValueError:
            return False
        try:
            with self._session_factory() as session:
                return (
                    session.scalar(
                        select(App.id)
                        .join(Site, Site.app_id == App.id)
                        .where(
                            App.id == canonical_id,
                            Site.status == AppStatus.NORMAL,
                            App.status == AppStatus.NORMAL,
                            App.enable_site.is_(True),
                            active_app_workspace_filter(),
                            published_app_filter(),
                        )
                        .limit(1)
                    )
                    is not None
                )
        except (DBAPIError, TimeoutError) as e:
            raise WebAppAccessUnavailableError from e

    @override
    def find_active_session(
        self,
        *,
        app_id: str,
        app_code: str,
        end_user_id: str,
    ) -> WebAppSessionRecord | None:
        stmt = (
            select(EndUser.session_id, EndUser.account_id)
            .select_from(Site)
            .join(App, App.id == Site.app_id)
            .join(EndUser, EndUser.app_id == App.id)
            .where(
                Site.code == app_code,
                App.id == app_id,
                App.enable_site.is_(True),
                App.status == AppStatus.NORMAL,
                Site.status == AppStatus.NORMAL,
                EndUser.id == end_user_id,
                EndUser.tenant_id == App.tenant_id,
                active_app_workspace_filter(),
            )
            .limit(1)
        )
        try:
            with self._session_factory() as session:
                row = session.execute(stmt).one_or_none()
                if row is None:
                    return None
                return WebAppSessionRecord(end_user_session_id=row.session_id, account_id=row.account_id)
        except (DBAPIError, TimeoutError) as e:
            raise WebAppAccessUnavailableError from e
